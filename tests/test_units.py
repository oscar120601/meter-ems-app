"""單位換算、新的量測項目、Modbus 型別，以及水表不會混進用電。常數另外寫在這裡，不從程式匯入。"""
import csv
import io
import math
import re
import struct
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from meter_ems import bacnet, config, snmp, units, wizard
from meter_ems import templates as T
from meter_ems.api import Keys
from meter_ems.finder import hint
from meter_ems.modbus import ModbusTCPClient, ModbusError
from meter_ems.quality import Quality
from meter_ems.quantities import QUANTITIES
from meter_ems.queries import Queries
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.sim import SimSite
from meter_ems.store import Store

# 維度 → {單位代號: 設備顯示 1 的時候要存成多少}
ONE = {
    "power": {"kw": 1, "w": .001, "mw": 1000, "hp": .745699872},
    "reactive": {"kvar": 1, "var": .001, "mvar": 1000},
    "apparent": {"kva": 1, "va": .001, "mva": 1000},
    "energy": {"kwh": 1, "wh": .001, "mwh": 1000, "gwh": 1_000_000},
    "reactive_energy": {"kvarh": 1, "varh": .001, "mvarh": 1000},
    "current": {"a": 1, "ma": .001, "ka": 1000},
    "voltage": {"v": 1, "mv": .001, "kv": 1000},
    "water_flow": {"lpm": 1, "lps": 60, "lph": 1 / 60, "m3h": 16.6666666667, "m3min": 1000, "m3d": .694444444444, "gpm_us": 3.785411784, "gpm_uk": 4.54609, "cfm": 28.316846592},
    "volume": {"m3": 1, "l": .001, "gal_us": .003785411784, "gal_uk": .00454609, "ft3": .028316846592},
    "thermal": {"kw": 1, "w": .001, "mw": 1000, "rt": 3.517, "kcalh": .001163, "mcalh": 1.163, "btuh": .000293071070172, "mbh": .293071070172},
    "heat": {"kwh": 1, "mwh": 1000, "rth": 3.517, "mj": .277777777778, "gj": 277.777777778, "kcal": .001163, "mcal": 1.163, "btu": .000293071070172, "mmbtu": 293.071070172},
    "temperature": {"c": 1, "k": -272.15, "f": -17.2222222222},
    "temp_diff": {"k": 1, "f": .555555555556},
    "air_flow": {"m3h": 1, "m3min": 60, "m3s": 3600, "lps": 3.6, "cfm": 1.69901079552},
    "speed": {"ms": 1, "kmh": .277777777778, "fpm": .00508},
    "pressure": {"kpa": 1, "pa": .001, "hpa": .1, "mpa": 1000, "bar": 100, "mbar": .1, "kgcm2": 98.0665, "mh2o": 9.80665, "mmh2o": .00980665, "mmhg": .133322387415, "psi": 6.89475729317, "inh2o": .24908891},
    "gas_volume": {"m3": 1, "l": .001, "ft3": .028316846592},
    "gas_flow": {"m3h": 1, "lpm": .06, "cfh": .028316846592},
    "normal_volume": {"nm3": 1},
    "normal_flow": {"nm3h": 1, "nlpm": .06},
    "mass": {"kg": 1, "t": 1000, "lb": .45359237},
    "mass_flow": {"kgh": 1, "th": 1000, "lbh": .45359237},
    "oil_volume": {"l": 1, "m3": 1000, "gal_us": 3.785411784, "gal_uk": 4.54609},
    "oil_flow": {"lph": 1, "lpm": 60, "m3h": 1000, "gph_us": 3.785411784},
    "ppm": {"ppm": 1}, "mgl": {"mgl": 1}, "turbidity": {"ntu": 1}, "ph": {"ph": 1}, "rpm": {"rpm": 1}, "none": {"": 1},
    "dust": {"ugm3": 1, "mgm3": 1000},
    "conductivity": {"uscm": 1, "mscm": 1000},
    "percent": {"pct": 1, "ratio": 100},
    "frequency": {"hz": 1, "khz": 1000},
    "hours": {"h": 1, "min": 1 / 60, "s": 1 / 3600},
    "length": {"m": 1, "cm": .01, "mm": .001},
}


