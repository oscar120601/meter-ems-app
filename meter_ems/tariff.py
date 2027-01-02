"""台電時間電價：時段判斷、每月電費試算、超約附加費、契約容量建議。只讀資料庫。"""
from __future__ import annotations

import calendar
import math
import re
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

from .store import B15
from .templates import ConfigError
from .tree import net

DAY = 86400
PEAK, SEMI, SAT, OFF = "peak", "semi", "sat", "off"
PERIODS = {PEAK: "尖峰", SEMI: "半尖峰", SAT: "週六半尖峰", OFF: "離峰"}
FIRST = "2025-10"                    # PLANS 這組單價的實施月份；2026 年 12 月的審議會決議不調整

# 單價含營業稅，每個項目依序是 (夏月, 非夏月)。契約單價是元／瓩／月，流動電費是元／度
_HOURS3 = {"summer": {PEAK: [(16, 22)], SEMI: [(9, 16), (22, 24)]}, "winter": {SEMI: [(6, 11), (14, 24)]}}
_HOURS2 = {"summer": {PEAK: [(9, 24)]}, "winter": {PEAK: [(6, 11), (14, 24)]}}
_SAT = {"summer": [(9, 24)], "winter": [(6, 11), (14, 24)]}
PLANS = {
    "hv3": {"name": "高壓三段式（尖峰時間固定）", "summer": ("05-16", "10-15"), "hours": _HOURS3, "min_kw": 100, "fixed": 0,
            "contract": {"regular": (223.60, 166.90), SEMI: (166.90, 166.90), SAT: (44.70, 33.30), OFF: (44.70, 33.30)},
            "energy": {PEAK: (9.39, None), SEMI: (5.85, 5.47), SAT: (2.60, 2.41), OFF: (2.53, 2.32)}},
    "hv2": {"name": "高壓二段式", "summer": ("05-16", "10-15"), "hours": _HOURS2, "min_kw": 100, "fixed": 0,
            "contract": {"regular": (223.60, 166.90), SAT: (44.70, 33.30), OFF: (44.70, 33.30)},
            "energy": {PEAK: (6.75, 6.37), SAT: (2.77, 2.54), OFF: (2.71, 2.46)}},
    "lv3": {"name": "低壓電力三段式", "summer": ("06-01", "09-30"), "hours": _HOURS3, "min_kw": 1, "fixed": 262.50,
            "contract": {"regular": (236.20, 173.20), SEMI: (173.20, 173.20), SAT: (47.20, 34.60), OFF: (47.20, 34.60)},
            "energy": {PEAK: (8.12, None), SEMI: (5.02, 4.86), SAT: (2.50, 2.40), OFF: (2.23, 2.12)}},
}
# 之後的調價往這裡加，PLANS 的數字不要改，以前的月份才不會變：("2027-04", {"hv3": {"contract": {…}, "energy": {…}, "fixed": 0}, …})，只寫有變的
RAISES: list[tuple[str, dict]] = []
# 台電時間電價日曆表的離峰日（週日本來就是離峰，不列）
OFFDAYS = {
    2026: "01-01 02-16 02-17 02-18 02-19 02-20 02-21 02-28 04-04 05-01 06-19 09-25 09-28 10-10 12-25",
    2027: "01-01 02-04 02-05 02-06 02-08 02-09 02-10 04-05 05-01 06-09 09-15 09-28 10-25 12-25",
}


@dataclass
class Tariff:
    """案場設定檔 site.tariff 的內容。"""
    plan: str = "hv3"
    semi_kw: float = 0
    sat_kw: float = 0
    off_kw: float = 0
    pf: float | None = None
    offdays: frozenset = frozenset()
    rates: dict = field(default_factory=dict)       # 覆寫 PLANS 的 contract／energy／fixed


@dataclass(frozen=True)
class Terms:
    """某一個月適用的契約容量、電價和碳排係數。"""
    contract_kw: float | None
    tariff: Tariff | None                           # 沒有設定電價是 None，不能拿來給業主看電費
    carbon_factor: float
    offdays: frozenset = frozenset()

    @property
    def card(self) -> Tariff:
        """試算用的電價，沒有設定就用高壓三段式。"""
        return self.tariff or Tariff(offdays=self.offdays)


@dataclass(frozen=True)
class Change:
    """從 month（"2027-03"）起改用的值，只有寫到的項目。"""
    month: str
    values: dict


def terms(contract_kw, tariff: Tariff | None, carbon_factor: float, changes, month: str) -> Terms:
    """離峰日是日期，不是會變的值，所以每一組寫的合在一起用。"""
    v = {"contract_kw": contract_kw, "tariff": tariff, "carbon_factor": carbon_factor}
    days = frozenset().union(*(t.offdays for t in (tariff, *(c.values.get("tariff") for c in changes)) if t))
    for c in changes:
        if c.month <= month:
            v |= c.values
    if v["tariff"] and v["tariff"].offdays != days:
        v["tariff"] = replace(v["tariff"], offdays=days)
    return Terms(**v, offdays=days)


