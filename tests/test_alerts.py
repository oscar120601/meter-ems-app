"""告警與備份：假的設備狀態、郵件伺服器和 LINE 伺服器。"""
import json
import shutil
import socketserver
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meter_ems import __main__ as cli
from meter_ems import alerts, backup, config, notify
from meter_ems.queries import Queries
from meter_ems.server import create_app
from meter_ems.store import Store

TZ = timezone(timedelta(hours=8))
UID = "U" + "a" * 32


class Channel:
    id, name, to = "email", "Email", ["x@y"]

    def __init__(self):
        self.sent, self.fail = [], None

    def send(self, subject, body, key):
        if self.fail:
            raise self.fail
        self.sent.append((subject, body))


class Worker:
    def __init__(self, line, devices):
        self.line, self.devices, self.state = line, devices, {}

    def device_status(self):
        return [{"id": d.id, "name": d.name, "line": self.line.name, "where": "站號 1", "error": "沒有回應", "state": self.state.get(d.id, "ok"), "last_ok": None} for d in self.devices]


class Env:
    def __init__(self, tmp_path, monkeypatch, n=2, site=None, cfg=None, t0=datetime(2026, 12, 22, 14, 0, tzinfo=TZ)):
        self.now = t0.timestamp()
        monkeypatch.setattr(time, "time", lambda: self.now)
        monkeypatch.setattr(alerts.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(100e9, 50e9, 50e9))      # 不看跑測試這台電腦真的剩多少
        self.site = config.parse({"site": {"name": "測試廠", "contract_kw": 100, **(site or {})}, "lines": [{"id": "L", "name": "線路一", "protocol": "mqtt", "host": "x"}], "alerts": cfg,
                                  "devices": [{"id": f"d{i}", "line": "L", "name": f"電表{i}", "topic": f"d{i}", "points": {"power_kw": {"path": "p"}}} for i in range(n)]})
        self.ch = Channel()
        self.site.alerts.channels = [self.ch]
        self.st = Store(tmp_path / "site.db")
        self.st.register(self.site.point_ids())
        self.w = Worker(self.site.lines[0], self.site.devices)
        self.col = type("C", (), {"workers": [self.w]})()
        self.new()

    def new(self):
        self.al = alerts.Alerts(self.site, self.st, Queries(self.site, self.st), self.col, clock=lambda: self.now)

    def run(self, minutes, kw=None):
        """每 30 秒檢查一次；kw 是每個迴路的功率。"""
        for _ in range(int(minutes * 2)):
            self.now += 30
            if kw is not None:
                self.st.sink(self.now, [(p, kw) for p in self.site.point_ids()])
                self.st.flush()
            self.al.step()

    @property
    def titles(self):
        return [s for s, _ in self.ch.sent]


@pytest.fixture
def env(tmp_path, monkeypatch):
    return lambda **k: Env(tmp_path, monkeypatch, **k)


def test_offline_notifies_once_and_on_recovery(env):
    e = env()
    e.w.state["d0"] = "offline"
    e.run(9)
    assert e.ch.sent == []
    e.run(30)
    assert e.titles == ["[能源管理系統] 測試廠：設備斷線"] and "電表0" in e.ch.sent[0][1] and "沒有回應" in e.ch.sent[0][1] and "12/22 14:00 起" in e.ch.sent[0][1]
    e.new()                                         # 程式重開不重複通知；還沒讀到之前也不算恢復
    e.w.state["d0"] = "wait"
    e.run(20)
    assert len(e.ch.sent) == 1 and len(e.al.open) == 1
    e.w.state["d0"] = "ok"
    e.run(4)
    assert len(e.ch.sent) == 1
    e.run(3)
    assert e.titles[1:] == ["[能源管理系統] 測試廠：1 則恢復"] and "已恢復：設備斷線" in e.ch.sent[1][1] and not e.al.open


def test_short_or_flapping_problem_stays_quiet(env):
    e = env()
    for _ in range(5):
        e.w.state["d0"] = "offline"
        e.run(8)
        e.w.state["d0"] = "ok"
        e.run(2)
    assert e.ch.sent == []


def test_whole_line_down_is_one_alert(env):
    e = env(n=30)
    e.w.state = {f"d{i}": "line_down" for i in range(30)}
    e.run(15)
    assert e.titles == ["[能源管理系統] 測試廠：線路連不上"] and "30 台設備" in e.ch.sent[0][1]
    # 線路恢復但其中一台還是沒回應：線路算恢復，那台另外通知
    e.w.state = {"d3": "offline"}
    e.run(15)
    assert [k for k in e.al.open] == ["device:d3"] and len(e.ch.sent) == 3


