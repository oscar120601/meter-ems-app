"""契約容量、電價、碳排係數依月份生效：以前的月份不能變，換月要自己改用新的。"""
import io
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import openpyxl
import pytest
import yaml
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_alerts import env as alert_env  # noqa: F401
from test_intake import row
from test_wizard import env as wizard_env  # noqa: F401

from meter_ems import config, history, tariff
from meter_ems.analysis import Analysis
from meter_ems.queries import Queries
from meter_ems.server import create_app
from meter_ems.store import Store
from meter_ems.tariff import B15, Cost, Rates, Tariff
from meter_ems.templates import ConfigError
from tests.test_widgets_layout import WEB, _run_node

TZ = timezone(timedelta(hours=8))
HV3 = {"plan": "hv3", "pf": .95}


def ts(*x) -> int:
    return int(datetime(*x, tzinfo=TZ).timestamp())


def load(site) -> config.Site:
    return config.parse({"site": {"name": "甲", "utc_offset_h": 8, **site}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                         "devices": [{"id": i, "line": "L", "topic": i, "name": n, "category": "照明", "role": r, "points": {"power_kw": {"path": "p"}}} for i, n, r in (("m", "總表", "main"), ("b", "分路", "branch"))]})


class World:
    """固定的時鐘和資料：上班日白天 180 kW、其他 100 kW，每月 10 號 15:00 有一格 260 kW。"""

    def __init__(self, tmp_path, monkeypatch, site, now=(2027, 4, 20, 12, 7), start=(2026, 12, 1), end=None, kw=None):
        self.t = ts(*now)
        w = self

        class Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromtimestamp(w.t, tz)
        monkeypatch.setattr(time, "time", lambda: float(w.t))
        for m in [m for n, m in sys.modules.items() if n.startswith("meter_ems.") and getattr(m, "datetime", None) is datetime]:
            monkeypatch.setattr(m, "datetime", Now)
        World.n = getattr(World, "n", 0) + 1
        self.site, self.st = load(site), Store(tmp_path / f"w{World.n}.db")
        self.st.register(self.site.point_ids())
        rows = []
        for t in range(ts(*start), (ts(*end) if end else self.t) // B15 * B15, B15):
            d = datetime.fromtimestamp(t, TZ)
            v = kw(d) if kw else 260 if (d.day, d.hour, d.minute) == (10, 15, 0) else 180 if d.weekday() < 5 and 9 <= d.hour < 18 else 100
            rows += [(self.st.ids[f"{c}:power_kw"], t, v * f, v * f, v * f, v * f, 15) for c, f in (("m", 1), ("b", .5))]
        self.st.db.executemany("insert into agg15 values(?,?,?,?,?,?,?)", rows)
        self.st.db.commit()
        self.q = Queries(self.site, self.st)
        self.an = Analysis(self.q)
        self.cost = Cost(self.an)

    def web(self):
        return TestClient(create_app(self.site, self.st, SimpleNamespace(workers=[], status=lambda: [])), headers={"X-EMS": "1"}, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8600")


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = []

    def go(site, **k):
        made.append(World(tmp_path, monkeypatch, site, **k))
        return made[-1]
    yield go
    for w in made:
        w.st.close()


MONEY = ("kwh", "period_kwh", "peaks", "basic", "energy", "over_cost", "pf", "pf_adjust", "total", "plan", "contract_kw")
def bills(c, **k):
    return {m["month"]: {x: m[x] for x in MONEY} for m in c.report(**k)["months"]}


# ---------------------------------------------------------------- 設定檔
@pytest.mark.parametrize("xs,word", [
    ("2027-03", "這種格式"), (["2027-03"], "第 1 筆"), ([{"contract_kw": 1}], "從哪一個月起"), ([{"from": "2027-3", "contract_kw": 1}], "2027-3"), ([{"from": "2027-13", "contract_kw": 1}], "2027-13"),
    ([{"from": "2027-03-01", "contract_kw": 1}], "2027-03 這種格式"), ([{"from": "2027-03"}], "沒有寫要改什麼"), ([{"from": "2027-03", "price": 1}], "price"),
    ([{"from": "2027-03", "contract_kw": 1}, {"from": "2027-03", "carbon_factor": 1}], "第 2 筆（2027-03）和前面的月份重複"),
    ([{"from": "2027-03", "contract_kw": "很多"}], "契約容量"), ([{"from": "2027-03", "contract_kw": None}], "寫 0"), ([{"from": "2027-03", "contract_kw": -1}], "0 以上"), ([{"from": "2027-03", "contract_kw": True}], "0 以上"),
    ([{"from": "2027-03", "carbon_factor": float("nan")}], "碳排係數"), ([{"from": "2027-03", "carbon_factor": float("inf")}], "碳排係數"),
    ([{"from": "2027-03", "tariff": None}], "{plan: hv3}"), ([{"from": "2027-03", "tariff": {"plan": "zz"}}], "第 1 筆（2027-03）：tariff 的 plan"), ([{"from": "2027-03", "tariff": {"pf": "高"}}], "看不懂"),
])
def test_mistakes_say_which_one(xs, word):
    with pytest.raises(ConfigError) as e:
        load({"changes": xs})
    assert word in str(e.value) and "changes" in str(e.value)


def test_each_month_takes_the_latest_written_value():
    s = load({"contract_kw": 200, "carbon_factor": .5, "tariff": {**HV3, "offdays": ["2028-01-03"]}, "changes": yaml.safe_load("""
      - {from: 2027-06, contract_kw: 0}
      - {from: 2027-03, contract_kw: 250}
      - {from: 2027-04, tariff: {plan: hv2, offdays: ["2028-02-01"]}, carbon_factor: 0.45}""")})
    got = {m: (x.contract_kw, x.tariff.plan, x.tariff.pf, x.carbon_factor) for m in ("2020-01", "2027-02", "2027-03", "2027-04", "2027-06", "2099-12") for x in [s.in_month(m)]}
    assert got == {"2020-01": (200, "hv3", .95, .5), "2027-02": (200, "hv3", .95, .5), "2027-03": (250, "hv3", .95, .5), "2027-04": (250, "hv2", None, .45), "2027-06": (None, "hv2", None, .45), "2099-12": (None, "hv2", None, .45)}
    # 月份依案場時區；離峰日每一組寫的合在一起用
    assert [s.at(t).contract_kw for t in (ts(2027, 3, 1) - 1, ts(2027, 3, 1))] == [200, 250]
    assert all(s.in_month(m).card.offdays == {"2028-01-03", "2028-02-01"} for m in ("2027-01", "2027-05"))
    s = load({"changes": [{"from": "2027-03", "tariff": {"plan": "hv2", "offdays": ["2028-01-03"]}}]})
    assert s.in_month("2027-02").tariff is None and s.in_month("2027-02").card.offdays == {"2028-01-03"}


# ---------------------------------------------------------------- 電費
def test_past_months_never_change(world):
    was = bills(world({"contract_kw": 200, "tariff": HV3}).cost)
    w = world({"contract_kw": 200, "tariff": HV3, "changes": [{"from": "2027-03", "contract_kw": 250}, {"from": "2027-04", "tariff": {"plan": "hv2", "pf": .8}}, {"from": "2027-05", "contract_kw": 999}]})
    new = bills(w.cost)
    assert list(was) == ["2026-12", "2027-01", "2027-02", "2027-03", "2027-04"] and all(new[m] == was[m] for m in ("2026-12", "2027-01", "2027-02"))
    assert new["2027-03"] == bills(world({"contract_kw": 250, "tariff": HV3}).cost)["2027-03"] and new["2027-04"] == bills(world({"contract_kw": 250, "tariff": {"plan": "hv2", "pf": .8}}).cost)["2027-04"]
    # 手算：非夏月經常契約 166.90 元；260 kW 在 200 kW 時超 60（20 兩倍、40 三倍），在 250 kW 時超 10（兩倍）。二月 10 號是春節離峰日，所以看十二月
    assert (new["2026-12"]["basic"], new["2026-12"]["over_cost"]) == pytest.approx((200 * 166.9, (20 * 2 + 40 * 3) * 166.9))
    assert (new["2027-03"]["basic"], new["2027-03"]["over_cost"]) == pytest.approx((250 * 166.9, 10 * 2 * 166.9))
    assert (new["2027-02"]["pf"], new["2027-04"]["pf"], new["2027-04"]["pf_adjust"]) == (.95, .8, 0)
    r = w.cost.report()
    assert [m["change"] for m in r["months"]] == ["", "", "", "契約 250 kW", "改用高壓二段式"] and r["mixed"] and (r["contract_kw"], r["plan"]) == (250, "hv2")
    assert list(r["periods"]) == ["peak", "semi", "sat", "off"] and "semi" not in r["months"][-1]["period_kwh"]


def test_advice_and_comparison_use_the_present_terms(world):
    w = world({"contract_kw": 200, "tariff": {"plan": "hv2"}, "changes": [{"from": "2027-03", "contract_kw": 250, "tariff": {"plan": "hv3"}}]}, now=(2027, 4, 1, 0, 7))
    now = world({"contract_kw": 250, "tariff": {"plan": "hv3"}}, now=(2027, 4, 1, 0, 7))
    a, b = w.cost.report(), now.cost.report()
    assert a["advice"] == b["advice"] and a["compare"] == b["compare"] and a["advice"]["now_cost"] and len(a["compare"]) == 2


def test_trial_only_replaces_what_was_changed(world):
    w = world({"contract_kw": 200, "tariff": HV3, "changes": [{"from": "2027-03", "contract_kw": 250}]})
    own = bills(w.cost)
    a, b = bills(w.cost, contract=300.0), bills(w.cost, plan="hv2")
    assert {m["contract_kw"] for m in a.values()} == {300} and {m["plan"] for m in a.values()} == {"hv3"}
    assert [m["contract_kw"] for m in b.values()] == [200, 200, 200, 250, 250] and {m["plan"] for m in b.values()} == {"hv2"}
    assert bills(w.cost) == own and w.cost.report(contract=300.0)["now"] == {"plan": "hv3", "contract_kw": 250}


def test_no_contract_from_some_month(world):
    w = world({"contract_kw": 200, "tariff": HV3, "changes": [{"from": "2027-04", "contract_kw": 0}]})
    r = w.cost.report()
    assert r["contract_kw"] is None and [m["contract_kw"] for m in r["months"]] == [200, 200, 200, 200, None] and r["months"][-1]["change"] == "沒有契約容量"
    assert any(x.startswith("2027-04 沒有設定契約容量") for x in r["warnings"])
    assert w.cost.month("2027-04")["over_count"] == 0 and w.cost.month("2027-03")["over_count"] == 1


def test_change_note_skips_months_without_data(world):
    """2 月改契約但整月沒有資料：不能說成 3 月才改，只說和上一個有資料的月份不同。"""
    w = world({"contract_kw": 200, "tariff": HV3, "changes": [{"from": "2027-02", "contract_kw": 250}]})
    w.st.db.execute("delete from agg15 where ts>=? and ts<?", (ts(2027, 2, 1), ts(2027, 3, 1)))
    w.st.db.commit()
    with w.web() as c:
        ms = {m["month"]: (m["change"], m["change_vs"]) for m in c.get("/api/cost").json()["months"]}
        book = openpyxl.load_workbook(io.BytesIO(c.get("/api/report/cost?month=2027-03").content))
    assert ms == {"2026-12": ("", ""), "2027-01": ("", ""), "2027-03": ("契約 250 kW", "2027-01"), "2027-04": ("", "")}
    notes = [str(v) for w in book for r in w.values for v in r if v and "契約 250 kW" in str(v)]
    assert notes == ["2027-03 和 2027-01 不同：契約 250 kW"]


def test_month_detail(world):
    w = world({"contract_kw": 200, "tariff": {"plan": "hv3", "semi_kw": 70}, "changes": [{"from": "2027-03", "contract_kw": 250, "tariff": {"plan": "hv2"}}]})
    a, b = w.cost.month("2027-02"), w.cost.month("2027-03")
    assert (a["contract_kw"], a["over_count"], list(a["periods"]), a["plan_name"]) == (200, 0, ["peak", "semi", "sat", "off"], "高壓三段式（尖峰時間固定）")
    assert (b["contract_kw"], b["over"][0]["limit"], list(b["periods"]), b["plan_name"]) == (250, 250, ["peak", "sat", "off"], "高壓二段式")
    m = {x["month"]: x for x in w.cost.report()["months"]}
    for d in (a, b):
        assert d["rows"][0]["cost"] == pytest.approx(m[d["month"]]["energy"] / 2)


def test_price_rise_in_a_new_version_keeps_old_months(world, monkeypatch):
    w = world({"contract_kw": 200, "tariff": HV3})
    was = bills(w.cost)
    monkeypatch.setattr(tariff, "RAISES", [("2027-04", {"hv3": {"energy": {"semi": (7, 6)}, "contract": {"regular": (300, 200)}}})])
    w.q.clear()
    new, r = bills(w.cost), w.cost.report()
    assert all(new[m] == was[m] for m in list(was)[:-1]) and new["2027-04"]["basic"] == 200 * 200 and new["2027-04"]["energy"] > was["2027-04"]["energy"]
    assert [(m["rates_from"], m["change"]) for m in r["months"][-2:]] == [("2025 年 10 月", ""), ("2027 年 4 月", "單價調整")] and r["rates_from"] == "2027 年 4 月"
    assert Rates("hv2", Tariff(), "2027-05").contract == tariff.PLANS["hv2"]["contract"] and Rates("hv3", Tariff(), "2027-05").energy["off"] == (2.53, 2.32)


# ---------------------------------------------------------------- 月底和換月
def test_last_and_first_quarter_hour(world):
    # 每一格都是 230 kW：三月以前 200 kW 全部超約，三月起 250 kW 都不超
    w = world({"contract_kw": 200, "tariff": HV3, "changes": [{"from": "2027-03", "contract_kw": 250}]}, now=(2027, 3, 3), start=(2027, 2, 1), kw=lambda d: 230)
    a = w.cost.duration("total", ts(2027, 2, 28, 23, 45), ts(2027, 3, 1, 0, 15))["contract"]
    assert (a["over_h"], a["near_h"], a["regular_kw"], a["steps"]) == (.25, .25, 250, [("2027-02", 200), ("2027-03", 250)])
    assert w.cost.duration("total", ts(2027, 2, 27), ts(2027, 3, 3))["contract"]["over_h"] == 48
    assert "steps" not in w.cost.duration("total", ts(2027, 3, 1), ts(2027, 3, 3))["contract"]
    b = w.cost.month("2027-02")
    assert b["over_count"] == 28 * 96 and w.cost.month("2027-03")["over_count"] == 0


def test_duration_without_contract_in_some_months(world):
    w = world({"contract_kw": 0, "tariff": HV3, "changes": [{"from": "2027-02", "contract_kw": 200, "tariff": {"plan": "hv3", "off_kw": 50}}, {"from": "2027-03", "contract_kw": 0}]}, now=(2027, 3, 3), start=(2027, 1, 30), kw=lambda d: 230)
    a = w.cost.duration("total", ts(2027, 1, 31), ts(2027, 3, 2))["contract"]
    day = [k for i in range(28) for k in Rates("hv3", Tariff()).day_periods(date(2027, 2, 1) + timedelta(days=i))]
    assert a["regular_kw"] is None and a["has_extra"] and a["over_h"] == sum(k != "off" for k in day) and a["steps"] == [("2027-01", None), ("2027-02", 200), ("2027-03", None)]
    assert w.cost.duration("total", ts(2027, 3, 1), ts(2027, 3, 2))["contract"] is None


def test_month_rolls_over_without_a_restart(world):
    w = world({"contract_kw": 200, "carbon_factor": .5, "tariff": HV3, "changes": [{"from": "2027-04", "contract_kw": 250, "carbon_factor": .4, "tariff": {"plan": "hv2"}}]}, now=(2027, 3, 31, 23, 59), end=(2027, 4, 3))
    c = w.web()
    live = lambda: (w.q._cache.pop("overview", None), w.q.overview())[1]         # 總覽暫存 5 秒，用的是真的時鐘
    seen = lambda: (lambda o, r, s: (o["contract_kw"], o["carbon_factor"], r["contract_kw"], r["plan"], r["now"]["contract_kw"], s["carbon_factor"]))(live(), *(c.get(f"/api/{u}").json() for u in ("cost", "site")))
    assert seen() == (200, .5, 200, "hv3", 200, .5)
    march = w.cost.report()["months"][-1]
    w.t = ts(2027, 4, 1, 0, 16)                     # 暫存還沒到期，只過了 17 分鐘
    assert seen() == (250, .4, 250, "hv2", 250, .4)
    m = {x["month"]: x for x in w.cost.report()["months"]}
    assert (m["2027-03"]["contract_kw"], m["2027-03"]["plan"], m["2027-04"]["contract_kw"], m["2027-04"]["plan"]) == (200, "hv3", 250, "hv2") and march["month"] == "2027-03"
    assert m["2027-03"]["basic"] == march["basic"] == 200 * 166.9 and m["2027-04"]["change"] == "契約 250 kW、改用高壓二段式"


# ---------------------------------------------------------------- 其他地方
def test_alerts_use_the_month_of_each_quarter_hour(alert_env):  # noqa: F811
    site = {"contract_kw": 100, "changes": [{"from": "2027-01", "contract_kw": 200, "tariff": {"plan": "hv3", "off_kw": 30}}, {"from": "2027-02", "contract_kw": 0}]}
    e = alert_env(site=site, t0=datetime(2026, 12, 31, 23, 30, tzinfo=TZ))
    e.run(29, kw=60)                                # 兩個電表合計 120 kW：十二月超約
    assert any("已經超約" in x for x in e.titles) and e.al.demand(e.now)["limit_kw"] == 100
    n = len(e.ch.sent)
    e.run(3, kw=60)                                 # 跨過零點：十二月最後一格照 100 kW 算，一月的照 230 kW
    assert e.al.demand(e.now)["limit_kw"] == 230 and [e.al._limit_at(t)[0] for t in (ts(2026, 12, 31, 23, 45), ts(2027, 1, 1), ts(2027, 2, 1))] == [100, 230, None]
    e.run(60, kw=60)
    assert not any("超約" in s and "恢復" not in s for s in e.titles[n:]) and e.al.status()["rules"]["contract_kw"] == 200


def test_alerts_start_when_the_first_contract_begins(alert_env):  # noqa: F811
    e = alert_env(site={"contract_kw": None, "changes": [{"from": "2026-12", "contract_kw": 100}]})
    e.run(20, kw=60)
    assert any("快超約" in x for x in e.titles)


def test_forecast_limit_follows_each_day(world):
    w = world({"contract_kw": 200, "tariff": {"plan": "hv3", "off_kw": 40}, "changes": [{"from": "2027-04", "contract_kw": 250, "tariff": {"plan": "hv3", "off_kw": 60}}, {"from": "2027-05", "contract_kw": 0}]}, now=(2027, 3, 29, 12, 7), start=(2027, 1, 1))
    from meter_ems.forecast import Forecast
    f = Forecast(w.an, w.cost)
    assert [f._limit(ts(2027, *d)) for d in ((3, 31), (4, 1), (4, 4), (5, 3))] == [200, 250, 310, None]           # 4/4 是週日，整天離峰
    r = f.report()
    assert {x["limit_kw"] for x in r["days"] if x["day"] < ts(2027, 4, 1)} <= {200, 240} and {x["limit_kw"] for x in r["days"] if x["day"] >= ts(2027, 4, 1)} <= {250, 310}
    assert r["month_kw"]["contract_kw"] == 200 and r["cost"]


def test_monthly_report_pdf_and_excel(world):
    w = world({"contract_kw": 200, "carbon_factor": .5, "tariff": {"plan": "hv3"}, "changes": [{"from": "2027-03", "contract_kw": 250, "carbon_factor": .4, "tariff": {"plan": "hv2"}}]}, now=(2027, 4, 2, 9, 0), start=(2027, 1, 1))
    c = w.web()
    a, b = (c.get(f"/api/monthly?month=2027-{m}").json() for m in ("02", "03"))
    assert [(x["carbon_factor"], x["demand"]["contract_kw"], x["cost"]["plan_name"]) for x in (a, b)] == [(.5, 200, "高壓三段式（尖峰時間固定）"), (.4, 250, "高壓二段式")]
    assert a["co2_kg"] == pytest.approx(a["kwh"] * .5) and b["co2_kg"] == pytest.approx(b["kwh"] * .4)
    for m, words in (("02", ("200 kW", "高壓三段式", "0.5")), ("03", ("250 kW", "高壓二段式", "0.4"))):
        text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(c.get(f"/api/report/monthly?month=2027-{m}").content)).pages)
        assert all(x in text for x in words)
    wb = openpyxl.load_workbook(io.BytesIO(c.get("/api/report/cost?month=2027-02").content))
    rows = list(wb["每月電費"].values)
    k = rows[0].index("半尖峰度數")
    by = {r[0]: r for r in rows[1:]}
    assert by["2027-02"][k] > 0 and by["2027-03"][k] is None        # 二段式沒有半尖峰，留空白不寫 0
    info = [tuple(r[:2]) for r in wb["說明"].values]
    assert ("電價", "高壓三段式（尖峰時間固定）") in info and ("依月份的設定", "2027-03 起契約 250 kW、改用高壓二段式") in info
    assert "半尖峰度數" in list(wb["2027-02 各迴路"].values)[0] and "半尖峰度數" not in list(openpyxl.load_workbook(io.BytesIO(c.get("/api/report/cost?month=2027-03").content))["2027-03 各迴路"].values)[0]


