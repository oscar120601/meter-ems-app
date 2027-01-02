"""點位匯入的規則：範本有哪些欄位、每一列對不對、和現有設備差在哪裡、怎麼加進設定精靈。

一列是一個 dict：{"s": 哪一張工作表, "n": 在檔案的第幾列, "v": {欄位: 文字}}，另外可能有
auto（程式整理出來的連線）、upd（已經有的設備，要用新的內容）、keep（舊對照表的代號）。
畫面、Excel、舊對照表和掃描結果都轉成這種列，走同一個 check()，所以規則只有這一份。
沒有寫進設定檔以前，這裡只算、不存。
"""
from __future__ import annotations

import copy
import re
import unicodedata
from collections import Counter

from . import config, finder, importers, units
from . import templates as T
from .files import strip_login
from .quantities import QUANTITIES

SHEETS = {"site": "案場", "line": "1 連線", "meter": "2 電表", "point": "3 其他點位", "board": "配電盤"}
MODBUS = "modbus-tcp"
# 名稱 → (通訊格式, 資料庫種類, 預設連接埠, 新連線的代號開頭)
PROTO = {
    "Modbus（閘道器或網路電表）": (MODBUS, "", 502, "GW"), "BACnet/IP": ("bacnet-ip", "", 47808, "BAC"), "OPC UA": ("opc-ua", "", 4840, "OPC"),
    "MQTT": ("mqtt", "", 1883, "MQ"), "SNMP": ("snmp", "", 161, "SNMP"), "REST API": ("rest", "", 0, "API"),
    "資料庫（SQL Server）": ("database", "sqlserver", 1433, "DB"), "資料庫（PostgreSQL）": ("database", "postgresql", 5432, "DB"),
    "資料庫（MySQL／MariaDB）": ("database", "mysql", 3306, "DB"), "資料庫（SQLite 檔案）": ("database", "sqlite", 0, "DB"),
}
PROTO_WORDS = (("modbus", 0), ("bacnet", 1), ("opc", 2), ("mqtt", 3), ("snmp", 4), ("rest", 5), ("http", 5), ("sqlite", 9), ("postgres", 7), ("mysql", 8), ("maria", 8), ("sqlserver", 6), ("mssql", 6))
ROLES = {"分路": "branch", "總表": "main", "已含在其他迴路": "sub", "不算用電": "info"}
CATS = ["空調", "照明", "插座", "動力", "給水", "瓦斯", "環境", "其他"]
STYLES = ["手冊從 0 開始數", "手冊從 1 開始數", "五位數，例如 40001", "十六進位，例如 0x0100"]
FUNCS = ["3（最常見）", "4（輸入暫存器）", "1（開關狀態）", "2（輸入開關）"]
UNSURE = "不確定，匯入後試讀"
TYPES = {"浮點數 32 位元": "f32", "整數 16 位元（不含負數）": "u16", "整數 16 位元（含負數）": "i16", "整數 32 位元（不含負數）": "u32", "整數 32 位元（含負數）": "i32",
         "浮點數 64 位元": "f64", "整數 64 位元（不含負數）": "u64", "整數 64 位元（含負數）": "i64", "BCD 16 位元": "bcd16", "BCD 32 位元": "bcd32", UNSURE: ""}
TYPE_WORDS = {"float": "f32", "float32": "f32", "real": "f32", "single": "f32", "uint16": "u16", "word": "u16", "int16": "i16", "short": "i16", "uint32": "u32", "dword": "u32", "int32": "i32", "dint": "i32",
              "float64": "f64", "double": "f64", "uint64": "u64", "int64": "i64"}
ORDERS = {"ABCD（一般）": "ABCD", "CDAB（低字組在前）": "CDAB", "BADC": "BADC", "DCBA（全部相反）": "DCBA", UNSURE: ""}
TRENDS = {"5 分鐘": 5, "15 分鐘": 15, "30 分鐘": 30, "1 小時": 60}
WIRES = {"單相": False, "三相": True}
NO_UNIT = "（沒有單位）"
MAX_TEXT = 4000

# (欄位, 必填, 欄寬, 提示)
_WHO = [("用途", 0, 16, "空白是「分路」。整棟的總表選「總表」，避免重複計算。水表、感測器不用選。"), ("上層", 0, 20, "電從哪一個電表或配電盤來，填它的點名或名稱。不知道就空白，匯入後會列在「上層待確認」。"),
        ("設備", 0, 22, "屬於哪一套設備，用 / 分層，例如：冰水系統/1 號冰水主機。"), ("確認狀態", 0, 14, "上層關係查到什麼程度。"), ("備註", 0, 30, "例如上層是看線號確認的。會顯示在用電階層。")]
FIELDS = {
    "site": [("案場名稱", 1, 30, "畫面左上角和報表會用到。"), ("契約容量（kW）", 0, 20, "不知道就空白。"), ("趨勢多久記一筆", 0, 20, "空白是 15 分鐘。每個點位最多存 315,360 筆，間隔越長存得越久。")],
    "line": [("連線名稱", 1, 18, "自己取一個好認的名字，例如「B1 閘道器」。後面兩張工作表會用到同一個名字。"), ("通訊格式", 1, 30, "從選單選。接 RS-485 電表的閘道器選 Modbus。"),
             ("IP 位址或網址", 0, 30, "閘道器或伺服器的位址，例如 192.168.1.10；REST API 填網址。BACnet 和 SNMP 空白，設備的 IP 填在「3 其他點位」。"),
             ("連接埠", 0, 12, "空白就用常見的預設值，例如 Modbus 是 502。閘道器有好幾個 RS-485 埠時，每個埠填一列。"), ("資料庫名稱", 0, 18, "只有資料庫要填。SQLite 填檔案路徑。"),
             ("讀取間隔（秒）", 0, 16, "空白是 60 秒。"), ("備註", 0, 30, "只給填表的人看，不會匯入。")],
    "meter": [("連線", 1, 18, "要和「1 連線」的連線名稱相同，可以從選單選。"), ("站號", 1, 10, "電表面板上設定的 Modbus 站號，1 到 247。"), ("型號", 1, 30, "從選單選。選單沒有的型號直接打字，匯入時會再問你。"),
              ("迴路名稱", 1, 28, "畫面和報表上看到的名稱，例如「冰水主機 1」。"), ("第幾迴路", 0, 12, "只有多迴路電表要填，1 到 24。一個迴路一列，站號相同。"), ("接線", 0, 10, "只有多迴路電表要填，空白是單相。三相填該組第一個，例如 1、4、7。"),
              ("點名", 0, 20, "圖面或盤面上的代號，只能用英文、數字和 . _ - # / :，全案場不能重複。可以空白。"), ("分類", 0, 12, "空白會照名稱自動判斷。"), ("位置", 0, 18, "例如 B1 機房，或用 / 分層：A 棟/B1F/機房。"), *_WHO],
    "point": [("連線", 1, 18, "要和「1 連線」的連線名稱相同，可以從選單選。"), ("站號或設備 IP", 0, 20, "Modbus 填站號；BACnet、SNMP 填設備的 IP。其他格式空白。"), ("設備名稱", 1, 24, "同一台設備的每一列要寫一樣。"),
              ("迴路名稱", 0, 20, "空白就用設備名稱。同一台有兩個相同項目時，用不同名稱分開。"), ("量測項目", 1, 20, "從選單選。"), ("單位", 1, 24, "選設備上寫的單位，程式會自己換算，不用自己算。"),
              ("點位位址", 1, 30, "Modbus：暫存器位址。BACnet：analog-input:3。OPC UA：節點。MQTT：主題。SNMP：OID。REST：網址後面的路徑。資料庫：SELECT 查詢。"),
              ("內容裡的欄位", 0, 24, "MQTT、REST 收到 JSON 時填位置，例如 power.total。資料庫填查詢結果的欄位名稱。其他格式空白。"), ("篩選條件", 0, 20, "只有資料庫用。好幾個點放在同一個查詢時，填要取哪一筆，例如 tag=CH1_KW。"),
              ("位址寫法", 0, 26, "只有 Modbus 要選。看手冊的位址是怎麼寫的。"), ("功能碼", 0, 18, "只有 Modbus 用。空白是 3。"), ("資料型別", 0, 28, "只有 Modbus 用。不知道就選「不確定，匯入後試讀」。"),
              ("字組順序", 0, 24, "32 位元以上才有差別。不知道就選「不確定，匯入後試讀」。"), ("倍率", 0, 10, "手冊寫「×0.1」就填 0.1。空白是 1。單位換算不用填在這裡。"),
              ("點名", 0, 22, "這個點位的代號，例如 CH1.CHWS_T，全案場不能重複。可以空白。"), ("描述名稱", 0, 26, "給人看的名稱。空白就用「迴路名稱＋量測項目」。"), ("分類", 0, 12, "空白會自動判斷。"), ("位置", 0, 18, "例如 B1 機房。"), *_WHO],
    "board": [("名稱", 1, 24, "沒有裝電表的配電盤。中間隔著這種盤時才需要填。"), ("點名", 0, 20, "圖面上的代號，全案場不能重複。可以空白。"), *_WHO[1:2], *_WHO[3:]],
}
NAMES = {s: [f[0] for f in fs] for s, fs in FIELDS.items()}
QNAMES = {q.name: q.id for q in QUANTITIES.values() if q.id != "calc"}
QWORDS = {"電壓": "voltage_ll", "電流": "current_avg", "最大需量": "demand_max_kw", "水位百分比": "water_level_pct", "水質 ph": "water_ph", "水質導電度": "conductivity_uscm", "co₂": "co2_ppm", "co2": "co2_ppm", "二氧化碳": "co2_ppm",
          "瓦斯量": "gas_m3", "壓縮空氣量": "air_nm3", "運轉時數": "run_hours", "用電量": "energy_kwh", "度數": "energy_kwh", "累積用電": "energy_kwh", "用水量": "water_m3", "露點溫度": "dewpoint_c", "用電度數": "energy_kwh", "累積用電度數": "energy_kwh", "濕度": "humidity_pct", "功率": "power_kw", "功率因數": "pf"}
