"""每個月自動把上個月的用電月報寄給業主。資料不完整就先不寄，改用告警請人確認。"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime

from .notify import Email, PartlySent, SendError, _check, _to
from .templates import ConfigError

log = logging.getLogger("meter_ems")
CHECK_S = 60
AGAIN_S = 3600                      # 沒寄成，多久再試一次


@dataclass
class MailConfig:
    to: list[str]
    day: int = 3
    hour: int = 9
    min_complete: float = .95


def parse(d, alerts) -> MailConfig | None:
    if not d:
        return None
    w = "monthly_mail"
    _check(d, {"to", "day", "hour", "min_complete"}, w)
    m = MailConfig(_to(d, w), int(d.get("day", 3)), int(d.get("hour", 9)), float(d.get("min_complete", .95)))
    if any("@" not in x for x in m.to):
        raise ConfigError(f"{w} 的 to 要是完整的電子郵件地址")
    if not 1 <= m.day <= 28 or not 0 <= m.hour <= 23 or not 0 <= m.min_complete <= 1:
        raise ConfigError(f"{w}：day 要在 1 到 28，hour 要在 0 到 23，min_complete 要在 0 到 1 之間")
    if not any(isinstance(c, Email) for c in alerts.channels):
        raise ConfigError(f"{w} 用 alerts 的 email 寄信，請先設定 alerts 的 email")
    return m


class MonthlyMail:
    def __init__(self, site, store, monthly, pdf, record=lambda *a: None, clock=time.time):
        """pdf(月報內容) 回傳 (檔名, 內容)；record 用來記一則告警。"""
        self.site, self.store, self.monthly, self.pdf, self.record, self.clock = site, store, monthly, pdf, record, clock
        self.cfg: MailConfig | None = site.monthly_mail
        self.email = next((c for c in site.alerts.channels if isinstance(c, Email)), None) if site.alerts else None
        self.problem, self.next = "", 0.0           # problem 會變成告警
        self.lock, self.stop_flag, self.thread = threading.Lock(), threading.Event(), None
        self.active = self.cfg is not None and not site.demo
        self.since = self._since()

    def _since(self) -> int:
        """從什麼時候開始啟用。啟用前就過了寄送日的月份不自動補寄，免得業主突然收到。"""
        with self.store.lock:
            db = self.store.db
            if not self.active:
                db.execute("delete from meta where k in ('monthly_mail_since', 'monthly_mail_when')")
            else:
                # 改了寄送日或時間就重新算起，不然改早一點，重新啟動後會馬上寄給業主。舊版沒有記，第一次只記下來
                when = f"{self.cfg.day} {self.cfg.hour}"
                was = db.execute("select v from meta where k='monthly_mail_when'").fetchone()
                if was and was[0] != when:
                    db.execute("delete from meta where k='monthly_mail_since'")
                db.execute("insert or replace into meta(k, v) values('monthly_mail_when', ?)", (when,))
                db.execute("insert or ignore into meta(k, v) values('monthly_mail_since', ?)", (str(int(self.clock())),))
            r = db.execute("select v from meta where k='monthly_mail_since'").fetchone()
            db.commit()
        return int(r[0]) if r else 0

    def _clock_back(self, now: float) -> None:
        """啟用時主機時鐘超前，之後才調回來。不修正的話，到那個未來的時間之前都不會寄。"""
        with self.store.lock:
            self.store.db.execute("insert or replace into meta(k, v) values('monthly_mail_since', ?)", (str(int(now)),))
            self.store.db.commit()
        self.since = int(now)
        d = datetime.fromtimestamp(now, self.monthly.tz)
        last = self.monthly._shift(f"{d:%Y-%m}", -1)
        if self._due(d.year, d.month).timestamp() < now and not self.sent(last):
            self.record(f"host:mail-clock:{last}", "warn", "月報沒有自動寄出", f"主機時間曾經超前，現在已經正常。{int(last[:4])} 年 {int(last[5:])} 月的月報已過寄送時間，請到「用電月報」頁確認後自己寄；下個月起會照常自動寄", now, now)

    # ---------------------------------------------------------------- 什麼時候寄
    def _due(self, y: int, m: int) -> datetime:
        return datetime(y, m, self.cfg.day, self.cfg.hour, tzinfo=self.monthly.tz)

    def upcoming(self, now: float) -> tuple[str, float]:
        """下一次自動寄送：(月份, 時間)。已經到期還沒寄的也算。"""
        d = datetime.fromtimestamp(now, self.monthly.tz)
        due = self._due(d.year, d.month)
        last = self.monthly._shift(f"{d:%Y-%m}", -1)
        if due.timestamp() >= self.since and not self.sent(last):
            return last, due.timestamp()
        y, m = map(int, self.monthly._shift(f"{d:%Y-%m}", 1).split("-"))
        return f"{d:%Y-%m}", self._due(y, m).timestamp()

    def last_month(self, now: float) -> str:
        return self.monthly._shift(f"{datetime.fromtimestamp(now, self.monthly.tz):%Y-%m}", -1)

    def sent(self, month: str) -> bool:
        return any(x["month"] == month for x in self.log())

    def log(self) -> list[dict]:
        c = self.store.reader()
        try:
            return [dict(zip(("month", "made", "who", "to", "note"), r)) for r in c.execute("select month, made, who, recipients, note from report_mail order by made desc, id desc limit 50")]
        finally:
            c.close()

    def doubts(self, r: dict) -> list[str]:
        """不適合直接寄給業主的原因。"""
        rate, out = r["quality"]["rate"], []
        if not r["whole"]:
            out.append("不是從月初開始收集資料")
        if r["missing"]:
            out.append(f"{'、'.join(r['missing'][:3])}沒有資料")
        if rate is None or rate < self.cfg.min_complete:
            out.append(f"資料完整率{'算不出來' if rate is None else f'只有 {int(rate * 1000) / 10:g}%'}")
        return out

    # ---------------------------------------------------------------- 寄
    def step(self) -> None:
        now = self.clock()
        if not self.active or now < self.next and self.next - now <= AGAIN_S:
            return
        if self.since > now + 60:
            self._clock_back(now)
        month, due = self.upcoming(now)
        if now < due:
            self.problem = ""
            return
        name = f"{int(month[:4])} 年 {int(month[5:])} 月"
        self.next = now + AGAIN_S
        r = self.monthly.report(month)
        bad = self.doubts(r) if r else ["沒有資料"]
        if bad:
            self.problem = f"{name}的月報先沒有寄給業主，因為{'，'.join(bad)}。確認內容後，請到「用電月報」頁按「寄給業主」"
            return
        try:
            self.send(month, "自動寄送", auto=True)
        except SendError as e:
            self.problem = f"{name}的月報寄不出去：{e}。每小時會再試一次"

    def send(self, month: str, who: str, only_me: bool = False, auto: bool = False) -> dict:
        """only_me 只寄給收告警的人，先看看樣子，不算寄過。"""
        if self.site.demo:
            raise SendError("試用模式不會寄信")
        if self.cfg is None:
            raise SendError("設定檔還沒有寫 monthly_mail")
        with self.lock:                             # 自動和手動同時發生時不要寄兩次
            if auto and self.sent(month):
                return {"to": [], "note": ""}
            r = self.monthly.report(month)
            if r is None:
                raise SendError("這個月沒有資料")
            if not r["done"] and not only_me:
                raise SendError("這個月還沒結束，不能寄給業主")
            to, note = self.email.to if only_me else self.cfg.to, ""
            y, m = int(month[:4]), int(month[5:])
            lines = [f"{self.site.name} {y} 年 {m} 月的用電月報，請見附件 PDF。", "", "本月重點", *(f"• {x['text']}" for x in r["points"])]
            if r["note"]["text"]:
                lines += ["", "說明與建議", r["note"]["text"]]
            if self.site.report_by:
                lines += ["", self.site.report_by]
            try:
                self.email.deliver(f"{'（預覽）' if only_me else ''}{self.site.name} {y} 年 {m} 月用電月報", "\n".join(lines), to, [self.pdf(r)])
            except PartlySent as e:
                note = str(e)
            if not only_me:
                now = int(self.clock())
                with self.store.lock:
                    self.store.db.execute("insert into report_mail(month, made, who, recipients, note) values(?,?,?,?,?)", (month, now, who, "、".join(to), note))
                    self.store.db.commit()
                self.problem, self.next = "", 0.0
                log.info("%s 的月報已寄給 %d 個收件人", month, len(to))
                if note:
                    self.record(f"mail:{month}:{now}", "warn", "月報有收件人沒收到", f"{y} 年 {m} 月的月報，{note}", now, now)
        return {"to": to, "note": note}

    def status(self) -> dict:
        now = self.clock()
        out = {"enabled": self.cfg is not None, "demo": self.site.demo, "log": self.log(), "problem": self.problem}
        if self.cfg:
            month, due = self.upcoming(now)
            out |= {"to": self.cfg.to, "me": self.email.to, "day": self.cfg.day, "hour": self.cfg.hour, "min_complete": self.cfg.min_complete, "next": {"month": month, "at": due}}
        return out

    def _loop(self):
        while not self.stop_flag.wait(CHECK_S):
            try:
                self.step()
            except Exception:
                self.problem = "產生或寄送月報時出錯，請看執行畫面的錯誤訊息。每小時會再試一次"
                log.exception("自動寄送月報出錯，稍後再試")

    def start(self):
        if self.active:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="monthly-mail")
            self.thread.start()

    def stop(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(timeout=5)