def by_month(site: dict) -> bool:
    """設定檔的 site 有沒有依月份改過契約容量。有的話，最上層的 contract_kw 只管最早的月份。"""
    xs = site.get("changes")
    return isinstance(xs, list) and any(isinstance(x, dict) and "contract_kw" in x for x in xs)


def parse_changes(xs) -> tuple[Change, ...]:
    """site 的 changes：[{from: "2027-03", contract_kw: 250}]，依月份排好。"""
    if xs is None:
        return ()
    if not isinstance(xs, list):
        raise ConfigError('site 的 changes 要寫成 [{from: "2027-03", contract_kw: 250}] 這種格式')
    out: dict[str, Change] = {}
    for i, x in enumerate(xs, 1):
        w = f"site 的 changes 第 {i} 筆"
        if not isinstance(x, dict):
            raise ConfigError(f'{w}要寫成 {{from: "2027-03", contract_kw: 250}} 這種格式')
        m = str(x.get("from") or "")
        if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", m):
            raise ConfigError(f"{w}的 from 是從哪一個月起，要寫成 2027-03 這種格式" + (f"，現在是「{m[:20]}」" if m else ""))
        w += f"（{m}）"
        if bad := set(x) - {"from", "contract_kw", "tariff", "carbon_factor"}:
            raise ConfigError(f"{w}沒有這個設定：{'、'.join(sorted(map(str, bad)))}。只能寫 contract_kw、tariff、carbon_factor")
        if len(x) < 2:
            raise ConfigError(f"{w}沒有寫要改什麼。可以寫 contract_kw、tariff、carbon_factor")
        if m in out:
            raise ConfigError(f"{w}和前面的月份重複，同一個月請合併成一筆")
        v = {}
        for k, name in (("contract_kw", "契約容量"), ("carbon_factor", "碳排係數")):
            if k in x:
                n = x[k]
                if isinstance(n, bool) or not isinstance(n, (int, float)) or not 0 <= n < math.inf:
                    raise ConfigError(f"{w}的 {k}（{name}）要是 0 以上的數字" + ("，沒有契約容量就寫 0" if k == "contract_kw" else ""))
                v[k] = float(n) or (None if k == "contract_kw" else 0.0)
        if "tariff" in x:
            if not isinstance(x["tariff"], dict):
                raise ConfigError(f"{w}的 tariff 要寫成 {{plan: hv3}} 這種格式")
            try:
                v["tariff"] = parse(x["tariff"])
            except ConfigError as e:
                raise ConfigError(f"{w}：{e}") from None
            except (TypeError, ValueError, AttributeError):
                raise ConfigError(f"{w}的 tariff 裡有看不懂的內容，請檢查數字和格式") from None
        out[m] = Change(m, v)
    return tuple(out[m] for m in sorted(out))


def parse(d) -> Tariff | None:
    if d is None:
        return None
    if not isinstance(d, dict):
        raise ConfigError("site 的 tariff 要寫成 {plan: hv3} 這種格式")
    if bad := set(d) - {"plan", "semi_kw", "sat_kw", "off_kw", "pf", "offdays", "rates"}:
        raise ConfigError(f"site 的 tariff 沒有這個設定：{'、'.join(sorted(map(str, bad)))}")
    plan = str(d.get("plan", "hv3"))
    if plan not in PLANS:
        raise ConfigError("tariff 的 plan 只能是 " + "、".join(f"{k}（{v['name']}）" for k, v in PLANS.items()))
    kw = {k: float(d.get(k) or 0) for k in ("semi_kw", "sat_kw", "off_kw")}
    if min(kw.values()) < 0:
        raise ConfigError("tariff 的契約容量不能是負的")
    if kw["semi_kw"] and SEMI not in PLANS[plan]["contract"]:
        raise ConfigError(f"{PLANS[plan]['name']}沒有半尖峰契約，請拿掉 semi_kw")
    pf = d.get("pf")
    if pf is not None and not 0 < float(pf) <= 1:
        raise ConfigError("tariff 的 pf 是平均功率因數，要在 0 到 1 之間，例如 0.95")
    days = frozenset(str(x) for x in d.get("offdays") or [])
    if bad := [x for x in days if not re.fullmatch(r"\d{4}-\d\d-\d\d", x)]:
        raise ConfigError(f"tariff 的 offdays 裡「{bad[0]}」要寫成 2026-01-01 這種格式")
    rates = d.get("rates") or {}
    if bad := set(rates) - {"contract", "energy", "fixed"}:
        raise ConfigError(f"tariff 的 rates 沒有這個項目：{'、'.join(sorted(map(str, bad)))}")
    for group in ("contract", "energy"):
        for k, v in (rates.get(group) or {}).items():
            base = PLANS[plan][group].get(k)
            if base is None:
                raise ConfigError(f"{PLANS[plan]['name']}的 {group} 沒有 {k}")
            if not isinstance(v, list) or len(v) != 2 or any(b is not None and not isinstance(x, (int, float)) for x, b in zip(v, base)):
                raise ConfigError(f"tariff 的 {group}.{k} 要寫成 [夏月單價, 非夏月單價]")
    return Tariff(plan, **kw, pf=None if pf is None else float(pf), offdays=days, rates=rates)


