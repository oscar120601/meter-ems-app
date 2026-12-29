"""虛擬電表、用電階層、事件註記。"""
import io
import time

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from meter_ems import accounts as A
from meter_ems import config
from meter_ems.config import ConfigError
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store
from meter_ems.tree import place

DAY = 86400
T0 = (int(time.time()) + 8 * 3600) // DAY * DAY - 8 * 3600 - 2 * DAY       # 前天零點
KW = {"m": 100, "a": 30, "b": 20, "c": 10}


def site_of(*extra, **more):
    pts = {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}
    dev = lambda i, **k: {"id": i, "line": "L", "name": i.upper(), "topic": i, "points": pts, **k}
    return config.parse({"site": {"name": "測試廠"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}], "devices": [
        dev("m", role="main"), dev("a", area="甲棟 2F", category="照明", **more.get("a", {})), dev("b", area="甲棟 10F", category="照明", **more.get("b", {})),
        dev("c", path="乙棟/B1/機房", category="空調", **more.get("c", {})), {"id": "t", "line": "L", "name": "T", "topic": "t", "points": {"temp_c": {"path": "x"}}}, *extra]})


def fill(st, skip=lambda k, t: False, days=2):
    rows = []
    for k, kw in KW.items():
        for t in range(T0, T0 + days * DAY, 900):
            if not skip(k, t):
                rows += [(st.ids[f"{k}:power_kw"], t, kw, kw, kw, kw, 15), (st.ids[f"{k}:energy_kwh"], t, 0, 0, 0, 1000 + kw * (t + 900 - T0) / 3600, 15)]
    rows += [(st.ids["t:temp_c"], t, 25 + (t // 900 % 2), 25, 26, 25, 15) for t in range(T0, T0 + days * DAY, 900)]
    st.db.executemany("insert into agg15 values(?,?,?,?,?,?,?)", rows)
    st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(T0 + days * DAY),))
    st.db.commit()


@pytest.fixture
def make(tmp_path):
    st = Store(tmp_path / "ems.db")

    def go(site=None, **k):
        site = site or site_of()
        st.register(site.point_ids())
        fill(st, **k)
        return TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"}), st
    yield go
    st.db.close()


REST = {"name": "未計量", "kind": "meter", "terms": [{"id": "m"}, {"id": "a", "k": -1}, {"id": "b", "k": -1}, {"id": "c", "k": -1}]}


def add(c, body):
    r = c.post("/api/virtual", json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def series(c, key, bucket=3600, **k):
    r = c.get("/api/series", params={"key": key, "from": T0, "to": T0 + DAY, "bucket": bucket, **k})
    assert r.status_code == 200, r.text
    return r.json()["series"][0]


# -------------------------------------------------------------------- 虛擬電表
def test_meter_everywhere(make):
    """總表減分路，在趨勢、用電量、匯出和 API 都是同一個數字。"""
    c, st = make()
    i = add(c, REST)
    s = series(c, f"{i}:power_kw")
    assert len(s["points"]) == 24 and all(p[1] == pytest.approx(40) for p in s["points"]) and s["name"] == "未計量" and s["complete"] == 1
    for agg in ("max", "min", "last", "demand", "band"):
        assert series(c, f"{i}:power_kw", agg=agg)["points"][3][1] == pytest.approx(40), agg
    u = c.get("/api/usage", params={"key": i, "bucket": "day", "n": 3}).json()["series"][0]["points"]
    assert u[0][1] == pytest.approx(40 * 23.75) and u[1][1] == pytest.approx(960)      # 第一天沒有前一筆可以相減
    site = c.get("/api/site").json()
    x = next(x for x in site["circuits"] if x["id"] == i)
    assert x["role"] == "virtual" and x["quantities"] == ["power_kw", "energy_kwh"] and x["text"] == "M－A－B－C"
    assert c.get("/api/overview").json()["power_need"] == 1                             # 不會算進總用電
    r = c.get("/api/export", params={"circuit": ["m", i], "quantity": ["power_kw", "energy_kwh"], "from": T0, "to": T0 + 2 * DAY, "bucket": DAY})
    wb = load_workbook(io.BytesIO(r.content))
    head, _, d2 = [[x.value for x in row] for row in wb["資料"].iter_rows()]
    assert "未計量 正向電能讀數（kWh）" not in head and d2[head.index("未計量 用電量（kWh）")] == pytest.approx(960)
    assert c.get("/api/export", params={"circuit": i, "quantity": "power_kw", "from": T0, "to": T0 + DAY, "bucket": 0}).status_code == 400


def test_missing_source_is_not_usage(make):
    """分路斷線時不能把它的用電算成未計量；恢復之後整天的用電量仍然正確。"""
    gap = range(T0 + 6 * 3600, T0 + 8 * 3600)
    c, st = make(skip=lambda k, t: k == "a" and t in gap)
    i = add(c, REST)
    s = series(c, f"{i}:power_kw")
    hours = {(p[0] - T0) // 3600: p[1] for p in s["points"]}
    assert 6 not in hours and 7 not in hours and all(v == pytest.approx(40) for v in hours.values())
    assert s["complete"] == pytest.approx(22 / 24)
    assert st.energy([f"{i}:energy_kwh"], T0, T0 + DAY)[f"{i}:energy_kwh"] == pytest.approx(40 * 23.75)


def test_raw_and_live(make):
    """還沒彙總的原始值和即時值也算得出來。"""
    c, st = make()
    i = add(c, REST)
    now = int(time.time())
    base = now // 900 * 900 - 1800
    st.db.execute("update meta set v=? where k='rolled_to'", (str(base),))
    st.insert([(st.ids[f"{k}:power_kw"], base + 60 * n + d, kw) for d, (k, kw) in enumerate(KW.items()) for n in range(30)])
    for b in (120, 900):
        r = c.get("/api/series", params={"key": f"{i}:power_kw", "from": base, "to": base + 1800, "bucket": b}).json()
        assert r["series"][0]["points"] and all(p[1] == pytest.approx(40) for p in r["series"][0]["points"])
    st.latest = {f"{k}:power_kw": (now, kw) for k, kw in KW.items()}
    assert c.get("/api/live").json()[f"{i}:power_kw"]["v"] == pytest.approx(40)
    st.latest["a:power_kw"] = (now - 7200, 30)
    assert c.get("/api/live").json()[f"{i}:power_kw"]["stale"]


def test_value_formula(make):
    c, _ = make()
    i = add(c, {"name": "PUE", "kind": "value", "quantity": "calc", "terms": [{"id": "m", "quantity": "power_kw"}], "den": [{"id": "a", "quantity": "power_kw"}, {"id": "b", "quantity": "power_kw"}]})
    assert series(c, f"{i}:calc")["points"][0][1] == pytest.approx(2)
    j = add(c, {"name": "一半", "kind": "value", "quantity": "temp_c", "terms": [{"id": "t", "quantity": "temp_c", "k": .5}]})
    p = series(c, f"{j}:temp_c", agg="band")["points"][0]
    assert p[1:] == pytest.approx([12.75, 12.5, 13])                                    # 平均，以及每 15 分鐘平均的最低和最高
    r = c.post("/api/virtual/preview", json=REST).json()
    assert r["text"] == "M－A－B－C" and r["values"][0]["value"] is None                 # 現在沒有即時值


@pytest.mark.parametrize("bad, why", [
    ({"terms": [{"id": "zz"}]}, "找不到迴路"), ({"terms": [{"id": "a", "k": 0}]}, "倍數"), ({"terms": []}, "來源"), ({"terms": [{"id": "a"}, {"id": "a"}]}, "兩次"),
    ({"name": " "}, "名稱"), ({"name": "A"}, "已經有"), ({"terms": [{"id": "t"}]}, "共同"), ({"kind": "value", "quantity": "calc", "terms": [{"id": "a", "quantity": "energy_kwh"}]}, "累積電能")])
def test_bad_formula(make, bad, why):
    c, _ = make()
    r = c.post("/api/virtual", json=REST | bad)
    assert r.status_code == 400 and why in r.json()["detail"]
    assert c.get("/api/virtual").json() == []


def test_edit_remove_and_broken(make, tmp_path):
    c, st = make()
    i = add(c, REST)
    assert c.post("/api/virtual", json=REST).status_code == 400                         # 同名
    add(c, REST | {"id": i, "name": "改名", "terms": [{"id": "m", "k": 2}]})
    assert series(c, f"{i}:power_kw")["points"][0][1] == pytest.approx(200)
    c2 = TestClient(create_app(site_of(), st, Collector(site_of(), st)), headers={"X-EMS": "1"})      # 重開程式還在
    assert c2.get("/api/virtual").json()[0]["name"] == "改名"
    st.db.execute("update virtual set spec=replace(spec, '\"m\"', '\"gone\"')")                       # 來源迴路從設定檔移除
    st.db.commit()
    c3 = TestClient(create_app(site_of(), st, Collector(site_of(), st)), headers={"X-EMS": "1"})
    assert "找不到迴路" in c3.get("/api/virtual").json()[0]["error"] and all(x["id"] != i for x in c3.get("/api/site").json()["circuits"])
    assert c3.post("/api/virtual/remove", json={"id": i}).status_code == 200 and c3.get("/api/virtual").json() == []


# -------------------------------------------------------------------- 用電階層
def test_place_tree(make):
    c, _ = make()
    r = c.get("/api/tree", params={"from": T0 + DAY, "to": T0 + 2 * DAY}).json()
    by = {n["key"]: n for n in r["nodes"]}
    assert by["total"]["kwh"] == pytest.approx(2400) and by["total"]["rest_kwh"] == pytest.approx(960)
    assert by["loc.甲棟"]["kwh"] == pytest.approx(1200) and by["loc.甲棟"]["parent"] == "total"
    assert by["loc.甲棟/2F/照明"]["kwh"] == pytest.approx(720) and by["a"]["parent"] == "loc.甲棟/2F/照明"
    assert by["loc.乙棟/B1/機房/空調"]["parent"] == "loc.乙棟/B1/機房"
    assert by["total"]["prev_kwh"] == pytest.approx(100 * 23.75)
    assert [k for k in by if k.count("/") == 1 and "甲" in k] == ["loc.甲棟/2F", "loc.甲棟/10F"]           # 2F 排在 10F 前面
    assert series(c, "loc.甲棟:power_kw")["points"][0][1] == pytest.approx(50)                          # 每一層都能看趨勢
    x = load_workbook(io.BytesIO(c.get("/api/report/tree", params={"from": T0 + DAY, "to": T0 + 2 * DAY}).content))["用電階層"]
    assert ["還沒分到空間" in str(v[1].value) for v in x.iter_rows()].count(True) == 1


def test_feeder_tree(make):
    c, _ = make(site_of(b={"parent": "a", "role": "sub"}))
    by = {n["key"]: n for n in c.get("/api/tree", params={"view": "feeder", "from": T0 + DAY, "to": T0 + 2 * DAY}).json()["nodes"]}
    assert by["m"]["parent"] == "total" and by["a"]["parent"] == "m" and by["b"]["parent"] == "a"
    assert by["a"]["rest_kwh"] == pytest.approx(240) and by["m"]["rest_kwh"] == pytest.approx(2400 - 720 - 240) and by["total"]["rest_kwh"] is None


def test_missing_meter_hides_unmetered(make):
    """分路整段沒資料時，不能說那是未計量用電。"""
    c, _ = make(skip=lambda k, t: k == "a")
    t = {n["key"]: n for n in c.get("/api/tree", params={"from": T0 + DAY, "to": T0 + 2 * DAY}).json()["nodes"]}
    assert t["total"]["rest_kwh"] is None and t["loc.甲棟"]["have"] == 1 and t["loc.甲棟"]["need"] == 2


def test_place_and_parent_rules():
    s = {x.id: x for x in site_of().circuits}
    assert place(s["a"]) == ["甲棟", "2F", "照明"] and place(s["c"]) == ["乙棟", "B1", "機房", "空調"]
    s["a"].area = ""
    assert place(s["a"]) == ["未標示位置", "照明"]
    for bad, why in (({"a": {"parent": "zz"}}, "找不到上層"), ({"a": {"parent": "b"}, "b": {"parent": "a"}}, "繞了一圈"), ({"a": {"parent": "t"}}, "沒有功率")):
        with pytest.raises(ConfigError, match=why):
            site_of(**bad)


# -------------------------------------------------------------------- 事件註記
def test_events(make):
    c, st = make()
    v = add(c, REST | {"terms": [{"id": "a"}, {"id": "b"}], "name": "甲合計"})
    new = lambda **k: c.post("/api/events", json={"t0": T0 + 3600, "kind": "saving", "title": "加裝變頻器", **k})
    i = new(key="a").json()["id"]
    new(title="停電", kind="outage", t0=T0 + 7200, t1=T0 + 10800)
    seen = lambda key: {x["title"] for x in c.get("/api/series", params={"key": f"{key}:power_kw", "from": T0, "to": T0 + DAY}).json()["events"]}
    assert seen("a") == seen("cat.照明") == seen("loc.甲棟") == seen(v) == {"加裝變頻器", "停電"} and seen("c") == {"停電"}
    assert [x["title"] for x in c.get("/api/events", params={"from": T0 + 9000, "to": T0 + 9600}).json()] == ["停電"]       # 跨在期間裡的也算
    assert new(title=" ").status_code == new(kind="x").status_code == new(key="zz").status_code == new(t1=T0).status_code == 400
    assert new(id=i, title="變頻器改 50 Hz", key="a").status_code == 200 and seen("a") == {"變頻器改 50 Hz", "停電"}
    wb = load_workbook(io.BytesIO(c.get("/api/export", params={"circuit": "a", "quantity": "power_kw", "from": T0, "to": T0 + DAY}).content))
    assert wb["事件"].max_row == 3
    st.db.execute("insert into meter_event(pid, ts, kind, old, new, note, who, made) values('a:energy_kwh', ?, 'change', 1, 0, '', '', 0)", (T0 + 60,))
    st.db.commit()
    assert "換表" in seen("a") and "換表" not in seen("c")                             # 換表登記也會出現
    assert c.post("/api/events/remove", json={"id": i}).status_code == 200 and c.post("/api/events/remove", json={"id": i}).status_code == 400


def test_viewer_rights():
    assert A.may("viewer", "GET", "/api/tree") and A.may("viewer", "GET", "/api/events") and not A.may("viewer", "GET", "/api/virtual") and not A.may("viewer", "GET", "/api/events/remove")


def test_tree_stops_at_quarter(make):
    """總表已經讀到最新、分路還沒輪到時，差額不能算成未計量。"""
    c, st = make()
    now = int(time.time())
    q = now // 900 * 900
    days = 3
    rows = [(st.ids[f"{k}:energy_kwh"], t, 0, 0, 0, 1000 + kw * (t + 900 - T0) / 3600, 15) for k, kw in KW.items() for t in range(T0 + 2 * DAY, q, 900)]
    st.db.executemany("insert into agg15 values(?,?,?,?,?,?,?)", rows)
    st.db.execute("update meta set v=? where k='rolled_to'", (str(q),))
    st.insert([(st.ids["m:energy_kwh"], q + 1, 9000.0)])
    r = c.get("/api/tree", params={"from": T0 + DAY, "to": T0 + days * DAY}).json()
    t = r["nodes"][0]
    assert r["to"] <= q and t["rest_kwh"] == pytest.approx(t["kwh"] * .4) and t["kw_miss"] == 1


def test_virtual_alert(make):
    """虛擬電表的上下限：持續夠久才告警，沒讀值不算恢復，刪除時不發恢復通知。"""
    c, st = make()
    al = c.app.state.alerts
    now = [time.time()]
    al.clock = lambda: now[0]

    def run(minutes, m=None):
        for _ in range(minutes * 2):
            now[0] += 30
            if m is not None:
                for k, v in (KW | {"m": m}).items():
                    st.latest[f"{k}:power_kw"] = (time.time(), v)
            al.check(now[0])
    i = add(c, REST | {"alert": {"above": 50, "for_min": 10}})
    key, row = f"virtual:{i}", lambda: next(x for x in al.status()["alerts"] if x["key"] == f"virtual:{i}")
    run(9, m=100)                                                   # 未計量 40 kW
    assert key not in al.open
    run(9, m=130)
    assert key not in al.open
    run(2, m=130)
    assert key in al.open and row()["title"] == "未計量太高" and "70" in row()["detail"] and "50 kW" in row()["detail"]
    for p in list(st.latest):
        st.latest[p] = (0, st.latest[p][1])
    run(10)
    assert key in al.open                                           # 讀不到，不能說恢復
    run(6, m=100)
    assert key not in al.open
    run(11, m=130)
    assert key in al.open
    al.cfg.channels = [type("C", (), {"id": "x", "name": "X", "to": []})()]
    al.state = {"x": {"last_ok": None, "error": "", "fails": 0, "next": 0}}
    c.post("/api/virtual/remove", json={"id": i})
    run(1, m=130)
    assert key not in al.open and not [r for r in al._pending("x", now[0]) if r[2][1] == key and r[2][5] == row()["from"]]


def test_virtual_alert_settings(make):
    c, _ = make()
    diff = {"name": "溫度加倍", "kind": "value", "quantity": "temp_c", "terms": [{"id": "t", "k": 2, "quantity": "temp_c"}], "alert": {"below": -5, "for_min": 1}}
    add(c, diff)
    r = c.get("/api/virtual").json()[0]
    assert r["alert"] == {"above": None, "below": -5, "for_min": 1} and c.app.state.alerts.q.by[r["id"]].alert.point == f"{r['id']}:temp_c"
    add(c, diff | {"id": r["id"], "alert": {"above": None, "below": None, "for_min": 10}})
    assert "alert" not in c.get("/api/virtual").json()[0]
    for bad in ({"above": 1, "below": 2}, {"above": 1, "for_min": 0}):
        assert c.post("/api/virtual", json=REST | {"alert": bad}).status_code == 400
