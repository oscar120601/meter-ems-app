"""新增電表型號：把手冊上的點位表變成型號檔，存在 site.yaml 旁邊的 templates 資料夾。

型號檔和內建的格式相同，舊版也讀得懂；另外記下手冊的寫法（名稱、位址），之後才能在畫面上照原樣修改。
畫面上的一個型號長這樣：
  {name, style 位址寫法, fn 功能碼, order 字組順序, shift 每個位址加多少, gap, checked 核對日期, pts: [一個點]}
  一個點：{n 手冊上的名稱, q 量測項目, a 手冊上的位址, u 單位, t 資料型別, s 倍率, fn?, o? 這一點自己的字組順序, d? 這一點自己的位址差, x? 畫面不能改的欄位}
沒有選量測項目的點不收集，也不存進檔案。
"""
from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import tempfile
import time
import unicodedata
from pathlib import Path

import yaml

from . import config, importers, intake, units
from . import templates as T
from .errors import CommError
from .files import write_text
from .modbus import ModbusTCPClient
from .quantities import QUANTITIES

MAX_PTS = 500
MAX_TEXT = 300_000
MAX_FILE = 300_000
MAX_NAME = 60
GAP = 8                         # 中間空幾個位址以內就一起讀，和型號檔的預設相同
READ_S = 45                     # 一次試讀最多多久，要比排隊等線路的 60 秒短
NEAR = (0, -1, 1)
FIRST = ("voltage_ll", "voltage_ab", "voltage_a", "freq_hz", "temp_c")      # 面板上最好對的數字，先拿來核對
KEEP = ("add", "abs", "speed")                                              # 畫面不能改、但要原樣留著的


# ---------------------------------------------------------------- 讀懂貼上的點位表
_HEAD = (("n", r"名稱|點位|點名|量測|參數|說明|描述|項目|name|parameter|description|item"), ("t", r"型別|型態|類型|格式|type|format"), ("s", r"倍率|係數|比例|scale|factor|multipl|gain"), ("u", r"單位|unit"),
         ("f", r"功能碼|function|\bfc\b"), ("a", r"位址|地址|address|addr"), ("a", r"register|暫存器|offset"))
_ADDR = re.compile(r"0x[0-9a-f]{1,4}|[0-9a-f]{1,4}h|\d{1,6}|(?=.*\d)[0-9a-f]{4}", re.I)


def _addr(text: str) -> str:
    """位址那一格：範圍只取第一個，「4x0001」寫成 40001，拿掉千分位。"""
    t = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text.strip())
    t = re.split(r"\s*(?:~|～|–|-|/|…|\.\.|\bto\b|至|到)\s*(?=[0-9])", t)[0].strip()
    t = re.sub(r"(?<=\d)\.0+$", "", t)
    return re.sub(r"^([134])[xX](?=\d{4,5}$)", r"\1", t)


def type_of(text: str) -> str:
    """資料型別的各種寫法 → 代號；看不懂就是空白。"""
    k = re.sub(r"[-_ ()（）,，]", "", intake.squash(text))
    if got := intake.pick(text, intake.TYPES):
        return intake.TYPES[got]
    if k in intake.TYPE_WORDS or k in T.SIZES:
        return intake.TYPE_WORDS.get(k, k)
    n = re.search(r"64|32|16", k)
    bits = n[0] if n else ""
    if "bcd" in k:
        return f"bcd{bits or 16}" if bits != "64" else ""
    if re.search(r"float|real|ieee|double|浮點|^f\d", k):
        return "f64" if bits == "64" or "double" in k else "f32"
    if re.search(r"int|long|word|整數|^[us]\d|signed|short", k):
        less = re.search(r"uint|unsigned|int\d*u|ulong|word|^u\d|無符號|無號|不含負", k)
        return f"{'u' if less else 'i'}{bits or ('32' if re.search('long|dword', k) else '16')}"
    return ""


def _scale(text: str) -> str:
    """倍率的各種寫法 → 數字；看不懂就照原文留著，讓檢查去標出來。"""
    t = units.tidy(text).replace(" ", "").lstrip("x×*").rstrip("x×")
    if t in ("", "-", "--", "none", "n/a", "無"):
        return ""
    if m := re.fullmatch(r"([\d.]*)/([\d.]+)", t):
        a, b = intake._number(m[1] or "1"), intake._number(m[2])
        return f"{a / b:.12g}" if a and b else t
    if m := re.fullmatch(r"10(?:\^|\*\*)?(-\d)", t):
        return f"{10 ** int(m[1]):.12g}"
    return "" if intake._number(t) == 1 else t


def _unit_text(text: str) -> tuple[str, str]:
    """單位那一格常把倍率寫在一起，例如「0.1 V」。回傳 (單位, 倍率)。"""
    m = re.fullmatch(r"[x×*]?\s*(\d*\.?\d+)\s*[x×*]?\s*([^\d\s].*)", text.strip())
    return (m[2].strip(), _scale(m[1])) if m else (text.strip(), "")


