"""全館面積和每平方公尺用電（25-6）。"""
from __future__ import annotations

import io
import math
import time
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_site_settings import SITE as SITE_YAML
from test_site_settings import page, save  # noqa: F401
from test_wizard import env  # noqa: F401
from test_virtual import KW, site_of

from meter_ems import config, tariff
from meter_ems.monthly_pdf import render
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import B15, Store
from meter_ems.templates import ConfigError

DAY, TZ = 86400, timezone(timedelta(hours=8))


def month_start(y: int, m: int) -> int:
    return int(datetime(y, m, 1, tzinfo=TZ).timestamp())


def shift_ym(ym: str, delta: int) -> str:
    y, m = map(int, ym.split("-"))
    k = y * 12 + m - 1 + delta
    return f"{k // 12:04d}-{k % 12 + 1:02d}"


def pdf_text(resp) -> str:
    assert resp.status_code == 200 and resp.headers["content-type"] == "application/pdf"
    return "".join(p.extract_text() for p in PdfReader(io.BytesIO(resp.content)).pages).replace("\n", "")


# ---------------------------------------------------------------- 設定檔檢查
def test_config_floor_m2_valid_and_invalid(tmp_path):
    d = yaml.safe_load(SITE_YAML)
    assert config.parse(d).floor_m2 is None

    for good in (1, 1000, 1234.56, 10_000_000):
        d["site"]["floor_m2"] = good
        assert config.parse(d).floor_m2 == pytest.approx(float(good))

    d["site"]["floor_m2"] = None
    assert config.parse(d).floor_m2 is None

    for bad in ("1000", "abc", "", 0, -1, -0.01, float("inf"), float("-inf"), float("nan"), True, False, 10_000_001):
        d["site"]["floor_m2"] = bad
        with pytest.raises(ConfigError):
            config.parse(d)


# ---------------------------------------------------------------- 系統設定與變更紀錄
def test_site_settings_floor_m2_save_clear_omit_and_history(page):  # noqa: F811
    c, app, f, b = page()
    load = lambda: c.post("/api/config/load", json={}).json()
    assert load()["floor_m2"] is None

    # 寫錯全部拒絕
    for bad in ("abc", 0, -5, True, False, 10_000_001):
        r = save(c, b, floor_m2=bad)
        assert r.status_code == 400, bad

    # 存正確值
    assert save(c, b, floor_m2=1000).status_code == 200
    assert yaml.safe_load(f.read_text(encoding="utf-8"))["site"]["floor_m2"] == 1000
    d2 = load()
    assert d2["floor_m2"] == 1000
    b2 = {k: d2[k] for k in b}

    # 舊網頁沒送 floor_m2 欄位，存其他設定不能清掉面積
    assert save(c, b2, report_by="新單位").status_code == 200
    raw = yaml.safe_load(f.read_text(encoding="utf-8"))["site"]
    assert raw["report_by"] == "新單位" and raw["floor_m2"] == 1000

    # 設定變更紀錄有「全館面積」而且可以還原
    vers = app.state.history.list()["versions"]
    rev_with_area = next(v for v in vers if any("全館面積" in ch["where"] for ch in v["changes"]))
    rev_before = vers[vers.index(rev_with_area) + 1]
    assert any(ch["where"] == "案場 › 全館面積" and ch["new"] == "1000" for ch in rev_with_area["changes"])

    # 清空（送 None）會從 YAML 移除
    d3 = load()
    b3 = {k: d3[k] for k in b}
    assert save(c, b3, floor_m2=None).status_code == 200
    assert "floor_m2" not in yaml.safe_load(f.read_text(encoding="utf-8"))["site"]
    assert load()["floor_m2"] is None

    # 還原回有面積的版本
    app.state.history.restore(rev_with_area["id"], "")
    assert yaml.safe_load(f.read_text(encoding="utf-8"))["site"]["floor_m2"] == 1000
    app.state.history.restore(rev_before["id"], "")
    assert "floor_m2" not in yaml.safe_load(f.read_text(encoding="utf-8"))["site"]


