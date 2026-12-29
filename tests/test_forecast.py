"""用電預測。"""
import calendar
import io
import random
import time

import pytest
from openpyxl import load_workbook
from test_monthly import DAY, T0, make  # noqa: F401
from test_virtual import KW

from meter_ems.forecast import METHODS, Forecast, band
from meter_ems.tariff import OFFDAYS

NOW = int(time.time()) // 900 * 900
D0 = (NOW + 8 * 3600) // DAY * DAY - 8 * 3600
LEVEL = {}                                                          # 每天的隨機高低，固定種子
_r = random.Random(7)
for i in range(-200, 40):
    LEVEL[D0 + i * DAY] = 1 + _r.uniform(-.08, .08)


def weekend(t):
    """假日，含國定假日。"""
    d = time.gmtime(t + 8 * 3600)
    return d.tm_wday >= 5 or f"{d.tm_mon:02d}-{d.tm_mday:02d}" in OFFDAYS.get(d.tm_year, "").split()


def shape(noise=True):
    """上班日白天滿載、晚上兩成；假日全天兩成。"""
    def kw(k, t):
        d = (t + 8 * 3600) // DAY * DAY - 8 * 3600
        busy = not weekend(t) and 8 <= (t - d) / 3600 < 18
        return KW[k] * (1 if busy else .2) * (LEVEL[d] if noise else 1)
    return kw


WORK, REST = 100 * (10 + 14 * .2), 100 * 24 * .2                      # 一天幾 kWh


def test_month_total_without_noise(make):  # noqa: F811
    r = make(kw=shape(False), start=D0 - 60 * DAY, end=NOW).get("/api/forecast").json()
    assert r["ready"] and r["have_days"] == 60 and r["error"] < .001
    n = (r["month_end"] - T0) // DAY
    want = sum(REST if weekend(T0 + i * DAY) else WORK for i in range(n))
    assert r["month_kwh"]["total"] == pytest.approx(want, rel=.004)     # 今天過了一半也要算對
    assert r["month_kwh"]["so_far"] <= r["month_kwh"]["lo"] <= r["month_kwh"]["total"] <= r["month_kwh"]["hi"]
    assert len(r["days"]) >= 15 and all(x["kwh"] == pytest.approx(REST if weekend(x["day"]) else WORK, rel=.002) and x["holiday"] == weekend(x["day"]) for x in r["days"])
    assert all(x["kw"] == pytest.approx(20 if x["holiday"] else 100) for x in r["days"]) and not any(x["risk"] for x in r["days"])
    assert r["cost"] is None or r["cost"]["total"] > 0


def test_band_covers_what_really_happens(make):  # noqa: F811
    """用 60 天資料預測，再和之後真的發生的比：範圍要大致包住八成，不能太窄也不能太寬。"""
    c = make(kw=shape(), start=D0 - 60 * DAY, end=NOW)
    r = c.get("/api/forecast").json()
    real = lambda d: (REST if weekend(d) else WORK) * LEVEL[d]
    hit = [x["lo"] <= real(x["day"]) <= x["hi"] for x in r["days"]]
    assert .6 <= sum(hit) / len(hit) <= 1 and .02 < r["error"] < .08
    work = next(x for x in r["days"] if not x["holiday"])
    off = next(x for x in r["days"] if x["holiday"])
    assert off["hi"] - off["lo"] < (work["hi"] - work["lo"]) * .6       # 假日用得少，範圍也要小
    assert work["hi"] - work["lo"] < WORK * .25


def test_trial_never_looks_ahead(make):  # noqa: F811
    c = make(kw=shape(False), start=D0 - 40 * DAY, end=NOW)
    f = Forecast.__new__(Forecast)
    f._holiday = weekend
    hist = {D0 - i * DAY: 1000.0 for i in range(1, 31)}
    seen, real = [], f.predict
    f.predict = lambda past, d, m: seen.append(max(past) < d) or real(past, d, m)
    f._trial(hist, "r5", 7)
    assert seen and all(seen) and c.get("/api/forecast").json()["ready"]
    jump = {d: (2000.0 if d >= D0 - 5 * DAY else 1000.0) for d in hist}   # 用電突然加倍：第一天一定猜錯
    assert f._trial(jump, "r5", 1)["one"][D0 - 5 * DAY] == 1000


