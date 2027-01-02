"""登入與權限。"""
import json
import time

import pytest
from fastapi.testclient import TestClient

from meter_ems import __main__ as cli
from meter_ems import accounts as A
from meter_ems.api import Keys
from meter_ems.server import create_app

from test_analysis import NoLines, fill, make

PW = "correct-horse"
H = {"X-EMS": "1"}


@pytest.fixture
def app(tmp_path):
    s, st, q = make(tmp_path, ["a"])
    fill(st, "a", dict(power_kw=6), noise=0)
    a = create_app(s, st, NoLines)
    a.acc, a.dir = A.Accounts(tmp_path), tmp_path
    return a


def client(app, name=None, pw=PW, ip="10.0.0.5", host="ems:8600"):
    c = TestClient(app, client=(ip, 5000), base_url=f"http://{host}", headers=H)
    if name:
        assert c.post("/api/login", json={"name": name, "password": pw}).status_code == 200
    return c


def paths(app):
    out, todo = set(), list(app.routes)
    while todo:
        r = todo.pop()
        p = getattr(r, "path", "")
        if p.startswith("/api/") and not p.startswith("/api/v1"):
            out |= {(m, p) for m in r.methods if m != "HEAD"}
        todo += getattr(getattr(r, "original_router", None), "routes", None) or []
    return out


def test_open_until_first_account(app):
    c = client(app)
    assert c.get("/api/site").status_code == 200
    assert c.get("/api/me").json()["login"] is False
    app.acc.add("boss", PW, "admin")
    assert c.get("/api/site").status_code == 401
    assert c.get("/").status_code == 200 and c.get("/api/health").status_code == 200


def test_everything_needs_login(app):
    app.acc.add("boss", PW, "admin")
    c, ps = client(app), paths(app)
    assert len(ps) > 25 and ("POST", "/api/users") in ps
    for m, p in ps:
        if p not in A.PUBLIC:
            assert c.request(m, p).status_code == 401, p
    for bad in ("x", "a.b.c", "", "Ym9zcw.99999999999.00", "Ym9zcw.99999999999.é"):
        assert c.get("/api/site", headers={"Cookie": f"{A.COOKIE}={bad}".encode()}).status_code == 401


# 業主帳號看得到的，逐項手寫；新增 API 時要想清楚該不該給業主，再加進來
LOOK = {f"/api/{x}" for x in ("site", "overview", "live", "series", "idle", "heat", "duration", "compare", "cost", "cost/month", "chiller", "export", "tree", "events", "monthly", "dashboards", "dashboards/image/{name}",
                              "share", "period", "usage", "demand", "report/idle", "report/compare", "report/cost", "report/chiller", "report/tree", "report/monthly")}


def test_roles(app):
    app.acc.add("boss", PW, "admin")
    app.acc.add("eng", PW, "engineer")
    app.acc.add("owner", PW, "viewer")
    owner, eng, boss = client(app, "owner"), client(app, "eng"), client(app, "boss")
    for m, p in paths(app):
        if p in A.PUBLIC or p == "/api/password":
            continue
        for c, ok in ((owner, m == "GET" and p in LOOK or (m, p) == ("POST", "/api/table.xlsx")), (eng, not p.startswith(("/api/users", "/api/wizard/", "/api/config/", "/api/bring/", "/api/rename"))), (boss, p not in ("/api/bring/status", "/api/bring/cancel", "/api/bring/near"))):      # 帶入舊資料：管理者也要在主機上操作。其他幾個沒附內容會先回 422，見 test_bring.py
            assert (c.request(m, p).status_code != 403) == ok, (m, p)
    assert "problems" not in owner.get("/api/overview").json() and "problems" in eng.get("/api/overview").json()


