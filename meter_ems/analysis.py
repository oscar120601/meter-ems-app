"""查修與節能分析：異常迴路、下班與假日用電、節能前後比較。全部只讀資料庫。"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

from .quantities import ELECTRIC, QUANTITIES
from .queries import Queries
from .store import B15
from .tree import Unit, net

DAY = 86400
MIN_A = 0.5                         # 電流低於這個值，相位和功因不準，不拿來判斷
MIN_KW = 0.1                        # 沒有電流點位時，用功率判斷有沒有負載
RECENT = 12                         # 只看最近有負載的 12 個 15 分鐘，改好線之後很快就會恢復正常
ORDER = {"bad": 0, "warn": 1, "info": 2}
PHASES = (("a", "R"), ("b", "S"), ("c", "T"))


class Analysis:
    def __init__(self, q: Queries, device_status=lambda: []):
        self.q, self.site, self.store, self.device_status = q, q.site, q.store, device_status
        self.tz = timezone(timedelta(hours=self.site.utc_offset_h))
        self.by = q.by

    def day(self, t: float) -> datetime:
        return datetime.fromtimestamp(t, self.tz)

    def is_holiday(self, t: float) -> bool:
        d = self.day(t)
        return d.weekday() >= 5 and d.date().isoformat() not in self.site.workdays or d.date().isoformat() in self.site.holidays

    # ================================================================ 異常迴路
    def issues(self) -> dict:
        return self.q._cached("issues", 60, self._issues)

    def _issues(self, at: float | None = None) -> dict:
        """at：用那個時間點以前一天的資料判讀，拿舊記錄核對時使用。"""
        now = int(at or time.time())
        t1 = now // B15 * B15
        t0 = t1 - DAY
        pids = [p for p in self.site.point_ids()]
        data = self.store.series(pids, t0, t1, B15, self.q.off)
        meter = self.store.energy_buckets([p for p in pids if p.rsplit(":", 1)[1] in ELECTRIC], t0, t1, B15, self.q.off)
        first = self.store.first_seen()
        state = {d["id"]: d for d in self.device_status()}
        out = []
        for c in self.site.circuits:
            s = {q: data[f"{c.id}:{q}"] for q in c.points}
            e = {q: meter.get(f"{c.id}:{q}", {}) for q in c.points if q in ELECTRIC}
            start = max(t0, min((first[p] for p in (f"{c.id}:{q}" for q in c.points) if p in first), default=t1))
            for level, title, detail, hint in self._circuit(c, s, e, start, t1, state.get(c.device.id)):
                out.append({"circuit": c.id, "name": c.name, "area": c.area, "category": c.category, "where": f"{c.device.line.name}，{c.device.where}".rstrip("，"),
                            "level": level, "title": title, "detail": detail, "hint": hint})
        out += self._balance(t0, t1)
        out.sort(key=lambda x: (ORDER[x["level"]], x["title"], x["name"]))
        return {"now": now, "from": t0, "to": t1, "checked": len(self.site.circuits), "issues": out}

    def _circuit(self, c, s, e, start, t1, dev):
        if dev and dev["state"] in ("offline", "line_down", "silent"):
            yield "bad", "讀不到資料", dev["error"] or "太久沒送資料", "先查通訊：電源、網路或 RS-485 線、站號"
            return
        times = sorted(set().union(*s.values())) if s else []
        if not times:
            return
        want = (t1 - max(start, 0)) // B15
        if want >= 8 and len(times) < want * .9:
            yield "warn", "資料有缺漏", f"最近一天應有 {want} 格，少了 {want - len(times)} 格", "偶爾斷線：查線路負載、接頭和終端電阻"
        yield from self._stuck(c, s, times)
        kw = s.get("power_kw")
        if not kw:
            return
        amps = {ph: s[f"current_{ph}"] for ph, _ in PHASES if s.get(f"current_{ph}")}
        cur = lambda t: max((v[t][0] for v in amps.values() if t in v), default=None)
        if not amps and s.get("current_avg"):
            cur = lambda t: s["current_avg"][t][0] if t in s["current_avg"] else None
        on = [t for t in sorted(kw) if (cur(t) >= MIN_A if cur(t) is not None else abs(kw[t][0]) >= MIN_KW)]
        if not on:
            if not c.unused and len(kw) >= 48 and not any(g for g, _, _ in e.get("energy_kwh", {}).values()):
                yield "info", "整天沒有用電", "最近一天沒有負載，度數也沒增加", "設備真的沒開就正常；有開的話查 CT 有沒有接、電流是否低於電表起動電流"
            return
        last = on[-RECENT:]
        yield from self._wiring(c, s, e, kw, amps, last)
        yield from self._meter(c, kw, e, start, t1)

    def _stuck(self, c, s, times):
        """整段時間最高和最低完全相同。電力看好幾個量同時不動，感測器要滿 12 小時才算。"""
        def flat(v, hours):
            k = [t for t in sorted(v) if t >= times[-1] - hours * 3600]
            return len(k) >= hours * 4 * .8 and k[-1] >= times[-1] - B15 and min(v[t][1] for t in k) == max(v[t][2] for t in k) != 0
        elec = [q for q in s if q.startswith(("power_", "current_", "voltage_", "reactive")) and s[q] and s[q][max(s[q])][0]]
        if len(elec) >= 3 and all(flat(s[q], 2) for q in elec):
            yield "bad", "讀值卡住", "電壓、電流、功率兩小時以上完全沒有變動", "電表或閘道器可能一直回舊值，重新送電後再看"
        for q in ("temp_c", "humidity_pct", "airflow_cmh", "air_speed_ms", "flow_lpm", "water_supply_c", "water_return_c", "pressure_kpa",
                  "cw_supply_c", "cw_return_c", "supply_air_c", "return_air_c", "mixed_air_c", "outdoor_air_c", "co2_ppm"):
            if s.get(q) and flat(s[q], 12):
                yield "warn", "讀值卡住", f"{self.name(q)}已經 12 小時完全沒有變動（{s[q][max(s[q])][0]:.1f}）", "查感測器接線或送電，也可能是設定成固定值"

    @staticmethod
    def name(q: str) -> str:
        return QUANTITIES[q].name

    def _wiring(self, c, s, e, kw, amps, last):
        need, negative = max(4, math.ceil(len(last) * .75)), False
        def often(bad):                             # 最近有負載時多半如此，而且最後兩次也是
            hits = [t for t in last if bad(t)]
            return len(last) >= 4 and len(hits) >= need and all(t in hits for t in last[-2:])
        phase = {}                                  # 各相 (功率, 視在功率)；三個點位都有值才算
        for ph, _ in PHASES:
            p, i, v = (s.get(k) or {} for k in (f"power_{ph}_kw", f"current_{ph}", f"voltage_{ph}"))
            phase[ph] = {t: (p[t][0], v[t][0] * i[t][0] / 1000) for t in last if t in p and t in i and t in v and i[t][0] >= MIN_A and v[t][0] > 0}
        def total_pf(t):
            va = sum(x[t][1] for x in phase.values() if t in x)
            m = s.get("pf") or {}
            return abs(kw[t][0]) / va if va else abs(m[t][0]) if t in m else None
        ph_pf = lambda ph, t: abs(phase[ph][t][0]) / phase[ph][t][1]
        if not c.reverse_ok:
            if often(lambda t: kw[t][0] < -.02):
                negative = True
                k = [x for x in map(total_pf, last) if x is not None]
                yield self._negative("總功率", avg(kw[t][0] for t in last), avg(k) if k else None, "CT", "；會發電的迴路請在設定檔寫 reverse_ok: true")
            else:
                for ph, n in PHASES:
                    p, i = s.get(f"power_{ph}_kw") or {}, amps.get(ph, {})
                    if often(lambda t: t in p and p[t][0] < -.02 and i.get(t, (MIN_A,))[0] >= MIN_A):
                        negative = True
                        k = [ph_pf(ph, t) for t in last if t in phase[ph]]
                        yield self._negative(f"{n} 相功率", avg(p[t][0] for t in last if t in p), avg(k) if k else None, f"{n} 相 CT", "；接在兩相之間的單相負載可能屬正常")
                gain = lambda q, ts: sum(e.get(q, {}).get(t, (0,))[0] for t in ts)
                rev, fwd = gain("energy_rev_kwh", last), gain("energy_kwh", last)
                if rev > .2 and rev > .02 * (fwd + rev) and gain("energy_rev_kwh", last[-4:]) > 0:      # 改好後不再增加，就不提醒
                    yield "warn", "反向電能在增加", f"最近有負載的時段增加 {rev:.1f} kWh，正向 {fwd:.1f} kWh", "有一相功率常為負，查 CT 方向與相別"
        each = lambda t: sum(x[t][0] for x in phase.values() if t in x)
        if often(lambda t: each(t) > .03 and abs(kw[t][0]) < .3 * each(t)):
            yield "bad", "總功率和各相對不上", f"各相加起來平均 {avg(each(t) for t in last):.2f} kW，電表的總功率只有 {avg(kw[t][0] for t in last):.2f} kW，度數會少算", "查電表的接線方式設定，例如單相負載的電表設成了三相四線"
        elif not negative:
            yield from self._low_pf(phase, ph_pf, total_pf, last, often)
        if len(amps) == 3:
            peak = lambda t: max(v[t][0] for v in amps.values() if t in v)
            zero = [n for ph, n in PHASES if often(lambda t: t in amps[ph] and amps[ph][t][0] < .02 * peak(t))]
            if len(zero) in (1, 2):
                yield "info", f"{'、'.join(zero)} 相沒有電流", "其他相有負載", "單相負載屬正常；三相負載請查該相 CT 與端子"
            pairs = [("a", "b"), ("a", "c"), ("b", "c")]
            for x, y in pairs:
                if often(lambda t: t in amps[x] and amps[x][t] == amps[y].get(t) and amps[x][t][0] >= MIN_A and amps[x][t][1] != amps[x][t][2]):
                    nx, ny = dict(PHASES)[x], dict(PHASES)[y]
                    yield "warn", f"{nx}、{ny} 相電流完全相同", "每一筆的平均、最高、最低都一樣", "CT 二次側可能串接或端子交叉"
        volts = {n: s[f"voltage_{ph}"] for ph, n in PHASES if s.get(f"voltage_{ph}")}
        if len(volts) == 3:
            for n, v in volts.items():
                if often(lambda t: t in v and v[t][0] < .5 * max(x[t][0] for x in volts.values() if t in x)):
                    yield "bad", f"{n} 相電壓偏低", f"最近平均 {avg(v[t][0] for t in last if t in v):.0f} V", "查該相電壓保險絲與接線；單相接線的電表屬正常"

    @staticmethod
    def _negative(what, kw, pf, ct, more):
        """方向裝反時功因大小不變；功因很低又是負的，多半是電壓和電流不同相，照方向去改會改錯。"""
        name = f"{what}是負的"
        detail = f"最近有負載時平均 {kw:.2f} kW" + (f"，功因約 {pf:.2f}" if pf is not None else "")
        if pf is not None and pf < .5:
            return "warn", name, detail, f"功因低，比較像電壓和電流不同相，先核對{'' if ct == 'CT' else ' '}{ct} 的相別；馬達或電容器輕載時也可能這樣{more}"
        return "bad", name, detail, f"先查{'' if ct == 'CT' else ' '}{ct} 方向，再查電壓相別{more}"

    @staticmethod
    def _low_pf(phase, ph_pf, total_pf, last, often):
        """某一相功因特別低，多半是那一相的電壓和電流配錯。"""
        hint = "可能是電壓和電流不同相，也可能是電容器、空載設備或沒接 CT 的輸入；先確認負載種類，不要直接改線"
        found = []
        for ph, n in PHASES:
            def low(t):
                if t not in phase[ph]:
                    return False
                x, va = ph_pf(ph, t), [phase[o][t][1] for o in phase if t in phase[o]]
                if phase[ph][t][1] < .15 * max(va):         # 比其他相小很多的電流多半是雜訊或殘餘電流
                    return False
                # 三相電流平均的才是三相設備，各相功因才該一樣；照明、插座各相負載本來就不同
                even = len(va) > 1 and min(va) >= .8 * max(va)
                return x < .3 or even and max(ph_pf(o, t) for o in phase if t in phase[o]) - x >= .35
            if often(low):
                found.append((n, avg(ph_pf(ph, t) for t in last if t in phase[ph])))
        if found:
            yield "warn", f"{'、'.join(n for n, _ in found)} 相功因很低", "有電流但功率偏小，最近功因約 " + "、".join(f"{v:.2f}" for _, v in found), hint
        elif often(lambda t: (total_pf(t) if total_pf(t) is not None else 1) < .3):
            yield "warn", "功因很低", f"有電流但功率很小，最近功因約 {avg(x for x in map(total_pf, last) if x is not None):.2f}", hint

    def _meter(self, c, kw, e, start, t1):
        m = e.get("energy_kwh")
        if not m:
            return
        back = sum(r for _, _, r in m.values())
        if back:
            yield "warn", "電表度數倒退", f"最近一天倒退 {back} 次", "電表被歸零、更換或位址讀錯。換表或歸零請到「資料品質」頁登記，前後用電量才接得起來"
        both = [t for t in m if t in kw and t >= start + B15]       # 第一格沒有前一筆可以相減
        est, real = sum(max(0, kw[t][0]) for t in both) / 4, sum(m[t][0] for t in both)
        want = (t1 - start) // B15 - 1
        if len(both) >= max(8, want * .95) and est > 2 and not .8 <= real / est <= 1.25:
            yield "warn", "度數和功率對不上", f"最近一天度數增加 {real:.1f} kWh，用功率推算是 {est:.1f} kWh", "查功率或電能的倍率、資料型別和位址，以及電表的 CT 比"

    def _balance(self, t0, t1):
        mains = [c for c in self.q.total_circuits if c.role == "main"]
        if not mains or not self.q.top:
            return []
        a, b = (sum(self.q.kwh(x, t0, t1).values()) for x in (mains, self.q.top))
        if a < 1 or b <= a * 1.05:
            return []
        return [{"circuit": None, "name": "總表與分路", "area": "", "category": "", "where": "", "level": "warn", "title": "分路加起來比總表多",
                 "detail": f"最近一天分路合計 {b:.0f} kWh，總表 {a:.0f} kWh", "hint": "查 CT 比，或有迴路重複計算（下層迴路要設上層）"}]

    # ================================================================ 下班與假日用電
    def idle(self, days: int, h0: float, h1: float) -> dict:
        return self.q._cached(("idle", days, h0, h1), 300, lambda: self._idle(days, h0, h1))

    def _idle(self, days, h0, h1):
        t1 = self.q.day0(time.time())
        return self.idle_between(t1 - days * DAY, t1, h0, h1)

    def idle_between(self, t0: int, t1: int, h0: float, h1: float) -> dict:
        days = max(1, math.ceil((t1 - t0) / DAY))
        kinds = {}
        for t in range(t0, t1, B15):
            h = ((t + self.q.off) % DAY) / 3600
            kinds[t] = "holiday" if self.is_holiday(t) else "work" if h0 <= h < h1 else "night"
        units = {u.c.id: u for u in self.q.flow.units() or [Unit(c, ()) for c in self.q.total_circuits]}       # 扣掉下層，加起來才不會重複
        rows = []
        for c, s in net([u.piece for u in units.values()], self._kw15([u.c for u in units.values()], t0, t1)).items():
            acc = {"work": [], "night": [], "holiday": [], "deep": []}
            for t, v in s.items():
                acc[kinds[t]].append(v)
                if ((t + self.q.off) % DAY) < 5 * 3600:
                    acc["deep"].append(v)
            if not s:
                continue
            m = {k: avg(v) if v else None for k, v in acc.items()}
            off = sum(acc["night"]) / 4 + sum(acc["holiday"]) / 4
            total = off + sum(acc["work"]) / 4
            idle = avg(acc["night"] + acc["holiday"]) if acc["night"] or acc["holiday"] else None
            x = self.by[c]
            rows.append({"circuit": c, "name": units[c].name, "area": x.area, "category": x.category, "kwh": total, "off_kwh": off,
                         "off_share": off / total if total > 0 else None, "work_kw": m["work"], "night_kw": m["night"], "holiday_kw": m["holiday"], "deep_kw": m["deep"],
                         "ratio": idle / m["work"] if m["work"] and m["work"] > 0 and idle is not None else None, "coverage": len(s) / len(kinds)})
        for r in rows:
            r["flag"] = bool(r["ratio"] is not None and r["ratio"] >= .7 and (r["off_kwh"] / days) >= 2)
        rows.sort(key=lambda r: -r["off_kwh"])
        return {"from": t0, "to": t1, "days": days, "hours": [h0, h1], "holidays": sum(self.is_holiday(t) for t in range(t0, t1, DAY)), "rows": rows,
                "kwh": sum(r["kwh"] for r in rows), "off_kwh": sum(r["off_kwh"] for r in rows)}

    def _kw15(self, circuits, t0, t1) -> dict[str, dict[int, float]]:
        """每 15 分鐘平均功率；沒有功率點位的迴路改用度數增量。"""
        a = [c.id for c in circuits if "power_kw" in c.points]
        b = [c.id for c in circuits if "power_kw" not in c.points and "energy_kwh" in c.points]
        out = {k.rsplit(":", 1)[0]: {t: v[0] for t, v in s.items() if t + B15 <= t1} for k, s in self.store.series([f"{x}:power_kw" for x in a], t0, t1, B15, self.q.off).items()}
        for k, s in self.store.energy_buckets([f"{x}:energy_kwh" for x in b], t0, t1, B15, self.q.off).items():
            out[k.rsplit(":", 1)[0]] = {t: v[0] * 4 for t, v in s.items()}
        return out

    def circuits_of(self, key: str):
        if self.q.is_group(key):
            return [self.by[c] for c in self.q.members(key, None)]
        return [self.by[key]] if key in self.by else []

    def heat(self, key: str, days: int = 14, quantity: str = "", window: tuple[int, int] | None = None) -> dict:
        """每天 24 小時的數值：功率取平均、累積用量算每小時增量、狀態與其他點位取每小時平均。
        多個迴路相加或看功率／累積用量時，缺任何一個 15 分鐘或迴路就留空；累積值斷線恢復那一小時也留空。
        """
        now = time.time()
        off = self.q.off
        if window is None:
            t1 = self.q.day0(now) + DAY
            t0 = t1 - days * DAY
        else:
            t0, t1 = window
        d0, d1 = self.q.day0(t0), self.q.day0(t1 - 1) + DAY
        q0 = (t0 + off + 3599) // 3600 * 3600 - off
        end_h = min(t1, (int(now) + off) // 3600 * 3600 - off)      # 還沒結束的那一小時一律留空
        return self.q._cached(("heat", key, quantity, d0, d1, q0, end_h), 60, lambda: self._heat(key, quantity, d0, d1, q0, end_h))

    def _heat(self, key: str, quantity: str, d0: int, d1: int, q0: int, end_h: int) -> dict:
        off = self.q.off
        q_info = QUANTITIES.get(quantity) if quantity else None
        cells: dict[int, float] = {}
        if q0 < end_h:
            if q_info and not q_info.counter and quantity != "power_kw":
                # 運轉／故障狀態及其他點位（溫度、電壓、功因、流量等）：單一迴路或虛擬點位取每小時平均，不相加
                s = self.store.series([f"{key}:{quantity}"], q0, end_h, 3600, off).get(f"{key}:{quantity}", {})
                cells = {h: v[0] for h, v in s.items() if q0 <= h < end_h}
            else:
                cs = self.circuits_of(key) if self.q.is_group(key) else ([self.by[key]] if key in self.by else [])
                sign = self.q.signs(key) if self.q.is_group(key) else {key: 1}
                if cs:
                    raw_cells: dict[int, float] = {}
                    cnt: dict[int, int] = {}
                    is_cnt = bool(q_info and q_info.counter)
                    if is_cnt:
                        c_fast = [c for c in cs if quantity in c.points and self.q._interval(c.id, quantity) <= B15]
                        c_slow = [c for c in cs if quantity in c.points and self.q._interval(c.id, quantity) > B15]
                        p_src = [c for c in cs if quantity == "energy_kwh" and quantity not in c.points and "power_kw" in c.points]
                        cnt_q = quantity
                    else:
                        p_src = [c for c in cs if "power_kw" in c.points]
                        c_fast = [c for c in cs if "power_kw" not in c.points and "energy_kwh" in c.points and self.q._interval(c.id, "energy_kwh") <= B15]
                        c_slow = [c for c in cs if "power_kw" not in c.points and "energy_kwh" in c.points and self.q._interval(c.id, "energy_kwh") > B15]
                        cnt_q = "energy_kwh"
                    p_real = {f"{c.id}:power_kw": sign[c.id] for c in p_src if c.role != "virtual"}
                    p_virt = [c for c in p_src if c.role == "virtual"]
                    if p_real:
                        for h, (s_val, m) in self.store.hourly_sum15(p_real, q0, end_h, off).items():
                            raw_cells[h] = raw_cells.get(h, 0.0) + s_val / 4
                            cnt[h] = cnt.get(h, 0) + m
                    e_tail_from = q0
                    e_fast_full = c_fast
                    if len(c_fast) > 5 and end_h - q0 > 62 * DAY:
                        e_real = {f"{c.id}:{cnt_q}": sign[c.id] for c in c_fast if c.role != "virtual"}
                        if len(e_real) > 5:
                            got_e, agg_end, fb = self.store.hourly_energy15(e_real, q0, end_h, off)
                            if agg_end > q0:
                                for h, (g_val, m) in got_e.items():
                                    raw_cells[h] = raw_cells.get(h, 0.0) + g_val
                                    cnt[h] = cnt.get(h, 0) + m
                                e_tail_from = agg_end
                                e_fast_full = [c for c in c_fast if f"{c.id}:{cnt_q}" in fb]
                                e_fast_tail = [c for c in c_fast if f"{c.id}:{cnt_q}" not in fb]
                            else:
                                e_fast_tail = []
                        else:
                            e_fast_tail = []
                    else:
                        e_fast_tail = []
                    step = 31 * DAY
                    for a in range(q0, end_h, step):
                        b = min(end_h, a + step)
                        if p_virt:
                            for pid, s in self.store.series([f"{c.id}:power_kw" for c in p_virt], a, b, B15, off).items():
                                cid = pid.rsplit(":", 1)[0]
                                for t, v in s.items():
                                    if t + B15 <= b:
                                        h = (t + off) // 3600 * 3600 - off
                                        raw_cells[h] = raw_cells.get(h, 0.0) + sign[cid] * v[0] / 4
                                        cnt[h] = cnt.get(h, 0) + 1
                        if e_fast_full:
                            for pid, s in self.store.energy_spans([f"{c.id}:{cnt_q}" for c in e_fast_full], a, b).items():
                                cid = pid.rsplit(":", 1)[0]
                                for t, (gain, prev) in s.items():
                                    if t - prev <= B15:             # 跨過斷線累積的那一格不採用，讓恢復那一小時留空
                                        h = (t + off) // 3600 * 3600 - off
                                        raw_cells[h] = raw_cells.get(h, 0.0) + sign[cid] * gain
                                        cnt[h] = cnt.get(h, 0) + 1
                        if e_fast_tail and b > e_tail_from:
                            ta = max(a, e_tail_from)
                            for pid, s in self.store.energy_spans([f"{c.id}:{cnt_q}" for c in e_fast_tail], ta, b).items():
                                cid = pid.rsplit(":", 1)[0]
                                for t, (gain, prev) in s.items():
                                    if t - prev <= B15:
                                        h = (t + off) // 3600 * 3600 - off
                                        raw_cells[h] = raw_cells.get(h, 0.0) + sign[cid] * gain
                                        cnt[h] = cnt.get(h, 0) + 1
                        if c_slow:
                            for pid, s in self.store.energy_spans([f"{c.id}:{cnt_q}" for c in c_slow], a, b, 3600, off).items():
                                cid = pid.rsplit(":", 1)[0]
                                for h, (gain, prev_h) in s.items():
                                    if prev_h == h - 3600:          # 讀取間隔比 15 分鐘長：這一小時和前一小時都有讀到才算
                                        raw_cells[h] = raw_cells.get(h, 0.0) + sign[cid] * gain
                                        cnt[h] = cnt.get(h, 0) + 4
                    need = 4 * len(cs)
                    cells = {h: v for h, v in raw_cells.items() if cnt.get(h, 0) >= need and q0 <= h < end_h}
        return {"days": [{"day": d, "holiday": self.is_holiday(d), "kw": [cells.get(t) for t in range(d, d + DAY, 3600)]}
                         for d in range(d0, d1, DAY)]}

    # ================================================================ 節能前後比較
    def daily(self, key: str, t0: int, t1: int) -> dict[int, float]:
        """每天用電量；任何一個迴路當天資料不到九成，那天就不採用。"""
        cs = self.circuits_of(key)
        total, ok, sign = {}, {}, self.q.signs(key)
        met = [c for c in cs if "energy_kwh" in c.points]
        per = {k: {t: (v[0], v[1]) for t, v in s.items()} for k, s in
               self.store.energy_buckets([f"{c.id}:energy_kwh" for c in met], t0, t1, B15, self.q.off).items()}
        rest = [c for c in cs if "energy_kwh" not in c.points]
        for k, s in self._kw15(rest, t0, t1).items():
            per[k] = {t: (v / 4, 1) for t, v in s.items()}
        # 虛擬點位有來源斷線時，那幾格算不出來，但整天的增量還是對的，所以整天另外算
        whole = self.store.energy_buckets([f"{c.id}:energy_kwh" for c in met if c.role == "virtual"], t0, t1, DAY, self.q.off)
        for k, s in per.items():
            day, cnt = {}, {}
            for t, (g, _) in s.items():
                d = self.q.day0(t)
                day[d], cnt[d] = day.get(d, 0) + g, cnt.get(d, 0) + 1
            if k in whole:
                day = {d: whole[k][d][0] for d in day if d in whole[k]}
            for d, g in day.items():
                if cnt[d] >= 87:
                    total[d], ok[d] = total.get(d, 0) + sign[k.rsplit(":", 1)[0]] * g, ok.get(d, 0) + 1
        return {d: v for d, v in sorted(total.items()) if ok[d] == len(cs) > 0 and d + DAY <= time.time()}

    def compare(self, key: str, before: tuple[int, int], after: tuple[int, int], temp: str = "") -> dict:
        """用改善前的資料建立基準（分上班日與假日，可加室外溫度），推算改善後「沒有改善的話」會用多少。

        做法和 IPMVP 選項 C 相同。誤差取 ASHRAE Guideline 14 簡化公式和迴歸預測誤差兩者較大的，
        信心水準約 95%；後者在改善後的天氣和改善前不同時會變大，簡化公式不會。
        天氣完全超出改善前的範圍時，模擬測試的涵蓋率會降到 84%，所以另外提醒。
        """
        y0, y1 = self.daily(key, *before), self.daily(key, *after)
        temps = {}
        if temp:
            lo, hi = min(before[0], after[0]), max(before[1], after[1])
            s = self.store.series([f"{temp}:temp_c"], lo, hi, B15, self.q.off)[f"{temp}:temp_c"]
            acc: dict[int, list] = {}
            for t, v in s.items():
                acc.setdefault(self.q.day0(t), []).append(v[0])
            temps = {d: avg(v) for d, v in acc.items() if len(v) >= 77}
        rows = lambda y: [(d, v, 1 if self.is_holiday(d) else 0, temps.get(d)) for d, v in y.items() if not temp or d in temps]
        r0, r1 = rows(y0), rows(y1)
        out = {"warnings": [], "before_days": len(r0), "after_days": len(r1), "dropped": len(y0) + len(y1) - len(r0) - len(r1)}
        if len(r0) < 7 or len(r1) < 3:
            return out | {"error": f"資料不夠：改善前有 {len(r0)} 天、改善後有 {len(r1)} 天完整資料，至少要 7 天和 3 天"}
        fit = best_fit(r0, bool(temp))
        if fit is None:
            return out | {"error": "改善前的資料無法建立基準，請把期間拉長"}
        pred = fit["predict"]
        types = {h for _, _, h, _ in r0}
        r1 = [r for r in r1 if r[2] in types]
        if not r1:
            return out | {"error": "改善前後沒有相同類型的日子（上班日或假日）可以比"}
        a, p = sum(r[1] for r in r1), sum(pred(r[2], r[3]) for r in r1)
        if p <= 0:
            return out | {"error": "推算的基準用電不是正數，無法比較"}
        n, m = len(r0), len(r1)
        saved = p - a
        cf = {r[0]: self.site.at(r[0]).carbon_factor for r in r1}         # 每天用所在月份的係數
        same = next(iter(cf.values())) if len(set(cf.values())) == 1 else None
        co2 = saved * same if same is not None else sum((pred(h, t) - v) * cf[d] for d, v, h, t in r1)
        err = max(1.26 * 2 * fit["rmse"] * math.sqrt((1 + 2 / n) * m), fit["error"]([(r[2], r[3]) for r in r1]))       # kWh
        w = out["warnings"]
        if n < 28:
            w.append(f"改善前只有 {n} 天，建議至少 4 週，最好涵蓋不同天氣")
        if err >= abs(saved):
            w.append("差異小於誤差範圍，還不能說有節能或變差")
        if temp:
            t_lo, t_hi = min(r[3] for r in r0), max(r[3] for r in r0)
            k = sum(not t_lo - 1 <= r[3] <= t_hi + 1 for r in r1)
            if k:
                w.append(f"改善後有 {k} 天的氣溫超出改善前的範圍（{t_lo:.0f}～{t_hi:.0f}°C），實際誤差可能比標示的大")
        else:
            w.append("沒有扣除天氣影響；空調類的迴路請選室外溫度點位")
        if fit["cv"] > .25:
            w.append(f"改善前每天用電起伏大（推算誤差 {fit['cv']:.0%}），可能還有其他影響因素")
        return out | {"after_days": m, "actual_kwh": a, "baseline_kwh": p, "saved_kwh": saved, "saved_ratio": saved / p, "error_kwh": err, "co2_kg": co2, "carbon_factor": same,
                      "saved_per_day": saved / m, "model": fit["text"], "cv": fit["cv"], "r2": fit["r2"],
                      "points": [{"day": d, "kwh": v, "base": pred(h, t), "holiday": bool(h), "temp": t, "after": i} for i, part in enumerate((r0, r1)) for d, v, h, t in part]}


def avg(v) -> float:
    v = list(v)
    return sum(v) / len(v) if v else 0.0


def solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    """高斯消去法解聯立方程式。"""
    n = len(b)
    m = [r[:] + [b[i]] for i, r in enumerate(a)]
    for i in range(n):
        k = max(range(i, n), key=lambda r: abs(m[r][i]))
        if abs(m[k][i]) < 1e-9:
            return None
        m[i], m[k] = m[k], m[i]
        for r in range(n):
            if r != i:
                f = m[r][i] / m[i][i]
                m[r] = [x - f * y for x, y in zip(m[r], m[i])]
    return [m[i][n] / m[i][i] for i in range(n)]


def best_fit(rows, use_temp: bool) -> dict | None:
    """用電 = 上班日或假日的基本量 ＋ 每高 1°C 增加的量 × (氣溫 − 起點)。起點用試的，選誤差最小的。"""
    kinds = sorted({h for _, _, h, _ in rows})
    base = lambda h: [1.0 if h == k else 0.0 for k in kinds]
    forms = [None]
    if use_temp and len(rows) >= len(kinds) + 4:
        ts = sorted(r[3] for r in rows)
        # 起點兩邊都要有幾天資料，否則斜率只靠一兩天決定
        forms += [-math.inf] + [x / 2 for x in range(math.ceil(ts[2] * 2), math.floor(ts[-4] * 2) + 1)]
    plain = best = None                             # 不看氣溫的，和目前最好的
    ys = [r[1] for r in rows]
    mean = avg(ys)
    var = sum((y - mean) ** 2 for y in ys)
    for tc in forms:
        x = lambda h, t, tc=tc: base(h) + ([] if tc is None else [t if tc == -math.inf else max(0.0, t - tc)])
        X = [x(h, t) for _, _, h, t in rows]
        k = len(X[0])
        co = solve([[sum(r[i] * r[j] for r in X) for j in range(k)] for i in range(k)], [sum(r[i] * y for r, y in zip(X, ys)) for i in range(k)])
        if co is None or tc is not None and co[-1] <= 0:        # 天氣越熱用越少，不是冷氣的關係，不採用
            continue
        params = k + (tc not in (None, -math.inf))
        if len(rows) <= params:
            continue
        sse = sum((sum(a * b for a, b in zip(co, r)) - y) ** 2 for r, y in zip(X, ys))
        rmse = math.sqrt(sse / (len(rows) - params))
        # 加上氣溫要明顯比較準才採用；各個起點之間直接比誤差
        if best is None or rmse < best["rmse"] and (plain is None or rmse < plain["rmse"] * .98):
            t = "上班日與假日分開平均" if len(kinds) == 2 else "每日平均"
            if tc is not None:
                t = f"氣溫{'' if tc == -math.inf else f'超過 {tc:.1f}°C 後，'}每高 1°C 每天多用 {co[-1]:.1f} kWh" + ("，上班日與假日分開" if len(kinds) == 2 else "")
            best = {"rmse": rmse, "cv": rmse / mean if mean else math.inf, "r2": 1 - sse / var if var else 1.0, "text": t,
                    "error": lambda days, X=X, co=co, x=x, tc=tc, rmse=rmse, dof=len(rows) - params: sum_error(days, X, co, x, tc, rmse, dof),
                    "predict": lambda h, t, co=co, x=x: sum(a * b for a, b in zip(co, x(h, t)))}
            plain = best if tc is None else plain
    return best


def sum_error(days, X, co, x, tc, rmse, dof) -> float:
    """多天推算值加總的誤差（約 95%）：每天的隨機誤差，加上係數和起點溫度本身的不確定。"""
    if tc not in (None, -math.inf):
        # 起點溫度也是推算出來的：對它微分，當成多一個係數
        slope = lambda r: r + [-co[-1] if r[-1] > 0 else 0.0]
    else:
        slope = lambda r: r
    J = [slope(r) for r in X]
    z = [sum(c) for c in zip(*(slope(x(h, t)) for h, t in days))]
    k = len(z)
    w = solve([[sum(r[i] * r[j] for r in J) for j in range(k)] for i in range(k)], z)
    if w is None and len(J[0]) > len(X[0]):         # 起點溫度和其他係數分不開：不算它，只算係數的
        return sum_error(days, X, co, x, None, rmse, dof)
    spread = sum(a * b for a, b in zip(w, z)) if w else len(days) ** 2 / len(X)
    return (1.96 + 2.37 / dof + 2.82 / dof**2 + 2.5 / dof**3) * rmse * math.sqrt(len(days) + max(0.0, spread))
