"""儀表板與取值方式。"""
import io
import time

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from meter_ems import accounts as A
from meter_ems import config
from meter_ems.backup import Backup
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store

HOUR = int(time.time()) // 3600 * 3600 - 3 * 3600
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50


@pytest.fixture
def env(tmp_path):
    """兩個迴路，平常各 10 kW；a 在第 5 分鐘、b 在第 20 分鐘各衝到 100 kW。"""
    pts = {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}
    site = config.parse({"site": {"name": "測試廠"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                         "devices": [{"id": k, "line": "L", "name": k, "category": "照明", "topic": k, "points": pts} for k in "ab"]})
    st = Store(tmp_path / "ems.db")
    st.register(site.point_ids())
    n = range(120)
    st.insert([(st.ids[f"{k}:power_kw"], HOUR + 60 * i, 100 if i == peak else 10) for k, peak in (("a", 5), ("b", 20)) for i in n]
              + [(st.ids[f"{k}:energy_kwh"], HOUR + 60 * i, 1000 + i / 6) for k in "ab" for i in n])
    st.maintain(time.time())
    app = create_app(site, st, Collector(site, st))
    yield TestClient(app, headers={"X-EMS": "1"}), st, tmp_path
    st.db.close()


def first(c, key, agg, bucket=3600):
    r = c.get("/api/series", params={"key": key, "from": HOUR, "to": HOUR + 7200, "bucket": bucket, "agg": agg}).json()
    return r["series"][0]["points"][0]


@pytest.mark.parametrize("raw", [True, False])
def test_aggregates(env, raw):
    c, st, _ = env
    if not raw:                                    # 原始值過期或從備份還原，只剩 15 分鐘彙總
        st.db.execute("delete from sample")
        st.db.commit()
    one = lambda a: first(c, "a:power_kw", a)[1]
    assert one("avg") == pytest.approx(11.5) and one("max") == 100 and one("min") == 10 and one("last") == 10
    assert one("demand") == pytest.approx(16)      # (14×10 + 100) / 15
    assert first(c, "a:power_kw", "band")[1:] == pytest.approx([11.5, 10, 100])
    assert first(c, "total:power_kw", "demand")[1] == pytest.approx(26)
    # 兩個尖峰不在同一刻，不能把各自的最大值相加成 200；合計用 2 分鐘平均對齊，(100+10)/2 + 10 = 65
    assert first(c, "total:power_kw", "max")[1] == pytest.approx(65 if raw else 26)


def test_export_says_how(env):
    c, _, _ = env
    q = {"circuit": ["a"], "quantity": ["power_kw", "energy_kwh"], "from": HOUR, "to": HOUR + 7200, "bucket": 3600}
    wb = load_workbook(io.BytesIO(c.get("/api/export", params=q | {"agg": "max"}).content))
    ws = wb["資料"]
    assert [x.value for x in ws[1]][1] == "a 有效功率 最大（kW）" and ws["B2"].value == 100
    assert ws["D3"].value == pytest.approx(10)      # 用電量不受取值方式影響
    assert ["取值方式", "最大"] in [[x.value for x in r[:2]] for r in wb["說明"].rows]
    assert c.get("/api/export", params=q | {"bucket": 60, "agg": "demand"}).status_code == 400


def board(**k):
    return {"id": "b1", "name": "我的", "widgets": [{"id": "w1", "type": "trend", "x": 0, "y": 0, "w": 6, "h": 5, "opts": {"range": "24h"}}]} | k


def test_save_conflict_order_remove(env):
    c, _, _ = env
    assert [b["id"] for b in c.get("/api/dashboards").json()["boards"]] == ["main", "alarm", "saving"]
    b = c.post("/api/dashboards/save", json=board(palette="custom", colors=["#112233"])).json()
    assert b["rev"] == 1 and b["colors"] == ["#112233"]
    assert c.post("/api/dashboards/save", json=board()).status_code == 409         # 拿舊版本來存，不能蓋掉別人的
    assert c.post("/api/dashboards/save", json=b | {"name": "改名"}).json()["rev"] == 2
    c.post("/api/dashboards/order", json={"ids": ["b1", "saving"]})
    assert [b["id"] for b in c.get("/api/dashboards").json()["boards"]] == ["b1", "saving", "main", "alarm"]
    assert c.post("/api/dashboards/remove", json={"id": "b1", "rev": 1}).status_code == 409
    assert c.post("/api/dashboards/remove", json={"id": "b1", "rev": 2}).status_code == 200
    assert len(c.get("/api/dashboards").json()["boards"]) == 3


@pytest.mark.parametrize("bad", [{"id": "../x"}, {"name": ""}, {"colors": ["red;}"]}, {"widgets": [{"id": "w", "type": "trend", "x": 12, "y": 0, "w": 1, "h": 1}]},
                                 {"widgets": [{"id": "w", "type": "note", "x": 0, "y": 0, "w": 1, "h": 1, "opts": {"text": "x" * 30000}}]}])
def test_rejects_bad_board(env, bad):
    assert env[0].post("/api/dashboards/save", json=board(**bad)).status_code in (400, 422)


def test_images(env):
    c, _, d = env
    name = c.post("/api/dashboards/image", content=PNG).json()["name"]
    assert c.get(f"/api/dashboards/image/{name}").content == PNG
    assert c.post("/api/dashboards/image", content=b"<svg onload=alert(1)>").status_code == 400
    assert c.post("/api/dashboards/image", content=PNG + b"0" * 5_000_000).status_code == 413
    assert c.get("/api/dashboards/image/..%2F..%2Fems.db").status_code == 404
    assert [p.name for p in (d / "images").iterdir()] == [name]


def test_viewer_sees_only_open_boards(env):
    c, _, d = env
    c.post("/api/dashboards/save", json=board(viewer=False))
    A.Accounts(d).add("boss", "correct-horse", "admin")
    A.Accounts(d).add("owner", "correct-horse", "viewer")
    v = TestClient(create_app(*_again(env)), base_url="http://ems", headers={"X-EMS": "1"})
    assert v.get("/api/dashboards").status_code == 401
    v.post("/api/login", json={"name": "owner", "password": "correct-horse"})
    r = v.get("/api/dashboards").json()
    assert not r["can_edit"] and [b["id"] for b in r["boards"]] == ["main", "saving"]
    for p in ("save", "remove", "order", "image"):
        assert v.post(f"/api/dashboards/{p}", json=board()).status_code == 403


def test_backup_keeps_boards(env):
    c, _, d = env
    c.post("/api/dashboards/save", json=board())
    c.post("/api/dashboards/image", content=PNG)
    site = _again(env)[0]
    bk = Backup(site, d / "ems.db")
    bk.run()
    out = next(p for p in (d / "backups").iterdir() if p.is_dir())
    assert (out / "dashboards.json").is_file() and len(list((out / "images").iterdir())) == 1


def _again(env):
    site = config.parse({"site": {"name": "測試廠"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                         "devices": [{"id": "a", "line": "L", "name": "a", "topic": "a", "points": {"power_kw": {"path": "p"}}}]})
    return site, env[1], Collector(site, env[1])


def test_figures(env):
    c, _, _ = env
    r = c.get("/api/usage", params={"key": "total", "bucket": "hour", "n": 5}).json()
    assert dict(map(tuple, r["series"][0]["points"]))[HOUR + 3600] == pytest.approx(20)
    assert c.get("/api/share", params={"period": "7d"}).json()["rows"][0]["kwh"] == pytest.approx(17.5)      # 第一個 15 分鐘沒有更早的讀數可減
    assert c.get("/api/usage", params={"key": "沒有"}).status_code == 400
    x = c.post("/api/table.xlsx", json={"name": "測/試", "head": ["項目", "值"], "rows": [["=1+1", 2.5], ["b", None]]})
    ws = load_workbook(io.BytesIO(x.content))["資料"]
    assert ws["A2"].value == "'=1+1" and ws["B2"].value == 2.5
    assert c.post("/api/table.xlsx", json={"name": "x", "head": [], "rows": []}).status_code == 400