def test_many_devices_in_one_message(env):
    e = env(n=30)
    e.w.state = {f"d{i}": "offline" for i in range(25)}
    e.run(12)
    assert e.titles == ["[能源管理系統] 測試廠：25 則告警"] and "還有 5 則" in e.ch.sent[0][1]


def test_failed_send_is_retried_and_merged(env):
    e = env()
    e.ch.fail = notify.SendError("連不到")
    e.w.state["d0"] = "offline"
    e.run(12)
    assert e.al.status()["channels"][0]["error"] == "連不到"
    e.w.state["d0"] = "ok"
    e.run(10)
    e.new()
    e.ch.fail = None
    e.run(2)
    assert len(e.ch.sent) == 1 and "已恢復" in e.ch.sent[0][1] and e.al.status()["channels"][0]["error"] == ""
    e.ch.fail = notify.PartlySent("部分拒絕")
    e.w.state["d1"] = "offline"
    e.run(60)
    e.ch.fail = None
    e.run(60)
    assert len(e.ch.sent) == 1                      # 部分收件人已收到，不整封重寄


def test_demand_forecast_and_over(env):
    e = env()
    e.run(15, kw=40)                                # 80 kW，契約 100
    assert e.ch.sent == []
    e.run(2, kw=60)                                 # 功率升到 120：頭 3 分鐘不判斷
    assert e.ch.sent == []
    e.run(2, kw=60)
    assert e.titles == ["[能源管理系統] 測試廠：快超約"] and "需量約 119 kW" in e.ch.sent[0][1] and "14:30" in e.ch.sent[0][1]
    e.run(12, kw=60)
    assert e.titles[1:] == ["[能源管理系統] 測試廠：已經超約"] and "12/22 14:15 起的 15 分鐘平均 119 kW" in e.ch.sent[1][1]
    e.run(60, kw=60)
    e.run(50, kw=10)
    e.run(40, kw=60)                                # 兩小時內又發生：不再通知
    assert len(e.ch.sent) == 2


def test_forecast_uses_what_already_happened(env):
    e = env()
    e.run(12, kw=20)
    e.run(2.5, kw=60)                               # 前 12 分鐘只有 40 kW，最後衝到 120 也不會超約
    d = e.al.demand(e.now)
    assert d["predict_kw"] < 60 and d["now_kw"] == 120 and e.ch.sent == []


def test_off_peak_contract_is_added(env):
    e = env(site={"tariff": {"plan": "hv3", "off_kw": 50}}, t0=datetime(2026, 12, 22, 2, 0, tzinfo=TZ))
    e.run(20, kw=60)
    assert e.ch.sent == [] and e.al.demand(e.now)["limit_kw"] == 150


def test_custom_rule(env):
    e = env(cfg={"rules": [{"point": "d0:power_kw", "name": "機房功率", "above": 30, "for_min": 5}]}, site={"contract_kw": None})
    e.run(4, kw=35)
    assert e.ch.sent == []
    e.run(2, kw=35)
    assert e.titles == ["[能源管理系統] 測試廠：機房功率太高"] and "上限是 30 kW" in e.ch.sent[0][1]
    e.run(6, kw=20)
    assert len(e.ch.sent) == 2 and not e.al.open


def test_disk_and_backup_errors(env, monkeypatch):
    e = env()
    e.al.backup = type("B", (), {"error": "空間不夠"})()
    monkeypatch.setattr(alerts.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 9, 1e9))
    e.run(1)
    assert "硬碟快滿了" in e.ch.sent[0][1] and "空間不夠" in e.ch.sent[0][1]


def test_other_alert_tests_ignore_the_real_disk(env, monkeypatch):
    """跑測試的電腦硬碟快滿時，其他告警測試不能跟著失敗。"""
    monkeypatch.setattr(alerts.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 9, 1e9))
    e = env()
    e.run(5)
    assert e.ch.sent == []


def test_page_api(env):
    e = env()
    e.w.state["d0"] = "offline"
    c = TestClient(create_app(e.site, e.st, e.col))
    al = c.app.state.alerts
    al.check(e.now)
    e.now += 700
    al.check(e.now)
    r = c.get("/api/alerts").json()
    assert r["alerts"][0]["title"] == "設備斷線" and r["alerts"][0]["to"] is None and r["alerts"][0]["sent"] == []
    assert "token" not in json.dumps(r) and "alerts.js" in c.get("/").text


# ---------------------------------------------------------------- 寄送
class SMTP(socketserver.StreamRequestHandler):
    def handle(self):
        s = self.server
        say = lambda t: self.wfile.write(t.encode() + b"\r\n")
        say("220 test")
        while line := self.rfile.readline():
            cmd = line.decode().strip().upper()
            if cmd.startswith("EHLO"):
                say("250-test\r\n250 AUTH PLAIN")
            elif cmd.startswith("AUTH"):
                say("235 ok" if s.auth_ok else "535 bad")
            elif cmd.startswith("RCPT") and s.refuse and s.refuse.upper() in cmd:
                say("550 no such user")
            elif cmd == "DATA":
                say("354 go")
                body = b""
                while (x := self.rfile.readline()) != b".\r\n":
                    body += x
                s.mails.append(message_from_bytes(body, policy=policy.default))
                say("250 ok")
            elif cmd == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")