_dims = list(units.UNITS)
_is_unit = lambda t: bool(t) and not re.fullmatch(r"[\d.,]+", t) and any(units.find(_unit_text(t)[0], d)[0] for d in _dims)
_END = r"(?![a-z0-9])"
_PH = {"a": r"(?:a|l?1|r)", "b": r"(?:b|l?2|s)", "c": r"(?:c|l?3|t)"}
_PAIR = {k: re.compile(rf"(?<![a-z0-9])[uv]?{_PH[k[0]]}\s*(?:[-–/]|to)?\s*{_PH[k[1]]}{_END}|(?<![a-z0-9])[uv]?{_PH[k[1]]}\s*[-–/]\s*{_PH[k[0]]}{_END}") for k in ("ab", "bc", "ca")}
_ONE = {k: re.compile(rf"(?<![a-z0-9])(?:(?:[uvip]|phase|ph)?\s*{x}|(?:[uvipl]|phase|ph)\s*{n})\s*(?:-?\s*n)?{_END}(?!\s*[-–/])") for k, x, n in (("a", "[ar]", 1), ("b", "[bs]", 2), ("c", "[ct]", 3))}      # 只有數字的（「電壓 2」）看不出是哪一相
_ALL = re.compile(r"total|sum|average|avg|mean|3-?\s?ph|three|system|總|合計|平均|三相|σ|∑")


def item_of(name: str, unit: str) -> str:
    """從手冊上的名稱猜量測項目。電表常分三相列，要分清楚是哪一相；沒有對應項目的（最大最小、諧波次數、各相功因）寧可空白。"""
    n = re.sub(r"([a-z]{2})([A-Z])", r"\1 \2", unicodedata.normalize("NFKC", name)).replace("_", " ").lower().strip()
    n = re.sub(r"[(\[]\s*(?:k|m|g)?(?:v|a|w|va|var|wh|varh|vah|hz|%)\s*[)\]]", " ", n)          # 括號裡的是單位，不是哪一相
    ph = next((k for k, r in _ONE.items() if r.search(n)), "")
    every = bool(_ALL.search(n))
    most = re.search(r"\bmax|peak|最大|尖峰", n)
    if re.search(r"demand|需量", n):
        return "demand_max_kw" if most and not re.search(r"current|volt|reactive|apparent|電流|電壓|無效|視在|time|date|時間", n) else ""
    if re.search(r"thd|total harmonic|總諧波", n):
        q = "thd_v_pct" if re.search(r"volt|電壓|\b[uv]\b|thd[ -]?[uv]", n) else "thd_i_pct" if re.search(r"current|電流|\bi\b|thd[ -]?i", n) else ""
        return "" if ph and not every else q
    if most or re.search(r"\bmin|最小|unbal|imbal|不平衡|angle|角度|harmonic|諧波|tariff|\brate\b|費率|\bnet\b|淨|minus|reset|歸零|\bratio\b|變比|\bct\b|\bpt\b", n):
        return ""
    if re.search(r"reactive|無效", n):
        q = "energy_kvarh" if re.search(r"energy|varh|電能|電度", n) else "reactive_kvar"
    elif re.search(r"apparent|視在", n):
        q = "" if re.search(r"energy|vah|電能|電度", n) else "apparent_kva"
    elif m := re.fullmatch(r"([uvip])\s*(?:ll|l-l|ln|l-n|avg|t|tot|total|sum|n|[abcrst123l][\s-]?[abcnrst123l]?[1-3n]?)?", n):      # V12、Ia、Ptot 這種簡寫
        q = {"u": "voltage_ll", "v": "voltage_ll", "i": "current_avg", "p": "power_kw"}[m[1]]
    else:
        q = intake.guess(name, unit)
    if q == "energy_kwh" and re.search(r"received|輸出|送出", n):
        q = "energy_rev_kwh"
    if q == "voltage_ll":
        if two := next((k for k, r in _PAIR.items() if r.search(n)), ""):
            return f"voltage_{two}"
        phase = re.search(r"l-?\s?n(?![a-z])|phase to neutral|相電壓|ph-?n", n)
        return f"voltage_{ph}" if ph and not every else "" if phase else q
    if q == "current_avg":
        return "current_n" if re.search(r"neutral|中性|(?<![a-z])i?n(?![a-z])", n) else f"current_{ph}" if ph and not every else q
    if q == "power_kw":
        return f"power_{ph}_kw" if ph and not every else q
    if q in ("pf", "reactive_kvar", "apparent_kva", "energy_kwh", "energy_rev_kwh", "energy_kvarh") and ph and not every:
        return ""
    return q


