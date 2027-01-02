"""Modbus 收集與防塞車排程。

RS-485 同一時間只能一問一答，所以每條線路只有一個執行緒、一個佇列、一條連線：
  1. 所有讀取排同一隊，畫面只讀資料庫，不會直接問電表。
  2. 相鄰暫存器合併，一台電表通常問一次就讀完。
  3. 功率、電流跟短週期，電能、溫濕度跟長週期。
  4. 啟動前先估線路負載，超過 60% 就提醒並建議週期。
  5. 連續 3 次沒回應的設備改成每 5 分鐘試一次，不拖累同線路其他設備。
  6. 來不及就跳過這一輪並記錄，不會越堆越多。
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from . import templates as T
from .config import Circuit, Device, Line, Site
from .errors import CommError
from .files import strip_login
from .modbus import ModbusTCPClient

log = logging.getLogger("meter_ems")

FAIL_LIMIT = 3
PROBE_S = 300
RECHECK_S = 3600                 # 設備拒絕的點位隔多久再試一次；以前讀得到的，PROBE_S 後就再試
REACT_S = 0.03                   # 電表收到問題到開始回答的時間，估負載用
WARN_LOAD = 0.60
LINE_BACKOFF_S = (5, 10, 20, 40, 60)
LOAD_WINDOW_S = 600
NICE_INTERVALS = (5, 10, 15, 20, 30, 60, 120, 300, 600, 900, 1800)


@dataclass
class Read:
    block: T.Block
    regs: list[T.Reg]

    @property
    def size(self) -> int:
        return self.block.count

    def covers(self, r) -> bool:
        b = self.block
        return b.function == r.function and b.start <= r.address and r.address + r.size <= b.start + b.count


@dataclass
class Job:
    device: Device
    speed: str
    interval: float
    points: list[tuple[str, T.PointDef]]
    reads: list[Read]
    due: float = 0.0
    regs: tuple = ()                 # 原本要讀的全部位置
    good: set = field(default_factory=set)       # 曾經讀到過的
    recheck_at: float = float("inf")

    def __post_init__(self):
        self.regs = tuple(r for rd in self.reads for r in rd.regs)


@dataclass
class Health:
    fails: int = 0
    state: str = "wait"              # wait 尚未讀過／ok／unstable 偶爾沒回應／offline 降頻重試
    probe_at: float = 0.0
    last_ok: float | None = None
    error: str = ""
    unsupported: set = field(default_factory=set)


def make_reads(regs, max_gap: int) -> list[Read]:
    regs = sorted(set(regs), key=lambda r: (r.function, r.address))
    return [Read(b, [r for r in regs if r.function == b.function and b.start <= r.address < b.start + b.count])
            for b in T.plan_blocks(regs, max_gap)]


def make_jobs(line: Line, devices: list[Device], make_reads=make_reads) -> list[Job]:
    jobs = []
    for d in devices:
        pts = [(f"{c.id}:{q}", p) for c in d.circuits for q, p in c.points.items()]
        fast = [x for x in pts if x[1].speed == "fast" or line.slow_interval_s <= line.interval_s]
        slow = [x for x in pts if x not in fast]
        fr = make_reads([r for _, p in fast for r in p.regs], d.template.max_gap)
        # 慢的點位若已落在快的讀取範圍內，順便解碼就好，不必另外再問
        inside = [x for x in slow if all(any(rd.covers(r) for rd in fr) for r in x[1].regs)]
        slow = [x for x in slow if x not in inside]
        if fast:
            jobs.append(Job(d, "fast", line.interval_s, fast + inside, fr))
        if slow:
            jobs.append(Job(d, "slow", line.slow_interval_s, slow,
                            make_reads([r for _, p in slow for r in p.regs], d.template.max_gap)))
    return jobs


# ---------------------------------------------------------------- 負載估算
def read_seconds(line: Line, count: int) -> float:
    """一問一答的時間：請求 8 bytes、回應 5＋2n bytes，每 byte 10 個位元，加上設備反應時間和兩次之間的間隔。"""
    wire = (13 + 2 * count) * 10 / line.baud if line.baud else 0.002
    return wire + REACT_S + line.gap_ms / 1000


def estimate(line: Line, jobs: list[Job]) -> dict:
    cost = {"fast": 0.0, "slow": 0.0}
    for j in jobs:
        cost[j.speed] += sum(read_seconds(line, r.size) for r in j.reads)
    load = cost["fast"] / line.interval_s + cost["slow"] / line.slow_interval_s
    suggest = None
    if load > WARN_LOAD:
        for n in NICE_INTERVALS:
            slow = max(line.slow_interval_s, n)
            if n > line.interval_s and cost["fast"] / n + cost["slow"] / slow <= WARN_LOAD:
                suggest = n
                break
    return {"round_s": cost["fast"] + cost["slow"], "load": load, "suggest_s": suggest}


# ---------------------------------------------------------------- 一條線路
class LineWorker(threading.Thread):
    """輪詢式的線路。預設是 Modbus；其他格式只換掉 make_reads 和 _fetch。"""

    make_reads = staticmethod(make_reads)
    probe_s = PROBE_S
    wrapped = staticmethod(lambda pid, ts, old, new: None)      # 計數器計滿重新起算時呼叫

    @staticmethod
    def make_client(line: Line):
        return ModbusTCPClient(line.host, line.port, line.timeout_s)

    def __init__(self, line: Line, devices: list[Device], sink, client=None, clock=time.time, sleep=None):
        super().__init__(daemon=True, name=f"line-{line.id}")
        self.line, self.devices, self.sink, self.clock = line, devices, sink, clock
        self.client = client or self.make_client(line)
        self.stop_flag = threading.Event()
        self.sleep = sleep or self.stop_flag.wait
        self.jobs = make_jobs(line, devices, self.make_reads)
        self.health = {d.id: Health() for d in devices}
        self.estimate = estimate(line, self.jobs)
        self.busy: deque = deque()
        self.started = self.last_now = clock()
        self.reads = self.timeouts = self.skipped = self.bad = 0
        self.quiet = 0.0                            # 上一次問答結束的時間
        self.down_until = 0.0
        self.down_count = 0
        self.down_error = ""
        self.asks: deque = deque()                  # 設定精靈要臨時讀一次的
        for j in self.jobs:
            j.due = self.started

    # ---------- 排程 ----------
    def _ready_at(self, j: Job) -> float:
        h = self.health[j.device.id]
        if h.state != "offline":
            return j.due
        first = next(x for x in self.jobs if x.device is j.device)
        return h.probe_at if j is first else float("inf")       # 離線設備只用一筆讀取試探

    def next_job(self) -> tuple[Job | None, float]:
        j = min(self.jobs, key=self._ready_at, default=None)
        return (j, self._ready_at(j)) if j else (None, float("inf"))

    def step(self) -> float:
        """做一件到期的工作；沒有到期的就回傳要等幾秒。"""
        now = self.clock()
        if now < self.last_now - 5:                 # 主機時鐘被往回調：重新起算，否則會停到追上為止
            for x in self.jobs:
                x.due = now
            for h in self.health.values():
                h.probe_at = min(h.probe_at, now + self.probe_s)
            self.down_until = now
        self.last_now = now
        if now < self.down_until:
            return self.down_until - now
        j, at = self.next_job()
        if j is None or at > now:
            return max(0.0, at - now)
        self._run(j)
        return 0.0

    def run(self) -> None:
        while not self.stop_flag.is_set():
            self._answer()
            try:
                wait = self.step()
            except Exception:                       # 單次失敗不能讓整條線路停掉
                log.exception("線路 %s 發生未預期錯誤", self.line.name)
                wait = 5.0
            if wait > 0:
                self.sleep(min(wait, 1.0))
        self._drop_asks()
        self.client.close()

    def stop(self) -> None:
        self.stop_flag.set()

    def ask(self, fn, timeout: float):
        """把一件臨時的工作排進這條線路，等它做完。和收集共用同一條連線，不會同時問兩台。"""
        box: dict = {"done": threading.Event()}
        self.asks.append((fn, box))
        if self.stop_flag.is_set():                 # 放進去的同時正在停止，不會有人來做了
            self._drop_asks()
        if not box["done"].wait(timeout):
            box["late"] = True                      # 沒有人在等了，還沒開始就不必做
            raise CommError("這條線路正忙，請稍後再試", "timeout")
        if "error" in box:
            raise box["error"]
        return box["out"]

    def _drop_asks(self) -> None:
        """線路要停了，讓還在排隊的馬上知道，不要等到逾時。"""
        while self.asks:
            try:
                _, box = self.asks.popleft()
            except IndexError:                      # 另一邊剛拿走
                return
            box["error"] = CommError("正在重新啟動或關閉，請稍後再試", "timeout")
            box["done"].set()

    def _answer(self) -> None:
        try:
            fn, box = self.asks.popleft()           # 一次只做一件，中間讓收集先讀
        except IndexError:
            return
        if "late" not in box:
            try:
                box["out"] = fn()
            except Exception as e:
                box["error"] = e
            self.quiet = self.clock()
        box["done"].set()

    # ---------- 執行 ----------
    def _fetch(self, device: Device, rd: Read) -> dict:
        """實際問一次設備，回傳 decode 用的 {位置: 原始值}。"""
        b = rd.block
        return {(b.function, b.start + i): w for i, w in enumerate(self.client.read(device.unit, b.function, b.start, b.count))}

    def _read(self, device: Device, rd: Read) -> dict:
        t0 = self.clock()
        if self.line.baud and 0 <= t0 - self.quiet < self.line.gap_ms / 1000:       # RS-485 上兩次問答之間要留空檔
            self.sleep(self.line.gap_ms / 1000 - (t0 - self.quiet))
            t0 = self.clock()
        try:
            return self._fetch(device, rd)
        finally:
            t1 = self.quiet = self.clock()
            self.reads += 1
            self.busy.append((t1, t1 - t0))
            while self.busy and self.busy[0][0] < t1 - LOAD_WINDOW_S:
                self.busy.popleft()

    def _read_retry(self, device: Device, rd: Read, retry: bool) -> dict:
        try:
            return self._read(device, rd)
        except CommError as e:
            if e.kind == "timeout":
                self.timeouts += 1
            if not retry or e.kind == "exception" and e.code not in (4, 6):
                raise
            self.sleep(0.1)
            try:
                return self._read(device, rd)
            except CommError as e2:
                if e2.kind == "timeout":
                    self.timeouts += 1
                raise

    def _run(self, j: Job) -> None:
        h = self.health[j.device.id]
        if self.clock() >= j.recheck_at:
            self._restore(j, h)
        if not j.reads:                             # 這台設備不支援這一組點位；其他組照常，狀態也由其他組決定
            self._reschedule(j, self.clock())
            return
        mem: dict = {}
        answered = False
        refused: CommError | None = None
        error: CommError | None = None
        queue = list(j.reads)
        while queue:
            rd = queue.pop(0)
            try:
                mem |= self._read_retry(j.device, rd, h.state != "offline" and h.fails == 0 and not self.down_count)
                if rd.regs:
                    answered = True
                    j.good.update(rd.regs)
                else:                               # 設備說這些點位都不存在（BACnet）
                    j.reads.remove(rd)
            except CommError as e:
                if e.refused:
                    refused = e
                    queue = self._split(j, rd, h) + queue
                    continue
                error = e
                break
        now = self.clock()
        if error is not None and error.kind == "connect":
            self._line_down(now, error)             # 是閘道器的問題，不算在設備頭上，工作也不往後排
            return
        self.down_count, self.down_error = 0, ""
        if error is None and not answered and (j.good or not any(x.reads for x in self.jobs if x.device is j.device)):
            # 全部被拒絕：可能是設備剛重開還沒準備好，當成讀取失敗，點位都留著下次再問
            error = refused or CommError("設備說沒有這些點位", "protocol")
            for x in self.jobs:
                if x.device is j.device:
                    self._restore(x, h)
        elif any(r in h.unsupported for r in j.regs) and now < j.recheck_at == float("inf"):
            j.recheck_at = now + (self.probe_s if any(r in j.good for r in h.unsupported) else RECHECK_S)
        if error is None and not answered:
            self._reschedule(j, now)
            return
        if error is not None:
            self._device_failed(j, h, now, error)
        else:
            if h.state == "offline":                # 恢復：其他工作立刻補讀
                for x in self.jobs:
                    if x.device is j.device:
                        x.due = now
            h.fails, h.state, h.last_ok, h.error = 0, "ok", now, ""
            out = []
            for pid, p in j.points:
                v = T.decode(p, mem)
                if v is None:
                    self.bad += not any(r in h.unsupported for r in p.regs)
                else:
                    out.append((pid, v))
            if out:
                self.sink(now, out)
        self._reschedule(j, now)

    def _restore(self, j: Job, h: Health) -> None:
        """把拒絕過的點位放回來再問一次。"""
        h.unsupported -= set(j.regs)
        j.reads, j.recheck_at = self.make_reads(j.regs, j.device.template.max_gap), float("inf")

    def _split(self, j: Job, rd: Read, h: Health) -> list[Read]:
        """設備拒絕這個範圍：對半拆開再問，並記住拆法；拆到剩一個還拒絕就先不問它，隔一段時間再試。"""
        j.reads.remove(rd)
        if len(rd.regs) == 1:
            h.unsupported.add(rd.regs[0])
            return []
        mid = len(rd.regs) // 2
        gap = j.device.template.max_gap
        parts = self.make_reads(rd.regs[:mid], gap) + self.make_reads(rd.regs[mid:], gap)
        j.reads.extend(parts)
        return parts

    def _device_failed(self, j: Job, h: Health, now: float, e: CommError) -> None:
        h.fails += 1
        h.error = str(e)
        if h.state == "offline" or h.fails >= FAIL_LIMIT:
            if h.state != "offline":
                log.warning("%s／%s 連續 %d 次沒回應，改為每 %d 分鐘試一次", self.line.name, j.device.name, h.fails, self.probe_s // 60)
            h.state, h.probe_at = "offline", now + self.probe_s
        else:
            h.state = "unstable"

    def _line_down(self, now: float, e: CommError) -> None:
        wait = LINE_BACKOFF_S[min(self.down_count, len(LINE_BACKOFF_S) - 1)]
        if not self.down_count:
            log.warning("線路 %s：%s，稍後自動重試", self.line.name, e)
        self.down_count += 1
        self.down_until, self.down_error = now + wait, str(e)

    def _reschedule(self, j: Job, now: float) -> None:
        j.due += j.interval
        if j.due <= now:
            missed = int((now - j.due) // j.interval) + 1
            if self.health[j.device.id].state != "offline":
                self.skipped += missed
            j.due += missed * j.interval

    # ---------- 狀態 ----------
    @property
    def address(self) -> str:
        return f"{strip_login(self.line.host)}:{self.line.port}"

    def status(self) -> dict:
        now = self.clock()
        span = max(1.0, min(LOAD_WINDOW_S, now - self.started))
        used = sum(s for t, s in list(self.busy) if t >= now - LOAD_WINDOW_S)
        return {
            "id": self.line.id, "name": self.line.name, "protocol": self.line.protocol,
            "address": self.address, "interval_s": self.line.interval_s,
            "slow_interval_s": self.line.slow_interval_s, "devices": len(self.devices),
            "round_s": round(self.estimate["round_s"], 1), "load_estimate": round(self.estimate["load"], 3),
            "load_actual": round(min(1.0, used / span), 3), "suggest_s": self.estimate["suggest_s"],
            "warn": self.estimate["load"] > WARN_LOAD, "reads": self.reads, "timeouts": self.timeouts,
            "skipped": self.skipped, "bad_values": self.bad, "down": strip_login(self.down_error),
        }

    def device_status(self) -> list[dict]:
        out = []
        for d in self.devices:
            h = self.health[d.id]
            state = "line_down" if self.down_error else h.state
            out.append({"id": d.id, "name": d.name, "line": self.line.name, "where": d.where, "template": d.template.name,
                        "circuits": len(d.circuits), "state": state, "last_ok": h.last_ok,
                        "error": strip_login(self.down_error or h.error),
                        "retry_at": h.probe_at if state == "offline" else None,
                        "unsupported": len(h.unsupported)})
        return out

    def unsupported_points(self) -> set[str]:
        """目前被設備拒絕或找不到的點位 pid 集合（只讀記憶體，不碰設備）。"""
        out: set[str] = set()
        for d in self.devices:
            bad = self.health[d.id].unsupported.copy()
            if not bad:
                continue
            for c in d.circuits:
                for q, p in c.points.items():
                    if any(r in bad for r in p.regs):
                        out.add(f"{c.id}:{q}")
        return out


def worker_class(protocol: str):
    """用到才載入，沒有 BACnet 的案場不必載入 BACnet 函式庫。"""
    if protocol == "bacnet-ip":
        from .bacnet import BacnetWorker
        return BacnetWorker
    if protocol == "mqtt":
        from .mqtt import MqttWorker
        return MqttWorker
    if protocol == "opc-ua":
        from .opcua import OpcUaWorker
        return OpcUaWorker
    if protocol == "rest":
        from .rest import RestWorker
        return RestWorker
    if protocol == "database":
        from .database import DatabaseWorker
        return DatabaseWorker
    if protocol == "snmp":
        from .snmp import SnmpWorker
        return SnmpWorker
    return LineWorker


class Collector:
    """整個案場的收集：一條線路一個執行緒。"""

    def __init__(self, site: Site, sink, wrapped=None):
        self.workers = [worker_class(ln.protocol)(ln, [d for d in site.devices if d.line is ln], sink) for ln in site.lines]
        self.workers = [w for w in self.workers if w.devices]
        for w in self.workers if wrapped else []:
            w.wrapped = wrapped

    def start(self):
        for w in self.workers:
            w.start()

    def stop(self):
        for w in self.workers:
            w.stop()
        for w in self.workers:
            if w.is_alive():
                w.join(timeout=5)
