"""案場設定檔（YAML）：換案場只換這一份。"""
from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from . import alerts, backup, chiller, hostclock, monthly_mail, tariff, weather
from . import templates as T
from .quantities import QUANTITIES
from .store import TREND_MAX
from .templates import PROTOCOLS, ConfigError

MAX_FLOOR_M2 = 10_000_000
PORTS = {"modbus-tcp": 502, "bacnet-ip": 47808, "mqtt": 1883, "opc-ua": 4840, "rest": 0, "database": 0, "snmp": 161}
DB_PORTS = {"sqlserver": 1433, "postgresql": 5432, "mysql": 3306, "sqlite": 0}
OPTIONS = {     # 各通訊格式可以多寫的欄位
    "bacnet-ip": ("foreign",),
    "mqtt": ("tls", "username", "password", "password_env", "silent_s"),
    "opc-ua": ("username", "password", "password_env", "security", "cert", "key"),
    "rest": ("username", "password", "password_env", "token", "token_env", "headers", "verify_tls", "use_proxy"),
    "database": ("type", "database", "username", "password", "password_env", "tls", "ca_file", "max_age_s", "time_utc"),
    "snmp": ("version", "community", "community_env", "username", "auth", "auth_password", "auth_password_env", "priv", "priv_password", "priv_password_env"),
}
SNMP_AUTH = ("MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512")
SNMP_PRIV = ("DES", "AES", "AES192", "AES256")
FILES = ("cert", "key", "ca_file")              # 相對路徑以設定檔所在的資料夾為準


@dataclass
class Line:
    """一條通訊線路。
    modbus-tcp：一個閘道器埠；bacnet-ip：本機的一個 BACnet 埠；其他：一個伺服器。
    """
    id: str
    name: str
    protocol: str
    host: str                        # BACnet 是本機要用的 IP，空白表示自動選；SNMP 不用寫，IP 寫在設備
    port: int
    baud: int                        # 0 表示不經 RS-485
    interval_s: float
    slow_interval_s: float
    timeout_s: float
    gap_ms: float
    options: dict = field(default_factory=dict)     # 各通訊格式自己的設定


@dataclass
class Circuit:
    id: str
    name: str
    category: str
    area: str
    role: str                        # main 總表／branch 分路／sub 已含在其他迴路裡／info 非電力
    points: dict[str, T.PointDef]
    device: "Device" = None
    unused: bool = False             # 確認沒在用，不必提醒整天沒用電
    reverse_ok: bool = False         # 會發電或回送，功率為負屬正常
    source_key: str = ""             # 舊系統的識別碼，匯入歷史 CSV 時對照用
    path: str = ""                   # 位置階層，例如「A 棟/3F」；空白就用 area
    parent: str = ""                 # 配電上一層的迴路，或沒有電表的盤
    equip: str = ""                  # 屬於哪套設備，例如「冰水系統/1 號冰水主機」
    check: str = ""                  # 上層關係查到什麼程度：空白或已確認、推定、待確認
    note: str = ""
    tag: str = ""                    # 點名：工程用，全案場不重複；空白就用 id
    labels: dict[str, tuple[str, str]] = field(default_factory=dict)     # {量測代號: (點名, 描述名稱)}，沒改過的不列

    def point_name(self, q: str) -> str:
        """這個點位給人看的名稱。"""
        return self.labels.get(q, ("", ""))[1] or f"{self.name} {QUANTITIES[q].name}"

    def point_tag(self, q: str) -> str:
        """這個點位的點名。"""
        return self.labels.get(q, ("", ""))[0] or f"{self.tag or self.id}:{q}"


@dataclass
class Node:
    """沒有電表的配電盤：只用來表示上下關係，數字是下面電表加起來的。"""
    id: str
    name: str
    parent: str = ""
    check: str = ""
    note: str = ""
    tag: str = ""


@dataclass
class Device:
    id: str
    name: str
    line: Line
    unit: int                        # Modbus 站號
    template: T.Template
    address: str = ""                # BACnet、SNMP 設備位址
    ref: str = ""                    # 點位裡 {topic}、{prefix}、{url}、{query} 要換成的內容
    time_column: str = ""            # 資料庫：資料時間的欄位，用來判斷是不是舊資料
    circuits: list[Circuit] = field(default_factory=list)

    @property
    def where(self) -> str:
        p = self.line.protocol
        return f"站號 {self.unit}" if p == "modbus-tcp" else self.address if p in ("bacnet-ip", "snmp") else "" if p == "database" else self.ref


