"""系統設定的「電價與契約容量」：從哪個月起改用新的契約容量、電價和碳排係數。

畫面送來整份清單，這裡只改有動的欄位。影響哪些月份用計算電費的同一套查法比較新舊設定，畫面不另外算。
"""
from __future__ import annotations

import copy
import math
import re
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from . import tariff
from .templates import ConfigError

KEYS = {"kw": "contract_kw", "tariff": "tariff", "cf": "carbon_factor"}
EXTRA = {"semi_kw": "半尖峰契約", "sat_kw": "週六半尖峰契約", "off_kw": "離峰契約"}
MAX_KW, MAX_CF, MAX_ROWS, FIRST, AHEAD = 1_000_000, 2, 60, "2020-01", 5
CF = .467                               # 設定檔沒寫時的碳排係數，和 config 相同


def _int(x):
    return int(x) if isinstance(x, float) and x == int(x) else x


def ym(m: str) -> str:
    return f"{m[:4]} 年 {int(m[5:])} 月"


def _month(s: dict, t: float | None = None) -> str:
    return f"{datetime.fromtimestamp(time.time() if t is None else t, timezone(timedelta(hours=float(s.get('utc_offset_h', 8))))):%Y-%m}"


def _next(m: str, n: int = 1) -> str:
    k = int(m[:4]) * 12 + int(m[5:]) - 1 + n
    return f"{k // 12}-{k % 12 + 1:02}"


# ---------------------------------------------------------------- 讀設定檔
def _tariff(raw) -> dict | None:
    """電價給畫面看的樣子。own 是有沒有自訂單價，days 是另外補的離峰日有幾天；內容不在網頁上改。"""
    t = tariff.parse(raw)
    return t and {"plan": t.plan, "pf": _int(t.pf), **{k: _int(getattr(t, k)) for k in EXTRA}, "own": bool(t.rates), "days": len(t.offdays)}


def _values(raw: dict) -> dict:
    """一筆裡有寫的項目。契約容量 0 就是沒有。"""
    out = {}
    if "contract_kw" in raw:
        out["kw"] = _int(float(raw["contract_kw"] or 0)) or None
    if "tariff" in raw:
        out["tariff"] = _tariff(raw["tariff"])
    if "carbon_factor" in raw:
        out["cf"] = _int(float(raw["carbon_factor"]))
    return out


def _first(s: dict) -> dict:
    return {"kw": None, "tariff": None, "cf": CF} | _values({k: s[k] for k in KEYS.values() if s.get(k) is not None})


def show(s: dict) -> dict:
    """設定檔現在的值，給畫面用。site 是設定檔的那一段。"""
    try:
        tariff.parse_changes(s.get("changes"))
        rows = [{"from": x["from"], "was": x["from"]} | _values(x) for x in s.get("changes") or []]
        now = _month(s)
        return {"first": _first(s), "changes": rows, "now": now, "min": FIRST, "max": _next(now, AHEAD * 12), "max_rows": MAX_ROWS,
                "plans": {k: {"name": v["name"], "semi": tariff.SEMI in v["contract"]} for k, v in tariff.PLANS.items()}}
    except (ConfigError, TypeError, ValueError, AttributeError) as e:
        return {"error": f"設定檔的契約容量、電價或碳排係數讀不懂，請先修好設定檔。{e if isinstance(e, ConfigError) else ''}"}


# ---------------------------------------------------------------- 檢查畫面送來的
def _number(v, name: str, low: float, high: float, above: bool = False):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v > high or v < low or (above and v <= low):
        raise ValueError(f"{name}要{'大於' if above else '在'} {low:g}{'，最多' if above else ' 到'} {high:,}{'' if above else ' 之間'}")
    return _int(v)


def _ask_tariff(v, where: str) -> dict:
    if not isinstance(v, dict) or v.get("plan") not in tariff.PLANS:
        raise ValueError(f"{where}的電價種類不對，請重新選")
    plan = tariff.PLANS[v["plan"]]
    out = {"plan": v["plan"], "pf": None if v.get("pf") is None else _number(v["pf"], f"{where}的平均功率因數", 0, 1, True)}
    for k, name in EXTRA.items():
        out[k] = _number(v.get(k) or 0, f"{where}的{name}", 0, MAX_KW)
    if out["semi_kw"] and tariff.SEMI not in plan["contract"]:
        raise ValueError(f"{where}選了{plan['name']}，沒有半尖峰契約，請把它清空")
    return out | {"own": v.get("own") is True}


