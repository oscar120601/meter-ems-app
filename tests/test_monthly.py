"""用電月報。"""
import io
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_virtual import KW, site_of

from meter_ems import tariff
from meter_ems.monthly_pdf import nice, wrap
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store

DAY, TZ = 86400, timezone(timedelta(hours=8))


def first_day(n):
    """n 個月前的一號零點。"""
    now = datetime.now(TZ)
    k = now.year * 12 + now.month - 1 - n
    return int(datetime(k // 12, k % 12 + 1, 1, tzinfo=TZ).timestamp())


T2, T1, T0 = first_day(2), first_day(1), first_day(0)              # 前月、上月、本月
LAST = f"{datetime.fromtimestamp(T1, TZ):%Y-%m}"


@pytest.fixture
def make(tmp_path):
    made = []

    def go(kw=lambda k, t: KW[k], skip=lambda k, t: False, start=T2, end=T0, contract=120, prep=lambda site: None):
        site = site_of()
        site.contract_kw, site.tariff, site.report_by = contract, tariff.parse({"plan": "hv3"}), "測試公司"
        prep(site)
        st = Store(tmp_path / f"{len(made)}.db")
        st.register(site.point_ids())
        rows = []
        for k in KW:
            e = 1000.0
            for t in range(start, end, 900):
                e += kw(k, t) / 4
                if not skip(k, t):
                    rows += [(st.ids[f"{k}:power_kw"], t, *[kw(k, t)] * 4, 15), (st.ids[f"{k}:energy_kwh"], t, 0, 0, 0, e, 15)]
        st.db.executemany("insert into agg15 values(?,?,?,?,?,?,?)", rows)
        st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(end),))
        st.db.commit()
        made.append(st)
        return TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"}, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8600")
    yield go
    for s in made:
        s.close()


def pdf_text(r):
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    pages = PdfReader(io.BytesIO(r.content)).pages
    return "".join(p.extract_text() for p in pages).replace("\n", ""), len(pages)


def test_numbers(make):
    c = make(kw=lambda k, t: KW[k] * (1.1 if t >= T1 else 1))
    r = c.get("/api/monthly").json()
    days = (T0 - T1) / DAY
    assert r["month"] == LAST and r["done"] and r["whole"] and r["from"] == T1 and r["to"] == T0
    assert r["kwh"] == pytest.approx(110 * 24 * days, rel=1e-3) and r["per_day"] == pytest.approx(2640, rel=1e-3)
    assert r["prev"]["change"] == pytest.approx(.1, abs=.002)       # 兩個月天數不同，用平均每天比
    assert r["year_ago"] is None and r["co2_kg"] == pytest.approx(r["kwh"] * .467)
    assert [x["name"] for x in r["categories"]] == ["照明", "空調"] and r["categories"][0]["share"] == pytest.approx(.5, abs=.01)
    assert {x["name"] for x in r["places"]} == {"甲棟", "乙棟"} and r["rest_kwh"] == pytest.approx(r["kwh"] * .4, rel=1e-3)
    assert r["demand"]["kw"] == pytest.approx(110) and r["demand"]["over_count"] == 0 and r["cost"]["total"] > 0
    assert len(r["daily"]) == days and all(x["kwh"] == pytest.approx(2640, rel=1e-3) for x in r["daily"][1:])
    assert r["quality"]["rate"] == 1 and not any(x["warn"] for x in r["points"])
    assert "比上個月多 10.0%" in "".join(x["text"] for x in r["points"])


def test_pdf_and_note(make):
    c = make()
    assert c.post("/api/monthly/note", json={"month": LAST, "text": "請檢查 <b>空調</b>\n第二行"}).status_code == 200
    r = c.get("/api/report/monthly")
    text, n = pdf_text(r)
    assert "attachment" in r.headers["content-disposition"] and 2 <= n <= 5
    for s in ("用電月報", "請檢查 <b>空調</b>", "第二行", "資料完整率", "電費試算", "契約容量 120 kW", "測試公司"):
        assert s in text, s
    assert "模擬資料" not in text
    assert c.get("/api/report/monthly?inline=1").headers["content-disposition"].startswith("inline")
    c.post("/api/monthly/note", json={"month": LAST, "text": " "})
    assert "說明與建議" not in pdf_text(c.get("/api/report/monthly"))[0]
    assert c.post("/api/monthly/note", json={"month": "2026-13", "text": "x"}).status_code == 400


