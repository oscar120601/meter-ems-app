"""核對主機時間。尖離峰電費和需量都看時間，主機時鐘跑掉就會算錯。

只比對、不改主機時間；校時由作業系統負責。
"""
from __future__ import annotations

import logging
import socket
import struct
import threading
import time
from dataclasses import dataclass

from .notify import _check
from .templates import ConfigError

log = logging.getLogger("meter_ems")
SERVERS = ("time.stdtime.gov.tw", "time.google.com", "pool.ntp.org")     # 第一個是國家時間與頻率標準實驗室
NTP_EPOCH = 2208988800
EVERY_S, RETRY_S = 3600, 600


@dataclass
class ClockConfig:
    enabled: bool = True
    servers: tuple[str, ...] = SERVERS
    warn_s: float = 30


def parse(d) -> ClockConfig:
    if d is None:
        return ClockConfig()
    if d is False:
        return ClockConfig(enabled=False)
    _check(d, {"ntp", "warn_s"}, "clock")
    v = d.get("ntp") or SERVERS
    c = ClockConfig(True, tuple(str(x) for x in ([v] if isinstance(v, str) else v)), float(d.get("warn_s", 30)))
    if c.warn_s < 1:
        raise ConfigError("clock：warn_s 至少 1 秒")
    return c


def offset(server: str, timeout: float = 4, clock=time.time) -> float:
    """主機時間比標準時間快幾秒（慢是負的）。"""
    host, _, port = server.partition(":")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.connect((host, int(port or 123)))
        t0 = clock()
        s.send(b"\x23" + bytes(39) + struct.pack("!II", (int(t0) + NTP_EPOCH) & 0xFFFFFFFF, int(t0 % 1 * 2**32)))
        r = s.recv(512)
        t3 = clock()
    if len(r) < 48 or r[0] & 7 != 4 or not 1 <= r[1] <= 15 or r[0] >> 6 == 3:
        raise OSError("時間伺服器還沒校正好或回應不對")
    if r[24:32] != struct.pack("!II", (int(t0) + NTP_EPOCH) & 0xFFFFFFFF, int(t0 % 1 * 2**32)):
        raise OSError("時間伺服器的回應對不上")
    def when(i):
        a, b = struct.unpack("!II", r[i:i + 8])
        return a + (2**32 if a < 2**31 else 0) - NTP_EPOCH + b / 2**32          # 2036 年會從 0 重新開始
    return ((t0 - when(32)) + (t3 - when(40))) / 2


class HostClock:
    def __init__(self, cfg: ClockConfig | None, ask=offset):
        self.cfg, self.ask = cfg or ClockConfig(), ask
        self.off: float | None = None
        self.checked: float | None = None
        self.server = self.error = ""
        self.stop_flag = threading.Event()
        self.thread: threading.Thread | None = None

    @property
    def bad(self) -> bool:
        return self.off is not None and abs(self.off) >= self.cfg.warn_s

    def check(self) -> None:
        """問到第一個有回應的就好；差很多時要第二台也這麼說才算數。"""
        got = []
        for s in self.cfg.servers:
            try:
                got.append((s, self.ask(s)))
            except (OSError, ValueError):
                continue
            if abs(got[0][1]) < self.cfg.warn_s or len(got) == 2:
                break
        if not got:
            self.error = "連不到時間伺服器"
            return
        s, x = min(got, key=lambda v: abs(v[1]))
        self.server, self.off, self.checked, self.error = s, x, time.time(), ""

    def _loop(self):
        wait = 5.0
        while not self.stop_flag.wait(wait):
            try:
                self.check()
            except Exception:
                log.exception("核對主機時間出錯，稍後再試")
            wait = RETRY_S if self.error or self.bad else EVERY_S

    def start(self):
        if self.cfg.enabled:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="clock")
            self.thread.start()

    def stop(self):
        self.stop_flag.set()

    def status(self) -> dict:
        return {"enabled": self.cfg.enabled, "offset_s": self.off, "checked": self.checked, "server": self.server, "error": self.error, "warn_s": self.cfg.warn_s, "bad": self.bad}
