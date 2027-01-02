"""系統設定的通知與月報寄送（任務單 25-1 第二個 PR）。只用本機的假伺服器。"""
import base64
import json
import logging
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml
from test_alerts import line_api, smtp  # noqa: F401
from test_monthly import DAY, LAST, make  # noqa: F401
from test_monthly_mail import DUE, setup

from meter_ems import config, monthly_mail, notify
from meter_ems.accounts import Accounts, may
from tests.test_site_settings import KEYS, _page
from tests.test_site_settings import SITE as OLD
from tests.test_widgets_layout import WEB, _run_node
from tests.test_wizard import env  # noqa: F401

PW, TOKEN, URL = "pw-Zq7Xk", "tok-Zq7Xk", "https://watch.example/ping-Zq7Xk"
UID = "U" + "a" * 32
SITE = OLD[:OLD.index("alerts:")] + f"""alerts:
  email: {{host: mail.example, port: 465, username: ems, password: {PW}, from: a@example.com, to: [b@example.com]}}
  line: {{token: {TOKEN}, to: [{UID}]}}
  heartbeat: {{url: "{URL}"}}
  rules: [{{point: "a1:power_kw", above: 5}}]
monthly_mail: {{to: [owner@example.com], day: 5, min_complete: 0.9}}
沒看過的: 照留
"""
PLAIN = OLD[:OLD.index("alerts:")]
EMAIL = {"use": True, "host": "mail.example", "port": 465, "security": "ssl", "username": "ems", "from": "a@example.com", "to": ["b@example.com"]}
LINE = {"use": True, "to": [UID]}
BEAT = {"use": True, "every_min": 5}
MONTH = {"use": True, "to": ["owner@example.com"], "day": 5, "hour": 9}
NEW = {"email": EMAIL | {"password": PW}, "line": LINE | {"token": TOKEN}, "heartbeat": BEAT | {"url": URL}, "monthly": MONTH}


@pytest.fixture
def page(env):  # noqa: F811
    def fn(text=SITE, **k):
        c, app, f = env(**k)
        f.write_text(text, encoding="utf-8")
        d = c.post("/api/config/load", json={"code": app.state.wizard.code}).json()
        return c, app, f, {x: d[x] for x in KEYS} | {"code": app.state.wizard.code}, d
    return fn


def save(c, b, **notice):
    return c.post("/api/config/save", json=b | {"notice": notice})


def attempt(c, b, kind, value):
    return c.post("/api/config/test", json={"rev": b["rev"], "code": b["code"], "kind": kind, "value": value})


def read(f) -> dict:
    return yaml.safe_load(f.read_text(encoding="utf-8"))


def why(r) -> str:
    assert r.status_code == 400, r.text
    return r.json()["detail"]


# ---------------------------------------------------------------- 存檔
def test_page_shows_values_but_never_secrets(page):
    c, _, _, _, d = page()
    assert "Zq7Xk" not in json.dumps(d)
    n = d["notice"]
    assert n["email"] == {**EMAIL, "has": True, "env": ""} and n["line"] == {**LINE, "has": True, "env": ""} and n["heartbeat"] == {**BEAT, "has": True, "env": ""}
    assert n["limits"] == {"offline_min": 10, "contract_pct": 95, "disk_free_gb": 2} and n["monthly"] == {**MONTH, "min_complete": .9}
    n = page(PLAIN)[4]["notice"]
    assert [n[k]["use"] for k in ("email", "line", "heartbeat", "monthly")] == [False] * 4 and n["email"]["port"] == 587 and n["email"]["security"] == "starttls"


