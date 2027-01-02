"""登入和帳號紀錄、帳號停用和到期日（25-7 第一個 PR）。"""
from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from test_accounts import PW, H, client
from test_analysis import NoLines, fill, make

from meter_ems import __main__ as cli
from meter_ems import accounts as A
from meter_ems.server import create_app


def make_env(tmp_path, tz_offset_h: float = 8.0, clock=None):
    s, st, _ = make(tmp_path, ["a"])
    s.utc_offset_h = tz_offset_h
    fill(st, "a", dict(power_kw=6), noise=0)
    acc = A.Accounts(tmp_path, tz_offset_h=tz_offset_h, clock=clock)
    app = create_app(s, st, NoLines, accounts=acc)
    return app, acc, st


# ---------------------------------------------------------------- 4.1 停用與到期日
def test_disable_reenable_invalidates_old_token_and_upgrade_keeps_old_token(tmp_path):
    app, acc, st = make_env(tmp_path)
    try:
        acc.add("boss", PW, "admin")
        acc.add("v1", PW, "viewer")
        # 模擬升級前舊格式 users.json（不含 off/until/rev），已發出的 token 仍有效
        old_tok = acc.token("v1", 3600)
        assert acc.user(old_tok) == {"name": "v1", "role": "viewer"}

        boss = client(app, "boss")
        v1 = client(app, "v1")
        assert v1.get("/api/site").status_code == 200

        # 停用後已登入裝置下一次請求立刻 401
        assert boss.post("/api/users/update", json={"name": "v1", "off": True}).status_code == 200
        assert v1.get("/api/site").status_code == 401
        assert acc.user(old_tok) is None

        # 密碼正確但已停用 -> 明確提示；密碼錯誤 -> 一律「帳號或密碼不對」
        anon = client(app)
        r_ok_pw = anon.post("/api/login", json={"name": "v1", "password": PW})
        assert r_ok_pw.status_code == 400 and "已停用" in r_ok_pw.json()["detail"]
        r_bad_pw = anon.post("/api/login", json={"name": "v1", "password": "wrong-password"})
        assert r_bad_pw.status_code == 400 and r_bad_pw.json()["detail"] == "帳號或密碼不對"

        # 停用再啟用，舊憑證不能復活
        assert boss.post("/api/users/update", json={"name": "v1", "off": False}).status_code == 200
        assert v1.get("/api/site").status_code == 401
        assert acc.user(old_tok) is None

        # 重新登入才有效
        v1_new = client(app, "v1")
        assert v1_new.get("/api/site").status_code == 200
    finally:
        st.close()


def test_expiry_boundary_and_non_plus8_timezone(tmp_path):
    """到期日當天 23:59:59 有效、隔天 00:00:00 失效；測 UTC+8 與 UTC-5。"""
    for offset_h in (8.0, -5.0):
        tz = timezone(timedelta(hours=offset_h))
        t_last = datetime(2027, 3, 31, 23, 59, 59, tzinfo=tz).timestamp()
        t_next = datetime(2027, 4, 1, 0, 0, 0, tzinfo=tz).timestamp()
        now = [t_last]
        sub = tmp_path / f"tz_{int(offset_h)}"
        sub.mkdir()
        app, acc, st = make_env(sub, tz_offset_h=offset_h, clock=lambda: now[0])
        try:
            acc.add("boss", PW, "admin")
            acc.add("vendor", PW, "engineer", until="2027-03-31")

            # 當天最後一秒有效
            v = client(app, "vendor")
            assert v.get("/api/site").status_code == 200

            # 隔天第一秒失效（已登入請求 401；密碼正確登入提示已到期；密碼錯誤不透露狀態）
            now[0] = t_next
            assert v.get("/api/site").status_code == 401
            anon = client(app)
            r_exp = anon.post("/api/login", json={"name": "vendor", "password": PW})
            assert r_exp.status_code == 400 and "已到期" in r_exp.json()["detail"]
            r_bad = anon.post("/api/login", json={"name": "vendor", "password": "wrong-password"})
            assert r_bad.status_code == 400 and r_bad.json()["detail"] == "帳號或密碼不對"
        finally:
            st.close()


