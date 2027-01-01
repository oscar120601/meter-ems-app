"""負荷持續曲線，標出契約容量（任務單 24-6）。"""
from __future__ import annotations

import io
import json
import time
from datetime import datetime, timedelta, timezone

import openpyxl
import pytest
from fastapi.testclient import TestClient

from meter_ems import config, tariff
from meter_ems.accounts import Accounts
from meter_ems.analysis import Analysis
from meter_ems.queries import Queries
from meter_ems.server import create_app
from meter_ems.store import B15, Store
from meter_ems.tariff import Cost
from meter_ems.virtual import Virtuals
from tests.test_widgets_layout import WEB, _run_node

TZ = timezone(timedelta(hours=8))
DAY = 86400
OFF = 8 * 3600


def _ts(y, m, d, h=0, mi=0) -> int:
    return int(datetime(y, m, d, h, mi, tzinfo=TZ).timestamp())


def _make_site(circuits, *, contract_kw=200.0, tariff_cfg=None, alerts_cfg=None):
    site_d = {"name": "測試廠", "utc_offset_h": 8}
    if contract_kw is not None:
        site_d["contract_kw"] = contract_kw
    if tariff_cfg is not None:
        site_d["tariff"] = tariff_cfg
    if alerts_cfg is not None:
        site_d["alerts"] = alerts_cfg
    devs = []
    for spec in circuits:
        cid, role, pts = spec[:3]
        extra = spec[3] if len(spec) > 3 else {}
        d = {
            "id": cid, "line": "L", "topic": cid,
            "name": extra.get("name", cid),
            "category": extra.get("category", "空調"),
            "area": extra.get("area", "1F"),
            "role": role,
            "points": {p: {"path": p} for p in pts},
        }
        if extra.get("parent"):
            d["parent"] = extra["parent"]
        devs.append(d)
    return config.parse({"site": site_d, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}], "devices": devs})


def _put_agg15(st: Store, pid: str, rows: list[tuple[int, float, int]], *, rolled_to: int | None = None):
    p = st.ids[pid]
    st.db.executemany(
        "insert or replace into agg15 values(?,?,?,?,?,?,?)",
        [(p, t, v, v, v, v, n) for t, v, n in rows],
    )
    if rolled_to is not None:
        st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(rolled_to),))
    st.db.commit()


def _patch_now(monkeypatch, now_dt: datetime):
    class Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_dt.astimezone(tz)

    monkeypatch.setattr(tariff, "datetime", Now)
    monkeypatch.setattr(tariff.time, "time", now_dt.timestamp)


def _dummy_collector():
    return type("Col", (), {"workers": []})()