def _cells(text: str) -> list[list[str]]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if "\t" in text:
        rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    elif sum(bool(re.search(r"\S\s{2,}\S", x)) for x in text.split("\n")) * 2 > len([x for x in text.split("\n") if x.strip()]):
        rows = [re.split(r"\s{2,}", x.strip()) for x in text.split("\n")]
    elif sum(x.count(",") >= 1 for x in text.split("\n")) * 2 > len([x for x in text.split("\n") if x.strip()]):
        rows = list(csv.reader(io.StringIO(text)))
    else:                                           # 從 PDF 複製的常常只剩一個空白：從兩邊把位址、型別、單位拿掉，剩下的是名稱
        return [_loose(x.split()) for x in text.split("\n") if x.strip()]
    return [r for r in ([re.sub(r"\s+", " ", c).strip() for c in r] for r in rows) if any(r)]


def _loose(ws: list[str]) -> list[str]:
    at = next((i for i in (0, *range(len(ws) - 1, 0, -1)) if len(ws[i]) > 1 and _ADDR.fullmatch(_addr(ws[i])) and re.search(r"\d", ws[i])), None)
    a = ws.pop(at) if at is not None else ""
    t = next((i for i, w in enumerate(ws) if i and type_of(w) and re.search(r"\d|float|real|int|long|bcd|double|數", w.lower())), None)
    t = ws.pop(t) if t is not None else ""
    u = ""
    if len(ws) > 1 and _is_unit(ws[-1]):
        num = len(ws) > 2 and re.fullmatch(r"[x×]?\d*\.\d+|[x×]\d+", ws[-2])       # 「0.01 A」的 0.01 是倍率
        rest = " ".join(ws[:-1]).lower()
        if num or ws[-1] != "A" or _ALL.search(rest) or any(x.search(rest) for x in _ONE.values()):      # 「Current A」的 A 是哪一相，「Current L1 A」的才是單位
            u = ws.pop()
            u = f"{ws.pop()} {u}" if num else u
    return [" ".join(ws), a, t, u]


def _columns(rows: list[list[str]]) -> tuple[dict[str, int], int]:
    """每一欄是什麼，和從第幾列開始是內容。有標題看標題，沒有就看內容像什麼。"""
    for i, r in enumerate(rows[:10]):
        cols: dict[str, int] = {}
        for k, rx in _HEAD:
            j = next((j for j, c in enumerate(r) if j not in cols.values() and re.search(rx, units.tidy(c).lower())), None)
            if j is not None:
                cols.setdefault(k, j)
        if "a" in cols and len(cols) > 1 and not re.search(r"\d", _addr(r[cols["a"]])):
            return cols, i + 1
    n = max(map(len, rows))
    col = lambda j: [r[j] for r in rows if j < len(r) and r[j]]
    most = lambda j, ok, part: bool(col(j)) and sum(map(ok, col(j))) >= part * len(col(j))
    cols = {}
    count = lambda j: col(j) == [str(i) for i in range(1, len(rows) + 1)]       # 1、2、3… 是項次
    adr = [j for j in range(n) if most(j, lambda c: bool(_ADDR.fullmatch(_addr(c))), .8)]
    if adr:
        cols["a"] = next((j for j in adr if not count(j) and len(set(col(j))) * 2 > len(col(j))), adr[0])
    for k, ok in (("t", lambda c: bool(type_of(c))), ("u", _is_unit), ("n", lambda c: bool(re.search(r"[^\W\d_]{2,}|[^\x00-\x7f]", c))), ("s", lambda c: bool(re.fullmatch(r"[x×*/]?\s*[\d./]+", c)))):
        j = next((j for j in range(n) if j not in cols.values() and not count(j) and most(j, ok, .5)), None)
        if j is not None:
            cols[k] = j
    return cols, 0


