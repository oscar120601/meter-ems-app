"""模擬設備：依案場設定檔產生假的設備和伺服器，沒有現場也能試用與測試。

Modbus 線路一次只處理一個請求，並照鮑率延遲，行為和真的 RS-485 閘道器一樣。
"""
from __future__ import annotations

import functools
import hashlib
import logging
import math
import random
import socketserver
import struct
import threading
import time
from datetime import datetime, timedelta, timezone

from . import templates as T
from .config import Device, Line, Site
from .tariff import OFFDAYS

PROFILE = {"空調": (0.12, 8, 20.5), "照明": (0.08, 7, 21.5), "插座": (0.35, 8.8, 19), "動力": (0.1, 9.5, 18)}


@functools.lru_cache(maxsize=20000)
def _seed(text: str) -> float:
    return int(hashlib.md5(text.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def _bump(h, a, b, s=0.5):
    return 1 / (1 + math.exp(-(h - a) / s)) / (1 + math.exp((h - b) / s))


def busy(ts: float, category: str, off_h: float) -> float:
    """0～1 的用電程度：上班時段高、夜間低、假日更低。"""
    d = datetime.fromtimestamp(ts, timezone(timedelta(hours=off_h)))
    h = d.hour + d.minute / 60 + d.second / 3600
    base, a, b = next((v for k, v in PROFILE.items() if k in category), (0.2, 8, 20))
    week = 0.35 if d.weekday() >= 5 or f"{d:%m-%d}" in OFFDAYS.get(d.year, "").split() else 0.9 + 0.1 * _seed(f"{d:%Y%m%d}")
    return base + (1 - base) * week * _bump(h, a, b)


def outdoor(ts: float, off_h: float) -> float:
    """室外溫度：下午高、清晨低，每天不同。"""
    d = (ts + off_h * 3600) / 86400
    a, b = (_seed(f"day{int(d) + k}") for k in (0, 1))
    return 21 + 9 * (a + (b - a) * (d % 1)) - 3 * math.cos((d % 1 - .1) * 2 * math.pi)


def value(cid: str, category: str, quantity: str, ts: float, off_h: float) -> float:
    return _values(cid, category, ts, off_h)[quantity]


@functools.lru_cache(maxsize=4096)                  # 同一迴路同一時間的所有量一次算好，產生 30 天歷史才不會太久
def _values(cid: str, category: str, ts: float, off_h: float) -> dict[str, float]:
    s = _seed(cid)
    f = busy(ts, category, off_h)
    if "空調" in category:
        f *= 1 + .05 * max(-4, outdoor(ts, off_h) - 24)
    wob = 0.04 * math.sin(ts / 700 + s * 60) + 0.03 * math.sin(ts / 97 + s * 9)
    kw = (0.8 + 14 * s * s) * f * (1 + wob)
    pf = min(0.99, 0.82 + 0.1 * s + 0.05 * f)
    amp = kw * 1000 / (3 * 220 * pf)
    v = 220 + 2 * math.sin(ts / 3000 + s) - 2 * f
    occ = _bump(((ts / 3600 + off_h) % 24), 8, 20.5)
    return {
        "power_kw": kw, "power_a_kw": kw * .34, "power_b_kw": kw * .33, "power_c_kw": kw * .33,
        "reactive_kvar": kw * math.tan(math.acos(pf)), "current_a": amp * 1.02, "current_b": amp, "current_c": amp * .98,
        "current_avg": amp, "voltage_a": v, "voltage_b": v - .8, "voltage_c": v + .6, "voltage_ll": v * 1.732,
        "pf": pf, "freq_hz": 60 + 0.02 * math.sin(ts / 50),
        "energy_rev_kwh": 0.0, "water_rev_m3": 0.0,
        "temp_c": 27.2 - 2.8 * occ + wob * 5, "humidity_pct": 66 - 10 * occ + wob * 20, "dewpoint_c": 16 + wob * 5,
        "valve_pct": 100 * max(0, min(1, occ * (0.55 + 0.3 * s + wob * 2))), "damper_pct": 30 * occ,
        "airflow_cmh": 9000 * occ * (1 + wob), "air_speed_ms": 5.6 * occ * (1 + wob),
        "water_supply_c": 7.2 + wob * 3, "water_return_c": 7.2 + 5 * f, "flow_lpm": 1800 * f, "pressure_kpa": 180 + 20 * wob,
        "speed_hz": 30 + 25 * f, "speed_rpm": 900 + 750 * f, "load_pct": 100 * f,
        "apparent_kva": kw / pf, "demand_max_kw": (0.8 + 14 * s * s) * 1.05, "current_n": amp * .06, "voltage_ab": v * 1.732, "voltage_bc": v * 1.731, "voltage_ca": v * 1.733,
        "thd_v_pct": 2.1 + wob * 5, "thd_i_pct": 9 + 6 * (1 - f) + wob * 20,
        "co2_ppm": 430 + 420 * occ + wob * 300, "pm25_ugm3": 14 + wob * 60, "pm10_ugm3": 25 + wob * 90, "tvoc_ugm3": 120 + 150 * occ + wob * 200,
        "water_level_pct": 72 + wob * 200, "water_level_m": 2.2 + wob * 6, "water_temp_c": 24 + wob * 10, "water_ph": 7.4 + wob, "conductivity_uscm": 310 + wob * 200,
        "chlorine_mgl": .6 + wob, "turbidity_ntu": .4 + wob,
        "cw_supply_c": 29 + wob * 5, "cw_return_c": 29 + 4.5 * f + wob * 5, "delta_t_k": 5 * f, "cooling_kw": 1800 * f * 5 * f / 60 * 4.186, "heating_kw": 40 * f,
        "supply_air_c": 14 + wob * 5, "return_air_c": 25 + wob * 5, "mixed_air_c": 26 + wob * 5, "outdoor_air_c": outdoor(ts, off_h), "setpoint_c": 25.0,
        "static_pressure_kpa": .25 + wob, "diff_pressure_kpa": .12 + wob / 2,
        "gas_flow_m3h": 12 * f, "air_flow_nm3h": 90 * f, "steam_flow_kgh": 300 * f, "oil_flow_lph": 8 * f,
        "run_state": 1.0 if f > .3 else 0.0, "fault_state": 0.0,
    }


# 累積值 → (每小時增加多少看哪一個量, 倍率)
COUNTS = {"energy_kwh": ("power_kw", 1), "energy_kvarh": ("reactive_kvar", 1), "water_m3": ("flow_lpm", .06), "cooling_kwh": ("cooling_kw", 1), "heating_kwh": ("heating_kw", 1),
          "gas_m3": ("gas_flow_m3h", 1), "air_nm3": ("air_flow_nm3h", 1), "steam_kg": ("steam_flow_kgh", 1), "oil_l": ("oil_flow_lph", 1), "run_hours": ("run_state", 1)}


# 試用模式故意放的狀況，讓異常判讀和用電分析有內容可看
CT_REVERSED, NEVER_OFF, IMPROVED, SCALE_WRONG = "B1P", "A3M", "B3H", "A2P"
CHILLER = "CH1"
IMPROVED_DAYS = 10
OLDER_WEEKS = 10
LOSS = 1.04                         # 總表比分路多一點：沒裝電表的迴路和線損


def _chiller(cid: str, category: str, ts: float, off_h: float) -> dict[str, float]:
    """冰水主機：約 20 RT，低負載時效率和溫差都變差。"""
    load = min(1.0, value(cid, category, "power_kw", ts, off_h) / (.8 + 14 * _seed(cid) ** 2) / 1.15)
    if load < .15:                                                                  # 半夜停機，只剩控制盤用電
        return {"power_kw": .15, "flow_lpm": 0.0, "water_supply_c": 14.0, "water_return_c": 14.2}
    kw = 16 * load
    cool = kw / (.72 + .35 * (1 - load) ** 2) * 3.517
    dt = 1.8 + 3.4 * load
    supply = 7.2 + .4 * math.sin(ts / 900)
    return {"power_kw": kw, "flow_lpm": cool / 4.186 / dt * 60, "water_supply_c": supply, "water_return_c": supply + dt}


def demo_value(cid: str, category: str, q: str, ts: float, off_h: float, now: float) -> float:
    if cid == NEVER_OFF and q.startswith(("power", "current", "reactive")):          # 排風機從來沒關
        return value(cid, category, q, ts // 86400 * 86400 + (11 - off_h) * 3600 + ts % 600, off_h)
    v = value(cid, category, q, ts, off_h)
    if cid == CHILLER and q.startswith(("power", "water", "flow")):
        return _chiller(cid, category, ts, off_h).get(q, v)
    if cid == CT_REVERSED and q in ("power_b_kw", "power_kw"):                       # S 相 CT 裝反
        return -v if q == "power_b_kw" else v * .34
    if cid == IMPROVED and ts > now - IMPROVED_DAYS * 86400 and q.startswith(("power", "current", "reactive")):
        return v * .78                                                              # 改善後省 22%
    if q == "temp_c" and category == "環境" and cid == "OUT":
        return outdoor(ts, off_h)
    return v


class SimSite:
    def __init__(self, site: Site, dead: set[str] = frozenset(), time_scale: float = 1.0):
        self.site, self.dead, self.scale = site, set(dead), time_scale
        self.counts: dict[tuple[str, str], tuple[float, float]] = {}
        self.servers = []
        self.requests: dict[str, int] = {}
        self.overlap = 0
        self.born = time.time()
        cs = [c for c in site.circuits if "power_kw" in c.points] if site.demo else []
        self.mains = {c.id: [x for x in cs if x.role == "branch"] for c in cs if c.role == "main"}      # 試用模式的總表＝分路合計
        self.sums: dict = {}

    def value(self, cid: str, category: str, q: str, ts: float) -> float:
        off = self.site.utc_offset_h
        if cid in self.mains and q in ("power_kw", "reactive_kvar"):
            if (cid, q, ts) not in self.sums:
                if len(self.sums) > 5000:
                    self.sums.clear()
                self.sums[cid, q, ts] = LOSS * sum(demo_value(c.id, c.category, q, ts, off, self.born) for c in self.mains[cid])
            return self.sums[cid, q, ts]
        return demo_value(cid, category, q, ts, off, self.born) if self.site.demo else value(cid, category, q, ts, off)

    def count(self, cid: str, category: str, ts: float, q: str = "energy_kwh") -> float:
        """累積值：由上次讀取往前積分。"""
        t0, e = self.counts.get((cid, q), (ts, 1000 + 40000 * _seed(cid + ("e" if q == "energy_kwh" else q))))
        e += self.value(cid, category, COUNTS[q][0], ts) * self._meter(cid, q) * max(0, ts - t0) / 3600
        self.counts[cid, q] = (ts, e)
        return e

    def _meter(self, cid: str, q: str = "energy_kwh") -> float:
        return COUNTS[q][1] * (.2 if self.site.demo and cid == SCALE_WRONG and q == "energy_kwh" else 1)       # 度數的倍率設錯

    def registers(self, d: Device, ts: float) -> dict[tuple[int, int], int]:
        mem: dict[tuple[int, int], int] = {}
        for c in d.circuits:
            for q, p in c.points.items():
                v = p.device(self._value(c, q, ts)) - sum(r.add for r in p.regs)
                for r in p.regs[:-1]:                      # GWh＋kWh 這種分段電能：高位填整數倍
                    hi = math.floor(v / r.scale) * r.scale
                    self._put(mem, r, hi)
                    v -= hi
                self._put(mem, p.regs[-1], v)
        return mem

    def _value(self, c, q: str, ts: float) -> float:
        return self.count(c.id, c.category, ts, q) if q in COUNTS else self.value(c.id, c.category, q, ts)

    def _objects(self, d: Device) -> dict[str, float]:
        ts = time.time()
        return {p.regs[0].object: (p.device(self._value(c, q, ts)) - p.regs[0].add) / p.regs[0].scale for c in d.circuits for q, p in c.points.items()}

    def _oids(self, d: Device) -> dict[str, int]:
        ts = time.time()
        return {p.regs[0].oid: round((p.device(self._value(c, q, ts)) - p.regs[0].add) / p.regs[0].scale) for c in d.circuits for q, p in c.points.items()}

    def _raw(self, devices: list[Device]) -> dict:
        """{點位: 原始值}"""
        ts = time.time()
        return {p.regs[0]: (p.device(self._value(c, q, ts)) - p.regs[0].add) / p.regs[0].scale
                for d in devices if d.id not in self.dead for c in d.circuits for q, p in c.points.items()}

    def _messages(self, devices: list[Device]) -> dict[str, object]:
        """{主題: JSON 內容}；path 用點分隔的就組成巢狀物件。"""
        ts, out = time.time(), {}
        for d in devices:
            if d.id in self.dead:
                continue
            for c in d.circuits:
                for q, p in c.points.items():
                    r = p.regs[0]
                    v = round((p.device(self._value(c, q, ts)) - r.add) / r.scale, 3)
                    if not r.path:
                        out[r.topic] = v
                        continue
                    node = out.setdefault(r.topic, {})
                    *parents, last = r.path.split(".")
                    for k in parents:
                        node = node.setdefault(k, {})
                    node[last] = v
        return out

    @staticmethod
    def _put(mem, r: T.Reg, v: float):
        for i, w in enumerate(T.encode_reg(r, v)):
            mem[(r.function, r.address + i)] = w

    def start(self) -> dict[str, tuple[str, int]]:
        """每條線路開一個本機伺服器，回傳 {線路 id: (host, port)}。"""
        out = {}
        for ln in self.site.lines:
            mine = [d for d in self.site.devices if d.line is ln]
            if ln.protocol == "bacnet-ip":
                from .sim_net import BacnetDevices, free_udp
                live = [d for d in mine if d.id not in self.dead]
                for d in mine:
                    d.address = f"127.0.0.1:{free_udp()}"           # 沒回應的設備：位址上沒有東西
                self.servers.append(BacnetDevices(live, self._objects))
                out[ln.id] = ("127.0.0.1", free_udp())
                continue
            if ln.protocol == "snmp":
                from .sim_net import SnmpAgents, free_udp
                for d in mine:
                    d.address = f"127.0.0.1:{free_udp()}"
                self.servers.append(SnmpAgents([d for d in mine if d.id not in self.dead], self._oids, str(ln.options.get("community", "public"))))
                out[ln.id] = ("", 161)
                continue
            if ln.protocol == "mqtt":
                from .sim_net import MiniBroker
                srv = MiniBroker(lambda mine=mine: self._messages(mine))
                self.servers.append(srv)
                out[ln.id] = srv.server_address
                continue
            if ln.protocol in ("opc-ua", "rest", "database"):
                from . import sim_net
                make = {"opc-ua": sim_net.OpcServer, "rest": sim_net.JsonApi, "database": sim_net.LogTable}[ln.protocol]
                srv = make(ln, lambda mine=mine: self._raw(mine))
                self.servers.append(srv)
                out[ln.id] = srv.address
                continue
            devs = {d.unit: d for d in mine}
            srv = _Server(("127.0.0.1", 0), self._handler(ln, devs, threading.Lock()))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.servers.append(srv)
            out[ln.id] = srv.server_address
        return out

    def stop(self):
        for s in self.servers:
            try:
                s.shutdown()
                s.server_close()
            except Exception:                       # 一個關不好，其他的還是要關
                logging.exception("模擬設備關閉時出錯")
        self.servers.clear()

    def _handler(self, ln: Line, devs: dict[int, Device], lock: threading.Lock):
        sim = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                while True:
                    h = self.rfile.read(7)
                    if len(h) < 7:
                        return
                    tid, _, n, unit = struct.unpack(">HHHB", h)
                    fc, a, cnt = struct.unpack(">BHH", self.rfile.read(n - 1))
                    if not lock.acquire(blocking=False):
                        sim.overlap += 1                    # 同一條線路同時有兩個請求：塞車
                        lock.acquire()
                    try:
                        sim.requests[ln.id] = sim.requests.get(ln.id, 0) + 1
                        d = devs.get(unit)
                        if d is None or d.id in sim.dead:
                            time.sleep(1.0 * sim.scale)
                            body = bytes([fc | 0x80, 11])
                        else:
                            size = (cnt + 7) // 8 if fc < 3 else 2 * cnt
                            wire = (13 + size) * 10 / ln.baud if ln.baud else 0.002
                            time.sleep((wire + random.uniform(.02, .05)) * sim.scale)
                            mem = sim.registers(d, time.time())
                            got = [mem.get((fc, a + i), 0) for i in range(cnt)]
                            body = bytes([fc, size]) + (sum(v << i for i, v in enumerate(got)).to_bytes(size, "little") if fc < 3 else struct.pack(f">{cnt}H", *got))
                    finally:
                        lock.release()
                    try:
                        self.wfile.write(struct.pack(">HHHB", tid, 0, len(body) + 1, unit) + body)
                    except OSError:
                        return
        return H


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def seed_history(site: Site, store, sim: SimSite, days: int = 30, now: float | None = None) -> None:
    """試用模式：先產生過去 30 天的 15 分鐘資料，趨勢圖一打開就有內容。"""
    end = int(now or time.time()) // 900 * 900
    start = end - days * 86400
    rows = []
    fortnight = 14 * 96
    older = OLDER_WEEKS * 7 * 96 if days >= 30 else 0       # 更早的月份只給功率和度數，電費試算才有完整的月份
    for c in site.circuits:
        # 從電表現在的累積值往回推，歷史和即時讀值才接得起來
        back, kws, e = {}, [], 0.0
        for q in [q for q in COUNTS if q in c.points or q == "energy_kwh"]:
            by = COUNTS[q][0]
            vals = [sim.value(c.id, c.category, by, t + 450) if q != "energy_kwh" or by in c.points else 0 for t in range(start, end, 900)]
            n, lasts = sim.count(c.id, c.category, end, q), []
            for k in reversed(vals):
                lasts.append(n)
                n -= k / 4 * sim._meter(c.id, q)
            back[q] = lasts[::-1]
            if q == "energy_kwh":
                kws, e = vals, n
        if older and "power_kw" in c.points:
            i, k = store.ids[f"{c.id}:power_kw"], store.ids.get(f"{c.id}:energy_kwh")
            for n in range(1, older + 1):                   # 重複最早兩週的樣子，星期幾才對得上
                t = start - n * 900
                v = kws[-n % fortnight] * (.92 + .16 * _seed(f"week{t // 604800}"))
                rows.append((i, t, v, v, v, v, 1))
                if k:
                    rows.append((k, t, e, e, e, e, 1))
                    e -= v / 4 * sim._meter(c.id)
        for q in c.points:
            i = store.ids[f"{c.id}:{q}"]
            for n, t in enumerate(range(start, end, 900)):
                v = back[q][n] if q in back else sim.value(c.id, c.category, q, t + 450)
                rows.append((i, t, v, v, v, v, 1))
    with store.lock:
        store.db.executemany("insert or replace into agg15 values(?,?,?,?,?,?,?)", rows)
        store.db.execute("insert or replace into meta values('rolled_to', ?)", (str(end),))
        store.db.commit()


def seed_extras(site: Site, store, now: float | None = None) -> None:
    """試用模式：放幾個虛擬點位和事件，打開就看得到用法。"""
    from .events import Events
    from .quality import Quality
    from .queries import Queries
    from .virtual import Virtuals
    q = Queries(site, store)
    day = q.day0(now or time.time())
    vm, ev = Virtuals(q), Events(q, Quality(q))
    vm.save({"name": "未計量用電", "kind": "meter", "note": "總表減全部分路", "terms": [{"id": c.id, "k": 1 if c.role == "main" else -1} for c in q.total_circuits + q.branches]}, "試用")
    vm.save({"name": "空調箱合計", "kind": "meter", "terms": [{"id": c.id, "k": 1} for c in q.branches if "空調箱" in c.name]}, "試用")
    vm.save({"name": "冰水溫差", "kind": "value", "quantity": "calc", "note": "回水減出水，單位 °C", "terms": [{"id": CHILLER, "quantity": "water_return_c", "k": 1}, {"id": CHILLER, "quantity": "water_supply_c", "k": -1}]}, "試用")
    ev.save(None, day - IMPROVED_DAYS * 86400 + 9 * 3600, None, "saving", "B 棟 3F 空調箱加裝變頻器", "預估省 20%", IMPROVED, "試用")
    ev.save(None, day - 4 * 86400 + 13 * 3600, day - 4 * 86400 + 15 * 3600, "service", "冰水主機清洗冷凝器", "", CHILLER, "試用")
    ev.save(None, day - 86400 + 10 * 3600, None, "operation", "新增夜班產線", "", "", "試用")
