"""整套流程：模擬電表 → 收集 → 資料庫 → API。"""
import time
from pathlib import Path

from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.sim import SimSite, seed_history
from meter_ems.store import Store

DEMO = Path(__file__).parent.parent / "sites" / "demo.yaml"


def test_end_to_end(tmp_path):
    site = config.load(DEMO)
    dead = site.devices[1].id
    sim = SimSite(site, dead={dead}, time_scale=0.02)
    for lid, addr in sim.start().items():
        ln = next(x for x in site.lines if x.id == lid)
        ln.host, ln.port = addr
        ln.interval_s = ln.slow_interval_s = 1
    store = Store(tmp_path / "x.db")
    store.register(site.point_ids())
    seed_history(site, store, sim, days=2)
    col = Collector(site, store.sink)
    store.start()
    col.start()
    try:
        c = TestClient(create_app(site, store, col))
        end = time.time() + 20
        while time.time() < end:
            comm = c.get("/api/comm").json()
            if all(d["state"] in ("ok", "offline") for d in comm["devices"]) and store.latest:
                break
            time.sleep(0.2)
        assert {d["id"] for d in comm["devices"] if d["state"] != "ok"} == {dead}
        assert sim.overlap == 0                                     # 同一條線路從沒有兩個請求撞在一起
        n = sum(sim.requests.values())
        w = col.workers[0]
        for _ in range(30):                                         # 狂刷畫面不會多問電表
            c.get("/api/overview"), c.get("/api/live"), c.get("/api/comm")
        assert sum(sim.requests.values()) - n < 40 * len(col.workers) and w.is_alive()
        o = c.get("/api/overview").json()
        assert o["power_kw"] > 0 and o["today_kwh"] >= 0 and o["devices_ok"] == o["devices_total"] - 1
        assert o["problems"][0]["id"] == dead
        t = int(time.time())
        r = c.get("/api/series", params={"key": ["total:power_kw", f"{site.circuits[1].id}:power_kw"], "from": t - 86400, "to": t}).json()
        assert [len(s["points"]) > 90 for s in r["series"]] == [True, True]
        assert c.get("/api/series", params={"key": "x", "from": t - 60, "to": t}).status_code == 400
        assert c.get("/api/series", params={"key": "a:b", "from": t, "to": t}).status_code == 400
        assert "能源管理系統" in c.get("/").text and c.get("/vendor/uPlot.iife.min.js").status_code == 200
        assert c.post("/api/overview").status_code == 403                       # 不是從畫面送來的
        assert c.post("/api/overview", headers={"X-EMS": "1"}).status_code == 405
    finally:
        col.stop()
        store.close()
        sim.stop()