def pt(q, proto="mqtt", **d):
    return T.device_points(proto, {q: d}, "測試")[q]


def got(q, raw, **d):
    """設備送出 raw，程式會存成多少。"""
    return T.decode(pt(q, **d), {("{topic}", d.get("path", "")): raw})


# ---------------------------------------------------------------- 單位表
def test_every_unit_has_the_right_factor():
    assert {d: set(us) for d, us in units.UNITS.items()} == {d: set(us) for d, us in ONE.items()}
    for dim, us in ONE.items():
        for uid, want in us.items():
            u = units.UNITS[dim][uid]
            assert u.k + u.add == pytest.approx(want, rel=1e-9), (dim, uid)
            for v in (0, 1, 158.5, 98765.4321):
                assert ((v * u.k + u.add) - u.add) / u.k == pytest.approx(v, rel=1e-6, abs=1e-6), (dim, uid)


def test_every_quantity_has_a_standard_unit():
    for q in QUANTITIES.values():
        s = units.standard(q.dim)
        assert (s.k, s.add, s.name) == (1, 0, q.unit), q.id
        assert q.lo < q.hi and not (q.counter and q.states)
    old = {"power_kw": "kW", "flow_lpm": "LPM", "airflow_cmh": "CMH", "pressure_kpa": "kPa", "temp_c": "°C", "energy_kwh": "kWh", "cooling_kw": "kW", "pf": "", "freq_hz": "Hz"}
    assert {k: QUANTITIES[k].unit for k in old} == old


@pytest.mark.parametrize("text,dim,uid,ask", [
    ("lps", "water_flow", "lps", False), ("L/S", "water_flow", "lps", False), ("公升／秒", "water_flow", "lps", False), ("CMH", "water_flow", "m3h", False),
    ("m³/hr", "water_flow", "m3h", False), ("噸/時", "water_flow", "m3h", False), ("gpm", "water_flow", "gpm_us", True), ("GPM（英制）", "water_flow", "gpm_uk", False),
    ("度", "volume", "m3", False), ("度", "energy", "kwh", False), ("加侖", "volume", "gal_us", True), ("RT", "thermal", "rt", True), ("MBTU", "heat", None, True),
    ("MW", "power", "mw", False), ("mW", "power", None, True), ("mw", "power", None, True), ("ma", "current", None, True), ("mA", "current", "ma", False), ("MA", "current", None, True),
    ("℃", "temperature", "c", False), ("°F", "temperature", "f", False), ("°F", "temp_diff", "f", False), ("kg/cm²", "pressure", "kgcm2", False), ("psi", "water_flow", None, True), ("", "power", "kw", False),
])
def test_other_spellings(text, dim, uid, ask):
    r = units.find(text, dim)
    assert r[0] == uid and bool(r[1]) is ask, r


# ---------------------------------------------------------------- 點位的 unit
def test_unit_is_applied_last():
    assert got("temp_c", 32, unit="f") == pytest.approx(0) and got("temp_c", 212, unit="f") == pytest.approx(100)
    assert got("delta_t_k", 9, unit="f") == pytest.approx(5)                        # 溫差只乘 5/9，不減 32
    assert got("flow_lpm", 1585, unit="gpm_us", scale=.1) == pytest.approx(599.98776776)
    assert got("temp_c", 220, unit="f", scale=.1, add=10) == pytest.approx(0)       # 22.0 ＋ 10 ＝ 32 °F
    assert got("temp_c", -32, unit="f", abs=True) == pytest.approx(0)               # 先取大小，最後才換算
    assert got("flow_lpm", 1e9, unit="lps") is None                                 # 換算後才檢查合理範圍
    assert got("power_kw", 5, scale=2, add=1) == 11                                 # 沒寫 unit 和以前一樣