def paste(text: str, have: list[str] = ()) -> dict:
    """have：畫面上已經有的量測項目，再貼一段時不重複。

    貼上的點位表 → 每一列一個點。看不懂的照樣列出來讓人改，不會無聲消失。"""
    if len(text) > MAX_TEXT:
        raise ValueError("內容太多了，請只複製要收集的那幾頁點位表")
    rows = _cells(text)
    if not rows:
        raise ValueError("請先貼上點位表")
    cols, at = _columns(rows)
    if "a" not in cols:
        raise ValueError("看不出哪一欄是位址。請連標題列一起複製，或確認至少有名稱和位址兩欄")
    said, pts, seen = [], [], {q: QUANTITIES[q].name for q in have if q in QUANTITIES}
    get = lambda r, k: r[cols[k]] if k in cols and cols[k] < len(r) else ""
    for r in rows[at:]:
        name, a = get(r, "n"), _addr(get(r, "a"))
        if not a and not name:
            continue
        unit, s = _unit_text(get(r, "u"))
        if not unit and (m := re.search(r"[(\[（]([^()\[\]（）]{1,8})[)\]）]\s*$", name)) and _is_unit(m[1]):
            unit, s = _unit_text(m[1])
        t = get(r, "t")
        q = item_of(name, unit) if a else ""
        p = {"n": name[:120], "q": q, "a": a[:20], "t": type_of(t) if t else "f32", "u": "", "s": _scale(get(r, "s")) or s}
        if q:
            uid, note = intake.unit_of(unit, QUANTITIES[q].dim) if unit else (None, "")
            p["u"] = (uid if not note else None) or (units.standard(QUANTITIES[q].dim).id if not unit or len(units.UNITS[QUANTITIES[q].dim]) == 1 else "")
            if unit and not p["u"] and QUANTITIES[q].dim != "none":
                p["w"] = f"手冊寫的單位是「{unit[:20]}」"
        if t and not p["t"]:
            p["w"] = "。".join(x for x in (p.get("w"), f"手冊寫的資料型別是「{t[:30]}」") if x)
        if (f := re.search(r"\d+", get(r, "f"))) and int(f[0]) in (1, 2, 3, 4):
            p["fn"] = int(f[0])
        if q in seen:
            p |= {"q": "", "w": f"和「{seen[q]}」是同一個項目，先不收集"}
        elif q:
            seen[q] = p["n"] or QUANTITIES[q].name
        pts.append(p)
    if len(pts) > MAX_PTS:
        said.append(f"一個型號最多 {MAX_PTS} 個點，後面 {len(pts) - MAX_PTS} 個沒有放進來")
        pts = pts[:MAX_PTS]
    if not pts:
        raise ValueError("只看到標題，沒有點位。請把下面的內容也一起複製")
    if "t" not in cols:
        said.append("點位表沒有寫資料型別，先當成「浮點數 32 位元」，請看手冊核對")
    if any(p["q"] for p in pts) and "u" not in cols and not all(p["s"] or p["u"] != units.standard(QUANTITIES[p["q"]].dim).id for p in pts if p["q"]):
        said.append("點位表沒有單位那一欄，沒寫單位的先用常見的單位，請核對")
    fn = 3
    if (fs := {p.get("fn", 3) for p in pts}) and len(fs) == 1:       # 全部相同就寫在整個型號上
        fn = fs.pop()
        for p in pts:
            p.pop("fn", None)
    return {"pts": pts, "fn": fn, "style": _style([p["a"] for p in pts if p["a"]], rows[at - 1][cols["a"]] if at else ""), "notes": said}


def _style(at: list[str], head: str) -> int:
    """看得出來的才猜；從 0 還是從 1 開始看不出來，先當成 0，試讀時差 1 的也會一起讀。"""
    if re.search(r"hex|十六|16進", units.tidy(head).lower()) or any(re.search(r"^0x|[a-f]|h$", a, re.I) for a in at):
        return 3
    if at and all(re.fullmatch(r"[34]\d{4,5}|[01]\d{4}", a) for a in at) and any(a[0] in "34" for a in at):
        return 2
    return 0


# ---------------------------------------------------------------- 檢查
def clean(m: dict) -> dict:
    """只收認得的欄位，內容一定是認得的型別。"""
    if not isinstance(m, dict) or not isinstance(m.get("pts", []), list) or not all(isinstance(p, dict) for p in m.get("pts", [])):
        raise ValueError("型號的內容不對")
    if len(m.get("pts", [])) > MAX_PTS:
        raise ValueError(f"一個型號最多 {MAX_PTS} 個點")
    text = lambda v, n: str(v if v is not None else "").strip()[:n]
    whole = lambda v, ok, other: v if isinstance(v, int) and not isinstance(v, bool) and v in ok else other
    order = lambda v: v if v in T.ORDERS else ""
    out = {"name": text(m.get("name"), 200), "style": whole(m.get("style"), range(len(intake.STYLES)), 0), "fn": whole(m.get("fn"), (1, 2, 3, 4), 3), "order": order(m.get("order")) or "ABCD",
           "shift": whole(m.get("shift"), NEAR, 0), "gap": whole(m.get("gap"), range(T.MAX_REGS), 0), "checked": c if re.fullmatch(r"\d{4}-\d\d-\d\d", c := text(m.get("checked"), 10)) else "", "pts": []}
    for p in m.get("pts", []):
        q, x = text(p.get("q"), 40), p.get("x") if isinstance(p.get("x"), dict) else {}
        out["pts"].append({"n": text(p.get("n"), 120), "q": q if q in QUANTITIES and q != "calc" else "", "a": text(p.get("a"), 20), "u": text(p.get("u"), 20), "t": text(p.get("t"), 10), "s": text(p.get("s"), 20),
                           "fn": whole(p.get("fn"), (1, 2, 3, 4), 0), "o": order(p.get("o")), "d": whole(p.get("d"), NEAR, None), "x": {k: x[k] for k in KEEP if isinstance(x.get(k), (int, float, str, bool))}})
    return out


