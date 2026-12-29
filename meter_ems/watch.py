"""看著收集程式：當掉或卡住就自動重新啟動。

收集在子程序裡執行，這裡只負責啟動、每 30 秒問一次是否正常。兩邊用標準輸入相連：
這邊結束，子程序就會自己收尾離開，不會留下沒人管的程式。
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("meter_ems")
WAITS = (5, 15, 60, 300)            # 一直起不來時，隔久一點再試
CHECK_S, MISSES = 30, 6             # 連續 3 分鐘沒回應才算卡住
STEADY_S = 3600
AGAIN = 77                          # 收集程式用這個代碼結束，表示設定改好了，請馬上重新啟動
START_S = 300                       # 啟動這麼久還沒開始回應，就當成卡住
END_S = 60                          # 要比收集程式收尾的時間長


def ask(port: int, timeout: float = 10) -> bool | None:
    """True 正常、False 有回應但不正常、None 沒有回應或不是電表 EMS。"""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return False if json.load(e).get("app") == "meter-ems" else None
        except (ValueError, OSError, AttributeError):
            return None
    except (OSError, ValueError):
        return None
    return bool(d.get("ok")) if isinstance(d, dict) and d.get("app") == "meter-ems" else None


class Watcher:
    def __init__(self, cmd: list[str], port: int, check_s: float = CHECK_S, waits=WAITS, misses: int = MISSES, start_s: float = START_S):
        self.cmd, self.port, self.check_s, self.waits, self.misses = cmd, port, check_s, waits, misses
        self.start_s = start_s
        self.stopping = threading.Event()
        self.child: subprocess.Popen | None = None
        self.restarts = 0

    def run(self) -> int:
        for s in (signal.SIGTERM, *([signal.SIGHUP] if hasattr(signal, "SIGHUP") else [])):
            signal.signal(s, lambda *_: self.stopping.set())
        ever, tries, first = False, 0, True
        while True:
            began = time.monotonic()
            env = os.environ | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}
            self.child = subprocess.Popen(self.cmd if first else [x for x in self.cmd if x != "--open"], stdin=subprocess.PIPE, env=env)
            first = False
            code, healthy = self._watch()
            ever |= healthy
            if self.stopping.is_set() or code == 0:
                return 0
            if code == AGAIN:
                tries = 0
                continue
            if not ever:                            # 從來沒成功過，多半是設定寫錯，把錯誤留在畫面上
                return code or 1
            tries = 0 if time.monotonic() - began > STEADY_S else tries + 1
            wait = self.waits[min(tries, len(self.waits)) - 1] if tries else self.waits[0]
            self.restarts += 1
            log.error("收集程式不正常結束（代碼 %s），%s 秒後自動重新啟動", code, wait)
            if self._sleep(wait):
                return 0

    def _sleep(self, s: float) -> bool:
        try:
            return self.stopping.wait(s)
        except KeyboardInterrupt:
            self.stopping.set()
            return True

    def _watch(self) -> tuple[int | None, bool]:
        healthy, miss, began, at = False, 0, time.monotonic(), time.monotonic() + self.check_s
        while True:
            code = self.child.poll()
            if code is not None:
                return code, healthy
            if self._sleep(min(1, self.check_s)):
                self._end()
                return 0, healthy
            if not healthy:                         # 剛啟動時每秒問一次，才分得出「起不來」和「起來後當掉」
                healthy = bool(ask(self.port, 1))
                if not healthy and time.monotonic() - began > self.start_s:
                    log.error("收集程式啟動後一直沒有回應，重新啟動")
                    self._end()
                    return self.child.returncode or 1, True          # 不是設定寫錯，要繼續重試
                continue
            if time.monotonic() < at:
                continue
            at = time.monotonic() + self.check_s
            if ask(self.port):
                miss = 0
                continue
            miss += 1
            if miss >= self.misses:
                log.error("收集程式沒有回應，重新啟動")
                self._end()
                return self.child.returncode or 1, True

    def _end(self) -> None:
        """關掉子程序的標準輸入，讓它把資料寫完再離開；太久還沒結束才強制關閉。"""
        try:
            self.child.stdin.close()
        except OSError:
            pass
        try:
            self.child.wait(END_S)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            self.child.kill()
            self.child.wait()


def follow_parent(stop) -> None:
    """子程序用：看著它的程式一結束，就呼叫 stop 正常離開。"""
    def wait():
        try:
            fd = sys.stdin.fileno()                 # 不用 sys.stdin.buffer：它的鎖會讓程式結束時當掉
            while os.read(fd, 1024):
                pass
        except (OSError, ValueError, AttributeError):
            pass
        stop()
    threading.Thread(target=wait, daemon=True, name="parent").start()