def _ask(x: dict, where: str) -> dict:
    """一筆的內容，只看有送來的項目。"""
    out = {}
    if "kw" in x:
        out["kw"] = None if x["kw"] is None else _number(x["kw"], f"{where}的契約容量", 0, MAX_KW, True)
    if "tariff" in x:
        out["tariff"] = None if x["tariff"] is None else _ask_tariff(x["tariff"], where)
    if "cf" in x:
        out["cf"] = _number(x["cf"], f"{where}的碳排係數", 0, MAX_CF)
    return out


def _same(a, b) -> bool:
    strip = lambda t: t and {k: v for k, v in t.items() if k != "days"}
    return strip(a) == strip(b) if isinstance(a, dict) or isinstance(b, dict) else a == b


def _put_tariff(new: dict, old: dict | None, rates: dict | None) -> dict:
    """寫進設定檔的電價。old 是這一筆原本的，離峰日和認得的寫法留著；rates 是要沿用的自訂單價。"""
    out = {k: v for k, v in (old or {}).items() if k not in ("plan", "pf", "rates", *EXTRA)}
    out = {"plan": new["plan"], **({} if new["pf"] is None else {"pf": new["pf"]}), **{k: new[k] for k in EXTRA if new[k]}, **out}
    return out | ({"rates": copy.deepcopy(rates)} if new["own"] and rates else {})


def _days(s: dict) -> dict[str, object]:
    """所有組寫的離峰日：{日期: 原本的寫法}"""
    ts = [s.get("tariff"), *(x.get("tariff") for x in s.get("changes") or [])]
    return {str(d): d for t in ts if isinstance(t, dict) for d in t.get("offdays") or []}


def _rates(t) -> dict | None:
    return (t or {}).get("rates") or None


def apply(s: dict, b: dict) -> list[str]:
    """把畫面送來的清單放進 s（設定檔的 site）。回傳會一起刪掉、要再確認的內容。"""
    now = show(s)
    if "error" in now:
        raise ValueError(now["error"])
    rows = b.get("changes")
    if not isinstance(b.get("first"), dict) or not isinstance(rows, list) or not all(isinstance(x, dict) and isinstance(x.get("from"), str) for x in rows):
        raise ValueError("送來的電價與契約容量格式不對")
    if len(rows) > max(MAX_ROWS, len(now["changes"])):
        raise ValueError(f"最多 {MAX_ROWS} 筆，現在有 {len(rows)} 筆")
    days, lost = _days(s), []
    raw, was = {x["from"]: x for x in s.get("changes") or []}, {x["from"]: x for x in now["changes"]}
    # 一開始的值
    first, new = now["first"], {"kw": None, "tariff": None, "cf": CF} | _ask(b["first"], "一開始的值")
    before = [("", s.get("tariff"))]            # 每個月起寫了什麼電價，新的一筆要沿用前一筆的自訂單價
    for k, key in KEYS.items():
        if _same(new[k], first[k]):
            continue
        old = s.get(key)
        if k == "tariff":
            if _rates(old) and not (new[k] and new[k]["own"] and new[k]["plan"] == first[k]["plan"]):
                lost.append("一開始的自訂單價")
            if new[k] and new[k]["own"] and not (first[k] and first[k]["plan"] == new[k]["plan"]):
                new[k]["own"] = False
        if new[k] is None:
            s.pop(key, None)
        else:
            s[key] = _put_tariff(new[k], old, _rates(old)) if k == "tariff" else new[k]
    before[0] = ("", s.get("tariff"))
    # 依月份的每一筆
    out, seen, touched, used = [], set(), set(), set()
    plain = sorted(raw) == list(raw)
    for x in sorted(rows, key=lambda x: x["from"]):
        m, old = x["from"], raw.get(x.get("was")) if isinstance(x.get("was"), str) else None
        if old is not None and old["from"] in used:
            raise ValueError("送來的電價與契約容量格式不對")
        used |= {old["from"]} if old else set()
        where = ym(m) if re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", m) else "這一筆"
        if m in seen:
            raise ValueError(f"{where}有兩筆，同一個月請合成一筆")
        seen.add(m)
        v, o = _ask(x, where), {k: y for k, y in (was[old["from"]] if old else {}).items() if k in KEYS}
        moved = old is None or old["from"] != m
        if moved and not (where != "這一筆" and FIRST <= m <= now["max"]):
            raise ValueError(f"從哪個月起要在 {ym(FIRST)}到 {ym(now['max'])}之間")
        if not v:
            raise ValueError(f"{where}沒有選要改什麼，請至少勾選一項")
        if "tariff" in v and v["tariff"] is None:
            raise ValueError(f"{where}的電價種類不對，請重新選")
        row = dict(old or {})
        if moved:
            row = {"from": m} | {k: y for k, y in row.items() if k != "from"}
        for k, key in KEYS.items():
            if k not in v:
                row.pop(key, None)
            elif k not in o or not _same(v[k], o[k]):
                if k == "tariff":
                    src = (old or {}).get(key) if k in o else before[-1][1]           # 修改就看自己原本的，新加的看前一筆的
                    if not (isinstance(src, dict) and str(src.get("plan", "hv3")) == v[k]["plan"]):
                        v[k]["own"] = False
                    row[key] = _put_tariff(v[k], (old or {}).get(key), _rates(src))
                else:
                    row[key] = 0 if v[k] is None else v[k]
        if old and _rates(old.get("tariff")) and not _rates(row.get("tariff")):
            lost.append(f"{ym(old['from'])}起的自訂單價")
        if row != old:
            touched.add(m)
        if "tariff" in row:
            before.append((m, row["tariff"]))
        out.append(row)
    lost += [f"{ym(m)}起的自訂單價" for m, x in raw.items() if m not in used and _rates(x.get("tariff"))]
    if not plain:                               # 原本沒有照月份排，就不動順序，新的放後面
        at = {m: i for i, m in enumerate(raw)}
        by = {x["from"]: x.get("was") for x in rows}
        out.sort(key=lambda r: at.get(by[r["from"]], len(at)))
    if out:
        s["changes"] = out
    else:
        s.pop("changes", None)
    # 離峰日是日期，不屬於哪一筆：刪掉的那一筆有寫，就移到別組，以前的月份才不會變
    left = {d: y for d, y in days.items() if d not in _days(s)}
    if left:
        home = next((t for t in (s.get("tariff"), *(x.get("tariff") for x in out)) if isinstance(t, dict)), None)
        if home is None:
            lost.append("補充的離峰日 " + "、".join(sorted(left)))
        else:
            home["offdays"] = [*(home.get("offdays") or []), *left.values()]
    _useless(s, touched)
    return lost


