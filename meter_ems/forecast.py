"""用電預測：用過去同類型的日子推估接下來每天的用電和最高需量。

每一種算法都先回頭預測已經過去的日子，選誤差最小的來用；畫面上的範圍就是這些實際誤差，不是假設的。
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime

from .analysis import best_fit
from .store import B15
from .tariff import OFF, PEAK, SAT, SEMI
from .tree import add_up

DAY = 86400
LOOK = 120                          # 看最近幾天的資料
NEED = 14                           # 至少要幾天完整資料才預測
FEW = 7                             # 回頭驗證時，至少用幾天資料來預測
CHECK = 56                          # 回頭驗證最近幾天
AHEAD = 14                          # 至少往後預測幾天
METHODS = {"r5": "最近 5 個同類型日子的平均", "r10": "最近 10 個同類型日子的平均", "w4": "最近 4 個同一星期幾的平均"}
# 看氣溫的算法。p：假設接下來和最近 3 天一樣熱；t：已經知道那天的氣溫（有預報的日子才用）
WARM = {"p": "依最近幾天的氣溫調整", "t": "依氣溫預報調整"}
FIT = {False: 40, True: 24}         # 用最近幾個上班日、假日算「每高 1°C 多用多少」
FADE = .15                          # 氣溫預報每多看一天，誤差多幾成（估計值；手上只有前一天預報的對照紀錄）
PROOF = 14                          # 累積幾天前一天的預報後，直接用它們驗證
BETTER = .95                        # 誤差至少要少 5% 才改用氣溫


class Forecast:
    def __init__(self, an, money, weather=None):
        self.weather, self.temps = weather, {}
        self.an, self.q, self.site, self.money, self.tz = an, an.q, an.site, money, an.tz
        self._kinds: dict[int, bool] = {}
        self._fits: dict = {}
        self._busy = threading.Lock()
        self.off_days = money.rates().off

    # ---------------------------------------------------------------- 算法
    def _holiday(self, d: int) -> bool:
        if d not in self._kinds:
            x = datetime.fromtimestamp(d, self.tz).date()
            # 設定檔沒填的國定假日，用內建的台電離峰日補上
            self._kinds[d] = self.an.is_holiday(d) or x.isoformat() in self.off_days and x.isoformat() not in self.site.workdays
        return self._kinds[d]

    def _fit(self, hist: dict[int, float], kind: bool) -> dict | None:
        """這類日子的用電和氣溫的關係；天氣熱沒有明顯多用、或資料不夠時回傳 None。

        上班日和假日分開算：假日只開一部分空調，每高 1°C 多用的量和上班日差很多。
        """
        days = [d for d in sorted(hist) if d in self.temps and self._holiday(d) == kind][-FIT[kind]:]
        if len(days) < 10:
            return None
        k = (kind, len(days), days[0], days[-1], hist[days[0]], hist[days[-1]])
        if k not in self._fits:
            f = best_fit([(d, hist[d], int(kind), self.temps[d]) for d in days], True)
            self._fits[k] = f if f and f["text"].startswith("氣溫") else None
        return self._fits[k]

    def _heat(self, hist: dict[int, float]) -> str:
        """氣溫影響的說明；空字串是看不出影響。"""
        return "；".join(f"{'假日' if h else '上班日'}{f['text']}" for h in (False, True) if (f := self._fit(hist, h)))

    def _warm(self, hist: dict[int, float], d: int, method: str) -> float | None:
        """先扣掉氣溫的影響，看最近 5 個同類型日子的高低，再加回 d 那天氣溫的影響。"""
        kind = self._holiday(d)
        f = self._fit(hist, kind)
        same = [t for t in sorted(hist, reverse=True) if self._holiday(t) == kind and (f is None or t in self.temps)][:5]
        if len(same) < 2:
            return None
        if f is None:                               # 這類日子看不出和氣溫有關：就是最近 5 天的平均
            return sum(hist[t] for t in same) / len(same)
        last = [self.temps[t] for t in sorted(self.temps, reverse=True) if t < min(d, max(hist) + DAY)][:3]      # 只看當時已經知道的
        t = self.temps.get(d) if method == "t" else sum(last) / len(last) if last else None
        if t is None:
            return None
        return f["predict"](int(kind), t) + sum(hist[x] - f["predict"](int(kind), self.temps[x]) for x in same) / len(same)

    def predict(self, hist: dict[int, float], d: int, method: str) -> float | None:
        """只用 hist 裡的日子推估 d 那天。上班日看上班日，假日看假日。"""
        if method in WARM:
            return self._warm(hist, d, method)
        kind = self._holiday(d)
        same = [t for t in sorted(hist, reverse=True) if self._holiday(t) == kind]
        if method == "w4" and len(x := [t for t in same if (d - t) % (7 * DAY) == 0]) >= 2:
            same = x[:4]
        same = same[:{"r5": 5, "r10": 10, "w4": 5}[method]]
        return sum(hist[t] for t in same) / len(same) if len(same) >= 2 else None

    def _trial(self, hist: dict[int, float], method: str, ahead: int) -> dict:
        """站在過去的每一天，只用當時有的資料往後預測，和實際值比。"""
        days = sorted(hist)
        starts = [d for i, d in enumerate(days) if i >= FEW and d >= days[-1] - CHECK * DAY]
        errs, real, one, runs = {True: [], False: []}, 0.0, {}, {}
        for o in starts:
            past = {t: hist[t] for t in days if t < o}
            total = 0.0
            for h in range(ahead):
                d = o + h * DAY
                if d not in hist or (p := self.predict(past, d, method)) is None:
                    break
                errs[self._holiday(d)].append(hist[d] - p)
                real += abs(hist[d])
                if h == 0:
                    one[d] = p
                total += hist[d] - p
                runs.setdefault(h + 1, []).append(total)        # 連續 h+1 天加起來差多少
        both = sorted(errs[True] + errs[False])
        # 假日和上班日的誤差大小不同，樣本夠就分開算範圍
        bands = {k: band(sorted(v) if len(v) >= 10 else both) for k, v in errs.items()} if both else {}
        return {"mape": sum(map(abs, both)) / real if real else math.inf, "bands": bands, "one": one, "runs": runs}

    def _model(self, hist: dict[int, float], ahead: int) -> dict | None:
        kinds = [self._holiday(d) for d in hist]
        if len(hist) < NEED or min(kinds.count(True), kinds.count(False)) < 2:
            return None
        t = {m: self._trial(hist, m, ahead) for m in METHODS}
        best = min(t, key=lambda m: t[m]["mape"])
        if self.temps and self._heat(hist):         # 兩邊要用同樣的日子比，所以只看有氣溫的那幾天
            both = {d: v for d, v in hist.items() if d in self.temps}
            if len(both) >= 2 * NEED:
                p, plain = self._trial(both, "p", ahead), self._trial(both, best, ahead)
                if p["bands"] and p["mape"] < plain["mape"] * BETTER:
                    best, t["p"] = "p", p
        return None if not t[best]["bands"] else {"method": best} | t[best]

    def _slope(self, hist: dict[int, float], kind: bool, t: float) -> float:
        """氣溫差 1°C，用電差多少。"""
        f, k = self._fit(hist, kind), int(kind)
        return abs(f["predict"](k, t + 1) - f["predict"](k, t - 1)) / 2 if f else 0.0

    def _then(self, hist: dict[int, float], ahead: dict) -> dict[int, float]:
        """以前每一天的預測：只用前一天為止的用電，加上前一天拿到的氣溫預報。"""
        out, real = {}, self.temps
        for d, t in ahead["then"].items():
            past = {x: v for x, v in hist.items() if x < d}
            if d not in hist or len(past) < FEW:
                continue
            self.temps = {x: v for x, v in real.items() if x < d} | {d: t}
            try:
                if (v := self._warm(past, d, "t")) is not None:
                    out[d] = v
            finally:
                self.temps = real
        return out

    def _sun(self, hist: dict[int, float], m: dict | None, ahead: dict) -> dict | None:
        """加上氣溫預報會準多少；沒有明顯比較準就不用。

        回頭驗證用的是事後的實際氣溫，等於假設預報完全準，所以要再加上預報本身的誤差才能比。
        """
        if m is None or not self.temps or not self._heat(hist):
            return None
        both = {d: v for d, v in hist.items() if d in self.temps}
        if len(both) < 2 * NEED:
            return None
        t, plain = self._trial(both, "t", 7), self._trial(both, m["method"], 7)
        if not t["bands"]:
            return None
        last = sorted(both)[-CHECK:]
        # 誤差大致是常態分布，平均差是標準差的 0.8 倍；一週七天平均下來再往後放大
        off = .8 * ahead["miss"] * (1 + 3 * FADE) * sum(self._slope(both, self._holiday(d), self.temps[d]) for d in last) / max(1e-9, sum(abs(both[d]) for d in last))
        error = math.hypot(t["mape"], off)
        if error >= plain["mape"] * BETTER:
            return None
        then = self._then(both, ahead)
        if len(same := [d for d in then if d in plain["one"]]) >= PROOF:        # 有真的預報紀錄，就要真的比較準
            miss = lambda g: sum(abs(both[d] - g[d]) for d in same)
            if miss(then) >= miss(plain["one"]) * BETTER:
                return None
        return t | {"mape": error, "plain": plain["mape"], "then": then}

    def _apply(self, days: list[dict], hist, m, sun, ahead: dict, keys: tuple, clip) -> int:
        """有氣溫預報的日子改用氣溫算。範圍除了算法本身的誤差，再加上氣溫預報自己的誤差。"""
        n = 0
        for i, r in enumerate(days if sun else []):
            t = ahead["days"].get(r["day"])
            if t is None:
                continue
            self.temps[r["day"]] = t
            v = self._warm(hist, r["day"], "t")
            del self.temps[r["day"]]
            if v is None:
                continue
            lo, hi = sun["bands"][r["holiday"]]
            wide = 1.28 * self._slope(hist, r["holiday"], t) * ahead["miss"] * (1 + FADE * max(0, i - 1))
            r |= {keys[0]: v, keys[1]: clip(v - math.hypot(lo, wide)), keys[2]: v + math.hypot(hi, wide)}
            n += 1
        return n

    def _air(self, t0: int, now: int) -> tuple[dict[int, float], dict[int, float]]:
        """每天的平均室外氣溫（不含今天），和今天到現在每小時的氣溫。"""
        w, d0 = self.weather, self.q.day0(now)
        if not w or not w.cfg:
            return {}, {}
        if not w.cfg.point:
            return {d: v for d, v in w.past().items() if t0 <= d < d0}, {t: v for t, v in w.obs.items() if t >= d0}
        pid = f"{w.cfg.point}:temp_c"
        day, hour = {}, {}
        for t, v in self.q.store.series([pid], t0, now, B15, self.q.off)[pid].items():
            d = self.q.day0(t)
            day.setdefault(d, []).append(v[0])
            if d == d0:
                hour.setdefault(t // 3600 * 3600, []).append(v[0])
        return {d: sum(v) / len(v) for d, v in day.items() if len(v) >= 77 and d < d0}, {t: sum(v) / len(v) for t, v in hour.items()}

    # ---------------------------------------------------------------- 資料
    def _peaks(self, key, t0: int, t1: int) -> tuple[dict[int, float], dict[int, float]]:
        """每天最高的 15 分鐘平均。第二個是今天和資料不到九成的日子，只能參考，不能拿來預測。"""
        ps = self.q.pieces(key, "power_kw")
        cs = [self.an.by[i] for i in self.q.members(key, "power_kw")]
        if not cs or key != "total" and any("power_kw" not in c.points for c in self.an.circuits_of(key)):
            return {}, {}
        t1 = int(t1) // B15 * B15                             # 還沒結束的那一格不算
        s, have = self.q.group_series(ps, "power_kw", t0, t1, B15)
        thin, today = self.q.store.thin([f"{c.id}:power_kw" for c in cs], t0, t1), self.q.day0(t1)       # 斷線剛恢復只讀到一兩筆的，和電費、告警一樣不算需量
        top, n = {}, {}
        for t, v in s.items():
            if have[t] == 1 and t not in thin:
                d = self.q.day0(t)
                top[d], n[d] = max(top.get(d, -math.inf), v), n.get(d, 0) + 1
        full = {d: v for d, v in top.items() if n[d] >= 87 and d < today}
        return full, {d: v for d, v in top.items() if d not in full}

    def _left(self, key, cs, now: int) -> float:
        """今天還剩多少用電沒發生：看最近同類型的日子，這個時間之後通常占一天的幾成。"""
        d0 = self.q.day0(now)
        plain = 1 - (now - d0) / DAY
        if any("power_kw" not in c.points for c in cs):
            return plain
        s, have = self.q.group_series(self.q.pieces(key), "power_kw", d0 - 14 * DAY, d0, B15)
        kind, after, total = self._holiday(d0), 0.0, 0.0
        for t, v in s.items():
            if have[t] == 1 and self._holiday(self.q.day0(t)) == kind:
                total += v
                after += v if t - self.q.day0(t) >= now - d0 else 0
        return min(1.0, max(0.0, after / total)) if total > 0 else plain

    def _limit(self, d: int) -> float | None:
        """那天最嚴的契約容量。離峰日和週六可以用到另外訂的容量。"""
        if not self.site.contract_kw:
            return None
        r = self.money.rates()
        semi, sat, off = r.extra
        room = {PEAK: 0, SEMI: semi, SAT: semi + sat, OFF: semi + sat + off}
        return self.site.contract_kw + min(room[k] for k in r.day_periods(datetime.fromtimestamp(d, self.tz).date()))

    # ---------------------------------------------------------------- 結果
    def report(self, key: str = "total") -> dict:
        return self.q._cached(("forecast", key), 900, lambda: self._alone(key))

    def _alone(self, key):
        with self._busy:                            # temps 是這次計算共用的，一次只算一個對象
            self._fits.clear()
            return self._report(key)

    def _report(self, key):
        an, q = self.an, self.q
        now = int(time.time())
        d0, m0 = q.day0(now), q.month0(now)
        x = datetime.fromtimestamp(m0, self.tz)
        end = int(datetime(x.year + x.month // 12, x.month % 12 + 1, 1, tzinfo=self.tz).timestamp())
        left = (end - d0) // DAY - 1                        # 這個月還有幾個整天
        ahead = max(AHEAD, left)
        cs, t0 = an.circuits_of(key), d0 - LOOK * DAY
        hist = an.daily(key, t0, d0)
        out = {"key": key, "name": q.key_name(key), "now": now, "today": d0, "month": f"{x:%Y-%m}", "month_end": end, "have_days": len(hist), "need_days": NEED, "ready": False, "warnings": [],
               "history": [{"day": d, "kwh": hist.get(d), "holiday": self._holiday(d)} for d in range(d0 - 28 * DAY, d0, DAY)]}
        self.temps, hours = self._air(t0, now)
        coming = self.weather.coming(self.temps, hours) if self.temps and self.weather.online and self.weather.cfg.place else None
        m = self._model(hist, ahead)
        if m is None:
            kinds = [self._holiday(d) for d in hist]
            out["why"] = (f"目前有 {len(hist)} 天完整資料，滿 {NEED} 天才能預測" if len(hist) < NEED else f"{'假日' if kinds.count(True) < 2 else '上班日'}的完整資料不到 2 天，還不能預測")
            return out
        floor = min(hist.values()) >= 0
        clip = lambda v: max(0.0, v) if floor else v
        for r in out["history"]:
            r["guess"] = m["one"].get(r["day"])

        days = []
        for i in range(ahead + 1):                          # 第 0 個是今天
            d = d0 + i * DAY
            v = self.predict(hist, d, m["method"])
            lo, hi = m["bands"][self._holiday(d)]
            days.append({"day": d, "holiday": self._holiday(d), "kwh": v, "lo": clip(v + lo), "hi": v + hi})
        sun = self._sun(hist, m, coming) if coming and coming["days"] else None
        warm = self._apply(days, hist, m, sun, coming, ("kwh", "lo", "hi"), clip)
        if warm:
            for r in out["history"]:
                r["guess"] = sun["then"].get(r["day"], r["guess"])     # 當時沒有預報的日子，維持不看氣溫的預測
        top, part = self._peaks(key, t0, now)
        p = self._model(top, ahead)
        if p:
            for r in days:
                a, b = p["bands"][r["holiday"]]
                v = self.predict(top, r["day"], p["method"])
                r |= {"kw": v, "kw_lo": clip(v + a), "kw_hi": v + b}
            self._apply(days, top, p, self._sun(top, p, coming) if coming and coming["days"] else None, coming, ("kw", "kw_lo", "kw_hi"), clip)
            for r in days:
                v, lim = r["kw"], self._limit(r["day"]) if key == "total" else None
                r["limit_kw"], r["risk"] = lim, None if lim is None else "bad" if v > lim else "warn" if r["kw_hi"] > lim else ""

        by = q.kwh(cs, m0, now)
        so_far, inside = add_up(q.pieces(key), by)[0] or 0, days[1:left + 1]
        rest = days[0]["kwh"] * self._left(key, cs, now)
        total = so_far + rest + sum(r["kwh"] for r in inside)
        n = left + 1
        runs = m["runs"].get(n, [])
        a, b = band(sorted(runs)) if len(runs) >= 10 else (sum(r["lo"] - r["kwh"] for r in days[:n]), sum(r["hi"] - r["kwh"] for r in days[:n]))      # 連續 n 天的實際誤差不夠多，就用每天的誤差放大
        prev, full = q.sum_kwh(key, q.month0(m0 - DAY), m0)
        first = min(hist)
        out["month_kwh"] = {"so_far": so_far, "total": total, "lo": max(so_far, total + a) if floor else total + a, "hi": total + b, "prev": prev if full and first <= q.month0(m0 - DAY) else None}
        if p:
            seen = [v for d, v in [*top.items(), *part.items()] if d >= m0]
            rest_days = days[:left + 1]
            done = max(seen, default=None)
            out["month_kw"] = {"so_far": done, "likely": max([*seen, *(r["kw"] for r in rest_days)]), "hi": max([*seen, *(r["kw_hi"] for r in rest_days)]), "contract_kw": self.site.contract_kw if key == "total" else None}
        out["cost"] = self._cost(out["month"], total, out["month_kwh"]) if key == "total" else None
        level = "low" if len(hist) < 28 or m["mape"] > .2 else "mid" if len(hist) < 56 or m["mape"] > .1 else "good"
        out |= {"ready": True, "days": days, "method": (METHODS | WARM)[m["method"]], "error": m["mape"], "error_kw": p and p["mape"], "checked": len(m["one"]), "level": level}
        out["weather"] = self._about(hist, m, sun, coming, warm)
        w = out["warnings"]
        if len(hist) < 56:
            w.append(f"只有 {len(hist)} 天完整資料，還看不出換季的變化，滿兩個月後會比較準")
        if first > m0 + B15 and len(by):
            w.append("這個月不是從 1 號開始收集，整月用電只包含開始收集之後的部分")
        if miss := [c.name for c in cs if c.id not in by]:
            w.append(f"{'、'.join(miss[:3])}這個月沒有用電資料，預測會偏低")
        years = {datetime.fromtimestamp(r["day"], self.tz).year for r in days}
        if miss := sorted(y for y in years if not any(h.startswith(str(y)) for h in self.off_days | self.site.holidays)):
            w.append(f"沒有 {'、'.join(map(str, miss))} 年的國定假日，那幾天會被當成上班日。請填在設定檔 site 的 holidays")
        return out

    def _about(self, hist, m, sun, coming, warm: int) -> dict:
        """畫面上說明氣溫有沒有用上、為什麼。"""
        w, text = self.weather, self._heat(hist) if self.temps else ""
        out = {"on": bool(w and w.cfg), "days": warm or (-1 if m["method"] == "p" else 0), "text": text, "error": sun and sun["mape"], "plain": sun and sun["plain"],
               "temps": {str(d): round(t, 1) for d, t in coming["days"].items()} if coming else {}, "why": "", "problem": w.error if w and w.cfg else ""}
        have = sum(d in self.temps for d in hist)
        if not out["on"]:
            out["why"] = "還沒有設定氣溫來源"
        elif have < 2 * NEED:
            out["why"] = f"同時有用電和氣溫的完整資料目前 {have} 天，滿 {2 * NEED} 天才能看出氣溫的影響"
        elif not text:
            out["why"] = "這個對象的用電看不出和氣溫有關"
        elif not w.online or not w.cfg.place:
            out["why"] = "" if warm or m["method"] == "p" else "沒有氣溫預報，只看最近的氣溫沒有比較準"
        elif not coming:
            out["why"] = "目前沒有拿到氣溫預報"
        elif not coming["days"]:
            out["why"] = f"正在對照氣溫預報和現場氣溫的差，已經 {coming['pairs']} 天，滿 3 天才會採用"
        elif not sun:
            out["why"] = "把氣溫預報的誤差算進去後，沒有明顯比較準，所以沒有採用"
        return out

    def _cost(self, month, total, span):
        """整月電費概估：流動電費用這個月到目前的平均單價。"""
        if self.site.tariff is None or not self.site.contract_kw:
            return None
        m = next((x for x in self.money.report()["months"] if x["month"] == month), None)
        if not m or m["kwh"] <= 0 or time.time() - self.q.month0(time.time()) < 3 * DAY:
            return None
        k = m["energy"] / m["kwh"]
        adj = 1 + (m["pf_adjust"] / (m["basic"] + m["energy"]) if m["basic"] + m["energy"] else 0)
        f = lambda kwh: (m["basic"] + k * kwh) * adj + m["over_cost"]
        return {"total": f(total), "lo": f(span["lo"]), "hi": f(span["hi"]), "over_cost": m["over_cost"]}


def band(errs: list[float]) -> tuple[float, float]:
    """十次有八次落在裡面的誤差範圍；樣本太少就用出現過的最大誤差。"""
    n = len(errs)
    if n < 10:
        return min(errs[0], 0.0), max(errs[-1], 0.0)
    at = lambda f: errs[min(n - 1, max(0, round(f * (n - 1))))]
    return min(at(.1), 0.0), max(at(.9), 0.0)