def _reg(m: dict, p: dict) -> tuple[dict | None, list[tuple[str, str]]]:
    """一個點 → 型號檔裡的寫法，和哪一格不對。"""
    bad, d = [], {}
    a, fc = intake.address(p["a"], intake.STYLES[m["style"]])
    fn = fc or p["fn"] or m["fn"]
    if not p["a"]:
        bad.append(("a", "還沒填位址"))
    elif a is None:
        bad.append(("a", f"「{p['a']}」和「{intake.STYLES[m['style']]}」對不起來"))
    typ = "bit" if fn < 3 else p["t"]
    if typ not in T.SIZES or typ == "bit" and fn > 2:
        bad.append(("t", "請選資料型別"))
    s = intake._number(p["s"]) if p["s"] else 1.0
    if not s:
        bad.append(("s", "倍率要是 0 以外的數字"))
    dim = QUANTITIES[p["q"]].dim
    if p["u"] not in units.UNITS[dim]:
        bad.append(("u", "請選單位"))
    if a is not None and typ in T.SIZES:
        a += m["shift"] if p["d"] is None else p["d"]
        if not 0 <= a <= 0xFFFF - T.SIZES[typ] + 1:
            bad.append(("a", f"「{p['a']}」換算後超出範圍"))
    if bad:
        return None, bad
    order = (p["o"] or m["order"]) if T.SIZES[typ] > 1 else m["order"]
    d = {"address": a, "type": typ, **({"scale": s} if s != 1 else {}), **({"unit": p["u"]} if p["u"] != units.standard(dim).id else {}),
         **({"word_order": order} if order != m["order"] else {}), **({"function": fn} if fn != m["fn"] else {}), **p["x"]}
    return d, []


def check(m: dict) -> dict:
    """每一點對不對。rows 和 pts 一一對應：{bad: [[欄位, 原因]]}，不收集的是 {off: True}。"""
    first, rows, n = {}, [], 0
    for i, p in enumerate(m["pts"]):
        if not p["q"]:
            rows.append({"off": True, "bad": []})
            continue
        _, bad = _reg(m, p)
        if (j := first.setdefault(p["q"], i)) != i:
            bad.insert(0, ("q", f"「{QUANTITIES[p['q']].name}」在第 {j + 1} 列已經有了，同一個項目只能有一個"))
        n += 1
        rows.append({"bad": [list(b) for b in bad]})
    return {"rows": rows, "n": n, "off": len(rows) - n, "err": sum(bool(r["bad"]) for r in rows)}


def build(m: dict, mid: str) -> dict:
    """畫面上的型號 → 型號檔的內容。"""
    c = check(m)
    if c["err"]:
        i = next(i for i, r in enumerate(c["rows"]) if r["bad"])
        raise ValueError(f"第 {i + 1} 列「{m['pts'][i]['n'] or QUANTITIES[m['pts'][i]['q']].name}」：{c['rows'][i]['bad'][0][1]}")
    if not c["n"]:
        raise ValueError("至少要有一個點選了量測項目")
    pts = {}
    for p in m["pts"]:
        if p["q"]:
            d, _ = _reg(m, p)
            pts[p["q"]] = {**d, **({"label": p["n"]} if p["n"] else {}), "at": p["a"], **({"shift": p["d"]} if p["d"] is not None else {})}
    out = {"id": mid, "name": m["name"], "function": m["fn"], "word_order": m["order"], "max_gap": m["gap"],
           "manual": {"style": m["style"], **({"shift": m["shift"]} if m["shift"] else {}), **({"checked": m["checked"]} if m["checked"] else {})}, "points": pts}
    T.parse(out)
    return out


def easy(d: dict) -> bool:
    """能不能在畫面上修改。多迴路和好幾段相加的，畫面表達不出來。"""
    return not d.get("channels") and bool(d.get("points")) and not any(p.get("plus") for p in d["points"].values())


def show(d: dict) -> dict:
    """型號檔 → 畫面上的型號。有人直接改過檔案、和手冊的寫法對不起來時，改列實際的位址。"""
    t = T.parse(d)
    man = d.get("manual") if isinstance(d.get("manual"), dict) else {}
    m = {"name": t.name, "style": man.get("style"), "fn": t.defaults["function"], "order": t.defaults["word_order"], "shift": man.get("shift"), "gap": t.max_gap, "checked": man.get("checked"), "pts": []}
    for q, p in d["points"].items():
        reg = t.points[q].regs[0]
        m["pts"].append({"n": p.get("label"), "q": q, "a": p.get("at"), "u": T.unit_of(q, p.get("unit"), "").id, "t": reg.type, "s": f"{reg.scale:.12g}" if reg.scale != 1 else "",
                         "fn": reg.function if reg.function != m["fn"] else 0, "o": reg.order if reg.order != m["order"] else "", "d": p.get("shift"), "x": {k: p[k] for k in KEEP if k in p}})
    m = clean(m)
    real = lambda: [(x["address"], x.get("function", m["fn"])) if (x := _reg(m, p)[0]) else None for p in m["pts"]]
    want = [(t.points[p["q"]].regs[0].address, t.points[p["q"]].regs[0].function) for p in m["pts"]]
    if real() != want:
        m |= {"style": 0, "shift": 0}
        for p, (a, fn) in zip(m["pts"], want):
            p |= {"a": str(a), "d": None, "fn": fn if fn != m["fn"] else 0}
    return m


