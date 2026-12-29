"""第二次外部審查（v0.18.1）找到的問題。"""
import json
import time
from datetime import datetime
from types import SimpleNamespace

import pytest
from test_forecast import D0, NOW, shape
from test_monthly import DAY, T0, make  # noqa: F401
from test_monthly_mail import DUE, LAST, setup
from test_numbers import BOTH, D, cells
from test_numbers import make as mk  # noqa: F401
from test_alerts import smtp  # noqa: F401
from test_virtual import KW

from meter_ems import accounts as A
from meter_ems import backup, tariff
from meter_ems.alerts import Alerts
from meter_ems.analysis import Analysis
from meter_ems.monthly_mail import MonthlyMail
from meter_ems.tariff import Cost
from meter_ems.tree import Tree
from meter_ems.uptime import Uptime
from meter_ems.virtual import Formula

PW = "password1"
Q = 900


def test_two_logins_in_the_same_second(tmp_path, monkeypatch):
    a = A.Accounts(tmp_path)
    a.add("boss", PW, "admin")
    now = time.time()
    monkeypatch.setattr(A.time, "time", lambda: now)
    x, y = a.token("boss", 60), a.token("boss", 60)
    assert x != y and a.user(x) and a.user(y)
    a.sign_out(x)
    assert a.user(x) is None and a.user(y)["role"] == "admin"
    p = y.split(".")                                                # 憑證的每一段都不能改
    for i in range(1, len(p)):
        assert a.user(".".join([*p[:i], "1" + p[i], *p[i + 1:]])) is None
    old = f"{p[0]}.{int(now) + 60}"                                  # 更新前發的憑證沒有亂數，更新後不必重新登入
    assert a.user(f"{old}.{a._sign(a.load(), 'boss', str(int(now) + 60))}")["name"] == "boss"


# ---------------------------------------------------------------- 用電預測
def thin_peak(c, st, t):
    """斷線剛恢復，只讀到一筆而且特別高。"""
    for k in KW:
        st.db.execute("update agg15 set avg=?, lo=?, hi=?, n=1 where p=? and ts=?", (KW[k] * 4.5, KW[k] * 4.5, KW[k] * 4.5, st.ids[f"{k}:power_kw"], t))
    st.db.commit()
    c.app.state.alerts.q.clear()


def test_forecast_ignores_a_peak_from_one_reading(make):  # noqa: F811
    c = make(kw=shape(False), start=D0 - 60 * DAY, end=NOW)
    t = max(T0, D0 - DAY) + 10 * 3600
    if t + Q > NOW:
        t = NOW - 2 * Q
    thin_peak(c, c.app.state.alerts.q.store, t)
    r = c.get("/api/forecast").json()
    seen = [x for x in (r["month_kw"]["so_far"], r["month_kw"]["likely"], r["month_kw"]["hi"]) if x is not None]
    assert max(seen) < 200


def test_forecast_does_not_learn_from_today(make, monkeypatch):  # noqa: F811
    """晚上九點四十五之後，今天已經有九成資料，仍然不能拿來預測。"""
    from meter_ems import forecast
    end = D0 - DAY + 23 * 3600                                       # 假裝現在是昨天晚上 11 點
    c = make(kw=lambda k, t: KW[k] * (5 if t >= D0 - DAY else 1), start=D0 - 60 * DAY, end=end)
    monkeypatch.setattr(forecast.time, "time", lambda: end + 60)
    q = c.app.state.alerts.q
    f = forecast.Forecast(Analysis(q), Cost(Analysis(q)))
    top, part = f._peaks("m", D0 - 60 * DAY, end + 60)
    assert D0 - DAY not in top and part[D0 - DAY] == pytest.approx(500)