def test_login_password_change_and_removal(app):
    app.acc.add("boss", PW, "admin")
    app.acc.add("業主", PW, "viewer")
    c = client(app)
    assert c.post("/api/login", json={"name": "業主", "password": "wrong-pass"}).json()["detail"] == c.post("/api/login", json={"name": "nobody", "password": "wrong-pass"}).json()["detail"]
    a, b, boss = client(app, "業主"), client(app, "業主"), client(app, "boss")
    assert a.post("/api/password", json={"old": "nope-nope", "new": "new-password"}).status_code == 400
    assert a.post("/api/password", json={"old": PW, "new": "short"}).status_code == 400
    assert a.post("/api/password", json={"old": PW, "new": "new-password"}).status_code == 200
    assert a.get("/api/site").status_code == 200 and b.get("/api/site").status_code == 401         # 其他裝置要重新登入
    assert boss.post("/api/users/remove", json={"name": "業主"}).status_code == 200
    assert a.get("/api/site").status_code == 401
    assert boss.post("/api/logout", json={}).status_code == 200 and boss.get("/api/site").status_code == 401


def test_cookie_flags_and_expiry(app, monkeypatch):
    app.acc.add("boss", PW, "admin")
    h = client(app).post("/api/login", json={"name": "boss", "password": PW, "remember": True}).headers["set-cookie"].lower()
    assert "httponly" in h and "samesite=strict" in h and "max-age=7776000" in h
    t = app.acc.token("boss", 60)
    assert app.acc.user(t)["role"] == "admin"
    n, exp, salt, sig = t.split(".")
    assert app.acc.user(f"{n}.{int(exp) + 999}.{salt}.{sig}") is None
    monkeypatch.setattr(A.time, "time", lambda now=time.time(): now + 61)
    assert app.acc.user(t) is None