CHECKS = ("", "已確認", "推定", "待確認")
TAG = re.compile(r"[A-Za-z0-9._\-#/:]{1,64}")
MAX_NAME = 80
DEFAULT_TITLE = "能源管理系統"
MAX_TITLE = 30
TREND_MINS = (5, 15, 30, 60)         # 趨勢記錄可以選的間隔（分鐘）


@dataclass
class Site:
    name: str
    contract_kw: float | None
    carbon_factor: float
    utc_offset_h: float
    raw_days: int
    lines: list[Line]
    devices: list[Device]
    demo: bool = False
    holidays: frozenset = frozenset()       # 國定假日等，"2026-01-01"
    workdays: frozenset = frozenset()       # 週末要上班的日子（補班）
    work_hours: tuple[float, float] = (8, 18)
    tariff: "tariff.Tariff | None" = None   # 電價種類，電費試算用
    alerts: "alerts.AlertConfig | None" = None
    backup: "backup.BackupConfig | None" = None
    clock: "hostclock.ClockConfig | None" = None
    report_by: str = ""                     # 月報上的製作單位
    monthly_mail: "monthly_mail.MailConfig | None" = None
    chillers: "list[chiller.Plant]" = field(default_factory=list)       # 冰水系統，空調效率用
    weather: "weather.WeatherConfig | None" = None      # 用電預測用的氣溫
    trend_min: int = 15                     # 趨勢記錄多久一筆（分鐘）
    trend_max: int = TREND_MAX              # 每個點位最多存幾筆
    nodes: list[Node] = field(default_factory=list)     # 沒有電表的配電盤
    title: str = DEFAULT_TITLE              # 系統名稱（左上角、登入頁、分頁與通知標題）
    changes: "tuple[tariff.Change, ...]" = ()       # 之後各月份改用的契約容量、電價、碳排係數
    floor_m2: float | None = None           # 全館樓地板面積（平方公尺），月報算每平方公尺用電用

    def in_month(self, month: str) -> "tariff.Terms":
        """那個月（"2027-03"）適用的契約容量、電價和碳排係數。contract_kw、tariff、carbon_factor 是最早的值，不要直接拿來算。"""
        return tariff.terms(self.contract_kw, self.tariff, self.carbon_factor, self.changes, month)

    def at(self, t: float) -> "tariff.Terms":
        """那個時間所在月份適用的值，月份依案場時區。"""
        return self.in_month(time.strftime("%Y-%m", time.gmtime(t + self.utc_offset_h * 3600)))

    @property
    def circuits(self) -> list[Circuit]:
        return [c for d in self.devices for c in d.circuits]

    def point_ids(self) -> list[str]:
        return [f"{c.id}:{q}" for c in self.circuits for q in c.points]


def secret(line: Line, key: str = "password") -> str | None:
    """密碼或權杖：直接寫在設定檔，或用 password_env 指定環境變數。"""
    env = line.options.get(f"{key}_env")
    if env:
        v = os.environ.get(str(env))
        if v is None:
            raise ConfigError(f"線路「{line.id}」：沒有設定環境變數 {env}")
        return v
    v = line.options.get(key)
    return None if v is None else str(v)


def _need(d: dict, key: str, where: str):
    if d.get(key) in (None, ""):
        raise ConfigError(f"{where} 缺少 {key}")
    return d[key]


def _dates(s: dict, key: str) -> frozenset:
    out = {str(x) for x in s.get(key) or []}
    for x in out:
        if not re.fullmatch(r"\d{4}-\d\d-\d\d", x):
            raise ConfigError(f"site 的 {key} 裡「{x}」要寫成 2026-01-01 這種格式")
    return frozenset(out)


def _uniq(items, what: str):
    seen = set()
    for i in items:
        if i in seen:
            raise ConfigError(f"{what}「{i}」重複")
        seen.add(i)