def test_no_report_cost_for_months_before_the_tariff_was_set(world):
    w = world({"contract_kw": 200, "changes": [{"from": "2027-03", "tariff": HV3}]}, now=(2027, 4, 2, 9, 0), start=(2027, 1, 1))
    c = w.web()
    assert [bool(c.get(f"/api/monthly?month=2027-{m}").json()["cost"]) for m in ("02", "03")] == [False, True]


def test_saving_counts_each_day_with_its_own_factor(world):
    half = lambda d: 100 if d < datetime(2027, 2, 15, tzinfo=TZ) else 60
    site = {"carbon_factor": .5, "changes": [{"from": "2027-03", "carbon_factor": .4}]}
    w = world(site, now=(2027, 3, 15), start=(2027, 1, 1), kw=half)
    go = lambda a, b: w.an.compare("total", (ts(2027, 1, 1), ts(2027, 2, 15)), (a, b))
    r = go(ts(2027, 2, 15), ts(2027, 3, 15))                       # 二月 14 天、三月 14 天，每天省 960 度
    assert r["co2_kg"] == pytest.approx(14 * 960 * .5 + 14 * 960 * .4) and r["carbon_factor"] is None
    r = go(ts(2027, 3, 1), ts(2027, 3, 15))
    assert r["co2_kg"] == pytest.approx(14 * 960 * .4) and r["carbon_factor"] == .4