@pytest.fixture
def smtp():
    s = socketserver.ThreadingTCPServer(("127.0.0.1", 0), SMTP)
    s.daemon_threads, s.mails, s.auth_ok, s.refuse = True, [], True, ""
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def test_email(smtp, monkeypatch):
    monkeypatch.setenv("MAIL_PW", "secret")
    d = {"host": "127.0.0.1", "port": smtp.server_address[1], "security": "none", "username": "ems@test.tw", "password_env": "MAIL_PW", "to": ["a@test.tw", "b@test.tw"]}
    m = notify.Email(d)
    m.send("[電表 EMS] 主旨", "內容：斷線", "k")
    assert smtp.mails[0]["Subject"] == "[電表 EMS] 主旨" and smtp.mails[0]["To"] == "a@test.tw, b@test.tw" and smtp.mails[0].get_content().strip() == "內容：斷線"
    smtp.refuse = "b@test.tw"
    with pytest.raises(notify.PartlySent, match="b@test.tw"):
        m.send("s", "b", "k")
    smtp.auth_ok = False
    with pytest.raises(notify.SendError, match="應用程式密碼"):
        m.send("s", "b", "k")
    with pytest.raises(notify.SendError, match="寄不出去"):     # 伺服器不支援加密時不會退回明碼
        notify.Email({**d, "security": "starttls"}).send("s", "b", "k")


@pytest.fixture
def line_api(monkeypatch):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.server.got.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(self.server.code)
            self.end_headers()

        def log_message(self, *a):
            pass
    s = HTTPServer(("127.0.0.1", 0), H)
    s.got, s.code = [], 200
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setattr(notify, "LINE_URL", f"http://127.0.0.1:{s.server_port}")
    yield s
    s.shutdown()
    s.server_close()


def test_line(line_api):
    ch = notify.Line({"token": "T", "to": [UID, "C" + "b" * 32]})
    ch.send("主旨", "內" * 6000, "k1")
    ch.send("主旨", "內容", "k1")
    h, b = line_api.got[0]
    assert h["Authorization"] == "Bearer T" and b["to"] == UID and b["messages"][0]["text"].startswith("主旨\n\n內") and len(b["messages"][0]["text"]) <= 5000
    keys = [x[0]["X-Line-Retry-Key"] for x in line_api.got]
    assert keys[0] == keys[2] != keys[1]
    line_api.code = 409                             # 之前已經送成功
    ch.send("主旨", "內容", "k1")
    line_api.code = 429
    with pytest.raises(notify.SendError, match="免費則數"):
        ch.send("主旨", "內容", "k2")


@pytest.mark.parametrize("d, word", [({"email": {"to": "a@b"}}, "缺少 host"), ({"email": {"host": "h", "from": "a@b"}}, "收件對象"), ({"email": {"host": "h", "username": "ems", "to": "a@b"}}, "完整的電子郵件"),
                                     ({"line": {"token": "x", "to": "王小明"}}, "使用者 ID"), ({"line": {"to": UID}}, "缺少 token"), ({"line": {"token_env": "NOPE_X", "to": UID}}, "環境變數 NOPE_X"),
                                     ({"rules": [{"point": "x:temp_c", "above": 1}]}, "找不到點位"), ({"rules": [{"point": "a:temp_c"}]}, "above"), ({"sms": 1}, "沒有這個設定"), ({"contract_ratio": 95}, "0.5 到 1")])
def test_config_errors(d, word):
    with pytest.raises(config.ConfigError, match=word):
        alerts.parse(d, ["a:temp_c"])


# ---------------------------------------------------------------- 備份
@pytest.fixture
def bk(tmp_path):
    def make(cfg=None, now=datetime(2026, 12, 25, 3, 1, tzinfo=TZ)):
        (tmp_path / "sites" / "templates").mkdir(parents=True, exist_ok=True)
        f = tmp_path / "sites" / "site.yaml"
        f.write_text("site: {}\nlines: [{id: L, protocol: mqtt, host: x}]\ndevices: [{id: a, line: L, topic: a, points: {power_kw: {path: p}}}]\n" + (f"backup: {json.dumps(cfg)}\n" if cfg is not None else ""), encoding="utf-8")
        (f.parent / "templates" / "說明.txt").write_text("", encoding="utf-8")
        s = config.load(f)
        st = Store(tmp_path / "data" / "site.db")
        st.register(s.point_ids())
        end = 1_800_000_000 // 900 * 900
        st.insert([(st.ids["a:power_kw"], t, 5.0) for t in range(end - 7200, end + 300, 60)])
        st.maintain(end + 10)
        clock = [now.timestamp()]
        return s, st, backup.Backup(s, st.path, f, lambda: clock[0]), clock
    return make


