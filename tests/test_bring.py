"""從舊版帶入：資料一筆不少、舊資料夾一個位元都不變、中途停下可以重來、只有主機本人能用（任務單 25-4 第一個 PR）。"""
import hashlib
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import escape

import pytest
from fastapi.testclient import TestClient

from meter_ems import autostart, bring, config
from meter_ems.accounts import Accounts, may
from meter_ems.api import Keys
from meter_ems.backup import SPARE
from meter_ems.files import Lock
from meter_ems.server import create_app
from meter_ems.store import Store
from tests.test_scratch import free_port
from tests.test_widgets_layout import WEB, _run_node

ROOT = Path(__file__).resolve().parent.parent
H = {"X-EMS": "1"}
T0 = 1_790_000_100 // 900 * 900
SITE = """# 自己寫的說明，要留著
site: {name: 甲案場, utc_offset_h: 8}
lines:
- {id: A, name: 甲線, host: 127.0.0.1, port: 9}
- {id: Q, name: 推送, protocol: mqtt, host: 127.0.0.1, port: 9, username: u, password: very-secret}
devices:
- {id: a1, line: A, unit: 1, template: mine, name: 一號}
- {id: q1, line: Q, topic: t, points: {temp_c: {path: t}}}
"""


def make_old(root: Path, text: str = SITE, rows: int = 300) -> Path:
    (root / "sites/templates").mkdir(parents=True)
    (root / "sites/site.yaml").write_text(text, encoding="utf-8")
    t = (ROOT / "sites/templates/demo_ahu.yaml").read_text(encoding="utf-8")
    (root / "sites/templates/demo_ahu.yaml").write_text(t, encoding="utf-8")
    (root / "sites/templates/mine.yaml").write_text(t.replace("id: demo-ahu", "id: mine"), encoding="utf-8")
    (root / "sites/demo.yaml").write_text("舊的示範", encoding="utf-8")
    (root / "sites/certs").mkdir()
    (root / "sites/certs/a.der").write_bytes(b"\x00\r\n\x1a cert")
    d = root / "data"
    st = Store(d / "site.db")
    st.register(["a1:power_kw", "q1:temp_c"])
    st.db.executemany("insert into agg15 values(1,?,1,1,1,1,15)", [(T0 + i * 900,) for i in range(rows)])
    st.db.execute("insert into report_note values('2026-09','備註','boss',1)")
    st.db.commit()
    st.db.close()
    Accounts(d).add("boss", "password-123", "admin")
    Keys(d).add("bi")
    (d / "dashboards.json").write_text(json.dumps({"boards": []}), encoding="utf-8")
    (d / "weather.json").write_text('{"obs": {}}', encoding="utf-8")
    for n in ("images", "import-drafts", "backups/20261225"):
        (d / n).mkdir(parents=True)
    (d / "images/p.png").write_bytes(b"\x89PNG\r\n")
    (d / "import-drafts/abcdefgh.json").write_text('{"rows": []}', encoding="utf-8")
    (d / "backups/20261225/site.db").write_bytes(b"x" * 1000)
    (d / "ems.log").write_text("記錄", encoding="utf-8")
    (d / "site.db.lock").touch()
    return root


def snap(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) if p.is_file() else None for p in sorted(root.rglob("*"))}


@pytest.fixture
def tmp_path(tmp_path):
    """多包一層：自動找會看到上兩層，不能找到別的測試留下的資料夾。"""
    p = tmp_path / "這一項"
    p.mkdir()
    return p


@pytest.fixture(autouse=True)
def no_autostart(monkeypatch):
    monkeypatch.setattr(autostart, "status", lambda: "沒有設定自動啟動")       # 不問這台電腦
    monkeypatch.setattr(autostart, "folder", lambda: None)


@pytest.fixture
def new(tmp_path):
    """試用模式中的新資料夾：(client, app, 新資料夾, 重新啟動了沒)"""
    made, root = [], tmp_path / "新版 EMS"
    shutil.copytree(ROOT / "sites", root / "sites", ignore=lambda d, n: [x for x in n if x.endswith(".yaml") and x not in ("demo.yaml", "demo_ahu.yaml")])

    def fn(client=("127.0.0.1", 5), host="127.0.0.1", demo=True, restart=True):
        s, again = config.load(root / "sites/demo.yaml"), threading.Event()
        s.demo = demo
        home = tmp_path / f"trial{len(made)}"
        st = Store(home / "demo.db")
        st.register(s.point_ids())
        made.append(st)
        app = create_app(s, st, SimpleNamespace(workers=[], status=lambda: []), setup_file=root / "sites/site.yaml", restart=again.set if restart else None, data=root / "data")
        return TestClient(app, base_url=f"http://{host}", client=client, headers=H), app, root, again
    yield fn
    for st in made:
        st.db.close()


def post(c, what, **b):
    return c.post(f"/api/bring/{what}", json=b)


def finish(c, app) -> dict:
    app.state.bring.thread.join(30)
    return post(c, "status").json()


def go(c, app, old, **b) -> dict:
    r = post(c, "start", path=str(old), **b)
    assert r.status_code == 200, r.text
    return finish(c, app)


def count(db: Path) -> dict:
    c = sqlite3.connect(db)
    try:
        return {t: c.execute(f"select count(*) from {t}").fetchone()[0] for t, in c.execute("select name from sqlite_master where type='table'").fetchall()}
    finally:
        c.close()