# ---------------------------------------------------------------- 設定精靈、匯入、設定紀錄
CH = [{"from": "2027-03", "contract_kw": 250}]


def _with(f, changes):
    d = yaml.safe_load(f.read_text(encoding="utf-8"))
    d["site"]["changes"] = changes
    f.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")


def _post(c, now, **site):
    return c.post("/api/wizard/save", json={"rev": now["rev"], "site": {**now["site"], **site}, "lines": now["lines"], "devices": now["devices"], "nodes": now["nodes"]})


def test_wizard_keeps_the_monthly_settings(wizard_env):  # noqa: F811
    c, _, f = wizard_env()
    _with(f, CH)
    now = c.post("/api/wizard/load", json={}).json()
    for kw in (300, None):
        r = _post(c, now, contract_kw=kw)
        assert r.status_code == 400 and "依月份設定" in r.text
    assert yaml.safe_load(f.read_text(encoding="utf-8"))["site"]["contract_kw"] == 100
    r = _post(c, now, name="新名稱")
    d = yaml.safe_load(f.read_text(encoding="utf-8"))["site"]
    assert r.status_code == 200 and (d["name"], d["contract_kw"], d["changes"]) == ("新名稱", 100, CH)
    _with(f, [{"from": "2027-03", "carbon_factor": .4}])            # 沒有依月份改契約容量，就照舊能改
    assert _post(c, c.post("/api/wizard/load", json={}).json(), contract_kw=300).status_code == 200


