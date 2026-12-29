"""外部審查找到的問題，每一項留一個測試：站號核對、暫時拒絕、換表、讀到 0、還原、卡住、寫不進資料庫。"""
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import threading
import time

import pytest

from meter_ems import __main__ as cli
from meter_ems import backup, config, files
from meter_ems.modbus import ModbusError, ModbusTCPClient
from meter_ems.scheduler import PROBE_S, RECHECK_S
from meter_ems.store import Store
from meter_ems.uptime import Uptime
from meter_ems.watch import Watcher

from test_core import Bus, drive, site, worker
from test_quality import P, env  # noqa: F401

D = int(time.time()) // 86400 * 86400 - 3 * 86400


# ---------------------------------------------------------------- Modbus
class Gateway:
    """假閘道器：answer(交易號, 站號) → [(等幾秒, 要送的 bytes)]"""

    def __init__(self, answer):
        self.s, self.answer, self.links = socket.create_server(("127.0.0.1", 0)), answer, 0
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            self.links += 1
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        try:
            while r := c.recv(12):
                for wait, b in self.answer(struct.unpack(">H", r[:2])[0], r[6]):
                    time.sleep(wait)
                    c.sendall(b)
        except OSError:
            pass


def frame(tid, unit, value=None, proto=0, code=None):
    body = struct.pack(">BB", 0x83, code) if code else struct.pack(">BBH", 3, 2, value)
    return struct.pack(">HHHB", tid, proto, len(body) + 1, unit) + body


@pytest.fixture
def gateway():
    made = []

    def make(answer, timeout=.5):
        g = Gateway(answer)
        c = ModbusTCPClient("127.0.0.1", g.port, timeout)
        made.append((g, c))
        return g, c
    yield make
    for g, c in made:
        c.close()
        g.s.close()


def test_modbus_rejects_reply_from_another_meter(gateway):
    wrong = [True]
    g, c = gateway(lambda t, u: [(0, frame(t, 1 if wrong[0] else u, 12345))])
    with pytest.raises(ModbusError, match="站號是 1，不是問的 2") as e:
        c.read(2, 3, 0, 1)
    assert e.value.kind == "protocol" and not e.value.refused
    wrong[0] = False
    assert c.read(2, 3, 0, 1) == [12345] and g.links == 2           # 換新連線再問


def test_modbus_late_reply_split_packets_and_errors(gateway):
    _, c = gateway(lambda t, u: [(0, frame(t - 1, u, 1)), (0, frame(t, u, 7)[:5]), (.05, frame(t, u, 7)[5:])])
    assert c.read(3, 3, 0, 1) == [7]                                # 上一次遲到的回應不採用；分兩段送也要收完
    for code, kind in ((2, "exception"), (11, "timeout")):
        _, c = gateway(lambda t, u, code=code: [(0, frame(t, u, code=code))])
        with pytest.raises(ModbusError) as e:
            c.read(3, 3, 0, 1)
        assert (e.value.kind, e.value.code) == (kind, code)
    _, c = gateway(lambda t, u: [(0, frame(t, u, 1, proto=9))])
    with pytest.raises(ModbusError):
        c.read(3, 3, 0, 1)
    _, c = gateway(lambda t, u: [], .2)
    with pytest.raises(ModbusError) as e:
        c.read(3, 3, 0, 1)
    assert e.value.kind == "timeout"


def test_modbus_slow_reply_does_not_shorten_next_send(gateway):
    _, c = gateway(lambda t, u: [(.3, frame(t, u, 5))])
    c.read(1, 3, 0, 1)
    assert c._sock.gettimeout() < .3
    seen, real = [], c._sock

    class Spy:
        def __getattr__(self, k):
            return getattr(real, k)

        def sendall(self, b):
            seen.append(real.gettimeout())
            real.sendall(b)
    c._sock = Spy()
    assert c.read(1, 3, 0, 1) == [5] and seen == [.5]


# ---------------------------------------------------------------- 排程
def test_meter_refusing_everything_is_not_ok_and_comes_back():
    bus = Bus()
    w, out = worker(site(1), bus)
    drive(w, bus, 59)
    full = [r.regs for r in w.jobs[0].reads]
    bus.refuse = lambda a, n: True                                  # 電表重開機，暫時什麼都拒絕
    drive(w, bus, 60)
    d = w.device_status()[0]
    assert d["state"] == "unstable" and d["error"] and d["unsupported"] == 0
    drive(w, bus, 600)
    assert w.device_status()[0]["state"] == "offline"
    bus.refuse, n = None, len(out)
    drive(w, bus, PROBE_S + 61)
    assert w.device_status()[0]["state"] == "ok" and len(out) > n
    assert [r.regs for r in w.jobs[0].reads] == full and len(dict(out[-1][1])) == len(dict(out[0][1]))