# ---------------------------------------------------------------- 試讀
def _value(p: dict, reg: dict, order: str, words: list[int]) -> list:
    """[設備單位的數值, 看起來合不合理]"""
    r = T.Reg(3, 0, reg["type"], float(reg.get("scale", 1)), order, bool(reg.get("abs")), float(reg.get("add", 0)))
    v = T.decode_reg(r, words) + r.add
    v = abs(v) if r.absolute else v
    if not math.isfinite(v):
        return [None, False]
    u, q = units.UNITS[QUANTITIES[p["q"]].dim][p["u"]], QUANTITIES[p["q"]]
    return [v, q.lo <= v * u.k + u.add <= q.hi and (v == 0 or abs(v) >= 1e-6)]


def trial(client, wait, unit: int, m: dict, at: int | None = None) -> dict:
    """讀一次。每一點都給四種字組順序的結果；拿來和面板核對的那一點，前後差 1 的位址也讀。只讀，不寫。

    wait：兩次讀取之間停一下，線路要停了就丟出 CommError。"""
    regs = {i: d for i, p in enumerate(m["pts"]) if p["q"] and (d := _reg(m, p)[0])}
    if not regs:
        raise ValueError("還沒有可以讀的點，請先選量測項目和位址")
    if at not in regs:
        at = min(regs, key=lambda i: (FIRST.index(m["pts"][i]["q"]) if m["pts"][i]["q"] in FIRST else 9, -T.SIZES[regs[i]["type"]], i))
    fn = lambda d: d.get("function", m["fn"])
    end, mem, why, gap = time.monotonic() + READ_S, {}, {}, GAP

    def read(f: int, a: int, n: int) -> None:
        for again in (True, False):
            if time.monotonic() > end:
                raise CommError("設備回應太慢，時間到了還沒讀完", "timeout")
            wait()
            try:
                mem.update({(f, a + i): w for i, w in enumerate(client.read(unit, f, a, n))})
                return
            except CommError as e:
                if e.kind not in ("timeout", "protocol") or not again:
                    raise

    error, down = "", False
    try:
        want = [T.Reg(fn(d), d["address"], d["type"]) for d in regs.values()]
        for b in T.plan_blocks(want, GAP):
            try:
                read(b.function, b.start, b.count)
            except CommError as e:
                if not e.refused:
                    raise
                mine = [r for r in want if r.function == b.function and b.start <= r.address < b.start + b.count]
                if len({r.address for r in mine}) > 1:      # 中間有不存在的位址，這種電表要分開讀
                    gap = 0
                for r in dict.fromkeys(mine):
                    try:
                        read(r.function, r.address, r.size)
                    except CommError as x:
                        if not x.refused:
                            raise
                        why[r.function, r.address] = "設備說沒有這個位址"
        d = regs[at]
        for k in NEAR[1:]:
            a, n = d["address"] + k, T.SIZES[d["type"]]
            if 0 <= a <= 0x10000 - n and any((fn(d), a + i) not in mem for i in range(n)):
                try:
                    read(fn(d), a, n)
                except CommError as x:
                    if not x.refused:
                        raise
    except CommError as e:
        error, down = str(e), e.kind == "connect"

    def values(i: int, k: int = 0) -> dict | None:
        d = regs[i]
        words = [mem.get((fn(d), d["address"] + k + j)) for j in range(T.SIZES[d["type"]])]
        return None if None in words else {o: _value(m["pts"][i], d, o, words) for o in (T.ORDERS if len(words) > 1 else T.ORDERS[:1])}

    out = [{"i": i, "v": values(i), "why": why.get((fn(d), d["address"]), "")} for i, d in regs.items()]
    near = {str(k): v for k in NEAR if (v := values(at, k))}
    got = bool(near) or any(x["v"] for x in out)
    if not got and not error:
        error = "設備有回應，但說這些位址都不存在。請核對位址和功能碼"
    return {"ok": got, "error": error, "down": down, "gap": gap, "at": at, "near": near, "pts": out}