# ---------------------------------------------------------------- 月報每平方公尺用電
def build_monthly(tmp_path, floor_m2: float | None, start_ym: str, end_ym: str, kw_fn=None, skip_fn=None,
                  start_offset_s: int = 0, end_offset_s: int = 0, with_cost: bool = True):
    """建立從 start_ym 到 end_ym（不含 end_ym，或加上偏移）的資料庫與 TestClient。"""
    site = site_of()
    site.floor_m2 = floor_m2
    if with_cost:
        site.contract_kw, site.tariff, site.report_by = 120, tariff.parse({"plan": "hv3"}), "測試公司"
    st = Store(tmp_path / f"eui_{time.time_ns()}.db")
    st.register(site.point_ids())
    y0, m0 = map(int, start_ym.split("-"))
    y1, m1 = map(int, end_ym.split("-"))
    t_start = month_start(y0, m0) + start_offset_s
    t_end = month_start(y1, m1) + end_offset_s
    kw_fn = kw_fn or (lambda k, t: KW[k])
    skip_fn = skip_fn or (lambda k, t: False)
    rows = []
    for k in KW:
        e = 1000.0
        for t in range(t_start, t_end, B15):
            v = kw_fn(k, t)
            e += v / 4
            if not skip_fn(k, t):
                rows.append((st.ids[f"{k}:power_kw"], t, v, v, v, v, 15))
                rows.append((st.ids[f"{k}:energy_kwh"], t, 0, 0, 0, e, 15))
    st.db.executemany("insert into agg15 values(?,?,?,?,?,?,?)", rows)
    st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(t_end),))
    st.db.commit()
    app = create_app(site, st, Collector(site, st))
    return TestClient(app, headers={"X-EMS": "1"}, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8600"), st, site


def recent_months(n: int) -> list[str]:
    """回傳最近 n 個已結束的月份（由舊到新），加上當月。"""
    now = datetime.now(TZ)
    cur = f"{now:%Y-%m}"
    return [shift_ym(cur, -i) for i in range(n, -1, -1)]


def test_monthly_no_floor_area_unchanged(tmp_path):
    ms = recent_months(2)
    c, st, _ = build_monthly(tmp_path, None, ms[0], ms[-1])
    try:
        r = c.get("/api/monthly", params={"month": ms[-2]}).json()
        assert "eui" not in r
        txt = pdf_text(c.get("/api/report/monthly", params={"month": ms[-2]}))
        assert "每平方公尺用電" not in txt and "kWh/m" not in txt
    finally:
        st.close()


def test_monthly_exact_12345_kwh_and_pdf_layout(tmp_path):
    """填 1,000 m²、當月 12,345 度，網頁 JSON 與 PDF 都是 12.35。"""
    ms = recent_months(2)
    target = ms[-2]
    y, m = map(int, target.split("-"))
    y2, m2 = map(int, ms[-1].split("-"))
    hours = (month_start(y2, m2) - month_start(y, m)) / 3600
    # 總表是 m（site_of 裡 KW["m"] = 100），讓 m 在目標月剛好 12,345 kWh
    need_kw = 12345.0 / hours
    c, st, _ = build_monthly(tmp_path, 1000.0, ms[0], ms[-1],
                             kw_fn=lambda k, t: need_kw if k == "m" else KW[k])
    try:
        r = c.get("/api/monthly", params={"month": target}).json()
        assert r["kwh"] == pytest.approx(12345.0, rel=1e-3)
        assert r["eui"]["month"] == pytest.approx(12.345, rel=1e-3)
        assert round(r["eui"]["month"], 2) == 12.35
        assert r["eui"]["rolling12"] is None and r["eui"]["complete_months"] == 2
        txt = pdf_text(c.get("/api/report/monthly", params={"month": target}))
        assert "每平方公尺用電" in txt and "12.35" in txt and "kWh/m" in txt and "面積 1,000 m" in txt
        assert "要連續 12 個月資料完整才能計算，目前有 2 個月" in txt
    finally:
        st.close()


def test_monthly_partial_midmonth_and_missing_meter(tmp_path):
    ms = recent_months(2)
    # 1) 這個月還沒結束（當月已有資料）
    now = datetime.now(TZ)
    cur = ms[-1]
    cur_t0 = month_start(now.year, now.month)
    cur_end = max(cur_t0 + 4 * B15, int(now.timestamp()) // B15 * B15)
    c, st, _ = build_monthly(tmp_path, 500.0, ms[-2], cur, end_offset_s=cur_end - cur_t0)
    try:
        r = c.get("/api/monthly", params={"month": cur}).json()
        assert not r["done"] and r["eui"]["note"] == "partial" and r["eui"]["month"] > 0
        txt = pdf_text(c.get("/api/report/monthly", params={"month": cur}))
        assert "到目前為止" in txt
    finally:
        st.close()

    # 2) 月中才開始有資料
    c, st, _ = build_monthly(tmp_path, 500.0, ms[-2], cur, start_offset_s=9 * DAY)
    try:
        r = c.get("/api/monthly", params={"month": ms[-2]}).json()
        assert r["done"] and not r["whole"] and r["eui"]["note"] == "from_day" and r["eui"]["start_day"] == 10
        txt = pdf_text(c.get("/api/report/monthly", params={"month": ms[-2]}))
        assert "從 10 日開始" in txt
    finally:
        st.close()

    # 3) 總用電的電表沒資料
    t0_target = month_start(*map(int, ms[-2].split("-")))
    c, st, _ = build_monthly(tmp_path, 500.0, ms[0], cur, skip_fn=lambda k, t: k == "m" and t >= t0_target)
    try:
        r = c.get("/api/monthly", params={"month": ms[-2]}).json()
        assert r["missing"] and r["eui"]["month"] is None and r["eui"]["note"] == "missing"
        txt = pdf_text(c.get("/api/report/monthly", params={"month": ms[-2]}))
        assert "每平方公尺用電" in txt and "—" in txt
    finally:
        st.close()


def test_rolling12_complete_11months_5th_missing_and_95_boundary(tmp_path):
    """連續 12 個月（跨年）、只有 11 個月、第 5 個月缺一顆電表、完整率 94.9% 與 95.0% 邊界。"""
    # 取 13 個已結束月份；若最近已結束月是 12 月就往前挑 11 月，確保 12 個月必然跨年
    ms = recent_months(13)
    target = ms[-3] if ms[-2].endswith("-12") else ms[-2]
    idx = ms.index(target)
    span12 = ms[idx - 11:idx + 1]
    end_ym = ms[idx + 1]

    # 1) 12 個月都完整（跨年）
    c, st, _ = build_monthly(tmp_path, 1000.0, span12[0], end_ym, with_cost=False)
    try:
        r = c.get("/api/monthly", params={"month": target}).json()
        eui = r["eui"]
        assert eui["complete_months"] == 12 and eui["rolling12"] is not None
        assert int(eui["from_ym"].split("/")[0]) < int(eui["to_ym"].split("/")[0])    # 跨年
        total_h = (month_start(*map(int, end_ym.split("-"))) - month_start(*map(int, span12[0].split("-")))) / 3600
        assert eui["rolling12"] == pytest.approx(100 * total_h / 1000.0, rel=2e-3)
        txt = pdf_text(c.get("/api/report/monthly", params={"month": target}))
        assert f"最近 12 個月每平方公尺用電：{eui['rolling12']:,.2f}" in txt
        assert f"{eui['from_ym']}–{eui['to_ym']}" in txt
    finally:
        st.close()

    # 2) 只有 11 個完整月份（第 1 個月沒資料）
    c, st, _ = build_monthly(tmp_path, 1000.0, span12[1], end_ym, with_cost=False)
    try:
        r = c.get("/api/monthly", params={"month": target}).json()
        assert r["eui"]["complete_months"] == 11 and r["eui"]["rolling12"] is None
        txt = pdf_text(c.get("/api/report/monthly", params={"month": target}))
        assert "要連續 12 個月資料完整才能計算，目前有 11 個月" in txt
    finally:
        st.close()

    # 3) 第 5 個月缺一顆總表（從最新往前查，遇到第 5 個月不完整就停，連續完整月數為 7）
    m5 = span12[4]
    a5, b5 = month_start(*map(int, m5.split("-"))), month_start(*map(int, span12[5].split("-")))
    c, st, _ = build_monthly(tmp_path, 1000.0, span12[0], end_ym, with_cost=False,
                             skip_fn=lambda k, t: k == "m" and a5 <= t < b5)
    try:
        r = c.get("/api/monthly", params={"month": target}).json()
        assert r["eui"]["complete_months"] == 7 and r["eui"]["rolling12"] is None
    finally:
        st.close()

    # 4) 某個月完整率 94.9%（不完整）vs 95.0%（完整）
    # 讓所有迴路在 m5 同時缺指定格數，使該月平均完整率剛好落在 94.9% 或 95.0%
    slots_m5 = (b5 - a5) // B15
    miss_949 = math.ceil(slots_m5 * 0.051)       # 1 - miss/slots <= 0.949
    miss_950 = math.floor(slots_m5 * 0.05)       # 1 - miss/slots >= 0.950
    for miss, expect_ok in ((miss_949, False), (miss_950, True)):
        cutoff = a5 + B15 * 10                   # 避開月初第一格和月末最後一格，確保度數仍在
        c, st, _ = build_monthly(tmp_path, 1000.0, span12[0], end_ym, with_cost=False,
                                 skip_fn=lambda k, t, m=miss, c0=cutoff: c0 <= t < c0 + m * B15)
        try:
            r = c.get("/api/monthly", params={"month": target}).json()
            if expect_ok:
                assert r["eui"]["complete_months"] == 12 and r["eui"]["rolling12"] is not None
            else:
                assert r["eui"]["complete_months"] == 7 and r["eui"]["rolling12"] is None
        finally:
            st.close()


def test_rolling12_cache_invalidated_on_fix(tmp_path):
    """先開月報建立暫存，再對過去月份做數值修正，重開月報的 12 個月數字要跟著變。"""
    from meter_ems.accounts import Accounts

    ms = recent_months(13)
    target = ms[-2]
    idx = ms.index(target)
    span12 = ms[idx - 11:idx + 1]
    end_ym = ms[idx + 1]
    c, st, site = build_monthly(tmp_path, 1000.0, span12[0], end_ym, with_cost=False)
    try:
        ac = Accounts(tmp_path / "ac.db")
        ac.add("boss", "boss-pass-1234", "admin", "管理者")
        app = create_app(site, st, Collector(site, st), accounts=ac)
        c2 = TestClient(app, headers={"X-EMS": "1"}, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8600")
        assert c2.post("/api/login", json={"name": "boss", "password": "boss-pass-1234"}).status_code == 200

        r1 = c2.get("/api/monthly", params={"month": target}).json()
        e1 = r1["eui"]["rolling12"]
        assert e1 is not None

        # 對最早的過去月份（span12[0]，已進 eui_m 暫存）的第一筆 energy_kwh 做數值修正，讓該月多 500 度
        a0 = month_start(*map(int, span12[0].split("-")))
        first_v = st.db.execute("select last from agg15 where p=? and ts=?", (st.ids["m:energy_kwh"], a0)).fetchone()[0]
        res = c2.post("/api/fixes", json={"pid": "m:energy_kwh", "t0": a0, "t1": a0 + B15,
                                          "how": "set", "value": first_v - 500.0, "note": "測試修正", "count": 1})
        assert res.status_code == 200, res.text

        r2 = c2.get("/api/monthly", params={"month": target}).json()
        e2 = r2["eui"]["rolling12"]
        assert e2 is not None and e2 == pytest.approx(e1 + 0.5, abs=0.05)
    finally:
        st.close()


def test_two_main_meters_second_starts_midway(tmp_path):
    """兩顆總表時，第二顆月中才開始有資料：該月不算完整，當月要註明從哪一天開始。"""
    pts = {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}
    site = site_of({"id": "m2", "line": "L", "name": "M2", "topic": "m2", "role": "main", "points": pts})
    site.floor_m2 = 1000.0
    ms = recent_months(13)
    target = ms[-2]
    idx = ms.index(target)
    span12 = ms[idx - 11:idx + 1]
    end_ym = ms[idx + 1]
    t_start = month_start(*map(int, span12[0].split("-")))
    t_end = month_start(*map(int, end_ym.split("-")))
    t_target = month_start(*map(int, target.split("-")))

    # 情境一：m2 在最早那個月的 20 日才開始 -> 只有 11 個月完整，不列 12 個月數字
    for case, m2_from, expect_note, expect_day, expect_complete in (
        ("oldest", t_start + 19 * DAY, "", 1, 11),
        ("current", t_target + 19 * DAY, "from_day", 20, 0),
    ):
        st = Store(tmp_path / f"two_main_{case}.db")
        st.register(site.point_ids())
        rows = []
        for k, kw in {**KW, "m2": 50}.items():
            e = 1000.0
            for t in range(t_start, t_end, B15):
                if k == "m2" and t < m2_from:
                    continue
                e += kw / 4
                rows.append((st.ids[f"{k}:power_kw"], t, kw, kw, kw, kw, 15))
                rows.append((st.ids[f"{k}:energy_kwh"], t, 0, 0, 0, e, 15))
        st.db.executemany("insert into agg15 values(?,?,?,?,?,?,?)", rows)
        st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(t_end),))
        st.db.commit()
        try:
            c = TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"}, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8600")
            r = c.get("/api/monthly", params={"month": target}).json()
            eui = r["eui"]
            assert eui["complete_months"] == expect_complete and eui["rolling12"] is None
            assert eui["note"] == expect_note and eui["start_day"] == expect_day
            if expect_note == "from_day":
                assert f"從 {expect_day} 日開始" in pdf_text(c.get("/api/report/monthly", params={"month": target}))
        finally:
            st.close()