def test_cannot_lock_out_last_active_permanent_admin_and_self_guard(tmp_path):
    app, acc, st = make_env(tmp_path)
    try:
        acc.add("a1", PW, "admin")
        acc.add("a2", PW, "admin")
        c1 = client(app, "a1")

        # 不能停用自己，也不能替自己設到期日
        assert c1.post("/api/users/update", json={"name": "a1", "off": True}).status_code == 400
        assert c1.post("/api/users/update", json={"name": "a1", "until": "2027-12-31"}).status_code == 400

        # 替 a2 設到期日後，a2 不能算作無期限管理者，所以 a1 不能降權／刪掉
        assert c1.post("/api/users/update", json={"name": "a2", "until": "2027-12-31"}).status_code == 200
        with pytest.raises(ValueError, match="正常使用"):
            acc.update("a1", role="engineer")
        with pytest.raises(ValueError, match="正常使用"):
            acc.disable("a1")
        with pytest.raises(ValueError, match="正常使用"):
            acc.update("a1", until="2027-12-31")
        with pytest.raises(ValueError, match="正常使用"):
            acc.remove("a1")
    finally:
        st.close()


def test_concurrent_disable_last_two_admins_only_one_succeeds(tmp_path):
    import threading

    app, acc, st = make_env(tmp_path)
    try:
        acc.add("a1", PW, "admin")
        acc.add("a2", PW, "admin")
        c1, c2 = client(app, "a1"), client(app, "a2")
        bar = threading.Barrier(2)

        def disable(c, target):
            bar.wait()
            return c.post("/api/users/update", json={"name": target, "off": True}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(disable, c1, "a2")
            f2 = pool.submit(disable, c2, "a1")
            codes = sorted([f1.result(), f2.result()])
        assert codes[0] == 200 and codes[1] in (400, 401)
        # 至少一個管理者仍為正常無期限
        us = acc.users()
        assert sum(1 for u in us if u["role"] == "admin" and u["status"] == "ok" and not u["until"]) == 1

        # 直接以 Barrier 同時呼叫 acc.disable，確認鎖內一定只有一個成功、一個丟 ValueError
        acc.enable("a1")
        acc.enable("a2")
        bar2 = threading.Barrier(2)

        def direct(target):
            bar2.wait()
            try:
                acc.disable(target)
                return "ok"
            except ValueError:
                return "err"

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(direct, "a1")
            f2 = pool.submit(direct, "a2")
            res = sorted([f1.result(), f2.result()])
        assert res == ["err", "ok"]
    finally:
        st.close()


def test_invalid_until_in_file_treated_as_corrupted(tmp_path):
    app, acc, st = make_env(tmp_path)
    try:
        acc.add("boss", PW, "admin")
        d = json.loads(acc.path.read_text(encoding="utf-8"))
        d["users"]["boss"]["until"] = "2027-02-30"
        acc.path.write_text(json.dumps(d), encoding="utf-8")
        acc._stamp = None
        with pytest.raises(ValueError, match="壞了"):
            acc.load()
        assert client(app).get("/api/site").status_code == 503
    finally:
        st.close()


def test_cli_disable_enable_and_list(tmp_path, capsys):
    acc = A.Accounts(tmp_path, tz_offset_h=8.0)
    acc.add("boss", PW, "admin")
    acc.add("v1", PW, "viewer", until="2020-03-31")
    tok = acc.token("v1", 3600)

    assert cli.main(["user", "disable", "v1", "--data", str(tmp_path)]) == 0
    assert acc.state("v1") == "off"
    assert cli.main(["user", "list", "--data", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "已停用" in out and "2020-03-31" in out

    # enable 同時清掉已經過期的到期日
    assert cli.main(["user", "enable", "v1", "--data", str(tmp_path)]) == 0
    u = next(x for x in acc.users() if x["name"] == "v1")
    assert u["off"] is False and u["until"] is None and u["status"] == "ok"
    assert acc.user(tok) is None       # 舊 token 仍不能復活


# ---------------------------------------------------------------- 4.2 紀錄
def test_all_13_log_actions_no_secrets_and_permissions(tmp_path):
    app, acc, st = make_env(tmp_path)
    try:
        # 1) setup
        local = client(app, ip="127.0.0.1", host="127.0.0.1:8600")
        assert local.post("/api/setup", json={"name": "boss", "password": PW}).status_code == 200
        # 2) add
        assert local.post("/api/users", json={"name": "eng", "password": PW, "role": "engineer"}).status_code == 200
        assert local.post("/api/users", json={"name": "own", "password": PW, "role": "viewer"}).status_code == 200
        # 3) role, 4) reset_pw, 5) disable, 6) enable, 7) until
        assert local.post("/api/users/update", json={"name": "own", "role": "engineer"}).status_code == 200
        assert local.post("/api/users/update", json={"name": "own", "role": "viewer"}).status_code == 200
        assert local.post("/api/users/update", json={"name": "own", "password": "new-reset-pw"}).status_code == 200
        assert local.post("/api/users/update", json={"name": "own", "off": True}).status_code == 200
        assert local.post("/api/users/update", json={"name": "own", "off": False}).status_code == 200
        assert local.post("/api/users/update", json={"name": "own", "until": "2028-12-31"}).status_code == 200
        # 8) login_ok (含 X-Forwarded-For，確認不採信偽造 IP)
        eng_c = TestClient(app, client=("10.1.2.3", 5000), base_url="http://ems:8600", headers={**H, "X-Forwarded-For": "9.9.9.9"})
        assert eng_c.post("/api/login", json={"name": "eng", "password": PW}).status_code == 200
        # 9) password (自己改密碼)
        assert eng_c.post("/api/password", json={"old": PW, "new": "my-secret-pw-2"}).status_code == 200
        # 10) logout
        assert eng_c.post("/api/logout", json={}).status_code == 200
        # 11) remove
        assert local.post("/api/users/remove", json={"name": "own"}).status_code == 200
        # 12) login_fail（不存在帳號，故意把密碼打在帳號欄）+ 13) blocked（同 IP 10 次失敗後被擋）
        attacker = TestClient(app, client=("10.9.9.9", 5000), base_url="http://ems:8600", headers=H)
        secret_in_user = "SuperSecretPasswordInName!"
        for _ in range(A.TRY_IP):
            assert attacker.post("/api/login", json={"name": secret_in_user, "password": "x"}).status_code == 400
        assert attacker.post("/api/login", json={"name": secret_in_user, "password": "x"}).status_code == 429

        # 檢視者和工程人員讀不到紀錄
        eng_c2 = client(app, "eng", pw="my-secret-pw-2")
        assert eng_c2.get("/api/users/log").status_code == 403

        # 管理者讀取紀錄
        res = local.get("/api/users/log", params={"limit": 100}).json()
        kinds = {x["kind"] for x in res["items"]}
        assert kinds == set(A.LOG_KINDS)

        # 絕不能出現任何密碼或雜湊，且不存在帳號記成「不存在的帳號」
        dump = json.dumps(res, ensure_ascii=False)
        for secret in (PW, "new-reset-pw", "my-secret-pw-2", secret_in_user):
            assert secret not in dump
        fail_row = next(x for x in res["items"] if x["kind"] == "login_fail")
        assert fail_row["target"] == "不存在的帳號" and fail_row["count"] == A.TRY_IP

        # 來源 IP 不採信 X-Forwarded-For
        assert any(x["ip"] == "10.1.2.3" for x in res["items"] if x["kind"] == "login_ok" and x["target"] == "eng")
        assert "9.9.9.9" not in dump

        # 篩選：target 與 only_fail
        only_fail = local.get("/api/users/log", params={"only_fail": "true"}).json()
        assert all(x["kind"] in ("login_fail", "blocked") for x in only_fail["items"])
        by_eng = local.get("/api/users/log", params={"target": "eng"}).json()
        assert by_eng["items"] and all("eng" in x["target"] for x in by_eng["items"])
    finally:
        st.close()


def test_log_retention_400_days_and_20000_rows(tmp_path):
    """M-4：400 天清理與 20,000 筆上限分開驗證。"""
    _, _, st = make_env(tmp_path)
    try:
        now = [1_800_000_000]
        alog = A.AccountLog(st, clock=lambda: now[0])
        # 1) 只有 2 筆（遠低於 20,000），確認 401 天前的那一筆會因為超過 400 天被刪掉
        st.db.execute("insert into account_log(ts, kind, target, who, ip, note, count) values(?,?,?,?,?,?,1)",
                      (now[0] - 401 * 86400, "login_ok", "old", "old", "1.1.1.1", ""))
        st.db.commit()
        alog.record("login_ok", "fresh", "fresh", "1.1.1.1")
        assert st.db.execute("select count(*) from account_log").fetchone()[0] == 1
        assert st.db.execute("select count(*) from account_log where target='old'").fetchone()[0] == 0

        # 2) 全在 1 天內的 20,005 筆，確認只留最新 20,000 筆
        rows = [(now[0] - 1000 + (i % 500), "login_ok", f"u{i}", "u", "1.1.1.1", "", 1) for i in range(A.LOG_MAX + 5)]
        st.db.executemany("insert into account_log(ts, kind, target, who, ip, note, count) values(?,?,?,?,?,?,?)", rows)
        st.db.commit()
        alog.record("login_ok", "newest", "newest", "1.1.1.1")
        assert st.db.execute("select count(*) from account_log").fetchone()[0] == A.LOG_MAX
        assert st.db.execute("select target from account_log order by id desc limit 1").fetchone()[0] == "newest"
    finally:
        st.close()


def test_until_9999_rejected_and_existing_file_safe(tmp_path):
    """M-1：存檔拒絕 9999-12-31；若檔案裡已經有 9999-12-31，帳號頁和登入仍不會出錯。"""
    app, acc, st = make_env(tmp_path)
    try:
        acc.add("boss", PW, "admin")
        acc.add("v1", PW, "viewer")
        boss = client(app, "boss")
        assert boss.post("/api/users/update", json={"name": "v1", "until": "9999-12-31"}).status_code == 400
        # 檔案裡已有 9999-12-31 時，load/users/login 都要正常
        d = json.loads(acc.path.read_text(encoding="utf-8"))
        d["users"]["v1"]["until"] = "9999-12-31"
        acc.path.write_text(json.dumps(d), encoding="utf-8")
        acc._stamp = None
        assert boss.get("/api/users").status_code == 200
        assert client(app, "v1").get("/api/site").status_code == 200
    finally:
        st.close()


def test_blocked_merged_and_five_minute_window_from_start(tmp_path):
    """M-2、M-3：blocked 也要合併；5 分鐘從該筆開始時間算起，慢慢猜超過 5 分鐘要另開一筆。"""
    _, _, st = make_env(tmp_path)
    try:
        now = [1_800_000_000]
        alog = A.AccountLog(st, clock=lambda: now[0])
        # M-2：連續 20 次 blocked 在 5 分鐘內合成 1 筆
        for _ in range(20):
            alog.record("blocked", "不存在的帳號", "", "10.0.0.9", "輸錯太多次，暫停 5 分鐘")
            now[0] += 5
        rows = alog.list(only_fail=True)["items"]
        assert len(rows) == 1 and rows[0]["kind"] == "blocked" and rows[0]["count"] == 20

        # M-3：每 4 分鐘失敗一次，共 3 次（0 分、4 分、8 分）-> 前兩次合併（0 分起算），第 3 次（8 分 > 5 分）另開一筆
        now[0] += 600
        t0 = now[0]
        alog.record("login_fail", "boss", "", "10.0.0.8", "帳號或密碼不對")
        now[0] = t0 + 240
        alog.record("login_fail", "boss", "", "10.0.0.8", "帳號或密碼不對")
        now[0] = t0 + 480
        alog.record("login_fail", "boss", "", "10.0.0.8", "帳號或密碼不對")
        fs = [x for x in alog.list(target="boss")["items"] if x["kind"] == "login_fail"]
        assert len(fs) == 2 and fs[0]["count"] == 1 and fs[1]["count"] == 2 and fs[1]["ts"] == t0
    finally:
        st.close()


def test_expired_then_enabled_or_extended_invalidates_old_token(tmp_path):
    """S-1：到期後再啟用或延後到期日，到期前的舊登入憑證不會復活。"""
    tz = timezone(timedelta(hours=8))
    now = [datetime(2027, 3, 31, 12, 0, tzinfo=tz).timestamp()]
    app, acc, st = make_env(tmp_path, tz_offset_h=8.0, clock=lambda: now[0])
    try:
        acc.add("boss", PW, "admin")
        acc.add("v1", PW, "viewer", until="2027-03-31")
        old_tok = acc.token("v1", 86400 * 10)
        assert acc.user(old_tok) is not None

        # 過期
        now[0] = datetime(2027, 4, 1, 1, 0, tzinfo=tz).timestamp()
        assert acc.user(old_tok) is None

        # 啟用（清掉已過期到期日）-> 舊憑證仍不能用
        acc.enable("v1")
        assert acc.user(old_tok) is None
        new_tok = acc.token("v1", 86400 * 10)
        assert acc.user(new_tok) is not None
    finally:
        st.close()


def test_db_write_failure_does_not_block_login(tmp_path, caplog):
    app, acc, st = make_env(tmp_path)
    try:
        acc.add("boss", PW, "admin")
        # 模擬資料庫寫入失敗（關閉連線或把 account_log 表改成唯讀觸發錯誤）
        st.db.execute("drop table account_log")
        st.db.commit()
        with caplog.at_level(logging.ERROR, logger="meter_ems"):
            c = client(app, "boss")
            assert c.get("/api/site").status_code == 200
        assert any("帳號紀錄寫入失敗" in r.message for r in caplog.records)
        assert all(PW not in r.message for r in caplog.records)
    finally:
        st.close()
