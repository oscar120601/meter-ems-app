"""記錄 EMS 自己什麼時候在執行。停電或當機後重新啟動時，才說得出停了多久。"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("meter_ems")
BEAT_S = 30
SHORT_S = 300                       # 停不到 5 分鐘（更新版本、重新啟動）不通知
CRASHES, WITHIN_S = 3, 3600


class Uptime:
    def __init__(self, store, clock=time.time):
        self.store, self.clock = store, clock
        self.t0: int | None = None
        self.stop_flag = threading.Event()
        self.thread: threading.Thread | None = None

    def begin(self) -> list[tuple]:
        """記下這次啟動。回傳要通知的事：[(key, 程度, 標題, 說明, 起, 迄)]"""
        now, out = int(self.clock()), []
        with self.store.lock:
            db = self.store.db
            last = db.execute("select t0, t1, clean from uptime where t0<=? order by t0 desc limit 1", (now,)).fetchone()     # 時鐘曾經超前留下的未來紀錄不算
            crashes = db.execute("select count(*) from uptime where clean=0 and t1>? and t1<=?", (now - WITHIN_S, now)).fetchone()[0]
            db.execute("insert or replace into uptime values(?,?,0)", (now, now))
            db.commit()
        self.t0 = now
        if last and now - last[1] >= SHORT_S:
            why = "上次是正常關閉" if last[2] else "上次沒有正常關閉，可能是停電、當機或視窗被關掉"
            out.append((f"host:down:{last[1]}", "bad", "EMS 曾經停止收集", f"停了約 {span(now - last[1])}，{why}。這段時間沒有資料，現在已經恢復", last[1], now))
        if crashes >= CRASHES:
            out.append((f"host:crash:{now // WITHIN_S}", "bad", "EMS 一直重新啟動", f"一小時內不正常結束 {crashes} 次，請查看紀錄檔或執行視窗的錯誤訊息", now, now))
        return out

    def beat(self, clean: bool = False) -> None:
        now = int(self.clock())
        with self.store.lock:
            if self.t0 is not None and now < self.t0:            # 啟動之後時鐘才往回調：這次執行改從現在記起
                self.store.db.execute("update or replace uptime set t0=? where t0=?", (now, self.t0))
                self.t0 = now
            self.store.db.execute("update uptime set t1=max(t0, ?), clean=? where t0=?", (now, int(clean), self.t0))
            self.store.db.commit()

    def outages(self, t0: float, t1: float) -> list[dict]:
        c = self.store.reader()
        try:
            rows = c.execute("select t0, t1, clean from uptime where t1>=? and t0<=? order by t0", (t0 - 1100 * 86400, self.clock())).fetchall()
        finally:
            c.close()
        return [{"from": a[1], "to": b[0], "clean": bool(a[2])} for a, b in zip(rows, rows[1:]) if b[0] - a[1] >= 60 and b[0] > t0 and a[1] < t1]

    def _loop(self):
        while not self.stop_flag.wait(BEAT_S):
            try:
                self.beat()
            except Exception:
                log.exception("執行紀錄寫不進去，稍後再試")

    def start(self):
        self.thread = threading.Thread(target=self._loop, daemon=True, name="uptime")
        self.thread.start()

    def stop(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(timeout=5)
        if self.t0 is not None:
            self.beat(clean=True)


def span(s: float) -> str:
    return f"{max(1, round(s / 60))} 分鐘" if s < 5400 else f"{s / 3600:.1f} 小時" if s < 172800 else f"{s / 86400:.1f} 天"