def test_pdf_tiles_no_overlap_with_all_cards(tmp_path):
    """需量 + 電費 + 面積都開著（7 張卡片，3 列）時，PDF 卡片不能互相蓋住。"""
    from meter_ems import monthly_pdf

    ms = recent_months(2)
    c, st, site = build_monthly(tmp_path, 12345.67, ms[0], ms[-1], with_cost=True)
    try:
        r = c.get("/api/monthly", params={"month": ms[-2]}).json()
        rects = []
        orig = monthly_pdf.Page.tiles

        def spy(self, items):
            h = 70
            y = self.y
            for i in range(0, len(items), 3):
                row = items[i:i + 3]
                w = (monthly_pdf.R - monthly_pdf.L - 10 * (len(row) - 1)) / len(row)
                for k in range(len(row)):
                    x = monthly_pdf.L + k * (w + 10)
                    rects.append((x, y - h, x + w, y))
                y -= h + 10
            return orig(self, items)

        monthly_pdf.Page.tiles = spy
        try:
            body = render(site, r, datetime.now(TZ))
        finally:
            monthly_pdf.Page.tiles = orig
        assert len(rects) == 7
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                x0, y0, x1, y1 = rects[i]
                a0, b0, a1, b1 = rects[j]
                assert x1 <= a0 or a1 <= x0 or y1 <= b0 or b1 <= y0, f"tiles {i} and {j} overlap"
        txt = "".join(p.extract_text() for p in PdfReader(io.BytesIO(body)).pages).replace("\n", "")
        assert "每平方公尺用電" in txt and "12,345.67" in txt
    finally:
        st.close()