_UNIT_NAMES: dict[str, dict[str, str]] = {dim: {u.name or NO_UNIT: u.id for u in us.values()} for dim, us in units.UNITS.items()}
WRITES = {"點位位址": ("address", "object", "node", "topic", "url", "query", "oid"), "內容裡的欄位": ("path", "column"), "篩選條件": ("where",), "功能碼": ("function",), "資料型別": ("type",), "字組順序": ("word_order",)}      # 欄位 → 設定檔裡的寫法


def squash(text) -> str:
    """比對名稱用：全形半形、大小寫、空白都不管。"""
    return re.sub(r"[\s_]+", "", units.tidy(text)).lower()


_Q = {**{squash(k): v for k, v in QWORDS.items()}, **{squash(k): v for k, v in QNAMES.items()}, **{squash(k): k for k in QUANTITIES if k != "calc"}}


def pick(text: str, table) -> str | None:
    """選單欄位：完全相同，或只是空白、大小寫、全形不同。"""
    if text in table:
        return text
    k = squash(text)
    return next((x for x in table if squash(x) == k), None)


def proto_of(text: str) -> str | None:
    if got := pick(text, PROTO):
        return got
    k = squash(text).replace("-", "").replace("/", "")
    hits = {i for w, i in PROTO_WORDS if w in k}
    return list(PROTO)[hits.pop()] if len(hits) == 1 else None


def unit_of(text: str, dim: str) -> tuple[str | None, str]:
    """單位代號和要請人核對的提醒。選單上的「kWh（度，電）」這種寫法，括號前面認得就算。"""
    if text in ("-", "無", NO_UNIT, "沒有單位"):
        return (units.standard(dim).id, "") if dim == "none" else (None, "")
    if text in _UNIT_NAMES[dim]:
        return _UNIT_NAMES[dim][text], ""
    uid, note = units.find(text, dim)
    if uid is None and (base := re.sub(r"\(.*?\)|溫差", "", units.tidy(text))) != units.tidy(text) and base:
        uid, note = units.find(base, dim)
    return uid, note if uid is not None or units.doubtful(text) else ""


def guess(name: str, unit: str) -> str:
    """從名稱猜量測項目。「冰水出水流量」先對到冰水出水溫度，單位是 LPM 就再往下找。"""
    n = re.sub(r"([a-z]{2})([A-Z][a-z])", r"\1 \2", name).replace("_", " ").lower()
    if (q := _Q.get(re.sub(r"^(累積|累計|總)", "", squash(name)))):
        return q
    hits = [q for w, q in finder.WORDS if q and re.search(w, n)]
    if "energy_kwh" in hits and re.search(r"反向|逆送|售電|export|reverse|\brev\b", n):
        hits.insert(0, "energy_rev_kwh")
    return next((q for q in hits if unit and unit_of(unit, QUANTITIES[q].dim)[0]), hits[0] if hits else "")


_SURE = ((r"(台達|delta)?(dpm-?)?c530", "dpm-c530"), (r"(台達|delta)?(dpm-?)?ma3222", "dpm-ma3222"), (r"(ab|allen-?bradley)?powermonitor-?1000", "powermonitor-1000"), (r"(宇田)?(eyc)?ths307", "eyc-ths307"))


def model_of(text: str, tpls: dict) -> tuple[str | None, bool]:
    """(範本代號, 是不是確定)。只有部分相符的，例如 DPM-C530A，要請人確認，不能默默當成 DPM-C530。"""
    k = squash(text)
    for t in tpls.values():
        if k and k in (squash(t.name), squash(t.id)):
            return t.id, True
    for rx, tid in _SURE:
        if re.fullmatch(rx, k) and tid in tpls:
            return tid, True
    tid = importers.guess_template(units.tidy(text)) if k else None
    return (tid, False) if tid in tpls else (None, False)


def address(text: str, style: str) -> tuple[int | None, int | None]:
    """手冊上的位址 → (從 0 起算的位址, 功能碼)。五位數的寫法本身就帶功能碼。"""
    t = re.sub(r"(?<=\d)\.0+$", "", text.strip())
    if m := re.fullmatch(r"0[xX]([0-9a-fA-F]{1,4})", t):
        return int(m[1], 16), None
    if style == STYLES[3]:
        m = re.fullmatch(r"([0-9a-fA-F]{1,4})[hH]?", t)
        return (int(m[1], 16) if m else None), None
    if not re.fullmatch(r"\d{1,6}", t):
        return None, None
    n = int(t)
    if style == STYLES[2]:
        m = re.fullmatch(r"([0134])(\d{4,5})", t)
        ok = m and 1 <= int(m[2]) <= 65536
        return (int(m[2]) - 1, {"0": 1, "1": 2, "3": 4, "4": 3}[m[1]]) if ok else (None, None)
    if style == STYLES[1]:
        return (n - 1 if 1 <= n <= 65536 else None), None
    return (n if n <= 65535 else None), None


def _number(text: str) -> float | None:
    try:
        v = float(text.replace(",", ""))
    except ValueError:
        return None
    return v if abs(v) < 1e15 else None


def _int(text: str, lo: int, hi: int) -> int | None:
    v = _number(text)
    return int(v) if v is not None and v == int(v) and lo <= v <= hi else None