def test_plus_is_converted_once():
    p = pt("temp_c", path="a", unit="f", plus=[{"path": "b"}])
    assert T.decode(p, {("{topic}", "a"): 30, ("{topic}", "b"): 2}) == pytest.approx(0)       # 兩段先加成 32 °F；各自換算會變成 -17.8
    assert T.decode(p, {("{topic}", "a"): 30}) is None                              # 缺一段就沒有值，不補 0
    with pytest.raises(T.ConfigError, match="plus 裡不能寫 unit"):
        pt("energy_kwh", path="a", plus=[{"path": "b", "unit": "mwh"}])


@pytest.mark.parametrize("q,unit,word", [("flow_lpm", "psi", "gpm_us（GPM（美制））"), ("flow_lpm", "gpm", "美制和英制"), ("power_kw", "mW", "大小寫"), ("pf", "kw", "沒有單位")])
def test_wrong_unit_is_refused(q, unit, word):
    with pytest.raises(T.ConfigError) as e:
        pt(q, unit=unit)
    assert word in str(e.value) and QUANTITIES[q].name in str(e.value)


def test_two_sensors_of_the_same_kind_fit_one_circuit():
    assert {"supply_air_c", "return_air_c", "mixed_air_c", "outdoor_air_c", "setpoint_c", "cw_supply_c", "cw_return_c", "delta_t_k"} <= set(QUANTITIES)


# ---------------------------------------------------------------- Modbus 型別
def reg(t, order="ABCD", **kw):
    return pt("calc", "modbus-tcp", address=10, type=t, word_order=order, **kw)


def mem(words):
    return {(3, 10 + i): w for i, w in enumerate(words)}


@pytest.mark.parametrize("order", ["ABCD", "CDAB", "BADC", "DCBA"])
@pytest.mark.parametrize("t,fmt,v", [("u32", ">I", 0x01020304), ("i32", ">i", -70000), ("f32", ">f", 12.5), ("u64", ">Q", 0x0000000102030405), ("i64", ">q", -5_000_000_000), ("f64", ">d", -1234.0625)])
def test_types_and_word_orders(t, fmt, v, order):
    raw = struct.pack(fmt, v)
    words = [raw[i:i + 2] for i in range(0, len(raw), 2)]
    if order in ("CDAB", "DCBA"):
        words = words[::-1]
    if order in ("BADC", "DCBA"):
        words = [w[::-1] for w in words]
    m = mem([int.from_bytes(w, "big") for w in words])
    assert T.decode(reg(t, order), m) == v
    assert T.encode_reg(reg(t, order).regs[0], v) == list(m.values())               # 模擬電表寫的和讀的要一致


def test_dcba_example():
    """12.5 是 41 48 00 00，全部倒過來就是 00 00 48 41。"""
    assert [T.decode(reg("f32", o), mem(w)) for o, w in (("ABCD", [0x4148, 0]), ("CDAB", [0, 0x4148]), ("BADC", [0x4841, 0]), ("DCBA", [0, 0x4841]))] == [12.5] * 4


@pytest.mark.parametrize("order", ["ABCD", "CDAB", "BADC", "DCBA"])
def test_16_bit_ignores_word_order(order):
    assert T.decode(reg("u16", order), mem([0x1234])) == 0x1234 and T.decode(reg("i16", order), mem([0xFFFE])) == -2
    assert T.decode(reg("bcd16", order), mem([0x1234])) == 1234


def test_bad_values_are_not_stored():
    assert T.decode(reg("bcd32"), mem([0x1234, 0x5678])) == 12345678 and T.decode(reg("bcd32", "CDAB"), mem([0x5678, 0x1234])) == 12345678
    assert T.decode(reg("bcd16"), mem([0x12A4])) is None                            # 不是 BCD
    for v in (math.nan, math.inf, -math.inf):
        w = struct.unpack(">4H", struct.pack(">d", v))
        assert T.decode(reg("f64"), mem(w)) is None
    p = pt("humidity_pct", "modbus-tcp", address=10, type="u16")
    assert T.decode(p, mem([101])) is None and T.decode(p, mem([100])) == 100


