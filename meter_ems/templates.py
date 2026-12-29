"""設備範本：把「型號的點位表」寫成 YAML，新增廠牌不必改程式。

範本用 protocol 指定通訊格式，沒寫就是 modbus-tcp。

modbus-tcp：
  id, name, function(1|2|3|4), word_order(ABCD|CDAB|BADC|DCBA), max_gap
  points:   {量測代號: {address, type, scale?, unit?, word_order?, function?, speed?, abs?, plus?}}
            type：u16、i16、bcd16、u32、i32、f32、bcd32、u64、i64、f64；功能碼 1、2 是開關量，type 固定是 bit。
            word_order：A 是最高的位元組，CDAB 是字組對調，BADC 是每個字組裡的兩個位元組對調，DCBA 是全部倒過來；16 位元的不受影響。
  channels: 多迴路電表用，{count, group_size, groups:[各組起點], points:{代號:{offset, type, step, scale?}}}
            三相迴路讀整組合計：位置是該組第 group_size+1 筆。
plus 是 [{address, type, scale}]，會加到同一個值上（例如 GWh 與 kWh 分兩個暫存器的電表）。

bacnet-ip：points: {量測代號: {object: "analog-input,1", property?, scale?, add?, abs?, speed?}}
mqtt：     points: {量測代號: {topic: "{topic}/state", path?: "power.total", scale?, add?, abs?}}
           topic 裡的 {topic} 會換成設備自己的 topic；path 是 JSON 裡的位置，沒寫就把整個內容當數字。
opc-ua：   points: {量測代號: {node: "ns=2;s={prefix}.kW", scale?, add?, abs?, speed?}}，{prefix} 會換成設備的 prefix。
rest：     points: {量測代號: {path: "data.kw", url?: "{url}/status", ...}}，沒寫 url 就用設備的 url。
snmp：     points: {量測代號: {oid: "1.3.6.1.4.1.318.1.1.26.4.3.1.5.1", scale?, add?, abs?, speed?}}
database： points: {量測代號: {column: kw, where?: {tag: CH1_KW}, query?, ...}}，沒寫 query 就用設備的 query。
原始值 × scale ＋ add ＝ 設備顯示的值。設備的單位和本軟體存的不同時，再寫 unit（例如 unit: gpm_us），
由程式換算成標準單位；沒寫 unit 就當成已經是標準單位。單位代號見 units.py。
"""
from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import units
from .quantities import QUANTITIES

BUILTIN_DIR = Path(__file__).parent / "templates"
SIZES = {"u16": 1, "i16": 1, "bcd16": 1, "u32": 2, "i32": 2, "f32": 2, "bcd32": 2, "u64": 4, "i64": 4, "f64": 4, "bit": 1}
PACK = {"u16": ">H", "i16": ">h", "u32": ">I", "i32": ">i", "f32": ">f", "u64": ">Q", "i64": ">q", "f64": ">d"}
ORDERS = ("ABCD", "CDAB", "BADC", "DCBA")
MAX_REGS = 120
PROTOCOLS = ("modbus-tcp", "bacnet-ip", "mqtt", "opc-ua", "rest", "database", "snmp")
# 點位裡可以引用設備欄位的格式：{通訊格式: (點位的欄位, 設備的欄位)}，例如 MQTT 的 topic 可以寫 "{topic}/state"
REFS = {"mqtt": ("topic", "topic"), "opc-ua": ("node", "prefix"), "rest": ("url", "url"), "database": ("query", "query")}


class ConfigError(ValueError):
    """設定檔有誤；訊息直接給使用者看。"""


@dataclass(frozen=True)
class Reg:
    function: int
    address: int
    type: str
    scale: float = 1.0
    order: str = "ABCD"
    absolute: bool = False          # 只取大小（各廠牌功因正負號意義不同時用）
    add: float = 0.0

    @property
    def size(self) -> int:
        return SIZES[self.type]

    def raw(self, mem: dict) -> float:
        return decode_reg(self, [mem[(self.function, self.address + i)] for i in range(self.size)])


@dataclass(frozen=True)
class Obj:
    """BACnet 物件。"""
    object: str
    property: str = "present-value"
    scale: float = 1.0
    absolute: bool = False
    add: float = 0.0

    def raw(self, mem: dict) -> float:
        return mem[(self.object, self.property)] * self.scale