def test_import_says_so_before_saving(wizard_env):  # noqa: F811
    c, _, f = wizard_env()
    now = {k: v for k, v in c.post("/api/wizard/load", json={}).json().items() if k in ("site", "lines", "devices", "nodes")}
    go = lambda kw: c.post("/api/wizard/import-check", json={"rows": [row("site", 案場名稱="新名稱", **{"契約容量（kW）": kw})], "now": now}).json()["rows"][0]
    assert go(300)["st"] != "err"
    _with(f, CH)
    assert go(300)["st"] == "err" and "依月份設定" in str(go(300)) and go(100)["st"] != "err"


def test_history_names_the_month():
    f = lambda xs: {"site.yaml": yaml.safe_dump({"site": {"name": "甲", **({"changes": xs} if xs else {})}})}
    got = lambda a, b: [(x["where"], x["old"], x["new"]) for x in history.diff(f(a), f(b))]
    assert got(None, CH) == [("案場 › 依月份 › 2027-03 起 › 契約容量", None, "250")]
    assert got(CH, [{"from": "2027-01", "carbon_factor": .4}, {"from": "2027-03", "contract_kw": 260}]) == [("案場 › 依月份 › 2027-01 起 › 碳排係數", None, "0.4"), ("案場 › 依月份 › 2027-03 起 › 契約容量", "250", "260")]


