"""畫面要的彙整資料：總功率、分類、今日用電、需量。全部只讀資料庫。"""
from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict

from .config import Site
from .quantities import QUANTITIES
from .store import B15, Store
from .tree import Flow, add_up, cross, net

STALE_S = 900
CACHE = 256                          # 最多記住幾份算好的結果
AGGS = {"avg": "平均", "max": "最大", "min": "最小", "last": "最後一筆", "demand": "最大 15 分鐘平均", "band": "平均與最大最小範圍"}
BUCKETS = (60, 120, 300, 600, 900, 1800, 3600, 21600, 86400)
MAX_CELLS = 1500                                   # 一條線最多幾格，再多畫面上也分不出來
MAX_ROWS = 2_000_000                               # 合計要取最大、最小時，最多讀幾筆原始值


class Queries:
    def __init__(self, site: Site, store: Store):
        self.site, self.store = site, store
        self.off = int(site.utc_offset_h * 3600)
        self.link()
        self._cache: OrderedDict = OrderedDict()            # {key: (到什麼時候過期, 結果)}
        self._lock, self._round = threading.Lock(), 0
        self.by = {c.id: c for c in site.circuits}          # 實際的迴路，加上虛擬點位

    def link(self) -> None:
        """依設定檔排好上下層和每一種合計。空間或設備改名之後要再排一次。"""
        site = self.site
        mains = [c for c in site.circuits if c.role == "main" and ("power_kw" in c.points or "energy_kwh" in c.points)]
        # 只有度數、沒有功率的分路也算用電，只是畫不出功率
        self.branches = [c for c in site.circuits if c.role == "branch" and ("power_kw" in c.points or "energy_kwh" in c.points)]
        flow = Flow(site)                                   # 上下層關係和加總規則
        top = [flow.by[i] for i, _ in flow.pieces("total")]
        # 有總表就用總表當總用電，沒有就把最上層的分路加起來
        self.total_circuits = mains or top
        # 總表只有度數時，功率和需量退一步用有功率的總表或分路，會偏低但不會整個消失
        self.power_circuits = self.total_circuits if not mains or all("power_kw" in c.points for c in mains) else [
            c for c in mains if "power_kw" in c.points] or [flow.by[i] for i, _ in flow.pieces("total", "power_kw")]
        self.top = top                                      # 直接接在總表底下的電表
        self.categories, self.flow = flow.categories, flow
        self.groups = {k: self.members(k, None) for k in ("total", *flow.sets, *flow.boards)}       # 每個合計會讀到哪些電表

    def set_virtual(self, vs: dict) -> None:
        self.store.virtual = {f"{i}:{k}": f for i, c in vs.items() for k, f in c.formulas.items()}
        for i in [i for i, c in self.by.items() if c.role == "virtual" and i not in vs]:
            del self.by[i]
        self.by.update(vs)
        self.clear()

    def sources(self, cid: str, quantity: str | None = None) -> list[str]:
        """這個迴路實際讀了哪些點位；虛擬點位就是公式裡的來源。"""
        c = self.by.get(cid)
        if c is None:
            return []
        return list(dict.fromkeys(p for k in ([quantity] if quantity else c.points) for p in (c.formulas[k].pids if c.role == "virtual" and k in c.formulas else [f"{cid}:{k}"])))

    def pieces(self, key: str, quantity: str | None = None) -> list[tuple[str, tuple[str, ...]]]:
        """這個合計怎麼加減：[(加這顆, (減這幾顆))]。quantity 空白是算用電量，有度數或功率的電表都用。"""
        if key == "total":
            return [(c.id, ()) for c in (self.total_circuits if quantity in (None, "energy_kwh") else self.power_circuits)]
        return self.flow.pieces(key, quantity) if self.flow.has(key) else [(key, ())]

    def is_group(self, key: str) -> bool:
        """是合計，不是單一個迴路。包含「分類@位置」。"""
        return key in self.groups or self.flow.both(key) is not None

    def at(self, key: str, place: str) -> str:
        """整頁位置：總用電換成那個位置，分類換成那個位置裡的分類，其他的不變。"""
        if not place:
            return key
        return place if key == "total" else cross(key, place) if key.startswith("cat.") and key in self.groups else key

    def members(self, key: str, quantity: str | None) -> list[str]:
        """這個合計會讀到哪些迴路，包含要扣掉的。"""
        return list(dict.fromkeys(x for i, minus in self.pieces(key, quantity) for x in (i, *minus)))

    def signs(self, key: str) -> dict[str, int]:
        """{迴路: 1 或 -1}，給「缺任何一個就不算」的地方用。"""
        ps = self.pieces(key)
        return {i: 1 for i, _ in ps} | {m: -1 for _, minus in ps for m in minus}

    def demand_pieces(self, key: str) -> list[tuple[str, tuple[str, ...]]]:
        """算 15 分鐘需量要讀的功率點位：[(加這顆, (減這幾顆))]。沒有有效功率時回傳空清單。"""
        if key == "total":
            return [(c.id, ()) for c in self.power_circuits if "power_kw" in c.points]
        if self.is_group(key):
            return self.pieces(key, "power_kw")
        c = self.by.get(key)
        return [(key, ())] if c is not None and "power_kw" in c.points else []

    def demand_month(self, key: str, m0: int, m1: int, now: int | None = None) -> tuple[dict[int, float], list[int]]:
        """一個曆月內每 15 分鐘的有效需量（電費頁與負荷持續曲線共用這一份規則）。

        - 整格都在 [m0, min(m1, now_b15)) 內且已結束。
        - 合計照 pieces 加減，缺任何一個迴路、或讀值不到該月平常一半的那一格不算。
        - 負值當 0；沒有 15 分鐘資料不拿較粗的平均代替。
        - 結束的月份暫存一天；修正數值、登記換表、改虛擬點位會呼叫 clear() 清掉重算。
        回傳 ({時間: 需量 kW}, 所有至少有一個迴路有資料的 15 分鐘時間清單)。
        """
        now_b15 = (int(time.time()) if now is None else int(now)) // B15 * B15
        end = min(m1, now_b15)
        if end <= m0:
            return {}, []

        def compute() -> tuple[dict[int, float], list[int]]:
            ps = self.demand_pieces(key)
            if not ps:
                return {}, []
            if len(ps) == 1 and not ps[0][1] and (c := self.by.get(ps[0][0])) and c.role == "virtual":
                pid = f"{c.id}:power_kw"
                s = self.store.series([pid], m0, end, B15, self.off).get(pid, {})
                thin = self.store.thin([pid], m0, end)
                full = {t: max(0.0, v[0]) for t, v in sorted(s.items()) if m0 <= t < end and t not in thin}
                return full, sorted(t for t in s if m0 <= t < end)
            weights: dict[str, int] = {}
            for plus, minus in ps:
                weights[f"{plus}:power_kw"] = 1
                for m in minus:
                    weights[f"{m}:power_kw"] = -1
            pids = list(weights)
            total = self.store.net15(weights, m0, end)
            thin = self.store.thin(pids, m0, end)
            need = len(weights)
            full = {t: max(0.0, v) for t, (v, k) in sorted(total.items()) if k >= need and t not in thin}
            return full, sorted(total)

        if m1 + 3600 < now_b15:
            return self._cached(("demand-month", key, m0), 86400, compute)
        return self._cached(("demand-month", key, m0, end), 60, compute)

    def sum_kwh(self, key: str, t0: int, t1: int) -> tuple[float | None, bool]:
        """(用電量, 是不是每一顆電表都有資料)"""
        ps = self.pieces(key)
        v, n = add_up(ps, self.kwh([self.by[i] for i in self.members(key, None) if i in self.by], t0, t1))
        return v, bool(ps) and n == len(ps)

    def key_name(self, key: str) -> str:
        if key == "total":
            return "總用電"
        if key in self.flow.boards:
            return self.flow.boards[key].name
        if two := self.flow.both(key):
            return f"{two[1].split('.', 1)[1]} {two[0][4:]}合計"
        return key.split(".", 1)[1] + "合計" if key in self.groups else self.by[key].name if key in self.by else key

    def day0(self, t: float) -> int:
        return (int(t) + self.off) // 86400 * 86400 - self.off

    def month0(self, t: float) -> int:
        g = time.gmtime(int(t) + self.off)
        return self.day0(t) - (g.tm_mday - 1) * 86400

    def _cached(self, key, ttl, fn):
        now = time.monotonic()
        with self._lock:
            hit, begun = self._cache.get(key), self._round
            if hit and now < hit[0]:
                self._cache.move_to_end(key)
                return hit[1]
        v = fn()
        with self._lock:
            now = time.monotonic()
            for k in [k for k, x in self._cache.items() if x[0] <= now]:
                del self._cache[k]
            if begun == self._round:                    # 算到一半有人改了數值，這份就不留
                self._cache[key] = (now + ttl, v)
                self._cache.move_to_end(key)
            while len(self._cache) > CACHE:
                self._cache.popitem(last=False)
        return v

    def clear(self) -> None:
        """登記換表之後，算過的用電量要重算。"""
        with self._lock:
            self._cache.clear()
            self._round += 1

    # ---------- 趨勢 ----------
    def group_series(self, pieces: list, quantity: str, t0: int, t1: int, bucket: int) -> tuple[dict, dict]:
        """多個迴路加減。第二個回傳值是每個時間有幾成迴路有資料，畫面用來標示缺漏。"""
        has = lambda c: c in self.by and quantity in self.by[c].points
        ps = [(i, minus) for i, minus in pieces if has(i)]
        pids = list(dict.fromkeys(f"{x}:{quantity}" for i, minus in ps for x in (i, *minus) if has(x)))
        data = {p.rsplit(":", 1)[0]: {t: v[0] for t, v in s.items()} for p, s in self.store.series(pids, t0, t1, bucket, self.off).items()}
        total, n = {}, {}
        for s in net(ps, data).values():
            for t, a in s.items():
                total[t] = total.get(t, 0.0) + a
                n[t] = n.get(t, 0) + 1
        # 還沒結束的那一格只有部分迴路讀到，加起來會偏低，先不畫
        for t in [t for t in total if t + bucket > min(t1, time.time())]:
            del total[t]
        return total, {t: n[t] / max(1, len(ps)) for t in total}

    def series(self, keys: list[str], t0: int, t1: int, want: int = 0, agg: str = "avg") -> dict:
        """want 是人選的間隔（秒），0 是自動；agg 是每一格的取值方式。

        人選的間隔照用。真的做不到才放大，並在 why 寫原因：long 期間太長、slow 比讀取間隔細、
        demand 需量至少 15 分鐘、old 這段期間沒有那麼細的資料。
        """
        names = {i: c for i, c in list(self.by.items())}
        # 一格至少要涵蓋兩次讀取，否則讀取時間稍微錯開就會出現空格，合計會假性下降
        every = {k: max((self._interval(cid, q) for cid0, q in [k.rsplit(":", 1)] for cid in self.members(cid0, q)), default=0) for k in keys}
        need = max(every.values(), default=0) * 2
        why, up = "", lambda n: next((b for b in BUCKETS if b >= n), BUCKETS[-1])
        if not want or (t1 - t0) / want > MAX_CELLS:
            bucket, why = up(max(need, want, self.store.bucket_for(t1 - t0))), "long" if want else ""
        else:                                          # 單一迴路一次讀取就有一格；要加減好幾個迴路的，還是要涵蓋兩次讀取
            bucket = up(want)
            if (low := up(max((v if self._alone(k) else v * 2 for k, v in every.items()), default=0))) > bucket:
                bucket, why = low, "slow"
        if agg == "demand" and bucket < B15:
            bucket, why = B15, "demand" if want else ""
        if bucket < 3600:                              # 太久以前只剩比較粗的記錄
            grain = self.store.grain_at([f"{c}:{q}" for k in keys for c0, q in [k.rsplit(":", 1)] for c in self.members(c0, q)], t0, t1)
            if up(grain) > bucket:
                bucket, why = up(grain), "old" if want else ""
        out, single = [], [k for k in keys if not self.is_group(k.rsplit(":", 1)[0])]
        data = self.reduced(single, t0, t1, bucket, agg)
        for k in keys:
            cid, q = k.rsplit(":", 1)
            if self.is_group(cid):
                s, cover, step = self.group_reduced(self.pieces(cid, q), q, t0, t1, bucket, max(60, every[k] * 2), agg)
                pts = [[t, *s[t]] for t in sorted(s)]
                name = "總用電" if cid == "total" else self.flow.boards[cid].name if cid in self.flow.boards else self.key_name(cid) if self.flow.both(cid) else cid.split(".", 1)[1]
                out.append({"key": k, "name": name, "quantity": q, "points": pts, "partial": any(v < .999 for v in cover.values()), "step": step})
            elif cid in names and q in QUANTITIES:
                pts = [[t, *data[k][t]] for t in sorted(data[k])]
                step = 0 if self._alone(k) or agg not in ("max", "min", "band") else min(bucket, max(self.store.formula_step(k, bucket), self.store.grain_at([k], t0, t1)))
                out.append({"key": k, "name": names[cid].labels.get(q, ("", ""))[1] or names[cid].name, "quantity": q, "points": pts, "partial": False, "step": step})
        return {"from": t0, "to": t1, "bucket": bucket, "want": want, "why": why, "agg": agg, "series": out}

    def _alone(self, key: str) -> bool:
        """單一個真的迴路，不是合計也不是虛擬點位。"""
        c = self.by.get(key.rsplit(":", 1)[0])
        return c is not None and c.role != "virtual"

    def reduced(self, pids: list[str], t0: int, t1: int, bucket: int, agg: str) -> dict[str, dict[int, tuple]]:
        """單一點位：{點位: {時間: (取值, 最低, 最高)}}"""
        if agg == "demand":                            # 先算 15 分鐘平均，再取這一格裡最大的
            out: dict[str, dict[int, tuple]] = {}
            for p, s in self.store.series(pids, t0, t1, B15, self.off).items():
                o, thin = out.setdefault(p, {}), self.store.thin([p], t0, t1)
                for t, (a, lo, hi) in s.items():
                    if t + B15 > min(t1, time.time()) or t in thin:
                        continue                       # 還沒滿 15 分鐘、或只讀到一兩筆的不算需量
                    b = (t + self.off) // bucket * bucket - self.off
                    x = o.get(b)
                    o[b] = (a, lo, hi) if x is None else (max(a, x[0]), min(lo, x[1]), max(hi, x[2]))
            return out
        data = self.store.series(pids, t0, t1, bucket, self.off)
        if agg in ("max", "min"):
            i = 2 if agg == "max" else 1
            return {p: {t: (v[i], v[1], v[2]) for t, v in s.items()} for p, s in data.items()}
        if agg == "last":
            last = self.store.lasts(pids, t0, t1, bucket, self.off)
            return {p: {t: (last[p].get(t, v[0]), v[1], v[2]) for t, v in s.items()} for p, s in data.items()}
        return data

    def group_reduced(self, pieces: list, q: str, t0: int, t1: int, bucket: int, fine: int, agg: str):
        """多個迴路：先在同一時間相加，再取最大、最小或最後。各自的最大值不在同一刻發生，不能直接相加。

        第三個回傳值是先用幾秒的平均相加，畫面上要寫出來；取平均和需量時是 0。
        """
        cids = list(dict.fromkeys(x for i, minus in pieces for x in (i, *minus)))
        grain = self.store.grain_at([f"{c}:{q}" for c in cids], t0, t1)
        if grain <= 60 and t0 < time.time() - self.site.raw_days * 86400:
            grain = B15
        if agg == "demand":
            step = B15
        elif grain >= B15 or t1 - t0 > 2 * 86400 and (bucket > B15 or not self._few(cids, q, t1 - t0)):
            step = max(B15, grain)
        else:
            low = max(int(math.ceil(fine)), grain)
            unit = grain if grain > 60 else 1
            step = next((bucket // k for k in range(bucket // max(1, low), 0, -1) if bucket % k == 0 and (bucket // k) % unit == 0), bucket)
        if agg == "avg" or step >= bucket and agg != "demand":
            s, cover = self.group_series(pieces, q, t0, t1, bucket)
            return {t: (v, None, None) for t, v in s.items()}, cover, 0 if agg == "avg" else bucket
        s, cover = self.group_series(pieces, q, t0, t1, step)
        cells: dict[int, list] = {}
        thin = self.store.thin([f"{c}:{q}" for c in cids if c in self.by and q in self.by[c].points], t0, t1) if agg == "demand" else ()
        for t in sorted(s):
            if t in thin:
                continue
            if cover[t] >= 1 or agg == "last":         # 缺迴路的時刻合計會偏低，不採用
                cells.setdefault((t + self.off) // bucket * bucket - self.off, []).append(s[t])
        f = {"max": max, "demand": max, "min": min, "last": lambda v: v[-1], "band": lambda v: sum(v) / len(v)}[agg]
        return {t: (f(v), min(v), max(v)) for t, v in cells.items()}, cover, 0 if agg == "demand" else step

    def _few(self, cids: list[str], q: str, span: int) -> bool:
        """這段期間的原始值不多，直接用原始值算也不會卡住。"""
        return sum(span / max(1, self._interval(c, q)) for c in cids) <= MAX_ROWS

    def _interval(self, cid: str, quantity: str) -> float:
        c = self.by.get(cid)
        if c is not None and c.role == "virtual":
            return max((self._interval(*p.rsplit(":", 1)) for p in self.sources(cid, quantity)), default=0) if quantity in c.points else 0
        p = c.points.get(quantity) if c else None
        return 0 if p is None else c.device.line.interval_s if p.speed == "fast" else c.device.line.slow_interval_s

    # ---------- 用電量 ----------
    def kwh(self, circuits, t0: int, t1: int) -> dict[str, float]:
        """優先用電表的累積電能；沒有電能點位的迴路改用平均功率乘時間。"""
        t1 = min(t1, int(time.time()) + 1)
        got = self.store.energy([f"{c.id}:energy_kwh" for c in circuits if "energy_kwh" in c.points], t0, t1)
        out = {c.id: got[f"{c.id}:energy_kwh"] for c in circuits if f"{c.id}:energy_kwh" in got}
        rest = [c.id for c in circuits if "energy_kwh" not in c.points]
        power = [f"{c}:power_kw" for c in rest]
        step = max(B15, self.store.grain_at(power, t0, t1)) if power else B15
        for pid, s in self.store.series(power, t0 // step * step, t1, step, self.off).items():
            if s:                                       # 完全沒有資料不是 0 度
                out[pid.rsplit(":", 1)[0]] = sum(v[0] * (min(t + step, t1) - max(t, t0)) for t, v in s.items()) / 3600
        return out

    # ---------- 總覽 ----------
    def live(self) -> dict[str, dict]:
        now = time.time()
        slowest = {c.id: max(STALE_S, 3 * c.device.line.slow_interval_s) for c in self.site.circuits}
        out = {p: {"v": v, "t": t, "stale": now - t > slowest.get(p.rsplit(":", 1)[0], STALE_S)}
               for p, (t, v) in list(self.store.latest.items())}
        for p, f in list(self.store.virtual.items()):
            if not QUANTITIES[p.rsplit(":", 1)[1]].counter and (v := f.value({x: out[x]["v"] for x in f.pids if x in out})) is not None:
                out[p] = {"v": v, "t": min(out[x]["t"] for x in f.pids), "stale": any(out[x]["stale"] for x in f.pids)}
        return out

    def overview(self, place: str = "") -> dict:
        r = self._cached("overview", 5, self._overview)
        return r | self._cached(("overview", place), 5, lambda: self._at(place, r)) if place else r

    def _at(self, place: str, whole: dict) -> dict:
        """整頁位置的功率、用電和碳排。需量、契約容量沒有拆到各位置，維持全館的。"""
        now, live = time.time(), self.live()
        d0, m0, t1 = self.day0(now), self.month0(now), int(now) + 1
        fresh = {i: x["v"] for i in self.members(place, "power_kw") if (x := live.get(f"{i}:power_kw")) and not x["stale"]}
        today, full = self.sum_kwh(place, d0, t1)
        yday, same = self.sum_kwh(place, d0 - 86400, int(now) - 86400)
        month = self._cached(("month", m0, place), 300, lambda: self.sum_kwh(place, m0, t1)[0])
        cats = [f"cat.{n}" for n in self.categories]
        return {"place": place, "power_kw": add_up(self.pieces(place, "power_kw"), fresh)[0], "power_have": len(fresh), "power_need": len(self.members(place, "power_kw")),
                "today_kwh": today, "yesterday_kwh": yday if full and same else None, "month_kwh": month, "co2_t": None if month is None else month * whole["carbon_factor"] / 1000,
                "sums": {cross(k, place): self.pieces(cross(k, place), "power_kw") for k in cats}, "used": [k for k in cats if self.flow.inside(cross(k, place))]}

    def _overview(self) -> dict:
        now = time.time()
        d0, m0 = self.day0(now), self.month0(now)
        live = self.live()
        cur = [live.get(f"{c.id}:power_kw") for c in self.power_circuits if "power_kw" in c.points]
        good = [x["v"] for x in cur if x and not x["stale"]]
        today = self.kwh(self.total_circuits, d0, int(now) + 1)
        yday = self.kwh(self.total_circuits, d0 - 86400, int(now) - 86400)
        month = self._cached(("month", m0), 300, lambda: self.kwh(self.total_circuits, m0, int(now) + 1))
        power = self.members("total", "power_kw")
        ps = self.pieces("total", "power_kw")
        q15, cover = self.group_series(ps, "power_kw", d0, int(now) + 1, B15)
        thin = self.store.thin([f"{c}:power_kw" for c in power], d0, int(now) + 1)
        demand = max((max(0.0, v) for t, v in q15.items() if cover[t] >= 1 and t not in thin), default=None)      # 和電費、告警用同一個算法
        same = self.kwh(self.flow.counted, d0, int(now) + 1)
        cats = [{"name": n, "kwh": add_up(self.pieces(f"cat.{n}"), same)[0] or 0} for n in self.categories]
        t_kwh, y_kwh, m_kwh = sum(today.values()), sum(yday.values()), sum(month.values())
        terms = self.site.at(now)
        ck = terms.contract_kw
        return {
            "now": now, "power_kw": sum(good) if good else None, "power_have": len(good), "power_need": len(cur),
            "today_kwh": t_kwh, "yesterday_kwh": y_kwh or None, "month_kwh": m_kwh, "co2_t": m_kwh * terms.carbon_factor / 1000,
            "carbon_factor": terms.carbon_factor, "demand_kw": demand, "contract_kw": ck,
            "demand_ratio": demand / ck if ck and demand is not None else None,
            "categories": sorted(cats, key=lambda x: -x["kwh"]), "day0": d0,
            "today_curve": sorted(q15.items()),
            "yesterday_curve": self._cached(("y", d0), 600, lambda: sorted(self.group_series(ps, "power_kw", d0 - 86400, d0, B15)[0].items())),
        }
