"""趨勢記錄的間隔（5、15、30、60 分鐘）和每個點位的筆數上限。"""
import sqlite3
import time

import pytest

from meter_ems import backup, config, store as S
from meter_ems.fixes import Fixes
from meter_ems.queries import Queries
from meter_ems.store import Store

NOW = 1_800_000_000 // 3600 * 3600          # 整點
DAY = 86400
P, E = "a:power_kw", "a:energy_kwh"


def site(trend=15, raw_days=2, **kw):
    pts = {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}
    return config.parse({"site": {"name": "測試", "raw_days": raw_days, "trend_min": trend, **kw}, "lines": [{"id": "L", "protocol": "mqtt", "host": "h", "interval_s": 60, "slow_interval_s": 60}],
                         "devices": [{"id": i, "line": "L", "topic": i, "points": pts} for i in ("a", "b")]})


def opened(path, trend=15, raw_days=2, **kw):
    s = Store(path, raw_days, trend, **kw)
    s.register([P, E, "b:power_kw", "b:energy_kwh"])
    s.born -= 2 * DAY                       # 當成已經連續執行很久，可以刪舊資料
    return s


def feed(s, t0, t1, step=60, pid=P, f=lambda t: (t // 60 * 7) % 101):
    s.insert([(s.ids[pid], t, float(f(t))) for t in range(t0, t1, step)])


def settle(s, now):
    """補算會分段做，做到補完為止。"""
    for _ in range(50):
        s.maintain(now)
        if s.grain == 900 or s._meta("trend_fill") == -1:
            return
    raise AssertionError("一直沒有補完")


def trend(s, g, pid=P):
    return {r[0]: r[1:] for r in s.db.execute("select ts, avg, lo, hi, last, n from trend where p=? and g=? order by ts", (s.ids[pid], g))}


def want(f, t, g):
    v = [float(f(x)) for x in range(t, t + g, 60)]
    return pytest.approx((sum(v) / len(v), min(v), max(v), v[-1], len(v)))


F = lambda t: (t // 60 * 7) % 101


# ---------------------------------------------------------------- 記錄
def test_default_keeps_the_old_behaviour(tmp_path):
    s = opened(tmp_path / "a.db")
    feed(s, NOW - 5 * DAY, NOW)
    settle(s, NOW + 10)
    assert s.grain == 900 and s.db.execute("select count(*) from trend").fetchone()[0] == 0
    assert set(s.series([P], NOW - 5 * DAY, NOW - 4 * DAY, 900)[P]) == set(range(NOW - 5 * DAY, NOW - 4 * DAY, 900))
    assert not s.series([P], NOW - 5 * DAY, NOW - 4 * DAY, 300)[P]


@pytest.mark.parametrize("m", [5, 30, 60])
def test_each_cell_is_right(tmp_path, m):
    s, g = opened(tmp_path / "a.db", m), m * 60
    for t in range(NOW - 6 * 3600, NOW, 900):                      # 一刻一刻收進來，30 和 60 分鐘的會先算一半再補滿
        feed(s, t, t + 900)
        s.maintain(t + 910)
    settle(s, NOW + 10)
    got = trend(s, g)
    assert list(got) == list(range(NOW - 6 * 3600, NOW, g))
    for t, v in got.items():
        assert v == want(F, t, g)


def test_quarters_with_missing_readings_weigh_less(tmp_path):
    """斷線過的那一刻只有幾筆，平均要照筆數算，不能和完整的一刻各算一半。"""
    s = opened(tmp_path / "a.db", 30)
    t = NOW - 1800
    s.insert([(s.ids[P], t + i * 60, 10.0) for i in range(15)] + [(s.ids[P], t + 900 + i * 60, 100.0) for i in range(5)])
    settle(s, NOW + 910)
    assert trend(s, 1800)[t] == pytest.approx((650 / 20, 10, 100, 100, 20))


def test_five_minutes_survive_the_raw_values(tmp_path):
    s = opened(tmp_path / "a.db", 5)
    feed(s, NOW - 5 * DAY, NOW)
    settle(s, NOW + 10)
    settle(s, NOW + 910)
    assert s.db.execute("select min(ts) from sample").fetchone()[0] >= NOW - 2 * DAY
    a = NOW - 4 * DAY
    got = s.series([P], a, a + 7200, 300)[P]
    assert list(got) == list(range(a, a + 7200, 300)) and all((*v, F(t + 240), 5) == want(F, t, 300) for t, v in got.items())
    assert s.lasts([P], a, a + 7200, 300)[P] == {t: F(t + 240) for t in range(a, a + 7200, 300)}
    ten = s.series([P], a, a + 7200, 600)[P]
    assert ten[a][0] == pytest.approx(sum(F(t) for t in range(a, a + 600, 60)) / 10)


def test_no_seam_where_the_raw_values_begin(tmp_path):
    """跨過原始值過期的那一刻：不能缺一格，也不能重複算。"""
    s = opened(tmp_path / "a.db", 5)
    feed(s, NOW - 5 * DAY, NOW)
    settle(s, NOW + 10)
    s.db.execute("delete from sample where ts<?", (NOW - 2 * DAY + 420,)); s.db.commit()          # 從一刻的中間切斷
    a = NOW - 2 * DAY
    got = s.series([P], a - 3600, a + 3600, 300)[P]
    assert list(got) == list(range(a - 3600, a + 3600, 300))
    for t, v in got.items():
        x = [F(k) for k in range(t, t + 300, 60)]
        assert v == pytest.approx((sum(x) / 5, min(x), max(x)))
    assert set(s.lasts([P], a - 3600, a + 3600, 300)[P]) == set(got)


def test_energy_is_the_same_in_every_grain(tmp_path):
    kwh = lambda t: 1000 + (t - (NOW - 6 * DAY)) / 3600 * 12
    for m in (5, 15, 30, 60):
        s = opened(tmp_path / f"{m}.db", m)
        feed(s, NOW - 5 * DAY, NOW, pid=E, f=kwh)
        settle(s, NOW + 10); settle(s, NOW + 910)
        a = NOW - 4 * DAY
        assert s.energy([E], a, a + DAY)[E] == pytest.approx(288, abs=.5)
        b = s.energy_buckets([E], a, a + DAY, 3600)[E]
        assert len(b) == 24 and sum(v[0] for v in b.values()) == pytest.approx(288, abs=.5)
        five = s.energy_buckets([E], a, a + 7200, 300)[E]
        assert sum(v[0] for v in five.values()) == pytest.approx(24, abs=.5) and len(five) == (24 if m == 5 else 8)
        s.close()


# ---------------------------------------------------------------- 換間隔、升級
def test_switching_never_counts_twice(tmp_path):
    p = tmp_path / "a.db"
    s = opened(p, 30); feed(s, NOW - 5 * DAY, NOW - 3 * DAY); settle(s, NOW - 3 * DAY + 10); s.close()
    s = opened(p, 60); feed(s, NOW - 3 * DAY, NOW - DAY); settle(s, NOW - DAY + 10)
    assert not trend(s, 1800) and len(trend(s, 3600)) == 96
    s.close()
    s = opened(p, 5); feed(s, NOW - DAY, NOW); settle(s, NOW + 10)
    assert len(trend(s, 300)) >= 288 + 200                          # 原始值還在的部分都補上
    s.close()
    s = opened(p, 15); settle(s, NOW + 910)
    a = NOW - 5 * DAY
    assert s.series([P], a, NOW, DAY)[P][a // DAY * DAY + DAY][0] == pytest.approx(sum(F(t) for t in range(a // DAY * DAY + DAY, a // DAY * DAY + 2 * DAY, 60)) / 1440)


def test_old_database_is_filled_in_pieces(tmp_path, monkeypatch):
    p = tmp_path / "a.db"
    s = opened(p); feed(s, NOW - DAY, NOW); feed(s, NOW - DAY, NOW, pid="b:power_kw"); settle(s, NOW + 10)
    s.db.execute("drop table trend"); s.db.commit(); s.close()      # 舊版沒有這張表
    monkeypatch.setattr(S, "FILL_S", -1)
    s = opened(p, 5); s.maintain(NOW + 20)
    assert s._meta("trend_fill") == 0 and not trend(s, 300)
    monkeypatch.setattr(S, "FILL_S", 9)
    s.close(); s = opened(p, 5); s.maintain(NOW + 30)               # 中途關掉再開，接著做
    assert s._meta("trend_fill") == -1 and len(trend(s, 300)) == len(trend(s, 300, "b:power_kw")) == 288


def test_gap_left_by_an_older_version_is_filled(tmp_path):
    p = tmp_path / "a.db"
    s = opened(p, 5); feed(s, NOW - DAY, NOW - 7200); settle(s, NOW - 7190); s.close()
    s = opened(p); feed(s, NOW - 7200, NOW - 3600)                  # 舊程式不知道 trend，也不會改 trend 的紀錄
    s.grain = 900; s._keep = lambda *a: None; s.maintain(NOW - 3590); s.close()
    s = opened(p, 5); feed(s, NOW - 3600, NOW); settle(s, NOW + 10)
    assert len(trend(s, 300)) == 288


# ---------------------------------------------------------------- 筆數上限
@pytest.mark.parametrize("m", [5, 15, 30, 60])
def test_oldest_goes_first_when_full(tmp_path, m):
    s = opened(tmp_path / "a.db", m, raw_days=1, trend_max=48)
    for d in range(6, 0, -1):
        feed(s, NOW - d * DAY, NOW - (d - 1) * DAY)
        settle(s, NOW - (d - 1) * DAY + 10)
    s.prune()
    n = s.db.execute("select count(*), max(ts) from agg15").fetchone()
    assert 48 <= n[0] <= 52 and n[1] == NOW - 900
    if m != 15:
        t = trend(s, m * 60)
        assert 48 <= len(t) <= 60 and max(t) == NOW - m * 60
    if m == 60:                                                      # 15 分鐘的刪掉以後，更早的看 1 小時的
        a = NOW - 40 * 3600
        got = s.series([P], a, NOW, 3600)[P]
        assert list(got) == list(range(a, NOW, 3600)) and got[a][0] == pytest.approx(sum(F(t) for t in range(a, a + 3600, 60)) / 60)
        assert s.grain_at([P], a, NOW) == 3600 and s.grain_at([P], NOW - 3600, NOW) == 60


def test_clock_jump_does_not_delete_history(tmp_path):
    s = opened(tmp_path / "a.db", 5, trend_max=3000)
    feed(s, NOW - DAY, NOW); settle(s, NOW + 10)
    feed(s, NOW + 5000 * DAY, NOW + 5000 * DAY + 900); s.maintain(NOW + 5000 * DAY + 910)
    s.prune()
    assert len(trend(s, 300)) >= 288


def test_quarter_hours_wait_until_the_longer_grain_is_filled(tmp_path, monkeypatch):
    p = tmp_path / "a.db"
    s = opened(p, trend_max=48); feed(s, NOW - 3 * DAY, NOW); s._pruned = time.monotonic(); settle(s, NOW + 10); s.close()
    monkeypatch.setattr(S, "FILL_S", -1)
    s = opened(p, 60, trend_max=48); s.maintain(NOW + 20); s.prune()
    assert s.db.execute("select count(*) from agg15").fetchone()[0] == 288
    monkeypatch.setattr(S, "FILL_S", 9)
    settle(s, NOW + 30); s.prune()
    assert s.db.execute("select count(*) from agg15").fetchone()[0] <= 52 and trend(s, 3600)[NOW - 48 * 3600] == want(F, NOW - 48 * 3600, 3600)


# ---------------------------------------------------------------- 修正
def layers(s):
    q = lambda sql: s.db.execute(sql).fetchall()
    return [[tuple(round(x, 9) for x in r) for r in q(x)] for x in ("select * from sample order by p, ts", "select * from agg15 order by p, ts", "select * from trend order by p, g, ts")]


@pytest.mark.parametrize("m", [5, 15, 30, 60])
@pytest.mark.parametrize("how", ["set", "delete", "interp"])
@pytest.mark.parametrize("old", [False, True])
def test_fix_and_undo_reach_every_layer(tmp_path, m, how, old):
    """改原始值，或原始值過期後改彙總：每一層都要跟著變，還原後一模一樣。"""
    s = opened(tmp_path / "a.db", m); feed(s, NOW - 5 * DAY, NOW); settle(s, NOW + 10); settle(s, NOW + 910)
    fx = Fixes(Queries(site(m), s), clock=lambda: NOW)
    a = NOW - 4 * DAY if old else NOW - 7200
    before = layers(s)
    k = fx.preview(P, a, a + 900)["count"]
    assert k == (1 if old else 15)
    b = fx.apply(P, a, a + 900, None, None, how, 5.0 if how == "set" else None, "測試", "我", k)["batch"]
    if how == "set":
        assert s.series([P], a, a + 900, 900)[P][a] == (5, 5, 5)
        if m == 5:
            assert s.series([P], a, a + 900, 300)[P] == {t: (5, 5, 5) for t in (a, a + 300, a + 600)}
            assert [v[:4] for t, v in trend(s, 300).items() if a <= t < a + 900] == [(5, 5, 5, 5)] * 3
    if how == "delete":
        assert not s.series([P], a, a + 900, 300)[P] and not s.series([P], a, a + 900, 900)[P]
    if m > 15:
        g = m * 60
        x = s.db.execute("select sum(avg*n)/sum(n), min(lo), max(hi), sum(n) from agg15 where p=? and ts>=? and ts<?", (s.ids[P], a // g * g, a // g * g + g)).fetchone()
        t = trend(s, g)[a // g * g]
        assert (t[0], t[1], t[2], t[4]) == pytest.approx(x)
    fx.undo(b, "我")
    assert layers(s) == before


@pytest.mark.parametrize("rolled", [False, True])
def test_undo_after_the_raw_values_expire(tmp_path, rolled):
    """修正時原始值還在，還原時已經過期：5 分鐘記錄要放回當時存的樣子。rolled：修正時彙總好了沒。"""
    s = opened(tmp_path / "a.db", 5); feed(s, NOW - 7200, NOW)
    clean = opened(tmp_path / "b.db", 5); feed(clean, NOW - 7200, NOW)
    settle(s, NOW + 10 if rolled else NOW - 3590); settle(clean, NOW + 10)
    fx = Fixes(Queries(site(5), s), clock=lambda: NOW)
    a = NOW - 1800
    b = fx.apply(P, a, a + 900, None, None, "set", 5.0, "測試", "我", 15)["batch"]
    settle(s, NOW + 10)
    feed(s, NOW + 3 * DAY, NOW + 3 * DAY + 900); settle(s, NOW + 3 * DAY + 910)
    assert not s.raw(P, a, a + 900) and s.series([P], a, a + 900, 300)[P][a] == (5, 5, 5)
    fx.undo(b, "我")
    assert {t: v for t, v in trend(s, 300).items() if t < NOW} == {t: pytest.approx(v) for t, v in trend(clean, 300).items()}


# ---------------------------------------------------------------- 查詢
def test_charts_use_the_finest_that_exists(tmp_path, monkeypatch):
    for m, day_old in ((5, 300), (15, 900), (60, 900)):
        s = opened(tmp_path / f"{m}.db", m); feed(s, NOW - 5 * DAY, NOW); feed(s, NOW - 5 * DAY, NOW, pid="b:power_kw"); settle(s, NOW + 10); settle(s, NOW + 910)
        q = Queries(site(m), s)
        monkeypatch.setattr(time, "time", lambda: NOW + 910)
        a = NOW - 4 * DAY
        r = q.series([P, "total:power_kw"], a, a + 3 * 3600, 60)
        assert r["bucket"] == day_old and all(len(x["points"]) == 3 * 3600 // day_old for x in r["series"])
        assert r["why"] == "old"
        assert q.series([P], NOW - 7200, NOW, 60)["bucket"] == 60         # 原始值還在、每分鐘讀一次：人選 1 分鐘就給 1 分鐘
        assert q.series([P], NOW - 7200, NOW)["bucket"] == 120            # 自動的照舊，一格涵蓋兩次讀取
        r = q.series(["total:power_kw"], a, a + 3 * 3600, 900, "max")["series"][0]["points"]
        cell = max if m == 5 else (lambda v: sum(v) / len(v))
        assert r[0][1] == pytest.approx(cell([2 * sum(F(t) for t in range(a + k, a + k + 300, 60)) / 5 for k in (0, 300, 600)]))
        monkeypatch.undo(); s.close()


def test_virtual_point_reads_five_minutes(tmp_path):
    from meter_ems.virtual import Virtuals
    s = opened(tmp_path / "a.db", 5)
    for p in (P, "b:power_kw"):
        feed(s, NOW - 5 * DAY, NOW, pid=p)
    settle(s, NOW + 10); settle(s, NOW + 910)
    q = Queries(site(5), s)
    v = Virtuals(q)
    v.save({"name": "相減", "kind": "meter", "terms": [{"id": "a", "k": 2}, {"id": "b", "k": -1}]}, "我")
    i = next(i for i, c in q.by.items() if c.role == "virtual")
    a = NOW - 4 * DAY
    got, one = s.series([f"{i}:power_kw", P], a, a + 7200, 300).values()
    assert len(got) == 24 and all(v[0] == pytest.approx(one[t][0]) for t, v in got.items())


def test_quarter_hour_demand_ignores_longer_grains(tmp_path):
    s = opened(tmp_path / "a.db", 60, raw_days=1, trend_max=48)
    for d in range(4, 0, -1):
        feed(s, NOW - d * DAY, NOW - (d - 1) * DAY); settle(s, NOW - (d - 1) * DAY + 10)
    s.prune()
    a = NOW - 30 * 3600
    assert not s.series([P], a, a + 3600, 900)[P] and s.series([P], a, a + 3600, 3600)[P]


# ---------------------------------------------------------------- 設定
def test_settings():
    assert (site().trend_min, site().trend_max) == (15, 315_360) and site(30).trend_min == 30
    for bad in ({"trend_min": 10}, {"trend_max": 100}, {"trend_max": "x"}):
        with pytest.raises(config.ConfigError):
            config.parse({"site": {"name": "x", **bad}, "lines": [{"id": "L", "protocol": "mqtt", "host": "h"}], "devices": [{"id": "a", "line": "L", "topic": "t", "points": {"power_kw": {"path": "p"}}}]})
    y = 365 * DAY
    assert [315_360 * m * 60 / y for m in (5, 15, 30, 60)] == [3, 9, 18, 36]


def test_wizard_api_and_old_queries(tmp_path):
    """精靈存得進去、清空回到預設；唯讀 API 在有 5 分鐘記錄的期間才放行。"""
    from fastapi.testclient import TestClient
    from meter_ems.api import Keys
    from meter_ems.server import create_app
    from test_analysis import NoLines
    from meter_ems.wizard import SITE as KEYS, _merge, _pick
    assert _merge({"raw_days": 90}, _pick({"name": "x", "trend_min": 5}, KEYS))["trend_min"] == 5
    assert "trend_min" not in _merge({"trend_min": 5}, _pick({"name": "x"}, KEYS))
    now = int(time.time()) // 900 * 900
    for m, code in ((5, 200), (15, 400)):
        st = site(m); s = opened(tmp_path / f"{m}.db", m)
        feed(s, now - 5 * DAY, now); settle(s, now + 10); settle(s, now + 910)
        c, key = TestClient(create_app(st, s, NoLines)), Keys(tmp_path).add(f"k{m}")
        assert c.get("/api/site").json()["trend_min"] == m
        ask = lambda b: c.get(f"/api/v1/history?circuit=a&from={now - 4 * DAY}&to={now - 4 * DAY + 3600}&bucket={b}", headers={"Authorization": f"Bearer {key}"})
        assert ask(300).status_code == code and ask(900).status_code == 200 and ask(60).status_code == 400
        if m == 5:
            assert len(ask(300).json()) == 12
        s.close()


# ---------------------------------------------------------------- 備份
def saved(tmp_path, m=5):
    d = tmp_path / "data"; d.mkdir(exist_ok=True)
    s = opened(d / "a.db", m); feed(s, NOW - 5 * DAY, NOW); settle(s, NOW + 10); settle(s, NOW + 910)
    return d, s, backup.Backup(site(m), d / "a.db", clock=lambda: NOW + 1000)


@pytest.mark.parametrize("m", [5, 15, 60])
def test_backup_and_restore(tmp_path, m):
    d, s, b = saved(tmp_path, m)
    out = b.run()
    assert (out / backup.TREND).is_file() == (m == 5)
    main = sqlite3.connect(out / "a.db")
    assert main.execute("select count(*) from trend where g=300").fetchone()[0] == 0
    main.close()
    new = tmp_path / "new"
    notes = backup.restore(out, new, "a.db")
    r = opened(new / "a.db", m)
    assert layers(r)[1:] == layers(s)[1:] and not any("5 分鐘" in n for n in notes)
    settle(r, NOW + 2000)
    assert layers(r)[2] == layers(s)[2]


def test_only_the_newest_backup_keeps_five_minutes(tmp_path):
    d, s, b = saved(tmp_path)
    first = b.run()
    feed(s, NOW, NOW + 3600); s.maintain(NOW + 3610)
    b.clock = lambda: NOW + DAY + 1000
    second = b.run()
    assert not (first / backup.TREND).exists() and (second / backup.TREND).is_file() and [x["trend"] for x in b.list()] == [True, False]
    notes = backup.restore(first, tmp_path / "new", "a.db")
    r = opened(tmp_path / "new" / "a.db", 5)
    assert any(second.name in n for n in notes) and max(trend(r, 300)) == NOW - 300 and trend(r, 300) == {t: v for t, v in trend(s, 300).items() if t < NOW}


def test_broken_five_minute_file_does_not_stop_the_restore(tmp_path):
    _, _, b = saved(tmp_path)
    out = b.run()
    (out / backup.TREND).write_bytes(b"x" * 5000)
    notes = backup.restore(out, tmp_path / "new", "a.db")
    assert any("15 分鐘的資料不受影響" in n for n in notes)
    r = opened(tmp_path / "new" / "a.db", 5)
    assert r.series([P], NOW - DAY, NOW, 3600)[P]