@dataclass(frozen=True)
class Topic:
    """MQTT 主題，加上 JSON 裡的位置。"""
    topic: str
    path: str = ""
    scale: float = 1.0
    absolute: bool = False
    add: float = 0.0

    def raw(self, mem: dict) -> float:
        return mem[(self.topic, self.path)] * self.scale


@dataclass(frozen=True)
class Node:
    """OPC UA 節點。"""
    node: str
    scale: float = 1.0
    absolute: bool = False
    add: float = 0.0

    def raw(self, mem: dict) -> float:
        return mem[self.node] * self.scale


@dataclass(frozen=True)
class Field:
    """REST API 回應（JSON）裡的一個值。"""
    url: str
    path: str = ""
    scale: float = 1.0
    absolute: bool = False
    add: float = 0.0

    def raw(self, mem: dict) -> float:
        return mem[(self.url, self.path)] * self.scale


@dataclass(frozen=True)
class Column:
    """資料庫查詢結果裡的一格：where 都符合的第一列。"""
    query: str
    column: str
    where: tuple = ()
    scale: float = 1.0
    absolute: bool = False
    add: float = 0.0

    def raw(self, mem: dict) -> float:
        return mem[(self.query, self.column, self.where)] * self.scale


@dataclass(frozen=True)
class Oid:
    """SNMP 物件。"""
    oid: str
    scale: float = 1.0
    absolute: bool = False
    add: float = 0.0

    def raw(self, mem: dict) -> float:
        return mem[self.oid] * self.scale


@dataclass(frozen=True)
class PointDef:
    quantity: str
    regs: tuple                     # Reg、Obj、Topic、Node、Field、Column 或 Oid；多個時相加
    speed: str
    k: float = 1.0                  # 設備的單位 → 標準單位：全部加總之後 × k ＋ shift
    shift: float = 0.0

    def device(self, v: float) -> float:
        """標準單位的值 → 設備會顯示的值（模擬設備用）。"""
        return (v - self.shift) / self.k


@dataclass
class Template:
    id: str
    name: str
    max_gap: int
    points: dict[str, PointDef]
    channels: dict | None = None
    defaults: dict = field(default_factory=dict)
    protocol: str = "modbus-tcp"

    def channel_points(self, channel: int, three_phase: bool = False) -> dict[str, PointDef]:
        c = self.channels
        if not c:
            raise ConfigError(f"範本「{self.id}」不是多迴路電表，不能指定通道")
        if not 1 <= channel <= c["count"]:
            raise ConfigError(f"範本「{self.id}」的通道要在 1～{c['count']}，現在是 {channel}")
        size = c["group_size"]
        group, k = divmod(channel - 1, size)
        if three_phase:
            if k:
                raise ConfigError(f"三相迴路的通道要填該組第一個 CT（1、{size + 1}、{2 * size + 1}…），現在是 {channel}")
            k = size
        base = c["groups"][group]
        out = {}
        for q, d in c["points"].items():
            a = base + d["offset"] + d.get("step", SIZES[d["type"]]) * k
            out[q] = _point(self.id, q, {**d, "address": a}, self.defaults)
        return out


def _source(where: str, d: dict, defaults: dict):
    common = {"scale": float(d.get("scale", 1.0)), "absolute": bool(d.get("abs", False)), "add": float(d.get("add", 0.0))}
    proto = defaults.get("protocol", "modbus-tcp")
    if proto == "bacnet-ip":
        m = re.fullmatch(r"\s*([a-z][a-z-]*|\d+)\s*[,:]\s*(\d+)\s*", str(d.get("object", "")))
        if not m or int(m[2]) > 4194302:
            raise ConfigError(f"{where}：object 要寫成「analog-input,1」這種格式")
        return Obj(f"{m[1]},{int(m[2])}", str(d.get("property", "present-value")), **common)
    if proto == "mqtt":
        topic = str(d.get("topic", "{topic}"))
        if not topic or "#" in topic or "+" in topic:
            raise ConfigError(f"{where}：topic 要寫完整的主題，不能用 # 或 +")
        return Topic(topic, str(d.get("path", "")), **common)
    if proto == "opc-ua":
        node = str(d.get("node", ""))
        if not re.fullmatch(r"(ns=\d+;)?[isgb]=.+", node):
            raise ConfigError(f"{where}：node 要寫成「ns=2;s=Meter1.kW」或「ns=2;i=1001」這種格式")
        return Node(node, **common)
    if proto == "snmp":
        oid = str(d.get("oid", "")).strip().lstrip(".")
        if not re.fullmatch(r"[012](\.\d+){2,}", oid):
            raise ConfigError(f"{where}：oid 要寫成「1.3.6.1.2.1.33.1.4.4.1.4.1」這種數字格式")
        return Oid(oid, **common)
    if proto == "rest":
        return Field(str(d.get("url", "{url}")), str(d.get("path", "")), **common)
    if proto == "database":
        if not d.get("column"):
            raise ConfigError(f"{where} 缺少 column（查詢結果的欄位名稱）")
        return Column(str(d.get("query", "{query}")), str(d["column"]).lower(),
                      tuple((str(k).lower(), str(v)) for k, v in (d.get("where") or {}).items()), **common)
    return _reg(where, d, defaults, common)