class Rates:
    """某一種電價方案在某個月的時段與單價。沒有寫月份就用最早的公告單價。"""
    def __init__(self, plan: str, t: Tariff, month: str = ""):
        p, own, since = PLANS[plan], t.rates if t.plan == plan else {}, FIRST
        for m, new in RAISES:
            if m <= month:
                x, since = new.get(plan, {}), m
                p = {**p, "contract": p["contract"] | x.get("contract", {}), "energy": p["energy"] | x.get("energy", {}), "fixed": x.get("fixed", p["fixed"])}
        self.since = f"{since[:4]} 年 {int(since[5:])} 月"            # 公告單價的實施月份
        self.plan, self.name, self.hours, self.min_kw = plan, p["name"], p["hours"], p["min_kw"]
        self.contract = {**p["contract"], **(own.get("contract") or {})}
        self.energy = {**p["energy"], **(own.get("energy") or {})}
        self.fixed = float(own.get("fixed", p["fixed"]))
        self.custom = bool(own)
        self.s0, self.s1 = p["summer"]
        self.extra = (t.semi_kw, t.sat_kw, t.off_kw) if t.plan == plan else (0, 0, 0)
        self.off = {f"{y}-{x}" for y, v in OFFDAYS.items() for x in v.split()} | t.offdays
        self.periods = [k for k in PERIODS if k in p["energy"]]
        self.price = (self.contract, self.energy, self.fixed)
        self.key = (plan, self.price, self.extra, self.off)             # 一樣就是算法和單價完全相同

    def room(self, regular: float) -> dict[str, float]:
        """各時段可以用的契約容量。"""
        semi, sat, off = self.extra
        return {PEAK: regular, SEMI: regular + semi, SAT: regular + semi + sat, OFF: regular + semi + sat + off}

    def summer(self, d: date) -> bool:
        return self.s0 <= f"{d:%m-%d}" <= self.s1

    def day_periods(self, d: date) -> list[str]:
        """這一天 24 小時各屬於哪個時段。"""
        if d.weekday() == 6 or d.isoformat() in self.off:
            return [OFF] * 24
        season = "summer" if self.summer(d) else "winter"
        spans = {SAT: _SAT[season]} if d.weekday() == 5 else self.hours[season]
        return [next((k for k, v in spans.items() if any(a <= h < b for a, b in v)), OFF) for h in range(24)]


def basic(r: Rates, regular: float, summer_share: float) -> float:
    """基本電費。週六半尖峰與離峰契約，超過經常加半尖峰契約一半的部分才收費。"""
    semi, sat, off = r.extra
    rate = lambda k: mix(r.contract.get(k, (0, 0)), summer_share)
    return regular * rate("regular") + semi * rate(SEMI) + max(0.0, sat + off - (regular + semi) * .5) * rate(OFF) + r.fixed


def mix(pair, share: float) -> float:
    return pair[0] * share + pair[1] * (1 - share)


def excess(r: Rates, regular: float, peaks: dict[str, float], summer_share: float) -> list[dict]:
    """超約附加費。各時段的超約瓩數先扣掉前面時段最大的超約瓩數，不重複計算；10% 以內 2 倍，超過的部分 3 倍。"""
    room = r.room(regular)
    out, worst = [], 0.0
    for k in PERIODS:
        if k not in peaks:
            continue
        over = max(0.0, peaks[k] - room[k])
        kw, worst = max(0.0, over - worst), max(worst, over)
        if kw > 0:
            low = min(kw, .1 * room[k])
            rate = mix(r.contract["regular" if k == PEAK else k], summer_share)
            out.append({"period": k, "kw": kw, "cost": (low * 2 + (kw - low) * 3) * rate})
    return out


def pf_ratio(pf: float | None) -> float:
    """功率因數調整：低於 80% 每 1% 加收 0.1%，高於 80% 每 1% 減收 0.1%，最多算到 95%。"""
    if pf is None:
        return 0.0
    p = int(pf * 100 + .5)                   # 小數點以下四捨五入
    return (80 - min(p, 95)) * .001