# ---------------------------------------------------------------- 虛擬電表
@pytest.mark.parametrize("a_out,b_out,first", [((5,), (4,), 0), ((4,), (5,), 0), ((2, 5, 6), (3, 4, 7), 0), ((5,), (4,), 4), ((4, 5), (5, 6), 3)])
def test_virtual_meter_when_sources_drop_out_in_turn(mk, a_out, b_out, first):  # noqa: F811
    _, st, _ = mk(("a", "main", BOTH), ("b", "branch", BOTH))
    cells(st, "a:energy_kwh", [(D + Q * i, 1000 + 25 * i) for i in range(13) if i not in a_out])
    cells(st, "b:energy_kwh", [(D + Q * i, 500 + 10 * i) for i in range(13) if i not in b_out])
    st.virtual = {"v:energy_kwh": Formula({"a:energy_kwh": 1.0, "b:energy_kwh": -1.0}, {})}
    t0, t1 = D + Q * first, D + Q * 13
    s = st.energy_buckets(["v:energy_kwh"], t0, t1, Q)["v:energy_kwh"]
    n = 12 if first == 0 else 13 - first
    assert sum(v[0] for v in s.values()) == pytest.approx(st.energy(["v:energy_kwh"], t0, t1)["v:energy_kwh"]) == pytest.approx(15 * n)
    assert all(v[0] % 15 == pytest.approx(0) for v in s.values())
    assert sum(v[0] for v in st.energy_buckets(["v:energy_kwh"], t0, t1, 3600)["v:energy_kwh"].values()) == pytest.approx(15 * n)


# ---------------------------------------------------------------- 還沒結束的月份
def test_running_month_uses_the_same_end_everywhere(make):  # noqa: F811
    c = make(end=NOW)
    st = c.app.state.alerts.q.store
    now = time.time()
    if NOW - T0 < 2 * Q:
        pytest.skip("月初前半小時沒有可以核對的資料")
    for k in KW:                                                    # 進行中的這一格多用 50 度
        last = st.db.execute("select last from agg15 where p=? order by ts desc limit 1", (st.ids[f"{k}:energy_kwh"],)).fetchone()[0]
        st.insert([(st.ids[f"{k}:energy_kwh"], int(now), last + 50)])
    r = c.get(f"/api/monthly?month={datetime.fromtimestamp(T0 + DAY):%Y-%m}").json()
    r = r.get("report", r)
    assert sum(r["cost"]["period_kwh"].values()) == pytest.approx(r["kwh"])


# ---------------------------------------------------------------- 總表只有度數
def test_main_meter_with_only_kwh(mk):  # noqa: F811
    s, st, q = mk(("m", "main", ("energy_kwh",)), ("b1", "branch", BOTH))
    s.contract_kw, s.tariff = 100, tariff.parse({"plan": "hv3"})
    cells(st, "m:energy_kwh", [(D + Q * i, 1000 * i / 96) for i in range(97)], end=D + DAY + Q)
    cells(st, "b1:energy_kwh", [(D + Q * i, 400 * i / 96) for i in range(97)], end=D + DAY + Q)
    cells(st, "b1:power_kw", [(D + Q * i, 60) for i in range(97)], end=D + DAY + Q)
    assert [c.id for c in q.total_circuits] == ["m"] and [c.id for c in q.power_circuits] == ["b1"]
    assert sum(q.kwh(q.total_circuits, D + Q, D + DAY + Q).values()) == pytest.approx(1000)
    root = next(n for n in Tree(q, None).between("loc", D + Q, D + DAY + Q)["nodes"] if n["key"] == "total")
    assert root["rest_kwh"] == pytest.approx(600)
    # 功率和需量只能用分路的，要說清楚會偏低；不能整個消失
    x = q.series(["total:power_kw"], D, D + DAY, 900)["series"][0]
    assert x["points"] and x["points"][0][1] == pytest.approx(60)
    m = Cost(Analysis(q)).report(n=3)
    assert any(y["max_kw"] == pytest.approx(60) and y["kwh"] == pytest.approx(1000) for y in m["months"]) and any("總表沒有功率" in w for w in m["warnings"])
    st.sink(time.time(), [("b1:power_kw", 60.0)])
    assert q.overview()["power_kw"] == 60 and Alerts(s, st, q, SimpleNamespace(workers=[])).demand(time.time())["now_kw"] == 60


# ---------------------------------------------------------------- 主機時鐘跑到未來又回來
FUTURE = 400 * DAY


