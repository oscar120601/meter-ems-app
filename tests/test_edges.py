"""外部審查第三批：少見但會出錯的情況。設定檔檢查、來源、備份、時鐘跳動、分析邊界。"""
import csv
import math
import random
import socket
import threading
import time

import pytest

from meter_ems import backup, bacnet, config, export, importers
from meter_ems.analysis import Analysis, best_fit
from meter_ems.boards import Figures
from meter_ems.chiller import Chillers
from meter_ems.database import MAX_ROWS
from meter_ems.errors import CommError
from meter_ems.files import Lock
from meter_ems.history import History
from meter_ems.monthly import Monthly
from meter_ems.mqtt import MqttWorker
from meter_ems.quality import Quality
from meter_ems.queries import Queries
from meter_ems.rest import RestWorker
from meter_ems.store import Store
from meter_ems.templates import ConfigError
from meter_ems.tree import Tree
from meter_ems.virtual import Formula

from test_alerts import bk  # noqa: F401
from test_chiller import setup
from test_numbers import BOTH, D, DAY, TZ, cells, make  # noqa: F401
from test_sources import api, db, drain, site, two_meters, worker  # noqa: F401
from test_sources import DatabaseWorker


# ---------------------------------------------------------------- 設定檔
@pytest.mark.parametrize("sql", [r"select '\'; delete from t; -- '", "select $$x$$ from t", "select $a$ ; drop table t $a$", "select 1 # x",
                                 "select * from t with (tablockx)", "select pg_sleep(100)", "select * from t for share", "select nextval('s')",
                                 "select 1 into outfile '/tmp/x'", "select load_file('/etc/passwd')"])
def test_query_tricks_are_refused(sql):
    with pytest.raises(ConfigError):
        db(sql)


def test_query_with_similar_words_still_passes():
    db("select kw, [share%] from t where tag = '#1 sleep' and price > 3")


def raw(*lines, **dev):
    return {"lines": list(lines), "devices": [{"id": "d", "line": lines[0]["id"], "unit": 1, "template": "dpm-c530", **dev}]}


@pytest.mark.parametrize("change,word", [({"timeout_s": 0}, "timeout_s"), ({"port": 70000}, "port"), ({"port": 0}, "port"), ({"baud": -1}, "baud")])
def test_impossible_line_settings(change, word):
    with pytest.raises(ConfigError, match=word):
        config.parse(raw({"id": "L", "protocol": "modbus-tcp", "host": "10.0.0.1", **change}))


def test_host_is_trimmed_and_compared_without_case():
    assert config.parse(raw({"id": "L", "protocol": "modbus-tcp", "host": " GW1 "})).lines[0].host == "GW1"
    with pytest.raises(ConfigError):
        config.parse(raw({"id": "L", "protocol": "modbus-tcp", "host": "GW1"}, {"id": "M", "protocol": "modbus-tcp", "host": "gw1 "}))


def test_two_bacnet_lines_without_host():
    a, b = ({"id": i, "protocol": "bacnet-ip"} for i in "LM")
    dev = {"template": None, "address": "1.2.3.4", "points": {"power_kw": {"object": "analog-input,1"}}}
    dev.pop("template")
    d = raw(a, b | {"host": "10.0.0.2"})
    d["devices"] = [{"id": "d", "line": "L", **dev}]
    with pytest.raises(ConfigError, match="host"):
        config.parse(d)
    b["port"] = 47809
    d["lines"] = [a, b]
    assert len(config.parse(d).lines) == 2