def test_first_account_only_on_this_computer(app):
    b = {"name": "boss", "password": PW}
    for c in (client(app), client(app, ip="127.0.0.1", host="evil.example"), client(app, ip="10.0.0.5", host="127.0.0.1:8600")):
        assert c.get("/api/me").json()["can_setup"] is False and c.post("/api/setup", json=b).status_code == 403
    me = client(app, ip="127.0.0.1", host="127.0.0.1:8600")
    assert me.get("/api/me").json()["can_setup"] is True
    assert me.post("/api/setup", json=b, headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 403
    assert me.post("/api/setup", json=b, headers={"X-EMS": ""}).status_code == 403            # 其他網站送來的
    assert me.post("/api/setup", json=b).status_code == 200 and me.get("/api/users").json()[0]["name"] == "boss"
    assert me.post("/api/setup", json={"name": "evil", "password": PW}).status_code == 400


def test_last_admin_stays(app):
    app.acc.add("boss", PW, "admin")
    for f in (lambda: app.acc.remove("boss"), lambda: app.acc.update("boss", role="viewer")):
        with pytest.raises(ValueError, match="管理者"):
            f()
    c = client(app, "boss")
    assert c.post("/api/users/remove", json={"name": "boss"}).status_code == 400
    for bad in ({"name": "", "password": PW, "role": "viewer"}, {"name": "x", "password": "1", "role": "viewer"}, {"name": "x", "password": PW, "role": "root"}, {"name": "boss", "password": PW, "role": "viewer"}):
        assert c.post("/api/users", json=bad).status_code == 400


def test_too_many_tries(app):
    app.acc.add("boss", PW, "admin")
    c, bad = client(app), {"name": "boss", "password": "wrong-pass"}
    assert [c.post("/api/login", json=bad).status_code for _ in range(A.TRY_IP + 1)] == [400] * A.TRY_IP + [429]
    assert c.post("/api/login", json={"name": "boss", "password": PW}).status_code == 429
    assert client(app, "boss", ip="10.0.0.6")                                     # 別人不受影響


def test_broken_file_does_not_open_the_door(app):
    app.acc.add("boss", PW, "admin")
    c = client(app, "boss")
    for text in ("", "{", "[]", "{}", json.dumps({"secret": "a" * 64, "users": {}})):
        app.acc.path.write_text(text)
        assert c.get("/api/site").status_code == 503 and c.get("/api/me").status_code == 503


def test_api_key_is_separate(app):
    app.acc.add("boss", PW, "admin")
    key = Keys(app.dir).add("PowerBI")
    assert client(app).get("/api/v1/summary", headers={"X-API-Key": key}).status_code == 200
    assert client(app, "boss").get("/api/v1/summary").status_code == 401


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PW", PW)
    run = lambda *a: cli.cli(["user", *a, "--data", str(tmp_path)])
    assert run("add", "oscar", "--password-env", "PW") == 0 and run("add", "owner", "--password-env", "PW") == 0
    assert run("list") == 0
    out = capsys.readouterr().out
    assert "管理者　oscar" in out and "檢視者　owner" in out and PW not in A.Accounts(tmp_path).path.read_text()
    old = A.Accounts(tmp_path).token("owner", 60)
    monkeypatch.setenv("PW", "another-pass")
    assert run("password", "owner", "--password-env", "PW") == 0
    acc = A.Accounts(tmp_path)
    assert acc.user(old) is None and acc.verify("owner", "another-pass") and acc.users()[1]["role"] == "viewer"
    assert run("remove", "oscar") != 0 and run("remove", "owner") == 0


def test_viewer_cannot_change_events(app):
    app.acc.add("boss", PW, "admin")
    app.acc.add("owner", PW, "viewer")
    owner, boss = client(app, "owner"), client(app, "boss")
    b = {"t0": int(time.time()) - 100, "kind": "other", "title": "停電"}
    assert owner.post("/api/events", json=b).status_code == 403 and owner.get("/api/events").json() == []
    assert boss.post("/api/events", json=b).status_code == 200 and len(owner.get("/api/events").json()) == 1


def test_logout_cancels_the_login_itself(app):
    app.acc.add("boss", PW, "admin")
    a, b = client(app, "boss"), client(app)
    assert b.post("/api/login", json={"name": "boss", "password": PW, "remember": True}).status_code == 200
    stolen = a.cookies.get(A.COOKIE)
    assert a.post("/api/logout", json={}).status_code == 200
    c = client(app)
    c.cookies.set(A.COOKIE, stolen)
    assert c.get("/api/site").status_code == 401 and b.get("/api/site").status_code == 200       # 別台裝置照常
    assert client(app).post("/api/logout", json={}).status_code == 200
    assert client(app).post("/api/login", json={"name": "x" * 10_000, "password": PW}).status_code == 422


@pytest.mark.parametrize("h", ["X-Forwarded-For", "X-Real-IP", "Forwarded", "Via"])
def test_first_account_not_through_a_proxy(app, h):
    c = client(app, ip="127.0.0.1", host="127.0.0.1:8600")
    assert c.post("/api/setup", json={"name": "boss", "password": PW}, headers={h: "10.1.1.1"}).status_code == 403
    assert client(app, ip="::1", host="[::1]").get("/api/me").json()["can_setup"] is True


def test_browser_protection_headers(app):
    for p in ("/", "/boards.js", "/api/health"):
        h = client(app).get(p).headers
        assert "script-src 'self';" in h["content-security-policy"] and h["x-content-type-options"] == "nosniff"


def test_viewer_excel_has_no_internal_notes_or_addresses(app):
    import io

    import openpyxl
    app.acc.add("boss", PW, "admin")
    app.acc.add("owner", PW, "viewer")
    owner, boss = client(app, "owner"), client(app, "boss")
    now = int(time.time())
    sel = {"pid": "a:power_kw", "t0": now - 7200, "t1": now - 3600}
    n = boss.post("/api/fixes/preview", json=sel).json()["count"]
    assert boss.post("/api/fixes", json={**sel, "how": "set", "value": 5, "note": "內部原因", "count": n}).status_code == 200

    def sheets(c):
        r = c.get("/api/export", params={"circuit": "a", "quantity": "power_kw", "from": now - 7200, "to": now})
        assert r.status_code == 200
        w = openpyxl.load_workbook(io.BytesIO(r.content))
        return {s.title: [[str(x.value) for x in row] for row in s.iter_rows()] for s in w}
    a, b = sheets(boss), sheets(owner)
    assert "修正紀錄" in a and "位址" in a["迴路清單"][0] and "內部原因" in str(a)
    assert "修正紀錄" not in b and not {"位址", "線路"} & set(b["迴路清單"][0]) and "內部原因" not in str(b)
    assert "批數值修正過" in str(b["說明"])                          # 有修正過這件事，業主還是看得到
