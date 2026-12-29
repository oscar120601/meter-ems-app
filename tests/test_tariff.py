"""電費試算：用公開算例和手算答案核對。"""
import io
from datetime import date, datetime, timedelta, timezone

import openpyxl
import pytest
from fastapi.testclient import TestClient

from meter_ems import config, tariff
from meter_ems.analysis import Analysis
from meter_ems.queries import Queries
from meter_ems.server import create_app
from meter_ems.store import Store
from meter_ems.tariff import B15, Cost, Rates, Tariff, basic, excess, pf_ratio

TZ = timezone(timedelta(hours=8))


def test_periods():
    r, r2 = Rates("hv3", Tariff()), Rates("hv2", Tariff())
    def spans(x, d):
        p = x.day_periods(date.fromisoformat(d))
        return [(k, h) for h, k in enumerate(p) if h == 0 or p[h - 1] != k]
    assert spans(r, "2026-07-01") == [("off", 0), ("semi", 9), ("peak", 16), ("semi", 22)]
    assert spans(r, "2026-12-01") == [("off", 0), ("semi", 6), ("off", 11), ("semi", 14)]
    assert spans(r, "2026-07-04") == [("off", 0), ("sat", 9)]
    assert spans(r, "2026-12-05") == [("off", 0), ("sat", 6), ("off", 11), ("sat", 14)]
    assert spans(r, "2026-07-05") == spans(r, "2026-09-28") == spans(r, "2026-10-10") == [("off", 0)]     # 週日、教師節、週六國慶
    assert spans(r2, "2026-07-01") == [("off", 0), ("peak", 9)]
    assert [r.summer(date(2026, *x)) for x in ((5, 15), (5, 16), (10, 15), (10, 16))] == [False, True, True, False]
    low = Rates("lv3", Tariff())
    assert [low.summer(date(2026, *x)) for x in ((5, 31), (6, 1), (9, 30), (10, 1))] == [False, True, True, False]


def test_excess_matches_published_examples():
    # 契約 300 kW、需量 336 kW：30 kW × 2 倍 ＋ 6 kW × 3 倍
    x = excess(Rates("hv3", Tariff()), 300, {"peak": 336}, 1)
    assert sum(i["cost"] for i in x) == pytest.approx(223.60 * 30 * 2 + 223.60 * 6 * 3) == pytest.approx(17440.8)
    # 低壓四種契約 10／10／5／5 kW，各時段需量 11／22／30／37：扣掉重複後 1、1、3、2 kW
    x = {i["period"]: i for i in excess(Rates("lv3", Tariff("lv3", 10, 5, 5)), 10, {"peak": 11, "semi": 22, "sat": 30, "off": 37}, 1)}
    assert {k: round(i["kw"], 6) for k, i in x.items()} == {"peak": 1, "semi": 1, "sat": 3, "off": 2}
    assert [round(x[k]["cost"], 2) for k in ("peak", "semi", "off")] == [472.40, 346.40, 188.80]
    assert excess(Rates("hv3", Tariff()), 300, {"peak": 300, "off": 299}, 1) == []


def test_basic_and_power_factor():
    r = Rates("hv3", Tariff("hv3", 0, 20, 100))
    assert basic(r, 200, 1) == pytest.approx(200 * 223.6 + 20 * 44.7)       # 週六加離峰 120，扣掉經常的一半 100
    assert basic(r, 200, 0) == pytest.approx(200 * 166.9 + 20 * 33.3)
    assert [round(pf_ratio(x), 4) for x in (None, .7, .8, .9, .95, 1)] == [0, .01, 0, -.01, -.015, -.015]


def build(tmp_path, monkeypatch, now, months, kw, site=None, points=("power_kw",), role="main", **extra):
    """寫入幾個月的總表資料，kw 是函式(當地時間) → 功率。"""
    s = config.parse({"site": {"utc_offset_h": 8, "contract_kw": 200, **(site or {})}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                      "devices": [{"id": i, "line": "L", "topic": i, "name": n, "category": "照明", "role": ro, "points": {q: {"path": q} for q in points}} for i, n, ro in (("m", "總表", role), ("b", "分路", "branch"))]})
    st = Store(tmp_path / "t.db")
    st.register(s.point_ids())
    t1 = int(now.timestamp()) // B15 * B15
    t0 = int(datetime(*months, 1, tzinfo=TZ).timestamp())
    rows = []
    for t in range(t0, t1, B15):
        v = kw(datetime.fromtimestamp(t, TZ))
        if v is None:
            continue
        for c, f in (("m", 1), ("b", .5)):
            for q in points:
                x = v * f * extra.get(q, 1)
                rows.append((st.ids[f"{c}:{q}"], t, x, x, x, x, 15))
    st.db.executemany("insert into agg15 values(?,?,?,?,?,?,?)", rows)
    st.db.commit()

    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)
    monkeypatch.setattr(tariff, "datetime", Now)
    monkeypatch.setattr(tariff.time, "time", now.timestamp)
    return s, st, Cost(Analysis(Queries(s, st)))