def count(p, t):
    c = sqlite3.connect(p)
    try:
        return c.execute(f"select count(*) from {t}").fetchone()[0]
    finally:
        c.close()


def test_backup_and_restore(bk, tmp_path, capsys):
    s, st, b, _ = bk()
    (tmp_path / "data" / "api_keys.json").write_text("[]")
    stop = threading.Event()

    def write():                                    # 備份時收集照常寫入
        t = 1_900_000_000
        while not stop.is_set():
            t += 1
            st.insert([(st.ids["a:power_kw"], t, 1.0)])
    th = threading.Thread(target=write)
    th.start()
    try:
        out = b.run()
    finally:
        stop.set()
        th.join()
    assert sorted(p.name for p in out.iterdir()) == ["api_keys.json", "site.db", "site.yaml", "templates"]
    assert count(out / "site.db", "agg15") == count(st.path, "agg15") == 8 and 5 <= count(out / "site.db", "sample") <= count(st.path, "sample")
    st.close()
    data = tmp_path / "data"
    assert cli.main(["restore", str(out), "--data", str(data)]) == 0
    assert "原本的資料庫改名" in capsys.readouterr().out and len(list(data.glob("site.db.before-restore-*"))) == 1
    st2 = Store(data / "site.db")
    assert count(st2.path, "agg15") == 8 and st2.ids == st.ids
    st2.close()


def test_restore_refuses_running_or_broken(bk, tmp_path, capsys):
    _, st, b, _ = bk()
    out = b.run()
    st.insert([(1, 5, 1.0)])
    assert cli.main(["restore", str(out), "--data", str(tmp_path / "data")]) == 1 and "還在執行" in capsys.readouterr().err
    st.close()
    (out / "site.db").write_bytes(b"x" * 5000)
    assert cli.main(["restore", str(out), "--data", str(tmp_path / "data")]) == 1 and "損壞" in capsys.readouterr().err
    assert count(st.path, "agg15") == 8


def test_backup_schedule_and_rotation(bk):
    _, st, b, clock = bk({"keep": 3, "raw": True})
    b.step()
    assert b.list() == []                           # 剛開機先等 5 分鐘
    for _ in range(5):
        clock[0] += 86400
        b.step()
        b.step()
    assert [x["name"] for x in b.list()] == ["20261230", "20261229", "20261228"]
    assert count(b.folder / "20261230" / "site.db", "sample") == count(st.path, "sample") > 100
    other = b.folder / "重要資料"
    other.mkdir()
    clock[0] += 86400
    b.step()
    assert other.exists() and len(b.list()) == 3    # 只刪自己做的日期資料夾
    clock[0] = datetime(2027, 1, 2, 2, 0, tzinfo=TZ).timestamp()
    assert not b.due(clock[0])
    st.close()


def test_failed_backup_keeps_old_ones(bk, monkeypatch):
    _, st, b, clock = bk()
    clock[0] += 600
    b.step()
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 9, 1000))
    clock[0] += 86400
    b.step()
    assert "空間不夠" in b.error and [x["name"] for x in b.list()] == ["20261225"] and not list(b.folder.glob("*.partial"))
    monkeypatch.undo()
    b.step()
    assert b.error
    clock[0] += 3700
    b.step()
    assert b.error == "" and len(b.list()) == 2 and b.status()["same_disk"] is True
    st.close()


def test_backup_config():
    assert backup.parse(False).enabled is False and backup.parse(None).keep == 7
    for d in ({"keep": 0}, {"hour": 24}, {"path": "x"}):
        with pytest.raises(config.ConfigError):
            backup.parse(d)


def test_alert_test_command(tmp_path, smtp, capsys):
    f = tmp_path / "s.yaml"
    demo = (Path(__file__).parent.parent / "sites" / "demo.yaml").read_text(encoding="utf-8")
    f.write_text(demo, encoding="utf-8")
    shutil.copytree(Path(__file__).parent.parent / "sites" / "templates", tmp_path / "templates")
    assert cli.main(["alert-test", "--site", str(f)]) == 1 and "還沒有寫" in capsys.readouterr().err
    f.write_text(demo + f"\nalerts: {{email: {{host: 127.0.0.1, port: {smtp.server_address[1]}, security: none, from: a@b.tw, to: [c@d.tw]}}}}\n", encoding="utf-8")
    assert cli.main(["alert-test", "--site", str(f)]) == 0 and len(smtp.mails) == 1