def test_bits_only_with_function_1_and_2():
    p = pt("run_state", "modbus-tcp", address=7, function=1)
    assert p.regs[0].type == "bit" and T.decode(p, {(1, 7): 1}) == 1 and T.decode(p, {(1, 7): 0}) == 0
    for bad in ({"function": 1, "type": "u16"}, {"function": 3, "type": "bit"}, {"function": 5}, {"function": 6, "type": "u16"}, {"function": 16, "type": "u16"}):
        with pytest.raises(T.ConfigError, match="function"):
            pt("run_state", "modbus-tcp", address=7, **bad)


def test_client_never_writes():
    c = ModbusTCPClient("127.0.0.1", 9)
    for fn in (0, 5, 6, 15, 16, 22, 23):
        with pytest.raises((ValueError, ModbusError)):
            c.read(1, fn, 0, 1)
    src = (Path(T.__file__).parent / "modbus.py").read_text(encoding="utf-8")
    assert "in (1, 2, 3, 4)" in src and not re.search(r"def write|\b0x(05|06|0F|10)\b", src)


# ---------------------------------------------------------------- 從模擬設備走到畫面
def water_site(water=None):
    dev = [{"id": "M", "line": "L", "unit": 1, "template": "dpm-c530", "name": "總表", "role": "main"},
           {"id": "A", "line": "L", "unit": 2, "template": "dpm-c530", "name": "照明", "category": "照明"}]
    if water is not None:
        dev.append({"id": "W", "line": "L", "unit": 3, "template": "my-water", "name": "水表", "category": "照明", **water})
    return {"site": {"name": "測試", "contract_kw": 100, "tariff": {"plan": "hv3"}}, "lines": [{"id": "L", "host": "x", "port": 502, "interval_s": 60, "slow_interval_s": 60}], "devices": dev}


WATER = {"id": "my-water", "name": "英制水表", "points": {
    "flow_lpm": {"address": 10, "type": "f32", "word_order": "DCBA", "unit": "gpm_us"},
    "water_m3": {"address": 20, "type": "u64", "word_order": "CDAB", "scale": .1, "unit": "gal_us"},
    "water_temp_c": {"address": 30, "type": "i16", "scale": .1, "unit": "f"},
    "run_state": {"function": 2, "address": 3}}}


@pytest.fixture
def tpl(tmp_path):
    d = tmp_path / "templates"
    d.mkdir()
    (d / "w.yaml").write_text(yaml.safe_dump(WATER), encoding="utf-8")
    return d


def test_read_from_simulated_water_meter(tpl):
    s = config.parse(water_site({}), tpl)
    x = SimSite(s)
    at = x.start()
    try:
        c = ModbusTCPClient(*at["L"])
        pts = s.circuits[-1].points
        m = {}
        for b in T.plan_blocks([r for p in pts.values() for r in p.regs], 8):
            m.update({(b.function, b.start + i): v for i, v in enumerate(c.read(3, b.function, b.start, b.count))})
        v = {q: T.decode(p, m) for q, p in pts.items()}
        raw = T.decode_reg(pts["flow_lpm"].regs[0], [m[(3, 10)], m[(3, 11)]])
        c.close()
    finally:
        x.stop()
    assert all(a is not None for a in v.values()), v
    assert v["flow_lpm"] == pytest.approx(raw * 3.785411784) and 0 < v["water_temp_c"] < 60 and v["run_state"] in (0, 1)


T0 = int(time.time()) // 86400 * 86400 - 2 * 86400 - 8 * 3600                       # 台灣時間前天 00:00


