"""儀表板和虛擬點位的回收桶（25-7 第二個 PR）。"""
from __future__ import annotations

import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from test_accounts import PW, H, client
from test_virtual import KW, T0, fill, site_of

from meter_ems import accounts as A
from meter_ems import backup, boards, trash
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store


def make_env(tmp_path, extra_site=lambda s: None, with_accounts=False):
    site = site_of()
    extra_site(site)
    st = Store(tmp_path / "ems.db")
    st.register(site.point_ids())
    fill(st)
    acc = A.Accounts(tmp_path) if with_accounts else None
    if acc is not None:
        acc.add("boss", PW, "admin")
        acc.add("eng", PW, "engineer")
        acc.add("owner", PW, "viewer")
    app = create_app(site, st, Collector(site, st), accounts=acc)
    c = TestClient(app, headers=H, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8600")
    return app, c, st, site


# ---------------------------------------------------------------- 儀表板回收桶
def test_board_delete_restore_same_id_and_conflict_and_limit_and_concurrent(tmp_path):
    app, c, st, _ = make_env(tmp_path)
    try:
        # 1) 儲存一個自訂儀表板並刪除 -> 回收桶 -> 還原回原本代號，內容相同、rev + 1
        b = {"id": "custom1", "name": "我的看板", "category": "管理", "viewer": True, "rotate_s": 0,
             "palette": "delta", "colors": [], "span": "7d", "place": "loc.甲棟", "rev": 0,
             "widgets": [{"id": "w1", "type": "kpi", "title": "總覽", "x": 0, "y": 0, "w": 6, "h": 4, "opts": {"items": ["today_kwh"]}}]}
        saved = c.post("/api/dashboards/save", json=b).json()
        assert saved["rev"] == 1
        assert c.post("/api/dashboards/remove", json={"id": "custom1", "rev": 1}).status_code == 200
        tr = c.get("/api/dashboards/trash").json()
        assert len(tr["items"]) == 1 and tr["items"][0]["name"] == "我的看板" and tr["items"][0]["days_left"] == 90

        tid = tr["items"][0]["id"]
        restored = c.post("/api/dashboards/restore", json={"id": tid}).json()
        assert restored["id"] == "custom1" and restored["rev"] == 2
        assert restored["name"] == saved["name"] and restored["place"] == saved["place"] and restored["widgets"] == saved["widgets"]
        assert c.get("/api/dashboards/trash").json()["items"] == []

        # 2) 刪除後原本代號又被別人用掉 -> 還原給新代號，兩個都留
        assert c.post("/api/dashboards/remove", json={"id": "custom1", "rev": 2}).status_code == 200
        tid2 = c.get("/api/dashboards/trash").json()["items"][0]["id"]
        assert c.post("/api/dashboards/save", json=b | {"name": "新看板"}).status_code == 200
        restored2 = c.post("/api/dashboards/restore", json={"id": tid2}).json()
        assert restored2["id"] != "custom1" and restored2["name"] == "我的看板"
        ids = {x["id"] for x in c.get("/api/dashboards").json()["boards"]}
        assert "custom1" in ids and restored2["id"] in ids

        # 3) 儀表板已達上限 -> 還原失敗且回收桶不動
        assert c.post("/api/dashboards/remove", json={"id": restored2["id"], "rev": restored2["rev"]}).status_code == 200
        tid3 = c.get("/api/dashboards/trash").json()["items"][0]["id"]
        cur = c.get("/api/dashboards").json()["boards"]
        for i in range(boards.MAX_BOARDS - len(cur)):
            assert c.post("/api/dashboards/save", json={"id": f"fill{i}", "name": f"看板{i}", "rev": 0}).status_code == 200
        assert c.post("/api/dashboards/restore", json={"id": tid3}).status_code == 400
        assert len(c.get("/api/dashboards/trash").json()["items"]) == 1

        # 刪掉一個騰出空間，測兩個人同時按還原 -> 只有一個成功
        assert c.post("/api/dashboards/remove", json={"id": "fill0", "rev": 1}).status_code == 200
        bar = threading.Barrier(2)

        def go():
            bar.wait()
            return c.post("/api/dashboards/restore", json={"id": tid3}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1, f2 = pool.submit(go), pool.submit(go)
            codes = sorted([f1.result(), f2.result()])
        assert codes == [200, 404]
    finally:
        st.close()


def test_board_rename_updates_trashed_board_place_and_widgets(tmp_path):
    """刪掉儀表板後空間改名，再還原時整頁位置和小部件代號都是新名稱。"""
    app, _, st, _ = make_env(tmp_path, with_accounts=True)
    try:
        c = client(app, "boss")
        b = {"id": "p1", "name": "甲棟看板", "place": "loc.甲棟", "rev": 0,
             "widgets": [{"id": "w1", "type": "compare", "title": "", "x": 0, "y": 0, "w": 4, "h": 4, "opts": {"key": "loc.甲棟", "period": "today"}}]}
        saved = c.post("/api/dashboards/save", json=b).json()
        assert c.post("/api/dashboards/remove", json={"id": "p1", "rev": saved["rev"]}).status_code == 200
        tid = c.get("/api/dashboards/trash").json()["items"][0]["id"]

        # 空間「甲棟」改名為「新甲棟」
        r = c.post("/api/rename", json={"key": "loc.甲棟", "name": "新甲棟"})
        assert r.status_code == 200, r.text

        restored = c.post("/api/dashboards/restore", json={"id": tid}).json()
        assert restored["place"] == "loc.新甲棟"
        assert restored["widgets"][0]["opts"]["key"] == "loc.新甲棟"
    finally:
        st.close()


# ---------------------------------------------------------------- 虛擬點位回收桶
def test_virtual_delete_restore_history_name_taken_missing_source_and_already(tmp_path):
    app, c, st, site = make_env(tmp_path)
    try:
        v = c.post("/api/virtual", json={"name": "照明合計", "kind": "meter", "terms": [{"id": "a", "k": 1}, {"id": "b", "k": 1}]}).json()
        vid = v["id"]
        # 刪除前有歷史資料與即時值
        s_before = c.get("/api/series", params={"key": f"{vid}:power_kw", "from": T0, "to": T0 + 86400}).json()
        assert s_before["series"] and s_before["series"][0]["points"]

        # 刪除 -> 進回收桶
        assert c.post("/api/virtual/remove", json={"id": vid}).status_code == 200
        tr = c.get("/api/virtual/trash").json()["items"]
        assert len(tr) == 1 and tr[0]["item_id"] == vid
        tid = tr[0]["id"]

        # 新增同名虛擬點位 -> 確認產生的 id 不會和回收桶撞名，且還原原點位時要提示改新名稱
        v2 = c.post("/api/virtual", json={"name": "照明合計", "kind": "meter", "terms": [{"id": "a", "k": 1}]}).json()
        assert v2["id"] != vid
        r_conflict = c.post("/api/virtual/restore", json={"id": tid})
        assert r_conflict.status_code == 409 and "輸入新名稱" in r_conflict.json()["detail"]
        assert len(c.get("/api/virtual/trash").json()["items"]) == 1

        # 輸入新名稱還原 -> 用原本的 id，歷史資料立刻回來
        r_ok = c.post("/api/virtual/restore", json={"id": tid, "name": "照明合計（舊）"}).json()
        assert r_ok["id"] == vid and r_ok["name"] == "照明合計（舊）"
        s_after = c.get("/api/series", params={"key": f"{vid}:power_kw", "from": T0, "to": T0 + 86400}).json()
        assert s_after["series"][0]["points"] == s_before["series"][0]["points"]

        # 模擬刪除時寫完回收桶但還沒刪除就斷電（代號還在）-> 還原說明它還在並清掉回收桶那筆
        row = next(x for x in c.get("/api/virtual").json() if x["id"] == vid)
        tid_dup = app.state.trash.put("virtual", vid, row["name"], row, "boss")
        r_dup = c.post("/api/virtual/restore", json={"id": tid_dup}).json()
        assert r_dup["already"] is True and "還在" in r_dup["message"]
        assert c.get("/api/virtual/trash").json()["items"] == []

        # 兩個人同時還原同一個虛擬點位 -> 只有一個成功
        assert c.post("/api/virtual/remove", json={"id": vid}).status_code == 200
        tid_race = c.get("/api/virtual/trash").json()["items"][0]["id"]
        bar = threading.Barrier(2)

        def go():
            bar.wait()
            return c.post("/api/virtual/restore", json={"id": tid_race}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1, f2 = pool.submit(go), pool.submit(go)
            codes = sorted([f1.result(), f2.result()])
        assert codes == [200, 400]

        # 來源電表被移除 -> 還原失敗並說明少了哪個，回收桶不動
        assert c.post("/api/virtual/remove", json={"id": vid}).status_code == 200
        tid_gone = c.get("/api/virtual/trash").json()["items"][0]["id"]
        # 模擬來源迴路 "b" 已從設定檔移除（用新 app 載入少了 b 的 site）
        site2 = site_of()
        site2.devices = [d for d in site2.devices if d.id != "b"]
        app2 = create_app(site2, st, Collector(site2, st))
        c2 = TestClient(app2, headers=H, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8600")
        r_gone = c2.post("/api/virtual/restore", json={"id": tid_gone})
        assert r_gone.status_code == 400 and "b" in r_gone.json()["detail"]
        assert len(c2.get("/api/virtual/trash").json()["items"]) == 1
    finally:
        st.close()


# ---------------------------------------------------------------- 故障保護、90天/50個、備份、權限
def test_trash_write_failure_prevents_deletion(tmp_path):
    app, c, st, _ = make_env(tmp_path)
    try:
        v = c.post("/api/virtual", json={"name": "測試點", "kind": "meter", "terms": [{"id": "a", "k": 1}]}).json()
        # 破壞 trash 表模擬寫入失敗 -> 儀表板和虛擬點位都不會被刪掉
        st.db.execute("drop table trash")
        st.db.commit()
        assert c.post("/api/dashboards/remove", json={"id": "main", "rev": 0}).status_code == 500
        assert any(b["id"] == "main" for b in c.get("/api/dashboards").json()["boards"])
        assert c.post("/api/virtual/remove", json={"id": v["id"]}).status_code == 400
        assert any(x["id"] == v["id"] for x in c.get("/api/virtual").json())
    finally:
        st.close()


def test_trash_retention_90_days_and_50_items(tmp_path):
    """M-2：90 天清理與 50 個上限分開驗證，並直接檢查 trash 資料表確認過期列真的刪除。"""
    _, _, st, _ = make_env(tmp_path)
    try:
        now = [1_800_000_000]
        tr = trash.Trash(st, clock=lambda: now[0])
        # 1) 只有 2 筆（遠低於 50 個），確認超過 90 天時真的從 trash 表刪除
        tr.put("board", "old", "很舊的", {"id": "old", "name": "很舊的"})
        now[0] += 91 * 86400
        tr.put("board", "fresh", "新的", {"id": "fresh", "name": "新的"})
        assert st.db.execute("select count(*) from trash where kind='board'").fetchone()[0] == 1
        assert st.db.execute("select count(*) from trash where item_id='old'").fetchone()[0] == 0

        # 2) 全在 90 天內的 55 筆，確認只留最新 50 筆
        for i in range(55):
            now[0] += 1
            tr.put("board", f"b{i}", f"看板{i}", {"id": f"b{i}", "name": f"看板{i}"})
        items = tr.list("board")
        assert len(items) == trash.KEEP_MAX
        assert st.db.execute("select count(*) from trash where kind='board'").fetchone()[0] == trash.KEEP_MAX
        names = [x["name"] for x in items]
        assert "看板54" in names and "看板5" in names and "看板4" not in names
    finally:
        st.close()


def test_virtual_new_id_skips_trashed_id_deterministically(tmp_path, monkeypatch):
    """M-2：讓亂數先回傳回收桶裡的代號，確認新增虛擬點位會跳過並換另一個代號。"""
    from meter_ems import virtual as V

    app, c, st, _ = make_env(tmp_path)
    try:
        v = c.post("/api/virtual", json={"name": "舊點", "kind": "meter", "terms": [{"id": "a", "k": 1}]}).json()
        vid = v["id"]
        assert c.post("/api/virtual/remove", json={"id": vid}).status_code == 200

        seq = iter([vid[2:], "deadbeef"])
        monkeypatch.setattr(V.secrets, "token_hex", lambda n: next(seq))
        v2 = c.post("/api/virtual", json={"name": "新點", "kind": "meter", "terms": [{"id": "a", "k": 1}]}).json()
        assert v2["id"] == "v-deadbeef" and v2["id"] != vid
    finally:
        st.close()


def test_board_swap_holds_lock_with_restore(tmp_path):
    """M-1：swap() 在鎖內同時更新現有儀表板與回收桶，還原不會拿到改名前的舊空間名。"""
    app, _, st, _ = make_env(tmp_path, with_accounts=True)
    try:
        c = client(app, "boss")
        b = {"id": "p2", "name": "甲棟看板2", "place": "loc.甲棟", "rev": 0,
             "widgets": [{"id": "w1", "type": "compare", "title": "", "x": 0, "y": 0, "w": 4, "h": 4, "opts": {"key": "loc.甲棟", "period": "today"}}]}
        saved = c.post("/api/dashboards/save", json=b).json()
        assert c.post("/api/dashboards/remove", json={"id": "p2", "rev": saved["rev"]}).status_code == 200
        tid = c.get("/api/dashboards/trash").json()["items"][0]["id"]
        bar = threading.Barrier(2)

        def do_rename():
            bar.wait()
            return c.post("/api/rename", json={"key": "loc.甲棟", "name": "甲棟新"}).status_code

        def do_restore():
            bar.wait()
            return c.post("/api/dashboards/restore", json={"id": tid}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1, f2 = pool.submit(do_rename), pool.submit(do_restore)
            assert f1.result() == 200 and f2.result() == 200
        got = next(x for x in c.get("/api/dashboards").json()["boards"] if x["id"] == "p2")
        assert got["place"] == "loc.甲棟新" and got["widgets"][0]["opts"]["key"] == "loc.甲棟新"
    finally:
        st.close()


def test_backup_preserves_trash(tmp_path):
    app, c, st, site = make_env(tmp_path)
    try:
        assert c.post("/api/dashboards/remove", json={"id": "main", "rev": 0}).status_code == 200
        bdir = tmp_path / "backups"
        site.backup = backup.BackupConfig(str(bdir), keep=3)
        bk = backup.Backup(site, st.path, None)
        out_dir = bk.run()
        assert out_dir and out_dir.is_dir() and (out_dir / "ems.db").is_file()
        st2 = Store(out_dir / "ems.db")
        try:
            tr2 = trash.Trash(st2)
            assert any(x["item_id"] == "main" for x in tr2.list("board"))
        finally:
            st2.close()
    finally:
        st.close()


def test_trash_permissions_viewer_blocked_engineer_allowed(tmp_path):
    app, _, st, _ = make_env(tmp_path, with_accounts=True)
    try:
        owner = client(app, "owner")
        eng = client(app, "eng")
        for m, p in (("GET", "/api/dashboards/trash"), ("POST", "/api/dashboards/restore"),
                     ("GET", "/api/virtual/trash"), ("POST", "/api/virtual/restore")):
            assert owner.request(m, p, json={"id": 1} if m == "POST" else None).status_code == 403, (m, p)
        assert eng.get("/api/dashboards/trash").status_code == 200
        assert eng.get("/api/virtual/trash").status_code == 200
    finally:
        st.close()
