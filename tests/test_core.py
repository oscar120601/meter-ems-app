"""解碼、合併讀取、防塞車排程、歷史資料庫與匯入。時間用假時鐘，不必真的等。"""
import sqlite3
import struct

import pytest

from meter_ems import config, importers, templates as T
from meter_ems.modbus import ModbusError
from meter_ems.queries import Queries
from meter_ems.scheduler import PROBE_S, LineWorker, make_jobs
from meter_ems.store import Store

DAY = 1_767_225_600 - 8 * 3600       # 台灣時間某天 00:00


def site(n=2, template="dpm-c530", extra=None, **line):
    """預設長短週期相同，一台 C530 一輪就是一次讀取。"""
    d = {"site": {"name": "測試", "contract_kw": 100},
         "lines": [{"id": "L", "host": "x", "port": 502, "interval_s": 60, "slow_interval_s": 60, **line}],
         "devices": [{"id": f"m{i}", "line": "L", "unit": i, "template": template, "category": "照明", **(extra or {})}
                     for i in range(1, n + 1)]}
    return config.parse(d)


class Bus:
    """假閘道器：每次讀取花 0.2 秒，沒回應花 1.5 秒。"""

    def __init__(self):
        self.now, self.log = 1000.0, []
        self.dead, self.refuse, self.gateway_down = set(), None, False

    def read(self, unit, fn, start, count):
        self.log.append((self.now, unit, fn, start, count))
        if self.gateway_down:
            raise ModbusError("連不到", "connect")
        if unit in self.dead:
            self.now += 1.5
            raise ModbusError("沒回應", "timeout")
        self.now += 0.2
        if self.refuse and self.refuse(start, count):
            raise ModbusError("位址不存在", "exception", 2)
        return [0] * count

    def close(self):
        pass


def worker(s, bus):
    out = []
    w = LineWorker(s.lines[0], s.devices, lambda t, v: out.append((t, v)), bus, lambda: bus.now, lambda x: None)
    return w, out


def drive(w, bus, seconds):
    end = bus.now + seconds
    while bus.now < end:
        wait = w.step()
        bus.now += min(wait, max(0, end - bus.now) + 1e-6)


# ---------------------------------------------------------------- 範本
def f32(v, cdab=False):
    hi, lo = struct.unpack(">HH", struct.pack(">f", v))
    return [lo, hi] if cdab else [hi, lo]


def test_decode_word_order_scale_and_sign():
    t = T.load_dir(T.BUILTIN_DIR)
    mem = {(3, 0x144 + i): w for i, w in enumerate(f32(12.5, True))}
    assert T.decode(t["dpm-c530"].points["power_kw"], mem) == 12.5
    pts = t["dpm-ma3222"].channel_points(5)                  # A5：第二組第 2 顆
    assert pts["power_kw"].regs[0].address == 0x1700 + 8 + 2
    assert T.decode(pts["power_kw"], {(3, 0x170A): 0xFFFF, (3, 0x170B): 0xFC18}) == -1.0
    pm = t["powermonitor-1000"].points
    mem = {(4, a + i): w for a, v in ((408, 2.0), (410, 345.0), (306, -92.0)) for i, w in enumerate(f32(v))}
    assert T.decode(pm["energy_kwh"], mem) == 2_000_345
    assert T.decode(pm["pf"], mem) == pytest.approx(0.92)


def test_decode_rejects_nan_and_out_of_range():
    p = T.load_dir(T.BUILTIN_DIR)["dpm-c530"].points["power_kw"]
    for w in ([0, 0x7FC0], [0, 0x7F00]):
        assert T.decode(p, {(3, 0x144): w[0], (3, 0x145): w[1]}) is None
    assert T.decode(p, {}) is None


def test_three_phase_channel_reads_group_total():
    t = T.load_dir(T.BUILTIN_DIR)["dpm-ma3222"]
    assert t.channel_points(4, True)["power_kw"].regs[0].address == 0x1700 + 8 + 6
    with pytest.raises(T.ConfigError):
        t.channel_points(5, True)


def test_c530_reads_are_merged():
    s = site(1, slow_interval_s=300)
    fast, slow = make_jobs(s.lines[0], s.devices)
    assert [(r.block.start, r.block.count) for r in fast.reads] == [(0x100, 78)]      # 電壓電流功率一次讀完
    assert [(r.block.start, r.block.count) for r in slow.reads] == [(0x15C, 4)]       # 電能走長週期
    assert "m1:freq_hz" in [p for p, _ in fast.points]                               # 順路的慢點位不另外問
    s = site(1)
    assert [(r.block.start, r.block.count) for j in make_jobs(s.lines[0], s.devices) for r in j.reads] == [(0x100, 96)]