def test_first_time_setup(page):
    c, app, f, b, _ = page(PLAIN)
    assert save(c, b, **NEW, limits={"offline_min": 15, "contract_pct": 90, "disk_free_gb": 2}).status_code == 200
    s, d = config.load(f), read(f)
    assert [x.id for x in s.alerts.channels] == ["email", "line"] and s.alerts.channels[0].password == PW and s.alerts.channels[1].token == TOKEN and s.alerts.heartbeat.url == URL
    assert s.alerts.offline_s == 900 and s.alerts.contract_ratio == .9 and "disk_free_gb" not in d["alerts"] and (s.monthly_mail.day, s.monthly_mail.hour) == (5, 9)
    old = yaml.safe_load(PLAIN)
    assert {k: v for k, v in d.items() if k not in ("alerts", "monthly_mail")} == old
    assert "Zq7Xk" not in json.dumps(app.state.history.list(), ensure_ascii=False)


def test_only_what_changed_is_touched(page):
    c, _, f, b, _ = page()
    assert "沒有改" in why(save(c, b, email=EMAIL, line=LINE, heartbeat=BEAT, monthly=MONTH, limits={"offline_min": 10, "contract_pct": 95, "disk_free_gb": 2}))
    assert save(c, b, email=EMAIL | {"to": ["b@example.com", "C@example.com", "c@Example.com", " "]}, monthly=MONTH | {"hour": 10}).status_code == 200
    want = yaml.safe_load(SITE)
    want["alerts"]["email"]["to"], want["monthly_mail"]["hour"] = ["b@example.com", "C@example.com"], 10
    assert read(f) == want                          # rules、min_complete、線路密碼和看不懂的欄位都在


def test_switching_off(page):
    c, _, f, b, _ = page()
    assert "月報要用 Email" in why(save(c, b, email={"use": False}))
    assert save(c, b, email={"use": False}, monthly={"use": False}, line={"use": False}, heartbeat={"use": False}).status_code == 200
    d = read(f)
    assert d["alerts"] == {"rules": [{"point": "a1:power_kw", "above": 5}]} and "monthly_mail" not in d and "Zq7Xk" not in f.read_text(encoding="utf-8")
    c, _, f, b, _ = page(PLAIN + "alerts: {line: {token: x, to: [" + UID + "]}}\n")
    assert save(c, b, line={"use": False}).status_code == 200 and "alerts" not in read(f) and config.load(f)


@pytest.mark.parametrize("change", [{"host": "evil.example"}, {"port": 587}, {"security": "none"}, {"username": "other"}])
def test_moving_the_mail_server_needs_the_password_again(page, change):
    c, _, f, b, _ = page()
    assert "重新輸入密碼" in why(save(c, b, email=EMAIL | change)) and "重新輸入密碼" in why(attempt(c, b, "email", EMAIL | change))
    assert f.read_text(encoding="utf-8") == SITE
    assert save(c, b, email=EMAIL | change | {"password": "new one"}).status_code == 200
    m = config.load(f).alerts.channels[0]
    assert m.password == "new one" and all(getattr(m, {"from": "sender"}.get(k, k)) == v for k, v in (EMAIL | change).items() if k != "use")