def plain(v) -> str:
    """數字寫成人看得懂的樣子：1.0 → 1，0.1 → 0.1。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, float):
        return str(int(v)) if v == int(v) and abs(v) < 1e15 else f"{v:.12g}"
    return str(v).strip()


def kind_of(line: dict) -> str:
    """設定檔裡的連線 → 範本上的通訊格式名稱。"""
    p, t = line.get("protocol") or MODBUS, str(line.get("type") or "")
    return next(n for n, x in PROTO.items() if x[0] == p and x[1] in (t, ""))


# ---------------------------------------------------------------- 現在的設定 → 列
class Now:
    """設定精靈現在的內容，整理成可以比對的樣子。"""

    def __init__(self, now: dict, tpls: dict):
        self.site, self.lines, self.devices, self.nodes = (copy.deepcopy(now.get(k) or ({} if k == "site" else [])) for k in ("site", "lines", "devices", "nodes"))
        self.tpls, self.used = tpls, {str(x) for x in now.get("used") or []}
        same = Counter(str(x.get("name") or x["id"]) for x in self.lines)
        self.line_name = {x["id"]: n if same[n := str(x.get("name") or x["id"])] == 1 else f"{n}（{x['id']}）" for x in self.lines}
        self.line_by = {x["id"]: x for x in self.lines}
        self.dev_by = {x["id"]: x for x in self.devices}
        self.items = [(d, c) for d in self.devices for c in d.get("circuits") or [d]]          # 每個迴路
        self.name = {c["id"]: str(c.get("name") or d.get("name") or c["id"]) for d, c in self.items} | {n["id"]: str(n.get("name") or n["id"]) for n in self.nodes}
        self.tag = {c["id"]: str(c.get("tag") or c["id"]) for _, c in self.items} | {n["id"]: str(n.get("tag") or n["id"]) for n in self.nodes}
        self.many = Counter(self.name.values())
        self.used |= {str(x["id"]) for x in [*self.lines, *self.devices, *self.nodes, *(c for _, c in self.items)]}
        self.left: list[str] = []                   # 不能用範本表示的設備
        self.rows = self._rows()

    def proto(self, d: dict) -> str:
        return (self.line_by.get(d.get("line")) or {}).get("protocol") or MODBUS

    def _who(self, c: dict, d: dict, power: bool = True) -> dict:
        up = str(c.get("parent") or "")
        role = c.get("role") or c.get("role_now") or "branch"
        return {"分類": c.get("category"), "位置": c.get("path") or c.get("area") or (d.get("path") or d.get("area") if c is not d else ""), "用途": next(n for n, r in ROLES.items() if r == role) if power or (c.get("role") or "branch") != "branch" else "",
                "上層": "" if not up else self.name[up] if up in self.name and self.many[self.name[up]] == 1 else self.tag.get(up, up), "設備": c.get("equip"), "確認狀態": c.get("check"), "備註": c.get("note")}

    def _rows(self) -> list[dict]:
        out = []
        put = lambda s, v, **ref: out.append({"s": s, "n": 0, "v": {k: plain(x) for k, x in v.items() if x not in (None, "")}, "ref": ref})
        s = self.site
        if s.get("name"):
            put("site", {"案場名稱": s["name"], "契約容量（kW）": s.get("contract_kw"), "趨勢多久記一筆": next(n for n, m in TRENDS.items() if m == (s.get("trend_min") or 15))}, id="")
        for x in self.lines:
            put("line", {"連線名稱": self.line_name[x["id"]], "通訊格式": kind_of(x), "IP 位址或網址": strip_login(plain(x.get("host"))), "連接埠": x.get("port"), "資料庫名稱": x.get("database"), "讀取間隔（秒）": x.get("interval_s") or 60}, id=x["id"])
        for n in self.nodes:
            put("board", {"名稱": self.name[n["id"]], "點名": self.tag[n["id"]], **{k: v for k, v in self._who(n, n).items() if k in ("上層", "確認狀態", "備註")}}, id=n["id"])
        for d, c in self.items:
            p, line = self.proto(d), self.line_name.get(d.get("line"), "")
            if p == MODBUS and d.get("template"):
                t = self.tpls.get(d["template"])
                ch = c.get("channel")
                put("meter", {"連線": line, "站號": d.get("unit"), "型號": t.name if t else d["template"], "迴路名稱": self.name[c["id"]], "第幾迴路": ch, "接線": ("三相" if c.get("three_phase") else "單相") if ch else "", "點名": self.tag[c["id"]],
                              **self._who(c, d, not t or bool(t.channels) or bool({"power_kw", "energy_kwh"} & set(t.points)))}, dev=d["id"], id=c["id"])
                continue
            if d.get("template") and not c.get("points"):
                self.left.append(self.name[c["id"]])
            for q, spec in (c.get("points") or {}).items():
                if q in QUANTITIES:
                    put("point", self._point(d, c, q, spec, p, line), dev=d["id"], id=c["id"], q=q)
        return out

    def _point(self, d: dict, c: dict, q: str, x: dict, p: str, line: str) -> dict:
        m, dev, name = QUANTITIES[q], str(d.get("name") or d["id"]), self.name[c["id"]]
        have = units.UNITS[m.dim]
        u = have.get(x.get("unit") or "") or units.standard(m.dim)
        attr, key = T.REFS.get(p, ("", ""))
        at = str(x.get(attr) or (f"{{{key}}}" if attr else ""))
        base = str(c.get(key) or d.get(key) or "")
        at = at.replace(f"{{{key}}}", base.strip().strip("/") if p in ("mqtt", "rest") else base) if attr else at
        fn = x.get("function") or 3
        where = {"bacnet-ip": lambda: {"點位位址": str(x.get("object", "")).replace(",", ":").replace(" ", "")}, "snmp": lambda: {"點位位址": str(x.get("oid", ""))},
                 "opc-ua": lambda: {"點位位址": at}, "mqtt": lambda: {"點位位址": at, "內容裡的欄位": x.get("path")}, "rest": lambda: {"點位位址": at, "內容裡的欄位": x.get("path")},
                 "database": lambda: {"點位位址": at, "內容裡的欄位": x.get("column"), "篩選條件": "、".join(f"{k}={v}" for k, v in (x.get("where") or {}).items())},
                 MODBUS: lambda: {"點位位址": x.get("address"), "位址寫法": STYLES[0], "功能碼": next(f for f in FUNCS if f[0] == str(fn)), **({} if fn < 3 else {
                     "資料型別": next((n for n, t in TYPES.items() if t == x.get("type")), ""), "字組順序": next(n for n, o in ORDERS.items() if o == (x.get("word_order") or "ABCD"))})}}[p]()
        lb = (c.get("labels") or {}).get(q) or {}
        power = bool({"power_kw", "energy_kwh"} & set(c.get("points") or {}))
        return {"連線": line, "站號或設備 IP": d.get("unit") if p == MODBUS else d.get("address"), "設備名稱": dev, "迴路名稱": "" if name == dev else name, "量測項目": m.name, "單位": u.name or NO_UNIT, **where,
                "倍率": x["scale"] if x.get("scale") not in (None, 1) else "", "點名": lb.get("tag") or f"{self.tag[c['id']]}:{q}", "描述名稱": lb.get("name"), **self._who(c, d, power)}


# ---------------------------------------------------------------- 檢查
def _opts(tpls: dict, lines: list[str]) -> dict:
    """畫面上的選單。單位依量測項目分開列。"""
    return {"通訊格式": list(PROTO), "型號": [t.name for t in tpls.values() if t.protocol == MODBUS], "分類": CATS, "用途": list(ROLES), "量測項目": list(QNAMES), "位址寫法": STYLES, "功能碼": FUNCS, "資料型別": list(TYPES), "字組順序": list(ORDERS),
            "接線": list(WIRES), "確認狀態": [x for x in config.CHECKS if x], "趨勢多久記一筆": list(TRENDS), "連線": lines, "單位": {n: list(_UNIT_NAMES[QUANTITIES[q].dim]) for n, q in QNAMES.items()}}


class Check:
    """檢查全部的列。結果放在 out：和 rows 一樣長，每一列一種狀態，不會少算任何一列。"""

    def __init__(self, rows: list[dict], now: dict, tpls: dict, here: bool = True, keep_kw: str = ""):
        self.keep_kw = keep_kw                      # 契約容量不能在這裡改的原因
        self.now, self.tpls, self.here = Now(now, tpls), tpls, here
        self.rows = [{**r, "v": {k: unicodedata.normalize("NFC", str(x)).strip()[:MAX_TEXT] for k, x in (r.get("v") or {}).items() if k in NAMES[r["s"]] and str(x or "").strip()}} for r in rows]
        self.said = [dict(r["v"]) for r in self.rows]                                      # 人填的原文，下面檢查時會整理 rows
        self.out = [{"issues": [], "diff": [], "have": None, "p": {}} for _ in rows]      # p：看懂之後的內容
        self.lines: dict[str, dict] = {}            # 連線名稱（整理過）→ {"id" 或 "row", "kind", "bad"}
        for lid, n in self.now.line_name.items():
            self.lines[squash(n)] = {"id": lid, "kind": kind_of(self.now.line_by[lid]), "bad": False, "name": n}
        self.old = {}                               # 現有的：各種找法 → 列
        self.old_tag = {}
        for r in self.now.rows:
            for k in self._keys(r):
                self.old.setdefault(k, r)
            if t := r["v"].get("點名"):
                self.old_tag.setdefault(t.lower(), r)
        self.first: dict = {}
        for s in ("site", "line", "board", "meter", "point"):
            for i, r in enumerate(self.rows):
                if r["s"] == s:
                    self._required(i)
                    getattr(self, f"_{s}")(i, r["v"], self.out[i]["p"])
        self._tags()
        self._parents()
        for i, r in enumerate(self.rows):
            self._settle(i, r)

    # ---------- 工具 ----------
    def add(self, i: int, lvl: str, f: str, msg: str, key: str = "", need: bool = False, guess: str = "") -> None:
        """key 相同的是同一種問題，畫面可以一次改完；need 是要人確認的，guess 是先猜的內容。"""
        self.out[i]["issues"].append({"lvl": lvl, "f": f, "msg": msg, **({"key": f"{f}|{key}"} if key else {}), **({"need": True, "guess": guess} if need else {})})

    def err(self, i: int, f: str, msg: str, key: str = "") -> None:
        self.add(i, "err", f, msg, key)

    def _required(self, i: int) -> None:
        r = self.rows[i]
        for f, must, *_ in FIELDS[r["s"]]:
            if must and not r["v"].get(f) and not (f == "單位" and QUANTITIES.get(_Q.get(squash(r["v"].get("量測項目", ""))), QUANTITIES["power_kw"]).dim == "none"):
                self.err(i, f, f"「{f}」是空的", "空白" if f in ("連線", "型號", "量測項目", "單位", "通訊格式") else "")

    def _choice(self, i: int, f: str, table) -> str | None:
        v = self.rows[i]["v"].get(f)
        if not v:
            return None
        if (got := pick(v, table)) is None:
            self.err(i, f, f"「{v}」不在選單裡", v)
        return got

    def _once(self, i: int, key: tuple, f: str, msg) -> bool:
        """同一件事寫了兩次。只有第一次的算數。"""
        j = self.first.setdefault(key, i)
        if j != i:
            self.err(i, f, msg(f"第 {self.rows[j]['n']} 列" if self.rows[j]["s"] == self.rows[i]["s"] else f"「{SHEETS[self.rows[j]['s']]}」第 {self.rows[j]['n']} 列"))
        return j == i

    def _keys(self, r: dict) -> list[tuple]:
        """現有的列用什麼找：連線＋站號＋迴路。"""
        v, ref = r["v"], r["ref"]
        if r["s"] == "site":
            return [("site",)]
        if r["s"] == "line":
            x = self.now.line_by[ref["id"]]
            p = x.get("protocol") or MODBUS
            return [("line", squash(v["連線名稱"])), *([("at", str(x.get("host") or "").lower(), int(x.get("port") or config.PORTS[p]))] if p in (MODBUS, "bacnet-ip") and (x.get("host") or p == "bacnet-ip") else [])]
        if r["s"] == "board":
            return [("board", squash(v["名稱"]))]
        d = self.now.dev_by[ref["dev"]]
        if r["s"] == "meter":
            return [("meter", d["line"], str(d.get("unit")), v.get("第幾迴路", ""))]
        return [("point", d["line"], self._where(v.get("站號或設備 IP", "")) or squash(d.get("name") or d["id"]), squash(self.now.name[ref["id"]]), ref["q"])]

    @staticmethod
    def _where(text: str) -> str:
        return re.sub(r"\s+", "", text).lower().removesuffix(":47808").removesuffix(":161")

    # ---------- 各張工作表 ----------
    def _site(self, i: int, v: dict, p: dict) -> None:
        self._once(i, ("site",), "案場名稱", lambda w: f"案場只能填一列，{w}已經有了")
        self.out[i]["have"] = self.old.get(("site",))
        if len(v.get("案場名稱", "")) > 60:
            self.err(i, "案場名稱", "案場名稱最多 60 個字")
        if t := v.get("契約容量（kW）"):
            p["contract"] = _number(t)
            if p["contract"] is None or p["contract"] <= 0:
                self.err(i, "契約容量（kW）", f"契約容量「{t}」不是大於 0 的數字")
            elif self.keep_kw and p["contract"] != _number(plain(self.now.site.get("contract_kw") or 0)):
                self.err(i, "契約容量（kW）", self.keep_kw)
        if t := v.get("趨勢多久記一筆"):
            p["trend"] = TRENDS.get(pick(t, TRENDS) or "") or (int(t) if t in ("5", "15", "30", "60") else None)
            if not p["trend"]:
                self.err(i, "趨勢多久記一筆", f"「{t}」不在選單裡", t)

    def _line(self, i: int, v: dict, p: dict) -> None:
        name, kind = v.get("連線名稱", ""), proto_of(v["通訊格式"]) if v.get("通訊格式") else None
        if v.get("通訊格式") and not kind:
            self.err(i, "通訊格式", f"「{v['通訊格式']}」不在選單裡", v["通訊格式"])
        p["kind"] = kind
        fmt, db, port0, _ = PROTO.get(kind, ("", "", 0, ""))
        if len(name) > 60:
            self.err(i, "連線名稱", "連線名稱最多 60 個字")
        if t := v.get("連接埠"):
            p["port"] = _int(t, 1, 65535)
            if p["port"] is None:
                self.err(i, "連接埠", f"連接埠「{t}」要在 1 到 65535 之間")
        if t := v.get("讀取間隔（秒）"):
            p["interval"] = _number(t)
            if p["interval"] is None or not 1 <= p["interval"] <= 86400:
                self.err(i, "讀取間隔（秒）", f"讀取間隔「{t}」要是 1 到 86400 的數字")
        host = v.get("IP 位址或網址", "")
        port = p.get("port") or port0
        hit = self.old.get(("line", squash(name))) if name else None
        at = ("at", host.lower(), port) if fmt in (MODBUS, "bacnet-ip") and (host or fmt == "bacnet-ip") else None
        hit = hit or (self.old.get(at) if at else None)
        if hit:
            self.out[i]["have"] = hit
            if kind and kind != hit["v"]["通訊格式"]:
                self.err(i, "通訊格式", f"軟體裡的「{hit['v']['連線名稱']}」是 {hit['v']['通訊格式'].split('（')[0]}，不能改通訊格式。請換一個連線名稱")
        elif kind and not host and fmt not in ("bacnet-ip", "snmp") and db != "sqlite":
            self.add(i, "warn", "IP 位址或網址", "還沒有填網址，加入後要在「連線」補上" if fmt == "rest" else "還沒有填 IP，加入後要在「連線」補上")
        if host and re.search(r"\s", host):
            self.err(i, "IP 位址或網址", "IP 或網址裡不能有空白")
        elif fmt == "rest" and host and not re.match(r"https?://[^/]", host):
            self.err(i, "IP 位址或網址", "REST API 要從 http:// 或 https:// 開始寫")
        elif host and "://" in host and fmt not in ("rest", "opc-ua"):
            self.err(i, "IP 位址或網址", "這裡只填 IP，不用寫 http://")
        elif fmt == "opc-ua" and "://" in host and not host.startswith("opc.tcp://"):
            self.err(i, "IP 位址或網址", "OPC UA 要寫 IP，或從 opc.tcp:// 開始的完整位址")
        if fmt == "database" and not v.get("資料庫名稱") and not hit:
            self.err(i, "資料庫名稱", "要填檔案路徑" if db == "sqlite" else "要填資料庫名稱")
        if db == "sqlite" and not self.here and not hit:
            self.err(i, "通訊格式", "SQLite 檔案只能在執行這套系統的那台電腦上設定")
        if at:
            self._once(i, at, "連接埠", lambda w: f"IP 和連接埠跟{w}相同，同一個埠只能有一條連線")
        if name:
            self._once(i, ("line", squash(name)), "連線名稱", lambda w: f"連線名稱和{w}相同，請換一個名稱")
            if self.first[("line", squash(name))] == i:
                self.lines[squash(name)] = {"id": hit["ref"]["id"] if hit else None, "row": i, "kind": kind or "", "bad": any(x["lvl"] == "err" for x in self.out[i]["issues"]), "name": name}

    def _on(self, i: int, v: dict, modbus: bool) -> dict | None:
        """這一列的連線。"""
        t = v.get("連線", "")
        if not t:
            return None
        ln = self.lines.get(squash(t))
        if ln is None:
            near = next((x["name"] for x in self.lines.values() if len(x["name"]) > 2 and len(x["name"]) == len(t) and sum(a != b for a, b in zip(x["name"], t)) == 1), "")
            self.add(i, "err", "連線", f"「1 連線」裡沒有「{t}」" + (f"，是不是「{near}」？" if near else ""), t)
            self.out[i]["issues"][-1]["guess"] = near
            return None
        if ln["bad"]:
            self.err(i, "連線", f"「{t}」這條連線還沒有改好，請先改「1 連線」第 {self.rows[ln['row']]['n']} 列")
            return None
        if modbus and ln["kind"] and PROTO[ln["kind"]][0] != MODBUS:
            self.err(i, "連線", f"「{t}」是 {ln['kind'].split('（')[0]}，「2 電表」只能放 Modbus 電表。請改填在「3 其他點位」")
            return None
        return ln

    def _line_key(self, ln: dict):
        return ln["id"] or f"row{ln['row']}"

    def _common(self, i: int, v: dict, p: dict) -> None:
        if v.get("分類") and v["分類"] not in CATS and v["分類"] not in {c.get("category") for _, c in self.now.items}:
            self.add(i, "info", "分類", f"「{v['分類']}」不是常用的分類，會自己成為一類")
        if r := {"main": "總表", "branch": "分路", "sub": "已含在其他迴路", "info": "不算用電"}.get(v.get("用途", "").lower()):
            v["用途"] = r
        if got := self._choice(i, "用途", ROLES):
            p["role"] = ROLES[got]
        p["check"] = self._choice(i, "確認狀態", [x for x in config.CHECKS if x])
        for f in ("迴路名稱", "設備名稱", "描述名稱", "名稱"):
            if v.get(f):
                v[f] = config.spaces(v[f])
            if e := config.name_error(v.get(f, ""), config.MAX_NAME):
                self.err(i, f, f"「{f}」{e}")
        for f, n in (("位置", 120), ("設備", 120), ("備註", 200)):
            if len(v.get(f, "")) > n:
                self.err(i, f, f"「{f}」最多 {n} 個字")
        if (t := v.get("點名")) and not config.TAG.fullmatch(t):
            self.err(i, "點名", f"點名「{t[:70]}」只能用英文、數字和 . _ - # / :，最多 64 個字")

    def _board(self, i: int, v: dict, p: dict) -> None:
        self._common(i, v, p)
        if n := v.get("名稱"):
            self._once(i, ("board", squash(n)), "名稱", lambda w: f"和{w}同名")
        hit = self.old_tag.get(v.get("點名", "").lower())
        hit = hit if hit and hit["s"] == "board" else self.old.get(("board", squash(v.get("名稱", ""))))
        self.out[i]["have"] = hit

    def _unit_no(self, i: int, f: str, t: str) -> int | None:
        n = _int(t, 1, 247)
        if t and n is None:
            self.err(i, f, f"站號「{t}」要在 1 到 247 之間")
        return n

    def _meter(self, i: int, v: dict, p: dict) -> None:
        self._common(i, v, p)
        ln, unit = self._on(i, v, True), self._unit_no(i, "站號", v.get("站號", ""))
        tid = None
        if t := v.get("型號"):
            tid, sure = model_of(t, self.tpls)
            if not tid:
                self.err(i, "型號", f"還不認得「{t}」這個型號", t)
            elif not sure:
                self.add(i, "warn", "型號", f"清單寫的是「{t}」，先當成「{self.tpls[tid].name}」，請確認", t, True, self.tpls[tid].name)
        tpl, ch = self.tpls.get(tid), None
        if tpl and tpl.channels:
            n, size = tpl.channels["count"], tpl.channels["group_size"]
            t = said = v.get("第幾迴路", "")
            ch = _int(t, 1, n)
            if m := re.fullmatch(r"([ABab]?\d{1,2})\s*[~～]\s*[ABab]?\d{1,2}", t):       # A1～A3：三相，從第一個算
                t = m[1]
                v.setdefault("接線", "三相")
                ch = _int(t, 1, n)
            if ch is None and (m := re.fullmatch(r"([ABab])\s*(\d{1,2})", t)) and n == 24 and 1 <= int(m[2]) <= 12:
                ch = int(m[2]) + (12 if m[1] in "Bb" else 0)
            if ch is None and (m := re.fullmatch(r"[\w.]+\s*-\s*(\d{1,2})", t)):       # 「幾之幾」：3-12 是第 12 路
                ch = _int(m[1], 1, n)
            if ch is None:
                self.err(i, "第幾迴路", f"第幾迴路「{said}」要在 1 到 {n} 之間" if said else "這是多迴路電表，要填是第幾迴路")
            if w := next((w for w in WIRES if v.get("接線", "").startswith(w)), None):
                v["接線"] = w                       # 三相四線、單相二線
            if got := self._choice(i, "接線", WIRES):
                p["three"] = WIRES[got]
            if p.get("three") and ch and (ch - 1) % size:
                self.err(i, "第幾迴路", f"三相要填該組第一個，例如 {ch - (ch - 1) % size}")
        elif tpl and v.get("第幾迴路") not in (None, "", "1"):
            if re.fullmatch(r"\d+", v["第幾迴路"]):
                self.err(i, "第幾迴路", f"「{tpl.name}」不是多迴路電表，第幾迴路要空白")
            else:                                   # 「I1～I3」這種是接線端子，不是第幾迴路
                self.add(i, "info", "第幾迴路", f"「{tpl.name}」不用填第幾迴路，「{v['第幾迴路']}」不會用到")
        p.update(line=ln, unit=unit, tid=tid, ch=ch)
        hit = self.old_tag.get(v.get("點名", "").lower())
        if not ln or not unit:
            return
        k = ("meter", self._line_key(ln), str(unit), str(ch or ""))
        hit = hit if hit and hit["s"] == "meter" else self.old.get(k)
        if tid and (not tpl.channels or ch):
            self._once(i, k, "站號", lambda w: f"和{w}是同一台（站號{'和迴路' if ch else ''}相同）")
            j = self.first.setdefault(("dev", self._line_key(ln), unit), i)
            if j != i and self.out[j]["p"].get("tid") not in (None, tid):
                self.err(i, "型號", f"站號 {unit} 在第 {self.rows[j]['n']} 列是「{self.tpls[self.out[j]['p']['tid']].name}」，同一個站號只能是一種電表")
        d = self._device_at(ln, unit)
        if d is not None:                           # 這個站號現在是什麼
            was = self.tpls.get(d.get("template"))
            if not d.get("template"):
                self.err(i, "站號", f"站號 {unit} 在軟體裡是逐點填的設備「{d.get('name') or d['id']}」，請改填在「3 其他點位」")
            elif tpl and tpl is not was and (tpl.channels or was and was.channels):
                self.err(i, "型號", f"站號 {unit} 在軟體裡是「{was.name if was else d['template']}」。單迴路和多迴路不能直接互換，請先在設定精靈刪除那一台")
        if hit and hit["s"] == "meter":
            old = self.now.dev_by[hit["ref"]["dev"]]
            if d is not old and old.get("circuits") and len(old["circuits"]) > 1:
                self.err(i, "站號", f"點名「{v['點名']}」是站號 {old.get('unit')} 的其中一個迴路。多迴路電表要改站號，請到設定精靈改")
            elif d is not None and d is not old:
                self.err(i, "站號", f"站號 {unit} 已經是「{d.get('name') or d['id']}」")
            self.out[i]["have"] = hit

    def _device_at(self, ln: dict, unit: int) -> dict | None:
        return next((d for d in self.now.devices if ln["id"] and d["line"] == ln["id"] and str(d.get("unit")) == str(unit)), None)

    def _point(self, i: int, v: dict, p: dict) -> None:
        self._common(i, v, p)
        ln, q = self._on(i, v, False), None
        if t := v.get("量測項目"):
            q = _Q.get(squash(t))
            if not q and (g := guess(t, v.get("單位", ""))):
                q = g
                self.add(i, "warn", "量測項目", f"「{t}」先當成「{QUANTITIES[g].name}」，請確認", t, True, QUANTITIES[g].name)
            elif not q:
                self.err(i, "量測項目", f"「{t}」不在選單裡", t)
        p.update(line=ln, q=q, spec={})
        if q and v.get("單位"):
            uid, note = unit_of(v["單位"], QUANTITIES[q].dim)
            if uid is None:
                self.err(i, "單位", note or f"「{v['單位']}」不能用在「{QUANTITIES[q].name}」", f"{q}|{v['單位']}")
            else:
                p["uid"] = uid
                if note:
                    self.add(i, "warn", "單位", note + "。" if not note.endswith("。") else note, f"{QUANTITIES[q].dim}|{v['單位']}", True, next(n for n, u in _UNIT_NAMES[QUANTITIES[q].dim].items() if u == uid))
        if t := v.get("倍率"):
            p["scale"] = _number(t)
            if not p["scale"]:
                self.err(i, "倍率", f"倍率「{t}」要是數字，而且不能是 0")
        if not ln or not ln["kind"]:
            return
        proto = PROTO[ln["kind"]][0]
        self._spec(i, v, p, proto)
        self._find_point(i, v, p, proto)

    def _spec(self, i: int, v: dict, p: dict, proto: str) -> None:
        """點位位址的寫法。看得懂的放進 p["spec"]，和設定檔的寫法相同。"""
        at, spec = v.get("點位位址", ""), p["spec"]
        field = v.get("內容裡的欄位", "")
        where = v.get("站號或設備 IP", "")
        if proto == MODBUS:
            if not where:
                self.err(i, "站號或設備 IP", "Modbus 要填站號")
            p["unit"] = self._unit_no(i, "站號或設備 IP", where)
            self._modbus(i, v, at, spec)
        elif proto in ("bacnet-ip", "snmp"):
            ok = re.fullmatch(r"(\d+:)?\d+(\.\d+){3}(:\d+)?|\d+:(\d+|0x[0-9a-fA-F]+)" if proto == "bacnet-ip" else r"[A-Za-z0-9.-]+(:\d{1,5})?", where)
            if not where:
                self.err(i, "站號或設備 IP", f"{'BACnet' if proto == 'bacnet-ip' else 'SNMP'} 要填設備的 IP")
            elif not ok or re.fullmatch(r"\d+", where):
                self.err(i, "站號或設備 IP", f"「{where}」不是 IP，要像 192.168.1.50" + ("，或「網路號碼:MAC」" if proto == "bacnet-ip" else ""))
        if not at or proto == MODBUS:
            return
        if proto == "bacnet-ip":
            m = re.fullmatch(r"([a-z][a-z-]*|\d+)\s*[,:]\s*(\d+)", at.lower())
            if not m or int(m[2]) > 4194302:
                return self.err(i, "點位位址", "BACnet 要寫成 analog-input:3 這種格式")
            spec["object"] = f"{m[1]},{int(m[2])}"
        elif proto == "opc-ua":
            if not re.fullmatch(r"(ns=\d+;)?[isgb]=.+", at):
                return self.err(i, "點位位址", "OPC UA 要寫成 ns=2;s=Meter1.kW 這種格式")
            spec["node"] = at
        elif proto == "snmp":
            if not re.fullmatch(r"\.?[012](\.\d+){2,}", at):
                return self.err(i, "點位位址", "OID 要寫成 1.3.6.1.2.1.33 這種數字格式")
            spec["oid"] = at.lstrip(".")
        elif proto == "mqtt":
            if "#" in at or "+" in at:
                return self.err(i, "點位位址", "主題要寫完整，不能用 # 或 +")
            spec["topic"] = at
            if field:
                spec["path"] = field
        elif proto == "rest":
            if "://" in at:
                return self.err(i, "點位位址", "這裡只填網址後面的路徑，伺服器網址填在「1 連線」")
            if not field:
                return self.err(i, "內容裡的欄位", "REST API 要填數字在回應裡的位置，例如 power.total")
            spec.update(url=at.strip("/"), path=field)
        elif proto == "database":
            try:
                config.check_query(at, "")
            except T.ConfigError as e:
                self.err(i, "點位位址", "資料庫只能用 SELECT 開頭的查詢" if "SELECT" in str(e) else str(e).lstrip("："))
            if not field:
                self.err(i, "內容裡的欄位", "要填查詢結果的欄位名稱")
            spec.update(query=at, column=field.lower())
            if t := v.get("篩選條件"):
                parts = [x.partition("=") for x in re.split(r"[、;；]", t) if x.strip()]
                if not all(a.strip() and sep and b.strip() for a, sep, b in parts):
                    self.err(i, "篩選條件", "要寫成 欄位=值，例如 tag=CH1_KW")
                spec["where"] = {a.strip().lower(): b.strip() for a, _, b in parts}

    def _modbus(self, i: int, v: dict, at: str, spec: dict) -> None:
        style = self._choice(i, "位址寫法", STYLES)
        fc, fn = None, self._choice(i, "功能碼", {**dict.fromkeys(FUNCS), "1": 0, "2": 0, "3": 0, "4": 0})
        if at and not v.get("位址寫法"):
            self.err(i, "位址寫法", "不知道手冊的位址從 0 還是 1 開始數", "空白")
        elif at and style:
            a, fc = address(at, style)
            if a is None:
                self.err(i, "點位位址", f"「{at}」和位址寫法「{style}」對不起來")
            else:
                spec["address"] = a
        if fn and fc and int(fn[0]) != fc:
            self.err(i, "功能碼", f"位址 {at} 是功能碼 {fc}，和填的 {fn[0]} 不同")
        if fc or fn:
            spec["function"] = fc or int(fn[0])
        if spec.get("function", 3) < 3:
            spec["type"] = "bit"
            return
        for f in ("資料型別", "字組順序"):
            if v.get(f) in ("待確認", "不確定", "未知", "不知道", "?", "？"):
                v[f] = UNSURE
        t = v.get("資料型別", "")
        typ = TYPES.get(pick(t, TYPES) or "", TYPE_WORDS.get(squash(t).replace("-", ""), squash(t) if squash(t) in T.SIZES and squash(t) != "bit" else None))
        o = v.get("字組順序", "")
        order = ORDERS.get(pick(o, ORDERS) or "", squash(o).replace("-", "").upper() if squash(o).replace("-", "").upper() in T.ORDERS else None)
        if t and typ is None:
            self.err(i, "資料型別", f"「{t}」不在選單裡", t)
        if o and order is None:
            self.err(i, "字組順序", f"「{o}」不在選單裡", o)
        if (not typ or order == "") and (typ is not None or not t) and (order is not None or not o):
            self.add(i, "warn", "資料型別", "資料型別或字組順序不確定，先用「浮點數 32 位元、ABCD」。加入後請試讀，再和面板核對")
        spec["type"] = typ or "f32"
        if order and T.SIZES[spec["type"]] > 1:
            spec["word_order"] = order

    def _find_point(self, i: int, v: dict, p: dict, proto: str) -> None:
        q, ln = p["q"], p["line"]
        dev, name = v.get("設備名稱", ""), v.get("迴路名稱") or v.get("設備名稱", "")
        at = str(p.get("unit") or "") if proto == MODBUS else self._where(v.get("站號或設備 IP", ""))
        p.update(proto=proto, dev=dev, name=name, at=at, addressed=proto in (MODBUS, "bacnet-ip", "snmp"))
        lk = self._line_key(ln)
        if proto == MODBUS and p["unit"]:
            d, j = self._device_at(ln, p["unit"]), self.first.get(("dev", lk, p["unit"]))
            if j is not None or d is not None and d.get("template"):
                what = f"「2 電表」第 {self.rows[j]['n']} 列" if j is not None else f"軟體裡的「{d.get('name') or d['id']}」"
                return self.err(i, "站號或設備 IP", f"站號 {p['unit']} 已經是{what}，同一個站號不能又逐點填")
        if not q or not name or p["addressed"] and not at:
            return
        k = ("point", lk, at or squash(dev), squash(name), q)
        self._once(i, k, "迴路名稱", lambda w: f"和{w}重複：同一個迴路已經有「{QUANTITIES[q].name}」。請在「迴路名稱」填不同名稱")
        tag = v.get("點名", "").lower()
        hit = self.old_tag.get(tag)
        if hit and hit["s"] == "point" and hit["ref"]["q"] == q:
            d = self.now.dev_by[hit["ref"]["dev"]]
            was = str(d.get("unit") or "") if proto == MODBUS else self._where(str(d.get("address") or ""))
            if d["line"] != ln["id"] or was != at:
                return self.err(i, "站號或設備 IP", f"點名「{v['點名']}」已經是「{hit['v']['連線']}」{hit['v'].get('站號或設備 IP', '')} 的點位。要換位址請到設定精靈改，或換一個點名")
        else:
            hit = self.old.get(k)
        self.out[i]["have"] = hit
        # 同一個迴路的位置、上層這些欄位只要寫一次；寫了不同的，用先寫的
        group = self.first.setdefault(("who", lk, at or squash(dev), squash(name)), {})
        for f in ("分類", "位置", "用途", "上層", "設備", "確認狀態", "備註"):
            if v.get(f):
                j = group.setdefault(f, i)
                if self.rows[j]["v"][f] != v[f]:
                    self.add(i, "info" if f == "備註" else "warn", f, f"同一個迴路的「{f}」和第 {self.rows[j]['n']} 列不同，用第 {self.rows[j]['n']} 列的「{self.rows[j]['v'][f]}」")
        p["group"] = ("who", lk, at or squash(dev), squash(name))

    # ---------- 點名、上層 ----------
    def _own(self, i: int) -> str:
        """這一列代表的迴路或盤，用來分辨是不是同一個。"""
        r, o = self.rows[i], self.out[i]
        return o["have"]["ref"]["id"] if o["have"] else f"g{o['p']['group']}" if o["p"].get("group") else f"r{i}"

    def _tags(self) -> None:
        """點名不能重複，大小寫不同也算相同。「迴路點名:量測代號」是自動產生的，拆開來看。"""
        seen = {t.lower(): cid for cid, t in self.now.tag.items()} | {cid.lower(): cid for cid in self.now.tag}
        pts = {r["v"]["點名"].lower(): f"{r['ref']['id']}:{r['ref']['q']}" for r in self.now.rows if r["s"] == "point"}
        same: dict = {}                             # 同一個迴路的好幾個點位都寫同一個點名：那是迴路的點名
        for i, r in enumerate(self.rows):
            if r["s"] == "point" and r["v"].get("點名"):
                same.setdefault((self.out[i]["p"].get("group"), r["v"]["點名"].lower()), set()).add(self.out[i]["p"].get("q"))
        for i, r in enumerate(self.rows):
            p, t = self.out[i]["p"], r["v"].get("點名", "")
            if not t or r["s"] not in ("meter", "point", "board") or any(x["f"] == "點名" for x in self.out[i]["issues"]):
                continue
            me = self._own(i)
            if r["s"] == "point":
                q = p.get("q")
                if q and t.lower().endswith(f":{q}") and t[:-len(q) - 1]:
                    t = p["ctag"] = t[:-len(q) - 1]
                elif p.get("group") and len(same[(p["group"], t.lower())]) > 1:
                    p["ctag"] = t
                else:
                    p["tag"] = t
                    k = f"{me}:{q}"
                    was = pts.setdefault(t.lower(), k)
                    if was != k or t.lower() in seen:
                        self.err(i, "點名", f"點名「{t}」重複了，全案場不能有兩個")
                    continue
            else:
                p["ctag"] = t
            if seen.setdefault(t.lower(), me) != me or t.lower() in pts:
                self.err(i, "點名", f"點名「{t}」重複了，全案場不能有兩個")

    def _parents(self) -> None:
        """上層可以填點名或名稱。找不到、不只一個、繞成圈都要說清楚。空白就留著待確認，不替人決定。"""
        by_tag, by_name = {}, {}
        for cid, t in self.now.tag.items():
            by_tag[t.lower()] = by_tag[cid.lower()] = cid
            by_name.setdefault(squash(self.now.name[cid]), set()).add(cid)
        rows = {}                                   # 迴路 → 其中一列
        for i, r in enumerate(self.rows):
            if r["s"] in ("meter", "point", "board"):
                me, p = self._own(i), self.out[i]["p"]
                if me not in rows or any(x["lvl"] == "err" for x in self.out[rows[me]]["issues"]):
                    rows[me] = i
                name = r["v"].get("名稱") or r["v"].get("迴路名稱") or r["v"].get("設備名稱")
                if name:
                    by_name.setdefault(squash(name), set()).add(me)
                if p.get("ctag"):
                    by_tag[p["ctag"].lower()] = me
        up = {str(c["id"]): str(c.get("parent") or "") for c in [*(c for _, c in self.now.items), *self.now.nodes]}
        for i, r in enumerate(self.rows):
            t = r["v"].get("上層")
            if not t:
                continue
            me, hits = self._own(i), {by_tag[t.lower()]} if t.lower() in by_tag else by_name.get(squash(t), set())
            if len(hits) > 1:
                self.err(i, "上層", f"有 {len(hits)} 個都叫「{t}」，請改填點名")
            elif not hits:
                self.err(i, "上層", f"找不到「{t}」。上層要是這份檔案或軟體裡的電表、配電盤", t)
            elif me in hits:
                self.err(i, "上層", "上層不能是自己")
            else:
                self.out[i]["p"]["parent"] = up[me] = next(iter(hits))
        for i, r in enumerate(self.rows):
            p, me = self.out[i]["p"], self._own(i)
            if not p.get("parent"):
                continue
            x, seen = p["parent"], {me}
            while x and x not in seen:
                seen.add(x)
                x = up.get(x, "")
            if x == me:
                self.err(i, "上層", f"上下層繞成一圈了，「{r['v']['上層']}」又接回這裡")
        for i, r in enumerate(self.rows):           # 上層那一列自己有錯、不會加入
            t = self.out[i]["p"].get("parent")
            if t and t in rows and t not in self.now.name and any(x["lvl"] == "err" for x in self.out[rows[t]]["issues"]):
                self.out[i]["p"]["parent"] = None
                self.add(i, "warn", "上層", f"上層「{r['v']['上層']}」那一列還有錯，沒有修好就先不接，列為待確認")

    # ---------- 狀態 ----------
    def _diff(self, i: int) -> list[list[str]]:
        """已經有的設備，檔案裡寫的和現在差在哪裡。空白表示不改。"""
        r, o = self.rows[i], self.out[i]
        v, p, was = r["v"], o["p"], o["have"]["v"]
        out = []

        def cmp(f, new, old, show=None):
            if new not in (None, "") and new != old:
                out.append([f, was.get(f) or "（空白）", show or v[f]])
        num = lambda t, default=None: _number(t) if t else default
        if r["s"] == "site":
            cmp("案場名稱", v.get("案場名稱"), was["案場名稱"])
            cmp("契約容量（kW）", p.get("contract"), num(was.get("契約容量（kW）")))
            cmp("趨勢多久記一筆", p.get("trend"), TRENDS[was["趨勢多久記一筆"]])
        elif r["s"] == "line":
            port0 = PROTO[was["通訊格式"]][2]
            cmp("連線名稱", v.get("連線名稱"), was["連線名稱"])
            cmp("IP 位址或網址", v.get("IP 位址或網址", "").lower(), was.get("IP 位址或網址", "").lower())
            cmp("連接埠", p.get("port"), num(was.get("連接埠"), port0))
            cmp("資料庫名稱", v.get("資料庫名稱"), was.get("資料庫名稱"))
            cmp("讀取間隔（秒）", p.get("interval"), num(was["讀取間隔（秒）"]))
        else:
            ref = o["have"]["ref"]
            if r["s"] == "meter":
                cmp("連線", self._line_key(p["line"]) if p.get("line") else None, self.now.dev_by[ref["dev"]]["line"])
                cmp("站號", p.get("unit"), num(was.get("站號")))
                cmp("型號", p.get("tid"), self.now.dev_by[ref["dev"]]["template"])
                cmp("迴路名稱", v.get("迴路名稱"), was.get("迴路名稱"))
                cmp("第幾迴路", p.get("ch"), num(was.get("第幾迴路")))
                cmp("接線", p.get("three"), was.get("接線") == "三相")
            elif r["s"] == "board":
                cmp("名稱", v.get("名稱"), was.get("名稱"))
            else:
                q, old = ref["q"], self.now.dev_by[ref["dev"]]
                circuit = next(c for c in old.get("circuits") or [old] if c["id"] == ref["id"])
                x = self._old_spec(was, p["proto"])
                cmp("設備名稱", v.get("設備名稱"), was.get("設備名稱"))
                if self.now.name[ref["id"]] != p["name"] and not (p["name"] == v.get("設備名稱") and "迴路名稱" not in was):
                    out.append(["迴路名稱", self.now.name[ref["id"]], p["name"]])
                cmp("單位", p.get("uid"), (circuit["points"][q].get("unit") or units.standard(QUANTITIES[q].dim).id))
                cmp("倍率", p.get("scale"), num(was.get("倍率"), 1))
                for f, keys in WRITES.items():
                    for k in keys:
                        if k in p["spec"] and (f in v or f == "功能碼") and not (f in ("資料型別", "字組順序") and any(x["f"] == "資料型別" and x["lvl"] == "warn" for x in o["issues"])):
                            cmp(f, p["spec"][k], x.get(k, "ABCD" if k == "word_order" else 3 if k == "function" else None), v.get(f) or str(p["spec"][k]))
                cmp("描述名稱", v.get("描述名稱"), was.get("描述名稱"))
                if p.get("tag"):
                    cmp("點名", p["tag"], was.get("點名"))
            if p.get("ctag"):
                cmp("點名", p["ctag"], self.now.tag[ref["id"]])
            for f in ("分類", "位置", "設備", "備註"):
                if f in NAMES[r["s"]] and self._leads(i, f):
                    cmp(f, v.get(f), was.get(f))
            if self._leads(i, "用途"):
                cmp("用途", v.get("用途") and pick(v["用途"], ROLES), was.get("用途"))
            if self._leads(i, "確認狀態"):
                cmp("確認狀態", p.get("check"), was.get("確認狀態"))
            if self._leads(i, "上層"):
                now = next(str(c.get("parent") or "") for c in [*(c for _, c in self.now.items), *self.now.nodes] if c["id"] == ref["id"])
                cmp("上層", p.get("parent"), now)
        return out

    def _old_spec(self, was: dict, proto: str) -> dict:
        keep, self.out = self.out, [{"issues": [], "p": {}}]
        rows, self.rows = self.rows, [{"v": was, "n": 0, "s": "point"}]
        try:
            p = {"spec": {}}
            self._spec(0, was, p, proto)
            return p["spec"]
        finally:
            self.out, self.rows = keep, rows

    def _leads(self, i: int, f: str) -> bool:
        """同一個迴路有好幾列時，位置、上層這些只看先寫的那一列。"""
        g = self.out[i]["p"].get("group")
        return not g or self.first[g].get(f, i) == i

    def _settle(self, i: int, r: dict) -> None:
        o = self.out[i]
        bad = any(x["lvl"] == "err" for x in o["issues"])
        if o["have"] and not bad:
            o["diff"] = self._diff(i)
            if r["s"] == "site" and all(x[1] == "（空白）" for x in o["diff"]) and o["diff"]:
                r["upd"] = True                     # 本來就空白，填進去就好，不必問
        o["st"] = "err" if bad else "have" if o["have"] and not (r.get("upd") and o["diff"]) else "warn" if any(x["lvl"] == "warn" for x in o["issues"]) else "ok"
        p = o["p"]
        if r["s"] == "point" and p.get("uid") is not None and p.get("q"):
            m = QUANTITIES[p["q"]]
            u, std = units.UNITS[m.dim][p["uid"]], units.standard(m.dim)
            o["note"] = f"直接存成 {std.name or '數值'}" if u.k == 1 and not u.add else f"{u.name.split('（')[0]} → 存成 {std.name}"

    def _menu(self, i: int) -> dict:
        """看得懂、但和選單上的寫法不同的欄位 → 選單上的寫法。網頁表格貼上「kw」時，選單才選得到「kW」。要人確認的不換。"""
        r, p, ask = self.rows[i], self.out[i]["p"], {x["f"] for x in self.out[i]["issues"] if x["lvl"] == "err" or x.get("need")}
        v, got = r["v"], {}
        if r["s"] in ("meter", "point") and p.get("line"):
            got["連線"] = p["line"]["name"]
        if r["s"] == "line" and p.get("kind"):
            got["通訊格式"] = p["kind"]
        if p.get("tid"):
            got["型號"] = self.tpls[p["tid"]].name
        if p.get("q"):
            got["量測項目"] = QUANTITIES[p["q"]].name
            if p.get("uid") is not None:
                got["單位"] = next((n for n, u in _UNIT_NAMES[QUANTITIES[p["q"]].dim].items() if u == p["uid"]), None)
        spec = p.get("spec") or {}
        for f, k, table in (("資料型別", "type", TYPES), ("字組順序", "word_order", ORDERS)):
            if spec.get(k) and v.get(f) != UNSURE:
                got[f] = next((n for n, x in table.items() if x == spec[k]), None)
        for f, table in (("位址寫法", STYLES), ("用途", ROLES), ("接線", WIRES), ("確認狀態", config.CHECKS), ("趨勢多久記一筆", TRENDS)):
            got[f] = pick(v.get(f, ""), [x for x in table if x])
        return {f: x for f, x in got.items() if x and f in self.said[i] and f not in ask and x != self.said[i][f]}

    def result(self) -> dict:
        n = Counter(o["st"] for o in self.out)
        names = list(dict.fromkeys(x["name"] for x in self.lines.values()))
        return {"rows": [{"st": o["st"], "issues": o["issues"], "diff": o["diff"], **({"note": o["note"]} if o.get("note") else {}), **({"q": QUANTITIES[o["p"]["q"]].name} if o["p"].get("q") else {}), **({"upd": True} if r.get("upd") else {}), **({"menu": m} if (m := self._menu(i)) else {})} for i, (r, o) in enumerate(zip(self.rows, self.out))],
                "count": {"all": len(self.out), **{k: n[k] for k in ("ok", "warn", "err", "have")}}, "opts": _opts(self.tpls, names), "kinds": {x["name"]: x["kind"] for x in self.lines.values() if x["kind"]}, "fields": NAMES, "sheets": SHEETS}

    # ---------------------------------------------------------------- 加進設定精靈
    def apply(self) -> dict:
        """可以加入的列 → 新的連線、設備、配電盤。只回傳結果，不寫檔。有錯的和維持原樣的都不動。"""
        N, go = self.now, [i for i, o in enumerate(self.out) if o["st"] in ("ok", "warn")]
        ids: dict[str, str] = {}                    # 列代表的迴路 → 正式代號
        circuits: dict[str, dict] = {c["id"]: c for _, c in N.items} | {n["id"]: n for n in N.nodes}
        added = Counter()

        def fresh(base: str) -> str:
            n, x = 2, base
            while x in N.used:
                x, n = f"{base}-{n}", n + 1
            N.used.add(x)
            return x

        def numbered(prefix: str) -> str:
            n = 1
            while f"{prefix}{n}" in N.used:
                n += 1
            N.used.add(f"{prefix}{n}")
            return f"{prefix}{n}"

        def keep_id(r: dict, key: str, base) -> str:
            """舊對照表有自己的代號，照舊的用，歷史資料才接得上。"""
            x = str((r.get("keep") or {}).get(key) or "")
            if x and x not in N.used and re.fullmatch(r"[^:]{1,100}", x):
                N.used.add(x)
                return x
            return base()

        def who(i: int, c: dict, new: bool) -> None:
            """分類、位置、用途、設備這些欄位。已經有的只改不一樣的。"""
            v, p = self.rows[i]["v"], self.out[i]["p"]
            only = {d[0] for d in self.out[i]["diff"]} if self.out[i]["have"] else None
            say = lambda f: self._leads(i, f) and v.get(f) and (only is None or f in only)
            if say("分類"):
                c["category"] = v["分類"]
            elif new and self.rows[i]["s"] != "board" and not c.get("category"):
                c["category"] = importers.guess_category(c["name"])
            if say("位置"):
                c.update({"path": v["位置"]} | ({"area": v["位置"]} if c.get("area") else {}) if c.get("path") else {"area": v["位置"]})
            if p.get("role") and say("用途") and (not new or p["role"] != "branch" or self.rows[i]["s"] == "point"):
                c["role"] = p["role"]
            for f, k in (("設備", "equip"), ("備註", "note")):
                if say(f):
                    c[k] = v[f]
            if p.get("check") and say("確認狀態"):
                c["check"] = p["check"]
            if (t := p.get("ctag")) and (only is None or "點名" in only):
                c["tag"] = "" if t == c["id"] else t

        for i in go:
            r, o = self.rows[i], self.out[i]
            v, p, hit = r["v"], o["p"], o["have"]
            added["upd" if hit else r["s"]] += 1
            if r["s"] == "site":
                for f, k, x in (("案場名稱", "name", v.get("案場名稱")), ("", "contract_kw", p.get("contract")), ("", "trend_min", p.get("trend"))):
                    if x:
                        N.site[k] = x
            elif r["s"] == "line":
                fmt, db, _, prefix = PROTO[p["kind"]]
                if hit:
                    x = N.line_by[hit["ref"]["id"]]
                    if "連線名稱" in {d[0] for d in o["diff"]}:
                        x["name"] = v["連線名稱"]
                else:
                    x = {"id": keep_id(r, "id", lambda: numbered(prefix)), "name": v["連線名稱"], "protocol": fmt, "host": "", "interval_s": 60, "slow_interval_s": 300, **({"port": 502, "baud": 9600} if fmt == MODBUS else {"type": db} if db else {"version": "2c"} if fmt == "snmp" else {})}
                    N.lines.append(x)
                    N.line_by[x["id"]] = x
                    self.lines[squash(v["連線名稱"])]["id"] = x["id"]
                host = v.get("IP 位址或網址")
                if hit and host and host == strip_login(plain(x.get("host"))):
                    host = None
                x.update({k: y for k, y in (("host", host), ("port", p.get("port")), ("database", v.get("資料庫名稱"))) if y})
                if p.get("interval"):
                    s = p["interval"]
                    x["interval_s"] = int(s) if s == int(s) else s
                    x["slow_interval_s"] = max(x.get("slow_interval_s") or 300, x["interval_s"])
            elif r["s"] == "board":
                n = N.nodes and hit and circuits[hit["ref"]["id"]]
                if not n:
                    n = {"id": numbered("board-"), "name": v["名稱"], "parent": "", "check": "", "note": ""}
                    N.nodes.append(n)
                    circuits[n["id"]] = n
                n["name"] = v["名稱"]
                who(i, n, not hit)
                ids[self._own(i)] = n["id"]
            elif r["s"] == "meter":
                self._add_meter(i, circuits, ids, fresh, keep_id, who)
        for i in go:
            if self.rows[i]["s"] == "point":
                self._add_point(i, circuits, ids, fresh, numbered, who)
        for i in go:                                # 代號都定了才接上層
            v, p, me = self.rows[i]["v"], self.out[i]["p"], self._own(i)
            if not v.get("上層") or not self._leads(i, "上層"):
                continue
            c = circuits[ids.get(me, me)]
            up = p.get("parent")
            up = ids.get(up, up if up in circuits else None) if up else None
            c["parent"] = up or ""
            if not up:
                c["check"] = "待確認"
        return {"site": N.site, "lines": N.lines, "devices": N.devices, "nodes": N.nodes, "added": dict(added), "new_lines": [self.lines[squash(self.rows[i]["v"]["連線名稱"])]["id"] for i in go if self.rows[i]["s"] == "line" and not self.out[i]["have"]]}

    def _add_meter(self, i, circuits, ids, fresh, keep_id, who) -> None:
        N, r, p, hit = self.now, self.rows[i], self.out[i]["p"], self.out[i]["have"]
        v, lid, tpl = r["v"], p["line"]["id"], self.tpls[p["tid"]]
        if hit:
            d, c = N.dev_by[hit["ref"]["dev"]], circuits[hit["ref"]["id"]]
            d.update(line=lid, unit=p["unit"], template=p["tid"])
        else:
            d = next((x for x in N.devices if x["line"] == lid and str(x.get("unit")) == str(p["unit"])), None)
            if d is None:
                did = keep_id(r, "dev", lambda: fresh(f"{lid}-{p['unit']}"))
                d = {"id": did, "line": lid, "unit": p["unit"], "template": p["tid"], "name": str((r.get("keep") or {}).get("name") or (f"電表 {p['unit']}" if tpl.channels else v["迴路名稱"]))[:80], **({"circuits": []} if tpl.channels else {})}
                N.devices.append(d)
                N.dev_by[did] = d
            if tpl.channels:
                c = {"id": keep_id(r, "id", lambda: fresh(f"{d['id']}-{p['ch']}")), "name": v["迴路名稱"]}
                d["circuits"].append(c)
            else:
                c = d
        c["name"] = v["迴路名稱"]
        if c is not d and not tpl.channels:
            d["name"] = c["name"]
        if tpl.channels:
            c["channel"] = p["ch"]
            if "three" in p or not hit:
                c["three_phase"] = bool(p.get("three"))
        who(i, c, not hit)
        circuits[c["id"]] = c
        ids[self._own(i)] = c["id"]

    def _add_point(self, i, circuits, ids, fresh, numbered, who) -> None:
        N, r, p, hit = self.now, self.rows[i], self.out[i]["p"], self.out[i]["have"]
        v, lid, q = r["v"], p["line"]["id"], p["q"]
        me, new = self._own(i), False
        if hit:
            d, c = N.dev_by[hit["ref"]["dev"]], circuits[hit["ref"]["id"]]
        else:
            mine = [x for x in N.devices if x["line"] == lid]
            if p["addressed"]:
                d = next((x for x in mine if (str(x.get("unit")) if p["proto"] == MODBUS else self._where(str(x.get("address") or ""))) == p["at"]), None)
            else:
                d = next((x for x in mine if squash(x.get("name") or x["id"]) == squash(p["dev"])), None)
            if d is None:
                did = fresh(f"{lid}-{p['unit']}") if p["proto"] == MODBUS else numbered(f"{lid}-")
                d = {"id": did, "name": p["dev"], "line": lid, "circuits": [], **({"unit": p["unit"]} if p["proto"] == MODBUS else {"address": v["站號或設備 IP"]} if p["addressed"] else {})}
                N.devices.append(d)
                N.dev_by[did] = d
            c = next((x for x in d["circuits"] if squash(x.get("name") or d.get("name") or x["id"]) == squash(p["name"])), None)
            if c is None:
                new, c = True, {"id": fresh(f"{d['id']}-{len(d['circuits']) + 1}") if d["circuits"] else d["id"], "name": p["name"], "points": {}}
                if p["proto"] in ("rest", "database"):          # 網址和查詢寫在迴路上，同一個迴路的點位共用
                    k = T.REFS[p["proto"]][1]
                    c[k] = p["spec"][k]
                d["circuits"].append(c)
        if hit and any(x[0] == "迴路名稱" for x in self.out[i]["diff"]):
            c["name"] = p["name"]
        if hit and any(x[0] == "設備名稱" for x in self.out[i]["diff"]):
            d["name"] = v["設備名稱"]
        x = c.setdefault("points", {}).setdefault(q, {})
        spec, changed = dict(p["spec"]), {d[0] for d in self.out[i]["diff"]}
        if hit:                                     # 只寫有改的，其他寫法照原樣留著
            spec = {k: y for f, ks in WRITES.items() if f in changed for k in ks if (y := spec.get(k)) is not None}
        attr, key = T.REFS.get(p["proto"], ("", ""))
        if attr in spec and p["proto"] in ("rest", "database") and c.get(key) == spec[attr]:
            spec.pop(attr), x.pop(attr, None)
        x.update(spec)
        if "uid" in p and (not hit or "單位" in changed):
            x["unit"] = "" if p["uid"] == units.standard(QUANTITIES[q].dim).id else p["uid"]
        if p.get("scale") and (not hit or "倍率" in changed):
            x["scale"] = int(p["scale"]) if p["scale"] == int(p["scale"]) else p["scale"]
        for k in ("unit", "scale") if not hit or changed & {"單位", "倍率"} else ():
            if x.get(k) in ("", None, 1):
                x.pop(k, None)
        who(i, c, new)
        lb = dict((c.get("labels") or {}).get(q) or {})
        lb.update({k: y for k, y in (("tag", p.get("tag")), ("name", v.get("描述名稱"))) if y})
        if lb.get("name") == f"{c['name']} {QUANTITIES[q].name}":
            lb.pop("name")
        if lb:
            c["labels"] = {**(c.get("labels") or {}), q: lb}
        circuits[c["id"]] = c
        ids[me] = c["id"]


def check(rows, now, tpls, here=True) -> dict:
    return Check(rows, now, tpls, here).result()


def clean(rows) -> list[dict]:
    """從瀏覽器送回來的列，先確定樣子對。"""
    if not isinstance(rows, list) or len(rows) > 20_000:
        raise ValueError("列數太多，請分成幾個檔案匯入")
    out = []
    for r in rows:
        if not isinstance(r, dict) or r.get("s") not in SHEETS or not isinstance(r.get("v"), dict):
            raise ValueError("匯入的內容不對，請重新選檔")
        out.append({"s": r["s"], "n": int(r.get("n") or 0), "v": {str(k): str(v) for k, v in r["v"].items() if v is not None}, "auto": bool(r.get("auto")), "upd": bool(r.get("upd")), "keep": r["keep"] if isinstance(r.get("keep"), dict) else {}})
    return out
