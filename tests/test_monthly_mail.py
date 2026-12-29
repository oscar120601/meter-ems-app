"""用電月報自動寄出。"""
import io
from datetime import datetime

import pytest
from pypdf import PdfReader
from test_alerts import smtp  # noqa: F401
from test_monthly import DAY, LAST, T0, T1, TZ, make  # noqa: F401

from meter_ems import alerts, monthly_mail
from meter_ems.config import ConfigError

NOW = datetime.fromtimestamp(T0, TZ)
DUE = NOW.replace(day=3, hour=9).timestamp()


def setup(smtp, **k):  # noqa: F811
    def go(site):
        site.alerts = alerts.parse({"email": {"host": "127.0.0.1", "port": smtp.server_address[1], "security": "none", "from": "ems@test.tw", "to": ["me@test.tw"]}}, [])
        site.monthly_mail = monthly_mail.parse({"to": ["owner@test.tw", "boss@test.tw"], **k}, site.alerts)
    return go


def at(m, t, since=0):
    """把時間撥到 t，立刻檢查一次。"""
    m.clock, m.next, m.since = lambda: t, 0, since
    m.step()


def test_sends_once_after_the_due_time(make, smtp):  # noqa: F811
    c = make(prep=setup(smtp))
    m = c.app.state.mail
    at(m, DUE - 60)
    assert not smtp.mails and m.status()["next"] == {"month": LAST, "at": DUE}
    at(m, DUE + 5 * DAY)                                            # 主機停了幾天，恢復後補寄
    at(m, DUE + 6 * DAY)
    assert len(smtp.mails) == 1
    x = smtp.mails[0]
    assert x["To"] == "owner@test.tw, boss@test.tw" and x["Subject"] == f"測試廠 {int(LAST[:4])} 年 {int(LAST[5:])} 月用電月報"
    assert "平均每天用電" in x.get_body().get_content() and "測試公司" in x.get_body().get_content()
    f, = x.iter_attachments()
    assert f.get_filename() == f"測試廠_用電月報_{LAST.replace('-', '')}.pdf" and len(PdfReader(io.BytesIO(f.get_content())).pages) >= 2
    s = c.get("/api/monthly/mail").json()
    assert [(y["month"], y["who"], y["to"]) for y in s["log"]] == [(LAST, "自動寄送", "owner@test.tw、boss@test.tw")] and s["next"]["month"] == f"{NOW:%Y-%m}" and not s["problem"]


def test_enabled_after_the_due_time_waits_for_next_month(make, smtp):  # noqa: F811
    m = make(prep=setup(smtp)).app.state.mail
    at(m, DUE + 2 * DAY, since=DUE + DAY)
    assert not smtp.mails and not m.problem and m.status()["next"]["month"] == f"{NOW:%Y-%m}"


def test_incomplete_month_is_held_and_alerted(make, smtp):  # noqa: F811
    c = make(prep=setup(smtp), skip=lambda k, t: T1 + 5 * DAY <= t < T1 + 15 * DAY)
    m, al = c.app.state.mail, c.app.state.alerts
    at(m, DUE + 60)
    assert not smtp.mails and "資料完整率只有" in m.problem and LAST[5:].lstrip("0") in m.problem
    al.check(DUE + 90)
    assert "host:monthly" in al.open
    m.send(LAST, "boss")                                            # 人確認過，自己寄
    assert len(smtp.mails) == 1 and not m.problem
    at(m, DUE + 2 * DAY)
    assert len(smtp.mails) == 1


def test_failure_is_retried_and_partial_is_not(make, smtp):  # noqa: F811
    c = make(prep=setup(smtp))
    m, al = c.app.state.mail, c.app.state.alerts
    smtp.refuse = "test.tw"
    at(m, DUE + 60)
    assert "寄不出去" in m.problem and not m.log()
    m.clock = lambda: DUE + 120
    m.step()                                                        # 一小時內不重試
    smtp.refuse = "boss@test.tw"
    m.clock = lambda: DUE + 60 + 3600
    m.step()
    assert len(smtp.mails) == 1 and "boss@test.tw" in m.log()[0]["note"] and not m.problem
    assert any(x["title"] == "月報有收件人沒收到" for x in al.status()["alerts"] + [dict(title=t) for t, in al.store.db.execute("select title from alert")])
    at(m, DUE + DAY)
    assert len(smtp.mails) == 1


def test_manual_send_needs_login_and_preview_goes_to_me(make, smtp):  # noqa: F811
    c = make(prep=setup(smtp))
    assert c.post("/api/monthly/mail", json={"month": LAST}).status_code == 400 and not smtp.mails      # 還沒有帳號
    assert c.post("/api/setup", json={"name": "boss", "password": "pass-word-1"}).status_code == 200
    assert c.post("/api/monthly/mail", json={"month": LAST, "only_me": True}).json()["to"] == ["me@test.tw"]
    assert smtp.mails[0]["To"] == "me@test.tw" and smtp.mails[0]["Subject"].startswith("（預覽）") and c.get("/api/monthly/mail").json()["log"] == []
    this = f"{NOW:%Y-%m}"
    assert c.post("/api/monthly/mail", json={"month": this}).status_code == 400
    assert c.post("/api/monthly/mail", json={"month": LAST}).status_code == 200 and len(smtp.mails) == 2
    assert c.get("/api/monthly/mail").json()["log"][0]["who"] == "boss"
    assert c.post("/api/users", json={"name": "owner", "password": "pass-word-2", "role": "viewer"}).status_code == 200
    c.cookies.clear()
    c.post("/api/login", json={"name": "owner", "password": "pass-word-2"})
    assert c.get("/api/monthly/mail").status_code == 403 and c.post("/api/monthly/mail", json={"month": LAST}).status_code == 403


def test_off_by_default_and_demo_never_sends(make, smtp):  # noqa: F811
    assert make().get("/api/monthly/mail").json()["enabled"] is False

    def demo(site):
        setup(smtp)(site)
        site.demo = True
    c = make(prep=demo)
    at(c.app.state.mail, DUE + 60)
    assert not smtp.mails and c.post("/api/monthly/mail", json={"month": LAST}).status_code == 400


@pytest.mark.parametrize("d", [{"to": ["a"]}, {"to": []}, {"to": ["a@b"], "day": 31}, {"to": ["a@b"], "hour": 24}, {"to": ["a@b"], "min_complete": 95}, {"to": ["a@b"], "when": 1}])
def test_bad_settings(d):
    al = alerts.parse({"email": {"host": "x", "from": "a@b", "to": ["a@b"]}}, [])
    with pytest.raises(ConfigError):
        monthly_mail.parse(d, al)
    with pytest.raises(ConfigError, match="alerts 的 email"):
        monthly_mail.parse({"to": ["a@b"]}, alerts.parse(None, []))