def _fill(p: T.PointDef, proto: str, base: str, where: str) -> T.PointDef:
    """把點位裡的 {topic}、{url} 等換成設備自己的內容。"""
    attr, key = T.REFS[proto]
    out = []
    for r in p.regs:
        text = getattr(r, attr)
        if f"{{{key}}}" in text and not base:
            raise ConfigError(f"{where} 缺少 {key}")
        text = text.replace(f"{{{key}}}", base)
        if proto == "database":
            check_query(text, where)
        elif proto == "rest" and "://" in text:
            raise ConfigError(f"{where}：url 只寫伺服器位址後面的路徑，伺服器位址寫在線路的 host")
        out.append(replace(r, **{attr: text}))
    return replace(p, regs=tuple(out))


WRITE_WORDS = ("insert", "update", "delete", "merge", "into", "drop", "alter", "create", "truncate", "exec", "execute", "call",
               "grant", "revoke", "replace", "attach", "pragma", "copy", "set", "lock", "do", "begin", "commit", "waitfor", "shutdown",
               "outfile", "dumpfile", "load_file", "tablock", "tablockx", "xlock", "updlock", "holdlock", "paglock", "serializable", "share", "nextval", "setval", "sleep", "pg_sleep", "benchmark",
               "pg_terminate_backend", "pg_cancel_backend", "lo_import", "lo_export", "dblink", "dblink_exec", "openrowset", "openquery", "opendatasource")


def check_query(sql: str, where: str) -> None:
    """只允許一句查詢。這是防止設定檔寫錯，正式的保護是用只有讀取權限的資料庫帳號。"""
    # 各家資料庫對反斜線、$$ 和 # 的解讀不同，會讓引號的範圍判斷錯誤，所以一律不收
    if "\\" in sql or re.search(r"\$\w*\$", sql):
        raise ConfigError(f"{where}：query 不能有反斜線或 $$")
    bare = re.sub(r"'(?:[^']|'')*'|\"[^\"]*\"|\[[^\]]*\]|`[^`]*`", " x ", sql)       # 引號裡的文字和欄位名稱不檢查
    words = re.findall(r"[a-z_][a-z0-9_$]*", bare.lower())
    if not words or words[0] not in ("select", "with"):
        raise ConfigError(f"{where}：query 只能是 SELECT 查詢（本軟體只讀不寫）")
    if ";" in bare.rstrip().rstrip(";") or "--" in bare or "/*" in bare or "#" in bare:
        raise ConfigError(f"{where}：query 只能寫一句，不能有分號或註解")
    bad = [w for w in WRITE_WORDS if w in words and not (w == "replace" and re.search(r"\breplace\s*\(", bare.lower()))]
    if bad:
        raise ConfigError(f"{where}：query 裡有「{bad[0]}」，本軟體只讀不寫；如果它是欄位名稱，請加引號")


def check_snmp(o: dict, w: str) -> None:
    v = o["version"] = str(o.get("version", "2c")).lower().lstrip("v")
    if v not in ("1", "2c", "3"):
        raise ConfigError(f"{w}：version 只能是 1、2c 或 3")
    if v != "3":
        return
    _need(o, "username", w)
    for key, allowed in (("auth", SNMP_AUTH), ("priv", SNMP_PRIV)):
        if not o.get(key):
            continue
        o[key] = str(o[key]).upper().replace("-", "")
        if o[key] not in allowed:
            raise ConfigError(f"{w}：{key} 只能是 {'、'.join(allowed)}")
        pw = o.get(f"{key}_password")
        if not pw and not o.get(f"{key}_password_env"):
            raise ConfigError(f"{w} 缺少 {key}_password")
        if pw and len(str(pw)) < 8:
            raise ConfigError(f"{w}：{key}_password 至少 8 個字（SNMPv3 的規定）")
    if o.get("priv") and not o.get("auth"):
        raise ConfigError(f"{w}：有 priv（加密）時也要有 auth（驗證）")