def test_meter_that_never_answers_a_point_is_not_ok():
    bus = Bus()
    bus.refuse = lambda a, n: True
    w, out = worker(site(1, slow_interval_s=300), bus)
    drive(w, bus, 900)
    assert w.device_status()[0]["state"] == "offline" and not out


def test_refused_points_are_tried_again():
    bus = Bus()
    kvar = lambda a, n: a <= 0x14C < a + n
    w, out = worker(site(1), bus)
    drive(w, bus, 59)
    bus.refuse = kvar                                               # 本來讀得到，後來被拒絕：很快再試
    drive(w, bus, 60)
    assert "m1:reactive_kvar" not in dict(out[-1][1]) and w.device_status()[0]["state"] == "ok"
    bus.refuse = None
    drive(w, bus, PROBE_S + 61)
    assert "m1:reactive_kvar" in dict(out[-1][1]) and w.device_status()[0]["unsupported"] == 0
    bus = Bus()
    bus.refuse = kvar                                               # 從來沒讀到過：一小時試一次就好
    w, out = worker(site(1), bus)
    drive(w, bus, RECHECK_S - 60)
    per = [sum(1 for x in bus.log if 60 * i <= x[0] - bus.log[0][0] < 60 * i + 60) for i in range(2, 58)]
    print(per)
    assert len(set(per)) == 1
    bus.refuse = None
    drive(w, bus, 180)
    assert "m1:reactive_kvar" in dict(out[-1][1])


def test_one_unsupported_group_does_not_take_the_meter_down():
    bus = Bus()
    bus.refuse = lambda a, n: a >= 0x15C                            # 整組電能都不支援，功率照常
    w, out = worker(site(1, slow_interval_s=300), bus)
    drive(w, bus, 1200)
    d = w.device_status()[0]
    assert d["state"] == "ok" and d["unsupported"] and len(out) >= 19


def test_gap_between_questions():
    bus = Bus()
    w, _ = worker(site(3, gap_ms=100), bus)
    w.sleep = lambda s: setattr(bus, "now", bus.now + s)
    drive(w, bus, 30)
    t = [x[0] for x in bus.log]
    assert len(t) == 3 and all(b - a == pytest.approx(.3) for a, b in zip(t, t[1:]))         # 讀 0.2 秒，再空 0.1 秒


# ---------------------------------------------------------------- 換表與讀到 0
def cells(st, rows):
    st.db.execute("delete from agg15")
    st.db.executemany("insert into agg15 values(?,?,?,?,?,?,?)", [(st.ids[P], t, v, v, v, v, 15) for t, v in rows])
    st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(rows[-1][0] + 900),))
    st.db.commit()


@pytest.mark.parametrize("when", [0, 900, 86400, 2 * 86400])
def test_meter_changed_after_long_outage(env, when):  # noqa: F811
    """舊表壞了兩天才換。填拆舊表、中間、或新表開始的時間，答案都一樣。"""
    _, st, qa = env
    t = D + 36000
    cells(st, [(t - 900, 49990), (t, 50000), (t + 2 * 86400, 2)])
    qa.add(P, t + when, "change", 50000, 0, "", "")
    assert st.energy([P], t - 900, t + 3 * 86400)[P] == pytest.approx(12)
    assert not qa.steps(t - 900, t + 3 * 86400)
    with pytest.raises(ValueError, match="已經登記過"):
        qa.add(P, t + 86400 + 1800, "change", 50000, 0, "", "")


def test_change_waits_for_the_new_meter(env):  # noqa: F811
    _, st, qa = env
    cells(st, [(D, 49990), (D + 900, 50000)])
    with pytest.raises(ValueError, match="還看不到換表"):
        qa.add(P, D + 900, "change", 50000, 0, "", "")


def test_second_hand_meter_with_higher_reading(env):  # noqa: F811
    _, st, qa = env
    v = [980, 990, 1000, 1050, 1100, 1150, 1200, 1300, 1400, 1500, 1580, 1600]
    cells(st, [(D + 900 * i, x) for i, x in enumerate(v)])
    qa.add(P, D + 2700, "change", 1000, 1050, "", "")
    assert qa.events()[0]["ts"] == D + 2700 and st.energy([P], D, D + 86400)[P] == pytest.approx(620 - 50)