@pytest.fixture
def plant(tmp_path, tpl):
    """總表 20 kW、照明 6 kW，水表一小時走 2 m³；回傳有水表和沒有水表兩套。"""
    made = []

    def make(water, more=()):
        s = config.parse(water_site(water), tpl)
        st = Store(tmp_path / f"{len(made)}.db")
        made.append(st)
        st.register(s.point_ids())
        n = range(-3600, 86400 + 60, 60)
        put(st, "M:power_kw", [(T0 + t, 20) for t in n]), put(st, "A:power_kw", [(T0 + t, 6) for t in n])
        put(st, "M:energy_kwh", [(T0 + t, 1000 + 20 * t / 3600) for t in n]), put(st, "A:energy_kwh", [(T0 + t, 500 + 6 * t / 3600) for t in n])
        if water is not None:
            put(st, "W:water_m3", [(T0 + t, 300 + 2 * t / 3600) for t in n]), put(st, "W:run_state", [(T0 + t, 1 if t % 3600 < 900 else 0) for t in n])
        for pid, rows in more:
            put(st, pid, rows)
        st.maintain(time.time())
        return s, st, TestClient(create_app(s, st, Collector(s, st)), headers={"X-EMS": "1"})
    yield make
    for st in made:
        st.db.close()


def put(st, pid, rows):
    st.insert([(st.ids[pid], t, v) for t, v in rows])


def test_water_usage_and_electricity_stay_apart(plant):
    s, st, c = plant({})
    _, _, dry = plant(None)
    assert [x.role for x in s.circuits] == ["main", "branch", "info"]               # 水表不算用電
    day = {"from": T0, "to": T0 + 86400}
    u = lambda cl, key, **kw: sum(r[1] or 0 for r in cl.get("/api/usage", params={"key": key, "bucket": "hour", **day, **kw}).json()["series"][0]["points"])
    assert u(c, "W", quantity="water_m3") == pytest.approx(48, abs=.1)
    assert u(c, "total") == pytest.approx(480, abs=.5) == u(dry, "total")            # 舊網址不帶代號仍是正向電能
    assert u(c, "cat.照明") == pytest.approx(u(dry, "cat.照明")) == pytest.approx(144, abs=.5)
    for bad in ({"key": "total", "quantity": "water_m3"}, {"key": "cat.照明", "quantity": "water_m3"}, {"key": "A", "quantity": "water_m3"}, {"key": "W", "quantity": "flow_lpm"}, {"key": "W", "quantity": "x"}):
        assert c.get("/api/usage", params={"bucket": "hour", **day, **bad}).status_code == 400
    month = time.strftime("%Y-%m", time.gmtime(T0 + 8 * 3600))
    for path, keys in (("/api/overview", ("power_kw", "today_kwh", "month_kwh", "demand_kw", "co2_t")), (f"/api/cost/month?month={month}", ("max_kw", "days", "fees", "energy", "total")),
                       (f"/api/tree?from={T0}&to={T0 + 86400}", ("total", "nodes")), (f"/api/tree?view=feeder&from={T0}&to={T0 + 86400}", ("total", "nodes"))):
        x, y = c.get(path), dry.get(path)
        assert (x.status_code, y.status_code) == (200, 200), (path, x.text)
        x, y = x.json(), y.json()
        assert set(keys) & set(x) and flat(x if "cost" in path else {k: x.get(k) for k in keys}) == flat(y if "cost" in path else {k: y.get(k) for k in keys}), path


def flat(x):
    """只比數字：同樣的兩個案場，差別只在有沒有水表。"""
    return x if not isinstance(x, (dict, list, float)) else round(x, 2) if isinstance(x, float) else [flat(v) for v in x] if isinstance(x, list) else {k: flat(v) for k, v in x.items()}