def test_gaps_are_shown(make):
    """斷線 10 天：總量由度數補回，每天的圖留白，完整率和警告要出現。"""
    c = make(skip=lambda k, t: k == "a" and T1 + 5 * DAY <= t < T1 + 15 * DAY)
    r = c.get("/api/monthly").json()
    low = r["quality"]["low"]
    assert [x["name"] for x in low] == ["A"] and low[0]["missing_s"] == 10 * DAY
    assert next(x for x in r["circuits"] if x["name"] == "A")["kwh"] == pytest.approx(30 * 24 * (T0 - T1) / DAY, rel=2e-3)
    assert "低於 95%" in pdf_text(c.get("/api/report/monthly"))[0]


def test_total_meter_gap_warns(make):
    c = make(skip=lambda k, t: T1 + 5 * DAY <= t < T1 + 15 * DAY)
    r = c.get("/api/monthly").json()
    assert sum(x["kwh"] is None for x in r["daily"]) >= 10 and any(x["warn"] and "不完整" in x["text"] for x in r["points"])
    assert "天資料不足" in pdf_text(c.get("/api/report/monthly"))[0]


def test_partial_months(make):
    """月中才開始收集：不和別的月份比，平均每天只除以有收集的天數。"""
    c = make(start=T1 + 10 * DAY)
    r = c.get("/api/monthly", params={"month": LAST}).json()
    assert not r["whole"] and r["prev"] is None and r["per_day"] == pytest.approx(2400, rel=2e-3) and "不是從月初" in r["points"][0]["text"]
    assert [x["month"] for x in r["months"]][-1] == LAST
    pdf_text(c.get("/api/report/monthly", params={"month": LAST}))
    this = r["months"][0]["month"]
    pdf_text(c.get("/api/report/monthly", params={"month": this}))         # 這個月還沒有任何讀值也要能產生
    assert c.get("/api/monthly", params={"month": "2001-01"}).status_code == 400


def test_over_contract_and_no_contract(make):
    r = make(contract=90).get("/api/monthly").json()
    assert r["demand"]["over_days"] == (T0 - T1) / DAY and any(x["warn"] and "超過契約容量" in x["text"] for x in r["points"])
    c = make(contract=None)
    r = c.get("/api/monthly").json()
    assert r["cost"] is None and r["demand"]["ratio"] is None
    assert "電費試算" not in pdf_text(c.get("/api/report/monthly"))[0]


def test_viewer_reads_but_cannot_write(make):
    c = make()
    assert c.post("/api/setup", json={"name": "boss", "password": "pass-word-1"}).status_code == 200
    assert c.post("/api/users", json={"name": "owner", "password": "pass-word-2", "role": "viewer"}).status_code == 200
    assert c.post("/api/monthly/note", json={"month": LAST, "text": "由工程人員寫"}).status_code == 200
    c.cookies.clear()
    assert c.get("/api/report/monthly").status_code == 401
    assert c.post("/api/login", json={"name": "owner", "password": "pass-word-2"}).status_code == 200
    r = c.get("/api/monthly").json()
    assert r["note"]["text"] == "由工程人員寫" and r["note"]["who"] == "boss" and c.get("/api/report/monthly").status_code == 200
    assert c.post("/api/monthly/note", json={"month": LAST, "text": "改掉"}).status_code == 403


def test_no_data(make):
    c = make(start=T0, end=T0)
    assert c.get("/api/monthly").status_code == 400 and c.get("/api/report/monthly").status_code == 400


def test_text_helpers(make):
    pdf_text(make().get("/api/report/monthly"))                    # 載入字型
    lines = wrap("這是一段很長的中文說明，用來確認標點不會放在行首，ABC-1234 也不會被拆開。" * 3, 10, 120)
    assert len(lines) > 5 and all(x[0] not in "，。" for x in lines) and "".join(lines).count("ABC-1234") == 3
    assert wrap("W" * 200, 10, 100)[0] != "W" * 200
    assert [nice(x) for x in (0, 3, 35, 248, 3480, 100000)] == [1, 1, 10, 100, 1000, 25000]