@pytest.mark.parametrize("change,word", [
    ({"devices": []}, "沒有任何設備"),
    ({"lines": [{"id": "L", "host": "x", "protocol": "profinet"}]}, "還不支援"),
    ({"lines": [{"id": "L", "host": "x"}, {"id": "K", "host": "x"}]}, "重複"),
    ({"devices": [{"id": "a", "line": "L", "unit": 1, "template": "nope"}]}, "找不到電表範本"),
    ({"devices": [{"id": i, "line": "L", "unit": 1, "template": "dpm-c530"} for i in "ab"]}, "設備位址"),
])
def test_config_errors_are_readable(change, word):
    d = {"lines": [{"id": "L", "host": "x"}], "devices": [{"id": "a", "line": "L", "unit": 1, "template": "dpm-c530"}]}
    with pytest.raises(T.ConfigError, match=word):
        config.parse({**d, **change})


# ---------------------------------------------------------------- 防塞車
def test_reads_each_meter_once_per_interval():
    bus = Bus()
    w, out = worker(site(3), bus)
    drive(w, bus, 599)
    assert len(bus.log) == 30 and w.skipped == 0


def test_dead_meter_is_probed_rarely_and_recovers():
    bus = Bus()
    bus.dead = {2}
    w, out = worker(site(3), bus)
    drive(w, bus, 3600)
    n = sum(u == 2 for _, u, *_ in bus.log)
    assert w.health["m2"].state == "offline"
    assert n <= 4 + 3600 / PROBE_S                          # 原本會問 60 次以上
    assert sum(u == 1 for _, u, *_ in bus.log) == 60        # 其他電表照常
    bus.dead = set()
    drive(w, bus, PROBE_S + 61)
    assert w.health["m2"].state == "ok"


def test_overloaded_line_skips_instead_of_piling_up():
    bus = Bus()
    s = site(10, interval_s=1, slow_interval_s=1)            # 一輪要 2 秒，週期只有 1 秒
    w, _ = worker(s, bus)
    assert w.estimate["load"] > 0.6 and w.estimate["suggest_s"]
    drive(w, bus, 100)
    assert w.skipped > 300
    per = [sum(u == i for _, u, *_ in bus.log) for i in range(1, 11)]
    assert max(per) - min(per) <= 2                         # 大家輪流，沒有電表被餓死
    assert all(bus.now - j.due < 2.5 for j in w.jobs)       # 沒有累積舊工作


def test_refused_block_is_split_and_remembered():
    bus = Bus()
    bus.refuse = lambda a, n: a <= 0x14C < a + n            # 不支援無效功率
    w, out = worker(site(1), bus)
    drive(w, bus, 59)
    got = dict(out[0][1])
    assert "m1:reactive_kvar" not in got and "m1:power_kw" in got and "m1:energy_kwh" in got
    assert len(w.health["m1"].unsupported) == 1
    before = len(bus.log)
    drive(w, bus, 60)
    assert len(bus.log) - before == len(w.jobs[0].reads)    # 第二輪直接用拆好的讀法


def test_gateway_down_backs_off_without_blaming_meters():
    bus = Bus()
    bus.gateway_down = True
    w, _ = worker(site(3), bus)
    drive(w, bus, 600)
    assert len(bus.log) < 20
    assert {d["state"] for d in w.device_status()} == {"line_down"}
    bus.gateway_down = False
    drive(w, bus, 65)
    assert {d["state"] for d in w.device_status()} == {"ok"}


def test_clock_set_back_does_not_stall():
    bus = Bus()
    bus.now = 100_000
    w, out = worker(site(1), bus)
    drive(w, bus, 120)
    bus.now -= 7200
    n = len(out)
    drive(w, bus, 120)
    assert len(out) - n >= 2


# ---------------------------------------------------------------- 資料庫
@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "a.db", raw_days=2)
    yield s
    s.close()


def test_rollup_series_and_retention(store):
    store.register(["a:power_kw"])
    i = store.ids["a:power_kw"]
    store.insert([(i, DAY + k * 60, float(k % 15)) for k in range(5 * 1440)])
    store.maintain(DAY + 5 * 86400 + 10)
    first = lambda: store.db.execute("select min(ts) from sample").fetchone()[0]
    assert first() == DAY                       # 剛開機：主機時鐘可能不準，先不大量刪除
    store.born -= 90000
    store.maintain(DAY + 5 * 86400 + 910)
    assert first() >= DAY + 3 * 86400
    s = store.series(["a:power_kw"], DAY, DAY + 86400, 900)["a:power_kw"]
    assert len(s) == 96 and s[DAY] == (7.0, 0.0, 14.0)
    day = store.series(["a:power_kw"], DAY, DAY + 5 * 86400, 86400, 8 * 3600)["a:power_kw"]
    assert sorted(day) == [DAY + k * 86400 for k in range(5)]