def _useless(s: dict, touched: set[str]) -> None:
    """這次新增或改過的每一筆，要真的和前一筆不同。"""
    base, cs = (s.get("contract_kw") or None, tariff.parse(s.get("tariff")), s.get("carbon_factor", CF)), tariff.parse_changes(s.get("changes"))
    for i, c in enumerate(cs):
        if c.month in touched and _flat(tariff.terms(*base, cs[:i + 1], c.month)) == _flat(tariff.terms(*base, cs[:i], c.month)):
            raise ValueError(f"{ym(c.month)}起的值和前一筆完全相同，沒有改變")


# ---------------------------------------------------------------- 說明改了什麼、影響哪些月份
def _flat(t: tariff.Terms) -> tuple:
    """不看離峰日：那是日期，只影響寫到的那幾天。"""
    return t.contract_kw, t.tariff and replace(t.tariff, offdays=frozenset()), t.carbon_factor


def _say(k: str, v) -> str:
    if k == "kw":
        return "沒有" if v is None else f"{v:,.10g} kW"
    if k == "cf":
        return f"{v:g} kg/kWh"
    if v is None:
        return "沒有設定"
    more = ([] if v["pf"] is None else [f"功率因數 {v['pf']:g}"]) + [f"{n} {v[x]:,.10g} kW" for x, n in EXTRA.items() if v[x]] + ["自訂單價"] * v["own"]
    return tariff.PLANS[v["plan"]]["name"] + (f"（{'、'.join(more)}）" if more else "")


NAME = {"kw": "契約容量", "tariff": "電價", "cf": "碳排係數"}


