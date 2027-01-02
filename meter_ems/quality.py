"""資料品質：換表與讀數歸零的登記、缺漏時段、資料完整率。"""
from __future__ import annotations

import math
import time

from .config import Circuit
from .queries import Queries
from .quantities import ELECTRIC, QUANTITIES, of
from .store import B15

DAY = 86400
KINDS = {"change": "換表", "reset": "讀數歸零", "exclude": "這一段不計入"}
AUTO = {"wrap": "計數器計滿重新起算"}          # 程式自己登記的
SPIKE = 3                           # 只看電能：度數增加的速度超過最高功率的幾倍，就懷疑是換表或讀錯


class Quality:
    def __init__(self, q: Queries, uptime=None, clock=time.time):
        self.q, self.site, self.store, self.uptime, self.clock = q, q.site, q.store, uptime, clock
        self.by = {c.id: c for c in self.site.circuits}
        self.counters = {f"{c.id}:{k}": c for c in self.site.circuits for k in c.points if QUANTITIES[k].counter}

    # ---------------------------------------------------------------- 完整率
    def _pid(self, c: Circuit) -> str:
        """代表這個迴路的點位：讀得最勤的那一個。"""
        return f"{c.id}:{min(c.points, key=lambda k: (self.q._interval(c.id, k), k != 'power_kw'))}"

    def _range(self, t0: float, t1: float) -> tuple[int, int]:
        return int(t0) // B15 * B15, int(min(t1, self.clock())) // B15 * B15        # 還沒結束的那一格不算

    def _detail(self, pids: list[str], t0: float, t1: float) -> dict[str, dict]:
        """虛擬點位只要有一個來源缺資料，那一段就算缺。"""
        fs = {p: self.store.virtual[p].pids for p in pids if p in self.store.virtual}
        d = self._measured(list(dict.fromkeys([p for p in pids if p not in fs] + [x for v in fs.values() for x in v])), t0, t1)
        a, b = self._range(t0, t1)
        for p, xs in fs.items():
            if any(d[x]["rate"] is None for x in xs):
                d[p] = {"rate": None, "missing_s": 0, "gaps": []}
                continue
            start = max(d[x]["start"] for x in xs)
            gaps: list[tuple[int, int]] = []
            for g0, g1 in sorted((max(g[0], start), g[1]) for x in xs for g in d[x]["gaps"] if g[1] > start):
                if gaps and g0 <= gaps[-1][1]:
                    gaps[-1] = (gaps[-1][0], max(g1, gaps[-1][1]))
                else:
                    gaps.append((g0, g1))
            lost = min(sum(y - x for x, y in gaps), b - start)
            d[p] = {"rate": 1 - lost / (b - start), "missing_s": lost, "gaps": gaps, "start": start}
        return d

    def _measured(self, pids: list[str], t0: float, t1: float) -> dict[str, dict]:
        t0, t1 = self._range(t0, t1)
        first = self.store.first_seen()
        have, gaps = self.store.slots(pids, t0, t1)
        out = {}
        for p in pids:
            start = max(t0, first[p] // B15 * B15) if p in first else t1
            step = max(1, math.ceil(self.q._interval(*p.rsplit(":", 1)) / B15)) * B15        # 本來就讀得比較慢的點位
            want = (t1 - start) // step
            if want <= 0:
                out[p] = {"rate": None, "missing_s": 0, "gaps": []}
                continue
            n, a, b = have.get(p, (0, t1, t1))
            g = [x for x in ((start, a), *gaps.get(p, []), (b + B15, t1)) if x[1] - x[0] >= step]
            lost = min(sum(y - x for x, y in g), t1 - start)
            out[p] = {"rate": 1 - lost / (t1 - start), "missing_s": lost, "gaps": g, "start": start}
        return out

    def rates(self, pids: list[str], t0: float, t1: float) -> dict[str, float | None]:
        return {p: x["rate"] for p, x in self._detail(pids, t0, t1).items()}

    def rate(self, circuits: list[Circuit], t0: float, t1: float) -> tuple[float | None, list[tuple[Circuit, float | None, int]]]:
        """(平均完整率, [(迴路, 完整率, 缺幾秒)])，報表用。"""
        cs = [c for c in circuits if c.points]
        # 功率和度數都要有才算完整：只看其中一個，另一個整天讀不到也不會發現
        key = {c.id: [f"{c.id}:{k}" for k in ("power_kw", "energy_kwh") if k in c.points] or [self._pid(c)] for c in cs}
        d = self._detail(list(dict.fromkeys(p for v in key.values() for p in v)), t0, t1)
        worst = lambda c: min((d[p] for p in key[c.id] if d[p]["rate"] is not None), key=lambda x: x["rate"], default={"rate": None, "missing_s": 0})
        rows = [(c, (x := worst(c))["rate"], x["missing_s"]) for c in cs]
        good = [r for _, r, _ in rows if r is not None]
        return (sum(good) / len(good) if good else None), rows

    def rates_for_spans(self, circuits: list[Circuit], spans: list[tuple[int, int]]) -> list[float | None]:
        """一次算多個不重疊區間的平均完整率，結果和逐一呼叫 rate() 相同。"""
        if not spans:
            return []
        cs = [c for c in circuits if c.points]
        key = {c.id: [f"{c.id}:{k}" for k in ("power_kw", "energy_kwh") if k in c.points] or [self._pid(c)] for c in cs}
        pids = list(dict.fromkeys(p for v in key.values() for p in v))
        norm = [self._range(a, b) for a, b in spans]
        first = self.store.first_seen()
        fast = [p for p in pids if p not in self.store.virtual and max(1, math.ceil(self.q._interval(*p.rsplit(":", 1)) / B15)) * B15 == B15]
        slow = [p for p in pids if p not in fast]
        counts = self.store.slot_counts(fast, norm) if fast else {}
        out: list[float | None] = []
        for i, (t0, t1) in enumerate(norm):
            d = self._detail(slow, t0, t1) if slow else {}
            for p in fast:
                start = max(t0, first[p] // B15 * B15) if p in first else t1
                want = (t1 - start) // B15
                if want <= 0:
                    d[p] = {"rate": None}
                else:
                    n = min(counts.get((p, i), 0), want)
                    d[p] = {"rate": 1 - (want - n) * B15 / (t1 - start)}
            good = []
            for c in cs:
                rs = [d[p]["rate"] for p in key[c.id] if d[p]["rate"] is not None]
                if rs:
                    good.append(min(rs))
            out.append(sum(good) / len(good) if good else None)
        return out

    def notes(self, circuits: list[Circuit], t0: float, t1: float) -> list[tuple[str, str]]:
        """寫進報表「說明」頁的完整率。"""
        mean, rows = self.rate(circuits, t0, t1)
        if mean is None:
            return [("資料完整率", "這段期間沒有資料")]
        low = sorted((x for x in rows if x[1] is not None and x[1] < .995), key=lambda x: x[1])
        text = percent(mean) + ("" if not low else f"；缺較多的：{'、'.join(f'{c.name} {percent(r)}' for c, r, _ in low[:5])}" + (f" 等 {len(low)} 個迴路" if len(low) > 5 else ""))
        return [("資料完整率", text), ("完整率算法", "有讀到資料的 15 分鐘格數，除以應有的格數；從該迴路第一筆資料開始算。缺資料的時段不會當成 0。")]

    # ---------------------------------------------------------------- 換表與歸零
    def steps(self, t0: float, t1: float) -> list[dict]:
        """還沒登記的讀數倒退或暴增。水量、氣量這些不能用功率推算，只看倒退。"""
        power = [f"{c.id}:power_kw" for c in {c.id: c for c in self.counters.values()}.values() if "power_kw" in c.points]
        top = {}
        for p, s in self.store.series(power, int(t0) // DAY * DAY - DAY, int(t1), DAY).items():
            if s:
                top[p.rsplit(":", 1)[0]] = max(max(abs(v[1]), abs(v[2])) for v in s.values())
        lim = {p: SPIKE * max(top[c.id], 1.0) for p, c in self.counters.items() if c.id in top and p.rsplit(":", 1)[1] in ELECTRIC}
        out = self.store.steps(list(self.counters), int(t0), int(t1), lim)
        return [x | {"circuit": self.counters[x["pid"]].id, "name": self.counters[x["pid"]].name, "quantity": x["pid"].rsplit(":", 1)[1]} for x in out]

    def events(self) -> list[dict]:
        c = self.store.reader()
        try:
            rows = c.execute("select id, pid, ts, kind, old, new, note, who, made from meter_event order by ts desc").fetchall()
        finally:
            c.close()
        out = []
        for r in rows:
            x = dict(zip(("id", "pid", "ts", "kind", "old", "new", "note", "who", "made"), r))
            cid, k = x["pid"].rsplit(":", 1)
            out.append(x | {"kind_name": (KINDS | AUTO)[x["kind"]], "circuit": cid, "name": self.by[cid].name if cid in self.by else cid, "quantity": k})
        return out

    def add(self, pid: str, ts: int, kind: str, old: float | None, new: float | None, note: str, who: str) -> None:
        if pid not in self.counters:
            raise ValueError("這個迴路沒有電度或其他累積讀數")
        if kind not in KINDS:
            raise ValueError("沒有這種登記")
        if ts > self.clock() + 60:
            raise ValueError("時間不能在未來")
        if kind == "change" and (old is None or new is None):
            raise ValueError("換表要填舊表最後讀數和新表起始讀數")
        if any(v is not None and not (math.isfinite(v) and v >= 0) for v in (old, new)):
            raise ValueError("讀數要是 0 以上的數字")
        at, pv, v, pe, e = self._locate(pid, ts, kind, old, new)
        # 把當時的讀數存下來：原始值彙總成 15 分鐘之後，就看不到切換前的最後一筆了
        if kind == "reset":
            old, new = pv if old is None else old, 0.0 if new is None else new
        elif kind == "exclude":
            old, new = pv, v
        if kind != "exclude":
            if old is not None and old < pv - 1e-6:
                raise ValueError(f"舊表最後讀數 {old:g} 比換表前收到的讀數 {pv:g} 還小，請再確認")
            if new is not None and new > v + 1e-6:
                raise ValueError(f"新表起始讀數 {new:g} 比換表後收到的讀數 {v:g} 還大，請再確認")
        with self.store.lock:
            db = self.store.db
            if db.execute("select 1 from meter_event where pid=? and (ts/900=? or ts>? and ts<=?)", (pid, at // B15, pe, e)).fetchone():
                raise ValueError("這個時間已經登記過，要修改請先移除原本的登記")
            db.execute("insert into meter_event(pid, ts, kind, old, new, note, who, made) values(?,?,?,?,?,?,?,?)", (pid, at, kind, old, new, note[:200], who, int(self.clock())))
            db.commit()
        self.q.clear()

    def _locate(self, pid: str, ts: int, kind: str, old, new) -> tuple:
        """人填的時間不會剛好，從前後 6 小時的讀數找真正切換的那一筆；中間停了很久才換表，就看空檔前後那兩筆。"""
        near = self.store.pairs_near(pid, ts - 6 * 3600, ts + 6 * 3600)
        hit = next((x for x in near if x[0] == ts), None)                       # 從畫面列出的那一筆登記
        if kind == "exclude":
            x = hit or next((x for x in near if x[0] >= ts), None)
            if not x:
                raise ValueError("這個時間附近沒有讀數，請確認迴路和時間")
            return x
        fits = lambda x: (old is None or x[1] <= old + 1e-6) and (new is None or new <= x[2] + 1e-6)
        away = lambda x: max(0, x[3] - ts, ts - x[4])                           # 離這一段空檔多遠
        drop = [x for x in near if x[2] < x[1]]
        if kind == "change" and new > old:                                      # 新表的讀數比舊表大：讀數是往上跳
            drop += [x for x in near if x[2] - x[1] >= (new - old) * .5 and fits(x)]
        elif kind == "change":                                                  # 停了很久才換，新表已經走超過舊表的度數
            drop += [x for x in near if x[2] >= x[1] and x[3] < ts <= x[4] and x[4] - x[3] > 2 * B15 and fits(x)]
        if hit in drop:
            return hit
        if drop:
            return min(drop, key=lambda x: (not fits(x), away(x), abs(x[0] - ts)))
        raise ValueError("這個時間前後 6 小時沒有看到讀數歸零，請確認迴路和時間" if kind == "reset" else
                         "這個時間附近還看不到換表：讀數沒有從舊表跳到新表。請等新表開始有資料再登記，或確認時間和讀數")

    def remove(self, i: int) -> None:
        with self.store.lock:
            n = self.store.db.execute("delete from meter_event where id=?", (i,)).rowcount
            self.store.db.commit()
        if not n:
            raise ValueError("找不到這筆登記，可能已經移除")
        self.q.clear()

    # ---------------------------------------------------------------- 給畫面
    def report(self, days: int) -> dict:
        return self.q._cached(("quality", days), 60, lambda: self._report(days))

    def _report(self, days):
        now = int(self.clock())
        t0 = self.q.day0(now) - (days - 1) * DAY
        cs = [c for c in self.site.circuits if c.points]
        d = self._detail([self._pid(c) for c in cs], t0, now)
        down = self.uptime.outages(t0, now) if self.uptime else []
        rows = []
        for c in cs:
            x = d[self._pid(c)]
            gaps = [{"from": a, "to": b, "why": "host" if _overlap(a, b, down) >= .5 * (b - a) else "device"} for a, b in x["gaps"]]
            rows.append({"id": c.id, "name": c.name, "area": c.area, "device": c.device.name, "rate": x["rate"], "missing_s": x["missing_s"], "count": len(gaps), "gaps": gaps[-20:][::-1]})
        rows.sort(key=lambda r: (r["rate"] is None, r["rate"] if r["rate"] is not None else 0, r["name"]))
        good = [r["rate"] for r in rows if r["rate"] is not None]
        return {"now": now, "from": t0, "days": days, "rate": sum(good) / len(good) if good else None, "circuits": rows, "outages": down[::-1],
                "steps": self.steps(t0, now + 1), "events": self.events(), "kinds": KINDS,
                "counters": [{"pid": p, "name": c.name + ("" if p.endswith(":energy_kwh") else f"（{of(p).name}）"), "unit": of(p).unit} for p, c in self.counters.items()]}


def percent(r: float) -> str:
    """沒有滿就不要四捨五入成 100%。"""
    return "100%" if r >= 1 else f"{min(r, .999):.1%}"


def _overlap(a: float, b: float, spans: list[dict]) -> float:
    return sum(max(0, min(b, x["to"]) - max(a, x["from"])) for x in spans)