# ==================================================================== 1. 與電費頁一致
def test_matches_tariff_with_missing_thin_and_current_month(tmp_path, monkeypatch):
    """總用電選完整月份與進行中月份，最高需量和發生時間都與電費頁完全相同（含缺迴路、讀值太少、同高取最早）。"""
    now = datetime(2026, 12, 10, 14, 22, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    site = _make_site([
        ("b1", "branch", ("power_kw", "energy_kwh"), {"name": "分路一"}),
        ("b2", "branch", ("power_kw", "energy_kwh"), {"name": "分路二"}),
    ], contract_kw=220)
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    nov0, dec0 = _ts(2026, 11, 1), _ts(2026, 12, 1)
    now_b15 = int(now.timestamp()) // B15 * B15
    miss_t = _ts(2026, 11, 5, 10, 0)
    thin_t = _ts(2026, 11, 8, 15, 0)
    tie1 = _ts(2026, 11, 12, 13, 0)
    tie2 = _ts(2026, 11, 18, 13, 0)
    dec_peak = _ts(2026, 12, 5, 11, 30)
    ongoing = now_b15  # 進行中 14:15~14:30，不能算

    r1, r2 = [], []
    for t in range(nov0, dec0, B15):
        v1 = 150.123456 if t in (tie1, tie2) else 90.0
        v2 = 100.0 if t in (tie1, tie2) else 60.0
        n1 = 1 if t == thin_t else 15
        if t == thin_t:
            v1 = 400.0  # 讀值不到平常一半，電費頁與持續曲線都要略過
        r1.append((t, v1, n1))
        if t != miss_t:
            r2.append((t, 500.0 if t == miss_t else v2, 15))
    for t in range(dec0, now_b15 + B15, B15):
        v1 = 160.5 if t == dec_peak else (999.0 if t == ongoing else 80.0)
        v2 = 95.25 if t == dec_peak else (999.0 if t == ongoing else 50.0)
        r1.append((t, v1, 15))
        r2.append((t, v2, 15))
    _put_agg15(st, "b1:power_kw", r1, rolled_to=now_b15 + B15)
    _put_agg15(st, "b2:power_kw", r2, rolled_to=now_b15 + B15)

    q = Queries(site, st)
    cost = Cost(Analysis(q))
    rep = cost.report()
    by_m = {m["month"]: m for m in rep["months"]}

    d_nov = cost.duration("total", nov0, dec0, now=int(now.timestamp()))
    assert d_nov["max_kw"] == by_m["2026-11"]["max_kw"] == pytest.approx(250.123456)
    assert d_nov["max_at"] == by_m["2026-11"]["max_at"] == tie1  # 同高取最早
    assert d_nov["missing_h"] == pytest.approx(0.5)  # 缺迴路 1 格 + 讀值太少 1 格

    d_dec = cost.duration("total", dec0, _ts(2026, 12, 11), now=int(now.timestamp()))
    assert d_dec["max_kw"] == by_m["2026-12"]["max_kw"] == pytest.approx(255.75)
    assert d_dec["max_at"] == by_m["2026-12"]["max_at"] == dec_peak
    assert d_dec["missing_h"] == 0.0  # 還沒到的時間和進行中的那一格都不算缺


# ==================================================================== 2. 讀取間隔中途改過
def test_polling_interval_change_judged_per_calendar_month(tmp_path, monkeypatch):
    """跨月期間讀取間隔由 1 分鐘改成 5 分鐘：兩個月各自依該曆月平常筆數判斷，即使只查部分日期也一樣。"""
    now = datetime(2026, 12, 20, 12, 0, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    site = _make_site([("m", "main", ("power_kw",))], contract_kw=200)
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    nov0, dec0 = _ts(2026, 11, 1), _ts(2026, 12, 1)
    dec10 = _ts(2026, 12, 10)
    nov_thin = _ts(2026, 11, 29, 10, 0)  # 11 月平常 n=15，n=3 < 7.5 應排除
    dec_ok = _ts(2026, 12, 2, 10, 0)     # 12 月平常 n=3，n=3 正常保留
    dec_thin = _ts(2026, 12, 3, 10, 0)   # 12 月平常 n=3，n=1 < 1.5 應排除

    rows = []
    for t in range(nov0, dec0, B15):
        rows.append((t, 500.0 if t == nov_thin else 100.0, 3 if t == nov_thin else 15))
    for t in range(dec0, dec10, B15):
        if t == dec_thin:
            rows.append((t, 600.0, 1))
        elif t == dec_ok:
            rows.append((t, 280.0, 3))
        else:
            rows.append((t, 120.0, 3))
    _put_agg15(st, "m:power_kw", rows, rolled_to=dec10)

    q = Queries(site, st)
    cost = Cost(Analysis(q))
    # 故意只查 11/28～12/5（跨兩個月且各只取一部分）
    res = cost.duration("total", _ts(2026, 11, 28), _ts(2026, 12, 5), now=int(now.timestamp()))
    assert res["max_kw"] == 280.0 and res["max_at"] == dec_ok
    assert res["contract"]["over_h"] == pytest.approx(0.25)
    assert res["missing_h"] == pytest.approx(0.5)  # nov_thin 與 dec_thin 各 1 格


# ==================================================================== 3. 短尖峰（一年 1 格）
def test_single_15min_spike_in_full_year_preserved(tmp_path, monkeypatch):
    """一年 366 天裡只有一個 15 分鐘衝高：最高值、0.25 小時、曲線端點與表格都要保留。"""
    end = _ts(2026, 12, 31)
    start = end - 366 * DAY
    now = datetime(2026, 12, 31, 12, 0, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    site = _make_site([("m", "main", ("power_kw",))], contract_kw=240)
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    spike_t = start + 123 * DAY + 14 * 3600
    rows = [(t, 380.0 if t == spike_t else 100.0, 15) for t in range(start, end, B15)]
    _put_agg15(st, "m:power_kw", rows, rolled_to=end)

    cost = Cost(Analysis(Queries(site, st)))
    res = cost.duration("total", start, end, now=int(now.timestamp()))
    assert res["cells"] == 366 * 96
    assert res["max_kw"] == 380.0 and res["max_at"] == spike_t
    assert res["contract"]["over_h"] == pytest.approx(0.25)
    assert res["contract"]["near_h"] == pytest.approx(0.25)
    assert len(res["curve"]) <= 500
    assert res["curve"][0] == [0.0, 380.0]
    assert res["curve"][-1] == [100.0, 100.0]
    assert res["table"][0] == [0, 0.0, 380.0]
    assert res["table"][-1] == [100, pytest.approx(366 * 24), 100.0]
    assert len(res["table"]) == 15


# ==================================================================== 4. 超過、接近、負值與非總用電
def test_over_near_boundaries_negative_clamp_and_non_total(tmp_path, monkeypatch):
    """剛好等於契約不算超過、剛好等於 95% 算接近、負值當 0；沒設契約或選單一迴路不給契約。"""
    t0 = _ts(2026, 11, 1)
    t1 = t0 + 10 * B15
    now = datetime(2026, 11, 2, 0, 0, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    site = _make_site(
        [("m", "main", ("power_kw",)), ("b", "branch", ("power_kw",), {"name": "冰機"})],
        contract_kw=200.0,
        alerts_cfg={"contract_ratio": 0.95},
    )
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    # 10 格：200.1(超+近)、200.0(不超+近)、190.0(不超+近)、189.9(皆否)、-25.0(當0)、其餘 100
    vals = [200.1, 200.0, 190.0, 189.9, -25.0, 100.0, 100.0, 100.0, 100.0, 100.0]
    _put_agg15(st, "m:power_kw", [(t0 + i * B15, v, 15) for i, v in enumerate(vals)], rolled_to=t1)
    _put_agg15(st, "b:power_kw", [(t0 + i * B15, 50.0, 15) for i in range(10)], rolled_to=t1)

    cost = Cost(Analysis(Queries(site, st)))
    res = cost.duration("total", t0, t1, now=int(now.timestamp()))
    assert res["contract"]["regular_kw"] == 200.0
    assert res["contract"]["over_h"] == pytest.approx(0.25)   # 只有 200.1
    assert res["contract"]["near_h"] == pytest.approx(0.75)   # 200.1、200.0、190.0
    assert res["contract"]["has_extra"] is False
    assert res["curve"][-1][1] == 0.0  # -25.0 壓成 0

    # 選單一迴路或分類：不給契約
    res_b = cost.duration("b", t0, t1, now=int(now.timestamp()))
    assert res_b["contract"] is None
    res_cat = cost.duration("cat.空調", t0, t1, now=int(now.timestamp()))
    assert res_cat["contract"] is None

    # 沒設契約：總用電也回 None
    site_nc = _make_site([("m", "main", ("power_kw",))], contract_kw=None)
    cost_nc = Cost(Analysis(Queries(site_nc, st)))
    assert cost_nc.duration("total", t0, t1, now=int(now.timestamp()))["contract"] is None


# ==================================================================== 5. 多種契約（半尖峰／週六／離峰）
def test_multi_tier_contract_uses_period_limit(tmp_path, monkeypatch):
    """離峰超過經常契約但未超離峰契約不算超過；尖峰與超離峰才算超過。"""
    # 2026-07-13 星期一（夏月）：00:00~09:00 離峰、09:00~16:00 半尖峰、16:00~22:00 尖峰
    d0 = _ts(2026, 7, 13, 0, 0)
    d1 = d0 + DAY
    now = datetime(2026, 7, 15, 0, 0, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    site = _make_site(
        [("m", "main", ("power_kw",))],
        contract_kw=200.0,
        tariff_cfg={"plan": "hv3", "semi_kw": 50.0, "sat_kw": 50.0, "off_kw": 100.0},
    )
    # 可用契約：尖峰 200、半尖峰 250、週六半尖峰 300、離峰 400
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    t_off_ok = _ts(2026, 7, 13, 2, 0)     # 離峰 350（>200，但 <=400 且 <380）：不超不近
    t_off_over = _ts(2026, 7, 13, 3, 0)   # 離峰 410（>400）：超+近
    t_semi_near = _ts(2026, 7, 13, 10, 0) # 半尖峰 240（>200，<=250，>=237.5）：不超+近
    t_peak_over = _ts(2026, 7, 13, 17, 0) # 尖峰 210（>200）：超+近
    special = {t_off_ok: 350.0, t_off_over: 410.0, t_semi_near: 240.0, t_peak_over: 210.0}
    rows = [(t, special.get(t, 100.0), 15) for t in range(d0, d1, B15)]
    _put_agg15(st, "m:power_kw", rows, rolled_to=d1)

    cost = Cost(Analysis(Queries(site, st)))
    res = cost.duration("total", d0, d1, now=int(now.timestamp()))
    c = res["contract"]
    assert c["regular_kw"] == 200.0
    assert c["has_extra"] is True
    assert c["over_h"] == pytest.approx(0.5)   # 只有 t_off_over + t_peak_over
    assert c["near_h"] == pytest.approx(0.75)  # 加上 t_semi_near


# ==================================================================== 6. 有加有減（扣下層電表）與虛擬點位
def test_sum_subtracts_submeter_drops_missing_sub_and_supports_virtual(tmp_path, monkeypatch):
    """合計扣掉下層電表、缺被扣的那顆那一格不算、扣成負的當 0，並支援虛擬點位。"""
    t0 = _ts(2026, 11, 1)
    t1 = t0 + 8 * B15
    now = datetime(2026, 11, 2, 0, 0, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    site = _make_site([
        ("a", "branch", ("power_kw",), {"name": "總空調盤", "category": "空調"}),
        ("b", "branch", ("power_kw",), {"name": "樓層照明", "category": "照明", "parent": "a"}),
    ], contract_kw=200)
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    # 8 格：
    # 0..4: a=100, b=30 -> 淨值 70
    # 5:    a=100, b 缺資料 -> 這一格不算！
    # 6:    a=50, b=80 -> 50-80=-30 -> 當成 0
    # 7:    a=120, b=20 -> 淨值 100
    a_rows = [(t0 + i * B15, v, 15) for i, v in enumerate([100, 100, 100, 100, 100, 100, 50, 120])]
    b_rows = [(t0 + i * B15, v, 15) for i, v in [(0, 30), (1, 30), (2, 30), (3, 30), (4, 30), (6, 80), (7, 20)]]
    _put_agg15(st, "a:power_kw", a_rows, rolled_to=t1)
    _put_agg15(st, "b:power_kw", b_rows, rolled_to=t1)

    q = Queries(site, st)
    cost = Cost(Analysis(q))
    res = cost.duration("cat.空調", t0, t1, now=int(now.timestamp()))
    assert res["cells"] == 7  # 第 5 格缺 b 不算
    assert res["missing_h"] == pytest.approx(0.25)
    assert res["max_kw"] == pytest.approx(100.0)
    assert res["curve"][-1][1] == 0.0  # 第 6 格 -30 壓成 0

    # 虛擬點位（a + b）
    vm = Virtuals(q)
    saved = vm.save({"name": "合併測試", "kind": "meter", "terms": [{"id": "a", "k": 1}, {"id": "b", "k": 1}]}, "tester")
    vid = saved["id"]
    vres = cost.duration(vid, t0, t1, now=int(now.timestamp()))
    assert vres["cells"] == 7  # 第 5 格缺來源 b 不算
    assert vres["max_kw"] == pytest.approx(140.0)  # 120 + 20
    assert vres["contract"] is None


# ==================================================================== 7. 缺資料（中間斷線、開頭沒資料、只剩較粗舊記錄）
def test_missing_data_gap_late_start_and_no_coarse_fallback(tmp_path, monkeypatch):
    """中間斷線算缺漏且右端不掉 0；開頭沒資料給 first 不算缺漏；只剩 60 分鐘 trend 不拿來充數。"""
    t0 = _ts(2026, 11, 1)
    t1 = _ts(2026, 11, 11)
    start_data = _ts(2026, 11, 3)  # 前兩天沒有 15 分鐘資料，只有 60 分鐘 trend
    gap0, gap1 = _ts(2026, 11, 6, 0, 0), _ts(2026, 11, 6, 12, 0)  # 中間斷線 12 小時
    now = datetime(2026, 11, 12, 0, 0, tzinfo=TZ)
    _patch_now(monkeypatch, now)

    site = _make_site([("m", "main", ("power_kw",))], contract_kw=200)
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    # 前兩天塞 60 分鐘 trend（500 kW），不能被當成 15 分鐘需量！
    p = st.ids["m:power_kw"]
    st.db.executemany(
        "insert into trend values(?,?,?,?,?,?,?,?)",
        [(p, 3600, t, 500.0, 500.0, 500.0, 500.0, 60) for t in range(t0, start_data, 3600)],
    )
    rows = [(t, 120.0, 15) for t in range(start_data, t1, B15) if not (gap0 <= t < gap1)]
    _put_agg15(st, "m:power_kw", rows, rolled_to=t1)

    cost = Cost(Analysis(Queries(site, st)))
    res = cost.duration("total", t0, t1, now=int(now.timestamp()))
    assert res["first"] == start_data
    assert res["max_kw"] == 120.0  # 沒有吃到 500 kW 的 60 分鐘舊資料
    assert res["curve"][-1][1] == 120.0  # 缺資料不會把右端拉成 0
    assert res["missing_h"] == pytest.approx(12.0)  # 只算中間斷線 12 小時，不含前兩天
    assert res["have_h"] == pytest.approx(8 * 24 - 12)
    assert res["coverage"] == pytest.approx((8 * 24 - 12) / (10 * 24))

    # 只查前兩天（只有 60 分鐘 trend、完全沒 15 分鐘）：0 格
    res_old = cost.duration("total", t0, start_data, now=int(now.timestamp()))
    assert res_old["cells"] == 0 and res_old["curve"] == []


# ==================================================================== 8. 期間邊界、錯誤輸入、重算與權限（API）
def test_api_boundaries_errors_recalc_and_auth(tmp_path, monkeypatch):
    """頭尾不滿 15 分鐘、366/367 天、未來時間、無功率 400、修正數值重算、權限（檢視者 200／未登入 401）。"""
    now = datetime(2026, 12, 20, 12, 0, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    monkeypatch.setattr("meter_ems.server.time.time", now.timestamp)

    site = _make_site([
        ("m", "main", ("power_kw",), {"name": "總表"}),
        ("e_only", "branch", ("energy_kwh",), {"name": "只有度數", "category": "照明"}),
    ], contract_kw=200)
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    nov0, dec0 = _ts(2026, 11, 1), _ts(2026, 12, 1)
    spike_t = _ts(2026, 11, 15, 10, 0)
    rows = [(t, 350.0 if t == spike_t else 100.0, 15) for t in range(nov0, _ts(2026, 12, 20, 12, 0), B15)]
    _put_agg15(st, "m:power_kw", rows, rolled_to=_ts(2026, 12, 20, 12, 0))

    acc = Accounts(tmp_path)
    app = create_app(site, st, _dummy_collector(), accounts=acc)
    c = TestClient(app, headers={"X-EMS": "1"})

    # 頭尾不滿 15 分鐘（11/15 09:50 ～ 11/15 10:20 只有 10:00 這 1 格整格）
    r_part = c.get("/api/duration", params={"key": "total", "from": spike_t - 600, "to": spike_t + 1200})
    assert r_part.status_code == 200
    assert r_part.json()["cells"] == 1 and r_part.json()["max_kw"] == 350.0

    # 366 天可以、367 天回 400、明天回 400、今日午夜（未來但今天內）可以
    today0 = _ts(2026, 12, 20, 0, 0)
    assert c.get("/api/duration", params={"key": "total", "from": today0 + DAY - 366 * DAY, "to": today0 + DAY}).status_code == 200
    assert c.get("/api/duration", params={"key": "total", "from": today0 + DAY - 367 * DAY, "to": today0 + DAY}).status_code == 400
    assert c.get("/api/duration", params={"key": "total", "from": today0, "to": today0 + DAY + 60}).status_code == 400

    # 找不到迴路、只有度數沒有功率的迴路與分類 → 400 並寫白話原因
    for bad_key in ("nope", "e_only", "cat.照明"):
        rb = c.get("/api/duration", params={"key": bad_key, "from": nov0, "to": dec0})
        assert rb.status_code == 400 and rb.json()["detail"]

    # 先查結束月份（進暫存）→ 修正數值把 350 改成 150 → 再查立刻更新（不拿舊暫存）
    r1 = c.get("/api/duration", params={"key": "total", "from": nov0, "to": dec0}).json()
    assert r1["max_kw"] == 350.0 and r1["contract"]["over_h"] == pytest.approx(0.25)

    fx_preview = c.post("/api/fixes/preview", json={"pid": "m:power_kw", "t0": spike_t, "t1": spike_t + B15, "above": 300, "below": None})
    # 未建帳號非試用不可透過 API 修正，改直接呼叫同一個 Fixes 物件或建帳號；我們建帳號順便測權限！
    acc.add("boss", "secret1234", "admin")
    acc.add("owner", "secret1234", "viewer")
    assert c.get("/api/duration", params={"key": "total", "from": nov0, "to": dec0}).status_code == 401

    c_owner = TestClient(app, headers={"X-EMS": "1"})
    assert c_owner.post("/api/login", json={"name": "owner", "password": "secret1234"}).status_code == 200
    assert c_owner.get("/api/duration", params={"key": "total", "from": nov0, "to": dec0}).status_code == 200

    c_boss = TestClient(app, headers={"X-EMS": "1"})
    assert c_boss.post("/api/login", json={"name": "boss", "password": "secret1234"}).status_code == 200
    pv = c_boss.post("/api/fixes/preview", json={"pid": "m:power_kw", "t0": spike_t, "t1": spike_t + B15, "above": 300}).json()
    assert pv["count"] == 1
    assert c_boss.post("/api/fixes", json={"pid": "m:power_kw", "t0": spike_t, "t1": spike_t + B15, "above": 300, "below": None, "how": "set", "value": 150.0, "note": "修正尖峰", "count": 1}).status_code == 200

    r2 = c_owner.get("/api/duration", params={"key": "total", "from": nov0, "to": dec0}).json()
    assert r2["max_kw"] == 150.0 and r2["contract"]["over_h"] == 0.0

    # Excel 下載（/api/table.xlsx）帶 notes，檢視者可用且「說明」頁含期間與文字
    rx = c_owner.post("/api/table.xlsx", json={
        "name": "負荷持續曲線",
        "head": ["占時間（%）", "時數", "達到多少以上（kW）"],
        "rows": r2["table"],
        "notes": [["期間", "2026-11-01 00:00 到 2026-12-01 00:00"], ["最高需量", "最高 150 kW（2026-11-15 10:00）"]],
    })
    assert rx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(rx.content))
    assert wb.sheetnames == ["資料", "說明"]
    data_rows = list(wb["資料"].iter_rows(values_only=True))
    assert len(data_rows) == 16  # 標題 + 15 列
    assert data_rows[1][:2] == (0, 0)
    info_rows = list(wb["說明"].iter_rows(values_only=True))
    assert any(r[0] == "期間" and "2026-11-01" in str(r[1]) for r in info_rows)
    assert any(r[0] == "最高需量" and "150 kW" in str(r[1]) for r in info_rows)


# ==================================================================== 9. 總用電需量偏低提醒
def test_total_underestimated_warnings(tmp_path, monkeypatch):
    """沒有總表、總表沒功率、或分路有缺功率時，總用電給提醒；選單一迴路不給提醒。"""
    t0, t1 = _ts(2026, 11, 1), _ts(2026, 11, 2)
    now = datetime(2026, 11, 3, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    site = _make_site([
        ("m_kwh", "main", ("energy_kwh",), {"name": "總表只有度數"}),
        ("b1", "branch", ("power_kw", "energy_kwh"), {"name": "分路一"}),
    ], contract_kw=200)
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())
    _put_agg15(st, "b1:power_kw", [(t, 80.0, 15) for t in range(t0, t1, B15)], rolled_to=t1)

    cost = Cost(Analysis(Queries(site, st)))
    res = cost.duration("total", t0, t1, now=int(now.timestamp()))
    assert any("總表沒有功率" in w for w in res["warnings"])
    assert cost.duration("b1", t0, t1, now=int(now.timestamp()))["warnings"] == []


# ==================================================================== 9b. 表格每列與曲線精確核對（S2）
def test_table_and_curve_exact_values_small_n(tmp_path, monkeypatch):
    """用 10 格互不相同的數值逐列比對表格 15 列與曲線 11 點，確認 ceil(n*p/100)-1 不差一格。"""
    t0 = _ts(2026, 11, 1)
    t1 = t0 + 10 * B15
    now = datetime(2026, 11, 2, tzinfo=TZ)
    _patch_now(monkeypatch, now)
    site = _make_site([("m", "main", ("power_kw",))], contract_kw=200)
    st = Store(tmp_path / "m.db")
    st.register(site.point_ids())

    # 故意打亂順序寫入 100..1000，確認排序與每一列索引完全精確
    raw_vals = [400.0, 1000.0, 200.0, 800.0, 100.0, 900.0, 600.0, 300.0, 700.0, 500.0]
    _put_agg15(st, "m:power_kw", [(t0 + i * B15, v, 15) for i, v in enumerate(raw_vals)], rolled_to=t1)

    res = Cost(Analysis(Queries(site, st))).duration("total", t0, t1, now=int(now.timestamp()))
    assert res["cells"] == 10 and res["have_h"] == pytest.approx(2.5)
    assert res["table"] == [
        [0, 0.0, 1000.0],
        [0.5, 0.0125, 1000.0],
        [1, 0.025, 1000.0],
        [2, 0.05, 1000.0],
        [5, 0.125, 1000.0],
        [10, 0.25, 1000.0],
        [20, 0.5, 900.0],
        [30, 0.75, 800.0],
        [40, 1.0, 700.0],
        [50, 1.25, 600.0],
        [60, 1.5, 500.0],
        [70, 1.75, 400.0],
        [80, 2.0, 300.0],
        [90, 2.25, 200.0],
        [100, 2.5, 100.0],
    ]
    assert res["curve"] == [
        [0.0, 1000.0],
        [10.0, 1000.0],
        [20.0, 900.0],
        [30.0, 800.0],
        [40.0, 700.0],
        [50.0, 600.0],
        [60.0, 500.0],
        [70.0, 400.0],
        [80.0, 300.0],
        [90.0, 200.0],
        [100.0, 100.0],
    ]


# ==================================================================== 10. 前端小部件、文字、表格、選單、翻期、下載
def test_widget_chart_texts_table_dropdown_flip_and_csv():
    """驗證前端 duration 小部件：4.3 全部 6 種文字與顏色、契約線、提示、15 列降冪表格、只列有功率的選單、翻期、整頁時間與 CSV 附說明。"""
    from meter_ems.quantities import QUANTITIES
    from meter_ems.units import choices

    qs = {k: {"name": v.name, "unit": v.unit, "group": v.group, "digits": v.digits,
              "counter": v.counter, "use": v.use, "states": v.states, "dim": v.dim,
              "units": [] if v.states else choices(v.dim)} for k, v in QUANTITIES.items()}
    site = {
        "name": "測試廠", "utc_offset_h": 8, "categories": ["空調", "照明"],
        "places": [], "equips": [], "boards": {}, "quantities": qs,
        "sums": {"total": [["m1", []]], "cat.空調": [["m1", []]], "cat.照明": []},
        "circuits": [
            {"id": "m1", "name": "冰機1", "role": "branch", "category": "空調", "quantities": ["power_kw", "energy_kwh"]},
            {"id": "e1", "name": "只有度數", "role": "branch", "category": "照明", "quantities": ["energy_kwh"]},
        ],
    }
    now_ts = _ts(2026, 12, 15, 14, 30)
    js = lambda n: json.dumps((WEB / n).read_text(encoding="utf-8"))
    out = _run_node(f"""
const vm = require('node:vm');
const SITE = {json.dumps(site, ensure_ascii=False)};
const NOW = {now_ts};
let lastBlob = null;
const ctx = {{
  SITE, DAY: 86400, ME: {{user: {{role: 'viewer'}}}},
  nowS: () => NOW,
  nf: (v, d = 0) => v == null ? '—' : Number(v).toLocaleString('en-US', {{minimumFractionDigits: d, maximumFractionDigits: d}}),
  esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${{c.charCodeAt(0)}};`),
  local: (t) => new Date((t + 28800) * 1000),
  toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
  md: (t) => new Date((t + 28800) * 1000).toISOString().slice(5, 10),
  kwh: (v) => v == null ? '—' : Number(v).toLocaleString('en-US', {{maximumFractionDigits: 1}}),
  isGroup: (id) => id === 'total' || id.startsWith('cat.'), groupName: (s) => s,
  circuitOf: (id) => SITE.circuits.find((c) => c.id === id), ownName: () => '', pointTag: () => '', tagOf: () => '',
  qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [], full: (v) => Math.round(v * 100) + '%',
  api: async () => ({{}}),
  Blob: class {{ constructor(parts) {{ this.text = parts.join(''); }} }},
  URL: {{ createObjectURL: (b) => {{ lastBlob = b.text; return 'blob:1'; }}, revokeObjectURL() {{}} }},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  addEventListener() {{}}, removeEventListener() {{}},
  localStorage: {{getItem: () => null, setItem() {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  document: {{
    documentElement: {{dataset: {{}}}},
    addEventListener() {{}},
    querySelectorAll: () => [],
    createElement: () => ({{ click() {{}}, set href(v) {{}}, set download(v) {{}} }}),
  }},
  console, setTimeout: () => 0, clearTimeout() {{}},
}};
vm.createContext(ctx);
// 載入 app.js 裡的 label / sources / sourceOptions
const appSrc = {js("app.js")};
const appCut = appSrc.slice(appSrc.indexOf('const label ='), appSrc.indexOf('const qOf ='));
vm.runInContext(appCut + '\\nglobalThis.sourceOptions = sourceOptions;', ctx);
for (const [src, name] of [
  [{js("theme.js")}, 'Theme'],
  [{js("zoom.js")}, 'Zoom'],
  [{js("plot.js")}, 'Plot'],
  [{js("widgets.js")}, 'Widgets'],
  [{js("board_layout.js")}, 'BoardLayout'],
]) vm.runInContext(src + `\\nglobalThis.${{name}} = ${{name}};`, ctx);

const W = ctx.Widgets, Zoom = ctx.Zoom;
const baseResp = {{
  key: 'total', name: '總用電', from: NOW - 90 * 86400, to: NOW, from_cell: NOW - 90 * 86400, to_cell: NOW,
  cells: 8640, have_h: 2160, missing_h: 0, coverage: 1, first: NOW - 90 * 86400,
  max_kw: 266.3, max_at: { _ts(2026, 11, 30, 13, 15) },
  contract: {{regular_kw: 240, ratio: 0.95, over_h: 178, near_h: 431, has_extra: false}},
  curve: [[0, 266.3], [5, 244], [100, 80]],
  table: [[0, 0, 266.3], [0.5, 10.8, 260], [1, 21.6, 255], [2, 43.2, 250], [5, 108, 244], [10, 216, 230], [20, 432, 210], [30, 648, 195], [40, 864, 180], [50, 1080, 165], [60, 1296, 150], [70, 1512, 135], [80, 1728, 120], [90, 1944, 100], [100, 2160, 80]],
  warnings: [],
}};

(async () => {{
  const def = W.TYPES.duration;
  const order = Object.keys(W.TYPES);
  const afterHist = order.indexOf('duration') === order.indexOf('hist') + 1;
  const minSz = ctx.BoardLayout.MIN_SIZES.duration;

  // 1. 只列有功率的選單
  const allOpts = ctx.sourceOptions('total', false);
  const pwrOpts = ctx.sourceOptions('total', true);

  // 2. 有契約且超約 + 滑鼠提示 + 契約線 + 表格順序（不被反轉）
  const urls = [];
  const mkC = (win) => ({{page: null, win, w: 600, h: 400, colors: () => ['#2685ff']}});
  const m1 = await def.data({{...def.opts}}, async (u) => {{ urls.push(u); return baseResp; }}, mkC(W.windowOf({{type: 'duration', opts: {{}}}}, null, null, null, NOW)));
  const chartOpt = m1.blocks[0].option;
  const tip5 = chartOpt.tooltip.formatter([{{value: [5, 244]}}]);
  const tblBlocks = W.toTableBlocks({{type: 'duration'}}, m1);
  const tblRows = tblBlocks.find((b) => b.type === 'table').rows;
  W.csv({{type: 'duration', title: '', opts: {{}}}}, m1, null, null, null);
  const csvText = lastBlob;

  // 3. 沒超約、沒設契約、多種契約、缺資料（<95% warn vs >=95% normal）、需量偏低提醒、少於 5 格
  const mkBig = (win) => ({{page: null, win, w: 900, h: 600, big: true, colors: () => ['#2685ff']}});
  const mkPng = (win) => ({{page: null, win, w: 1136, h: 520, big: false, forPng: true, colors: () => ['#2685ff']}});
  const mkSmall = (win) => ({{page: null, win, w: 310, h: 160, big: false, colors: () => ['#2685ff']}});
  const mNoOver = await def.data({{...def.opts}}, async () => ({{...baseResp, contract: {{regular_kw: 240, ratio: 0.95, over_h: 0, near_h: 0, has_extra: false}}}}), mkC(null));
  const mNoCk = await def.data({{...def.opts}}, async () => ({{...baseResp, contract: null}}), mkC(null));
  const mExtra = await def.data({{...def.opts}}, async () => ({{...baseResp, contract: {{...baseResp.contract, has_extra: true}}}}), mkBig(null));
  const mGapWarn = await def.data({{...def.opts}}, async () => ({{...baseResp, first: baseResp.from_cell + 86400, missing_h: 12, coverage: 0.9}}), mkBig(null));
  const mGapOk = await def.data({{...def.opts}}, async () => ({{...baseResp, missing_h: 12, coverage: 0.98}}), mkBig(null));
  const mLow = await def.data({{...def.opts}}, async () => ({{...baseResp, warnings: ['案場沒有總表，用分路加總。沒裝電表的負載和變壓器損失沒有算到，實際需量會比較高']}}), mkBig(null));
  const mSmall = await def.data({{...def.opts}}, async () => ({{...baseResp, cells: 4}}), mkC(null));

  // 3b. 第 1 輪審查必改 1 + S1：小卡片多項說明摺疊成一行；放大、看表格、下載圖片列出全部；小部件／放大／圖片皆顯示對象名稱
  const manyResp = {{...baseResp, contract: {{...baseResp.contract, has_extra: true}}, first: baseResp.from_cell + 86400, missing_h: 12, coverage: 0.88, warnings: ['案場沒有總表，用分路加總。沒裝電表的負載和變壓器損失沒有算到，實際需量會比較高']}};
  const mCardMany = await def.data({{...def.opts}}, async () => manyResp, mkSmall(null));
  const mCardExtraOnly = await def.data({{...def.opts}}, async () => ({{...baseResp, contract: {{...baseResp.contract, has_extra: true}}}}), mkSmall(null));
  const mBigMany = await def.data({{...def.opts}}, async () => manyResp, mkBig(null));
  const mPngMany = await def.data({{...def.opts}}, async () => manyResp, mkPng(null));
  const mTblMany = W.toTableBlocks({{type: 'duration'}}, mCardMany);
  const mCircuit = await def.data({{key: 'm1', range: '30d'}}, async () => ({{...baseResp, key: 'm1', name: '冰機1', contract: null}}), mkSmall(null));
  const mCat = await def.data({{key: 'cat.空調', range: '30d'}}, async () => ({{...baseResp, key: 'cat.空調', name: '空調合計', contract: null}}), mkSmall(null));

  // 4. 翻期與整頁時間
  const cfg = {{type: 'duration', opts: {{key: 'total', range: '30d'}}}};
  const f1 = W.stepFlip(cfg, null, -1, NOW);
  const fi1 = W.flipInfo(cfg, null, f1, NOW);
  const pg = Zoom.pageRange('month', NOW, 28800);
  const followsPage = W.follows(cfg);
  const winPage = W.windowOf(cfg, pg, null, null, NOW);

  return {{
    name: def.name, cat: def.cat, size: def.size, every: def.every, afterHist, minSz,
    inTabular: W.TABULAR.has('duration'), inTimeDesc: W.TIME_DESC.has('duration'),
    allHasE1: allOpts.includes('e1') && allOpts.includes('cat.照明'),
    pwrExcludesE1: !pwrOpts.includes('e1') && !pwrOpts.includes('cat.照明') && pwrOpts.includes('m1') && pwrOpts.includes('total'),
    markText: chartOpt.series[0].markLine.label.formatter,
    markVal: chartOpt.series[0].markLine.data[0].yAxis,
    tip5,
    m1Texts: m1.blocks.filter((b) => b.type === 'text'),
    tblFirst: tblRows[0], tblLast: tblRows.at(-1), tblLen: tblRows.length,
    csvText,
    mNoOver: mNoOver.blocks.filter((b) => b.type === 'text'),
    mNoCk: mNoCk.blocks.filter((b) => b.type === 'text'),
    mExtra: mExtra.blocks.filter((b) => b.type === 'text'),
    mGapWarn: mGapWarn.blocks.filter((b) => b.type === 'text'),
    mGapOk: mGapOk.blocks.filter((b) => b.type === 'text'),
    mLow: mLow.blocks.filter((b) => b.type === 'text'),
    mSmall: mSmall.blocks,
    mCardMany: mCardMany.blocks.filter((b) => b.type === 'text'),
    mCardExtraOnly: mCardExtraOnly.blocks.filter((b) => b.type === 'text'),
    mBigMany: mBigMany.blocks.filter((b) => b.type === 'text'),
    mPngMany: mPngMany.blocks.filter((b) => b.type === 'text'),
    mTblMany: mTblMany.filter((b) => b.type === 'text'),
    mCircuit: mCircuit.blocks.filter((b) => b.type === 'text'),
    mCat: mCat.blocks.filter((b) => b.type === 'text'),
    flipped: fi1.flipped, followsPage, winPageFrom: winPage.from, winPageKind: winPage.kind,
    url0: urls[0],
  }};
}})().then((r) => console.log(JSON.stringify(r))).catch((e) => {{ console.error(e); process.exit(1); }});
""")
    assert out["name"] == "負荷持續曲線" and out["cat"] == "圖表"
    assert out["size"] == [6, 5] and out["minSz"] == [4, 4] and out["every"] == 300 and out["afterHist"]
    assert out["inTabular"] is True and out["inTimeDesc"] is False
    assert out["allHasE1"] and out["pwrExcludesE1"]
    assert out["markText"] == "契約容量 240 kW" and out["markVal"] == 240
    assert out["tip5"] == "5% 的時間（108 小時）達到 244 kW 以上"
    assert any(b["level"] == "bad" and "超過契約容量 178 小時（占 8.2%），達到 95% 以上 431 小時" in b["text"] for b in out["m1Texts"])
    assert any("總用電" in b["text"] and "最高 266 kW（2026-11-30 13:15）" in b["text"] for b in out["m1Texts"])
    assert out["tblLen"] == 15 and out["tblFirst"][0] == "0.0" and out["tblFirst"][2] == "266.3" and out["tblLast"][0] == "100.0"
    assert "期間" in out["csvText"] and "超過契約容量 178 小時" in out["csvText"]
    assert any("沒有超過契約容量" in b["text"] and b["level"] == "" for b in out["mNoOver"])
    assert any("沒有設定契約容量，圖上不標" in b["text"] for b in out["mNoCk"])
    assert any("圖上的線是經常契約；超過的時數照各時段可用的契約容量計算" in b["text"] for b in out["mExtra"])
    assert any(b["level"] == "warn" and "資料從" in b["text"] and "缺 12 小時的資料，沒有算進去" in b["text"] for b in out["mGapWarn"])
    assert any(b["level"] == "" and "缺 12 小時的資料，沒有算進去" in b["text"] for b in out["mGapOk"])
    assert any(b["level"] == "warn" and "沒有總表" in b["text"] for b in out["mLow"])
    assert len(out["mSmall"]) == 1 and out["mSmall"][0]["text"] == "這段期間沒有資料"
    # 必改 1：沒放大時摺疊成一行並標警告色；沒有警告時用一般色；放大、看表格、PNG 皆列全部
    assert any(b["level"] == "warn" and "⚠ 另有 3 項說明，放大後可看" in b["text"] for b in out["mCardMany"])
    assert not any("沒有總表" in b["text"] for b in out["mCardMany"])
    assert any(b["level"] == "" and "另有 1 項說明，放大後可看" in b["text"] and "⚠" not in b["text"] for b in out["mCardExtraOnly"])
    for full_texts in (out["mBigMany"], out["mPngMany"], out["mTblMany"]):
        joined = "\n".join(b["text"] for b in full_texts)
        assert "圖上的線是經常契約" in joined and "缺 12 小時" in joined and "沒有總表" in joined and "總用電" in joined
    # S1：單一迴路與分類皆看得出對象名稱
    assert any("冰機1" in b["text"] for b in out["mCircuit"])
    assert any("空調合計" in b["text"] for b in out["mCat"])
    assert out["flipped"] is True and out["followsPage"] is True and out["winPageKind"] == "page"
    assert out["url0"].startswith("duration?key=total&from=")