def test_water_in_export_and_api(plant, tmp_path):
    s, st, c = plant({})
    r = c.get("/api/export", params={"circuit": ["W"], "quantity": ["water_m3"], "from": T0, "to": T0 + 7200, "bucket": 3600})
    text = [x for ws in load_workbook(io.BytesIO(r.content)) for row in ws.iter_rows(values_only=True) for x in row]
    assert any("用水量" in str(x) and "m³" in str(x) for x in text) and not any("反向電量" in str(x) for x in text)
    key = Keys(tmp_path).add("測試")
    api = TestClient(create_app(s, st, Collector(s, st)), headers={"Authorization": f"Bearer {key}"})
    if api.get("/api/v1/points").status_code != 200:
        pytest.fail("API 金鑰沒有生效")
    t = {"from": T0, "to": T0 + 7200, "bucket": 3600}
    rows = api.get("/api/v1/energy", params={**t, "quantity": "water_m3"}).json()
    rows = rows.get("data", rows) if isinstance(rows, dict) else rows
    assert {(x["circuit"], x["quantity"], x["unit"]) for x in rows} == {("W", "water_m3", "m³")} and sum(x["value"] for x in rows) == pytest.approx(4, abs=.05)
    old = list(csv.DictReader(io.StringIO(api.get("/api/v1/energy", params={**t, "format": "csv"}).text.lstrip("\ufeff"))))
    assert "kwh" in old[0] and "quantity" not in old[0] and {x["circuit"] for x in old} == {"M", "A"}       # 沒寫 quantity 就和以前一樣
    assert api.get("/api/v1/energy", params={**t, "quantity": "flow_lpm"}).status_code == 400


def test_water_meter_change_and_no_spike(plant):
    t = T0 + 90000
    fast = [(t + 60 * i, 9000 + 5000 * i) for i in range(10)]                       # 走得再快也不能用功率判斷暴增
    s, st, _ = plant({}, [("W:water_m3", fast)])
    qa = Quality(Queries(s, st), clock=lambda: t + 7200)
    assert [x for x in qa.steps(T0, t + 600) if x["pid"] == "W:water_m3"] == []
    s, st, _ = plant({}, [("W:water_m3", fast + [(t + 1200 + 60 * i, 3 + i) for i in range(10)])])          # 換了一支新表
    qa = Quality(Queries(s, st), clock=lambda: t + 7200)
    d = [x for x in qa.steps(T0, t + 3600) if x["pid"] == "W:water_m3"]
    assert [x["kind"] for x in d] == ["drop"]
    qa.add("W:water_m3", t + 900, "change", 54010, 0, "換水表", "oscar")
    assert [x for x in qa.steps(T0, t + 3600) if x["pid"] == "W:water_m3"] == []
    assert st.energy(["W:water_m3"], t, t + 3600)["W:water_m3"] == pytest.approx(54010 - 9000 + 12, rel=.2)