@pytest.mark.parametrize("v,kwh,found", [
    ([50000, 0, 0, 50010, 50020], 20, 0),               # 連續讀到 0，又回來
    ([50000, 0, 0, 0, 0, 0, 0, 50010], 10, 0),
    ([90, 100, 0, 105, 210], 220, 1),                   # 負載很大，歸零後一格就超過原本的度數
    ([500, 510, 0, 2, 4], 14, 1),                       # 一般的歸零
])
def test_zero_readings(env, v, kwh, found):  # noqa: F811
    _, st, qa = env
    cells(st, [(D + 900 * i, x) for i, x in enumerate(v)])
    assert st.energy([P], D, D + 86400)[P] == pytest.approx(kwh)
    assert len(qa.steps(D, D + 86400)) == found


@pytest.mark.parametrize("bad", [[0], [0, 0, 0, 0, 0], [99999]])
@pytest.mark.parametrize("at", range(-3, 4))
def test_days_add_up_when_bad_reading_is_at_midnight(env, bad, at):  # noqa: F811
    _, st, _ = env
    day = D + 86400
    v = {day + 900 * i: 50000 + i for i in range(-96, 96)}
    v |= {day + 900 * (at + k): x for k, x in enumerate(bad)}
    cells(st, sorted(v.items()))
    e = lambda a, b: st.energy([P], a, b)[P]
    assert e(D, day + 86400) == pytest.approx(191)
    assert e(D, day) + e(day, day + 86400) == pytest.approx(191)


def test_query_starting_in_raw_data_uses_the_reading_just_before(env):  # noqa: F811
    _, st, _ = env
    st.insert([(st.ids[P], D + 60 * i, 1000 + i) for i in range(120)])
    st.maintain(D + 3600 + 10)
    assert st.energy([P], D + 6000, D + 7200)[P] == pytest.approx(20)


# ---------------------------------------------------------------- 備份還原與寫檔
def test_restore_ignores_leftover_wal_and_replaces_broken_files(tmp_path):
    data, src = tmp_path / "data", tmp_path / "20261201"
    src.mkdir()
    st = Store(data / "site.db")
    st.register(["a:power_kw"])
    st.db.execute("pragma wal_checkpoint(truncate)")
    shutil.copy(data / "site.db", src / "site.db")
    st.insert([(1, i, 1.0) for i in range(1500)])
    shutil.copy(data / "site.db-wal", tmp_path / "wal")
    st.close()
    for f in data.glob("site.db*"):
        f.unlink()
    shutil.move(tmp_path / "wal", data / "site.db-wal")             # 主檔不見了，舊的 -wal 還在
    os.utime(data / "site.db-wal", (1, 1))
    (src / "users.json").write_text('{"users": 1}')
    (data / "users.json").write_text("")                            # 停電後變成空檔
    (src / "dashboards.json").write_text('{"boards": []}')
    (data / "dashboards.json").write_text('{"boards": [], "mine": 1}')
    notes = "\n".join(backup.restore(src, data, "site.db"))
    c = sqlite3.connect(data / "site.db")
    assert c.execute("select count(*) from sample").fetchone()[0] == 0
    c.close()
    assert (data / "users.json").read_text() == '{"users": 1}' and "users.json 已經損壞" in notes
    assert (data / "dashboards.json").read_text() == '{"boards": [], "mine": 1}' and "沒有覆蓋" in notes


def test_write_text_keeps_old_file_when_interrupted(tmp_path, monkeypatch):
    f = tmp_path / "a.json"
    files.write_text(f, "舊", private=True)
    monkeypatch.setattr(files.os, "fsync", lambda _: (_ for _ in ()).throw(OSError("斷電")))
    with pytest.raises(OSError):
        files.write_text(f, "新")
    assert f.read_text(encoding="utf-8") == "舊"


SITE = "lines: [{id: L, host: 127.0.0.1, port: 9, timeout_s: 0.2}]\ndevices: [{id: d, line: L, unit: 1, template: dpm-c530}]\n"


