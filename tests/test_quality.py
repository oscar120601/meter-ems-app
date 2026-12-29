"""資料品質：換表、讀錯的單筆、缺漏、停機紀錄、主機時間、自動重啟。"""
import socket
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from meter_ems import autostart, config, hostclock, notify
from meter_ems.quality import Quality, percent
from meter_ems.queries import Queries
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store
from meter_ems.uptime import Uptime
from meter_ems.watch import Watcher

NOW = int(time.time()) // 900 * 900
P = "d0:energy_kwh"


@pytest.fixture
def env(tmp_path):
    site = config.parse({"site": {"name": "測試廠"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                         "devices": [{"id": f"d{i}", "line": "L", "name": f"電表{i}", "topic": f"d{i}", "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}} for i in range(2)]})
    st = Store(tmp_path / "a.db")
    st.register(site.point_ids())
    yield site, st, Quality(Queries(site, st), clock=lambda: NOW + 1)
    st.db.close()


def put(st, pid, rows, rolled=True):
    st.insert([(st.ids[pid], t, v) for t, v in rows])
    if rolled:
        st.maintain(NOW + 10)


@pytest.mark.parametrize("rolled", [True, False])
@pytest.mark.parametrize("bad", [0, 99999])
def test_single_wrong_reading_is_ignored(env, rolled, bad):
    _, st, qa = env
    rows = [(NOW - 7200 + 60 * i, 5000 + i) for i in range(120)]
    rows[59] = (rows[59][0], bad)                                       # 一格 15 分鐘的最後一筆
    put(st, P, rows, rolled)
    assert st.energy([P], NOW - 7200, NOW)[P] == pytest.approx(105 if rolled else 119)
    assert qa.steps(NOW - 7200, NOW) == []


@pytest.mark.parametrize("rolled", [True, False])
def test_meter_change(env, rolled):
    _, st, qa = env
    t = NOW - 7200
    # 舊表 5000→5060，中間停 20 分鐘換表，新表從 0.5 開始
    put(st, P, [(t + 60 * i, 5000 + i) for i in range(61)] + [(t + 60 * i, .5 + i - 80) for i in range(81, 120)], rolled)
    before = st.energy([P], t, NOW)[P]
    s = qa.steps(t, NOW)
    assert [x["kind"] for x in s] == ["drop"] and s[0]["name"] == "電表0"
    with pytest.raises(ValueError, match="還小"):
        qa.add(P, t + 65 * 60, "change", 5000, 0, "", "")
    with pytest.raises(ValueError, match="還大"):
        qa.add(P, t + 65 * 60, "change", 5070, 9999, "", "")
    with pytest.raises(ValueError, match="沒有電度"):
        qa.add("d0:power_kw", t, "reset", None, None, "", "")
    qa.add(P, t + 65 * 60, "change", 5063, 0, "原表故障", "oscar")       # 人填的時間和實際差 16 分鐘
    after = st.energy([P], t, NOW)[P]
    # 舊表用到 5063，新表從 0 用到 39.5；彙總過的第一格沒有更早的讀數可以相減
    assert after == pytest.approx(5063 - (5014 if rolled else 5000) + 39.5)
    assert sum(v[0] for v in st.energy_buckets([P], t, NOW, 900)[P].values()) == pytest.approx(after)
    assert qa.steps(t, NOW) == []
    with pytest.raises(ValueError, match="已經登記過"):
        qa.add(P, t + 65 * 60, "exclude", None, None, "", "")
    e = qa.events()[0]
    assert (e["who"], e["note"], e["kind_name"]) == ("oscar", "原表故障", "換表")
    qa.remove(e["id"])
    assert st.energy([P], t, NOW)[P] == pytest.approx(before)


def test_registered_before_rollup_still_right_after(env):
    """剛換完表就登記，之後原始值彙總成 15 分鐘，結果不能變。"""
    _, st, qa = env
    t = NOW - 7200
    put(st, P, [(t + 60 * i, 100 + i if i < 40 else i - 40) for i in range(120)], rolled=False)
    qa.add(P, t + 41 * 60, "reset", None, None, "", "")
    raw = st.energy([P], t, NOW)[P]
    assert raw == pytest.approx(39 + 0 + 79)
    st.maintain(NOW + 10)
    assert st.energy([P], t, NOW)[P] == pytest.approx(raw - 14)         # 第一格沒有更早的讀數可以相減


def test_spike_and_reset_guard(env):
    _, st, qa = env
    t = NOW - 7200
    put(st, "d0:power_kw", [(t + 60 * i, 10) for i in range(120)], rolled=False)
    put(st, P, [(t + 60 * i, 100 + i / 6 + (80000 if i >= 60 else 0)) for i in range(120)])
    s = qa.steps(t, NOW)
    assert [x["kind"] for x in s] == ["jump"]
    with pytest.raises(ValueError, match="沒有看到讀數歸零"):
        qa.add(P, t + 5000, "reset", None, None, "", "")
    qa.add(P, s[0]["ts"], "exclude", None, None, "", "")
    assert st.energy([P], t, NOW)[P] < 20 and not qa.steps(t, NOW)


def test_gaps_and_rate(env):
    site, st, qa = env
    t = NOW - 86400
    put(st, "d0:power_kw", [(t + 300 * i, 1) for i in range(288) if not 96 <= i < 120], rolled=False)      # 缺 2 小時
    put(st, "d1:power_kw", [(t + 43200 + 300 * i, 1) for i in range(144)])                    # 中午才裝，之前不算缺
    r = qa.report(2)
    by = {x["id"]: x for x in r["circuits"]}
    assert by["d0"]["rate"] == pytest.approx(22 / 24) and by["d0"]["missing_s"] == 7200
    assert [(g["to"] - g["from"], g["why"]) for g in by["d0"]["gaps"]] == [(7200, "device")]
    assert by["d1"]["rate"] == 1 and percent(.9999) == "99.9%"
    assert "91.7%" in dict(qa.notes(site.circuits, t, NOW))["資料完整率"]


def test_uptime(env):
    _, st, qa = env
    now = [NOW - 9000]
    up = Uptime(st, lambda: now[0])
    assert up.begin() == []
    now[0] += 600
    up.beat()
    now[0] += 3600
    again = Uptime(st, lambda: now[0])
    x = again.begin()
    assert len(x) == 1 and "60 分鐘" in x[0][3] and "停電" in x[0][3]
    again.beat(clean=True)
    now[0] += 120
    assert Uptime(st, lambda: now[0]).begin() == []                      # 正常重新啟動不通知
    assert [(o["to"] - o["from"], o["clean"]) for o in again.outages(0, now[0] + 1)] == [(3600, False), (120, True)]


def test_clock_going_back_keeps_rollup(env):
    _, st, _ = env
    st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(NOW + 86400),))
    st.db.commit()
    st.maintain(NOW)
    put(st, P, [(NOW + 60 * i, i) for i in range(16)], rolled=False)
    st.maintain(NOW + 905)
    assert st.db.execute("select count(*) from agg15").fetchone()[0] == 1


def ntp(shift, leap=0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))

    def serve():
        d, a = s.recvfrom(100)
        t = struct.pack("!II", int(time.time() + shift) + hostclock.NTP_EPOCH, 0)
        s.sendto(bytes([leap << 6 | 0x24, 2, 0, 0]) + bytes(20) + d[40:48] + t + t, a)
    threading.Thread(target=serve, daemon=True).start()
    return f"127.0.0.1:{s.getsockname()[1]}"


def test_host_clock():
    assert hostclock.offset(ntp(-120)) == pytest.approx(120, abs=1.5)
    with pytest.raises(OSError):
        hostclock.offset(ntp(0, leap=3))
    got = {"a": 500, "b": .2, "c": 1}
    h = hostclock.HostClock(hostclock.ClockConfig(servers=("a", "b", "c")), lambda s: got[s])
    h.check()
    assert not h.bad and h.server == "b"                                # 只有一台說差很多，不採信
    got["b"] = 499
    h.check()
    assert h.bad and h.off == 499
    h.ask = lambda s: (_ for _ in ()).throw(OSError())
    h.check()
    assert h.error and h.bad                                            # 連不到時保留上次結果


def test_heartbeat():
    hits = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200 if len(hits) == 1 else 500)
            self.end_headers()

        def log_message(self, *_):
            pass
    s = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    b = notify.Heartbeat({"url": f"http://127.0.0.1:{s.server_port}/secret"})
    b.step(1000)
    b.step(1100)
    assert hits == ["/secret"] and b.last_ok == 1000
    b.step(1300)
    assert "500" in b.error and "secret" not in b.error
    s.shutdown()


def test_api(env):
    site, st, _ = env
    t = NOW - 7200
    put(st, P, [(t + 60 * i, 100 + i if i < 60 else i - 60) for i in range(120)])
    app = create_app(site, st, Collector(site, None))
    c, h = TestClient(app), {"X-EMS": "1"}
    s = c.get("/api/quality?days=2").json()["steps"][0]
    assert c.post("/api/meter-events", json={"pid": P, "ts": s["ts"], "kind": "reset"}).status_code == 403
    assert c.post("/api/meter-events", json={"pid": P, "ts": s["ts"], "kind": "x"}, headers=h).status_code == 400
    assert c.post("/api/meter-events", json={"pid": P, "ts": s["ts"], "kind": "reset"}, headers=h).status_code == 200
    r = c.get("/api/quality?days=2").json()
    assert not r["steps"] and r["events"][0]["kind"] == "reset"
    assert c.get(f"/api/series?key={P}&from={t}&to={NOW}").json()["series"][0]["complete"] == 1
    h = c.get("/api/health").json()
    assert h.pop("boot") and h == {"app": "meter-ems", "ok": True}
    app.state.healthy = lambda: False
    assert c.get("/api/health").status_code == 503


CHILD = """
import http.server, json, sys, threading, os, time
from meter_ems.watch import follow_parent
n = os.path.exists(sys.argv[2])
open(sys.argv[2], "a").write("x")
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        b = json.dumps({"app": "meter-ems", "ok": True}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def log_message(self, *a): pass
if sys.argv[3] == "never": sys.exit(3)
s = http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H)
follow_parent(lambda: (open(sys.argv[2], "a").write("bye"), os._exit(0)))
if not n: threading.Timer(1.5, lambda: os._exit(9) if sys.argv[3] == "crash" else s.shutdown()).start()
s.serve_forever()
time.sleep(60)
"""


@pytest.mark.parametrize("how", ["crash", "hang", "never"])
def test_watcher(tmp_path, how):
    with socket.socket() as x:
        x.bind(("127.0.0.1", 0))
        port = x.getsockname()[1]
    f = tmp_path / "log"
    run = f"import sys; sys.path.insert(0, {str(config.Path(__file__).parent.parent)!r}); from meter_ems import watch; watch.ask = lambda p, t=1, a=watch.ask: a(p, 1); w = watch.Watcher([sys.executable, '-c', {CHILD!r}, '{port}', {str(f)!r}, '{how}'], {port}, .3, (.2,), 2); sys.exit(w.run())"
    p = subprocess.Popen([sys.executable, "-c", run], stderr=subprocess.DEVNULL, cwd=config.Path(__file__).parent.parent)
    if how == "never":
        assert p.wait(20) == 3 and f.read_text() == "x"                  # 一開始就失敗，不要一直重試
        return
    end = time.time() + 40
    while time.time() < end and f.read_text().count("x") < 2 if f.exists() else True:
        time.sleep(.2)
    time.sleep(1)
    assert f.read_text().count("x") == 2 and p.poll() is None
    p.kill()                                                            # 看著的程式被強制結束，收集也要跟著正常收尾
    end = time.time() + 10
    while time.time() < end and not f.read_text().endswith("bye"):
        time.sleep(.2)
    assert f.read_text().endswith("bye")


def test_autostart_files(tmp_path):
    x = autostart.task_xml([r"C:\電表 & EMS\MeterEMS.exe", "start", "--port", "8600"], tmp_path, r"PC\me")
    import xml.dom.minidom
    d = xml.dom.minidom.parseString(x.replace("UTF-16", "UTF-8").encode())
    assert d.getElementsByTagName("ExecutionTimeLimit")[0].firstChild.data == "PT0S" and "&amp;" in x
    assert autostart.plist(["/a/MeterEMS", "start"], tmp_path)["KeepAlive"] is True