def test_needs_two_weeks(make):  # noqa: F811
    c = make(kw=shape(), start=D0 - 10 * DAY, end=NOW)
    r = c.get("/api/forecast").json()
    assert not r["ready"] and "10 天" in r["why"] and c.get("/api/report/forecast").status_code == 400
    r = make(kw=shape(), start=D0 - 20 * DAY, end=NOW).get("/api/forecast").json()
    assert r["ready"] and r["level"] == "low" and any("還看不出換季" in x for x in r["warnings"])
    assert not make(start=T0, end=T0).get("/api/forecast").json()["ready"]


def test_contract_risk(make):  # noqa: F811
    r = make(kw=shape(), start=D0 - 60 * DAY, end=NOW, contract=103).get("/api/forecast").json()
    assert {x["risk"] for x in r["days"] if not x["holiday"]} <= {"warn", "bad"} and not any(x["risk"] for x in r["days"] if x["holiday"])
    r = make(kw=shape(), start=D0 - 60 * DAY, end=NOW, contract=80).get("/api/forecast").json()
    assert all(x["risk"] == "bad" for x in r["days"] if not x["holiday"])
    assert r["month_kw"]["hi"] >= r["month_kw"]["likely"] >= 80


def test_one_circuit_excel_and_unknown(make):  # noqa: F811
    c = make(kw=shape(), start=D0 - 60 * DAY, end=NOW)
    r = c.get("/api/forecast?key=a").json()
    assert r["name"] == "A" and r["cost"] is None and r["month_kw"]["contract_kw"] is None and "risk" in r["days"][0] and r["days"][0]["risk"] is None
    wb = load_workbook(io.BytesIO(c.get("/api/report/forecast").content))
    assert wb.sheetnames == ["預測", "過去的預測和實際", "說明"] and wb["預測"].max_row == len(r["days"]) + 1
    assert c.get("/api/forecast?key=nope").status_code == 400


def test_virtual_can_go_negative(make):  # noqa: F811
    c = make(kw=shape(), start=D0 - 40 * DAY, end=NOW)
    i = c.post("/api/virtual", json={"name": "反向", "kind": "meter", "terms": [{"id": "a", "k": -1}]}).json()["id"]
    r = c.get(f"/api/forecast?key={i}").json()
    assert r["ready"] and r["days"][0]["kwh"] < 0 and r["days"][0]["lo"] < r["days"][0]["kwh"]


def test_national_holidays(make):  # noqa: F811
    """沒填在設定檔的國定假日也要當假日；廠區照常上班時可以用 workdays 改回來。"""
    day = lambda y, m, d: int(calendar.timegm((y, m, d, 0, 0, 0))) - 8 * 3600
    f = make().app.state.forecast
    assert f._holiday(day(2027, 1, 1)) and f._holiday(day(2026, 9, 25)) and not f._holiday(day(2027, 1, 4))
    f._kinds.clear()
    f.site.workdays = frozenset({"2027-01-01"})
    assert not f._holiday(day(2027, 1, 1))


def test_viewer_cannot_see(make):  # noqa: F811
    c = make()
    c.post("/api/setup", json={"name": "boss", "password": "pass-word-1"})
    c.post("/api/users", json={"name": "owner", "password": "pass-word-2", "role": "viewer"})
    c.cookies.clear()
    c.post("/api/login", json={"name": "owner", "password": "pass-word-2"})
    assert c.get("/api/forecast").status_code == 403


def test_band():
    assert band([-3.0, 1.0]) == (-3, 1) and band([2.0, 3.0]) == (0, 3)
    a, b = band([float(x) for x in range(-50, 51)])
    assert (a, b) == (-40, 40) and set(METHODS) == {"r5", "r10", "w4"}