def _check_line(ln: Line, w: str) -> None:
    o = ln.options
    if ln.protocol == "snmp":
        check_snmp(o, w)
    if ln.protocol == "rest" and not re.match(r"https?://[^/]", ln.host):
        raise ConfigError(f"{w}：host 要從 http:// 或 https:// 開始寫")
    if ln.protocol == "opc-ua" and "://" in ln.host and not ln.host.startswith("opc.tcp://"):
        raise ConfigError(f"{w}：OPC UA 的 host 要寫 IP，或從 opc.tcp:// 開始的完整位址")
    if o.get("security") and not (o.get("cert") and o.get("key")):
        raise ConfigError(f"{w}：用 security 時要有 cert 和 key，可以用 opcua-cert 指令產生")
    if ln.protocol == "database":
        if o.get("type") not in DB_PORTS:
            raise ConfigError(f"{w}：type 要是 {'、'.join(DB_PORTS)}")
        _need(o, "database", w)
        if o["type"] != "sqlite" and not ln.host:
            raise ConfigError(f"{w} 缺少 host")
        if o["type"] == "sqlserver" and o.get("tls") and not o.get("ca_file"):
            raise ConfigError(f"{w}：SQL Server 用 tls 時要有 ca_file（伺服器憑證或簽發單位的憑證檔）")
        ln.port = ln.port or DB_PORTS[o["type"]]


def media(c) -> set[str]:
    """這個迴路量的是哪一種能源。電、水、氣、冷熱量各自分上下層，不能互相接。"""
    if isinstance(c, Node):
        return {"電"}
    return use_of(c.points)


def use_of(points) -> set[str]:
    return {"電" if q in ("power_kw", "energy_kwh") else QUANTITIES[q].use for q in points if q == "power_kw" or QUANTITIES[q].counter and q not in ("energy_rev_kwh", "energy_kvarh", "run_hours")}


def _check_parents(circuits: list) -> None:
    """上層要存在、量的是同一種能源，也不能繞一圈回到自己。circuits 包含沒有電表的盤。"""
    by = {c.id: c for c in circuits}
    for c in circuits:
        if not c.parent:
            continue
        what = "配電盤" if isinstance(c, Node) else "迴路"
        up = by.get(c.parent)
        if up is None:
            raise ConfigError(f"{what}「{c.id}」：找不到上層迴路或配電盤「{c.parent}」")
        if media(c) and not media(c) & media(up):      # 溫度計這類沒有用量的，寫了上層也不影響合計
            mine = "、".join(sorted(media(c)))
            raise ConfigError(f"{what}「{c.id}」：上層迴路「{c.parent}」沒有功率或電能點位" if "電" in media(c) else
                              f"{what}「{c.id}」：上層「{c.parent}」量的不是同一種能源（這個迴路是{mine}）")
        seen = {c.id}
        while up is not None:
            if up.id in seen:
                raise ConfigError(f"{what}「{c.id}」：上層迴路繞了一圈又回到自己")
            seen.add(up.id)
            up = by.get(up.parent) if up.parent else None


def _checked(x: dict, w: str) -> str:
    v = str(x.get("check") or "").strip()
    if v not in CHECKS:
        raise ConfigError(f"{w}：check 只能是 {'、'.join(filter(None, CHECKS))}")
    return v


def clean_tag(x, w: str) -> str:
    v = str(x or "").strip()
    if v and not TAG.fullmatch(v):
        raise ConfigError(f"{w}：點名「{v[:70]}」只能用英文、數字和 . _ - # / :，最多 64 個字")
    return v


def spaces(x: str) -> str:
    """中文輸入法打的全形空格、網頁複製來的不換行空格，都換成一般空格。"""
    return x.replace("\u3000", " ").replace("\u00a0", " ").strip()


def name_error(v: str, most: int) -> str:
    return f"最多 {most} 個字" if len(v) > most else "" if v.isprintable() else "不能有換行或看不見的字元"


def clean_name(x, w: str) -> str:
    v = spaces(str(x or ""))
    if e := name_error(v, MAX_NAME):
        raise ConfigError(f"{w}：名稱{e}")
    return v


def clean_title(x) -> str:
    if x is None:
        return DEFAULT_TITLE
    if not isinstance(x, str):
        raise ConfigError("系統名稱要是文字")
    v = spaces(x)
    if e := name_error(v, MAX_TITLE):
        raise ConfigError(f"系統名稱{e}")
    return v or DEFAULT_TITLE


def _labels(x, pts: dict, w: str) -> dict[str, tuple[str, str]]:
    """單一點位自己的點名和描述名稱。現在沒有的點位先不管，換回原本的範本時還在。"""
    if not isinstance(x or {}, dict) or not all(isinstance(v, dict) for v in (x or {}).values()):
        raise ConfigError(f"{w}：labels 要寫成 {{量測代號: {{tag: 點名, name: 描述名稱}}}}")
    out = {}
    for q, v in (x or {}).items():
        if q not in QUANTITIES:
            raise ConfigError(f"{w}：labels 裡的「{q}」不是量測代號")
        one = clean_tag(v.get("tag"), f"{w}的{QUANTITIES[q].name}"), clean_name(v.get("name"), f"{w}的{QUANTITIES[q].name}")
        if q in pts and any(one):
            out[q] = one
    return out