def test_energy_survives_reset_and_gap(store):
    store.register(["a:energy_kwh"])
    i = store.ids["a:energy_kwh"]
    vals = [(-600, 100), (600, 101), (1200, 103), (1800, 0), (2400, 2), (9000, 8)]   # 中間歸零、又斷線一陣子
    store.insert([(i, DAY + t, v) for t, v in vals[:1]])
    store.maintain(DAY + 10)
    store.insert([(i, DAY + t, v) for t, v in vals[1:]])
    kwh = lambda: store.energy(["a:energy_kwh"], DAY, DAY + 86400)["a:energy_kwh"]
    assert kwh() == pytest.approx(1 + 2 + 2 + 6)
    store.maintain(DAY + 90000)
    assert kwh() == pytest.approx(1 + 2 + 6)                # 彙總後，歸零那 15 分鐘內的 2 度算不出來，但不會變負或暴增


def test_failed_write_is_retried(store, monkeypatch):
    store.register(["a:power_kw"])
    store.sink(DAY, [("a:power_kw", 1.0)])
    real = store.insert
    monkeypatch.setattr(store, "insert", lambda rows: (_ for _ in ()).throw(sqlite3.OperationalError("disk full")))
    with pytest.raises(sqlite3.Error):
        store.flush()
    monkeypatch.setattr(store, "insert", real)
    assert store.flush() == 1


def test_group_sum_has_no_false_dips(store, monkeypatch):
    s = site(3)
    store.register(s.point_ids())
    rows = []
    for n in range(1, 4):                                   # 每 60 秒一筆，時間會漂 ±8 秒
        for k in range(180):
            rows.append((store.ids[f"m{n}:power_kw"], DAY + k * 60 + (k * 7 * n) % 17, 10.0))
    store.insert(rows)
    monkeypatch.setattr("time.time", lambda: DAY + 180 * 60)
    r = Queries(s, store).series(["total:power_kw"], DAY, DAY + 180 * 60)
    assert {round(p[1], 6) for p in r["series"][0]["points"]} == {30.0}
    assert not r["series"][0]["partial"]


def test_missing_meter_is_flagged(store, monkeypatch):
    s = site(2)
    store.register(s.point_ids())
    store.insert([(store.ids["m1:power_kw"], DAY + k * 60, 10.0) for k in range(60)])
    monkeypatch.setattr("time.time", lambda: DAY + 3600)
    assert Queries(s, store).series(["total:power_kw"], DAY, DAY + 3600)["series"][0]["partial"]


# ---------------------------------------------------------------- 匯入
def test_import_longterm(store, tmp_path):
    s = site(1, extra={"source_key": "GW-01/P1/ID1"})
    store.register(s.point_ids())
    f = tmp_path / "samples.csv"
    f.write_text("時間,key,通訊,kW,PF,Hz,kWh,I,Ia\n2026-01-01 00:00:10,GW-01/P1/ID1,OK,5.5,0.9,60,100,9,8\n"
                 "2026-01-01 00:01:10,GW-01/P1/ID1,逾時,,,,,,\n2026-01-01 00:02:10,GW-09/P1/ID1,OK,1,1,60,1,1,1\n", encoding="utf-8-sig")
    r = importers.import_longterm(s, store, f)
    assert (r["rows"], r["imported"], r["unknown"]) == (3, 1, ["GW-09/P1/ID1"])
    got = store.series(["m1:power_kw", "m1:current_avg"], DAY, DAY + 900, 900)
    assert list(got["m1:power_kw"].values())[0][0] == 5.5 and not got["m1:current_avg"]


def test_site_from_table(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text("轉換器編號,Port,站號,電表型號,分路編號,迴路名稱,樓層,錶箱編號,多迴路通道\n"
                 "GW-01,1,3,DPM-C530A,L1,走廊照明,1F,A,\nGW-01,1,4,DPM-MA3222,P1,插座,1F,A,1-5\nGW-01,1,5,ABC,X,未知,1F,A,\n", encoding="utf-8")
    with pytest.raises(T.ConfigError, match="GW-01"):
        importers.site_from_table(f, "x")
    d, notes = importers.site_from_table(f, "x", {"GW-01": "10.0.0.1"})
    s = config.parse(d)
    assert [c.category for c in s.circuits] == ["照明", "插座"] and len(notes) == 1 and "ABC" in notes[0]
    assert s.circuits[1].source_key == "GW-01/P1/ID4-5"
