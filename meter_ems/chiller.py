"""空調效率：用水量和溫差算出冷凍能力，再和用電相比（kW/RT、COP）。

冷凍能力（kW）＝ 水流量（L/s）× 4.186 × 溫差（°C）；1 RT ＝ 3.517 kW。
每 15 分鐘算一格，用電和冷凍能力都齊全的才採用，最後用總量相除，不是把各時段的效率平均。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from .store import B15
from .templates import ConfigError

KW_PER_RT = 3.517
WATER = 4.186               # 水的比熱 kJ/(kg·°C)，1 公升以 1 公斤計；加乙二醇的水要自己改 specific_heat
DAY = 86400
RUN_SHARE = .1              # 主機功率低於期間最高的一成，當成待機
KEYS = {"id", "name", "water", "flow", "supply", "return", "cooling", "power", "aux", "rated_rt", "target_kw_rt", "low_dt_c", "specific_heat"}


@dataclass
class Plant:
    """一套冰水系統（一台或多台主機共用同一組水量、溫度）。"""
    id: str
    name: str
    flow: str                       # 點位代號，例如 CH1:flow_lpm
    supply: str
    back: str
    cooling: str                    # 有熱量計時直接用 cooling_kw，就不需要上面三個
    power: list[str]                # 主機的迴路
    aux: list[str]                  # 水泵、冷卻水塔的迴路
    rated_rt: float | None
    target: float | None            # 目標 kW/RT（只看主機）
    low_dt: float
    heat: float


def parse(d, circuits) -> list[Plant]:
    if d is None:
        return []
    if not isinstance(d, list):
        raise ConfigError("chillers 要寫成清單，每套冰水系統一項")
    by = {c.id: c for c in circuits}
    out = []
    for i, x in enumerate(d, 1):
        w = f"chillers 的第 {i} 項"
        if not isinstance(x, dict):
            raise ConfigError(f"{w} 格式不對")
        if bad := set(x) - KEYS:
            raise ConfigError(f"{w} 不認得「{'、'.join(sorted(map(str, bad)))}」，可以寫的有 {'、'.join(sorted(KEYS))}")
        water = str(x.get("water") or "")
        if water and water not in by:
            raise ConfigError(f"{w}：找不到迴路「{water}」")

        def point(key: str, q: str) -> str:
            p = str(x.get(key) or (f"{water}:{q}" if water and q in by[water].points else ""))
            if p:
                cid, _, got = p.rpartition(":")
                if cid not in by or got not in by[cid].points:
                    raise ConfigError(f"{w} 的 {key}：找不到點位「{p}」，要寫成「迴路代號:量測代號」，例如 CH1:{q}")
                if got != q:
                    raise ConfigError(f"{w} 的 {key} 要用 {q}，現在是 {got}")
            return p

        cooling, flow, sup, back = point("cooling", "cooling_kw"), point("flow", "flow_lpm"), point("supply", "water_supply_c"), point("return", "water_return_c")
        if not cooling and not (flow and sup and back):
            raise ConfigError(f"{w} 要有水流量、出水溫度和回水溫度三個點位（flow、supply、return），或熱量計的 cooling")

        def meters(key: str, default=()) -> list[str]:
            v = x.get(key, list(default))
            v = [str(c) for c in (v if isinstance(v, list) else [v])]
            for c in v:
                if c not in by or "power_kw" not in by[c].points:
                    raise ConfigError(f"{w} 的 {key}：「{c}」不是有功率的迴路")
            return list(dict.fromkeys(v))

        power = meters("power", [water] if water and "power_kw" in by[water].points else [])
        aux = meters("aux")
        if not power:
            raise ConfigError(f"{w} 缺少 power（冰水主機的用電迴路）")
        if both := set(power) & set(aux):
            raise ConfigError(f"{w}：「{'、'.join(sorted(both))}」同時寫在 power 和 aux，會重複計算")
        num = {k: None if x.get(k) is None else float(x[k]) for k in ("rated_rt", "target_kw_rt", "low_dt_c", "specific_heat")}
        if any(v is not None and v <= 0 for v in num.values()):
            raise ConfigError(f"{w}：rated_rt、target_kw_rt、low_dt_c、specific_heat 都要大於 0")
        pid = str(x.get("id") or f"P{i}")
        if any(p.id == pid for p in out):
            raise ConfigError(f"chillers 的 id「{pid}」重複")
        out.append(Plant(pid, str(x.get("name") or pid), flow, sup, back, cooling, power, aux, num["rated_rt"], num["target_kw_rt"], num["low_dt_c"] or 3.0, num["specific_heat"] or WATER))
    return out


@dataclass
class Slot:
    """15 分鐘的平均值。"""
    t: int
    kw: float                       # 主機
    aux: float                      # 附屬設備
    cool: float                     # 冷凍能力 kW
    dt: float | None
    flow: float | None
    supply: float | None

    @property
    def rt(self) -> float:
        return self.cool / KW_PER_RT


class Chillers:
    def __init__(self, q):
        self.q, self.site, self.store = q, q.site, q.store
        self.plants = {p.id: p for p in q.site.chillers}

    def slots(self, p: Plant, t0: int, t1: int) -> list[Slot]:
        kw_ids, aux_ids = [f"{c}:power_kw" for c in p.power], [f"{c}:power_kw" for c in p.aux]
        water = [p.cooling] if p.cooling else []
        water += [x for x in (p.flow, p.supply, p.back) if x]
        s = self.store.series([*kw_ids, *aux_ids, *water], t0, t1, B15, self.q.off)
        need = [s[x] for x in [*kw_ids, *aux_ids, *([p.cooling] if p.cooling else [p.flow, p.supply, p.back])]]
        rate = self._rate(p, t0, t1)
        out = []
        for t in sorted(set.intersection(*(set(x) for x in need))):
            v = lambda k: s[k][t][0] if k and t in s[k] else None
            sup, back, flow = v(p.supply), v(p.back), v(p.flow)
            dt = None if sup is None or back is None else back - sup
            cool = v(p.cooling) if p.cooling else rate.get(t, flow * dt) / 60 * p.heat
            out.append(Slot(t, sum(v(k) for k in kw_ids), sum(v(k) for k in aux_ids), cool, dt, flow, sup))
        return out

    def _rate(self, p: Plant, t0: int, t1: int) -> dict[int, float]:
        """每 15 分鐘的「流量 × 溫差」平均。要先逐次相乘再平均：水泵變頻或剛啟動時，兩個平均值相乘會差很多。"""
        pids = [p.flow, p.supply, p.back]
        from .queries import BUCKETS                # queries 會用到 config，放最前面會互相等待

        need = max((self.q._interval(*x.rsplit(":", 1)) for x in pids if x), default=0)
        step = next((b for b in BUCKETS if b >= need), B15)
        if p.cooling or step >= B15:
            return {}
        f, a, b = (self.store.series(pids, t0, t1, step, self.q.off)[x] for x in pids)
        cells: dict[int, list[float]] = {}
        for t in f.keys() & a.keys() & b.keys():
            cells.setdefault((t + self.q.off) // B15 * B15 - self.q.off, []).append(f[t][0] * (b[t][0] - a[t][0]))
        return {t: sum(v) / len(v) for t, v in cells.items() if len(v) >= .5 * B15 / step}

    def report(self, pid: str, t0: int, t1: int) -> dict:
        return self.q._cached(("chiller", pid, t0, t1 // B15), 120, lambda: self._report(self.plants[pid], t0, t1))

    def _report(self, p: Plant, t0: int, t1: int) -> dict:
        end = min(t1, int(time.time()) // B15 * B15)            # 還沒結束的那一格不算
        ss = self.slots(p, t0, end)
        top = max((s.kw for s in ss), default=0)
        run = [s for s in ss if top > 0 and s.kw >= top * RUN_SHARE and s.kw > 0]
        good = [s for s in run if s.cool > 0]
        out = {"id": p.id, "name": p.name, "from": t0, "to": end, "target": p.target, "rated_rt": p.rated_rt, "low_dt_c": p.low_dt, "has_aux": bool(p.aux),
               "coverage": len(ss) * B15 / max(B15, end - t0), "run_h": len(run) / 4, "warnings": [], "bins": [], "days": [], "series": [], "bucket": B15}
        idle = [s for s in ss if not (top > 0 and s.kw >= top * RUN_SHARE and s.kw > 0)]
        out["idle_kwh"], out["idle_h"] = sum(s.kw + s.aux for s in idle) / 4, len(idle) / 4
        out["total"] = m = _sum(good)
        w = out["warnings"]
        if not ss:
            w.append("這段期間沒有同時收到用電、水流量和溫度，無法計算")
            return out
        if out["coverage"] < .9:
            w.append(f"資料只有 {out['coverage']:.0%}，缺資料的時段沒有算進去")
        if len(run) > len(good):
            w.append(f"有 {(len(run) - len(good)) / 4:g} 小時主機在用電，但算不出冷凍能力（沒有水量，或回水沒有比出水熱）。常見原因是溫度計裝反或水流量讀不到，這些時段沒有算進去")
        if m is None:
            return out
        if not 1.5 <= m["cop"] <= 12:
            w.append(f"算出來的 COP 是 {m['cop']:.1f}，不合理。先查水流量的單位和倍率、兩支溫度計，以及用電迴路是不是這套系統的主機")
        dts = [s for s in good if s.dt is not None]
        low = [s for s in dts if s.dt < p.low_dt]
        out["dt_c"] = sum(s.dt * (s.flow or 1) for s in dts) / sum(s.flow or 1 for s in dts) if dts else None    # 依水量加權
        sup = [s.supply for s in good if s.supply is not None]
        out["supply_c"] = sum(sup) / len(sup) if sup else None
        out["low_dt_h"] = len(low) / 4 if dts else None
        if out["dt_c"] is not None and out["dt_c"] < 2:
            w.append("平均溫差不到 2°C，溫度計差 0.2°C 就會讓冷凍能力差一成以上，效率只能參考")
        out["max_rt"] = max(s.rt for s in good)
        base = p.rated_rt or out["max_rt"]
        out["load"] = m["rth"] / (len(good) / 4) / base
        if p.rated_rt and out["max_rt"] > p.rated_rt * 1.2:
            w.append(f"最高 {out['max_rt']:.0f} RT 超過額定 {p.rated_rt:g} RT 兩成以上，請核對水流量倍率和 rated_rt")
        out["saving_kwh"] = max(0.0, m["kwh"] - p.target * m["rth"]) if p.target else None
        groups: dict[int, list] = {}
        for s in good:
            groups.setdefault(min(9, int(s.rt / base * 10)), []).append(s)
        out["bins"] = [{"lo": k * 10, "hours": len(g) / 4, **_sum(g)} for k, g in sorted(groups.items())]
        days: dict[int, list] = {}
        for s in good:
            days.setdefault(self.q.day0(s.t), []).append(s)
        out["days"] = [{"day": d, "hours": len(g) / 4, **_sum(g)} for d, g in sorted(days.items())]
        # 圖的點數控制在一千點上下
        b = out["bucket"] = next((x for x in (B15, 3600, 4 * 3600) if (end - t0) / x <= 1000), DAY)
        pts: dict[int, list] = {}
        for s in good:
            pts.setdefault((s.t + self.q.off) // b * b - self.q.off, []).append(s)
        out["series"] = [[t, *(lambda x, g=g: (x["kw_rt"], x["rth"] / (len(g) / 4), avg_dt(g)))(_sum(g))] for t, g in sorted(pts.items())]
        return out


def avg_dt(g) -> float | None:
    v = [s.dt for s in g if s.dt is not None]
    return sum(v) / len(v) if v else None


def _sum(g: list[Slot]) -> dict | None:
    """一群 15 分鐘的合計：主機 kWh、附屬 kWh、冷凍噸時和效率。"""
    kwh, aux, cool = sum(s.kw for s in g) / 4, sum(s.aux for s in g) / 4, sum(s.cool for s in g) / 4
    if not g or cool <= 0 or kwh <= 0:
        return None
    rth = cool / KW_PER_RT
    return {"kwh": kwh, "aux_kwh": aux, "rth": rth, "kw_rt": kwh / rth, "system_kw_rt": (kwh + aux) / rth, "cop": cool / kwh}