def nothing_placed(root: Path) -> bool:
    """還是試用模式，也沒有留下做到一半的。"""
    d = root / "data"
    return not (root / "sites/site.yaml").exists() and {p.name for p in d.iterdir()} <= {"bring-in.lock"} if d.exists() else not (root / "sites/site.yaml").exists()


# ---------------------------------------------------------------- 正常帶入
def test_everything_comes_over_and_old_folder_is_untouched(new, tmp_path):
    old = make_old(tmp_path / "舊版 EMS")
    was, rows = snap(old), count(shutil.copy(old / "data/site.db", tmp_path / "count.db"))
    c, app, root, again = new()
    assert post(c, "load").json()["ok"] is True
    i = post(c, "check", path=str(old)).json()
    assert (i["name"], i["devices"], i["users"], i["boards"], i["db"], i["bad"], i["tail"]) == ("甲案場", 2, 1, 0, True, [], False)
    assert i["first"] == time.strftime("%Y-%m-%d", time.gmtime(T0 + 8 * 3600)) and i["last"] > i["first"]
    assert snap(old) == was                                                     # 只看也不能動到
    j = go(c, app, old)
    assert j["state"] == "done" and j["done"] == j["total"] and j["notes"] == [], j
    assert snap(old) == was
    assert again.wait(10)
    d = root / "data"
    assert (root / "sites/site.yaml").read_text(encoding="utf-8") == SITE
    assert (root / "sites/certs/a.der").read_bytes() == b"\x00\r\n\x1a cert" and (root / "sites/templates/mine.yaml").is_file()
    assert (root / "sites/demo.yaml").read_bytes() == (ROOT / "sites/demo.yaml").read_bytes()
    assert count(d / "site.db") == rows and rows["agg15"] == 300
    assert Accounts(d).verify("boss", "password-123") and [k["name"] for k in Keys(d).load()] == ["bi"]
    assert (d / "images/p.png").is_file() and (d / "import-drafts/abcdefgh.json").is_file() and (d / "dashboards.json").is_file() and (d / "weather.json").is_file()
    assert not [x for x in ("backups", "ems.log", "bring-in.partial", "site.db-wal", "site.db-shm") if (d / x).exists()]
    assert any("backups" in n for n in i["notes"])
    if os.name == "posix":
        assert {(d / x).stat().st_mode & 0o777 for x in ("site.db", "users.json", "api_keys.json")} | {(root / "sites/site.yaml").stat().st_mode & 0o777} == {0o600}
    assert post(c, "load").json()["ok"] is False and "已經有設定" in post(c, "start", path=str(old)).json()["detail"]


def test_last_minutes_still_in_wal_come_too(new, tmp_path):
    old = make_old(tmp_path / "old")
    code = f"""
import os, sqlite3
c = sqlite3.connect({str(old / 'data/site.db')!r}); c.execute('pragma wal_autocheckpoint=0')
c.executemany('insert into sample values(1,?,1)', [(i,) for i in range(500)]); c.commit(); os._exit(0)"""
    subprocess.run([sys.executable, "-"], input=code, encoding="utf-8", check=True)
    assert (old / "data/site.db-wal").stat().st_size > 0
    was = snap(old)
    c, app, root, _ = new()
    assert post(c, "check", path=str(old)).json()["tail"] is True and snap(old) == was
    assert go(c, app, old)["state"] == "done" and snap(old) == was
    assert count(root / "data/site.db")["sample"] == 500


@pytest.mark.parametrize("pick", ["", "sites", "data", ".."])
def test_one_level_off_still_finds_it(new, tmp_path, pick):
    old = make_old(tmp_path / "下載" / "MeterEMS")
    c, *_ = new()
    assert post(c, "check", path=f'"{os.path.normpath(old / pick)}"').json()["path"] == str(old)


def test_settings_without_history(new, tmp_path):
    old = make_old(tmp_path / "old")
    shutil.rmtree(old / "data")
    c, app, root, _ = new()
    i = post(c, "check", path=str(old)).json()
    assert i["db"] is False and i["users"] == 0
    assert go(c, app, old)["state"] == "done" and (root / "sites/site.yaml").is_file() and not (old / "data").exists()


def test_what_was_in_the_new_folder_is_kept(new, tmp_path):
    old = make_old(tmp_path / "old")
    c, app, root, _ = new()
    d = root / "data"
    (d / "images").mkdir(parents=True)
    (d / "import-drafts").mkdir()
    for n in ("site.db", "site.db-wal", "users.json", "images/z.png", "import-drafts/abcdefgh.json"):
        (d / n).write_text("原本的", encoding="utf-8")
    (old / "data/users.json").unlink()                                          # 舊版沒有帳號，新資料夾殘留的帳號檔也不能生效
    (root / "sites/templates/mine.yaml").write_text("原本的", encoding="utf-8")
    j = go(c, app, old)
    assert j["state"] == "done" and len(j["notes"]) == 5, j
    assert not Accounts(d).enabled and not (d / "site.db-wal").exists()
    aside = {p.name.split(".before-bring-in-")[0]: p for p in [*d.iterdir(), *(root / "sites/templates").iterdir()] if ".before-bring-in-" in p.name}
    assert set(aside) == {"site.db", "site.db-wal", "users.json", "images", "mine.yaml"}
    assert aside["site.db"].read_text(encoding="utf-8") == "原本的" == (aside["images"] / "z.png").read_text(encoding="utf-8") == (d / "import-drafts/abcdefgh.json").read_text(encoding="utf-8")


# ---------------------------------------------------------------- 擋下
def _text(f, s):
    f.write_text(s, encoding="utf-8")