def _reg(where: str, d: dict, defaults: dict, common: dict) -> Reg:
    fn, order = d.get("function", defaults["function"]), d.get("word_order", defaults["word_order"])
    if fn not in (1, 2, 3, 4):
        raise ConfigError(f"{where}：function 只能是 1、2、3、4（本軟體只讀不寫）")
    t = d.get("type", "bit" if fn < 3 else None)
    if t not in SIZES:
        raise ConfigError(f"{where}：資料型別「{t}」不支援，可用 {'、'.join(SIZES)}")
    if (t == "bit") != (fn < 3):
        raise ConfigError(f"{where}：function 1、2 讀的是開關量，type 要寫 bit；bit 也只能配 function 1、2")
    a = d.get("address")
    if not isinstance(a, int) or isinstance(a, bool) or not 0 <= a <= 0xFFFF:
        raise ConfigError(f"{where}：address 要是 0～65535 的整數")
    if order not in ORDERS:
        raise ConfigError(f"{where}：word_order 只能是 {'、'.join(ORDERS)}")
    return Reg(fn, a, t, order=order, **common)


def _point(tid: str, q: str, d: dict, defaults: dict) -> PointDef:
    where = f"範本「{tid}」的 {q}"
    if q not in QUANTITIES:
        raise ConfigError(f"{where}：沒有這個量測代號")
    plus = d.get("plus", [])
    if any("unit" in p for p in plus):
        raise ConfigError(f"{where}：plus 裡不能寫 unit。各段先用 scale 換成同一種單位，相加之後才換算一次")
    regs = [_source(where, d, defaults)] + [_source(where, p, defaults) for p in plus]
    u = unit_of(q, d.get("unit"), where)
    return PointDef(q, tuple(regs), d.get("speed", QUANTITIES[q].speed), u.k, u.add)


def unit_of(q: str, name, where: str) -> units.Unit:
    """點位寫的單位；沒寫就是標準單位。手寫時也接受「GPM（美制）」「L/s」這種寫法，看不出是哪一個就拒絕。"""
    m = QUANTITIES[q]
    have = units.UNITS[m.dim]
    if name is None or name == "":
        return units.standard(m.dim)
    if name in have:
        return have[name]
    got, note = units.find(str(name), m.dim)
    if got is None or note:
        raise ConfigError(f"{where}：單位「{name}」不能用在「{m.name}」。" + (f"{note}。" if got or units.doubtful(str(name)) else "") + f"可以選：{'、'.join(f'{u.id}（{u.name}）' for u in have.values() if u.id) or '這個項目沒有單位，不用寫 unit'}")
    return have[got]


def device_points(protocol: str, d: dict, where: str) -> dict[str, PointDef]:
    """直接寫在設備或迴路裡的點位（Modbus 以外每個案場都不同，常常不值得另外做範本）。"""
    return {q: _point(where, q, p, {"function": 3, "word_order": "ABCD", "protocol": protocol}) for q, p in d.items()}