def test_no_test_or_second_program_while_collecting(tmp_path, capsys, monkeypatch):
    (tmp_path / "site.yaml").write_text(SITE)
    args = ["test", "--site", str(tmp_path / "site.yaml"), "--data", str(tmp_path)]
    hold = f"import sys; sys.path.insert(0, {str(config.Path(__file__).parent.parent)!r}); from meter_ems.files import Lock; k = Lock({str(tmp_path / 'site.db')!r}); print(k.take(), flush=True); sys.stdin.read()"
    p = subprocess.Popen([sys.executable, "-c", hold], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert p.stdout.readline().strip() == b"True"
        assert cli.main(args) == 1 and "正在收集" in capsys.readouterr().err
        assert cli.main([*args, "--force"]) == 2
        assert cli.main(["run", "--site", str(tmp_path / "site.yaml"), "--db", str(tmp_path / "site.db")]) == 1 and "已經有一個" in capsys.readouterr().err
        with pytest.raises(config.ConfigError, match="還在執行"):
            src = tmp_path / "b"
            src.mkdir()
            Store(src / "site.db").close()
            backup.restore(src, tmp_path, "site.db")
    finally:
        p.kill()
        p.wait()
    assert cli.main(args) == 2                                      # 程式被強制結束，鎖會自動放開


# ---------------------------------------------------------------- 長期運轉
def test_watcher_restarts_program_stuck_at_start(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    f = tmp_path / "log"
    w = Watcher([sys.executable, "-c", f"import sys; open({str(f)!r}, 'a').write('x'); sys.stdin.read()"], port, .1, (.1,), start_s=2)
    monkey = threading.Timer(12, w.stopping.set)
    w._watch_real, n = w._watch, []

    def watch():
        r = w._watch_real()
        n.append(r)
        if len(n) == 2:
            w.stopping.set()
        return r
    w._watch = watch
    import signal
    old = signal.getsignal(signal.SIGTERM)
    monkey.start()
    try:
        w.run()
    finally:
        monkey.cancel()
        signal.signal(signal.SIGTERM, old)
    assert f.read_text() == "xx" and w.restarts >= 1


def test_failed_writes_are_reported_and_bounded(tmp_path, monkeypatch, caplog):
    st = Store(tmp_path / "a.db")
    st.register(["a:power_kw"])
    monkeypatch.setattr("meter_ems.store.MAX_PENDING", 5)
    monkeypatch.setattr("meter_ems.store.RETRY_S", .05)
    real = st.insert
    monkeypatch.setattr(st, "insert", lambda rows: (_ for _ in ()).throw(OSError("硬碟滿了")))
    waits = iter([False] * 6 + [True])
    monkeypatch.setattr(st.stop_flag, "wait", lambda s: next(waits))
    for i in range(20):
        st.sink(1000 + i, [("a:power_kw", i), ("沒有這個點位", 1)])
    before = st.beat
    st._loop()
    assert st.beat == before                                        # 寫不進去就不算正常，/api/health 才看得出來
    assert [r[1] for r in st.pending] == list(range(1015, 1020))
    assert sum("寫入資料庫失敗" in r.getMessage() for r in caplog.records) == 1
    monkeypatch.setattr(st, "insert", real)
    waits = iter([False, True])
    st._loop()
    assert st.beat > before and not st.pending
    st.close()


def test_shutdown_always_closes_the_database(tmp_path, monkeypatch):
    st = Store(tmp_path / "a.db")
    st.register(["a:power_kw"])
    st.sink(1000, [("a:power_kw", 1)])
    monkeypatch.setattr(cli, "SHUT_S", .3)

    class Bad:
        def stop(self):
            raise RuntimeError

    class Slow:
        def stop(self):
            time.sleep(5)
    up = Uptime(st)
    up.begin()
    t = time.monotonic()
    cli.shut((None, Bad(), Slow(), up), st)
    assert time.monotonic() - t < 3
    c = sqlite3.connect(tmp_path / "a.db")
    assert c.execute("select count(*) from sample").fetchone()[0] == 1 and c.execute("select clean from uptime").fetchone()[0] == 1
    c.close()


def test_log_file_rotates(tmp_path):
    import logging
    root, old = logging.getLogger(), logging.getLogger().handlers[:]
    try:
        cli.log_to_file(tmp_path)
        h = next(x for x in root.handlers if x not in old)
        h.maxBytes = 200
        for i in range(50):
            h.emit(logging.LogRecord("x", 40, "", 0, f"第 {i} 筆紀錄", (), None))
        h.close()
    finally:
        root.handlers[:] = old
    assert len(list(tmp_path.glob("ems.log*"))) == 6