@pytest.mark.parametrize("spoil, word", [
    (lambda o: (o / "sites/site.yaml").unlink(), "沒有 sites 裡的 site.yaml"),
    (lambda o: _text(o / "sites/site.yaml", SITE + "x: [very-secret"), "格式有誤，在第"),
    (lambda o: (o / "sites/site.yaml").write_bytes("案場".encode("big5")), "UTF-8"),
    (lambda o: _text(o / "sites/site.yaml", ""), "是空的"),
    (lambda o: _text(o / "sites/site.yaml", SITE.replace("template: mine", "template: 未來的型號")), "讀不懂舊的設定"),
    (lambda o: _text(o / "data/users.json", "{壞"), "帳號檔"),
])
def test_refused_before_copying(new, tmp_path, spoil, word):
    old = make_old(tmp_path / "old")
    spoil(old)
    was = snap(old)
    c, app, root, _ = new()
    for what in ("check", "start"):
        r = post(c, what, path=str(old))
        assert r.status_code == 400 and word in r.json()["detail"] and "secret" not in r.text, r.text
    assert nothing_placed(root) and snap(old) == was


@pytest.mark.parametrize("data", [b"not a database" * 999, None, b""])
def test_broken_database_is_refused(new, tmp_path, data):
    old = make_old(tmp_path / "old", rows=20000)
    f = old / "data/site.db"
    if data is None:                                                            # 開頭是好的，中間壞掉
        b = bytearray(f.read_bytes())
        b[len(b) // 2:len(b) // 2 + 20000] = b"\xff" * 20000
        data = bytes(b)
    f.write_bytes(data)
    c, app, root, again = new()
    assert post(c, "check", path=str(old)).status_code == 200
    j = go(c, app, old)
    assert j["state"] == "failed" and ("已經損壞" in j["error"] or "不是這套系統" in j["error"]), j
    assert nothing_placed(root) and not again.is_set() and f.read_bytes() == data


def test_old_version_still_collecting(new, tmp_path):
    old = make_old(tmp_path / "old")
    c, app, root, _ = new()
    k = Lock(old / "data/site.db")
    assert k.take()
    try:
        assert "請先關掉舊版" in post(c, "check", path=str(old)).json()["detail"]
        app.state.bring._busy = lambda _: False                                 # 核對之後才打開的
        j = go(c, app, old)
        assert j["state"] == "failed" and "請先關掉舊版" in j["error"]
    finally:
        k.release()
    assert nothing_placed(root)
    assert go(c, app, old)["state"] == "done"                                   # 關掉就可以了


def test_old_version_cannot_start_while_copying(new, tmp_path, monkeypatch):
    old = make_old(tmp_path / "old")
    c, app, *_ = new()
    br, seen, real = app.state.bring, [], bring.Bring._copy
    monkeypatch.setattr(bring.Bring, "_copy", lambda self, p, s: (seen.append(Lock(old / "data/site.db").take()), real(self, p, s)))
    assert go(c, app, old)["state"] == "done" and seen == [False]
    k = Lock(old / "data/site.db")
    assert k.take()                                                             # 完成後放開，隨時可以回去用舊版
    k.release()
    assert br.job["state"] == "done"


def test_change_while_copying_is_noticed(new, tmp_path, monkeypatch):
    old = make_old(tmp_path / "old")
    (old / "data/site.db.lock").unlink()
    c, app, root, _ = new()
    real = os.utime

    def slow(p, **k):
        real(p, **k)
        if str(p).endswith("site.db"):
            with open(old / "data/site.db-wal", "ab") as f:
                f.write(b"new")
    monkeypatch.setattr(bring.os, "utime", slow)
    j = go(c, app, old)
    assert j["state"] == "failed" and "有變動" in j["error"] and nothing_placed(root)
    assert not (old / "data/site.db.lock").exists()                             # 沒有鎖檔就不建立


def test_not_its_own_folder_and_no_space(new, tmp_path, monkeypatch):
    c, app, root, _ = new()
    make_old(root / "裡面")
    assert "新版自己的資料夾" in post(c, "check", path=str(root / "裡面")).json()["detail"]
    old = make_old(tmp_path / "old")
    monkeypatch.setattr(bring.shutil, "disk_usage", lambda p: SimpleNamespace(free=SPARE))
    assert "空間不夠" in post(c, "check", path=str(old)).json()["detail"]
    for p in ("", "相對/路徑", str(tmp_path / "沒有")):
        assert post(c, "check", path=p).status_code == 400
    a, b = make_old(tmp_path / "兩個/甲"), make_old(tmp_path / "兩個/乙")
    assert a.name in post(c, "check", path=str(b.parent)).json()["detail"]


def test_links_are_not_followed(new, tmp_path):
    old = make_old(tmp_path / "old")
    (tmp_path / "別處").mkdir()
    (tmp_path / "別處/secret.txt").write_text("x", encoding="utf-8")
    try:
        os.symlink(tmp_path / "別處", old / "sites/link", target_is_directory=True)
    except OSError:
        pytest.skip("這台電腦不能建立捷徑")
    c, app, root, _ = new()
    assert any("sites/link 是捷徑" in n for n in post(c, "check", path=str(old)).json()["notes"])
    assert go(c, app, old)["state"] == "done" and not (root / "sites/link").exists()
    other = make_old(tmp_path / "other")
    shutil.move(other / "data", tmp_path / "moved")
    os.symlink(tmp_path / "moved", other / "data", target_is_directory=True)
    (root / "sites/site.yaml").unlink()
    assert "是捷徑" in post(c, "check", path=str(other)).json()["detail"]
    third = make_old(tmp_path / "third")
    shutil.move(third / "data/users.json", tmp_path / "users.json")
    os.symlink(tmp_path / "users.json", third / "data/users.json")                # 少了帳號檔，新版會變成不用登入
    assert "users.json 是捷徑" in post(c, "check", path=str(third)).json()["detail"]


def test_broken_extras_need_a_yes(new, tmp_path):
    old = make_old(tmp_path / "old")
    for n in ("dashboards.json", "api_keys.json", "import-drafts/abcdefgh.json"):
        _text(old / "data" / n, "{壞")
    c, app, root, _ = new()
    bad = [x["id"] for x in post(c, "check", path=str(old)).json()["bad"]]
    assert sorted(bad) == ["data/api_keys.json", "data/dashboards.json", "data/import-drafts/abcdefgh.json"]
    assert "請先勾選" in post(c, "start", path=str(old), skip=bad[:2]).json()["detail"] and nothing_placed(root)
    assert go(c, app, old, skip=bad)["state"] == "done"
    assert not [x for x in bad if (root / x).exists()] and (root / "data/users.json").is_file()


def test_paths_that_point_to_the_old_folder(new, tmp_path, monkeypatch):
    old = tmp_path / "old"
    q = lambda p: json.dumps(str(p))
    text = SITE.replace("password: very-secret}", "password: very-secret}\n- {id: O, name: 加密, protocol: opc-ua, host: 'opc.tcp://127.0.0.1:9', security: Basic256Sha256, cert: certs/a.der, key: %s}\n- {id: D, name: 舊庫, protocol: database, type: sqlite, database: ../外面.db}" % q(old / "sites/certs/key.pem"))
    make_old(old, text + "backup: {dir: %s}\n" % q(old / "data/backups"))
    monkeypatch.setattr(autostart, "status", lambda: "已設定自動啟動")
    c, *_ = new()
    r = post(c, "check", path=str(old))
    assert r.status_code == 200, r.text
    n = "\n".join(r.json()["notes"])
    assert "「加密」用到舊資料夾裡的 key.pem" in n and "a.der" not in n and "「舊庫」用到的 外面.db 不在 sites 裡" in n and "自動備份的位置指到舊資料夾" in n and "autostart on" in n


# ---------------------------------------------------------------- 中途停下
@pytest.mark.parametrize("step", ["_copy", "_verify", "_place"])
def test_cancel_then_try_again(new, tmp_path, monkeypatch, step):
    old = make_old(tmp_path / "old")
    was = snap(old)
    c, app, root, again = new()
    real = getattr(bring.Bring, step)
    with monkeypatch.context() as m:
        m.setattr(bring.Bring, step, lambda self, p, s: (self.cancel.set(), real(self, p, s))[1])
        assert go(c, app, old)["state"] == "cancelled"
    assert nothing_placed(root) and not again.is_set() and snap(old) == was
    assert go(c, app, old)["state"] == "done"


def test_cancel_button(new, tmp_path, monkeypatch):
    old = make_old(tmp_path / "old")
    c, app, root, _ = new()
    hold, inside = threading.Event(), threading.Event()
    real = bring.Bring._copy
    monkeypatch.setattr(bring.Bring, "_copy", lambda self, p, s: (inside.set(), hold.wait(10), real(self, p, s)))
    post(c, "start", path=str(old))
    assert inside.wait(10) and "正在帶入" in post(c, "start", path=str(old)).json()["detail"]
    assert post(c, "cancel").status_code == 200
    hold.set()
    assert finish(c, app)["state"] == "cancelled" and nothing_placed(root)


def test_every_failure_while_placing_is_put_back(new, tmp_path, monkeypatch):
    """放到正式位置的每一步都失敗一次：都要回到帶入前的樣子，而且可以重來。"""
    old = make_old(tmp_path / "old")
    c, app, root, _ = new()
    (root / "data").mkdir(exist_ok=True)
    (root / "data/site.db").write_text("原本的", encoding="utf-8")
    (root / "data/bring-in.lock").touch()
    was, real, n = snap(root), bring._put, 0
    while True:
        left = [n]

        def put(a, b):
            if left[0] == 0:
                left[0] -= 1
                raise PermissionError(13, "不能寫", str(b))
            left[0] -= 1
            real(a, b)
        with monkeypatch.context() as m:
            m.setattr(bring, "_put", put)
            j = go(c, app, old)
        if j["state"] == "done":
            break
        assert j["state"] == "failed" and "不能寫" in j["error"]
        now = snap(root)
        assert {k for k in now if now[k]} == {k for k in was if was[k]} and all(now[k] == was[k] for k in was if was[k]), n
        n += 1
    assert n >= 10


def test_power_cut_leaves_trial_mode(new, tmp_path):
    """複製到一半斷電：下次打開還是試用模式，做到一半的會清掉；正在帶入的那一個不能清。"""
    old = make_old(tmp_path / "old")
    _, _, root, _ = new()
    stage = root / "data/bring-in.partial"
    (stage / "data").mkdir(parents=True)
    (stage / "data/site.db").write_text("一半", encoding="utf-8")
    k = Lock(root / "data/bring-in")
    assert k.take()
    new()
    assert stage.exists()
    k.release()
    c, app, *_ = new()
    assert not stage.exists() and go(c, app, old)["state"] == "done"


def test_wizard_saved_first(new, tmp_path, monkeypatch):
    old = make_old(tmp_path / "old")
    c, app, root, again = new()
    real = bring.Bring._verify
    monkeypatch.setattr(bring.Bring, "_verify", lambda self, p, s: (real(self, p, s), _text(root / "sites/site.yaml", "精靈存的")))
    j = go(c, app, old)
    assert j["state"] == "failed" and "已經有設定" in j["error"] and (root / "sites/site.yaml").read_text(encoding="utf-8") == "精靈存的"
    assert not (root / "data/site.db").exists() and not again.is_set()


# ---------------------------------------------------------------- 誰能用
@pytest.mark.parametrize("k", [{"client": ("10.0.0.5", 5), "host": "10.0.0.2"}, {"demo": False}, {"restart": False}])
def test_not_offered(new, tmp_path, k):
    old = make_old(tmp_path / "old")
    c, app, root, _ = new(**k)
    assert post(c, "load").json()["ok"] is False
    for what in ("list", "near", "check", "start"):
        r = c.post(f"/api/bring/{what}", json={"path": str(old), "code": app.state.wizard.code})
        assert r.status_code in (400, 403), what
    assert nothing_placed(root)
    assert not may("engineer", "POST", "/api/bring/load") and not may("viewer", "POST", "/api/bring/list") and may("admin", "POST", "/api/bring/start")


def test_admin_on_another_computer_is_refused(new, tmp_path):
    """試用模式也能建立帳號：就算登入成管理者，從別台電腦也不能帶入。"""
    old = make_old(tmp_path / "old")
    c, app, root, _ = new(client=("10.0.0.5", 5), host="10.0.0.2")
    Accounts(tmp_path / "trial0").add("me", "password-456", "admin")
    assert post(c, "load").status_code == 401
    assert c.post("/api/login", json={"name": "me", "password": "password-456"}).status_code == 200
    assert post(c, "load").json() == {"ok": False, "why": "只能在執行這套系統的那台電腦上帶入"}
    for what in ("list", "near", "check", "start", "status", "cancel"):
        assert post(c, what, path=str(old)).status_code == 403, what
    assert nothing_placed(root)


def test_template_that_comes_with_the_new_version(new, tmp_path):
    old = make_old(tmp_path / "old", SITE.replace("template: mine", "template: demo-ahu"))
    (old / "sites/templates/demo_ahu.yaml").write_text((old / "sites/templates/demo_ahu.yaml").read_text(encoding="utf-8") + "# 改過\n", encoding="utf-8")
    c, app, root, _ = new()
    assert any("demo_ahu.yaml 和新版附的不同" in n for n in post(c, "check", path=str(old)).json()["notes"])
    assert go(c, app, old)["state"] == "done"
    assert (root / "sites/templates/demo_ahu.yaml").read_bytes() == (ROOT / "sites/templates/demo_ahu.yaml").read_bytes() and config.load(root / "sites/site.yaml").devices


def test_folder_list(new, tmp_path):
    make_old(tmp_path / "v2")
    (tmp_path / "v10").mkdir()
    (tmp_path / ".藏起來").mkdir()
    (tmp_path / "檔案.txt").touch()
    c, *_ = new()
    r = post(c, "list").json()
    assert r["path"] == str(tmp_path) and r["up"] == str(tmp_path.parent)
    d = {x["name"]: x["old"] for x in r["dirs"]}
    assert d["v2"] is True and d["v10"] is False and list(d).index("v2") < list(d).index("v10") and not {".藏起來", "檔案.txt"} & set(d)
    assert post(c, "list", path=str(tmp_path / "v2")).json()["old"] is True
    assert "不是資料夾" in post(c, "list", path=str(tmp_path / "檔案.txt")).json()["detail"] or os.name == "nt"
    assert "找不到" in post(c, "list", path=str(tmp_path / "沒有")).json()["detail"]


# ---------------------------------------------------------------- 自動找到舊版（25-4 第二個 PR）
def near(c) -> dict:
    r = post(c, "near")
    assert r.status_code == 200, r.text
    return r.json()


def at(new, place: Path):
    """把試用中的新資料夾搬到指定的位置。"""
    c, app, root, _ = new()
    place.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(root, place)
    shutil.rmtree(root)
    app.state.wizard.path = place / "sites/site.yaml"
    app.state.bring.data = place / "data"
    return c, app


@pytest.mark.parametrize("mine, theirs", [("新", "舊"), ("新/MeterEMS", "舊"), ("新", "舊/MeterEMS"), ("新/MeterEMS", "舊/MeterEMS")])
def test_finds_the_old_one_nearby(new, tmp_path, mine, theirs):
    old = make_old(tmp_path / "程式" / theirs)
    was = snap(old)
    c, app = at(new, tmp_path / "程式" / mine)
    r = near(c)
    assert r["more"] is False and len(r["items"]) == 1, r
    x = r["items"][0]
    assert (x["path"], x["name"], x["db"], x["running"], x["why"]) == (str(old), "甲案場", True, False, "") and x["last"] == post(c, "check", path=str(old)).json()["last"]
    assert snap(old) == was
    assert go(c, app, x["path"])["state"] == "done" and snap(old) == was


def test_newest_first_and_at_most_five(new, tmp_path):
    for i, rows in enumerate((100, 900, 300, 1200, 500, 700)):
        o = make_old(tmp_path / f"v{i}", SITE.replace("甲案場", f"案場{rows}"), rows)
        os.utime(o / "data/site.db", (T0 - rows, T0 - rows))                    # 檔案時間和資料相反：要看資料
    bad = make_old(tmp_path / "壞的", SITE + "x: [very-secret", 2000)
    c, *_ = new()
    r = near(c)
    assert [x["name"] for x in r["items"]] == ["案場1200", "案場900", "案場700", "案場500", "案場300"] and r["more"] is True
    for i in (0, 2, 4, 5):
        shutil.rmtree(tmp_path / f"v{i}")
    r = near(c)                                                                 # 讀不懂的排最後，但要列出來
    assert [x["path"] for x in r["items"]][-1] == str(bad) and len(r["items"]) == 3 and "格式有誤" in r["items"][-1]["why"] and "secret" not in json.dumps(r)


def test_near_says_when_still_collecting(new, tmp_path):
    old = make_old(tmp_path / "old")
    c, *_ = new()
    k = Lock(old / "data/site.db")
    assert k.take()
    try:
        assert near(c)["items"][0]["running"] is True
    finally:
        k.release()
    assert near(c)["items"][0]["running"] is False
    shutil.rmtree(old / "data")
    x = near(c)["items"][0]
    assert x["db"] is False and x["last"] is None and not (old / "data").exists()


def test_near_skips_itself_links_and_hidden(new, tmp_path, monkeypatch):
    c, _, root, _ = new()
    make_old(root / "裡面")
    make_old(tmp_path / ".藏起來")
    make_old(tmp_path / "一/二/三層")
    far = make_old(tmp_path / "一/二/很遠/外面")
    try:
        os.symlink(far, tmp_path / "捷徑", target_is_directory=True)
    except OSError:
        pass
    assert near(c) == {"items": [], "more": False}
    monkeypatch.setattr(autostart, "folder", lambda: root / "裡面")
    assert near(c)["items"] == []
    j = make_old(tmp_path / "junction")                                         # Windows 的另一種捷徑，看起來像一般資料夾
    assert [x["path"] for x in near(c)["items"]] == [str(j)]
    monkeypatch.setattr(bring.os.path, "isjunction", lambda p: Path(p) == j, raising=False)
    assert near(c)["items"] == []


def test_near_does_not_look_inside_home(new, tmp_path, monkeypatch):
    """個人資料夾只看直接底下，桌面、下載項目這些連看都不看：Mac 會跳出詢問。"""
    monkeypatch.setattr(bring.Path, "home", lambda: tmp_path)
    make_old(tmp_path / "專案/舊版")
    make_old(tmp_path / "Downloads")
    ok = make_old(tmp_path / "MeterEMS")
    seen, real = [], bring._old
    monkeypatch.setattr(bring, "_old", lambda p: (seen.append(p), real(p))[1])
    c, *_ = new()
    assert [x["path"] for x in near(c)["items"]] == [str(ok)]
    assert tmp_path / "Downloads" not in seen and tmp_path / "專案/舊版" not in seen


def test_near_stops_at_the_limits(new, tmp_path, monkeypatch):
    old = make_old(tmp_path / "a")
    for i in range(30):
        (tmp_path / f"b{i}").mkdir()
    c, *_ = new()
    with monkeypatch.context() as m:
        m.setattr(bring, "NEAR_DIRS", 10)
        assert near(c)["more"] is True
    real = bring._old
    with monkeypatch.context() as m:                                            # 每看一個都很慢
        m.setattr(bring, "NEAR_S", .3)
        m.setattr(bring, "_old", lambda p: (time.sleep(.1), real(p))[1])
        t = time.monotonic()
        assert near(c)["more"] is True and time.monotonic() - t < 1.5 and not c.app.state.bring.looker.is_alive()
    hold = threading.Event()
    with monkeypatch.context() as m:                                            # 硬碟完全沒有反應
        m.setattr(bring, "NEAR_S", .1)
        m.setattr(bring, "_old", lambda p: (hold.wait(20), real(p))[1])
        t = time.monotonic()
        a, one = near(c), c.app.state.bring.looker
        assert a == {"items": [], "more": True} and time.monotonic() - t < 5
        assert near(c)["more"] is True and c.app.state.bring.looker is one      # 還卡著時不會越開越多
        assert post(c, "check", path=str(tmp_path / "沒有")).status_code == 400  # 其他的照常能用
        hold.set()
        one.join(10)
    assert [x["path"] for x in near(c)["items"]] == [str(old)]


@pytest.mark.skipif(os.name == "nt" or getattr(os, "getuid", lambda: 0)() == 0, reason="要能把資料夾設成讀不到")
def test_near_with_unreadable_folder(new, tmp_path):
    old, shut = make_old(tmp_path / "z"), tmp_path / "a"
    shut.mkdir()
    shut.chmod(0)
    try:
        c, *_ = new()
        assert [x["path"] for x in near(c)["items"]] == [str(old)]
    finally:
        shut.chmod(0o700)


def test_near_odd_settings_do_not_break_it(new, tmp_path, monkeypatch):
    make_old(tmp_path / "a", "site: 3\nlines: 5\ndevices: {a: 1}\n")
    ok = make_old(tmp_path / "b")
    c, *_ = new()
    r = near(c)
    assert [x["path"] for x in r["items"]] == [str(ok), str(tmp_path / "a")] and r["items"][1]["why"]
    shutil.rmtree(ok / "data")                                                  # 只有設定、又比較舊的，還是排在讀不懂的前面
    os.utime(ok / "sites/site.yaml", (T0, T0))
    assert near(c)["items"][0]["path"] == str(ok)
    with monkeypatch.context() as m:
        m.setattr(bring.config, "load", lambda p: {}["x"])
        assert [x["why"] for x in near(c)["items"]] == ["舊的設定讀不出來"] * 2
    monkeypatch.setattr(autostart, "folder", lambda: 1 / 0)
    assert near(c) == {"items": [], "more": True}


def test_near_uses_where_autostart_points(new, tmp_path, monkeypatch):
    c, *_ = at(new, tmp_path / "x/y/新")
    old = make_old(tmp_path / "很遠/a/b/舊")
    assert near(c)["items"] == []
    monkeypatch.setattr(autostart, "folder", lambda: old)
    assert [x["path"] for x in near(c)["items"]] == [str(old)]
    monkeypatch.setattr(autostart, "folder", lambda: tmp_path / "已經刪了")
    assert near(c) == {"items": [], "more": False}
    beside = make_old(tmp_path / "x/y/舊")
    monkeypatch.setattr(autostart, "folder", lambda: beside)
    assert len(near(c)["items"]) == 1                                           # 兩種方式找到同一個，只列一次


def test_autostart_folder_is_read_back(tmp_path, monkeypatch):
    monkeypatch.undo()
    where = r"D:\電表 & 工具\Meter EMS"
    x = autostart.task_xml([where + r"\MeterEMS.exe", "start"], where, r"PC\me")
    assert escape(where) in x
    assert autostart.task_folder(x.encode("utf-16")) == autostart.task_folder(x.encode("utf-8")) == where
    assert autostart.task_folder(b"") == autostart.task_folder(b"<Task/>") == autostart.task_folder(b"\xff\xfe\x00") == ""
    f = tmp_path / "a.plist"
    monkeypatch.setattr(autostart.sys, "platform", "darwin")
    monkeypatch.setattr(autostart, "PLIST", f)
    assert autostart.folder() is None
    f.write_bytes(plistlib.dumps(autostart.plist(["/a/MeterEMS", "start"], tmp_path / "電表 EMS")))
    assert autostart.folder() == tmp_path / "電表 EMS"
    for b in (b"xx", plistlib.dumps({}), plistlib.dumps([1]), plistlib.dumps({"WorkingDirectory": 3}), plistlib.dumps({"WorkingDirectory": "a/b"})):
        f.write_bytes(b)
        assert autostart.folder() is None


def test_list_starts_one_level_higher_when_alone(new, tmp_path):
    c, _ = at(new, tmp_path / "解開/MeterEMS")
    assert post(c, "list").json()["path"] == str(tmp_path)
    (tmp_path / "解開/別的").mkdir()
    assert post(c, "list").json()["path"] == str(tmp_path / "解開")


@pytest.mark.parametrize("changed", [False, True])
def test_power_cut_at_every_step_of_placing(new, tmp_path, monkeypatch, changed):
    """放到正式位置的每一步都斷電一次，再重來：資料不多留一份；內容不同的一定留著。"""
    old, n, kept = make_old(tmp_path / "old"), 0, 0
    (old / "data/images/sub").mkdir()
    (old / "data/images/sub/q.png").write_bytes(b"q")
    db, real = (old / "data/site.db").read_bytes(), bring._put
    while True:
        c, app, root, _ = new()
        left = [n]

        def put(a, b):
            if left[0] <= 0:                                                    # 斷電以後什麼都做不了，也不會放回去
                raise OSError("斷電")
            left[0] -= 1
            real(a, b)
        with monkeypatch.context() as m:
            m.setattr(bring, "_put", put)
            j = go(c, app, old)
        if j["state"] == "failed":
            placed = (root / "data/site.db").exists()
            if changed:
                x = sqlite3.connect(old / "data/site.db")
                x.execute("insert or replace into agg15 values(1,?,1,1,1,1,15)", (T0 + 999_900 + n * 900,))
                x.commit()
                x.close()
            j = go(c, app, old)
            aside = [p.name for p in root.rglob("*.before-bring-in-*")]
            assert j["state"] == "done" and len(aside) == (1 if changed and placed else 0), (n, aside)
            kept += len(aside)
            assert count(root / "data/site.db")["agg15"] == count(old / "data/site.db")["agg15"] and (root / "data/images/sub/q.png").read_bytes() == b"q"
            assert changed or (root / "data/site.db").read_bytes() == db
        shutil.rmtree(root)
        shutil.copytree(ROOT / "sites", root / "sites", ignore=lambda d, l: [x for x in l if x.endswith(".yaml") and x not in ("demo.yaml", "demo_ahu.yaml")])
        if left[0] > 0 or n > 40:
            break
        n += 1
    assert 8 <= n <= 40 and (kept > 0) == changed


def test_equal_means_every_byte(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        (d / "s").mkdir(parents=True)
        (d / "s/x").write_bytes(b"same")
    assert bring._equal(a, b)
    (b / "s/x").write_bytes(b"diff")
    assert not bring._equal(a, b) and not bring._equal(a, a / "s/x") and not bring._equal(a / "s/x", tmp_path / "沒有")
    (b / "s/x").write_bytes(b"same")
    (b / "s/y").touch()
    assert not bring._equal(a, b)


# ---------------------------------------------------------------- 真的啟動一次
def test_real_start_trial_then_collecting(tmp_path):
    old = make_old(tmp_path / "舊 版")
    _text(old / "sites/site.yaml", SITE)
    was, root, port = snap(old), tmp_path / "新 版", free_port()
    shutil.copytree(ROOT / "sites/templates", root / "sites/templates")
    url = f"http://127.0.0.1:{port}/api/"

    def ask(path, body=None):
        r = urllib.request.Request(url + path, None if body is None else json.dumps(body).encode(), H | {"Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(r, timeout=10))

    def until(fn, s=90):
        end = time.time() + s
        while time.time() < end:
            try:
                if x := fn():
                    return x
            except OSError:
                pass
            time.sleep(.5)
        raise AssertionError("等太久")
    p = subprocess.Popen([sys.executable, "-m", "meter_ems", "start", "--sites", str(root / "sites"), "--data", str(root / "data"), "--port", str(port)], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        boot = until(lambda: ask("health"))["boot"]
        ask("bring/start", {"path": str(old)})
        until(lambda: ask("health")["boot"] != boot)
        me = ask("me")
        assert me["login"] is True and me["title"] and me["user"] is None       # 換成舊版的帳號
        assert ask("login", {"name": "boss", "password": "password-123"})["ok"] is True
    finally:
        p.terminate()
        p.wait(60)
    assert snap(old) == was and count(root / "data/site.db")["agg15"] == 300


# ---------------------------------------------------------------- 畫面
def test_page_escapes_and_blocks_until_checked():
    src = (WEB / "bring.js").read_text(encoding="utf-8")
    script = f"""
const vm = require('node:vm');
const ctx = {{PAGES: {{}}, Set, Object, JSON, Math, esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => '&#' + c.charCodeAt(0) + ';'), nf: (v, d = 0) => Number(v).toFixed(d)}};
vm.createContext(ctx); vm.runInContext({json.dumps(src)}, ctx);
const run = (s) => vm.runInContext(s, ctx);
run(`BR.at = {{path: '<b>', up: '', old: false, more: 0, places: [], dirs: [{{name: '<i>x', path: '"><i>', old: true}}, {{name: 'y', path: 'y', old: false}}]}}`);
const pick = run('brPick()');
run(`BR.info = {{path: '<b>', name: '<b>', devices: 1, circuits: 1, points: 1, db: true, first: 'a', last: 'b', users: 1, boards: 0, bytes: 2.5e9, notes: ['<b>'], bad: [{{id: 'k', name: '儀表板'}}]}}`);
const a = run('brLook()'); run("BR.skip.add('k')"); const b = run('brLook()');
run("BR.job = {{state: 'failed', error: '<b>'}}"); const f = run('brRun()');
run("BR.job = {{state: 'done'}}; BR.up = false"); const d = run('brRun()');
console.log(JSON.stringify({{raw: /<b>|<i>/.test(pick + a + b + f + d), use: pick.includes('data-use'), open: pick.includes('data-open="y"'), size: a.includes('2.5 GB'), off: /data-a="start" disabled/.test(a), on: /data-a="start" >/.test(b), wait: /data-a="enter" disabled/.test(d)}}));
"""
    assert _run_node(script) == {"raw": False, "use": True, "open": True, "size": True, "off": True, "on": True, "wait": True}


def test_found_list_and_card():
    src = (WEB / "bring.js").read_text(encoding="utf-8")
    script = f"""
const vm = require('node:vm');
const el = {{hidden: true, innerHTML: ''}}, kept = {{}};
const ctx = {{PAGES: {{}}, Set, Object, JSON, Math, location: {{hash: ''}}, $: (s) => s === '#ov-bring' ? el : null, sessionStorage: {{getItem: (k) => kept[k] || null, setItem: (k, v) => {{ kept[k] = v; }}}},
  esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => '&#' + c.charCodeAt(0) + ';'), nf: (v, d = 0) => Number(v).toFixed(d)}};
vm.createContext(ctx); vm.runInContext({json.dumps(src)}, ctx);
const run = (s) => vm.runInContext(s, ctx), card = (s) => {{ run(s + '; brCard()'); return el.hidden ? '' : el.innerHTML; }}, out = {{}};
const A = `{{path: '"><i>', name: '<i>甲', last: '2026-12-31', db: true, running: true, why: ''}}`, B = `{{path: 'b', name: '', last: null, db: true, running: false, why: '<i>格式有誤'}}`;
out.wait = run('brNear()').includes('正在附近找') && card('BR.ok = true') === '';
out.none = run("BR.near = {{items: [], more: false}}; brNear()").includes('附近沒有找到') && card('') === '';
const both = run(`BR.near = {{items: [${{A}}, ${{B}}], more: true}}; brNear()`), c1 = card('');
out.list = both.includes('資料到 2026-12-31') && both.split('data-use').length === 2 && both.includes('格式有誤') && both.includes('可能還有');
out.card = c1.includes('要帶過來嗎') && c1.includes('看全部 2 個') && c1.includes('請先關掉');
out.off = card('BR.ok = false') === '' && card("BR.ok = true; BR.step = 'run'") === '';
const c2 = card(`BR.step = 'pick'; BR.near = {{items: [${{B}}], more: false}}`);
out.odd = c2.includes('設定讀不出來') && !c2.includes('data-a="take"');
out.raw = /<i>/.test(both + c1 + c2);
card(`BR.near = {{items: [${{A}}], more: false}}`);
el.onclick({{target: {{closest: () => ({{dataset: {{a: 'take'}}}})}}}}); out.go = run('BR.want') === '"><i>' && ctx.location.hash === '#bring';
el.onclick({{target: {{closest: () => ({{dataset: {{a: 'no'}}}})}}}}); out.no = el.hidden && card('BR.no = false') === '';
console.log(JSON.stringify(out));
"""
    r = _run_node(script)
    assert r.pop("raw") is False and all(r.values()), r