NOW = datetime(2026, 12, 24, 12, 7, tzinfo=TZ)


def test_month_bill_by_hand(tmp_path, monkeypatch):
    # 11 月整月固定 100 kW，其中 11/10 15:00 有一格 250 kW
    _, _, c = build(tmp_path, monkeypatch, NOW, (2026, 11), lambda d: 250 if (d.month, d.day, d.hour, d.minute) == (11, 10, 15, 0) else 100)
    m = c.report()["months"][0]
    # 2026 年 11 月：21 個平日、4 個週六、5 個週日，沒有平日的離峰日；非夏月半尖峰一天 15 小時
    semi, sat = 21 * 15 * 100 + 150 / 4, 4 * 15 * 100
    off = 30 * 24 * 100 - 21 * 15 * 100 - sat
    assert [m["period_kwh"][k] for k in ("peak", "semi", "sat", "off")] == pytest.approx([0, semi, sat, off])
    assert m["energy"] == pytest.approx(semi * 5.47 + sat * 2.41 + off * 2.32)
    assert m["basic"] == pytest.approx(200 * 166.9) and m["over_cost"] == pytest.approx((20 * 2 + 30 * 3) * 166.9)
    assert (m["max_kw"], m["max_period"], m["max_at"]) == (250, "semi", int(datetime(2026, 11, 10, 15, tzinfo=TZ).timestamp()))
    assert m["total"] == pytest.approx(m["basic"] + m["energy"] + m["over_cost"]) and m["done"] and m["whole"] and m["coverage"] == 1
    d = c.month("2026-11")
    assert (d["over_count"], d["over_days"], d["over"][0]["kw"], len(d["days"])) == (1, 1, 250, 30)
    assert [(x["name"], x["kw"]) for x in d["who"]] == [("分路", 125)] and d["rows"][0]["cost"] == pytest.approx(m["energy"] / 2)
    assert c.month("2026-10") is None


def test_season_change_and_reactive(tmp_path, monkeypatch):
    _, _, c = build(tmp_path, monkeypatch, datetime(2026, 11, 2, tzinfo=TZ), (2026, 10), lambda d: 100, points=("power_kw", "reactive_kvar"), reactive_kvar=.75)
    m = c.report()["months"][0]
    assert m["basic"] == pytest.approx(200 * (223.6 * 15 + 166.9 * 16) / 31)
    assert m["pf"] == pytest.approx(.8) and m["pf_adjust"] == 0
    # 10/1～10/15 平日尖峰：扣掉週末 4 天，10/10 是週六 → 11 天 × 6 小時
    assert m["period_kwh"]["peak"] == pytest.approx(11 * 6 * 100)


def test_best_contract(tmp_path, monkeypatch):
    # 一整年：夏月最高 300 kW，非夏月 200 kW
    _, _, c = build(tmp_path, monkeypatch, NOW, (2025, 12), lambda d: 300 if d.month in (6, 7, 8, 9) and d.hour == 17 else 200 if d.hour == 15 else 50)
    a = c.report()["advice"]
    r = c.rates()
    def year(kw):       # 逐月重算
        total = 0
        for m in range(1, 13):
            days = 31 if m in (1, 3, 5, 7, 8, 10, 12) else 28 if m == 2 else 30
            share = {5: 16 / 31, 10: 15 / 31}.get(m, 1 if 6 <= m <= 9 else 0)
            peaks = {"semi": 200, "sat": 200 if share < 1 else 300, "off": 200 if share < 1 else 300}
            if share:
                peaks["peak"] = 300 if 6 <= m <= 9 else 50
            total += days and basic(r, kw, share) + sum(x["cost"] for x in excess(r, kw, peaks, share))
        return total
    assert a["ready"] and a["months"] == 12
    assert a["best_kw"] == min(range(100, 331), key=year) and a["best_cost"] == pytest.approx(year(a["best_kw"]))
    assert a["now_cost"] == pytest.approx(year(200)) and a["saved"] >= 0