def read_once(ln, unit: int, m: dict, at: int | None, client=None, stop=None) -> dict:
    """client：借用正在收集的連線；沒有就自己連，讀完關掉。"""
    own = client is None
    client = client or ModbusTCPClient(ln.host, ln.port, ln.timeout_s)

    def wait() -> None:
        if stop is not None and (stop.wait(ln.gap_ms / 1000) if ln.gap_ms else stop.is_set()):
            raise CommError("正在重新啟動或關閉，請稍後再試", "timeout")
        if stop is None and ln.gap_ms:
            time.sleep(ln.gap_ms / 1000)
    try:
        return trial(client, wait, unit, m, at)
    finally:
        if own:
            client.close()


# ---------------------------------------------------------------- 存檔
_TOP = ("id", "name", "protocol", "function", "word_order", "max_gap", "manual", "points", "channels")
_POINT = ("address", "type", "scale", "add", "unit", "word_order", "function", "speed", "abs", "plus", "label", "at", "shift", "offset", "step")
_rev = lambda text: hashlib.sha256(text.encode()).hexdigest()[:16]


def _tidy(d: dict) -> dict:
    """別人給的型號檔：只留認得的欄位。"""
    pts = lambda x: {str(q): {k: v for k, v in p.items() if k in _POINT} for q, p in (x or {}).items()}
    out = {k: d[k] for k in _TOP if k in d}
    if "points" in out:
        out["points"] = pts(out["points"])
    if c := out.get("channels"):
        out["channels"] = {**{k: c[k] for k in ("count", "group_size", "groups")}, "points": pts(c.get("points"))}
    return out