def test_monthly_mail_recovers_from_a_future_clock(make, smtp):  # noqa: F811
    c = make(prep=setup(smtp))
    m = c.app.state.mail
    told = []
    st = m.store
    st.db.execute("update meta set v=? where k='monthly_mail_since'", (str(int(DUE + FUTURE)),))
    st.db.commit()
    now = [DUE - DAY]
    x = MonthlyMail(m.site, st, m.monthly, m.pdf, lambda *a: told.append(a), clock=lambda: now[0])
    x.step()
    assert not told and not smtp.mails
    now[0] = DUE + 60
    x.step()
    assert len(smtp.mails) == 1
    # 發現時已經過了寄送時間：不知道是不是剛啟用，不自動寄給業主，但要說
    st.db.execute("delete from report_mail")
    st.db.execute("update meta set v=? where k='monthly_mail_since'", (str(int(DUE + FUTURE)),))
    st.db.commit()
    y = MonthlyMail(m.site, st, m.monthly, m.pdf, lambda *a: told.append(a), clock=lambda: now[0])
    y.step()
    assert len(smtp.mails) == 1 and len(told) == 1 and f"{int(LAST[5:])} 月" in told[0][3]
    assert int(st.db.execute("select v from meta where k='monthly_mail_since'").fetchone()[0]) == int(now[0])


def test_outage_notice_survives_a_future_clock(mk):  # noqa: F811
    _, st, _ = mk(("a", "main", BOTH))
    t = [D + FUTURE]
    u = Uptime(st, clock=lambda: t[0])
    u.begin()
    u.beat(clean=True)
    t[0] = D
    v = Uptime(st, clock=lambda: t[0])
    assert v.begin() == []
    t[0] = D + 600
    v.beat()
    assert v.outages(D - DAY, D + DAY) == []                         # 未來的那一筆不能變成停擺一年
    t[0] = D + 600 + 3600
    e = Uptime(st, clock=lambda: t[0]).begin()
    assert len(e) == 1 and e[0][4:] == (D + 600, D + 4200)
    # 啟動之後時鐘才被調回來：這次執行要改記成現在的時間
    t[0] = D + FUTURE
    w = Uptime(st, clock=lambda: t[0])
    w.begin()
    t[0] = D + 5000
    w.beat()
    t[0] = D + 6000
    w.beat()
    t[0] = D + 6000 + 1800
    e = Uptime(st, clock=lambda: t[0]).begin()
    assert len(e) == 1 and e[0][4:] == (D + 6000, D + 7800)


def test_slots_after_the_clock_went_back(mk):  # noqa: F811
    _, st, _ = mk(("a", "main", BOTH))
    st.insert([(st.ids["a:power_kw"], D + 60 * i, 1.0) for i in range(60)])
    st.maintain(D + 4 * Q + 10)
    st.maintain(D + Q + 10)
    have, gaps = st.slots(["a:power_kw"], D, D + 4 * Q)
    assert have["a:power_kw"] == (4, D, D + 3 * Q) and not gaps
    st.db.execute("delete from sample where ts>=?", (D + 2 * Q,))    # 之後真的沒有資料，不能被留下來的彙總蓋住
    st.db.commit()
    assert st.slots(["a:power_kw"], D, D + 4 * Q)[0]["a:power_kw"] == (2, D, D + Q)


# ---------------------------------------------------------------- 還原
def test_restore_replaces_files_with_the_wrong_shape(mk, tmp_path):  # noqa: F811
    good, data = tmp_path / "good", tmp_path / "data"
    good.mkdir()
    data.mkdir()
    A.Accounts(good).add("boss", PW, "admin")
    (good / "api_keys.json").write_text("[]")
    (good / "dashboards.json").write_text('{"boards": []}')
    from meter_ems.store import Store
    Store(good / "site.db").db.close()
    for x in ("users.json", "api_keys.json", "dashboards.json"):
        assert backup.readable(good / x)
        for bad in ('{"corrupt": true}', "[1]", "3", "", '{"boards": 1}', '{"secret": "x", "users": []}'):
            (data / x).write_text(bad)
            assert not backup.readable(data / x), (x, bad)
        (data / x).write_text('{"corrupt": true}')
    notes = backup.restore(good, data, "site.db")
    assert sum("已經損壞" in n for n in notes) == 3 and A.Accounts(data).load()["users"]["boss"]
    assert json.loads((data / "dashboards.json").read_text()) == {"boards": []}