def check_tags(circuits: list, nodes: list) -> None:
    """自訂的點名不能和別人的點名或代號相同，大小寫不同也算相同。代號本身重不重複在別處檢查。"""
    own: dict[str, object] = {}
    items = [*circuits, *nodes]
    points = [(c, q, f"{c.id}:{q}") for c in circuits for q in c.points]
    for i in [*(x.id for x in items), *(p for _, _, p in points)]:
        own.setdefault(i.lower(), i)
    for who, tag in [*((x.id, x.tag) for x in items if x.tag), *((p, c.point_tag(q)) for c, q, p in points if c.tag or q in c.labels)]:
        was = own.setdefault(tag.lower(), who)
        if was != who and was.lower() != who.lower():
            raise ConfigError(f"點名「{tag}」重複了：「{was}」和「{who}」不能用同一個點名")


def parse_nodes(d: dict) -> list[Node]:
    out = []
    for i, x in enumerate(d.get("nodes") or [], 1):
        nid = str(_need(x, "id", f"第 {i} 個配電盤"))
        w = f"配電盤「{nid}」"
        if ":" in nid or nid == "total" or re.match(r"(cat|loc|eq)\.", nid):
            raise ConfigError(f"{w} 的 id 不能有冒號，也不能用 total 或 cat.、loc.、eq. 開頭")
        out.append(Node(nid, str(x.get("name") or nid), str(x.get("parent") or ""), _checked(x, w), str(x.get("note") or ""), clean_tag(x.get("tag"), w)))
    return out


def parse_lines(d: dict, folder: Path | None = None) -> list[Line]:
    s = d.get("site") or {}
    lines = []
    for i, x in enumerate(d.get("lines") or [], 1):
        w = f"第 {i} 條線路"
        lid = str(_need(x, "id", w))
        w = f"線路「{lid}」"
        proto = x.get("protocol", "modbus-tcp")
        if proto not in PROTOCOLS:
            raise ConfigError(f"{w}：通訊格式「{proto}」還不支援，目前可用 {'、'.join(PROTOCOLS)}")
        host = str(x.get("host") or "").strip() if proto in ("bacnet-ip", "database", "snmp") else str(_need(x, "host", w)).strip()
        opts = {k: x[k] for k in OPTIONS.get(proto, ()) if k in x}
        for k in FILES + (("database",) if opts.get("type") == "sqlite" else ()):
            if opts.get(k) and folder:
                opts[k] = str(folder / str(opts[k]))
        opts["utc_offset_h"] = float(s.get("utc_offset_h", 8))
        ln = Line(lid, str(x.get("name", lid)), proto, host, int(x.get("port", PORTS[proto])),
                  int(x.get("baud", 9600)) if proto == "modbus-tcp" else 0, float(x.get("interval_s", 60)), float(x.get("slow_interval_s", 300)),
                  float(x.get("timeout_s", 1.5 if proto == "modbus-tcp" else 10 if proto in ("rest", "database") else 3)), float(x.get("gap_ms", 20)), opts)
        if ln.interval_s < 1 or ln.slow_interval_s < ln.interval_s:
            raise ConfigError(f"{w}：interval_s 至少 1 秒，slow_interval_s 不能比 interval_s 短")
        if ln.timeout_s <= 0 or ln.gap_ms < 0 or ln.baud < 0 or not 0 <= ln.port <= 65535 or proto in ("modbus-tcp", "bacnet-ip") and not ln.port:
            raise ConfigError(f"{w}：timeout_s 要大於 0，port 要在 1 到 65535，gap_ms 和 baud 不能是負數")
        _check_line(ln, w)
        lines.append(ln)
    _uniq([x.id for x in lines], "線路")
    _uniq([f"{x.host.lower()}:{x.port}" for x in lines if x.protocol in ("modbus-tcp", "bacnet-ip")], "線路位址（同一個埠只能設一條線路，否則會互搶）")
    local = [x for x in lines if x.protocol == "bacnet-ip"]             # host 空白是自動選，同一個埠會撞在一起
    if any(not a.host and a.port == b.port and a is not b for a in local for b in local):
        raise ConfigError("兩條 BACnet 線路用同一個 port 時，每一條都要寫 host（本機的 IP）")
    return lines