def _edits(a: dict, b: dict, pairs: dict[str, str]) -> list[str]:
    """逐條寫改了什麼。pairs 是 {新的月份: 原本的月份}"""
    out = [f"一開始的{NAME[k]}：從 {_say(k, a['first'][k])} 改成 {_say(k, b['first'][k])}" for k in KEYS if not _same(a["first"][k], b["first"][k])]
    olds, kept = {x["from"]: x for x in a["changes"]}, set(pairs.values())
    for x in sorted(b["changes"], key=lambda x: x["from"]):
        o, m = olds.get(pairs.get(x["from"])), ym(x["from"])
        if o is None:
            out.append(f"新增 {m}起：" + "、".join(f"{NAME[k]} {_say(k, x[k])}" for k in KEYS if k in x))
            continue
        if o["from"] != x["from"]:
            out.append(f"{ym(o['from'])}起的那一筆，改成從 {m}起")
        for k in KEYS:
            if (k in o) != (k in x):
                out.append(f"{m}起：" + (f"加上{NAME[k]} {_say(k, x[k])}" if k in x else f"不再改{NAME[k]}"))
            elif k in x and not _same(o[k], x[k]):
                out.append(f"{m}起的{NAME[k]}：從 {_say(k, o[k])} 改成 {_say(k, x[k])}")
    return out + [f"刪除 {ym(m)}起的那一筆：" + "、".join(f"{NAME[k]} {_say(k, x[k])}" for k in KEYS if k in x) for m, x in olds.items() if m not in kept]


def spans(old, new) -> dict[str, list[tuple[str, str]]]:
    """新舊設定算起來不同的月份：{"電費"｜"碳排": [(起, 迄)]}。起是空的代表從一開始，迄是空的代表以後都是。"""
    marks = sorted({"", *(c.month for c in (*old.changes, *new.changes))})
    out = {"電費": [], "碳排": []}
    for i, m in enumerate(marks):
        a, b = _flat(old.in_month(m)), _flat(new.in_month(m))
        end = _next(marks[i + 1], -1) if i + 1 < len(marks) else ""
        for k, diff in (("電費", a[:2] != b[:2]), ("碳排", a[2] != b[2])):
            if not diff:
                continue
            if out[k] and out[k][-1][1] and m == _next(out[k][-1][1]):
                out[k][-1] = (out[k][-1][0], end)
            else:
                out[k].append((m, end))
    return out


def _effects(old, new, now: str) -> list[dict]:
    past, later = {}, []
    for k, xs in spans(old, new).items():
        for a, b in xs:
            if a <= now:
                stop = "到現在" if not b or b >= now else f"到 {ym(b)}"
                text = ("從一開始" if not a else ym(a)) + ("" if a and a == b else stop)
                past.setdefault(text, []).append(k)
            else:
                later.append(a)
    out = [{"text": f"會重算{'' if t.startswith('從') else ' '}{t}的{'和'.join(ks)}。", "warn": True} for t, ks in past.items()]
    if not past and later:
        out.append({"text": f"{ym(min(later))}起才生效，以前的月份不變。", "warn": False})
    return out


def check(s: dict, b: dict, parse) -> dict:
    """檢查畫面送來的清單，套用到 s。parse 把整段 site 讀成案場設定。回傳改了什麼、影響和會一起刪掉的內容。"""
    a, old = show(s), parse(s)
    lost = apply(s, b)
    new, c = parse(s), show(s)
    pairs = {x["from"]: x["was"] for x in b["changes"] if isinstance(x.get("was"), str) and x["was"] in {y["from"] for y in a["changes"]}}
    lines = _edits(a, c, pairs)
    notes = _effects(old, new, a["now"]) if lines else []
    if any(not _same(a["first"][k], c["first"][k]) for k in KEYS) and any(not x and k for k, xs in spans(old, new).items() for x, _ in xs):
        if any(a["first"][k] not in (None, CF if k == "cf" else None) and not _same(a["first"][k], c["first"][k]) for k in KEYS):
            notes.append({"text": "改的是一開始的值，第一筆變更以前的月份都會重算。如果是最近才改的，請改回來，再按「從某個月起改用新的值」。", "warn": True})
    last, ms = _next(a["now"], -1), {c.month for c in new.changes}
    bill = lambda x, m: bool((t := x.in_month(m)).tariff and t.contract_kw)
    if any(bill(new, m) and not bill(old, m) for m in {last, a["now"], *(m for m in ms if m > last)}):
        notes.append({"text": "設定電價和契約容量以後，用電月報會列出電費，包含自動寄給業主的月報。", "warn": True})
    return {"lines": lines, "notes": notes, "lost": lost}