def test_old_password_never_reaches_a_new_server(page, smtp, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(notify.smtplib, "SMTP", lambda *a, **k: seen.append(a))
    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", lambda *a, **k: seen.append(a))
    c, _, _, b, _ = page()
    attempt(c, b, "email", EMAIL | {"host": "127.0.0.1", "port": smtp.server_address[1]})
    assert seen == []


def test_environment_variables(page, monkeypatch):
    monkeypatch.setenv("EMS_PW", PW)
    monkeypatch.setenv("EMS_TOKEN", TOKEN)
    text = SITE.replace(f"password: {PW}", "password_env: EMS_PW").replace(f"token: {TOKEN}", "token_env: EMS_TOKEN")
    c, _, f, b, d = page(text)
    assert d["notice"]["email"]["env"] == "EMS_PW" and "Zq7Xk" not in json.dumps({k: v for k, v in d["notice"].items() if k != "heartbeat"})
    assert "重新輸入密碼" in why(save(c, b, email=EMAIL | {"host": "other.example"}))
    assert save(c, b, email=EMAIL | {"to": ["z@example.com"]}).status_code == 200 and read(f)["alerts"]["email"]["password_env"] == "EMS_PW"      # 沿用
    b["rev"] = c.post("/api/config/load", json={}).json()["rev"]
    assert save(c, b, email=EMAIL | {"password": "typed"}, line=LINE | {"token": "tok2"}).status_code == 200
    a = read(f)["alerts"]
    assert a["email"]["password"] == "typed" and "password_env" not in a["email"] and a["line"] == {"to": [UID], "token": "tok2"}


def test_server_without_login(page):
    c, _, f, b, _ = page()
    assert save(c, b, email=EMAIL | {"username": "", "port": 25, "security": "none"}).status_code == 200
    e = read(f)["alerts"]["email"]
    assert "password" not in e and e["username"] == "" and config.load(f).alerts.channels[0].sender == "a@example.com"


BAD = [
    ("email", {"host": ""}, "郵件伺服器"), ("email", {"host": "http://x"}, "郵件伺服器"), ("email", {"port": 99999}, "埠號"), ("email", {"port": 25.5}, "埠號"), ("email", {"port": "465"}, "埠號"), ("email", {"port": None}, "埠號"),
    ("email", {"security": "tls"}, "加密方式"), ("email", {"from": "ems"}, "寄件人"), ("email", {"to": ["a@"]}, "「a@」"), ("email", {"to": ["b@c\nBcc: d@e"]}, "告警收件人"), ("email", {"to": []}, "請填告警收件人"), ("email", {"to": "a@b.c"}, "告警收件人"),
    ("email", {"to": [f"a{i}@b.c" for i in range(21)]}, "現在有 21 個"), ("email", {"password": "密-Zq7Xk"}, "密碼只能有"), ("email", {"password": "a\nZq7Xk"}, "密碼只能有"), ("email", {"username": "", "password": "Zq7Xk"}, "沒有填帳號"), ("email", {"username": 5}, "帳號"),
    ("line", {"to": ["王小明"]}, "王小明"), ("line", {"to": ["U123"]}, "33 個字"), ("line", {"token": "Zq7Xk\nabc"}, "token"), ("line", {"token": ["Zq7Xk"]}, "token"),
    ("heartbeat", {"url": "ftp://Zq7Xk"}, "網址"), ("heartbeat", {"url": "http://a/Zq7 Xk"}, "網址"), ("heartbeat", {"url": "http://a:b/Zq7Xk"}, "網址"), ("heartbeat", {"url": "http://u:Zq7Xk@a/"}, "網址"), ("heartbeat", {"url": "http://[Zq7Xk"}, "網址"), ("heartbeat", {"every_min": .5}, "1 到 1440"),
]


@pytest.mark.parametrize("kind, change, word", BAD)
def test_mistakes_are_explained(page, kind, change, word):
    c, _, f, b, _ = page()
    v = {"email": EMAIL | {"password": PW}, "line": LINE, "heartbeat": BEAT}[kind] | change
    for r in (save(c, b, **{kind: v}), attempt(c, b, kind, v)):
        assert word in why(r) and "Zq7Xk" not in r.text and "Zq7 Xk" not in r.text
    assert f.read_text(encoding="utf-8") == SITE


@pytest.mark.parametrize("notice, word", [
    ({"limits": {"offline_min": 0, "contract_pct": 95, "disk_free_gb": 2}}, "設備斷線"), ({"limits": {"offline_min": 10, "contract_pct": 101, "disk_free_gb": 2}}, "50 到 100"), ({"limits": {"offline_min": 10, "contract_pct": 95}}, "硬碟"),
    ({"limits": {"offline_min": True, "contract_pct": 95, "disk_free_gb": 2}}, "設備斷線"), ({"monthly": MONTH | {"day": 29}}, "1 到 28"), ({"monthly": MONTH | {"day": 3.9}}, "整數"), ({"monthly": MONTH | {"hour": 24}}, "0 到 23"), ({"monthly": MONTH | {"to": ["x"]}}, "業主收件人"),
    ({"monthly": {}}, "格式"), ({"email": 5}, "格式"), ({"rules": []}, "rules"),
])
def test_other_mistakes(page, notice, word):
    c, _, f, b, _ = page()
    assert word in why(save(c, b, **notice)) and f.read_text(encoding="utf-8") == SITE


def test_infinity_is_refused(page):
    c, _, f, b, _ = page()
    for x in ("Infinity", "NaN"):
        body = json.dumps(b | {"notice": {"limits": {"offline_min": "?", "contract_pct": 95, "disk_free_gb": 2}}}).replace('"?"', x)
        r = c.post("/api/config/save", content=body, headers={"content-type": "application/json"})
        assert r.status_code in (400, 422) and f.read_text(encoding="utf-8") == SITE


def test_missing_secrets_are_asked_for(page):
    c, _, f, b, _ = page(PLAIN)
    for k, v, word in (("email", EMAIL, "密碼"), ("line", LINE, "token"), ("heartbeat", BEAT, "網址")):
        assert word in why(save(c, b, **{k: v}))
    assert f.read_text(encoding="utf-8") == PLAIN


def test_old_odd_settings_do_not_block_other_changes(page):
    c, _, f, b, d = page(SITE.replace("[b@example.com]", "[b@]").replace("day: 5", "day: 5, hour: 9"))
    assert config.load(f) and d["notice"]["email"]["to"] == ["b@"]
    assert c.post("/api/config/save", json=b | {"report_by": "甲"}).status_code == 200 and read(f)["alerts"]["email"]["to"] == ["b@"]
    b["rev"] = c.post("/api/config/load", json={}).json()["rev"]
    assert "「b@」" in why(save(c, b, email=EMAIL | {"to": ["b@"], "from": "x@example.com"}))


def test_wrong_shape_does_not_echo_secrets(page):
    c, _, _, b, _ = page()
    for path, body in (("save", {"notice": {"email": {"password": "Zq7Xk"}}}), ("save", b | {"notice": "Zq7Xk"}), ("test", {"kind": "email", "value": {"password": "Zq7Xk"}}), ("test", {"rev": "", "kind": "email", "value": "Zq7Xk"})):
        r = c.post(f"/api/config/{path}", json=body)
        assert r.status_code == 422 and "Zq7Xk" not in r.text and r.json()["detail"][0]["loc"]


# ---------------------------------------------------------------- 送一則測試
@pytest.fixture
def watch():
    """假的監看服務。"""
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.got.append(self.path)
            self.send_response(self.server.code)
            self.end_headers()

        def log_message(self, *a):
            pass
    s = HTTPServer(("127.0.0.1", 0), H)
    s.got, s.code = [], 200
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def test_try_email(page, smtp, caplog):  # noqa: F811
    c, _, f, b, _ = page()
    v = EMAIL | {"host": "127.0.0.1", "port": smtp.server_address[1], "security": "none", "password": PW, "to": ["b@example.com", "c@example.com"]}
    with caplog.at_level(logging.DEBUG):
        assert attempt(c, b, "email", v).json() == {"to": ["b@example.com", "c@example.com"], "note": ""}
        assert smtp.mails[0]["To"] == "b@example.com, c@example.com" and "測試通知" in smtp.mails[0]["Subject"] and "owner" not in str(smtp.mails[0])
        smtp.refuse = "c@example.com"
        assert "c@example.com" in attempt(c, b, "email", v).json()["note"]
        smtp.auth_ok = False
        assert "不接受帳號密碼" in why(attempt(c, b, "email", v))
        assert "寄不出去" in why(attempt(c, b, "email", v | {"port": 1}))
    assert "Zq7Xk" not in caplog.text and f.read_text(encoding="utf-8") == SITE


def test_server_that_never_answers(page, monkeypatch):
    monkeypatch.setattr(notify, "TIMEOUT", .3)
    c, _, _, b, _ = page()
    with socket.create_server(("127.0.0.1", 0)) as quiet:                       # 接得上，但什麼都不回
        port = quiet.getsockname()[1]
        assert "寄不出去" in why(attempt(c, b, "email", EMAIL | {"host": "127.0.0.1", "port": port, "security": "none", "password": PW}))
        assert "連不到監看服務" in why(attempt(c, b, "heartbeat", BEAT | {"url": f"http://127.0.0.1:{port}/"}))


def test_try_line(page, line_api):  # noqa: F811
    c, _, _, b, _ = page()
    assert attempt(c, b, "line", LINE).json()["to"] == [UID] and line_api.got[0][0]["Authorization"] == f"Bearer {TOKEN}"      # 沿用存好的 token
    line_api.code = 401
    assert "token 不對" in why(attempt(c, b, "line", LINE))


def test_try_heartbeat(page, watch):
    c, _, _, b, _ = page()
    v = BEAT | {"url": f"http://127.0.0.1:{watch.server_address[1]}/ping-Zq7Xk"}
    assert attempt(c, b, "heartbeat", v).status_code == 200 and watch.got == ["/ping-Zq7Xk"]
    watch.code = 404
    r = attempt(c, b, "heartbeat", v)
    assert "404" in why(r) and "Zq7Xk" not in r.text


def test_others_cannot_reach_this_computer(page, smtp, watch):  # noqa: F811
    c, _, _, b, _ = page(client=("10.0.0.5", 5), host="10.0.0.2")
    for host in ("127.0.0.1", "localhost", "169.254.169.254", "0.0.0.0"):
        assert "電腦自己" in why(attempt(c, b, "email", EMAIL | {"host": host, "port": smtp.server_address[1], "security": "none", "password": "x"}))
        assert "電腦自己" in why(attempt(c, b, "heartbeat", BEAT | {"url": f"http://{host}:{watch.server_address[1]}/"}))
    assert not smtp.mails and not watch.got


def test_one_test_at_a_time_and_only_on_the_same_file(page, monkeypatch):
    c, _, f, b, _ = page()
    inside, go = threading.Event(), threading.Event()
    monkeypatch.setattr(notify.Line, "send", lambda *a: (inside.set(), go.wait(10)))
    with ThreadPoolExecutor(1) as ex:
        first = ex.submit(attempt, c, b, "line", LINE)
        assert inside.wait(10)
        second = attempt(c, b, "line", LINE)
        go.set()
        assert "正在送" in why(second) and first.result().status_code == 200
    f.write_text(SITE + "\n# 別人\n", encoding="utf-8")
    assert "剛被別人改過" in why(attempt(c, b, "line", LINE))
    assert "沒有這種通知" in why(attempt(c, b | {"rev": c.post("/api/config/load", json={}).json()["rev"]}, "monthly", MONTH))


def test_who_may_test(env, tmp_path):  # noqa: F811
    c, app, _ = env(("10.0.0.5", 5), "10.0.0.2")
    body = {"rev": "", "kind": "line", "value": LINE}
    assert c.post("/api/config/test", json=body).json()["detail"] == "請輸入設定碼"
    assert [may(r, "POST", "/api/config/test") for r in ("admin", "engineer", "viewer")] == [True, False, False]
    acc = Accounts(tmp_path)
    for n, r in (("boss", "admin"), ("eng", "engineer"), ("own", "viewer")):
        acc.add(n, "password1", r)
    assert c.post("/api/config/test", json=body | {"code": app.state.wizard.code}).status_code == 401
    for n in ("eng", "own"):
        c.post("/api/login", json={"name": n, "password": "password1"})
        assert c.post("/api/config/test", json=body).status_code == 403
    c, _, _ = env(target=tmp_path / "還沒有" / "site.yaml")
    c.post("/api/login", json={"name": "boss", "password": "password1"})
    assert "接上真的電表" in why(c.post("/api/config/test", json=body))


def test_saving_twice_at_once(page):
    c, _, f, b, _ = page()
    w = c.post("/api/wizard/load", json={}).json()
    w = {k: w[k] for k in ("rev", "site", "lines", "devices")}
    go = threading.Barrier(3)
    jobs = [lambda: save(c, b, limits={"offline_min": 20, "contract_pct": 95, "disk_free_gb": 2}), lambda: save(c, b, heartbeat={"use": False}), lambda: c.post("/api/wizard/save", json=w | {"site": w["site"] | {"name": "新"}})]
    with ThreadPoolExecutor(3) as ex:
        rs = [x.result() for x in [ex.submit(lambda j=j: (go.wait(), j())[1]) for j in jobs]]
    assert sorted(r.status_code for r in rs) == [200, 400, 400]
    s, d = config.load(f), read(f)
    assert [s.alerts.offline_s == 1200, "heartbeat" not in d["alerts"], s.name == "新"].count(True) == 1


# ---------------------------------------------------------------- 錯誤訊息和寄送日
@pytest.mark.parametrize("token", ["Zq7Xk\nabc", "Zq7Xk密", "Zq7Xk\r\nX: y"])
def test_line_errors_do_not_show_the_token(line_api, token):  # noqa: F811
    with pytest.raises(notify.SendError) as e:
        notify.Line({"token": token, "to": [UID]}).send("s", "b", "k")
    assert "token 裡有不能用的字" in str(e.value) and "Zq7Xk" not in str(e.value) and not line_api.got


def test_email_errors_do_not_show_the_password(smtp):  # noqa: F811
    with pytest.raises(notify.SendError) as e:
        notify.Email({"host": "127.0.0.1", "port": smtp.server_address[1], "security": "none", "username": "u", "password": "密", "from": "a@b.c", "to": ["a@b.c"]}).send("s", "b", "k")
    assert "不收的字" in str(e.value) and "密'" not in str(e.value) and "\\u" not in str(e.value)


@pytest.mark.parametrize("url", ["http://127.0.0.1:1/Zq7 Xk", "http://127.0.0.1:x/Zq7Xk"])
def test_bad_heartbeat_address_is_reported(url):
    h = notify.Heartbeat({"url": url})
    h.step(1000.0)
    assert "格式不對" in h.status()["error"] and "Zq7" not in json.dumps(h.status()) and h.next == 1060


def again(m, now, **k):
    """改設定後重新啟動：換設定，重新算從什麼時候開始。"""
    m.clock, m.next = lambda: now, 0
    m.cfg = monthly_mail.parse({"to": ["owner@test.tw"], **k}, m.site.alerts)
    m.since = m._since()
    m.step()
    return m


def begin(make, smtp, **k):  # noqa: F811
    m = make(prep=setup(smtp, **k)).app.state.mail
    with m.store.lock:
        m.store.db.execute("update meta set v='1' where k='monthly_mail_since'")          # 很久以前就啟用
        m.store.db.commit()
    return m


def test_moving_the_day_does_not_mail_the_owner_at_once(make, smtp):  # noqa: F811
    m, t = begin(make, smtp, day=28), DUE + 10 * DAY
    again(m, t, day=28)
    assert not smtp.mails
    again(m, t, day=3)
    assert not smtp.mails and m.status()["next"]["month"] != LAST
    again(m, t, day=28)                             # 改回來，28 號照常寄上個月的
    assert not smtp.mails and m.status()["next"]["month"] == LAST
    again(m, DUE + 25 * DAY + 60, day=28)
    assert len(smtp.mails) == 1


def test_moving_the_hour_counts_too(make, smtp):  # noqa: F811
    m = begin(make, smtp, hour=20)
    again(m, DUE + 3600, hour=9)
    assert not smtp.mails


def test_catching_up_still_works(make, smtp):  # noqa: F811
    """只改收件人、主機當時沒開，或剛從舊版升級，照原本的規則補寄。"""
    m = begin(make, smtp)
    with m.store.lock:
        m.store.db.execute("delete from meta where k='monthly_mail_when'")
        m.store.db.commit()
    again(m, DUE + 5 * DAY)
    assert len(smtp.mails) == 1 and smtp.mails[0]["To"] == "owner@test.tw"


def test_turning_it_off_and_on_starts_over(make, smtp):  # noqa: F811
    m = begin(make, smtp)
    m.active = False
    assert m._since() == 0
    m.active = True
    again(m, DUE + 5 * DAY)
    assert not smtp.mails


# ---------------------------------------------------------------- 畫面
NOTICE = {"email": {**EMAIL, "has": True, "env": ""}, "line": {"use": False, "to": [], "has": False, "env": ""}, "heartbeat": {"use": False, "every_min": 5, "has": False, "env": ""},
          "limits": {"offline_min": 10, "contract_pct": 95, "disk_free_gb": 2}, "monthly": {"use": True, "to": ["owner@example.com"], "day": 3, "hour": 9, "min_complete": .95}}


def _ns(body: str, mail=None, **notice):
    """把第二頁接到第一頁的假網頁上跑。現在是 2027-01-01 00:00。"""
    src = base64.b64encode((WEB / "notice_settings.js").read_bytes()).decode()            # 外面那層是樣板字串，原始碼不能直接放進去
    return _page(f"""
      globalThis.nf = (x) => String(x);
      (0, eval)(${{JSON.stringify(Buffer.from('{src}', 'base64').toString() + ';Object.assign(globalThis, {{nsParts, nsNext, nsClick, nsInput, nsChange, nsTail, nsBody}})')}}); CF.tab = 'notice'; cfDraw();
      const type = (k, f, value) => nsInput({{dataset: {{n: k, f}}, value, type: ['port', 'day', 'offline_min'].includes(f) ? 'number' : 'text', tagName: 'INPUT'}});
      const use = (k, checked) => nsChange({{dataset: {{n: k, f: 'use'}}, type: 'checkbox', checked}}), act = (a, k) => nsClick({{dataset: {{a, k}}}});
      {body}""", {"notice": NOTICE | notice, "mail": mail or {"next": {"month": "2026-12", "at": datetime(2027, 1, 3, 9, tzinfo=timezone.utc).timestamp()}, "last": "2026-12", "sent": False}})


def test_page_changes_and_diff():
    r = _ns("""
      const o = {none: [nsParts(), off(), html().includes('owner@example.com')]};
      type('email', 'to', 'b@example.com;;c@example.com, B@example.com'); o.to = [cfDiff(), nsBody(), off()];
      type('email', 'host', 'new.example'); o.moved = [cfWrong(), nsTail('email').includes('送到別的地方'), off()];
      type('email', 'password', 'pw-Zq7Xk'); o.ok = [cfWrong(), off(), cfDiff().join().includes('Zq7Xk'), cfDiff().at(-1), foot().includes('還沒有測試成功')];
      use('email', false); o.need = cfWrong(); use('monthly', false); o.both = [cfWrong(), cfDiff(), html().includes('告警只會顯示在網頁上')]; click('undo'); o.undone = [nsParts(), off()];
      type('email', 'port', '587'); o.sec = CF.now.notice.email.security; return o;""")
    assert r["none"] == [[], True, True]
    assert r["to"][0] == ["Email 的收件人：從 b@example.com 改成 b@example.com、c@example.com"] and list(r["to"][1]) == ["email"] and r["to"][1]["email"]["to"] == ["b@example.com", "c@example.com"] and "has" not in r["to"][1]["email"] and not r["to"][2]
    assert "重新輸入密碼" in r["moved"][0] and r["moved"][1:] == [True, True] and r["ok"] == ["", False, False, "Email 的密碼換成新的", True]
    assert "月報要用 Email" in r["need"] and r["both"][0] == "" and r["both"][1] == ["停用 Email，設定檔裡的密碼會刪掉", "停用月報寄送"] and r["both"][2] and r["undone"] == [[], True] and r["sec"] == "starttls"


def test_page_says_when_the_next_report_goes_out():
    r = _ns("""const o = {same: nsNext()}; type('monthly', 'day', '5'); o.later = nsNext(); CF.data.mail.sent = true; o.sent = nsNext(); CF.data.mail.sent = false;
      nowS = () => Date.UTC(2027, 0, 13) / 1000; o.past = nsNext(); o.foot = foot().includes('不會自動補寄'); type('monthly', 'day', '40'); o.bad = [nsNext(), cfWrong()]; return o;""")
    assert "寄 2026 年 12 月的月報給 owner@example.com" in r["same"] and r["later"].startswith("下一次：2027/1/5 09:00 寄 2026 年 12 月") and r["sent"].startswith("下一次：2027/2/5 09:00 寄 2027 年 1 月")
    assert r["past"].startswith("下一次：2027/2/5 09:00 寄 2027 年 1 月") and "2026 年 12 月的月報不會自動補寄" in r["past"] and r["foot"] and r["bad"][0] == "" and "1 到 28" in r["bad"][1]


def test_page_asks_before_sending_a_test():
    r = _ns("""
      const o = {sent: []}; globalThis.post = (p, b) => { o.sent.push([p, b.kind, b.value.to]); return {then: (f) => f({to: b.value.to, note: ''})}; };
      act('ns-ask', 'email'); o.ask = nsTail('email'); o.before = o.sent.length; act('ns-no', 'email'); o.no = nsTail('email').includes('確定送出'); act('ns-ask', 'email'); act('ns-go', 'email'); return o;""")
    assert "b@example.com" in r["ask"] and "不會寄給業主" in r["ask"] and r["before"] == 0 and not r["no"] and r["sent"] == [["config/test", "email", ["b@example.com"]]]


def test_page_escapes_and_links():
    r = _ns("""return {html: html(), tabs: (CF.tab = 'days', cfDraw(), html().includes('data-tab="notice"'))};""", email=NOTICE["email"] | {"host": '<b>"x', "env": "<i>"})
    assert '<b>"x' not in r["html"] and "<i>" not in r["html"] and "&#60;b&#62;" in r["html"] and r["tabs"]
    page_ = (WEB / "index.html").read_text(encoding="utf-8")
    assert page_.index("site_settings.js") < page_.index("notice_settings.js")
    for f in ("alerts.js", "monthly.js"):
        assert "toSet(" in (WEB / f).read_text(encoding="utf-8")


@pytest.mark.parametrize("beat, word", [(None, "系統設定"), ({"last_ok": None, "error": "", "every_min": 5}, "還沒成功過"), ({"last_ok": 100, "error": "", "every_min": 5}, "上次 T100"), ({"last_ok": None, "error": "網址的格式不對", "every_min": 5}, "外部監看：網址的格式不對")])
def test_alerts_page_shows_the_heartbeat(beat, word):
    r = {"now": 0, "days": 30, "alerts": [], "channels": [], "demand": None, "backup": None, "heartbeat": beat, "rules": {"offline_min": 10, "contract_ratio": .95, "contract_kw": 0, "disk_free_gb": 2, "custom": 0}}
    out = _run_node(f"""
const PAGES = {{}}, SITE = {{}}, LEVEL = {{}}, nodes = {{}}, $ = (s) => nodes[s] ??= {{}}, esc = String, nf = String, stamp = (t) => 'T' + t, allowed = () => true, api = async () => ({json.dumps(r)});
{(WEB / "alerts.js").read_text(encoding="utf-8").replace("'use strict';", "")}
alertsPage(() => true).then(() => console.log(JSON.stringify(nodes['#view'].innerHTML)));""")
    assert word in out and ("外部監看" in out) == (beat is not None)
