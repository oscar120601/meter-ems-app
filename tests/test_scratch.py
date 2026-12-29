"""任務單 K：試用模式的暫存檔自動清理，以及名稱裡的空格。"""
from __future__ import annotations

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from meter_ems import intake, scratch
from meter_ems.config import ConfigError, clean_name, clean_title
from meter_ems.sim_net import LogTable

ROOT = Path(__file__).resolve().parent.parent
HOUR = 3600
posix = pytest.mark.skipif(os.name == "nt", reason="Windows 沒有這種訊號")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class App:
    """真的開一個子程序，系統暫存資料夾換成測試自己的。"""

    def __init__(self, tmp: Path, *args, port: int = 0, code: str = ""):
        self.tmp, self.port, self.log = tmp / "tmp", port or free_port(), tmp / "log.txt"
        self.tmp.mkdir(exist_ok=True)
        self.out = open(self.log, "wb")
        self.p = subprocess.Popen([sys.executable, *(["-c", code] if code else ["-m", "meter_ems"]), *args, "--port", str(self.port)], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=self.out, stderr=subprocess.STDOUT,
                                  env=os.environ | {"TMPDIR": str(self.tmp), "TMP": str(self.tmp), "TEMP": str(self.tmp), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"})

    def ask(self, path: str, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/{path}", None if body is None else json.dumps(body).encode(), {"X-EMS": "1", "Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=10) as f:
            return json.load(f)

    def wait(self, ok, s: float = 90):
        end = time.time() + s
        while time.time() < end:
            try:
                if ok():
                    return
            except OSError:
                pass
            assert self.p.poll() is None or s < 5, self.text()
            time.sleep(.2)
        raise AssertionError("等太久：" + self.text())

    def up(self):
        self.wait(lambda: self.ask("health")["ok"])
        return self

    def end(self, sig) -> int:
        self.p.send_signal(sig)
        return self.p.wait(60)

    def close(self):
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait(30)
        self.out.close()

    def text(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    @property
    def left(self) -> list[str]:
        return sorted(x.name for x in self.tmp.iterdir() if x.name.startswith(scratch.PREFIX))


@pytest.fixture
def app(tmp_path):
    got = []

    def make(*args, **k):
        got.append(App(tmp_path, *args, **k))
        return got[-1]
    yield make
    for a in got:
        a.close()


# ==================================================================== 1. 結束時清掉
@posix
@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_demo_cleans_up_when_it_ends(app, name):
    a, sig = app("demo").up(), getattr(signal, name)
    assert len(a.left) == 2                         # 試用資料庫，和模擬的別套系統資料庫
    code = a.end(sig)
    assert a.left == [], a.text()
    assert code == (0 if name == "SIGINT" else -sig)                    # 照原本的方式結束，看門程式才分得出來
    assert "Traceback" not in a.text() and "出錯" not in a.text()


@posix
def test_demo_cleans_up_when_stopped_while_starting(app):
    a = app("demo")
    a.wait(lambda: "正在產生" in a.text())
    assert a.left
    assert a.end(signal.SIGTERM) != 0
    assert a.left == []


def test_demo_cleans_up_when_port_is_taken(app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        a = app("demo", port=s.getsockname()[1])
        assert a.p.wait(120) == 1
    assert "打不開" in a.text() and a.left == []


def test_demo_is_gone_after_wizard_starts_real_collection(app, tmp_path):
    """精靈存檔後同一個程式會變成看門程式，可能跑好幾個月，所以試用的暫存要先清掉。"""
    a = app("start", "--sites", str(tmp_path / "sites"), "--data", str(tmp_path / "data")).up()
    assert len(a.left) == 2
    d = a.ask("wizard/load", {})
    a.ask("wizard/save", {"rev": d["rev"], "site": {"name": "新案場"}, "lines": [{"id": "G", "host": "127.0.0.1", "port": free_port()}],
                          "devices": [{"id": "m1", "line": "G", "unit": 1, "template": "dpm-c530", "name": "總表", "role": "main"}]})
    a.wait(lambda: not a.ask("site")["demo"])
    assert a.left == [] and (tmp_path / "data" / "site.db").is_file()
    a.p.terminate()
    a.p.wait(60)


@posix
def test_real_collection_saves_the_last_rows_on_sigterm(app, tmp_path):
    f = tmp_path / "site.yaml"
    f.write_text("site: {name: 廠}\nlines: [{id: L, protocol: mqtt, host: 127.0.0.1, port: %d}]\ndevices: [{id: d, line: L, name: 表, topic: d, points: {power_kw: {path: p}}}]\n" % free_port(), encoding="utf-8")
    code = """
import sys, time
from meter_ems import store, __main__ as m
def start(self):                                    # 平常幾秒寫一次；這裡都不寫，只剩關閉時那一次
    self.sink(time.time(), [("d:power_kw", 12.5)])
store.Store.start = start
sys.exit(m.main(sys.argv[1:]))
"""
    a = app("run", "--site", str(f), "--db", str(tmp_path / "x.db"), code=code).up()
    count = lambda: sqlite3.connect(tmp_path / "x.db").execute("select count(*) from sample where v=12.5").fetchone()[0]
    assert count() == 0
    assert a.end(signal.SIGTERM) == -signal.SIGTERM
    assert count() == 1


def test_log_table_removes_its_folder(tmp_path, monkeypatch, capfd):
    monkeypatch.setattr(scratch.tempfile, "tempdir", str(tmp_path))
    ln = SimpleNamespace(options={})
    t = LogTable(ln, lambda: {}, refresh_s=.01)
    assert Path(ln.options["database"]).is_file()
    time.sleep(.1)
    t.shutdown()
    t.server_close()
    assert not t.thread.is_alive() and list(tmp_path.iterdir()) == [] and "Traceback" not in capfd.readouterr().err


def test_drop_takes_the_whole_folder(tmp_path):
    h = tmp_path / "a"
    (h / "images").mkdir(parents=True)
    (h / "images" / "1.png").write_text("x")
    scratch.drop(h)
    assert not h.exists()
    scratch.drop(h)                                 # 已經不在也沒關係


@posix
def test_drafts_from_trial_mode_are_still_there(app, tmp_path):
    """試用時填到一半的點位：關掉再開還在；開始正式收集後，用掉的那份刪掉，另一份還在。"""
    args = ("start", "--sites", str(tmp_path / "sites"), "--data", str(tmp_path / "data"))
    names = lambda a: sorted(d["name"] for d in a.ask("wizard/draft-list", {}))
    a = app(*args).up()
    assert names(a) == []
    revs = {i: a.ask("wizard/draft-save", {"id": i * 8, "rev": 0, "name": i, "web": True, "rows": [{"s": "site", "n": 2, "v": {}}]})["rev"] for i in "ab"}
    assert a.end(signal.SIGINT) == 0 and a.left == []
    files = sorted((tmp_path / "data" / "import-drafts").iterdir())
    assert [(f.name, f.stat().st_mode & 0o777) for f in files] == [("aaaaaaaa.json", 0o600), ("bbbbbbbb.json", 0o600)]      # 裡面有內網 IP
    b = app(*args).up()
    assert names(b) == ["a", "b"] and len(b.ask("wizard/draft-load", {"id": "a" * 8})["rows"]) == 1
    d = b.ask("wizard/load", {})
    b.ask("wizard/save", {"rev": d["rev"], "site": {"name": "新案場"}, "lines": [{"id": "G", "host": "127.0.0.1", "port": free_port()}],
                          "devices": [{"id": "m1", "line": "G", "unit": 1, "template": "dpm-c530", "name": "總表", "role": "main"}], "drafts": [{"id": "a" * 8, "rev": revs["a"]}]})
    b.wait(lambda: not b.ask("site")["demo"])
    assert names(b) == ["b"] and b.left == []
    b.p.terminate()
    b.p.wait(60)


# ==================================================================== 2. 清掉以前留下的
NOW = 1_800_000_000


def old(root: Path, name="meter-ems-abcd1234", files=("demo.db", "demo.db-wal", "api_keys.json"), hours: float = 25) -> Path:
    h = root / name
    h.mkdir()
    for f in files:
        (h / f).write_text(f)
        os.utime(h / f, (NOW - hours * HOUR,) * 2)
    os.utime(h, (NOW - hours * HOUR,) * 2)
    return h


def same(h: Path) -> dict:
    return {str(p.relative_to(h)): p.read_text() if p.is_file() else None for p in h.rglob("*")}


def test_sweep_removes_what_was_left_behind(tmp_path):
    old(tmp_path)
    old(tmp_path, "meter-ems-x_y_z_12", ("other-system.db",))
    old(tmp_path, "meter-ems-all45678", sorted(scratch.MINE))
    assert scratch.sweep(tmp_path, NOW) == 3 and list(tmp_path.iterdir()) == []
    assert scratch.sweep(tmp_path / "沒有這個資料夾", NOW) == 0


def _name(root):
    return old(root, "meter-ems-dev")


def _other_prefix(root):
    return old(root, "ems-theme-test-abcd1234")


def _unknown_file(root):
    return old(root, files=("demo.db", "重要.xlsx"))


def _folder(root):
    h = old(root)
    (h / "import-drafts").mkdir()
    os.utime(h, (NOW - 25 * HOUR,) * 2)
    return h


def _one_recent(root):
    h = old(root)
    os.utime(h / "demo.db-wal", (NOW - 23 * HOUR,) * 2)
    return h


def _recent_folder(root):
    h = old(root)
    os.utime(h, (NOW - 23 * HOUR,) * 2)
    return h


def _future(root):
    return old(root, hours=-5)


@pytest.mark.parametrize("make", [_name, _other_prefix, _unknown_file, _folder, _one_recent, _recent_folder, _future])
def test_sweep_leaves_anything_doubtful(tmp_path, make):
    h = make(tmp_path)
    was = same(h)
    assert scratch.sweep(tmp_path, NOW) == 0 and same(h) == was


@posix
def test_sweep_ignores_links_and_other_people(tmp_path, monkeypatch):
    root, away = tmp_path / "t", tmp_path / "away"
    root.mkdir(), away.mkdir()
    real = old(away)
    (root / "meter-ems-link5678").symlink_to(real)
    os.utime(root / "meter-ems-link5678", (NOW - 25 * HOUR,) * 2, follow_symlinks=False)
    inside = old(root, files=("demo.db",))
    (inside / "api_keys.json").symlink_to(real / "api_keys.json")
    os.utime(inside / "api_keys.json", (NOW - 25 * HOUR,) * 2, follow_symlinks=False)
    os.utime(inside, (NOW - 25 * HOUR,) * 2)
    was = same(real)
    assert scratch.sweep(root, NOW) == 0 and same(real) == was and len(list(root.iterdir())) == 2
    (inside / "api_keys.json").unlink()
    os.utime(inside, (NOW - 25 * HOUR,) * 2)
    monkeypatch.setattr(scratch.os, "getuid", lambda: os.stat(root).st_uid + 1)
    assert scratch.sweep(root, NOW) == 0 and inside.exists()
    monkeypatch.undo()
    assert scratch.sweep(root, NOW) == 1 and same(real) == was


@posix
def test_killed_demo_is_cleaned_next_time(app):
    a = app("demo").up()
    a.end(signal.SIGKILL)
    was = a.left
    assert len(was) == 2
    for x in was:
        for p in [*(a.tmp / x).iterdir(), a.tmp / x]:
            os.utime(p, (time.time() - 25 * HOUR,) * 2)
    b = app("demo").up()
    assert len(b.left) == 2 and not set(was) & set(b.left)
    b.end(signal.SIGINT)
    assert b.left == []


# ==================================================================== 3. 結束的訊號
@posix
def test_signals_ignored_by_nohup_stay_ignored():
    was = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        with scratch.ends_cleanly():
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN and callable(signal.getsignal(signal.SIGTERM))
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    finally:
        signal.signal(signal.SIGHUP, was)


@posix
@pytest.mark.parametrize("first,second", [("SIGINT", "SIGINT"), ("SIGINT", "SIGTERM"), ("SIGINT", "SIGHUP"), ("SIGTERM", "SIGINT")])
def test_second_signal_does_not_interrupt_closing(app, tmp_path, first, second):
    """收到第一個結束訊號正在寫最後一批資料時，再收到其他結束訊號不能打斷，結束代碼仍照第一個訊號。"""
    f = tmp_path / "site.yaml"
    f.write_text("site: {name: 廠}\nlines: [{id: L, protocol: mqtt, host: 127.0.0.1, port: %d}]\ndevices: [{id: d, line: L, name: 表, topic: d, points: {power_kw: {path: p}}}]\n" % free_port(), encoding="utf-8")
    code = """
import sys, time
from meter_ems import store, __main__ as m
store.Store.start = lambda self: self.sink(time.time(), [("d:power_kw", 12.5)])
real = store.Store.close
def close(self):
    print("closing", flush=True); time.sleep(1.2); real(self)
store.Store.close = close
sys.exit(m.main(sys.argv[1:]))
"""
    db = tmp_path / "x.db"
    a = app("run", "--site", str(f), "--db", str(db), code=code).up()
    sig1, sig2 = getattr(signal, first), getattr(signal, second)
    a.p.send_signal(sig1)
    a.wait(lambda: "closing" in a.text(), s=20)
    a.p.send_signal(sig2)
    rc = a.p.wait(60)
    assert rc == (0 if first == "SIGINT" else -sig1)
    assert sqlite3.connect(db).execute("select count(*) from sample where v=12.5").fetchone()[0] == 1


def test_other_threads_do_not_touch_signals():
    err = []

    def run():
        try:
            with scratch.ends_cleanly():
                pass
        except Exception as e:
            err.append(e)
    t = threading.Thread(target=run)
    t.start()
    t.join()
    assert err == []


# ==================================================================== 4. 名稱裡的空格
@pytest.mark.parametrize("clean", [clean_title, lambda x: clean_name(x, "「表」")])
def test_names_accept_wide_spaces(clean):
    assert clean("台大\u3000EMS") == clean("台大\u00a0EMS") == clean("\u3000台大 EMS\u00a0") == "台大 EMS"
    for bad in ("台大\nEMS", "台大\tEMS", "台大\u200bEMS"):
        with pytest.raises(ConfigError, match="不能有換行或看不見的字元"):
            clean(bad)
    with pytest.raises(ConfigError, match="最多 [38]0 個字$"):
        clean("一" * 81)


def test_title_errors_use_words_people_know():
    for bad in ("一" * 31, "台\n大", 5):
        with pytest.raises(ConfigError, match="^系統名稱") as e:
            clean_title(bad)
        assert "title" not in str(e.value)


def test_import_accepts_wide_spaces_in_names():
    def look(name):
        c = SimpleNamespace(now=SimpleNamespace(items=[]), bad=[], add=lambda *a: None, _choice=lambda *a: "")
        c.err = lambda i, f, msg: c.bad.append(msg)
        v = {"迴路名稱": name}
        intake.Check._common(c, 0, v, {})
        return v["迴路名稱"], c.bad
    assert look("大廳\u3000總表") == ("大廳 總表", [])
    assert look("大廳\n總表")[1] == ["「迴路名稱」不能有換行或看不見的字元"]
    assert look("一" * 81)[1] == ["「迴路名稱」最多 80 個字"]
