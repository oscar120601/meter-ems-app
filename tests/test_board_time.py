"""儀表板整頁時間（任務單 F）。"""
import calendar
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store
from tests.test_widgets_layout import _run_node

WEB = Path(__file__).parent.parent / "meter_ems" / "web"
DAY, OFF = 86400, 8 * 3600
TODAY = (int(time.time()) + OFF) // DAY * DAY - OFF
iso = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t + OFF))


@pytest.fixture
def env(tmp_path):
    """a 照明每小時 1 度、b 空調每小時 2 度，共 10 天；第 6 天前（TODAY-6 天）整天沒有資料。c 只有功率 6 kW。"""
    pts = {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}
    dev = lambda k, cat, p: {"id": k, "line": "L", "name": k, "category": cat, "topic": k, "points": p}
    site = config.parse({"site": {"name": "測試廠"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                         "devices": [dev("a", "照明", pts), dev("b", "空調", pts), dev("c", "插座", {"power_kw": {"path": "p"}})]})
    st = Store(tmp_path / "ems.db")
    st.register(site.point_ids())
    rows = []
    for t in range(TODAY - 10 * DAY, min(TODAY + DAY, int(time.time())), 900):
        if TODAY - 6 * DAY <= t < TODAY - 5 * DAY:
            continue
        h = (t - TODAY + 10 * DAY) / 3600
        rows += [(st.ids["a:energy_kwh"], t, 1000 + h), (st.ids["b:energy_kwh"], t, 5000 + 2 * h), (st.ids["c:power_kw"], t, 6)]
    st.insert(rows)
    st.maintain(time.time())
    yield TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"}), tmp_path
    st.db.close()


def usage(c, keys, **k):
    r = c.get("/api/usage", params=[("key", x) for x in keys] + list(k.items()))
    assert r.status_code == 200, r.text
    return r.json()


def test_custom_days_match_share_and_export(env):
    c, _ = env
    w = {"from": TODAY - 4 * DAY, "to": TODAY - DAY}                    # 三個整天
    u = usage(c, ["cat.照明", "cat.空調", "cat.插座"], bucket="day", **w)
    got = {s["key"]: dict(map(tuple, s["points"])) for s in u["series"]}
    assert [list(v) for v in got.values()] == [[TODAY - k * DAY for k in (4, 3, 2)]] * 3
    assert got["cat.照明"][TODAY - 3 * DAY] == pytest.approx(24) and got["cat.空調"][TODAY - 3 * DAY] == pytest.approx(48)
    assert got["cat.插座"][TODAY - 3 * DAY] == pytest.approx(144)
    s = c.get("/api/share", params=w).json()
    assert {x["category"]: x["kwh"] for x in s["rows"]} == pytest.approx({k[4:]: sum(v.values()) for k, v in got.items()})
    x = c.get("/api/export", params={"circuit": ["a"], "quantity": ["energy_kwh"], "bucket": 86400, "format": "csv"} | w)
    rows = [r.split(",") for r in x.content.decode("utf-8-sig").splitlines()]
    col = next(i for i, h in enumerate(rows[0]) if "用電量" in h)
    assert sum(float(r[col]) for r in rows if r[0][:4].isdigit()) == pytest.approx(sum(got["cat.照明"].values()), abs=.01)


@pytest.mark.parametrize("period", ["today", "yesterday", "7d", "30d", "month", "last_month"])
def test_codes_agree_between_share_and_usage(env, period):
    c, _ = env
    s, u = c.get("/api/share", params={"period": period}).json(), usage(c, ["a", "b", "c"], bucket="day", period=period)
    assert s["from"] == u["from"]
    sums = {x["key"]: sum(p[1] for p in x["points"]) for x in u["series"] if x["points"]}
    assert {x["id"]: x["kwh"] for x in s["rows"]} == pytest.approx(sums, abs=.05)


def test_missing_day_is_not_zero(env):
    c, _ = env
    u = usage(c, ["c"], bucket="day", **{"from": TODAY - 7 * DAY, "to": TODAY - 4 * DAY})
    assert [t for t, _ in u["series"][0]["points"]] == [TODAY - 7 * DAY, TODAY - 5 * DAY]
    gone = c.get("/api/share", params={"from": TODAY - 6 * DAY, "to": TODAY - 5 * DAY}).json()
    assert gone["rows"] == [] and gone["missing"] == 3 and gone["first"] is None
    early = c.get("/api/share", params={"from": TODAY - 20 * DAY, "to": TODAY}).json()
    assert early["first"] == TODAY - 10 * DAY and early["missing"] == 0


def test_cache_keeps_windows_apart(env):
    c, _ = env
    one = lambda a, b: sum(x["kwh"] for x in c.get("/api/share", params={"from": TODAY - a * DAY, "to": TODAY - b * DAY}).json()["rows"] if x["id"] == "a")
    assert [round(one(4, 3)), round(one(4, 2)), round(one(4, 3))] == [24, 48, 24]
    n = lambda **k: len(usage(c, ["a"], bucket="day", **k)["series"][0]["points"])
    assert [n(n=2), n(period="yesterday"), n(**{"from": TODAY - 4 * DAY, "to": TODAY - DAY}), n(n=2)] == [2, 1, 3, 2]


@pytest.mark.parametrize("a, b, why", [(-1, -3, "之前"), (-400, 0, "366"), (-1, 2, "今天"), ("x", 0, "數字"), (-1, None, "一起")])
def test_rejects_bad_window(env, a, b, why):
    q = {k: v if isinstance(v, str) else TODAY + v * DAY for k, v in (("from", a), ("to", b)) if v is not None}
    for path, more in (("share", {}), ("usage", {"key": "a", "bucket": "day"})):
        r = env[0].get("/api/" + path, params=q | more)
        assert r.status_code == 400 and why in r.json()["detail"]
    if path == "usage":
        r = env[0].get("/api/usage", params={"key": "a", "bucket": "15min", "from": TODAY - 30 * DAY, "to": TODAY})
        assert r.status_code == 400 and "間隔" in r.json()["detail"]


def test_board_span_saved_per_board_and_checked(env):
    c, d = env
    save = lambda i, rev=0, **k: c.post("/api/dashboards/save", json={"id": i, "name": i, "rev": rev, "widgets": []} | k)
    fixed = f"{iso(TODAY - 4 * DAY)}~{iso(TODAY)}"
    assert save("b1", span="30d").json()["span"] == "30d" and save("b2", span=fixed).json()["span"] == fixed
    got = {b["id"]: b["span"] for b in c.get("/api/dashboards").json()["boards"]}
    assert got["b1"] == "30d" and got["b2"] == fixed and got["main"] == ""
    for bad, why in ((f"{iso(TODAY)}~{iso(TODAY - DAY)}", "之前"), (f"{iso(TODAY)}~{iso(TODAY + DAY)}", "今天"), (f"{iso(TODAY - 400 * DAY)}~{iso(TODAY)}", "366"), ("abc", "格式"), ("2026-02-30~2026-03-01", "格式")):
        r = save("b3", span=bad)
        assert r.status_code == 400 and why in r.json()["detail"]
    f = d / "dashboards.json"                                           # 舊檔沒有這個欄位
    old = json.loads(f.read_text(encoding="utf-8"))
    for b in old["boards"]:
        del b["span"]
    f.write_text(json.dumps(old), encoding="utf-8")
    assert {b["span"] for b in c.get("/api/dashboards").json()["boards"]} == {""}


def test_page_range_in_browser_code():
    """畫面算出來的起訖：跨月、跨年、結束日當天、只有一天，和各種錯誤。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2027, 1, 3, 14, 30)
    src = (WEB / "zoom.js").read_text(encoding="utf-8")
    out = _run_node(f"""
const vm = require('node:vm');
const ctx = {{ Math, Date, Number, String, Array, Object, Map, Set, JSON, addEventListener() {{}}, document: {{}} }};
vm.createContext(ctx);
vm.runInContext({json.dumps(src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
const P = (s) => {{ const r = ctx.Zoom.pageRange(s, {now}, {OFF}); return r && [r.from, r.to, r.end, r.fixed, r.label]; }};
const C = (a, b) => ctx.Zoom.checkDays(a, b, {now}, {OFF});
console.log(JSON.stringify({{
  p: Object.fromEntries(['', 'today', 'yesterday', '7d', '30d', 'month', 'last_month', '2026-12-10~2026-12-16', '2027-01-03~2027-01-03', '2026-12-31~2027-01-01', '2027-01-02~2027-01-01', 'x'].map((s) => [s, P(s)])),
  c: [C('2026-12-10', '2026-12-10'), C('2026-12-11', '2026-12-10'), C('2027-01-01', '2027-01-04'), C('2025-12-01', '2027-01-01'), C('2026-02-30', '2026-03-01'), C('', '2026-03-01')],
}}));
""")
    p, d0 = out["p"], at(2027, 1, 3, 0, 0)
    assert p[""] is None and p["x"] is None and p["2027-01-02~2027-01-01"] is None
    assert p["today"] == [d0, now, d0 + DAY, False, "1/3"]
    assert p["yesterday"] == [d0 - DAY, d0, d0, False, "1/2"]
    assert p["7d"] == [at(2026, 12, 28, 0, 0), now, d0 + DAY, False, "2026/12/28–2027/1/3"]
    assert p["30d"][0] == d0 - 29 * DAY
    assert p["month"] == [at(2027, 1, 1, 0, 0), now, at(2027, 2, 1, 0, 0), False, "1/1–1/3"]
    assert p["last_month"][:3] == [at(2026, 12, 1, 0, 0), at(2027, 1, 1, 0, 0), at(2027, 1, 1, 0, 0)]
    assert p["2026-12-10~2026-12-16"] == [at(2026, 12, 10, 0, 0), at(2026, 12, 17, 0, 0), at(2026, 12, 17, 0, 0), True, "2026/12/10–2026/12/16"]
    assert p["2027-01-03~2027-01-03"][1:4] == [now, d0 + DAY, False]        # 結束日是今天，還會長
    assert p["2026-12-31~2027-01-01"][4] == "2026/12/31–2027/1/1"
    c = out["c"]
    assert c[0] == "" and "之前" in c[1] and "今天" in c[2] and "366" in c[3] and c[4] == c[5] == "請選開始和結束日期"
