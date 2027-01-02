"""設定精靈：在網頁上填連線和設備、實際讀一次核對、存成 site.yaml。

Modbus 電表用範本，填型號和站號；其他格式每個案場都不同，用「找點位」列出來再勾選。
告警、電價和精靈沒有列出的欄位，原封不動留在檔案裡。密碼只進不出：畫面只知道有沒有設定過。
"""
from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import hmac
import ipaddress
import re
import secrets
import socket
import threading
import time
import urllib.parse
from pathlib import Path
from urllib.parse import quote

import yaml
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import config, drafts, importers, intake, intake_file, models, tariff, term_settings, weather
from . import templates as T
from . import units as U
from .accounts import Tries, on_this_computer
from .errors import CommError
from .files import write_text
from .finder import Find
from .quantities import QUANTITIES
from .scheduler import LineWorker, worker_class

LINE = ("name", "host", "port", "baud", "interval_s", "slow_interval_s", "timeout_s", "gap_ms")
OPTIONS = {     # 各格式在畫面上可以填的欄位；憑證、headers 等少用的留在檔案裡
    "bacnet-ip": ("foreign",),
    "mqtt": ("tls", "username", "password"),
    "opc-ua": ("username", "password"),
    "rest": ("username", "password", "token", "verify_tls", "use_proxy"),
    "database": ("type", "database", "username", "password", "tls", "time_utc"),
    "snmp": ("version", "community", "username", "auth", "auth_password", "priv", "priv_password"),
}
WEATHER = ("point", "place", "station")
SECRETS = ("password", "token", "community", "auth_password", "priv_password")
SPEC = {        # 各格式的點位怎麼寫。Modbus 有型號的用範本，水表、冰水主機這類沒有型號的才逐點寫
    "modbus-tcp": ("address", "type", "function", "word_order"),
    "bacnet-ip": ("object", "property"), "mqtt": ("topic", "path"), "opc-ua": ("node",), "rest": ("path", "url"),
    "database": ("column", "where", "query"), "snmp": ("oid",),
}
SPEC_ANY = ("scale", "add", "unit", "abs", "speed", "plus")
DEVICE = ("name", "line", "unit", "template")
SOURCE = ("name", "line", "address", "time_column", "unit")
ON_DEVICE = ("id", "line", "template", "address", "time_column", "circuits", "unit")      # 不屬於迴路的欄位
CIRCUIT = ("name", "category", "area", "role", "channel", "three_phase")
PLACED = ("path", "parent", "equip", "check", "note", "tag")       # 在哪裡、接在誰底下、屬於哪套設備。畫面沒送就不動檔案裡的
NODE = ("name", "parent", "check", "note", "tag")
SITE = ("title", "name", "contract_kw", "trend_min")
BY_MONTH = "契約容量已經依月份設定，在這裡改會動到以前月份的電費。請到「系統設定」的「電價與契約容量」修改"
MODBUS = "modbus-tcp"
MAX_FILE = 5_000_000
MAX_WAIT_S = 10          # 測試讀取時，每次最多等多久
MQTT_WAIT_S = 20         # MQTT 是設備主動送，測試時最多等多久
NOTE = "# 由{}寫入。可以直接修改，改完要重新啟動；之前的版本在「設定紀錄」頁。\n"


class Auth(BaseModel):
    code: str = Field("", max_length=40)


class Save(Auth):
    rev: str = Field(max_length=64)
    site: dict
    lines: list[dict] = Field(max_length=200)
    devices: list[dict] = Field(max_length=2000)
    weather: dict | None = None
    nodes: list[dict] | None = Field(None, max_length=1000)      # 沒有電表的配電盤；沒送就不動
    drafts: list[dict] = Field([], max_length=50)               # 這次加入時用掉的草稿
    dry: bool = False


class Draft(Auth):
    id: str = Field(max_length=40)
    rev: int = Field(0, ge=0)


class DraftIn(Draft):
    name: str = Field("", max_length=200)
    web: bool = False
    by: str = Field("", max_length=40)
    rows: list[dict]


class Try(Auth):
    line: dict
    device: dict


class Look(Auth):
    line: dict
    ask: dict


class Seen(Auth):
    id: str = Field(max_length=40)
    seen: int = Field(0, ge=0)


