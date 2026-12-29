"""異常數值修正與設定變更紀錄。"""
import time

import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.accounts import Accounts
from meter_ems.fixes import Fixes
from meter_ems.history import History, diff
from meter_ems.queries import Queries
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store

NOW = int(time.time()) // 900 * 900
K, E = "d0:power_kw", "d0:energy_kwh"
T = NOW - 7200


@pytest.fixture
def env(tmp_path):
    site = config.parse({"site": {"name": "測試廠"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
                         "devices": [{"id": "d0", "line": "L", "name": "電表", "topic": "d0", "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}}]})
    st = Store(tmp_path / "a.db")
    st.register(site.point_ids())
    st.insert([(st.ids[K], T + 60 * i, 10 if i not in (50, 51) else 9000) for i in range(120)] + [(st.ids[E], T + 60 * i, 100 + i / 6) for i in range(120)])
    st.maintain(NOW + 10)
    yield site, st, Fixes(Queries(site, st))
    st.db.close()


def dump(st):
    return [st.db.execute(f"select * from {t} order by p, ts").fetchall() for t in ("sample", "agg15")]


def drop_raw(st):
    st.db.execute("delete from sample")
    st.db.commit()


@pytest.mark.parametrize("raw", [True, False])
@pytest.mark.parametrize("how,want", [("delete", 10), ("set", 12), ("interp", 10)])
def test_fix_and_undo(env, raw, how, want):
    _, st, fx = env
    if not raw:
        drop_raw(st)                                                    # 過期或從備份還原，只剩彙總
    before = dump(st)
    p = fx.preview(K, T, NOW, above=100)
    assert (p["count"], p["raw"]) == ((2, 2) if raw else (1, 0))
    r = fx.apply(K, T, NOW, 100, None, how, 12, "雜訊", "oscar", p["count"])
    s = st.series([K], T, NOW, 900)[K]
    cell = T + 2700
    if raw:
        assert s[cell][2] == want and s[cell][0] == pytest.approx((10 * 13 + want * 2) / 15 if how != "delete" else 10)
    elif how == "delete":
        assert cell not in s
    else:
        assert s[cell][0] == want
    assert fx.preview(K, T, NOW, above=100)["count"] == 0
    assert fx.marks([K], T, NOW, 900, 0)[K] == {cell: p["count"]}
    x = fx.list()[0]
    assert (x["who"], x["note"], x["count"]) == ("oscar", "雜訊", p["count"])
    fx.undo(r["batch"], "amy")
    assert dump(st) == before and fx.marks([K], T, NOW, 900, 0) == {} and fx.list()[0]["undone_by"] == "amy"
    with pytest.raises(ValueError, match="已經還原"):
        fx.undo(r["batch"], "amy")


def test_undo_after_raw_expired(env):
    """改的時候有原始值，還原時原始值已經過期：用當時存下來的彙總還原。"""
    _, st, fx = env
    old = dump(st)[1]
    r = fx.apply(K, T, NOW, 100, None, "delete", None, "雜訊", "o", 2)
    st.raw_days = 0
    st.db.execute("delete from sample")
    st.db.commit()
    fx.undo(r["batch"], "o")
    assert dump(st)[1] == old and dump(st)[0] == []


def test_fix_before_rollup(env):
    _, st, fx = env
    st.insert([(st.ids[K], NOW + 60 * i, 500 if i == 3 else 10) for i in range(15)])
    r = fx.apply(K, NOW, NOW + 900, 100, None, "delete", None, "x", "o", 1)
    assert not st.db.execute("select 1 from agg15 where ts>=?", (NOW,)).fetchone()
    st.maintain(NOW + 910)
    assert st.series([K], NOW, NOW + 900, 900)[K][NOW][2] == 10
    fx.undo(r["batch"], "o")
    assert st.series([K], NOW, NOW + 900, 900)[K][NOW][2] == 500


def test_order_guard_and_errors(env):
    _, st, fx = env
    a = fx.apply(K, T, NOW, 100, None, "set", 200, "x", "o", 2)
    b = fx.apply(K, T, NOW, 100, None, "delete", None, "x", "o", 2)
    with pytest.raises(ValueError, match="較晚"):
        fx.undo(a["batch"], "o")
    fx.undo(b["batch"], "o")
    fx.undo(a["batch"], "o")
    for args, msg in ((("delete", None, "", 2), "原因"), (("set", None, "x", 2), "數值"), (("delete", None, "x", 5), "重新查詢"), (("zap", None, "x", 2), "方式")):
        with pytest.raises(ValueError, match=msg):
            fx.apply(K, T, NOW, 100, None, args[0], args[1], args[2], "o", args[3])
    with pytest.raises(ValueError, match="前後一天"):
        fx.apply(K, T, NOW, None, None, "interp", None, "x", "o", 120)
    assert fx.preview(K, T, NOW, 5, 20)["count"] == 118 and fx.preview(K, T, NOW, 100, 20)["count"] == 120      # 介於／超出範圍


def test_energy_follows_fix(env):
    _, st, fx = env
    st.db.execute("update sample set v=70000 where p=? and ts between ? and ?", (st.ids[E], T + 3000, T + 5000))
    st.rollup(T, NOW)
    assert st.energy([E], T, NOW)[E] > 60000
    fx.apply(E, T, NOW, 60000, None, "delete", None, "讀錯", "o", fx.preview(E, T, NOW, 60000)["count"])
    assert st.energy([E], T, NOW)[E] == pytest.approx(105 / 6)


SITE = "site: {name: 廠, contract_kw: 100}\nlines:\n- {id: L, protocol: mqtt, host: h, password: abc}\ndevices:\n- {id: d0, line: L, topic: t, points: {power_kw: {path: p}}}\n"


def test_history(env, tmp_path):
    _, st, _ = env
    f = tmp_path / "cfg" / "site.yaml"
    f.parent.mkdir()
    f.write_text(SITE, encoding="utf-8")
    h = History(st, f)
    assert h.note() and not h.note()
    two = SITE.replace("contract_kw: 100", "contract_kw: 120").replace("abc", "xyz") + "- {id: d1, line: L, topic: u, points: {power_kw: {path: p}}}\n"
    f.write_text(two, encoding="utf-8")
    assert h.list()["pending"] and h.note()
    v = h.list()["versions"]
    ch = {x["where"]: (x["old"], x["new"]) for x in v[0]["changes"]}
    assert ch["案場 › 契約容量"] == ("100", "120") and ch["線路 › L › password"] == ("（不顯示）", "（不顯示）") and ch["設備 › d1"] == (None, "（整項）")
    assert "abc" not in str(v) and "xyz" not in str(v)
    h.restore(v[1]["id"], "oscar")
    assert f.read_text(encoding="utf-8") == SITE and h.list()["versions"][0]["who"] == "oscar"
    f.write_text("lines: [", encoding="utf-8")
    h.note()
    with pytest.raises(ValueError, match="不能用"):
        h.restore(h.list()["versions"][0]["id"], "oscar")
    assert diff({"site.yaml": "a: 1"}, {"site.yaml": "a: 1"}) == []


def test_api_and_roles(env, tmp_path):
    site, st, _ = env
    acc = Accounts(tmp_path)
    app = create_app(site, st, Collector(site, None), accounts=acc)
    h, body = {"X-EMS": "1"}, {"pid": K, "t0": T, "t1": NOW, "above": 100}
    c = TestClient(app)
    fix = body | {"how": "delete", "note": "雜訊", "count": 2}
    assert c.post("/api/fixes", json=fix, headers=h).status_code == 400          # 還沒有帳號，記不了是誰改的
    acc.add("boss", "password-1", "admin")
    acc.add("eng", "password-1", "engineer")
    acc.add("own", "password-1", "viewer")
    as_ = {}
    for n in ("eng", "own"):
        as_[n] = TestClient(app)
        assert as_[n].post("/api/login", json={"name": n, "password": "password-1"}, headers=h).status_code == 200
    assert as_["own"].post("/api/fixes/preview", json=body, headers=h).status_code == 403
    assert as_["own"].get("/api/fixes").status_code == 403
    assert as_["eng"].post("/api/fixes/preview", json=body, headers=h).json()["count"] == 2
    r = as_["eng"].post("/api/fixes", json=fix, headers=h).json()
    assert as_["eng"].get("/api/fixes").json()[0]["who"] == "eng"
    s = as_["own"].get(f"/api/series?key={K}&key=total:power_kw&from={T}&to={NOW}").json()["series"]
    assert all(sum(n for _, n in x["fixed"]) == 2 for x in s)                    # 檢視者看得到標示
    for b in (0, 900):
        x = as_["eng"].get(f"/api/export?circuit=d0&quantity=power_kw&from={T}&to={NOW}&bucket={b}")
        import io

        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(x.content))
        assert wb["修正紀錄"]["J2"].value == "eng" and wb["修正紀錄"]["E2"].value == 2
    assert as_["eng"].post("/api/settings/restore", json={"id": 1}, headers=h).status_code == 403
    assert as_["eng"].post("/api/fixes/undo", json={"id": r["batch"]}, headers=h).status_code == 200


def test_short_range_without_raw_uses_rollup(env):
    """從備份還原後沒有原始值，看短期間也要有曲線。"""
    site, st, fx = env
    assert fx.q.series([K], T, NOW)["bucket"] < 900
    drop_raw(st)
    r = fx.q.series([K], T, NOW)
    assert r["bucket"] == 900 and len(r["series"][0]["points"]) == 8
