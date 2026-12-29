"""異常判讀、下班與假日用電、節能前後比較、匯出：用已知答案的資料核對。"""
import io
import random
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.analysis import Analysis, best_fit
from meter_ems.queries import Queries
from meter_ems.server import create_app
from meter_ems.store import Store

DAY, B = 86400, 900
PTS = ["power_kw", "power_a_kw", "power_b_kw", "power_c_kw", "current_a", "current_b", "current_c", "voltage_a", "voltage_b", "voltage_c", "energy_kwh", "energy_rev_kwh"]
NORMAL = dict(power_kw=6, power_a_kw=2, power_b_kw=2, power_c_kw=2, current_a=10, current_b=11, current_c=12, voltage_a=220, voltage_b=221, voltage_c=219)


def make(tmp_path, ids, site=None, points=None, **circuit):
    d = {"site": {"utc_offset_h": 8, **(site or {})}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
         "devices": [{"id": i, "line": "L", "topic": i, "name": f"迴路{i}", "category": "照明", "points": {q: {"path": q} for q in (points or PTS)}, **circuit.get(i, {})} for i in ids]}
    s = config.parse(d)
    st = Store(tmp_path / "a.db")
    st.register(s.point_ids())
    return s, st, Queries(s, st)


def put(st, pid, rows):
    """rows：[(時間, 平均, 最低, 最高, 最後)]"""
    st.db.executemany("insert or replace into agg15 values(?,?,?,?,?,?,15)", [(st.ids[pid], t, a, lo, hi, last) for t, a, lo, hi, last in rows])
    st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(int(time.time()) // B * B),))
    st.db.commit()


def fill(st, cid, values, kwh_scale=1.0, rev=0.0, hours=26, noise=.03, until=0):
    """寫入最近一天的 15 分鐘資料。values 可以是固定值，或 函式(第幾格) → 值；第 0 格最舊。"""
    end = int(time.time()) // B * B
    n = hours * 4
    rnd = random.Random(1)
    e = {"energy_kwh": 1000.0, "energy_rev_kwh": 5.0}
    vals = {**NORMAL, **values}
    rows = {q: [] for q in [*vals, *e]}
    for i in range(n - until):
        t = end - (n - i) * B
        now = {q: (v(i) if callable(v) else v) for q, v in vals.items()}
        for q, v in now.items():
            if v is not None:
                a, lo, hi = v * (1 + noise * rnd.random()), v * (1 - noise * rnd.random()), v * (1 + noise * (1 + rnd.random()))
                rows[q].append((t, a, min(lo, a), max(hi, a), a))
        e["energy_kwh"] += max(0, now["power_kw"] or 0) / 4 * kwh_scale
        e["energy_rev_kwh"] += rev
        for q, v in e.items():
            rows[q].append((t, v, v, v, v))
    for q, r in rows.items():
        put(st, f"{cid}:{q}", r)


def found(q, cid="a", states=()):
    return {x["title"] for x in Analysis(q, lambda: list(states)).issues()["issues"] if x["circuit"] == cid}


# ---------------------------------------------------------------- 異常判讀
HALF = 26 * 4 - 8                   # 最近 2 小時之前
CASES = [
    ("正常", {}, {}, set()),
    ("功因低但接線正確", dict(power_kw=3.6, power_a_kw=1.2, power_b_kw=1.2, power_c_kw=1.2), {}, set()),
    ("S 相反向", dict(power_kw=2, power_b_kw=-2), dict(rev=.5, kwh_scale=1.0), {"S 相功率是負的", "反向電能在增加"}),
    ("總功率負", dict(power_kw=-6, power_a_kw=-2, power_b_kw=-2, power_c_kw=-2), {}, {"總功率是負的"}),
    ("已經改好 2 小時半", dict(power_b_kw=lambda i: -2 if i < HALF - 2 else 2), {}, set()),
    ("剛剛才壞", dict(power_b_kw=lambda i: 2 if i < HALF else -2), {}, set()),
    ("缺相", dict(power_c_kw=0, current_c=0, power_kw=4), {}, {"T 相沒有電流"}),
    ("缺電壓", dict(voltage_a=3, power_a_kw=0, power_kw=4), {}, {"R 相電壓偏低"}),
    ("錯相", dict(power_kw=.3, power_a_kw=.1, power_b_kw=.1, power_c_kw=.1), {}, {"R、S、T 相功因很低"}),
    # 以下幾種取自台大 12/08、12/09 現場記錄的實際數值
    ("R 相配錯電壓", dict(power_kw=2.41, power_a_kw=.19, power_b_kw=.73, power_c_kw=1.49, current_a=4.5, current_b=4.2, current_c=7.2), {}, {"R 相功因很低"}),
    ("三相設備一相正常兩相錯", dict(power_kw=4.69, power_a_kw=2.28, power_b_kw=1.23, power_c_kw=1.17, current_a=11.4, current_b=11.4, current_c=12), {}, {"S、T 相功因很低"}),
    ("各相照明不同不算錯", dict(power_kw=2.85, power_a_kw=.395, power_b_kw=1.2, power_c_kw=1.26, current_a=5.8, current_b=9.1, current_c=7.8), {}, set()),
    ("很小的一相不算錯", dict(power_kw=8.6, power_a_kw=4.2, power_b_kw=4.3, power_c_kw=.12, current_a=21.8, current_b=22.8, current_c=1.4), {}, set()),
    ("各相有功率但總功率是零", dict(power_kw=0, power_a_kw=.52, power_b_kw=.58, power_c_kw=0, current_a=2.6, current_b=2.9, current_c=0), {}, {"T 相沒有電流", "總功率和各相對不上"}),
    ("倍率錯", {}, dict(kwh_scale=.1), {"度數和功率對不上"}),
    ("小電流不判斷", dict(power_kw=-.03, power_a_kw=-.01, power_b_kw=-.01, power_c_kw=-.01, current_a=.2, current_b=.2, current_c=.1), {}, {"整天沒有用電"}),
    ("沒用電", {k: 0 for k in NORMAL if not k.startswith("voltage")}, {}, {"整天沒有用電"}),
    ("卡住", {}, dict(noise=0), {"讀值卡住"}),
]


@pytest.mark.parametrize("name,values,kw,want", CASES, ids=[c[0] for c in CASES])
def test_issue_rules(tmp_path, name, values, kw, want):
    s, st, q = make(tmp_path, ["a"])
    fill(st, "a", values, **kw)
    assert found(q) == want


def test_negative_phase_hint_depends_on_power_factor(tmp_path):
    """方向裝反時功因不變；負的又很低，要先查相別，不能叫人直接對調 CT。"""
    s, st, q = make(tmp_path, ["a", "b", "m"], points=[*PTS, "pf", "current_avg"])
    fill(st, "a", dict(power_kw=2, power_b_kw=-2))
    fill(st, "b", dict(power_kw=3.4, power_b_kw=-.6))
    fill(st, "m", {**{k: None for k in NORMAL}, "power_kw": -.13, "pf": -.06, "current_avg": 2.5})
    x = {i["circuit"]: i for i in Analysis(q).issues()["issues"] if "是負的" in i["title"]}
    assert (x["a"]["level"], x["b"]["level"], x["m"]["level"]) == ("bad", "warn", "warn")
    assert "先查 S 相 CT 方向" in x["a"]["hint"] and "相別" in x["b"]["hint"] and "方向" not in x["b"]["hint"] + x["m"]["hint"]


def test_reverse_energy_reminder_stops_after_fix(tmp_path):
    s, st, q = make(tmp_path, ["a"])
    fill(st, "a", {}, rev=.5)
    assert "反向電能在增加" in found(q)
    q._cache.clear()
    end = int(time.time()) // B * B
    st.db.execute("update agg15 set last=(select max(last) from agg15 where p=?1 and ts<?2) where p=?1 and ts>=?2", (st.ids["a:energy_rev_kwh"], end - 4 * B))
    st.db.commit()
    assert found(q) == set()


def test_issue_exceptions_and_comm(tmp_path):
    s, st, q = make(tmp_path, ["a", "b", "c", "d"], a={"reverse_ok": True}, b={"unused": True})
    fill(st, "a", dict(power_kw=-6, power_a_kw=-2, power_b_kw=-2, power_c_kw=-2))
    fill(st, "b", {k: 0 for k in NORMAL if not k.startswith("voltage")})
    fill(st, "c", {}, until=0)
    st.db.execute("delete from agg15 where p in (select id from point where pid like 'c:%') and (ts/900) % 4 = 0")
    st.db.commit()
    assert found(q, "a") == found(q, "b") == set()
    q._cache.clear()
    assert found(q, "c") == {"資料有缺漏"}
    q._cache.clear()
    assert found(q, "d") == set()                                        # 剛裝好、還沒有資料
    q._cache.clear()
    assert found(q, "d", [{"id": "d", "state": "offline", "error": "沒有回應"}]) == {"讀不到資料"}


def test_identical_phase_current_and_meter_reset(tmp_path):
    s, st, q = make(tmp_path, ["a"])
    fill(st, "a", {})
    rows = st.db.execute("select ts,avg,lo,hi,last from agg15 where p=?", (st.ids["a:current_a"],)).fetchall()
    put(st, "a:current_b", rows)
    end = int(time.time()) // B * B
    st.db.execute("update agg15 set last = last - 900 where p=? and ts >= ?", (st.ids["a:energy_kwh"], end - 6 * 3600))
    st.db.commit()
    assert found(q) == {"R、S 相電流完全相同", "電表度數倒退"}


# ---------------------------------------------------------------- 下班與假日用電
def test_idle_split_matches_hand_calculation(tmp_path):
    s, st, q = make(tmp_path, ["a", "b"], points=["power_kw"])
    a = Analysis(q)
    d1 = q.day0(time.time())
    d0 = d1 - 14 * DAY
    hol = a.day(next(d for d in range(d0, d1, DAY) if a.day(d).weekday() == 2) + 3600).date().isoformat()
    s.holidays = frozenset([hol])                                        # 平日設成國定假日
    put(st, "a:power_kw", [(t, *[10 if 8 <= ((t + q.off) % DAY) / 3600 < 18 and not a.is_holiday(t) else 1] * 4) for t in range(d0, d1, B)])
    put(st, "b:power_kw", [(t, 5, 5, 5, 5) for t in range(d0, d1, B)])
    r = a.idle(14, 8, 18)
    assert r["holidays"] == 5 and [x["circuit"] for x in r["rows"]] == ["b", "a"]
    b, x = r["rows"]
    assert b["flag"] and not x["flag"]
    assert (x["work_kw"], x["night_kw"], x["holiday_kw"], x["deep_kw"]) == (10, 1, 1, 1)
    assert x["off_kwh"] == pytest.approx(9 * 14 + 5 * 24) and x["kwh"] == pytest.approx(900 + 246) and x["coverage"] == 1
    h = a.heat("total", 3)["days"]
    assert len(h) == 3 and h[0]["kw"][3] == 6 and len(h[0]["kw"]) == 24


# ---------------------------------------------------------------- 節能前後比較
def weather(tmp_path, save, days=60, after=14, missing=0):
    """用電＝上班日 200、假日 80，加上氣溫超過 24 度每度 12 kWh，再加 2% 雜訊；改善後乘以 (1 - save)。"""
    s, st, q = make(tmp_path, ["a", "t"], a={"points": {"energy_kwh": {"path": "e"}, "power_kw": {"path": "p"}}}, t={"points": {"temp_c": {"path": "t"}}})
    a, rnd = Analysis(q), random.Random(3)
    d1 = q.day0(time.time())
    e, er, tr = 500.0, [], []
    for k in range(days):
        d = d1 - (days - k) * DAY
        t = rnd.uniform(18, 26) if k < days - after else rnd.uniform(25, 32)            # 改善後剛好變熱
        kwh = ((80 if a.is_holiday(d) else 200) + 12 * max(0, t - 24)) * rnd.gauss(1, .02) * (1 - save if k >= days - after else 1)
        for i in range(96):
            e += kwh / 96
            if not (missing and k % 7 == 0 and i < missing):
                er.append((d + i * B, e, e, e, e))
            tr.append((d + i * B, t, t, t, t))
    put(st, "a:energy_kwh", er)
    put(st, "t:temp_c", tr)
    return a, (d1 - days * DAY, d1 - after * DAY), (d1 - after * DAY, d1)


@pytest.mark.parametrize("save", [.15, 0, -.1])
def test_compare_finds_true_saving_despite_hotter_weather(tmp_path, save):
    a, b, c = weather(tmp_path, save)
    r = a.compare("a", b, c, "t")
    assert r["saved_ratio"] == pytest.approx(save, abs=max(.01, r["error_kwh"] / r["baseline_kwh"]))
    assert (r["error_kwh"] < abs(r["saved_kwh"])) == (save != 0)
    assert any("差異小於誤差" in w for w in r["warnings"]) == (save == 0)
    assert any("超出改善前的範圍" in w for w in r["warnings"])
    assert a.compare("a", b, c)["saved_ratio"] < save - .1                               # 不扣天氣就會低估，要有提醒
    assert any("天氣" in w for w in a.compare("a", b, c)["warnings"])


def test_stated_error_covers_the_truth():
    """重複模擬 100 次，真值要有八成五以上落在標示的誤差內；天氣變熱時也一樣。"""
    hit = 0
    for seed in range(100):
        r = random.Random(seed)
        day = lambda i, lo, hi: (i, (80 if i % 7 > 4 else 200), int(i % 7 > 4), r.uniform(lo, hi))
        use = lambda d: (d[0], (d[1] + 12 * max(0, d[3] - 24)) * r.gauss(1, .02), d[2], d[3])
        before, after = [use(day(i, 18, 28)) for i in range(28)], [use(day(i, 24, 31)) for i in range(14)]
        f = best_fit(before, True)
        hit += abs(sum(f["predict"](h, t) - y for _, y, h, t in after)) < f["error"]([(h, t) for _, _, h, t in after])
    assert hit >= 85


def test_compare_skips_incomplete_days(tmp_path):
    a, b, c = weather(tmp_path, .15, missing=30)
    r = a.compare("a", b, c, "t")
    err = r["error_kwh"] / r["baseline_kwh"]        # 上班日和假日的排法跟著今天星期幾變，所以用程式自己標示的誤差核對
    assert r["before_days"] == 46 - 7 and r["saved_ratio"] == pytest.approx(.15, abs=err) and err < .1
    assert "資料不夠" in a.compare("a", (b[0], b[0] + 5 * DAY), c, "t")["error"]


# ---------------------------------------------------------------- 匯出與 API
class NoLines:
    workers = []


def test_export_and_reports(tmp_path):
    s, st, q = make(tmp_path, ["a", "b"], a={"name": "=1+1"})
    fill(st, "a", dict(power_kw=6), noise=0)
    fill(st, "b", {})
    api = TestClient(create_app(s, st, NoLines))
    end = int(time.time())
    p = {"circuit": ["a", "b"], "quantity": ["power_kw", "energy_kwh"], "from": end // 3600 * 3600 - 6 * 3600, "to": end, "bucket": 3600}
    r = api.get("/api/export", params=p)
    assert r.status_code == 200
    ws = openpyxl.load_workbook(io.BytesIO(r.content))["資料"]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][1] == "'=1+1 有效功率（kW）" and len(rows) == 7 and rows[1][1] == 6 and rows[1][3] == pytest.approx(6)
    assert (rows[1][0] - __import__("datetime").datetime(1970, 1, 1)).total_seconds() == p["from"] + 8 * 3600       # 案場時區
    c = api.get("/api/export", params={**p, "format": "csv"})
    assert c.content.startswith(b"\xef\xbb\xbf") and len(c.text.strip().splitlines()) == 7
    st.sink(end - 30, [("a:power_kw", 7.5)])
    st.flush()
    raw = api.get("/api/export", params={**p, "bucket": 0, "format": "csv"}).text.strip().splitlines()
    assert len(raw) == 2 and ",7.5,kW" in raw[1]
    big = api.get("/api/export", params={**p, "from": end - 3000 * DAY, "bucket": 60})
    assert big.status_code == 400 and "縮短期間" in big.json()["detail"]
    for bad in ({"quantity": "nope"}, {"bucket": 7}, {"to": 5}, {"circuit": "zzz"}, {"quantity": "temp_c"}):
        assert api.get("/api/export", params={**p, **bad}).status_code == 400
    assert api.get("/api/report/issues").status_code == api.get("/api/report/idle").status_code == 200
    d = q.day0(end)
    assert api.get("/api/compare", params={"key": "a", "b0": d - 9 * DAY, "b1": d, "a0": d - DAY, "a1": d}).status_code == 400
    assert api.get("/api/heat", params={"key": "nope"}).status_code == 400


def test_compare_report(tmp_path):
    a, b, c = weather(tmp_path, .15)
    api = TestClient(create_app(a.site, a.store, NoLines))
    r = api.get("/api/report/compare", params={"key": "a", "b0": b[0], "b1": b[1], "a0": c[0], "a1": c[1], "temp": "t"})
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb["每日明細"].max_row == 61 and "節省比例" in [x[0].value for x in wb["結果"].iter_rows()]


def test_large_site_is_fast_enough(tmp_path):
    s, st, q = make(tmp_path, [f"c{i}" for i in range(170)])
    end = int(time.time()) // B * B
    st.db.executemany("insert into agg15 values(?,?,5,4,6,?,15)", ((i, t, t / 900) for i in st.ids.values() for t in range(end - 2 * DAY, end, B)))
    st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(end),))
    st.db.commit()
    t = time.time()
    Analysis(q).issues()
    assert time.time() - t < 15


def test_calendar_settings():
    d = {"site": {"holidays": ["2026-12-25"], "workdays": ["2026-12-26"], "work_hours": [9, 17.5]}, "lines": [{"id": "L", "host": "x"}],
         "devices": [{"id": "a", "line": "L", "unit": 1, "template": "dpm-c530"}]}
    a = Analysis(Queries(config.parse(d), None))
    t = 1798156800 - 8 * 3600 + 3600                                    # 2026-12-25 01:00 台北
    assert [a.is_holiday(t + k * DAY) for k in range(3)] == [True, False, True]
    for bad in ({"holidays": ["12/25"]}, {"work_hours": [18, 8]}, {"work_hours": 8}):
        with pytest.raises(config.ConfigError):
            config.parse({**d, "site": bad})