# ---------------------------------------------------------------- 匯入、匯出
@pytest.mark.parametrize("text,port,tcp", [("Port 2", 2, 502 + 1), ("RS-485 Port 3", 3, 504), ("12", 12, 513), ("", 1, 502)])
def test_import_port_numbers(tmp_path, text, port, tcp):
    def load(**more):
        row = {"轉換器編號": "GW", "轉換器IP位址": "10.0.0.1", "站號": "1", "通訊埠(Port)": text, "電表型號": "DPM-C530", "迴路名稱": "A", **more}
        with open(tmp_path / "t.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, list(row))
            w.writeheader()
            w.writerow(row)
        return importers.site_from_table(tmp_path / "t.csv", "x")[0]["lines"][0]
    assert (load()["id"], load()["port"]) == (f"GW-P{port}", tcp)
    assert load(**{"Modbus TCP Port": "1502.0"})["port"] == 1502


def test_scan_csv_cannot_run_formulas(tmp_path):
    importers.write_csv([{"名稱": "=cmd|' /C calc'!A0", "值": -3.5}, {"名稱": "\t=1+1", "值": 2}], tmp_path / "s.csv")
    rows = list(csv.DictReader(open(tmp_path / "s.csv", encoding="utf-8-sig", newline="")))
    assert [r["名稱"][0] for r in rows] == ["'", "'"] and rows[0]["值"] == "-3.5"
    assert export.safe("\r=1") == "'\r=1"


@pytest.mark.parametrize("name", ["../x.yaml", "templates/../../x.yaml", "templates/a/b.yaml", "/etc/x", "users.json"])
def test_restore_config_only_writes_config_files(tmp_path, name, monkeypatch):
    f = tmp_path / "s" / "site.yaml"
    f.parent.mkdir()
    f.write_text("site: {}")
    h = History(Store(tmp_path / "h.db"), f)
    monkeypatch.setattr(h, "get", lambda i: {"site.yaml": "site: {}", name: "x"})
    with pytest.raises(ValueError, match="檔名"):
        h.restore(1, "x")
    assert sorted(p.name for p in f.parent.iterdir()) == ["site.yaml"]


# ---------------------------------------------------------------- 來源
def test_database_with_too_many_rows_is_an_error(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "x.db")
    c.execute("create table t(kw real)")
    c.executemany("insert into t values(?)", [(1.0,)] * MAX_ROWS)
    c.commit()
    s = db(database=str(tmp_path / "x.db"))
    w, now, out = worker(DatabaseWorker, s)
    drain(w)
    assert out == {"d1:power_kw": 1.0}
    c.execute("insert into t values(2)")
    c.commit()
    c.close()
    out.clear()
    now[0] += 10
    drain(w)
    assert not out and "時間條件" in w.device_status()[0]["error"]


def test_rest_slow_drip_is_cut_off():
    srv = socket.create_server(("127.0.0.1", 0))

    def serve():
        c, _ = srv.accept()
        c.recv(4096)
        c.sendall(b"HTTP/1.0 200 OK\r\n\r\n")
        try:
            for _ in range(200):
                c.sendall(b" ")
                time.sleep(.05)
        except OSError:
            pass
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    s = site({"protocol": "rest", "host": f"http://127.0.0.1:{srv.getsockname()[1]}", "timeout_s": .2}, {"url": "a", "points": {"power_kw": {"path": "x"}}})
    w, _, out = worker(RestWorker, s)
    t = time.monotonic()
    w.step()
    srv.close()
    assert time.monotonic() - t < 4 and not out and "沒有回應" in w.device_status()[0]["error"]


def test_mqtt_sum_does_not_use_a_dead_topic():
    s = config.parse({"lines": [{"id": "M", "protocol": "mqtt", "host": "x"}], "devices": [{"id": "d", "line": "M", "topic": "m", "points": {
        "power_kw": {"topic": "a", "plus": [{"topic": "b"}]}}}]})
    got, now = [], [1000.0]
    w = MqttWorker(s.lines[0], s.devices, lambda t, v: got.append(dict(v)), clock=lambda: now[0])
    w.handle("a", b"1")
    w.handle("b", b"2")
    w.emit()
    now[0] += w.silent_s + 1
    w.handle("a", b"5")
    w.emit()
    w.handle("b", b"6")
    w.emit()
    assert got == [{"d:power_kw": 3.0}, {"d:power_kw": 11.0}]


def test_bacnet_failed_start_leaves_no_thread(monkeypatch):
    from bacpypes3.app import Application
    monkeypatch.setattr(Application, "from_args", lambda a: (_ for _ in ()).throw(OSError("x")))
    c = bacnet.BacnetClient("127.0.0.1", 47966, 1)
    for _ in range(3):
        with pytest.raises((OSError, CommError)):
            c.read("127.0.0.1:47967", [("analog-input,1", "present-value")])
    time.sleep(.3)
    assert not [t for t in threading.enumerate() if t.name == "bacnet"]


# ---------------------------------------------------------------- 備份
def test_second_backup_same_day_never_loses_the_first(bk, tmp_path, monkeypatch):  # noqa: F811
    s, st, b, _ = bk()
    out = b.run()
    (out / "mark").write_text("1")
    real = backup.os.replace
    monkeypatch.setattr(backup.os, "replace", lambda a, c: real(a, c) if "old" in str(a) + str(c) else (_ for _ in ()).throw(OSError("壞了")))
    with pytest.raises(ValueError, match="壞了"):
        b.run()
    assert (out / "mark").exists()
    monkeypatch.undo()
    real(out, out.with_name(out.name + ".old.partial"))             # 剛好在交換的那一刻斷電
    monkeypatch.setattr(b, "_copy_db", lambda p: (_ for _ in ()).throw(OSError("沒空間")))
    with pytest.raises(ValueError):
        b.run()
    assert (out / "mark").exists()
    monkeypatch.undo()
    b.run()
    assert not (out / "mark").exists() and [p.name for p in b.folder.iterdir()] == [out.name]
    k = Lock(f"{b.db}.backup")
    assert k.take()
    with pytest.raises(ValueError, match="正在進行"):
        b.run()
    k.release()
    st.db.close()


def test_backup_includes_certificates(bk, tmp_path):  # noqa: F811
    s, st, b, _ = bk()
    for i in "ab":
        (tmp_path / i).mkdir()
        (tmp_path / i / "c.pem").write_text(i)
    s.lines[0].options["cert"], s.lines[0].options["ca_file"] = str(tmp_path / "a" / "c.pem"), str(tmp_path / "none.pem")
    (b.db.parent / "images").mkdir()
    (b.db.parent / "images" / "x.png").write_text("1")
    (b.db.parent / "images" / "y.tmp").write_text("1")
    out = b.run()
    assert (out / "certs" / "L" / "c.pem").read_text() == "a" and [p.name for p in (out / "images").iterdir()] == ["x.png"]
    st.db.close()


# ---------------------------------------------------------------- 資料庫
def test_error_in_the_middle_of_a_write_is_rolled_back(tmp_path):
    st = Store(tmp_path / "s.db")
    st.register(["a:power_kw"])
    with pytest.raises(RuntimeError):
        with st.lock:
            with st.lock:
                st.db.execute("insert into sample values(1,1,1)")
            raise RuntimeError
    assert not st.db.in_transaction and st.db.execute("select count(*) from sample").fetchone()[0] == 0
    with st.lock:                                                   # 之後照常可用
        st.db.execute("insert into sample values(1,1,1)")
        st.db.commit()
    st.db.close()


def test_clock_jump_after_boot_does_not_delete_history(tmp_path):
    st = Store(tmp_path / "s.db", 2)
    st.register(["a:power_kw"])
    st.insert([(st.ids["a:power_kw"], D + 600 * i, 1.0) for i in range(144)])
    n = lambda: st.db.execute("select count(*) from sample").fetchone()[0]
    st.maintain(D + 400 * DAY)
    assert n() == 144
    st.db.close()


# ---------------------------------------------------------------- 分析
def test_no_data_is_not_zero_kwh(make):  # noqa: F811
    s, st, q = make(("a", "branch", ("power_kw",)), ("b", "branch", ("power_kw",)))
    cells(st, "a:power_kw", [(D, 12), (D + 900, 12)])
    assert q.kwh(s.circuits, D, D + DAY) == {"a": pytest.approx(6)}
    assert q.kwh(s.circuits, D + 300, D + 900)["a"] == pytest.approx(2)


def test_demand_ignores_moments_with_missing_circuits(make):  # noqa: F811
    s, st, q = make(("a", "branch", BOTH), ("b", "branch", BOTH))
    cells(st, "a:power_kw", [(D, 100), (D + 900, 500), (D + 1800, 100)])
    cells(st, "b:power_kw", [(D, 100), (D + 1800, 150)])
    got, *_ = q.group_reduced([("a", ()), ("b", ())], "power_kw", D, D + 3600, 900, 60, "demand")
    assert {t: v[0] for t, v in got.items()} == {D: 200, D + 1800: 250}


def test_cooling_uses_flow_times_dt_at_the_same_moment(tmp_path):
    """前 5 分鐘流量 0、溫差 10，後 10 分鐘流量 1000、溫差 2：平均相乘會變成 667 × 4.7，多算一倍多。"""
    s, st, t0 = setup(tmp_path, [(70, 10, None, None, None)] * 4)
    rows = []
    for k in range(60):
        on = k % 15 >= 5
        rows += [(st.ids[f"CH:{q}"], t0 + k * 60, v) for q, v in (("flow_lpm", 1000 if on else 0), ("water_supply_c", 7), ("water_return_c", 9 if on else 17))]
    st.insert(rows)
    st.rollup(t0, t0 + 3600)
    st.db.commit()
    r = Chillers(Queries(s, st)).report("P1", t0, t0 + 3600)
    assert r["total"]["rth"] == pytest.approx(1000 * 2 / 3 / 60 * 4.186 * 2 / 3.517, rel=.02)
    st.db.close()


def test_temperature_model_finds_the_best_start():
    """每 0.5 度只改善一點點時，也要一路找到真正的起點，不能停在半路。"""
    rnd = random.Random(1)
    rows = [(D + i * DAY, 1000 + 40 * max(0, t - 24) + rnd.gauss(0, 4), False, t) for i, t in enumerate(18 + 14 * (i % 40) / 39 for i in range(80))]
    f = best_fit(rows, True)
    assert "24.0" in f["text"] or "23.5" in f["text"] or "24.5" in f["text"]
    assert math.isfinite(f["error"]([(False, 30.0)] * 30))
    flat = best_fit([(D, 1000 + rnd.gauss(0, 50), False, 20 + i % 10) for i in range(30)], True)
    assert flat["text"] == "每日平均"


def test_virtual_last_needs_readings_from_the_same_time(make):  # noqa: F811
    s, st, q = make(("a", "branch", BOTH), ("b", "branch", BOTH))
    st.virtual = {"v:energy_kwh": Formula({"a:energy_kwh": 1.0, "b:energy_kwh": -1.0}, {})}
    cells(st, "a:energy_kwh", [(D + 900 * i, 100 + i) for i in range(8)])
    cells(st, "b:energy_kwh", [(D + 900 * i, 10) for i in range(5)], end=D + 7200)         # 第二個小時只到一點
    assert st.lasts(["v:energy_kwh"], D, D + 7200, 3600)["v:energy_kwh"] == {D: 93}


def test_new_month_is_listed_after_its_first_quarter(make, monkeypatch):  # noqa: F811
    from meter_ems import monthly
    s, st, q = make(("a", "branch", BOTH))
    cells(st, "a:power_kw", [(1780243200 - 40 * DAY, 1)])
    m = Monthly.__new__(Monthly)
    m.tz, m._first = TZ, lambda: 1780243200 - 40 * DAY                  # 2026-06-01 00:00（台灣）
    at = lambda t: (monkeypatch.setattr(monthly.time, "time", lambda: t), m.months()[0]["month"])[1]
    assert (at(1780243200 + 600), at(1780243200 + 905)) == ("2026-05", "2026-06")


def test_disconnected_meter_counts_as_missing_in_the_tree(make):  # noqa: F811
    s, st, q = make(("m", "main", BOTH), ("a", "branch", BOTH))
    now = int(time.time()) // 900 * 900
    for c in "ma":
        cells(st, f"{c}:energy_kwh", [(now - 900 * i, 100 - i) for i in range(40, 0, -1)])
    st.latest = {f"{c}:{x}": (t, 1.0) for c, t in (("m", time.time()), ("a", time.time() - 20000)) for x in BOTH}
    got = lambda a, b: {n["key"]: n["have"] for n in Tree(q, Figures(q, Analysis(q))).between("meter", a, b)["nodes"]}
    assert sorted(got(now - 7200, now).values())[0] == 0
    assert 0 not in got(now - 14400, now - 7200).values()               # 看以前的期間不受影響


def test_completeness_takes_the_worse_of_power_and_energy(make):  # noqa: F811
    s, st, q = make(("a", "branch", BOTH))
    cells(st, "a:power_kw", [(D + 900 * i, 1) for i in range(96)])
    cells(st, "a:energy_kwh", [(D + 900 * i, i) for i in range(48)], end=D + DAY)
    mean, rows = Quality(q).rate(s.circuits, D, D + DAY)
    assert mean == pytest.approx(.5) and rows[0][2] == DAY // 2