# ---------------------------------------------------------------- 畫面
def test_cost_form_only_sends_what_changed():
    """按「試算」時沒有改的項目不送出，各月才會照自己的設定。"""
    src = (WEB / "cost.js").read_text(encoding="utf-8")
    out = _run_node(f"""
const src = {json.dumps(src)};
const nodes = {{}}, calls = [];
const el = (k) => nodes[k] ||= {{set innerHTML(v) {{ this.html = v; }}, get innerHTML() {{ return this.html; }}}};
const r = {{now: {{plan: 'hv3', contract_kw: 250.4}}, plan: 'hv3', contract_kw: 250.4, plans: {{hv3: '三段式', hv2: '二段式'}}, periods: {{}}, months: [], advice: null, warnings: [], compare: []}};
let now = r;
const api = async (u) => {{ calls.push(u); return now; }};
const nf = (v) => String(Math.round(v)), esc = (x) => x, clearPlots = () => {{}}, showErr = () => {{}}, $ = (k) => k === '#cost-own' && !(nodes['#form'].html || '').includes('cost-own') ? null : el(k), go = () => costTab(() => true), allowed = () => true, SITE = {{}};
eval(src + `;globalThis.costTab = costTab; globalThis.M = M`);
(async () => {{
  const press = async (plan, contract) => {{ nodes['#form form'].onsubmit({{preventDefault() {{}}, target: {{plan: {{value: plan}}, contract: {{value: String(contract)}}}}}}); await new Promise((f) => setTimeout(f)); return [calls.at(-1), nodes['#form'].html.includes('試算中')]; }};
  const out = [];
  await costTab(() => true);
  out.push([calls.at(-1), nodes['#form'].html.includes('試算中')], await press('hv3', 250), await press('hv2', 250), await press('hv3', 300), await press('hv3', 250));
  await press('hv2', 300); nodes['#cost-own'].onclick(); await new Promise((f) => setTimeout(f));
  out.push([calls.at(-1), nodes['#form'].html.includes('試算中')]);
  now = {{...r, now: {{plan: 'hv3', contract_kw: null}}, contract_kw: null, advice: {{best_kw: 180, notes: []}}}};
  await costTab(() => true);
  out.push(await press('hv3', 180), await press('hv3', 190));
  console.log(JSON.stringify(out));
}})();
""")
    own, trial = ["cost?plan=", False], lambda q: ["cost?plan=" + q, True]
    assert (out if isinstance(out, list) else json.loads(out)) == [own, own, trial("hv2"), trial("&contract=300"), own, own, own, trial("&contract=190")]
