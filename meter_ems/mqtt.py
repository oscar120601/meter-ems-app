"""MQTT 收集：訂閱主題，把收到的值依固定週期寫進資料庫。

MQTT 是設備主動送，沒有輪詢塞車問題；要防的是送太快。這裡先在記憶體彙整，
每個短週期每個點位最多寫一筆：一般量測取平均，累積值（電能）取最後一筆。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque

import paho.mqtt.client as paho

from . import templates as T
from .config import Device, Line, secret
from .files import strip_login
from .payload import number, pick
from .quantities import QUANTITIES

log = logging.getLogger("meter_ems")
MAX_PAYLOAD = 256 * 1024


class MqttWorker(threading.Thread):
    jobs: list = []

    def __init__(self, line: Line, devices: list[Device], sink, clock=time.time):
        super().__init__(daemon=True, name=f"line-{line.id}")
        self.line, self.devices, self.sink, self.clock = line, devices, sink, clock
        self.stop_flag = threading.Event()
        self.lock = threading.Lock()
        self.silent_s = float(line.options.get("silent_s", max(300, 3 * line.interval_s)))
        self.estimate = {"round_s": None, "load": None, "suggest_s": None}
        # 主題 → [(設備, 點位 id, 點位)]
        self.routes: dict[str, list[tuple[Device, str, T.PointDef]]] = {}
        for d in devices:
            for c in d.circuits:
                for q, p in c.points.items():
                    for t in {r.topic for r in p.regs}:
                        self.routes.setdefault(t, []).append((d, f"{c.id}:{q}", p))
        self.mem: dict = {}
        self.seen: dict = {}                         # {(主題, 路徑): 什麼時候收到}
        self.buf: dict[str, list[float]] = {}        # {點位: [總和, 幾筆, 最後一筆]}，訊息再多也不佔記憶體
        self.last_ok: dict[str, float] = {}
        self.bad_paths: set = set()
        self.arrivals: deque = deque(maxlen=20000)
        self.received = self.bad = 0
        self.started = clock()
        self.down = "尚未連線"
        self.client = self._make_client()

    def _make_client(self):
        o = self.line.options
        c = paho.Client(paho.CallbackAPIVersion.VERSION2)
        pw = secret(self.line)
        if o.get("username"):
            c.username_pw_set(str(o["username"]), pw)
        if o.get("tls"):
            c.tls_set()
        c.reconnect_delay_set(5, 60)
        c.on_connect, c.on_disconnect, c.on_message, c.on_subscribe = self._on_connect, self._on_disconnect, self._on_message, self._on_subscribe
        return c

    # ---------- 連線 ----------
    def _on_connect(self, c, _u, _f, reason, _p):
        if reason.is_failure:
            self.down = f"伺服器拒絕連線（{reason}）"
            return
        self.down = ""
        topics = sorted(self.routes)
        for i in range(0, len(topics), 100):
            c.subscribe([(t, 0) for t in topics[i:i + 100]])

    def _on_disconnect(self, _c, _u, _f, _reason, _p):
        if not self.stop_flag.is_set():
            self.down = self.down or "和伺服器斷線"
            log.warning("線路 %s：%s，稍後自動重試", self.line.name, self.down)

    def _on_subscribe(self, _c, _u, _mid, reasons, _p):
        n = sum(r.is_failure for r in reasons)
        if n:
            log.warning("線路 %s：伺服器不允許訂閱其中 %d 個主題", self.line.name, n)

    # ---------- 收到資料 ----------
    def _on_message(self, _c, _u, m):
        try:
            if not m.retain:                            # 保留訊息可能是很久以前的值，不能當成現在的讀值
                self.handle(m.topic, m.payload)
        except Exception:                               # 一則壞訊息不能讓收集停掉
            log.exception("處理 MQTT 訊息失敗：%s", m.topic)

    def handle(self, topic: str, payload: bytes) -> None:
        now = self.clock()
        with self.lock:
            self.received += 1
            self.arrivals.append(now)
            if len(payload) > MAX_PAYLOAD:
                self.bad += 1
                return
            data, is_json = None, True
            for d, pid, p in self.routes.get(topic, ()):
                ok = True
                for r in p.regs:
                    if r.topic != topic:
                        continue
                    try:
                        if data is None and is_json:
                            data = json.loads(payload)
                        self.mem[(topic, r.path)] = number(pick(data, r.path) if r.path else data)
                    except (ValueError, TypeError, KeyError, IndexError):
                        if not r.path:                  # 不是 JSON 的純文字，例如 ON
                            try:
                                self.mem[(topic, "")] = number(payload.decode("utf-8", "replace"))
                                self.seen[(topic, "")] = now
                                continue
                            except ValueError:
                                pass
                        self.mem.pop((topic, r.path), None)
                        ok = False
                    self.seen[(topic, r.path)] = now
                if ok and any(now - self.seen.get((r.topic, r.path), now) > self.silent_s for r in p.regs):
                    continue                            # 要加總的另一個主題很久沒來，不能拿舊值來加
                v = T.decode(p, self.mem) if ok else None
                if v is None:
                    if ok and any(r.topic != topic for r in p.regs):
                        continue                        # 要加總的另一個主題還沒到
                    self.bad += 1
                    self.bad_paths.add(pid)
                    continue
                self.bad_paths.discard(pid)
                self.last_ok[d.id] = now
                b = self.buf.setdefault(pid, [0.0, 0, v])
                b[:] = b[0] + v, b[1] + 1, v

    def emit(self) -> None:
        now = self.clock()
        with self.lock:
            buf, self.buf = self.buf, {}
        out = [(pid, v[2] if QUANTITIES[pid.rsplit(":", 1)[1]].counter else v[0] / v[1]) for pid, v in buf.items()]
        if out:
            self.sink(now, out)

    # ---------- 執行 ----------
    def run(self) -> None:
        self.client.connect_async(self.line.host, self.line.port, keepalive=30)
        self.client.on_connect_fail = self._on_fail
        self.client.loop_start()
        while not self.stop_flag.wait(self.line.interval_s):
            try:
                self.emit()
            except Exception:
                log.exception("線路 %s 發生未預期錯誤", self.line.name)
        self.emit()
        self.client.disconnect()
        self.client.loop_stop()

    def _on_fail(self, *_):
        self.down = f"連不到 {strip_login(self.line.host)}:{self.line.port}"

    def stop(self) -> None:
        self.stop_flag.set()

    # ---------- 狀態 ----------
    def status(self) -> dict:
        now = self.clock()
        with self.lock:
            rate = sum(t >= now - 60 for t in self.arrivals)
        return {"id": self.line.id, "name": self.line.name, "protocol": "mqtt", "address": f"{strip_login(self.line.host)}:{self.line.port}",
                "interval_s": self.line.interval_s, "slow_interval_s": None, "devices": len(self.devices), "round_s": None,
                "load_estimate": None, "load_actual": None, "suggest_s": None, "warn": False, "reads": self.received,
                "messages_per_min": rate, "timeouts": None, "skipped": 0, "bad_values": self.bad, "down": self.down}

    def device_status(self) -> list[dict]:
        now = self.clock()
        out = []
        for d in self.devices:
            t = self.last_ok.get(d.id)
            state = "line_down" if self.down else "silent" if now - (t or self.started) > self.silent_s else "ok" if t else "wait"
            bad = [f"{c.id}:{q}" for c in d.circuits for q in c.points if f"{c.id}:{q}" in self.bad_paths]
            out.append({"id": d.id, "name": d.name, "line": self.line.name, "where": d.where, "template": d.template.name,
                        "circuits": len(d.circuits), "state": state, "last_ok": t, "error": self.down, "retry_at": None,
                        "unsupported": len(bad)})
        return out

    def unsupported_points(self) -> set[str]:
        """目前收不到合法值的點位 pid 集合（只讀記憶體）。"""
        with self.lock:
            return set(self.bad_paths)