def parse(d: dict) -> Template:
    tid = d.get("id")
    if not tid:
        raise ConfigError("電表範本缺少 id")
    proto = d.get("protocol", "modbus-tcp")
    if proto not in PROTOCOLS:
        raise ConfigError(f"範本「{tid}」：通訊格式「{proto}」還不支援，目前可用 {'、'.join(PROTOCOLS)}")
    defaults = {"function": d.get("function", 3), "word_order": d.get("word_order", "ABCD"), "protocol": proto}
    pts = {q: _point(tid, q, p, defaults) for q, p in (d.get("points") or {}).items()}
    c = d.get("channels")
    if c and c["count"] > len(c["groups"]) * c["group_size"]:
        raise ConfigError(f"範本「{tid}」的 groups 不夠放 {c['count']} 個通道")
    if not pts and not c:
        raise ConfigError(f"範本「{tid}」沒有任何點位")
    return Template(tid, d.get("name", tid), int(d.get("max_gap", 8)), pts, c, defaults, proto)


def load_dir(*dirs: Path) -> dict[str, Template]:
    out: dict[str, Template] = {}
    for folder in dirs:
        for f in sorted(Path(folder).glob("*.yaml")) if Path(folder).is_dir() else []:
            try:
                t = parse(yaml.safe_load(f.read_text(encoding="utf-8")) or {})
            except (yaml.YAMLError, KeyError, TypeError, AttributeError) as e:
                raise ConfigError(f"電表範本 {f.name} 格式有誤：{e}") from e
            out[t.id] = t                       # 案場自己的範本可以蓋掉內建的
    return out


# ---------------------------------------------------------------- 合併讀取
@dataclass(frozen=True)
class Block:
    function: int
    start: int
    count: int


def plan_blocks(regs, max_gap: int) -> list[Block]:
    """把要讀的暫存器併成最少次數的連續讀取；中間空隙在 max_gap 以內就一起讀。"""
    out: list[Block] = []
    for fn, a, n in sorted({(r.function, r.address, r.size) for r in regs}):
        if out:
            b = out[-1]
            end = max(b.start + b.count, a + n)
            if b.function == fn and a - (b.start + b.count) <= max_gap and end - b.start <= MAX_REGS:
                out[-1] = Block(fn, b.start, end - b.start)
                continue
        out.append(Block(fn, a, n))
    return out


# ---------------------------------------------------------------- 解碼
def _arrange(data: bytes, order: str) -> bytes:
    """設備的位元組順序 ⇄ 由大到小的順序；正反都是同一個動作。"""
    if len(data) == 2:
        return data
    words = [data[i:i + 2] for i in range(0, len(data), 2)]
    if order in ("CDAB", "DCBA"):
        words.reverse()
    return b"".join(w[::-1] if order in ("BADC", "DCBA") else w for w in words)


def decode_reg(r: Reg, words: list[int]) -> float:
    if r.type == "bit":
        return (1 if words[0] else 0) * r.scale
    raw = _arrange(struct.pack(f">{len(words)}H", *words), r.order)
    if r.type.startswith("bcd"):                        # 每 4 個位元是一個十進位數字；出現 A–F 表示不是 BCD，或位址填錯
        text = raw.hex()
        return int(text) * r.scale if text.isdecimal() else math.nan
    return struct.unpack(PACK[r.type], raw)[0] * r.scale


def encode_reg(r: Reg, value: float) -> list[int]:
    """模擬電表用：把數值寫成暫存器內容。"""
    v = value / r.scale
    if r.type == "bit":
        return [1 if v >= .5 else 0]
    n = r.size * 2
    if r.type.startswith("bcd"):
        raw = bytes.fromhex(f"{int(round(v)) % 10 ** (n * 2):0{n * 2}d}")
    elif r.type.startswith("f"):
        raw = struct.pack(PACK[r.type], v)
    else:
        raw = (int(round(v)) & (1 << 8 * n) - 1).to_bytes(n, "big")
    return list(struct.unpack(f">{r.size}H", _arrange(raw, r.order)))


def decode(p: PointDef, mem: dict) -> float | None:
    """mem：Modbus 是 {(功能碼, 位址): 值}，BACnet 是 {(物件, 屬性): 值}，其他格式見各類別的 raw。缺值、NaN 或超出合理範圍時回傳 None。"""
    total = 0.0
    for r in p.regs:
        try:
            v = r.raw(mem) + r.add
            total += abs(v) if r.absolute else v
        except KeyError:
            return None
    total = total * p.k + p.shift
    q = QUANTITIES[p.quantity]
    return total if math.isfinite(total) and q.lo <= total <= q.hi else None
