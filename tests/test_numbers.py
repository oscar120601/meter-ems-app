"""給業主看的數字：平均、需量、電費、虛擬電表、匯出、修正還原。數字都用手算的答案核對。"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from meter_ems import config, tariff
from meter_ems.alerts import Alerts
from meter_ems.analysis import Analysis
from meter_ems.boards import Figures, Widget
from meter_ems.export import Exporter
from meter_ems.fixes import Fixes
from meter_ems.queries import CACHE, Queries
from meter_ems.store import Store
from meter_ems.tariff import Cost, pf_ratio
from meter_ems.tree import Tree
from meter_ems.virtual import Formula

TZ = timezone(timedelta(hours=8))
DAY = 86400
D = (int(time.time()) + 8 * 3600) // DAY * DAY - 8 * 3600 - 3 * DAY         # 三天前的零點
BOTH = ("power_kw", "energy_kwh")


def site_of(*devs, **site):
    """devs：(代號, 角色, 量測項目)"""
    return config.parse({"site": {"name": "測試廠", "utc_offset_h": 8, **site}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                         "devices": [{"id": i, "line": "L", "topic": i, "name": i.upper(), "category": "照明", "role": r, "points": {q: {"path": q} for q in qs}} for i, r, qs in devs]})


@pytest.fixture
def make(tmp_path):
    made = []

    def fn(*devs, **site):
        s = site_of(*devs, **site)
        st = Store(tmp_path / f"{len(made)}.db")
        st.register(s.point_ids())
        made.append(st)
        return s, st, Queries(s, st)
    yield fn
    for st in made:
        st.db.close()


def cells(st, pid, rows, end=None):
    """rows：[(時間, 數值)] 或 [(時間, 數值, 筆數)]，寫進 15 分鐘彙總。"""
    st.db.executemany("insert or replace into agg15 values(?,?,?,?,?,?,?)", [(st.ids[pid], t, v, v, v, v, *(n or [15])) for t, v, *n in rows])
    st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(end or rows[-1][0] + 900),))
    st.db.commit()


# ---------------------------------------------------------------- 平均與昨日同期
def test_average_is_weighted_when_the_last_part_is_not_rolled_up(make):
    _, st, _ = make(("a", "branch", BOTH))
    p = st.ids["a:power_kw"]
    st.insert([(p, D + 60 * i, 1000) for i in range(1425)] + [(p, D + 60 * i, 50) for i in range(1425, 1430)])
    st.maintain(D + 85500 + 10)
    v = st.series(["a:power_kw"], D, D + DAY, DAY, 8 * 3600)["a:power_kw"][D]
    assert v == (pytest.approx((1425 * 1000 + 5 * 50) / 1430), 50, 1000)


def test_future_cells_left_by_a_wrong_clock_are_ignored(make):
    _, st, _ = make(("a", "branch", BOTH))
    st.insert([(st.ids[f"a:{q}"], D + 60 * i, v) for i in range(60) for q, v in (("power_kw", 10), ("energy_kwh", 100 + i))])
    cells(st, "a:power_kw", [(D + 2700, 9999)])
    cells(st, "a:energy_kwh", [(D + 2700, 9999)], end=D + 1800)             # 主機時間曾經超前，後來調回來
    st.rollup(D, D + 1800)
    assert st.series(["a:power_kw"], D, D + 3600, 3600)["a:power_kw"][D][0] == pytest.approx(10)
    assert st.energy(["a:energy_kwh"], D, D + 3600)["a:energy_kwh"] == pytest.approx(59 - 14)
    assert st.lasts(["a:energy_kwh"], D, D + 3600, 3600)["a:energy_kwh"][D] == 159
    assert st.total15(["a:power_kw"], D, D + 3600) == {D: (10, 1), D + 900: (10, 1)}


def test_yesterday_same_time_and_one_minute_usage(make):
    _, st, _ = make(("a", "branch", BOTH))
    st.insert([(st.ids["a:energy_kwh"], D + 60 * i, 1000 + 10 * i) for i in range(2 * 1440)])         # 每分鐘 10 kWh
    st.maintain(D + 2 * DAY + 10)
    y = D + DAY
    for n in (1, 7, 14, 15, 16, 100):
        assert st.energy(["a:energy_kwh"], y, y + 60 * n + 1)["a:energy_kwh"] == pytest.approx(10 * (n + 1)), n
    assert st.energy(["a:energy_kwh"], y + 60, y + 120)["a:energy_kwh"] == pytest.approx(10)          # 頭尾在同一格裡
    for b in (60, 300, 900):
        s = st.energy_buckets(["a:energy_kwh"], y, y + 3600, b)["a:energy_kwh"]
        assert len(s) == 3600 // b and all(v[0] == pytest.approx(b / 6) for v in s.values())
    st.db.execute("delete from sample where ts<?", (y + 1800,))                                       # 前半段原始值已經過期
    st.db.commit()
    s = st.energy_buckets(["a:energy_kwh"], y, y + 3600, 60)["a:energy_kwh"]
    assert len(s) == 2 + 30 and sum(v[0] for v in s.values()) == pytest.approx(600)


# ---------------------------------------------------------------- 需量
def month(name="2026-07"):
    y, m = map(int, name.split("-"))
    return int(datetime(y, m, 1, tzinfo=TZ).timestamp()), int(datetime(y, m + 1, 1, tzinfo=TZ).timestamp())


def cost(monkeypatch, s, st, q, now=datetime(2026, 8, 2, tzinfo=TZ)):
    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(tariff, "datetime", Now)
    monkeypatch.setattr(tariff.time, "time", now.timestamp)
    return Cost(Analysis(q))


def test_demand_ignores_cells_with_only_one_reading(make, monkeypatch):
    s, st, q = make(("m", "main", ("power_kw",)), contract_kw=300)
    t0, t1 = month()
    bad = t0 + 14 * 3600                                                    # 斷線剛恢復，只讀到啟動瞬間那一筆
    cells(st, "m:power_kw", [(t, 450, 1) if t == bad else (t, 200, 15) for t in range(t0, t1, 900)])
    m = cost(monkeypatch, s, st, q).report()["months"][0]
    assert m["max_kw"] == 200 and m["over_cost"] == 0
    assert st.thin(["m:power_kw"], t0, t1) == {bad}
    st.db.execute("update agg15 set n=3 where n=15")                        # 本來就每 5 分鐘才讀一次的，不算缺
    st.db.commit()
    assert st.thin(["m:power_kw"], t0, t1) == {bad}
    assert q.reduced(["m:power_kw"], t0, t1, DAY, "demand")["m:power_kw"][t0][0] == 200
    assert max(v[0] for v in q.group_reduced([("m", ())], "power_kw", t0, t1, DAY, 60, "demand")[0].values()) == 200


def test_one_reading_after_an_outage_does_not_raise_the_contract_alarm(make):
    s, st, q = make(("m", "main", ("power_kw",)), contract_kw=300)
    now = D + DAY + 14 * 60 + 30
    p = st.ids["m:power_kw"]
    st.insert([(p, D + 60 * i, 200) for i in range(1440)])
    st.maintain(D + DAY + 10)
    al = Alerts(s, st, q, None, clock=lambda: now)
    st.latest["m:power_kw"] = (time.time(), 450)
    st.insert([(p, D + DAY + 14 * 60, 450)])
    assert not list(al._demand(now)) and al.demand(now)["sure"] is False
    st.insert([(p, D + DAY + 60 * i, 450) for i in range(14)])              # 真的一直都這麼高，就要告警
    assert [x.key for x in al._demand(now)] == ["demand:near"]
    assert [x.key.split(":")[1] for x in al._demand(D + DAY + 900 + 30)] == ["over"]


# ---------------------------------------------------------------- 電費
def test_bill_uses_the_same_kwh_as_the_meter(make, monkeypatch):
    """固定 100 kW，7/10～7/12 斷線三天，恢復後度數一次補回。"""
    s, st, q = make(("m", "main", BOTH), contract_kw=300)
    t0, t1 = month()
    a, b = t0 + 9 * DAY, t0 + 12 * DAY
    ts = [t for t in range(t0 - 900, t1, 900) if not a <= t < b]
    cells(st, "m:power_kw", [(t, 100) for t in ts])
    cells(st, "m:energy_kwh", [(t, 1000 + (t + 900 - t0) / 36) for t in ts])
    r = cost(monkeypatch, s, st, q).report()
    m = next(x for x in r["months"] if x["month"] == "2026-07")
    assert m["kwh"] == pytest.approx(31 * 24 * 100) == pytest.approx(q.kwh(q.total_circuits, t0, t1)["m"])
    # 2026 年 7 月：23 個平日、4 個週六、4 個週日。平日尖峰 6 小時，斷線期間（週五、六、日）也分得出來
    assert m["period_kwh"]["peak"] == pytest.approx(23 * 6 * 100, rel=1e-3) and m["period_kwh"]["sat"] == pytest.approx(4 * 15 * 100, rel=1e-3)
    assert m["guess_kwh"] == pytest.approx(3 * 24 * 100 + 25) and any("2026-07 有 7,225 kWh" in w for w in r["warnings"])


def test_outage_across_months_stays_in_the_month_it_was_read(make, monkeypatch):
    s, st, q = make(("m", "main", BOTH), contract_kw=300)
    t0, t1 = month()
    ts = [t for t in range(t0 - 30 * DAY, t1, 900) if not t0 - DAY <= t < t0 + DAY]
    cells(st, "m:power_kw", [(t, 100) for t in ts])
    cells(st, "m:energy_kwh", [(t, (t - t0) / 36 + 1e6) for t in ts])
    c = cost(monkeypatch, s, st, q)
    m = next(x for x in c.report()["months"] if x["month"] == "2026-07")
    assert m["kwh"] == pytest.approx(q.kwh(q.total_circuits, t0, t1)["m"]) and m["kwh"] == pytest.approx(32 * 2400)
    assert c.month("2026-07")["rows"] == []


def test_perfect_power_factor_gets_the_discount(make, monkeypatch):
    s, st, q = make(("m", "main", ("power_kw", "reactive_kvar")), contract_kw=300)
    t0, t1 = month()
    cells(st, "m:power_kw", [(t, 100) for t in range(t0, t1, 900)])
    cells(st, "m:reactive_kvar", [(t, 0) for t in range(t0, t1, 900)])
    c = cost(monkeypatch, s, st, q)
    m = c.report()["months"][0]
    assert m["pf"] == 1 and m["pf_adjust"] == pytest.approx(-.015 * (m["basic"] + m["energy"]))
    assert c.report("lv3", 29)["months"][0]["pf_adjust"] == 0 and c.report("lv3", 30)["months"][0]["pf_adjust"] < 0
    assert pf_ratio(.845) == pytest.approx(-.005) and pf_ratio(.8449) == pytest.approx(-.004)


# ---------------------------------------------------------------- 匯出、虛擬電表、只有度數的迴路
def test_export_reading_is_the_last_one(make):
    s, st, q = make(("a", "branch", BOTH))
    cells(st, "a:energy_kwh", [(D + 900 * i, 50000 if i < 48 else 120 * (i - 47) / 48) for i in range(96)])
    head, rows = Exporter(q).table(list(s.circuits), ["energy_kwh"], D, D + DAY, DAY, 10**6)
    assert head[1].endswith("讀數（kWh）") and next(rows)[1] == 120


def test_virtual_meter_adds_up_when_a_source_was_offline(make):
    """V＝A－B。A 100 kW、B 40 kW，B 斷線一小時。"""
    _, st, _ = make(("a", "main", BOTH), ("b", "branch", BOTH))
    out = lambda i: 48 <= i < 52
    cells(st, "a:energy_kwh", [(D + 900 * i, 1000 + 25 * i) for i in range(97)])
    cells(st, "b:energy_kwh", [(D + 900 * i, 500 + 10 * i) for i in range(97) if not out(i)])
    st.virtual = {"v:energy_kwh": Formula({"a:energy_kwh": 1.0, "b:energy_kwh": -1.0}, {})}
    s = st.energy_buckets(["v:energy_kwh"], D, D + DAY + 900, 900)["v:energy_kwh"]
    assert [i for i in range(1, 97) if D + 900 * i not in s] == [48, 49, 50, 51] and s[D + 900 * 52][0] == pytest.approx(75)
    assert min(v[0] for v in s.values()) == pytest.approx(15)
    assert sum(v[0] for v in s.values()) == pytest.approx(st.energy(["v:energy_kwh"], D, D + DAY + 900)["v:energy_kwh"]) == pytest.approx(96 * 15)
    # B 一開始還沒有資料：之前 A 的用電不能全算進 B 出現後的第一格
    st.db.execute("delete from agg15 where p=? and ts<?", (st.ids["b:energy_kwh"], D + 900 * 40))
    st.db.commit()
    s = st.energy_buckets(["v:energy_kwh"], D, D + 900 * 48, 900)["v:energy_kwh"]
    assert {round(v[0], 6) for v in s.values()} == {15} and min(s) == D + 900 * 41


def test_circuit_with_only_kwh_counts_as_usage(make):
    s, st, q = make(("m", "main", BOTH), ("b1", "branch", BOTH), ("b2", "branch", ("energy_kwh",)))
    for c, kwh in (("m", 1000), ("b1", 400), ("b2", 300)):
        cells(st, f"{c}:energy_kwh", [(D + 900 * i, kwh * i / 96) for i in range(97)], end=D + DAY + 900)
        if c != "b2":
            cells(st, f"{c}:power_kw", [(D + 900 * i, kwh / 24) for i in range(97)])
    for view in ("place", "feeder"):
        n = {x["key"]: x for x in Tree(q, Figures(q, Analysis(q))).between(view, D + 900, D + DAY + 900)["nodes"]}
        assert max(x["rest_kwh"] or 0 for x in n.values()) == pytest.approx(300), view
    power, cover = q.group_series(q.pieces("cat.照明", "power_kw"), "power_kw", D, D + DAY, 900)
    assert set(cover.values()) == {1} and power[D] == pytest.approx(400 / 24)               # 功率只加得出有功率的
    _, st2, q2 = make(("b1", "branch", BOTH), ("b2", "branch", ("energy_kwh",)))            # 沒有總表
    assert q2.overview()["power_need"] == 1


# ---------------------------------------------------------------- 數值修正
def test_undo_after_the_raw_values_expired(make):
    """還沒彙總就修正兩次，之後原始值過期，再依序還原。"""
    _, st, q = make(("a", "branch", BOTH))
    k, p = "a:power_kw", st.ids["a:power_kw"]
    st.insert([(p, D + 60 * i, 100 + i) for i in range(30)])
    st.maintain(D + 910)
    fx, t = Fixes(q), D + 900
    one = fx.apply(k, t, t + 60, None, None, "set", 999, "誤改", "a", 1)["batch"]
    two = fx.apply(k, t, t + 120, None, None, "delete", None, "再刪", "a", 2)["batch"]
    st.maintain(D + 1810)
    st.db.execute("delete from sample")
    st.db.execute("update meta set v=? where k='rolled_to'", (str(D + 200 * DAY),))
    st.db.commit()
    cell = lambda: st.db.execute("select avg, lo, hi, last, n from agg15 where p=? and ts=?", (p, t)).fetchone()
    assert cell() == (pytest.approx(sum(range(117, 130)) / 13), 117, 129, 129, 13)
    fx.undo(two, "a")
    assert cell()[2] == 999 and cell()[4] == 15
    fx.undo(one, "a")
    assert cell() == (pytest.approx(122), 115, 129, 129, 15)


def test_undo_refuses_when_it_cannot_put_the_value_back(make):
    _, st, q = make(("a", "branch", BOTH))
    st.insert([(st.ids["a:power_kw"], D + 60 * i, 100) for i in range(15)])
    fx = Fixes(q)
    b = fx.apply("a:power_kw", D, D + 60, None, None, "set", 999, "誤改", "a", 1)["batch"]
    st.db.execute("insert into meta values('rolled_to', ?)", (str(D + 200 * DAY),))
    st.db.commit()
    with pytest.raises(ValueError, match="不能還原"):
        fx.undo(b, "a")
    assert fx.list()[0]["undone"] is None


def test_fix_range_and_guess_and_virtual_mark(make):
    _, st, q = make(("a", "branch", BOTH))
    e, p = "a:energy_kwh", st.ids["a:energy_kwh"]
    fx = Fixes(q)
    st.insert([(p, D + 60 * i, 1000 + i) for i in range(60)])
    with pytest.raises(ValueError, match="合理範圍"):
        fx.apply(e, D, D + 60, None, None, "set", -5, "x", "a", 1)
    # 09:45 那一格只剩彙總（最後一筆在格尾），10:00 要推算，10:05 有原始值
    cells(st, e, [(D + 900 * 39, 1000)], end=D + 90 * DAY + 900 * 39)
    st.db.execute("delete from sample")
    st.insert([(p, D + 36000 + 60 * i, v) for i, v in ((0, 0), (5, 1006))])
    fx.apply(e, D + 36000, D + 36060, None, None, "interp", None, "x", "a", 1)
    assert st.raw(e, D + 36000, D + 36060)[0][1] == pytest.approx(1000 + 6 * 1 / 301)
    st.virtual = {"v:energy_kwh": Formula({e: 1.0}, {})}
    assert fx.marks(["v:energy_kwh"], D, D + DAY, 900, 0) == {"v:energy_kwh": {D + 36000: 1}}


# ---------------------------------------------------------------- 快取與小部件設定
def test_cache_is_bounded_and_drops_results_from_before_a_change(make):
    _, _, q = make(("a", "branch", BOTH))
    for i in range(CACHE + 50):
        q._cached(("x", i), 60, lambda i=i: i)
    assert len(q._cache) == CACHE and ("x", 0) not in q._cache
    q._cached("old", .01, lambda: 1)
    time.sleep(.02)
    q._cached("new", 60, lambda: 1)
    assert "old" not in q._cache

    def slow():
        q.clear()                                                           # 算到一半有人修正了數值
        return "舊的"
    assert q._cached("y", 60, slow) == "舊的" and q._cached("y", 60, lambda: "新的") == "新的"
    ts = [threading.Thread(target=lambda n=n: [q._cached((n, i), 60, lambda: 1) for i in range(500)]) for n in range(4)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert len(q._cache) <= CACHE


def test_widget_options_cannot_carry_html():
    bad = '"><img src=x onerror=alert(1)>'
    w = Widget(id="w", type="trend", x=0, y=0, w=1, h=1, opts={"colors": [bad, "#112233"], "warn": bad, "points": [{"key": "a:power_kw", "color": bad, "bad": bad, "low": 3, "name": "<b>"}]})
    assert json.loads(w.model_dump_json())["opts"] == {"colors": ["#112233"], "points": [{"key": "a:power_kw", "low": 3, "name": "<b>"}]}
