"""用電月報：把一個月的用電、需量、電費和資料完整率整理成一份，給業主看。只讀資料庫。"""
from __future__ import annotations

import re
import time
from datetime import datetime

from .store import B15
from .tree import NOWHERE, UNPLACED, add_up

DAY = 86400
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
MONTHS = 13                         # 可以選最近幾個月
TOP = 10
MAX_NOTE = 1000
MIN_COMPLETE = 0.95                 # 和月報寄送用同一個 95% 門檻


class Monthly:
    def __init__(self, an, money, cool, quality, events, fixes):
        self.an, self.q, self.site, self.store = an, an.q, an.site, an.store
        self.money, self.cool, self.quality, self.events, self.fixes = money, cool, quality, events, fixes
        self.tz = an.tz

    # ---------------------------------------------------------------- 月份與說明
    def span(self, month: str) -> tuple[int, int]:
        y, m = map(int, month.split("-"))
        a, b = datetime(y, m, 1, tzinfo=self.tz), datetime(y + m // 12, m % 12 + 1, 1, tzinfo=self.tz)
        return int(a.timestamp()), int(b.timestamp())

    def _shift(self, month: str, n: int) -> str:
        k = int(month[:4]) * 12 + int(month[5:]) - 1 + n
        return f"{k // 12}-{k % 12 + 1:02d}"

    def _first(self) -> int:
        """總用電從什麼時候開始有資料。"""
        first = self.store.first_seen()
        return min((first[p] for c in self.q.total_circuits for p in (f"{c.id}:energy_kwh", f"{c.id}:power_kw") if p in first), default=1 << 60)

    def months(self) -> list[dict]:
        """有資料的月份，新的在前。"""
        now, first, out = int(time.time()) // B15 * B15, self._first(), []
        this = f"{datetime.fromtimestamp(now, self.tz):%Y-%m}"
        for i in range(MONTHS):
            m = self._shift(this, -i)
            t0, t1 = self.span(m)
            if t1 > first and now > t0:              # 剛換月的前 15 分鐘還沒有完整的一格
                out.append({"month": m, "done": t1 <= now, "whole": t1 <= now and first <= t0 + B15})
        return out

    def note(self, month: str) -> dict:
        c = self.store.reader()
        try:
            r = c.execute("select note, who, made from report_note where month=?", (month,)).fetchone()
        finally:
            c.close()
        return dict(zip(("text", "who", "made"), r)) if r else {"text": "", "who": "", "made": None}

    def save_note(self, month: str, text: str, who: str) -> None:
        if not MONTH.fullmatch(month):
            raise ValueError("月份不對")
        text = text.strip()[:MAX_NOTE]
        with self.store.lock:
            if text:
                self.store.db.execute("insert or replace into report_note(month, note, who, made) values(?,?,?,?)", (month, text, who, int(time.time())))
            else:
                self.store.db.execute("delete from report_note where month=?", (month,))
            self.store.db.commit()

    # ---------------------------------------------------------------- 整份內容
    def report(self, month: str) -> dict | None:
        """沒有資料的月份回傳 None。"""
        if month not in [x["month"] for x in self.months()]:
            return None
        r = self.q._cached(("monthly", month), 300, lambda: self._report(month))
        return r | {"note": self.note(month)}

    def _report(self, month):
        q = self.q
        t0, t1 = self.span(month)
        now = int(time.time()) // B15 * B15
        first = self._first()
        end, start = min(t1, now), max(t0, first // B15 * B15) if first > t0 + B15 else t0
        days = max((end - start) / DAY, B15 / DAY)
        done, whole = t1 <= now, t1 <= now and first <= t0 + B15
        cs, f = q.total_circuits, q.flow
        by_id = q.kwh({c.id: c for c in cs + f.counted}.values(), t0, end)
        kwh = sum(by_id[c.id] for c in cs if c.id in by_id)
        began = self._began()
        out = {"month": month, "from": t0, "to": t1, "start": start, "end": end, "done": done, "whole": whole, "days": days, "kwh": kwh, "per_day": kwh / days, "co2_kg": kwh * self.site.in_month(month).carbon_factor,
               "carbon_factor": self.site.in_month(month).carbon_factor, "missing": [c.name for c in cs if c.id not in by_id], "from_branches": not any(c.role == "main" for c in cs)}

        # 每個月天數不同，一律用平均每天來比；沒滿一個月就不比
        def against(m):
            a, b = self.span(m)
            if not whole or any(began.get(c.id, 1 << 60) > a + B15 for c in cs) or out["missing"]:
                return None, {}
            got = q.kwh({c.id: c for c in cs + f.counted}.values(), a, b)
            got = {k: v for k, v in got.items() if began.get(k, 1 << 60) <= a + B15}
            total = sum(got[c.id] for c in cs if c.id in got)
            if total <= 0:
                return None, {}
            n = (b - a) / DAY
            return {"month": m, "kwh": total, "per_day": total / n, "change": out["per_day"] / (total / n) - 1}, {k: v / n for k, v in got.items()}
        out["prev"], before = against(self._shift(month, -1))
        out["year_ago"], _ = against(self._shift(month, -12))

        def part(name, pieces):
            """某一群迴路的用電；和上月比要每個迴路兩個月都有資料。"""
            v, n = add_up(pieces, by_id)
            if v is None:
                return None
            p, m = add_up(pieces, before)
            p = p if n == m == len(pieces) else None
            return {"name": name, "kwh": v, "share": v / kwh if kwh > 0 else None, "change": v / days / p - 1 if p else None, "diff_day": v / days - p if p is not None else None}
        some = lambda xs: sorted((x for x in xs if x), key=lambda x: -x["kwh"])
        out["categories"] = some(part(n, q.pieces(f"cat.{n}")) for n in q.categories)
        top = [k for k in f.places if "/" not in k]
        spare = [u.piece for u in f.units() if not f.where["loc."][u.c.id]]
        out["places"] = some([*(part(k[4:], q.pieces(k)) for k in top), part(UNPLACED, spare)]) if set(top) - {f"loc.{NOWHERE}"} else []
        out["circuits"] = some(None if (x := part(u.name, [u.piece])) is None else x | {"area": u.c.area, "category": u.c.category} for u in f.units())[:TOP]
        out["circuit_count"] = len(f.counted)
        out["rest_kwh"] = kwh - sum(by_id[c.id] for c in q.top) if not out["from_branches"] and q.top and not out["missing"] and all(c.id in by_id for c in q.top) else None

        use = self.an.daily("total", t0, t1)
        out["daily"] = [{"day": d, "kwh": use.get(d), "holiday": self.an.is_holiday(d)} for d in range(t0, t1, DAY)]
        out["demand"] = self._demand(month)
        out["cost"] = self._cost(month)
        out["idle"] = self._idle(t0, end)
        out["chillers"] = [x for p in self.cool.plants if (x := self._chiller(p, t0, end))]
        ev = self.events.list(t0, end, meters=True)
        out["events"] = [{k: x[k] for k in ("from", "to", "kind_name", "title", "where", "note")} for x in ev[::-1]]
        out["quality"] = self._quality(t0, end)
        if self.site.floor_m2:
            out["eui"] = self._eui(month, out, now, began)
        out["points"] = self._points(out)
        return out

    def _eui(self, month: str, out: dict, now: int, began: dict[str, int]) -> dict:
        """全館每平方公尺用電：本月與往前連續 12 個月。從最近月份往前查，遇到不完整就停。"""
        area = self.site.floor_m2
        missing = out["missing"]
        cs = self.q.total_circuits
        all_from_start = lambda a: bool(cs) and all(began.get(c.id, 1 << 60) <= a + B15 for c in cs)
        cur_from_start = all_from_start(out["from"])
        month_eui = None if missing else out["kwh"] / area
        eff_start = max(out["start"], max((began[c.id] // B15 * B15 for c in cs if c.id in began), default=out["start"]))
        start_day = datetime.fromtimestamp(eff_start, self.tz).day
        note = "missing" if missing else "partial" if not out["done"] else "from_day" if not (out["whole"] and cur_from_start) else ""

        ms = [self._shift(month, -i) for i in range(11, -1, -1)]
        qcs = list({c.id: c for c in self.q.total_circuits + self.q.flow.counted}.values())

        cur_ok = bool(out["done"] and out["whole"] and cur_from_start and not missing and out["quality"]["rate"] is not None and out["quality"]["rate"] >= MIN_COMPLETE)
        complete, total_kwh = (1, out["kwh"]) if cur_ok else (0, 0.0)

        if cur_ok:
            for m in reversed(ms[:-1]):
                a, b = self.span(m)
                if b > now or not all_from_start(a):
                    break
                ok, kwh_m = self.q._cached(("eui_m", m), DAY, lambda a=a, b=b: self._eui_past_month(a, b, cs, qcs))
                if not ok:
                    break
                complete += 1
                total_kwh += kwh_m

        rolling12 = total_kwh / area if complete == 12 else None
        ym = lambda m: f"{int(m[:4])}/{int(m[5:])}"
        return {"floor_m2": area, "month": month_eui, "note": note, "start_day": start_day, "missing": list(missing),
                "rolling12": rolling12, "complete_months": complete, "from_ym": ym(ms[0]), "to_ym": ym(ms[-1])}

    def _eui_past_month(self, a: int, b: int, cs, qcs) -> tuple[bool, float]:
        """檢查單一已結束月份是否完整並回傳總度數。"""
        got = self.q.kwh(cs, a, b)
        if any(c.id not in got for c in cs):
            return False, 0.0
        rate_m = self.quality.rates_for_spans(qcs, [(a, b)])[0]
        return bool(rate_m is not None and rate_m >= MIN_COMPLETE), sum(got[c.id] for c in cs)

    def _began(self) -> dict[str, int]:
        first = self.store.first_seen()
        out = {}
        for c in self.q.total_circuits + self.q.flow.counted:
            p = f"{c.id}:{'energy_kwh' if 'energy_kwh' in c.points else 'power_kw'}"
            if p in first:
                out[c.id] = first[p]
        return out

    def _demand(self, month):
        m = self.money.month(month, limit=0)
        if m is None or m["max_kw"] is None:
            return None
        ck = m["contract_kw"]
        return {"kw": m["max_kw"], "at": m["max_at"], "contract_kw": ck, "ratio": m["max_kw"] / ck if ck else None, "over_count": m["over_count"], "over_days": m["over_days"], "days": m["days"], "who": m["who"][:5]}

    def _cost(self, month):
        """沒有設定電價種類或契約容量就不列，猜的電費不適合給業主看。"""
        x = self.site.in_month(month)
        if x.tariff is None or not x.contract_kw:
            return None
        r = self.money.report(n=MONTHS)
        m = next((x for x in r["months"] if x["month"] == month), None)
        return m and {k: m[k] for k in ("total", "basic", "energy", "over_cost", "pf", "pf_adjust", "per_kwh", "period_kwh", "coverage", "guess_kwh")} | {"plan_name": m["plan_name"], "rates_from": m["rates_from"], "periods": r["periods"]}

    def _idle(self, t0, t1):
        r = self.an.idle_between(t0, t1, *self.site.work_hours)
        if r["kwh"] <= 0:
            return None
        return {"kwh": r["off_kwh"], "share": r["off_kwh"] / r["kwh"], "hours": r["hours"], "top": [{"name": x["name"], "area": x["area"], "off_kwh": x["off_kwh"]} for x in r["rows"] if x["flag"]][:5]}

    def _chiller(self, pid, t0, t1):
        r = self.cool.report(pid, t0, t1)
        m = r.get("total")
        return m and {"name": r["name"], "kw_rt": m["kw_rt"], "system_kw_rt": m["system_kw_rt"] if r["has_aux"] else None, "cop": m["cop"], "rth": m["rth"], "kwh": m["kwh"], "run_h": r["run_h"], "target": r["target"], "dt_c": r.get("dt_c"), "coverage": r["coverage"]}

    def _quality(self, t0, t1):
        cs = {c.id: c for c in self.q.total_circuits + self.q.flow.counted}.values()
        mean, rows = self.quality.rate(list(cs), t0, t1)
        low = sorted((x for x in rows if x[1] is not None and x[1] < .95), key=lambda x: x[1])
        n = sum(1 for x in self.fixes.list(None, t0, t1, 5000) if not x["undone"])
        return {"rate": mean, "circuits": len(rows), "none": [c.name for c, r, _ in rows if r is None], "low": [{"name": c.name, "rate": r, "missing_s": s} for c, r, s in low], "fixes": n}

    # ---------------------------------------------------------------- 本月重點
    def _points(self, r) -> list[dict]:
        """用數字寫成幾句話；warn 表示需要留意。"""
        out = []
        add = lambda text, warn=False: out.append({"text": text, "warn": warn})
        p = r["prev"]
        if not r["done"]:
            add("這個月還沒結束，數字會繼續變動，所以不和上個月比較。")
        elif not r["whole"]:
            add("這個月不是從月初開始收集資料，所以不和其他月份比較。")
        s = f"平均每天用電 {r['per_day']:,.0f} kWh"
        if p:
            s += "，" + _change(p["change"], "上個月") + (f"，{_change(r['year_ago']['change'], '去年同月')}" if r["year_ago"] else "")
        add(s + "。")
        moved = [x for x in r["categories"] if x["diff_day"] is not None]
        if p and abs(p["change"]) >= .01 and moved:
            x = max(moved, key=lambda x: x["diff_day"] * (1 if p["change"] > 0 else -1))
            if x["diff_day"] * p["change"] > 0:
                add(f"{'增加' if x['diff_day'] > 0 else '減少'}最多的是{_after(x['name'])}，平均每天{'多' if x['diff_day'] > 0 else '少'}用 {abs(x['diff_day']):,.0f} kWh。")
        if r["categories"] and (r["categories"][0]["share"] or 0) > 0:
            x = r["categories"][0]
            add(f"用電最多的類別是{_after(x['name'])}，占 {x['share']:.0%}。")
        if d := r["demand"]:
            at = datetime.fromtimestamp(d["at"], self.tz)
            s = f"最高需量 {d['kw']:,.0f} kW，發生在 {at.month} 月 {at.day} 日 {at:%H:%M}"
            if d["ratio"]:
                s += f"，是契約容量的 {d['ratio']:.0%}"
            add(s + (f"。有 {d['over_days']} 天超過契約容量，會產生超約附加費。" if d["over_count"] else "。"), bool(d["over_count"]))
        if r["idle"] and r["idle"]["share"] >= .01:
            add(f"下班後和假日的用電占 {r['idle']['share']:.0%}" + (f"，其中{_after('、'.join(x['name'] for x in r['idle']['top'][:3]))}在下班後幾乎沒有降低。" if r["idle"]["top"] else "。"))
        rate = r["quality"]["rate"]
        if rate is not None and rate < .95 or r["missing"]:
            add("這個月有電表資料不完整，請先看最後的「資料完整率」再引用數字。", True)
        return out


def _after(s: str) -> str:
    """接在中文後面；英文或數字開頭時空一格。"""
    return f" {s}" if s[:1].isascii() else s


def _change(v: float, what: str) -> str:
    return f"和{what}差不多" if abs(v) < .005 else f"比{what}{'多' if v > 0 else '少'} {abs(v):.1%}"