class FileIn(Auth):
    name: str = Field(max_length=200)
    data: str = Field(max_length=MAX_FILE * 4 // 3 + 4)
    ask: dict | None = None                         # 人選好的對欄位
    now: dict | None = None


class ModelText(Auth):
    text: str = Field(max_length=models.MAX_FILE)
    have: list[str] = Field([], max_length=200)
    over: bool = False


class Model(Auth):
    id: str = Field("", max_length=100)
    rev: str = Field("", max_length=64)
    model: dict = {}


class ModelTry(Auth):
    line: dict
    unit: int = Field(ge=1, le=247)
    model: dict
    at: int | None = Field(None, ge=0)


class Rows(Auth):
    rows: list[dict]
    now: dict


class FileOut(Auth):
    kind: str = Field(max_length=20)
    rows: list[dict] | None = None
    now: dict | None = None


def _kw(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return -1.0


def _pick(d: dict, keys) -> dict:
    """只收認得的欄位；空白表示不寫，用預設值。"""
    out = {}
    for k in keys:
        v = d.get(k)
        if k == "title" and v is not None and not isinstance(v, str):
            raise ValueError("系統名稱要是文字")
        if v is not None and not isinstance(v, (str, int, float, bool)):
            raise ValueError(f"{k} 的內容不對")
        v = v.strip() if isinstance(v, str) else v
        out[k] = None if v is None or v is False and k != "verify_tls" or v == "" else v
    return out


def _placed(new: dict) -> dict:
    out = _pick(new, [k for k in PLACED if k in new])
    if "labels" in new:                             # 單一點位的點名和描述名稱
        ls = new["labels"] or {}
        if not isinstance(ls, dict) or not all(isinstance(v, dict) for v in ls.values()):
            raise ValueError("點名的內容不對")
        out["labels"] = {str(q): {k: str(v[k]) for k in ("tag", "name") if v.get(k)} for q, v in ls.items() if any(v.get(k) for k in ("tag", "name"))} or None
    return out


def _own_points(d: dict) -> bool:
    """點位直接寫在設備上，沒有用型號的範本。"""
    return not d.get("template") and any(c.get("points") for c in d.get("circuits") or [d])


def _merge(old: dict, new: dict) -> dict:
    out = {**old, **{k: v for k, v in new.items() if v is not None}}
    for k, v in new.items():
        if v is None and out.get(k) not in (None, ""):      # 本來就寫空白的照留，沒改的東西不要動
            del out[k]
    return out


def _id(d: dict) -> str:
    v = str(d.get("id") or "").strip()
    if not v or len(v) > 100:
        raise ValueError("代號不能空白，也不能超過 100 個字")
    return v


def _device(old: dict, new: dict) -> dict:
    d = _merge(old, {"id": _id(new), **_pick(new, DEVICE)})
    before = old.get("circuits")
    cs = new.get("circuits")
    if cs:
        if not isinstance(cs, list) or not all(isinstance(c, dict) for c in cs):
            raise ValueError("迴路的內容不對")
        by = {str(c.get("id")): c for c in before or []}
        d["circuits"] = [_merge(by.get(_id(c), {}), {"id": _id(c), **_pick(c, CIRCUIT), **_placed(c)}) for c in cs]
        if not before:                              # 改成多迴路：迴路的欄位不能同時寫在設備上
            for k in (*CIRCUIT[1:], *PLACED, "labels"):
                d.pop(k, None)
        return d
    if before:
        d.pop("circuits")
    return _merge(d, {**_pick(new, CIRCUIT[1:]), **_placed(new)})


def _proto(line: dict) -> str:
    p = str(line.get("protocol") or MODBUS)
    if p != MODBUS and p not in OPTIONS:
        raise ValueError(f"通訊格式「{p}」還不支援")
    return p


def _where(line: dict) -> tuple:
    """密碼會送到哪裡。"""
    p, kind = _proto(line), str(line.get("type") or "")
    return (p, str(line.get("host") or "").strip().lower(), int(line.get("port") or config.PORTS[p] or config.DB_PORTS.get(kind, 0)), kind)


def _line(old: dict, new: dict) -> dict:
    """old 是檔案裡的線路。密碼空白表示不改；換了伺服器就要重新輸入，免得把存好的密碼送到別的地方。"""
    p = _proto(new)
    if old and _proto(old) != p:
        raise ValueError(f"「{new.get('name') or new.get('id')}」不能改通訊格式，請刪除後重新新增")
    out = _merge(old, {"id": _id(new), "protocol": p, **_pick(new, LINE)})
    if p == MODBUS:
        return out
    title = out.get("name") or out["id"]
    opts = _pick(new, OPTIONS[p])
    if opts.get("verify_tls"):
        opts["verify_tls"] = None
    fresh = {k: str(new[k]) for k in SECRETS if k in OPTIONS[p] and new.get(k) not in (None, "")}
    out = _merge(out, {k: v for k, v in opts.items() if k not in SECRETS})
    for k, v in fresh.items():
        out[k] = v
        out.pop(f"{k}_env", None)
    for user, keys in ({"username": ("password",), "auth": ("auth_password",), "priv": ("priv_password",)}).items():
        if user in OPTIONS[p] and not out.get(user):                # 帳號拿掉了，密碼也不留
            for k in keys:
                out.pop(k, None)
                out.pop(f"{k}_env", None)
    if old and _where(old) != _where(out):
        if kept := [k for k in SECRETS if k not in fresh and (out.get(k) or out.get(f"{k}_env"))]:
            raise ValueError(f"「{title}」換了伺服器，請重新輸入{'權杖' if kept == ['token'] else ' community' if kept == ['community'] else '密碼'}")
        if out.get("headers"):
            raise ValueError(f"「{title}」在設定檔裡有自己寫的 headers，換伺服器請直接修改 site.yaml")
    return out


def _snmp_at(address) -> str:
    host, _, port = str(address or "").strip().lower().partition(":")
    return f"{host}:{port or config.PORTS['snmp']}"


def _snmp_trust(old: dict, new: dict, known: list, targets: list) -> None:
    """SNMP 的位址寫在設備上，不在線路上：存好的密碼只能送給這條線路原本就有的設備，問新的位址要重新輸入。"""
    if not old or _proto(old) != "snmp":
        return
    kept = [k for k in SECRETS if new.get(k) in (None, "") and (old.get(k) or old.get(f"{k}_env"))]
    if str(new.get("version") or old.get("version", "2c")) == "3":         # 只看這次會送出去的那一種
        kept = [k for k in kept if k != "community"]
    else:
        kept = [k for k in kept if k == "community" and old.get(k) != "public"]
    if kept and (fresh := {_snmp_at(t) for t in targets if t} - {_snmp_at(k) for k in known}):
        raise ValueError(f"{sorted(fresh)[0].removesuffix(':161')} 是新的設備位址，請到「連線」重新輸入「{old.get('name') or old['id']}」的{' community' if kept == ['community'] else ' SNMPv3 密碼'}")


def _points(new) -> dict:
    if not isinstance(new, dict) or not all(isinstance(p, dict) for p in new.values()):
        raise ValueError("點位的內容不對")
    return new


def _circuit(old: dict, new: dict, proto: str) -> dict:
    ref = T.REFS.get(proto, ("", ""))[1]
    c = _merge(old, {"id": _id(new), **_pick(new, CIRCUIT[:4]), **_placed(new), **_pick(new, [ref] if ref and ref in new else [])})
    pts = {str(q): {k: v for k, v in p.items() if k in SPEC[proto] + SPEC_ANY and not (k == "scale" and v == 1 or k == "add" and v == 0 or k == "unit" and v in ("", None))} for q, p in _points(new.get("points") or {}).items()}
    c.pop("points", None)
    return {**c, "points": pts} if pts else c


def _source(old: dict, new: dict, proto: str) -> dict:
    """Modbus 以外的設備。畫面一律用 circuits；檔案裡只有一個迴路、代號又和設備相同時，寫在設備上就好。"""
    did = _id(new)
    d = _merge(old, {"id": did, **_pick(new, SOURCE)})
    cs = new.get("circuits")
    if not isinstance(cs, list) or not cs or not all(isinstance(c, dict) for c in cs):
        raise ValueError(f"「{new.get('name') or did}」沒有任何迴路")
    before = old.get("circuits")
    by = {str(c.get("id")): c for c in before} if before else {did: {k: v for k, v in old.items() if k not in ON_DEVICE}}
    out = [_circuit(by.get(_id(c), {}), c, proto) for c in cs]
    if not before and len(out) == 1 and out[0]["id"] == did:
        return {**{k: v for k, v in d.items() if k in ON_DEVICE}, **out[0]}
    if not before:
        d = {k: v for k, v in d.items() if k in ON_DEVICE or k == "name"}
    return {**d, "circuits": out}


def _parts(d: dict) -> list[dict]:
    """設定檔裡一台設備的迴路；只有一個時直接寫在設備上。"""
    return d.get("circuits") or [d]


def _role_now(c: dict, device: dict, tpls: dict) -> dict:
    """檔案沒寫 role 時，程式實際採用哪一個；畫面要顯示一樣的。"""
    if c.get("role"):
        return {}
    t = tpls.get(str(c.get("template") or device.get("template")))
    pts = set(((t.channels or {}).get("points") if c.get("channel") else t.points) or ()) if t else set()
    pts |= set(c.get("points") or {})
    return {"role_now": config.default_role(pts & set(c["only"]) if c.get("only") else pts)}


def _name_roles(new: dict, old: dict, site) -> bool:
    """新加的迴路只有度數、沒有功率時，不寫 role 會變成「不算用電」，和畫面顯示的「分路」不同，所以明確寫進檔案。

    原本就在檔案裡的不動，免得現有案場的總用電突然改變。"""
    had = {str(c.get("id", x.get("id"))) for x in old.get("devices") or [] for c in _parts(x)}
    todo = [c for x, dev in zip(new["devices"], site.devices) for c, real in zip(_parts(x), dev.circuits)
            if real.id not in had and not c.get("role") and "energy_kwh" in real.points and real.role == "info"]
    for c in todo:
        c["role"] = "branch"
    return bool(todo)


def _bacnet_ip(address: str) -> list[str]:
    """BACnet 位址裡的 IP。十六進位寫法的六個位元組是 IP 和埠；MS/TP 的站號沒有 IP。"""
    a = address.strip()
    if m := re.fullmatch(r"(?:\d+:)?0x([0-9a-fA-F]{8})[0-9a-fA-F]{4}", a):
        return [str(ipaddress.ip_address(int(m[1], 16)))]
    if re.fullmatch(r"\d+:(\d+|0x[0-9a-fA-F]+)", a):
        return []
    a = re.sub(r"^\d+:(?=.)", "", a)
    return [h] if (h := re.split(r"[:/]", a)[0]) else []


def _not_a_meter(host: str, port: int, here: bool) -> bool:
    """不會是電表的位址：本機（在主機上操作時除外）、169.254 這類自動位址、群播和 0.0.0.0。"""
    try:
        found = {ipaddress.ip_address(x[4][0].split("%")[0]) for x in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, ValueError):                   # 查不到名稱：讓後面照平常的方式說連不到
        return False
    found = {getattr(a, "ipv4_mapped", None) or a for a in found}
    return any(a.is_link_local or a.is_multicast or a.is_unspecified or a.is_loopback and not here for a in found)


class Wizard:
    def __init__(self, path: Path | None, site, collector, history, restart=None, data: Path | None = None):
        self.path, self.site, self.collector, self.history, self.restart = path, site, collector, history, restart
        self.code = secrets.token_hex(6)            # 不在主機上操作、又還沒有帳號時用，只印在主機的畫面上
        self.testing, self.saving = threading.Lock(), threading.Lock()
        self.tries = Tries()
        self.finding = threading.Lock()
        self.drafts = drafts.Drafts(data or (path.parent if path else Path(".")))
        self.found: tuple[str, Find] | None = None
        self.models = models.Models(path, history) if path else None

    # ---------- 讀取 ----------
    def _file(self) -> tuple[str, dict]:
        if not self.path.is_file():
            return "", {}
        text = self.path.read_text(encoding="utf-8")
        try:
            d = yaml.safe_load(text) or {}
        except yaml.YAMLError as e:
            raise ValueError(f"site.yaml 格式有誤：{e}") from None
        return hashlib.sha256(text.encode()).hexdigest(), d

    def templates(self) -> dict[str, T.Template]:
        return T.load_dir(T.BUILTIN_DIR, self.path.parent / "templates")

    def load(self) -> dict:
        rev, d = self._file()
        lines, wx = d.get("lines") or [], d.get("weather") or {}
        proto = {str(x.get("id")): _proto(x) for x in lines}
        tpls = self.templates()
        show = lambda x, keys: {"id": str(x.get("id")), **{k: x[k] for k in keys if x.get(k) is not None}}
        units = {dim: [{"id": u.id, "name": u.name, "k": u.k, "add": u.add} for u in us.values()] for dim, us in U.UNITS.items() if len(us) > 1}
        return {"rev": rev, "new": not rev, "restart": self.restart is not None,
                "site": {k: (d.get("site") or {}).get(k) for k in SITE},
                "contract": self._contract(d.get("site") or {}),
                "lines": [show(x, LINE + OPTIONS.get(_proto(x), ())) | {"protocol": _proto(x)} | self._hide(x) for x in lines],
                "devices": [show(x, DEVICE + CIRCUIT[1:] + PLACED + ("labels",)) | _role_now(x, x, tpls) | ({"circuits": [show(c, CIRCUIT + PLACED + ("labels",)) | _role_now(c, x, tpls) for c in x["circuits"]]} if x.get("circuits") else {})
                            if proto.get(str(x.get("line")), MODBUS) == MODBUS and not _own_points(x) else self._show_source(x, proto[str(x.get("line"))], show, tpls) for x in d.get("devices") or []],
                "nodes": [show(x, NODE) for x in d.get("nodes") or []], "checks": [x for x in config.CHECKS if x],
                "drafts": self.drafts.list(), "intake": intake_file.forms(),
                "weather": {k: wx.get(k) for k in WEATHER} | {"key": None, "saved": bool(wx.get("key") or wx.get("key_env"))}, "places": list(weather.PLACES),
                "quantities": [{"id": q.id, "name": q.name, "unit": q.unit, "digits": q.digits, "dim": q.dim, "group": q.group, "states": q.states, "media": sorted(config.use_of([q.id]))} for q in QUANTITIES.values() if q.id != "calc"], "units": units,
                "model": {"styles": intake.STYLES, "funcs": [[int(f[0]), f] for f in intake.FUNCS], "types": [[t, n] for n, t in intake.TYPES.items() if t]}} | self._known(tpls)

    @staticmethod
    def _contract(s: dict) -> dict | None:
        """依月份改過契約容量時，這個月的值。這時精靈只能看，不能改。"""
        if not tariff.by_month(s):
            return None
        now = term_settings.show(s)
        return {"kw": None if "error" in now else next((x["kw"] for x in sorted(now["changes"], key=lambda x: x["from"], reverse=True) if "kw" in x and x["from"] <= now["now"]), now["first"]["kw"])}

    def _known(self, tpls: dict | None = None) -> dict:
        """型號選單，和自己加的型號。"""
        return {"templates": [{"id": t.id, "name": t.name, "channels": t.channels["count"] if t.channels else 0, "group": t.channels["group_size"] if t.channels else 0,
                               "temp": "temp_c" in t.points, "power": bool(t.channels) or bool({"power_kw", "energy_kwh"} & set(t.points)), "role": config.default_role((t.channels or {}).get("points") or t.points),
                               "media": sorted(config.use_of((t.channels or {}).get("points") or t.points))} for t in (tpls or self.templates()).values() if t.protocol == MODBUS],
                "models": self.models.list()}

    # ---------- 新增型號 ----------
    def model_do(self, fn, *a) -> dict:
        """存檔、刪除、匯入：一次一個，做完把新的型號選單一起送回去。"""
        with self.saving:
            return fn(*a) | self._known()

    def model_read(self, line: dict, unit: int, model: dict, at: int | None, here: bool = True) -> dict:
        """用還沒存檔的型號讀一次。"""
        m = models.clean(model)
        ln = config.parse_lines({"lines": [{"id": "L", "protocol": MODBUS, **{k: v for k, v in _pick(line, LINE).items() if v is not None}}]}, self.path.parent)[0]
        return self._modbus(ln, lambda client, stop: models.read_once(ln, unit, m, at, client, stop), here)

    @staticmethod
    def _hide(x: dict) -> dict:
        """密碼不送到瀏覽器，只說哪些已經設定。"""
        have = [k for k in SECRETS if x.get(k) not in (None, "") or x.get(f"{k}_env")]
        return {**{k: None for k in SECRETS if k in x}, "saved": have}

    @staticmethod
    def _show_source(x: dict, proto: str, show, tpls: dict) -> dict:
        ref = T.REFS.get(proto, ("", ""))[1]
        circuit = lambda c: show(c, CIRCUIT[:4] + PLACED + ("labels",) + ((ref,) if ref else ())) | {"points": c.get("points") or {}} | _role_now(c, x, tpls)
        cs = [circuit(c) for c in x["circuits"]] if x.get("circuits") else [circuit(x)]
        return show(x, SOURCE + ("template",)) | {"circuits": cs}

    def _full_line(self, line: dict) -> dict:
        """畫面上的線路加上檔案裡的密碼和沒有列出的欄位。"""
        old = next((x for x in self._file()[1].get("lines") or [] if str(x.get("id")) == str(line.get("id"))), {})
        if old and _proto(old) != _proto(line):
            old = {}
        return _line(old, line)

    def _trust(self, line: dict, targets: list) -> None:
        d = self._file()[1]
        lid = str(line.get("id"))
        old = next((x for x in d.get("lines") or [] if str(x.get("id")) == lid), {})
        _snmp_trust(old, line, [x.get("address") for x in d.get("devices") or [] if str(x.get("line")) == lid], targets)

    def _safe(self, ln, addresses: list[str], here: bool) -> None:
        """不連到本機和特殊位址；SQLite 檔只能由主機本人指定，否則能讀到這台電腦上別的資料。"""
        if ln.options.get("type") == "sqlite":
            if not here:
                raise ValueError("SQLite 檔案只能在執行這套系統的那台電腦上設定")
            return
        if ln.protocol == "bacnet-ip":              # 可以寫成「網路號碼:IP:埠」；BBMD 也是會連過去的位址
            hosts = [(ip, ln.port) for a in [*addresses, str(ln.options.get("foreign") or "")] for ip in _bacnet_ip(a)]
        elif ln.protocol == "snmp":
            hosts = [(a.partition(":")[0], ln.port) for a in addresses if a]
        else:
            hosts = [(ln.host, ln.port)]
        for host, port in hosts:
            if "://" in host:
                host = urllib.parse.urlsplit(host).hostname or ""
            host = host.partition("\\")[0]
            if host and _not_a_meter(host, port, here):
                raise ValueError(f"{host} 不是設備或伺服器會用的位址，請填它在網路上的 IP")

    def _bacnet_busy(self, ln):
        """正在收集的 BACnet 線路占用同一個 UDP 埠，要借用它的連線。"""
        if self.site.demo or ln.protocol != "bacnet-ip":
            return None
        return next((w for w in self.collector.workers if w.line.protocol == "bacnet-ip" and w.is_alive() and w.line.port == ln.port and (w.line.host == ln.host or not w.line.host or not ln.host)), None)

    # ---------- 找點位 ----------
    def find(self, line: dict, ask: dict, here: bool = True) -> dict:
        d = {"site": {"utc_offset_h": self.site.utc_offset_h}, "lines": [self._full_line(line)]}
        ln = config.parse_lines(d, self.path.parent)[0]
        if ln.protocol == MODBUS:
            raise ValueError("Modbus 沒有辦法自動列出點位，請選電表型號")
        targets = [a for a in re.split(r"[\s,，、;]+", str(ask.get("target") or "")) if a]
        self._trust(line, targets)
        self._safe(ln, targets, here)
        ln.timeout_s = min(ln.timeout_s, MAX_WAIT_S)
        with self.finding:
            if self.found and self.found[1].running:
                raise ValueError("另一條線路正在找點位，請先停止或稍後再試")
            self.found = (secrets.token_hex(8), Find(ln, ask, self._bacnet_busy(ln)))
        return {"id": self.found[0]}

    def look(self, fid: str, seen: int, stop: bool = False) -> dict:
        if not self.found or self.found[0] != fid:
            raise ValueError("這次的結果已經不在了，請再找一次")
        if stop:
            self.found[1].stop()
        return self.found[1].state(seen)

    # ---------- 實際讀一次 ----------
    def test(self, line: dict, device: dict, here: bool = True) -> dict:
        """讀一台電表。這條線路正在收集時，排進同一個佇列，不會和收集互搶。here：在主機本人的瀏覽器操作。"""
        proto = _proto(line)
        old = next((x for x in self._file()[1].get("devices") or [] if str(x.get("id")) == str(device.get("id"))), {}) if proto != MODBUS else {}
        full = self._full_line(line) if proto != MODBUS else {"protocol": MODBUS, **{k: v for k, v in _pick(line, LINE).items() if v is not None}}
        dev = {**device, "line": "L"}
        d = {"site": {"utc_offset_h": self.site.utc_offset_h}, "lines": [{**full, "id": "L"}], "devices": [_device({}, dev) if proto == MODBUS and not _own_points(dev) else _source(old, dev, proto)]}
        for c in [d["devices"][0], *d["devices"][0].get("circuits", [])]:
            c.pop("parent", None)                   # 上層迴路不在這份設定裡
        s = config.parse(d, self.path.parent / "templates", self.path.parent)
        ln, dev = s.lines[0], s.devices[0]
        ln.timeout_s = min(ln.timeout_s, MAX_WAIT_S)
        if proto == MODBUS:
            return self._modbus(ln, lambda client, stop: self._read(ln, dev, client, stop), here)
        with self._one_at_a_time():
            self._trust(line, [dev.address])
            self._safe(ln, [dev.address], here)
            busy = self._bacnet_busy(ln)
            if busy:
                return busy.ask(lambda: self._read(ln, dev, busy.client, busy.stop_flag), 60)
            return self._listen(ln, dev) if proto == "mqtt" else self._read(ln, dev, None)

    @contextlib.contextmanager
    def _one_at_a_time(self):
        if not self.testing.acquire(blocking=False):
            raise ValueError("另一台電表正在測試，請稍後再試")
        try:
            yield
        finally:
            self.testing.release()

    def _modbus(self, ln, fn, here: bool):
        """在一條 Modbus 線路上做一件事：fn(連線, 停止旗標)。線路正在收集時排進同一個佇列，用同一條連線。"""
        ln.timeout_s = min(ln.timeout_s, MAX_WAIT_S)
        with self._one_at_a_time():
            busy = next((w for w in self.collector.workers if w.line.protocol == MODBUS and w.is_alive() and (w.line.host.lower(), w.line.port) == (ln.host.lower(), ln.port)), None)
            if not self.site.demo and busy:
                return busy.ask(lambda: fn(busy.client, busy.stop_flag), 60)
            if _not_a_meter(ln.host, ln.port, here):
                raise ValueError(f"{ln.host} 不是電表或閘道器會用的位址，請填閘道器的 IP")
            return fn(None, None)

    @staticmethod
    def _read(ln, dev, client, stop=None) -> dict:
        got: dict[str, float] = {}
        w = worker_class(ln.protocol)(ln, [dev], lambda _t, rows: got.update(rows), client)
        try:
            if client is not None and ln.gap_ms:
                w.sleep(ln.gap_ms / 1000)
            for j in w.jobs:
                if stop is not None and stop.is_set():
                    raise CommError("正在重新啟動或關閉，請稍後再試", "timeout")
                w._run(j)
                if w.device_status()[0]["error"]:       # 沒回應就不必再問其他點位
                    break
        finally:
            if client is None:
                w.client.close()
        st = w.device_status()[0]
        what = "電表型號" if ln.protocol == MODBUS else "點位和換算倍率"
        return Wizard._result(dev, got, st["error"] or ("" if got else f"有回應，但沒有讀到可用的數值，請核對{what}"), bool(w.down_error))

    @staticmethod
    def _listen(ln, dev) -> dict:
        """MQTT：聽一段時間，每個點位都收到就提早結束。"""
        got: dict[str, float] = {}
        w = worker_class("mqtt")(ln, [dev], lambda _t, rows: got.update(rows))
        want = sum(len(c.points) for c in dev.circuits)
        w.start()
        t0 = time.monotonic()
        while time.monotonic() - t0 < MQTT_WAIT_S and len(w.buf) < want and not (w.down and time.monotonic() - t0 > 5):
            time.sleep(.1)
        w.stop()
        w.join(5)
        why = w.down or ("" if got else f"連上了，但 {MQTT_WAIT_S} 秒內沒有收到這些主題的資料。設備可能送得比較慢，或主題不對")
        return Wizard._result(dev, got, why, bool(w.down))

    @staticmethod
    def _result(dev, got: dict, error: str, down: bool) -> dict:
        out = []
        for c in dev.circuits:
            vals = [{"name": QUANTITIES[q].name, "unit": QUANTITIES[q].unit, "digits": QUANTITIES[q].digits, "q": q, "v": got.get(f"{c.id}:{q}")} for q in c.points]
            out.append({"id": c.id, "name": c.name, "values": vals})
        return {"ok": bool(got) and not error, "error": error, "down": down, "circuits": out}

    # ---------- 點位匯入 ----------
    def _now(self, now: dict | None) -> dict:
        """畫面上現在的內容；沒有送來就用檔案裡的。"""
        return now if now is not None else self.load()

    def intake_read(self, name: str, data: str, ask: dict | None, now: dict | None) -> dict:
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise ValueError("檔案沒有傳完整，請再選一次") from None
        return intake_file.read(name, raw, self._now(now).get("lines") or [], ask)

    def _check(self, rows: list[dict], now: dict, here: bool) -> intake.Check:
        by_month = tariff.by_month(self._file()[1].get("site") or {})
        return intake.Check(intake.clean(rows), now, self.templates(), here, BY_MONTH if by_month else "")

    def intake_check(self, rows: list[dict], now: dict, here: bool = True) -> dict:
        c = self._check(rows, now, here)
        return c.result() | {"problem": self._problem(c)}

    def _problem(self, c: intake.Check) -> str:
        """加進去之後整份設定讀不讀得懂。原本就還沒填完的不算這次匯入的問題。"""
        def bad(x: dict) -> str:
            lines = []
            for i, l in enumerate(x["lines"], 1):   # 還沒填的 IP 先補一個假的，只看其他地方對不對
                p = _proto(l)
                fill = {"host": f"http://0.0.0.{i}" if p == "rest" else f"0.0.{i // 256}.{i % 256}"} if not l.get("host") and p not in ("bacnet-ip", "snmp") else {}
                lines.append({"id": l["id"], "protocol": p, **{k: l[k] for k in (*LINE, "type", "database", "version") if l.get(k) not in (None, "")}, **fill} | ({"database": "x"} if p == "database" and not l.get("database") else {}))
            tidy = lambda v: {k: tidy(y) for k, y in v.items() if y is not None} if isinstance(v, dict) else [tidy(y) for y in v] if isinstance(v, list) else v
            try:
                config.parse(tidy({"site": {"name": "x", "utc_offset_h": self.site.utc_offset_h}, "lines": lines, "devices": x["devices"], "nodes": x["nodes"]}), self.path.parent / "templates")
            except (ValueError, TypeError, KeyError, AttributeError) as e:
                return str(e)
            return ""
        was = {"lines": c.now.lines, "devices": c.now.devices, "nodes": c.now.nodes}
        if was["devices"] and bad(was):
            return ""
        out = copy.deepcopy(c).apply()
        if len(out["devices"]) > 2000 or len(out["lines"]) > 200:
            return "一個案場最多 200 條連線、2,000 台設備"
        return bad(out) if out["devices"] else ""

    def intake_apply(self, rows: list[dict], now: dict, here: bool = True) -> dict:
        c = self._check(rows, now, here)
        if why := self._problem(c):
            raise ValueError(f"加進去以後設定會讀不懂，所以沒有加入：{why}")
        return c.apply()

    def intake_file(self, kind: str, rows: list[dict] | None, now: dict | None, here: bool = True) -> tuple[bytes, str] | tuple[bytes, str, str]:
        """要下載的檔案：範本、CSV 範本、目前的點位、問題清單、找到的點位。"""
        if kind in ("csv-meter", "csv-point"):
            return intake_file.flat_csv(kind[4:]), f"CSV範本_{'電表' if kind == 'csv-meter' else '其他點位'}.csv"
        tpls = self.templates()
        if kind == "template":
            return intake_file.book(tpls), "點位匯入範本_通用.xlsx"
        if (only := kind.removeprefix("template-")) != kind and only in intake_file.ONLY:
            return intake_file.book(tpls, only=only), f"點位匯入範本_{intake_file.ONLY[only][0].replace(' ', '')}.xlsx"
        if kind == "now":
            n = intake.Now(self._now(now), tpls)
            tell = f"用自訂型號的設備不能逐點列出，沒有放進檔案，匯回時也不會被改：{'、'.join(n.left)}" if n.left else ""
            return intake_file.book(tpls, n.rows, tell=tell), "目前點位.xlsx", tell
        rows = intake.clean(rows or [])
        if kind == "found":                         # 只送那一條連線來，IP 照樣寫進檔案
            return intake_file.book(tpls, [r for r in intake.Now(self._now(now), tpls).rows if r["s"] == "line"] + rows), "找到的點位.xlsx"
        if kind != "issues":
            raise ValueError("沒有這種檔案")
        res = self._check(rows, self._now(now), here).result()["rows"]
        keep = [(r, x) for r, x in zip(rows, res) if x["st"] in ("err", "warn") or r["s"] == "line"]      # 連線整張附上，改完才能單獨匯回
        return intake_file.book(tpls, [r for r, _ in keep], {i: "；".join(y["msg"] for y in x["issues"]) for i, (_, x) in enumerate(keep)}), "問題清單.xlsx"

    # ---------- 存檔 ----------
    # same、parse、write、again 和「系統設定」頁共用。same 到 write 要在同一次 self.saving 裡做完
    def same(self, rev: str) -> dict:
        """設定檔的內容。和畫面打開時不是同一版就不給改。"""
        now, d = self._file()
        if now != rev:
            raise ValueError("設定檔剛被別人改過。請重新整理這一頁再改，免得蓋掉對方的修改")
        return d

    def parse(self, d: dict) -> config.Site:
        return config.parse(copy.deepcopy(d), self.path.parent / "templates", self.path.parent)

    def write(self, d: dict, who: str, why: str) -> None:
        self.history.note()                         # 直接改檔案還沒記到的，先留一版
        try:
            write_text(self.path, NOTE.format(why) + importers.dump_yaml(d), private=True)
        except OSError as e:
            raise ValueError(f"設定檔寫不進去：{e.strerror or e}。請確認 {self.path.parent} 可以寫入") from None
        self.history.note(who, why)

    def again(self) -> bool:
        """重新啟動，新的設定才會生效。回傳能不能自動做。"""
        if self.restart:
            threading.Timer(.8, self.restart).start()       # 先把結果送回畫面
        return self.restart is not None

    def save(self, b: Save, who: str, here: bool = True) -> dict:
        with self.saving:
            d = self.same(b.rev)
            new = self._build(d, b, here)
            s = self.parse(new)
            if _name_roles(new, d, s):
                s = self.parse(new)
            load = []
            for ln in s.lines:
                devs = [x for x in s.devices if x.line is ln]
                if devs:                            # 其他格式不經過 RS-485，沒有塞車問題，不必估負載
                    e = LineWorker(ln, devs, None).estimate if ln.protocol == MODBUS else {"round_s": None, "load": None, "suggest_s": None}
                    load.append({"name": ln.name, "devices": len(devs), "round_s": e["round_s"], "interval_s": ln.interval_s, "load": e["load"], "suggest_s": e["suggest_s"]})
            out = {"load": load, "devices": len(s.devices), "circuits": len(s.circuits), "points": len(s.point_ids()), "saved": False, "restart": False}
            if b.dry:
                return out
            self.write(new, who, "設定精靈")
            self.drafts.finish(b.drafts, who)
        if self.found:
            self.found[1].stop()
        return out | {"saved": True, "restart": self.again()}

    def _build(self, d: dict, b: Save, here: bool = True) -> dict:
        d = copy.deepcopy(d)
        old_lines, old_devs = d.get("lines") or [], d.get("devices") or []
        before = {str(x.get("id")): x for x in old_lines}
        lines = [_line(before.get(_id(x), {}), x) for x in b.lines]
        for x in b.lines:
            lid = str(x.get("id"))
            _snmp_trust(before.get(lid, {}), x, [v.get("address") for v in old_devs if str(v.get("line")) == lid], [v.get("address") for v in b.devices if str(v.get("line")) == lid])
        for x in lines:
            was = before.get(x["id"], {})
            if x.get("type") == "sqlite" and not here and (was.get("type"), was.get("database")) != ("sqlite", x.get("database")):
                raise ValueError("SQLite 檔案只能在執行這套系統的那台電腦上設定")
        if blank := [x for x in lines if not x.get("host") and x["protocol"] not in ("bacnet-ip", "snmp") and x.get("type") != "sqlite"]:
            raise ValueError(f"「{blank[0].get('name') or blank[0]['id']}」還沒有填 IP 位址")
        ids = {x["id"]: x["protocol"] for x in lines}
        if lost := [x for x in b.devices if str(x.get("line")) not in ids]:
            raise ValueError(f"「{lost[0].get('name') or lost[0].get('id')}」還沒有選閘道器或來源")
        if blank := [x for x in b.devices if ids[str(x["line"])] == MODBUS and x.get("unit") in (None, "")]:
            raise ValueError(f"「{blank[0].get('name') or blank[0].get('id')}」還沒有填站號")
        by = {str(x.get("id")): x for x in old_devs}
        devs = []
        for x in b.devices:
            p, was = ids[str(x["line"])], by.get(_id(x), {})
            if was and _proto(before.get(str(was.get("line")), {})) != p:       # 代號相同但換了格式：舊的欄位用不上
                was = {}
            devs.append(_device({} if _own_points(was) else was, x) if p == MODBUS and not _own_points(x) else _source({} if p == MODBUS and was.get("template") else was, x, p))
        site = _pick(b.site, SITE)
        if not site["name"]:
            raise ValueError("請填案場名稱")
        was = d.get("site") or {}
        if tariff.by_month(was) and _kw(site["contract_kw"]) != _kw(was.get("contract_kw")):
            raise ValueError(BY_MONTH)
        d["site"] = _merge(d.get("site") or {"utc_offset_h": 8, "carbon_factor": 0.467, "raw_days": 90}, site)
        d["lines"], d["devices"] = lines, devs
        if b.nodes is not None:
            was = {str(x.get("id")): x for x in d.get("nodes") or []}
            d["nodes"] = [_merge(was.get(_id(x), {}), {"id": _id(x), **_pick(x, [k for k in NODE if k in x])}) for x in b.nodes]
            if not d["nodes"]:
                del d["nodes"]
        if b.weather is not None:
            wx = _merge(d.get("weather") or {}, _pick(b.weather, WEATHER))
            if key := str(b.weather.get("key") or "").strip():
                wx["key"] = key
                wx.pop("key_env", None)
            if any(wx.get(k) for k in WEATHER):
                d["weather"] = wx
            else:                                   # 都清掉就是不用了，授權碼也不留
                d.pop("weather", None)
        return d


def install(app, wz: Wizard, accounts):
    """回傳 gate 和 run，「系統設定」頁用同樣的規則。"""
    api = APIRouter(prefix="/api/wizard")

    def gate(request: Request, code: str) -> str:
        """回傳是誰改的。有帳號時只有管理者能用；還沒有帳號時，要在主機上操作，或輸入主機畫面上的設定碼。"""
        if wz.path is None:
            raise HTTPException(400, "這次是用 demo 指令啟動的，不能設定。請改用 start 或雙擊啟動檔")
        u = request.state.user
        if u is not None:
            if u["role"] != "admin":
                raise HTTPException(403, "只有管理者能修改設定")
            return u["name"]
        if accounts.enabled:
            raise HTTPException(403, "請先登入")
        if not on_this_computer(request):
            ip = request.client.host if request.client else ""
            if wz.tries.blocked(ip, ""):
                raise HTTPException(429, "輸錯太多次，請過 5 分鐘再試")
            if not hmac.compare_digest(code.strip().encode(), wz.code.encode()):
                if code.strip():                    # 第一次打開頁面還沒輸入，不算猜錯
                    wz.tries.fail(ip)
                raise HTTPException(403, "請輸入設定碼")
        return ""

    def run(fn, *a):
        try:
            return fn(*a)
        except (ValueError, TypeError, AttributeError, KeyError) as e:         # ConfigError 也是 ValueError
            raise HTTPException(400, str(e) if isinstance(e, ValueError) else f"有欄位的內容不對（{e}）") from None
        except CommError as e:
            raise HTTPException(400, str(e)) from None

    @api.post("/load")
    def load(b: Auth, request: Request):
        gate(request, b.code)
        return run(wz.load)

    @api.post("/test")
    def test(b: Try, request: Request):
        gate(request, b.code)
        return run(wz.test, b.line, b.device, on_this_computer(request))

    @api.post("/find")
    def find(b: Look, request: Request):
        gate(request, b.code)
        return run(wz.find, b.line, b.ask, on_this_computer(request))

    @api.post("/found")
    def found(b: Seen, request: Request):
        gate(request, b.code)
        return run(wz.look, b.id, b.seen)

    @api.post("/find-stop")
    def find_stop(b: Seen, request: Request):
        gate(request, b.code)
        return run(wz.look, b.id, b.seen, True)

    @api.post("/import-read")
    def import_read(b: FileIn, request: Request):
        gate(request, b.code)
        return run(wz.intake_read, b.name, b.data, b.ask, b.now)

    @api.post("/import-check")
    def import_check(b: Rows, request: Request):
        gate(request, b.code)
        return run(wz.intake_check, b.rows, b.now, on_this_computer(request))

    @api.post("/import-apply")
    def import_apply(b: Rows, request: Request):
        gate(request, b.code)
        return run(wz.intake_apply, b.rows, b.now, on_this_computer(request))

    @api.post("/import-file")
    def import_file(b: FileOut, request: Request):
        gate(request, b.code)
        data, name, *tell = run(wz.intake_file, b.kind, b.rows, b.now, on_this_computer(request))
        kind = "text/csv; charset=utf-8" if name.endswith(".csv") else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return Response(data, media_type=kind, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", **({"X-Tell": quote(tell[0])} if tell and tell[0] else {})})

    @api.post("/draft-list")
    def draft_list(b: Auth, request: Request):
        gate(request, b.code)
        return run(wz.drafts.list)

    @api.post("/draft-load")
    def draft_load(b: Draft, request: Request):
        gate(request, b.code)
        return run(wz.drafts.load, b.id)

    @api.post("/draft-save")
    def draft_save(b: DraftIn, request: Request):
        return run(wz.drafts.save, b.id, b.rev, b.name, b.web, b.rows, gate(request, b.code), b.by)

    @api.post("/draft-drop")
    def draft_drop(b: Draft, request: Request):
        gate(request, b.code)
        run(wz.drafts.drop, b.id, b.rev)
        return run(wz.drafts.list)

    @api.post("/model-paste")
    def model_paste(b: ModelText, request: Request):
        gate(request, b.code)
        return run(models.paste, b.text, b.have)

    @api.post("/model-check")
    def model_check(b: Model, request: Request):
        gate(request, b.code)
        return run(lambda: models.check(models.clean(b.model)))

    @api.post("/model-read")
    def model_read(b: ModelTry, request: Request):
        gate(request, b.code)
        return run(wz.model_read, b.line, b.unit, b.model, b.at, on_this_computer(request))

    @api.post("/model-open")
    def model_open(b: Model, request: Request):
        gate(request, b.code)
        return run(wz.models.open, b.id)

    @api.post("/model-save")
    def model_save(b: Model, request: Request):
        who = gate(request, b.code)
        return run(wz.model_do, wz.models.save, b.model, b.id, b.rev, who)

    @api.post("/model-drop")
    def model_drop(b: Model, request: Request):
        who = gate(request, b.code)
        return run(wz.model_do, wz.models.drop, b.id, b.rev, who)

    @api.post("/model-file")
    def model_file(b: Model, request: Request):
        gate(request, b.code)
        return run(wz.models.file, b.id)

    @api.post("/model-take")
    def model_take(b: ModelText, request: Request):
        who = gate(request, b.code)
        return run(wz.model_do, wz.models.take, b.text, who, b.over)

    @api.post("/save")
    def save(b: Save, request: Request):
        return run(wz.save, b, gate(request, b.code), on_this_computer(request))

    app.include_router(api)
    return gate, run