class Models:
    """自己加的型號。每次存檔、刪除都會在設定紀錄留一版。"""

    def __init__(self, site_file: Path, history):
        self.site, self.folder, self.history = site_file, site_file.parent / "templates", history

    def _files(self) -> dict[str, tuple[Path, str, dict]]:
        out = {}
        for f in sorted(self.folder.glob("*.yaml")) if self.folder.is_dir() else []:
            text = f.read_text(encoding="utf-8")
            d = yaml.safe_load(text)
            if isinstance(d, dict) and d.get("id"):
                out[str(d["id"])] = (f, text, d)
        return out

    def _site(self) -> dict:
        return (yaml.safe_load(self.site.read_text(encoding="utf-8")) or {}) if self.site.is_file() else {}

    def used(self, mid: str) -> list[str]:
        return [str(x.get("name") or x.get("id")) for x in self._site().get("devices") or [] if mid in (str(x.get("template")), *(str(c.get("template")) for c in x.get("circuits") or []))]

    def list(self) -> list[dict]:
        out = []
        for mid, (_, text, d) in self._files().items():
            if d.get("protocol", intake.MODBUS) == intake.MODBUS:
                man = d.get("manual") if isinstance(d.get("manual"), dict) else {}
                out.append({"id": mid, "rev": _rev(text), "name": str(d.get("name") or mid), "n": len(d.get("points") or (d.get("channels") or {}).get("points") or {}), "channels": (d.get("channels") or {}).get("count", 0),
                            "easy": easy(d), "mine": "manual" in d, "checked": str(man.get("checked") or ""), "used": self.used(mid)})
        return sorted(out, key=lambda x: x["name"])

    def open(self, mid: str) -> dict:
        _, text, d = self._get(mid)
        if not easy(d):
            raise ValueError("這個型號是多迴路或特殊寫法，不能在畫面上修改")
        return {"id": mid, "rev": _rev(text), "m": show(d)}

    def _get(self, mid: str):
        got = self._files().get(mid)
        if not got:
            raise ValueError("找不到這個型號，可能剛被別人刪除了")
        return got

    def _name(self, name: str, mid: str) -> str:
        """名稱能不能用：匯入時是照名稱找型號，重複就分不出來。"""
        name = re.sub(r"\s+", " ", name).strip()
        if not name:
            raise ValueError("請填型號名稱")
        if len(name) > MAX_NAME:
            raise ValueError(f"型號名稱最多 {MAX_NAME} 個字")
        if not re.search(r"\w", name):
            raise ValueError("型號名稱要有文字或數字")
        got, sure = intake.model_of(name, T.load_dir(T.BUILTIN_DIR))
        if got and sure:
            raise ValueError(f"「{name}」和內建的型號同名，請換一個名稱")
        if other := next((x for x, (_, _, d) in self._files().items() if x != mid and intake.squash(name) in (intake.squash(str(d.get("name") or x)), intake.squash(x))), None):
            raise ValueError(f"已經有「{self._files()[other][2].get('name') or other}」這個型號了，請換一個名稱")
        return name

    def _id(self, name: str) -> str:
        base = "m-" + (re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKC", name).lower()).strip("-")[:40].strip("-") or "model")
        have = {x.lower() for x in (*T.load_dir(T.BUILTIN_DIR), *self._files())} | ({f.stem.lower() for f in self.folder.glob("*.yaml")} if self.folder.is_dir() else set())
        return next(x for n in range(1, 10_000) if (x := base if n == 1 else f"{base}-{n}") not in have)

    def _fits(self, name: str, text: str | None) -> None:
        """換成新的型號檔以後，現在的設定還要讀得懂，不然下次會開不起來。"""
        site = self._site()
        if not site:
            return
        with tempfile.TemporaryDirectory() as tmp:
            for f in self.folder.glob("*.yaml") if self.folder.is_dir() else []:
                (Path(tmp) / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            ok = lambda: config.parse(yaml.safe_load(yaml.safe_dump(site)), Path(tmp), self.site.parent)
            try:
                ok()
            except (ValueError, TypeError, KeyError, AttributeError):       # 本來就讀不懂，不是這次造成的
                return
            (Path(tmp) / name).unlink(missing_ok=True) if text is None else (Path(tmp) / name).write_text(text, encoding="utf-8")
            try:
                ok()
            except (ValueError, TypeError, KeyError, AttributeError) as e:
                raise ValueError(f"這樣改以後，現在的設定會讀不懂，所以沒有存：{e}") from None

    def _write(self, f: Path, d: dict, who: str, why: str) -> None:
        text = importers.dump_yaml(d)
        self._fits(f.name, text)
        self.history.note()                         # 直接改檔案還沒記到的，先留一版
        try:
            write_text(f, text)
        except OSError as e:
            raise ValueError(f"型號檔寫不進去：{e.strerror or e}。請確認 {self.folder} 可以寫入") from None
        self.history.note(who, why)

    def save(self, m: dict, mid: str, rev: str, who: str) -> dict:
        m = clean(m)
        old = self._get(mid) if mid else None
        if old and _rev(old[1]) != rev:
            raise ValueError("這個型號剛被別人改過。請先離開，再重新打開來改")
        m["name"] = self._name(m["name"], mid)
        new = mid or self._id(m["name"])
        d = build(m, new)
        self._write(old[0] if old else self.folder / f"{new}.yaml", d, who, f"{'修改' if old else '新增'}電表型號「{m['name']}」")
        return {"id": new, "name": m["name"], "used": self.used(new)}

    def drop(self, mid: str, rev: str, who: str) -> dict:
        f, text, d = self._get(mid)
        if _rev(text) != rev:
            raise ValueError("這個型號剛被別人改過，請重新整理再看一次")
        name = str(d.get("name") or mid)
        if (used := self.used(mid)) and mid not in T.load_dir(T.BUILTIN_DIR):
            raise ValueError(f"有 {len(used)} 台設備正在用「{name}」：{'、'.join(used[:10])}{' 等' if len(used) > 10 else ''}。刪掉就讀不到它們了，請先把這些設備換成別的型號，或刪除設備並存檔")
        self._fits(f.name, None)
        self.history.note()
        try:
            f.unlink()
        except OSError as e:
            raise ValueError(f"刪不掉：{e.strerror or e}") from None
        self.history.note(who, f"刪除電表型號「{name}」")
        return {"id": mid, "name": name}

    def file(self, mid: str) -> dict:
        _, text, d = self._get(mid)
        return {"text": text, "name": "電表型號_" + re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(d.get("name") or mid)) + ".yaml"}

    def take(self, text: str, who: str, over: bool = False) -> dict:
        """匯入一個型號檔。同名的要再問一次才換掉。"""
        bad = "這不是電表型號檔。請選從這裡匯出的「電表型號_….yaml」"
        try:
            text = text.removeprefix("\ufeff")
            if any(isinstance(t, (yaml.AliasToken, yaml.AnchorToken)) for t in yaml.scan(text)):
                raise ValueError(bad)
            d = yaml.safe_load(text)
            if not isinstance(d, dict) or not (d.get("points") or d.get("channels")):
                raise ValueError(bad)
            d = _tidy(d)
            if d.get("protocol", intake.MODBUS) != intake.MODBUS:
                raise ValueError("只能匯入 Modbus 電表的型號檔")
            t = T.parse({**d, "id": "x"})
            for ch in range(1, t.channels["count"] + 1) if t.channels else ():
                t.channel_points(ch)
        except T.ConfigError as e:
            raise ValueError(f"這個型號檔的內容不對：{str(e).replace('範本「x」的 ', '')}") from None
        except (yaml.YAMLError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
            raise ValueError(bad) from None
        name = str(d.get("name") or d.get("id") or "")
        same = next((x for x, (_, _, o) in self._files().items() if intake.squash(str(o.get("name") or x)) == intake.squash(name)), "")
        if same and not over:
            return {"same": self._files()[same][2].get("name") or same, "used": self.used(same)}
        name = self._name(name, same)
        mid = same or self._id(name)
        d = {**d, "id": mid, "name": name}
        self._write(self._files()[same][0] if same else self.folder / f"{mid}.yaml", d, who, f"匯入電表型號「{name}」")
        return {"id": mid, "name": name, "used": self.used(mid)}