def test_missing_cells_do_not_fake_a_low_or_high_demand(tmp_path, monkeypatch):
    _, st, c = build(tmp_path, monkeypatch, NOW, (2026, 11), lambda d: None if d.day in (3, 4, 5) else 100, role="branch")
    st.db.execute("delete from agg15 where p=? and ts<?", (st.ids["b:power_kw"], int(datetime(2026, 11, 3, tzinfo=TZ).timestamp())))
    st.db.commit()
    r = c.report()
    m = r["months"][0]
    assert m["max_kw"] == 150 and m["coverage"] == pytest.approx(25 / 30) and r["advice"]["notes"] and any("沒有總表" in x for x in r["warnings"])
    assert m["kwh"] == pytest.approx(25 * 24 * 150 + 2 * 24 * 100)          # 只有一個迴路有資料的兩天，度數仍計入


def test_empty_and_no_contract(tmp_path, monkeypatch):
    _, _, c = build(tmp_path, monkeypatch, NOW, (2026, 12), lambda d: None)
    assert c.report()["months"] == [] and c.month("2026-12") is None
    (tmp_path / "x").mkdir()
    _, _, c = build(tmp_path / "x", monkeypatch, NOW, (2026, 12), lambda d: 150, site={"contract_kw": None})
    r = c.report()
    assert r["contract_kw"] is None and r["advice"]["best_kw"] <= 150 and any("沒有設定契約容量" in x for x in r["warnings"]) and c.month("2026-12")["over_count"] == 0


@pytest.mark.parametrize("t, word", [({"plan": "x"}, "plan 只能是"), ({"plan": "hv2", "semi_kw": 5}, "沒有半尖峰契約"), ({"pf": 95}, "功率因數"), ({"kw": 1}, "沒有這個設定"),
                                     ({"offdays": ["1/1"]}, "2026-01-01"), ({"rates": {"energy": {"semi": 5}}}, "夏月單價"), ({"rates": {"energy": {"noon": [1, 2]}}}, "沒有 noon"), ("hv3", "格式")])
def test_config_errors(t, word):
    with pytest.raises(config.ConfigError, match=word):
        tariff.parse(t)


def test_own_rates_and_offdays():
    t = tariff.parse({"plan": "hv3", "rates": {"energy": {"semi": [6, 5]}}, "offdays": ["2028-01-03"]})
    r = Rates("hv3", t)
    assert r.energy["semi"] == [6, 5] and r.energy["off"] == (2.53, 2.32) and r.custom and r.day_periods(date(2028, 1, 3)) == ["off"] * 24
    assert Rates("hv2", t).energy["peak"] == (6.75, 6.37)


def test_api_and_excel(tmp_path, monkeypatch):
    s, st, _ = build(tmp_path, monkeypatch, NOW, (2026, 11), lambda d: 210 if d.hour == 15 else 100)

    class Col:
        workers = []
    c = TestClient(create_app(s, st, Col()))
    r = c.get("/api/cost", params={"contract": 220}).json()
    assert r["contract_kw"] == 220 and all(m["over_cost"] == 0 for m in r["months"]) and len(r["compare"]) == 2
    assert c.get("/api/cost", params={"plan": "zz"}).status_code == c.get("/api/cost/month", params={"month": "2020-01"}).status_code == 400
    assert c.get("/api/cost", params={"contract": 0}).status_code == 422
    f = c.get("/api/report/cost", params={"month": "2026-11"})
    wb = openpyxl.load_workbook(io.BytesIO(f.content))
    assert wb.sheetnames == ["每月電費", "2026-11 各迴路", "2026-11 超約時刻", "契約容量試算", "說明"]
    row = dict(zip([x.value for x in wb["每月電費"][1]], [x.value for x in wb["每月電費"][2]]))
    m = c.get("/api/cost").json()["months"][0]
    assert row["合計（元）"] == round(m["total"]) and row["最高需量（kW）"] == 210 and wb["2026-11 超約時刻"].max_row == 1 + 30 * 4
    assert c.get("/api/report/cost", params={"month": "2020-01"}).status_code == 400