def _what(a: Rates, b: Rates, x: float | None, y: float | None) -> str:
    """這個月的契約容量和電價，和前一個月有什麼不同。"""
    out = [f"契約 {y:,.10g} kW" if y else "沒有契約容量"] if x != y else []
    if a.plan != b.plan:
        out.append(f"改用{b.name}")
    elif a.price != b.price:
        out.append("單價調整")
    out += [f"{PERIODS[k]}契約 {q:,.10g} kW" for k, p, q in zip((SEMI, SAT, OFF), a.extra, b.extra) if p != q]
    return "、".join(out)


class Cost:
    def __init__(self, an):
        self.an, self.q, self.site, self.store = an, an.q, an.site, an.store
        self.tz = timezone(timedelta(hours=self.site.utc_offset_h))

    def now_month(self) -> str:
        return f"{datetime.now(self.tz):%Y-%m}"

    # ---------------------------------------------------------------- 取資料
    def _months(self, n: int) -> list[tuple[int, int, str]]:
        """最近 n 個月（含本月）：[(起, 迄, "2026-12")]"""
        now = datetime.now(self.tz)
        out = []
        for i in range(n - 1, -1, -1):
            k = now.year * 12 + now.month - 1 - i
            a = datetime(k // 12, k % 12 + 1, 1, tzinfo=self.tz)
            b = datetime((k + 1) // 12, (k + 1) % 12 + 1, 1, tzinfo=self.tz)
            out.append((int(a.timestamp()), int(b.timestamp()), f"{a:%Y-%m}"))
        return out

    def _load(self, n: int) -> list[dict]:
        """每個月每 15 分鐘的總功率（算需量）和度數（算電費），和量到的平均功率因數。"""
        return self.q._cached(("cost-load", n, int(time.time()) // B15), 600, lambda: self._load_now(n))

    def _load_now(self, n):
        now, first, out = int(time.time()) // B15 * B15, None, []
        for t0, t1, name in self._months(n):
            get = lambda t0=t0, t1=t1: self._load_month(t0, min(t1, now), t1, now)         # 進行中的那一格還沒滿，和月報一樣不算
            m = self.q._cached(("cost-month", t0), DAY, get) if t1 + 3600 < now else get()       # 結束的月份不會再變，不必每次重算
            if not m["cells"] and not m["kwh"]:
                continue
            if first is None:
                first = min([*m["cells"][:1], *sorted(m["kwh"])[:1]])
            out.append(m | {"month": name, "from": t0, "to": t1, "done": t1 <= now, "coverage": len(m["full"]) / max(1, (min(t1, now) - t0) // B15), "whole": first <= t0})
        return out

    def _load_month(self, t0: int, t1: int, m1: int | None = None, now: int | None = None) -> dict:
        cs = [c for c in self.q.power_circuits if "power_kw" in c.points]
        full, cells = self.q.demand_month("total", t0, m1 or t1, now=t1 if now is None else now)
        # 只有總表的無效功率能代表整戶；分路相加看不到變壓器和總電容器
        mains = bool(cs) and all(c.role == "main" and "reactive_kvar" in c.points for c in cs)
        kvar = self.store.total15([f"{c.id}:reactive_kvar" for c in cs], t0, t1) if mains else {}
        both = [t for t in full if t in kvar and kvar[t][1] >= len(cs)]
        p, v = sum(full[t] for t in both), sum(abs(kvar[t][0]) for t in both)
        use, guess = self._use(self.q.total_circuits, t0, t1)
        kwh: dict[int, float] = {}
        for s in use.values():
            for t, x in s.items():
                kwh[t] = kwh.get(t, 0.0) + x
        return {"cells": cells, "full": full, "kwh": {t: max(0.0, x) for t, x in kwh.items()}, "guess_kwh": guess,
                "pf": p / math.hypot(p, v) if p > 0 and len(both) >= .9 * len(full) else self.site.at(t0).card.pf}

    def _use(self, circuits, t0: int, t1: int) -> tuple[dict[str, dict[int, float]], float]:
        """({迴路: {15 分鐘: 度數}}, 其中多少度是推估時段的)。和月報一樣以電表度數為準，沒有度數的才用平均功率。

        斷線後一次補回的度數，不知道實際在哪個時段用掉，平均分攤到斷線期間。
        """
        out, guess = {}, 0.0
        got = self.store.energy_spans([f"{c.id}:energy_kwh" for c in circuits if "energy_kwh" in c.points], t0, t1)
        for c in circuits:
            s = out[c.id] = {}
            if e := got.get(f"{c.id}:energy_kwh"):
                for t, (g, start) in e.items():
                    cells = range(max(t0, min(t, start + B15)), t + 1, B15)
                    guess += g if len(cells) > 2 else 0
                    for x in cells:
                        s[x] = s.get(x, 0.0) + g / len(cells)
            elif "power_kw" in c.points:
                s |= {t: v / 4 for t, (v, _) in self.store.total15([f"{c.id}:power_kw"], t0, t1).items()}
        return out, guess

    # ---------------------------------------------------------------- 每月試算
    def _split(self, r: Rates, m: dict) -> dict:
        """一個月的資料依時段分開：度數、最高需量、發生時間。"""
        kwh, peaks, when, day, periods = {k: 0.0 for k in r.periods}, {}, {}, None, []
        cost, off = 0.0, self.q.off
        for cells, demand in ((m["full"], True), (m["kwh"], False)):
            for t, v in cells.items():
                d, h = divmod(t + off, DAY)
                if d != day:
                    day, x = d, date(1970, 1, 1) + timedelta(days=d)
                    periods, season = r.day_periods(x), 0 if r.summer(x) else 1
                k = periods[h // 3600]
                if not demand:
                    kwh[k] += v
                    cost += v * r.energy[k][season]
                elif v > peaks.get(k, -1):
                    peaks[k], when[k] = v, t
        y, mo = map(int, m["month"].split("-"))
        n = calendar.monthrange(y, mo)[1]
        return {"kwh": kwh, "energy_cost": cost, "peaks": peaks, "when": when, "share": sum(r.summer(date(y, mo, i)) for i in range(1, n + 1)) / n}

    def _bill(self, r: Rates, regular: float, m: dict, s: dict) -> dict:
        base, over = basic(r, regular, s["share"]), excess(r, regular, s["peaks"], s["share"])
        extra = sum(x["cost"] for x in over)
        small = r.plan == "lv3" and regular + sum(r.extra) < 30         # 低壓契約不到 30 kW 不調整功率因數
        adj = 0.0 if small else (base + s["energy_cost"]) * pf_ratio(m["pf"])
        top = max(s["peaks"], key=s["peaks"].get, default=None)
        total = sum(s["kwh"].values())
        bill = base + s["energy_cost"] + adj + extra
        return {"month": m["month"], "done": m["done"], "coverage": m["coverage"], "whole": m["whole"], "kwh": total, "guess_kwh": m["guess_kwh"], "period_kwh": s["kwh"], "peaks": s["peaks"], "when": s["when"],
                "max_kw": s["peaks"].get(top), "max_at": s["when"].get(top), "max_period": top, "basic": base, "energy": s["energy_cost"], "pf": m["pf"], "pf_adjust": adj, "over": over, "over_cost": extra,
                "total": bill, "per_kwh": bill / total if total else None}

    def rates(self, plan: str = "", month: str = "") -> Rates:
        """某個月適用的電價，沒有寫月份就是這個月。plan 是臨時試算別的方案，所有月份都用它。"""
        now = self.now_month()
        t = self.site.in_month(month or now).card
        if plan and t.plan != plan:                 # 試算現在的方案時，以前的月份也用現在自訂的單價和契約
            t = self.site.in_month(now).card
        return Rates(plan or t.plan, t, month or now)

    def report(self, plan: str = "", contract: float | None = None, n: int = 13) -> dict:
        """每個月用那個月自己的契約容量和電價；建議和比較是替以後做決定，用現在這個月的。"""
        now = self.now_month()
        r, cur, trial = self.rates(plan), self.site.in_month(now), contract
        ms = self._load(n)
        rs = [self.rates(plan, m["month"]) for m in ms]
        cks = [trial or self.site.in_month(m["month"]).contract_kw for m in ms]
        contract = trial or cur.contract_kw
        used = {k for x in (r, *rs) for k in x.periods}
        out = {"plan": r.plan, "plan_name": r.name, "rates_from": None if r.custom else r.since, "contract_kw": contract, "extra_kw": dict(zip((SEMI, SAT, OFF), r.extra)),
               "now": {"plan": cur.card.plan, "contract_kw": cur.contract_kw}, "mixed": any(x.key != r.key for x in rs) or any(c != contract for c in cks),
               "periods": {k: v for k, v in PERIODS.items() if k in used}, "plans": {k: v["name"] for k, v in PLANS.items()}, "from_branches": bool(self.q.total_circuits) and self.q.total_circuits[0].role != "main", "warnings": []}
        w = out["warnings"]
        if not ms:
            return out | {"months": [], "advice": None, "compare": []}
        def split(name, rates):
            hit = self.q._cached(("cost-split", name, plan), 600, lambda: (ms, [self._split(x, m) for x, m in zip(rates, ms)]))
            return hit[1] if hit[0] is ms else [self._split(x, m) for x, m in zip(rates, ms)]
        splits = split("each", rs)
        as_now = splits if all(x.key == r.key for x in rs) else split("now", [r] * len(ms))
        good = [i for i, m in enumerate(ms) if m["done"] and m["whole"] and m["coverage"] >= .95]
        adv = self._advice(r, contract, ms, as_now, good)
        out["advice"] = adv
        use = contract or adv["best_kw"]
        if none := [m["month"] for m, c in zip(ms, cks) if not c]:
            w.append(("" if len(none) == len(ms) else "、".join(none) + " ") + f"沒有設定契約容量，先用建議值 {adv['best_kw']:,.0f} kW 試算")
        out["months"] = [self._bill(x, c or adv["best_kw"], m, s) | {"plan": x.plan, "plan_name": x.name, "rates_from": None if x.custom else x.since, "contract_kw": c, "change": "", "change_vs": ""} for x, c, m, s in zip(rs, cks, ms, splits)]
        for i in range(1, len(ms)):
            out["months"][i]["change"] = what = _what(rs[i - 1], rs[i], cks[i - 1], cks[i])
            if what and ms[i - 1]["to"] != ms[i]["from"]:       # 中間有月份沒資料，不知道是不是這個月才改的，只說和哪個月不同
                out["months"][i]["change_vs"] = ms[i - 1]["month"]
        years = {int(m["month"][:4]) for m in ms}
        if miss := sorted(y for y in years if y not in OFFDAYS and not any(x.startswith(str(y)) for x in cur.offdays)):
            w.append(f"沒有 {'、'.join(map(str, miss))} 年的離峰日，國定假日會被當成平日，電費會偏高。請在設定檔 tariff 的 offdays 補上")
        if some := [m for m in ms if m["guess_kwh"] >= 1]:
            w.append("、".join(f"{m['month']} 有 {m['guess_kwh']:,.0f} kWh" for m in some[-3:]) + " 是斷線恢復後一次補回的度數，不知道實際時段，已平均分攤到斷線期間")
        if self.q.power_circuits != self.q.total_circuits:
            w.append("總表沒有功率，最高需量改用" + ("有功率的總表" if any(c.role == "main" for c in self.q.power_circuits) else "分路加總") + "，會比實際低，超約附加費也會少算" if self.q.power_circuits else "總表和分路都沒有功率，最高需量算不出來")
        elif n0 := sum("power_kw" not in c.points for c in self.q.total_circuits):
            w.append(f"有 {n0} 個迴路只有度數、沒有功率，最高需量沒有算到")
        if out["from_branches"]:
            w.append("案場沒有總表，用分路加總。沒裝電表的負載和變壓器損失沒有算到，實際電費和需量會比較高")
        if r.plan.startswith("hv") and use < r.min_kw:
            w.append("高壓用戶的契約容量至少 100 kW")
        if r.plan == "lv3" and use >= 100:
            w.append("契約容量 100 kW 以上通常要用高壓供電，請確認電價種類")
        # 同一份資料換另一種方案；沒填方案專屬契約，所以只比經常契約。一律用現在的單價和契約
        out["compare"] = []
        for k in PLANS:
            if k[:2] == r.plan[:2] and good and not any(r.extra):
                x = self.rates(k)
                out["compare"].append({"plan": k, "name": x.name, "total": sum(self._bill(x, use, ms[i], self._split(x, ms[i]))["total"] for i in good)})
        return out

    # ---------------------------------------------------------------- 契約容量建議
    def _advice(self, r: Rates, contract, ms, splits, good) -> dict:
        """逐一試算不同的經常契約容量，找基本電費加超約附加費最低的。其他契約維持不變。"""
        ids = good or range(len(ms))
        top = max((v for i in ids for v in splits[i]["peaks"].values()), default=0)
        cost = lambda kw: sum(basic(r, kw, splits[i]["share"]) + sum(x["cost"] for x in excess(r, kw, splits[i]["peaks"], splits[i]["share"])) for i in ids)
        lo, hi = r.min_kw, max(r.min_kw + 1, math.ceil(max(top, contract or 0) * 1.1))
        step = max(1, math.ceil((hi - lo) / 1500))
        table = {kw: cost(kw) for kw in range(lo, hi + 1, step)}
        best = min(table, key=lambda k: (table[k], k))
        if step > 1:
            near = {kw: cost(kw) for kw in range(max(lo, best - step), best + step + 1)}
            best = min(near, key=lambda k: (near[k], k))
            table[best] = near[best]
        keep = max(1, len(table) // 120)
        months = [int(ms[i]["month"][5:]) for i in ids]
        summer = any(splits[i]["share"] == 1 for i in ids)
        notes = []
        if not good:
            notes.append("還沒有完整的一個月資料，這裡的數字只供試看")
        elif len(good) < 12:
            notes.append(f"只有 {len(good)} 個完整月份" + ("" if summer else "，而且沒有夏月") + "。契約容量要看一整年，滿 12 個月再決定")
        now = cost(contract) if contract else None
        return {"best_kw": best, "best_cost": table[best], "now_cost": now, "saved": None if now is None else now - table[best], "months": len(set(months)), "ready": len(good) >= 12, "max_kw": top,
                "curve": [[k, v] for i, (k, v) in enumerate(sorted(table.items())) if i % keep == 0 or k == best], "notes": notes, "used": [ms[i]["month"] for i in ids]}

    # ---------------------------------------------------------------- 單月明細
    def _branch_load(self, m: dict) -> tuple[dict, dict]:
        """各分路每 15 分鐘的 (功率, 度數)。只留最近看的那一個月，換契約容量重算時不必再查資料庫。"""
        key, hit = (m["month"], int(time.time()) // 600), getattr(self, "_branch", None)
        if not hit or hit[0] != key:
            end = min(m["to"], int(time.time()) // B15 * B15)
            cs, ps = self.q.flow.counted, [u.piece for u in self.q.flow.units()]       # 扣掉下層，各迴路加起來才不會重複
            hit = self._branch = key, (net(ps, self.an._kw15(cs, m["from"], end)), net(ps, self._use(cs, m["from"], end)[0]))
        return hit[1]

    def month(self, name: str, plan: str = "", contract: float | None = None, limit: int = 20) -> dict | None:
        m = next((x for x in self._load(13) if x["month"] == name), None)
        if m is None:
            return None
        r = self.rates(plan, name)
        contract = contract or self.site.in_month(name).contract_kw
        cells = m["full"]
        off = self.q.off
        room = r.room(0)
        period = lambda t: r.day_periods(date(1970, 1, 1) + timedelta(days=(t + off) // DAY))[(t + off) % DAY // 3600]
        over = sorted(((t, v, contract + room[k]) for t, v in cells.items() if contract and v > contract and v > contract + room[k := period(t)]), key=lambda x: x[2] - x[1])
        days: dict[int, float] = {}
        for t, v in cells.items():
            d = self.q.day0(t)
            days[d] = max(days.get(d, 0), v)
        top = max(cells, key=cells.get, default=None)
        load, use = self._branch_load(m)
        names, less = {u.c.id: u.name for u in self.q.flow.units()}, {u.c.id for u in self.q.flow.units() if u.minus}
        who = []
        if top is not None:
            who = sorted(({"circuit": c, "name": names[c], "area": self.an.by[c].area, "kw": s[top]} for c, s in load.items() if s.get(top, 0) > 0), key=lambda x: -x["kw"])
        rows, kinds = [], {}
        for c, s in use.items():
            kwh = {k: 0.0 for k in r.periods}
            cost = 0.0
            for t, v in s.items():
                if t not in kinds:
                    d = date(1970, 1, 1) + timedelta(days=(t + off) // DAY)
                    kinds[t] = (k := r.day_periods(d)[(t + off) % DAY // 3600]), r.energy[k][0 if r.summer(d) else 1]
                k, rate = kinds[t]
                v = v if c in less else max(0.0, v)       # 扣掉下層的，上下層不是同一秒讀到，一格多一格少會抵銷；只留正的會越加越多
                kwh[k] += v
                cost += v * rate
            x = self.an.by[c]
            if s:
                rows.append({"circuit": c, "name": names[c], "area": x.area, "category": x.category, "kwh": sum(kwh.values()), "period_kwh": kwh, "cost": cost})
        rows.sort(key=lambda x: -x["cost"])
        return {"month": name, "from": m["from"], "to": m["to"], "plan_name": r.name, "rates_from": None if r.custom else r.since, "periods": {k: PERIODS[k] for k in r.periods}, "contract_kw": contract, "max_kw": cells.get(top), "max_at": top, "max_period": period(top) if top is not None else None,
                "over_count": len(over), "over": [{"t": t, "kw": v, "limit": lim, "period": period(t)} for t, v, lim in over[:limit]], "over_days": len({self.q.day0(t) for t, _, _ in over}),
                "days": sorted(days.items()), "who": who[:8], "who_total": sum(x["kw"] for x in who), "rows": rows}

    # ---------------------------------------------------------------- 負荷持續曲線
    def _month_spans(self, t0: int, t1: int) -> list[tuple[int, int]]:
        """涵蓋 [t0, t1) 的所有曆月 [(月起, 下月起)]（依案場時區）。"""
        d = datetime.fromtimestamp(t0, self.tz)
        y, m, out = d.year, d.month, []
        while True:
            a = int(datetime(y, m, 1, tzinfo=self.tz).timestamp())
            if a >= t1:
                break
            ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
            b = int(datetime(ny, nm, 1, tzinfo=self.tz).timestamp())
            out.append((a, b))
            y, m = ny, nm
        return out

    def _against(self, cells: dict[int, float], t0: int, t1: int) -> dict | None:
        """超過和接近契約的時數。每 15 分鐘用它所在月份的契約容量；圖上的線畫最後一個月的。"""
        months = [f"{datetime.fromtimestamp(a, self.tz):%Y-%m}" for a, _ in self._month_spans(t0, max(t1, t0 + 1))]
        cks = [(m, self.site.in_month(m).contract_kw) for m in months]
        if not any(c for _, c in cks):
            return None
        rs, by = {m: self.rates("", m) for m in months}, dict(cks)
        ratio = self.site.alerts.contract_ratio if self.site.alerts else 0.95
        over_n = near_n = 0
        off, days = self.q.off, {}
        for t, v in cells.items():
            d, rem = divmod(t + off, DAY)
            if d not in days:
                x = date(1970, 1, 1) + timedelta(days=d)
                m = f"{x:%Y-%m}"
                r, ck = rs[m], by[m]
                room = r.room(ck) if ck else None
                days[d] = room and [room[k] for k in r.day_periods(x)] if any(r.extra) else ck and [ck] * 24
            if lims := days[d]:
                lim = lims[rem // 3600]
                over_n += v > lim
                near_n += v > lim or v >= lim * ratio
        out = {"regular_kw": float(cks[-1][1]) if cks[-1][1] else None, "ratio": ratio, "over_h": over_n / 4, "near_h": near_n / 4, "has_extra": any(any(r.extra) for m, r in rs.items() if by[m])}
        steps = [x for i, x in enumerate(cks) if i == 0 or x[1] != cks[i - 1][1]]
        return out | ({"steps": steps} if len(steps) > 1 else {})

    def duration(self, key: str, t0: int, t1: int, now: int | None = None) -> dict:
        """負荷持續曲線：共用電費頁的曆月 15 分鐘需量規則，計算超過與接近契約的時數與曲線。"""
        now_b15 = (int(time.time()) if now is None else int(now)) // B15 * B15
        cell_start = ((t0 + B15 - 1) // B15) * B15
        cell_end = min(t1, now_b15) // B15 * B15
        cells: dict[int, float] = {}
        if cell_start < cell_end:
            for m0, m1 in self._month_spans(cell_start, cell_end):
                full, _ = self.q.demand_month(key, m0, m1, now=now_b15)
                if m0 >= cell_start and m1 <= cell_end:
                    cells.update(full)
                else:
                    for t, v in full.items():
                        if cell_start <= t < cell_end:
                            cells[t] = v
        ps = self.q.demand_pieces(key)
        pids = list(dict.fromkeys(f"{x}:power_kw" for i, minus in ps for x in (i, *minus)))
        first_db = self.store.first15(pids)
        n = len(cells)
        have_h = n / 4
        elapsed_cells = max(0, (cell_end - cell_start) // B15)
        if first_db is None or first_db >= cell_end:
            first, missing_h, coverage = None, 0.0, 0.0
        else:
            first = first_db
            eff_start = max(cell_start, first_db)
            expected = max(0, (cell_end - eff_start) // B15)
            missing_h = max(0, expected - n) / 4
            coverage = n / elapsed_cells if elapsed_cells > 0 else 0.0
        max_kw: float | None = None
        max_at: int | None = None
        for t, v in cells.items():
            if max_kw is None or v > max_kw:
                max_kw, max_at = v, t
        contract_info = self._against(cells, cell_start, cell_end) if key == "total" else None
        vals = sorted(cells.values(), reverse=True)
        table: list[list] = []
        curve: list[list] = []
        if n:
            for p in (0, 0.5, 1, 2, 5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100):
                if p == 0:
                    table.append([0, 0.0, vals[0]])
                else:
                    idx = min(n - 1, max(0, math.ceil(n * p / 100) - 1))
                    table.append([p, round(have_h * p / 100, 4), vals[idx]])
            if n < 500:
                ks = range(1, n + 1)
            else:
                picked = {1, n}
                for i in range(1, 497):
                    picked.add(max(1, min(n, round(i * n / 497))))
                ks = sorted(picked)
            curve = [[0.0, vals[0]]] + [[round(k * 100 / n, 4), vals[k - 1]] for k in ks]
        warnings: list[str] = []
        if key == "total":
            if self.q.power_circuits != self.q.total_circuits:
                warnings.append("總表沒有功率，改用" + ("有功率的總表" if any(c.role == "main" for c in self.q.power_circuits) else "分路加總") + "，需量會比實際低")
            elif n0 := sum("power_kw" not in c.points for c in self.q.total_circuits):
                warnings.append(f"有 {n0} 個迴路只有度數、沒有功率，需量沒有算到")
            if bool(self.q.total_circuits) and self.q.total_circuits[0].role != "main":
                warnings.append("案場沒有總表，用分路加總。沒裝電表的負載和變壓器損失沒有算到，實際需量會比較高")
        return {
            "key": key, "name": self.q.key_name(key), "from": t0, "to": t1, "from_cell": cell_start, "to_cell": cell_end,
            "cells": n, "have_h": have_h, "missing_h": missing_h, "coverage": coverage, "first": first,
            "max_kw": max_kw, "max_at": max_at,
            "contract": contract_info, "curve": curve, "table": table, "warnings": warnings,
        }