def test_pump_with_power_and_water(tmp_path):
    """同一個迴路又有功率又有水量：水量的度數不能拿功率當上限。"""
    s = config.parse({"site": {"name": "測試"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                      "devices": [{"id": "P", "line": "L", "topic": "p", "points": {"power_kw": {"path": "p"}, "water_m3": {"path": "w"}, "energy_kwh": {"path": "e"}}}]})
    st = Store(tmp_path / "p.db")
    st.register(s.point_ids())
    n = range(0, 7200, 60)
    put(st, "P:power_kw", [(T0 + t, 1) for t in n]), put(st, "P:water_m3", [(T0 + t, 100 + t) for t in n]), put(st, "P:energy_kwh", [(T0 + t, 100 + t) for t in n])
    st.maintain(time.time())
    got = {x["pid"] for x in Quality(Queries(s, st), clock=lambda: T0 + 9000).steps(T0, T0 + 7200)}
    st.db.close()
    assert got == {"P:energy_kwh"}


def test_electric_spike_is_still_found(plant):
    t = T0 + 90000
    s, st, _ = plant({}, [("A:energy_kwh", [(t + 60 * i, 50000 + i / 10) for i in range(30)])])
    kinds = [x["kind"] for x in Quality(Queries(s, st), clock=lambda: t + 7200).steps(T0, t + 3600) if x["pid"] == "A:energy_kwh"]
    assert kinds and "drop" not in kinds


def test_old_files_read_the_same():
    s = config.load(Path(__file__).parent.parent / "sites" / "demo.yaml")
    assert all((p.k, p.shift) == (1, 0) for c in s.circuits for p in c.points.values() if c.id != "WTR1")
    for t in T.load_dir(T.BUILTIN_DIR).values():
        assert all((p.k, p.shift) == (1, 0) for p in t.points.values()), t.id


# ---------------------------------------------------------------- 掃描到的單位
def test_bacnet_units():
    pairs = {"liters-per-second": ("flow_lpm", "lps"), "degrees-fahrenheit": ("temp_c", "f"), "kilowatt-hours": ("energy_kwh", "kwh"), "pounds-force-per-square-inch": ("pressure_kpa", "psi")}
    assert {k: bacnet.UNITS[k] for k in pairs} == pairs
    for k, (q, uid) in bacnet.UNITS.items():
        assert uid in units.UNITS[QUANTITIES[q].dim], k


def test_snmp_file_with_and_without_the_new_column(tmp_path):
    """舊版掃描存的檔案沒有「換算單位」，scale 已經含單位，要照舊讀。"""
    base = {"設備位址": "10.0.0.5", "設備名稱": "UPS", "OID": "1.3.6.1.2.1.33.1.4.4.1.4.1", "說明": "", "目前值": "4200", "單位": "W", "量測代號": "power_kw", "迴路名稱": "", "分類": "", "樓層": ""}
    base["迴路名稱"] = "UPS 輸出"
    for extra in ({"scale": "0.001"}, {"scale": "", "換算單位": "w"}):
        row, f = base | extra, tmp_path / "scan.csv"
        with open(f, "w", encoding="utf-8-sig", newline="") as h:
            w = csv.DictWriter(h, list(row))
            w.writeheader()
            w.writerow(row)
        d, notes = snmp.site_from_scan(f, "測試")
        assert not notes, notes
        c = config.parse(d).circuits[0]
        assert T.decode(c.points["power_kw"], {"1.3.6.1.2.1.33.1.4.4.1.4.1": 4200}) == pytest.approx(4.2)
    assert snmp.unit_id("0.1 V", "voltage_a") == "" and snmp.unit_id("W", "power_kw") == "w"


@pytest.mark.parametrize("name,q,uid", [("flow_gpm", "flow_lpm", "gpm_us"), ("water_total_m3", "water_m3", "m3"), ("chw_supply_temp_f", "water_supply_c", "f")])
def test_names_in_payload(name, q, uid):
    h = hint(name)
    assert h and h["q"] == q and h.get("uid") == uid, h


# ---------------------------------------------------------------- 精靈：只有度數的表
def test_energy_only_meter_keeps_the_role_shown(tmp_path):
    f = tmp_path / "site.yaml"
    f.write_text("site: {name: 甲}\nlines: [{id: Q, protocol: mqtt, host: 10.0.0.9}]\ndevices:\n- {id: old, line: Q, topic: o, points: {energy_kwh: {path: e}}}\n", encoding="utf-8")
    w = wizard.Wizard(f, config.load(f), SimpleNamespace(workers=[]), SimpleNamespace(note=lambda *a, **k: None))
    d = w.load()
    assert d["devices"][0]["circuits"][0]["role_now"] == "info"                                    # 畫面顯示程式實際採用的角色
    add = [{"id": i, "line": "Q", "circuits": [{"id": i, "topic": i, "name": i, "points": {q: {"path": "e", "unit": u}}}]} for i, q, u in (("new", "energy_kwh", "mwh"), ("wat", "water_m3", ""))]
    site = {k: v for k, v in d["site"].items() if v not in (None, "")}
    w.save(wizard.Save(rev=d["rev"], site=site, lines=d["lines"], devices=d["devices"] + add), "oscar")
    out = yaml.safe_load(f.read_text(encoding="utf-8"))["devices"]
    assert [x.get("role") for x in out] == [None, "branch", None]                   # 舊的不動，水表不算用電
    assert out[1]["points"]["energy_kwh"] == {"path": "e", "unit": "mwh"} and "unit" not in out[2]["points"]["water_m3"] and "role_now" not in out[0]
    assert [c.role for c in config.load(f).circuits] == ["info", "branch", "info"]