def parse(d: dict, extra_templates: Path | None = None, folder: Path | None = None) -> Site:
    tpls = T.load_dir(T.BUILTIN_DIR, *([extra_templates] if extra_templates else []))
    s = d.get("site") or {}
    lines = parse_lines(d, folder)
    by = {x.id: x for x in lines}
    devs = []
    for i, x in enumerate(d.get("devices") or [], 1):
        did = str(_need(x, "id", f"第 {i} 台設備"))
        w = f"設備「{did}」"
        lid = str(_need(x, "line", w))
        if lid not in by:
            raise ConfigError(f"{w}：找不到線路「{lid}」")
        proto = by[lid].protocol
        inline = not x.get("template") and (proto != "modbus-tcp" or any(c.get("points") for c in x.get("circuits") or [x]))
        tid = "" if inline else str(_need(x, "template", w))
        unit = int(_need(x, "unit", w)) if proto == "modbus-tcp" else 0
        address = str(_need(x, "address", w)) if proto in ("bacnet-ip", "snmp") else ""
        if proto == "snmp" and not re.fullmatch(r"[A-Za-z0-9.-]+(:\d{1,5})?", address):
            raise ConfigError(f"{w}：address 要是 IP 或主機名稱，例如 192.168.1.60；不是 161 埠時寫 192.168.1.60:1161")
        if proto == "bacnet-ip" and not re.fullmatch(r"(\d+:)?\d+(\.\d+){3}(:\d+)?|\d+:(\d+|0x[0-9a-fA-F]+)", address):
            raise ConfigError(f"{w}：address 要是 IP（192.168.1.50）或「網路號碼:MAC」（2001:5）")
        if inline:
            tpl = T.Template(did, "自訂點位", 0, {}, protocol=proto)
        elif tid not in tpls:
            raise ConfigError(f"{w}：找不到電表範本「{tid}」，現有 {'、'.join(sorted(tpls))}")
        else:
            tpl = tpls[tid]
        if tpl.protocol != proto:
            raise ConfigError(f"{w}：範本「{tid}」是 {tpl.protocol} 用的，線路「{lid}」是 {proto}")
        if proto == "modbus-tcp" and not 1 <= unit <= 247:
            raise ConfigError(f"{w}：站號要在 1～247")
        key = T.REFS.get(proto, ("", ""))[1]
        tidy = (lambda v: str(v or "").strip().strip("/")) if proto in ("mqtt", "rest") else (lambda v: str(v or "").strip())
        dev = Device(did, str(x.get("name", did)), by[lid], unit, tpl, address, tidy(x.get(key)), str(x.get("time_column", "")).lower())
        for c in x.get("circuits") or [x]:
            ch = c.get("channel")
            pts = tpl.channel_points(int(ch), bool(c.get("three_phase"))) if ch else dict(tpl.points)
            if inline or proto != "modbus-tcp":
                pts |= T.device_points(proto, c.get("points") or {}, f"設備 {did}")
            if key:
                pts = {q: _fill(p, proto, tidy(c.get(key, dev.ref)), w) for q, p in pts.items()}
            if not pts and (inline or proto != "modbus-tcp"):
                raise ConfigError(f"{w} 沒有任何點位，請寫 points 或 template")
            if not pts:
                raise ConfigError(f"{w} 是多迴路電表，要在 circuits 逐一寫出 channel")
            for q in c.get("only", []):
                if q not in QUANTITIES:
                    raise ConfigError(f"{w}：only 裡的「{q}」不是量測代號")
            if c.get("only"):
                pts = {q: p for q, p in pts.items() if q in c["only"]}
                if not pts:
                    raise ConfigError(f"{w}：only 寫的量測項目，這個範本都沒有")
            role = c.get("role", default_role(pts))
            if role not in ("main", "branch", "sub", "info"):
                raise ConfigError(f"{w}：role 只能是 main、branch、sub、info")
            cid = str(c.get("id", did))
            if ":" in cid:
                raise ConfigError(f"迴路「{cid}」的 id 不能有冒號")
            dev.circuits.append(Circuit(cid, str(c.get("name", cid)), str(c.get("category", "未分類")),
                                        str(c.get("area", x.get("area", ""))), role, pts, dev, bool(c.get("unused")), bool(c.get("reverse_ok")), str(c.get("source_key", "")),
                                        str(c.get("path", x.get("path", "")) or ""), str(c.get("parent") or ""),
                                        str(c.get("equip") or ""), _checked(c, f"迴路「{cid}」"), str(c.get("note") or ""),
                                        clean_tag(c.get("tag"), f"迴路「{cid}」"), _labels(c.get("labels"), pts, f"迴路「{cid}」")))
        devs.append(dev)
    _uniq([x.id for x in devs], "設備")
    _uniq([f"{x.line.id} {x.where}" for x in devs if x.line.protocol in ("modbus-tcp", "bacnet-ip")], "同一條線路的設備位址")
    nodes = parse_nodes(d)
    _uniq([c.id for x in devs for c in x.circuits] + [n.id for n in nodes], "迴路或配電盤")
    if not devs:
        raise ConfigError("設定檔裡沒有任何設備")
    _check_parents([c for x in devs for c in x.circuits] + nodes)
    check_tags([c for x in devs for c in x.circuits], nodes)
    al = alerts.parse(d.get("alerts"), [f"{c.id}:{q}" for x in devs for c in x.circuits for q in c.points])
    ck = s.get("contract_kw")
    hours = s.get("work_hours", [8, 18])
    if not isinstance(hours, list) or len(hours) != 2 or not 0 <= float(hours[0]) < float(hours[1]) <= 24:
        raise ConfigError("site 的 work_hours 要寫成 [8, 18] 這種格式")
    trend = s.get("trend_min") or 15
    if trend not in TREND_MINS:
        raise ConfigError(f"site 的 trend_min 只能是 {'、'.join(map(str, TREND_MINS))}（分鐘）")
    keep = s.get("trend_max") or TREND_MAX
    if not isinstance(keep, int) or keep < 70_080:
        raise ConfigError("site 的 trend_max 要是整數，至少 70080（15 分鐘一筆的兩年），否則電費和月報會缺資料")
    floor_m2 = parse_floor_m2(s.get("floor_m2"))
    return Site(str(s.get("name", "未命名案場")), float(ck) if ck else None, float(s.get("carbon_factor", 0.467)),
                float(s.get("utc_offset_h", 8)), int(s.get("raw_days", 90)), lines, devs, bool(s.get("demo", False)),
                _dates(s, "holidays"), _dates(s, "workdays"), (float(hours[0]), float(hours[1])), tariff.parse(s.get("tariff")),
                al, backup.parse(d.get("backup")), hostclock.parse(d.get("clock")), str(s.get("report_by") or "")[:60], monthly_mail.parse(d.get("monthly_mail"), al),
                chiller.parse(d.get("chillers"), [c for x in devs for c in x.circuits]), weather.parse(d.get("weather"), [c for x in devs for c in x.circuits]), int(trend), keep, nodes,
                clean_title(s.get("title")), tariff.parse_changes(s.get("changes")), floor_m2)


def parse_floor_m2(v, where: str = "site 的 floor_m2") -> float | None:
    """全館面積（平方公尺）：選填；填了就要是大於 0、最多 10,000,000 的有限數字。"""
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ConfigError(f"{where}（全館面積）要是大於 0、最多 10,000,000 的數字")
    v = float(v)
    if not math.isfinite(v) or v <= 0 or v > MAX_FLOOR_M2:
        raise ConfigError(f"{where}（全館面積）要是大於 0、最多 10,000,000 的數字")
    return v


def default_role(points) -> str:
    """設定檔沒寫 role 時的角色。改這裡會讓現有案場的總用電突然改變。"""
    return "branch" if "power_kw" in points else "info"


def load(path: str | Path) -> Site:
    p = Path(path)
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise ConfigError(f"找不到案場設定檔 {p}") from None
    except yaml.YAMLError as e:
        raise ConfigError(f"案場設定檔 {p.name} 格式有誤：{e}") from e
    try:
        return parse(d, p.parent / "templates", p.parent)
    except (TypeError, AttributeError, ValueError) as e:
        if isinstance(e, ConfigError):
            raise
        raise ConfigError(f"案場設定檔 {p.name} 有欄位格式不對：{e}") from e
