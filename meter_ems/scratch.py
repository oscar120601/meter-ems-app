"""試用模式的暫存資料夾：結束時清掉自己的；被強制關閉而留下的，下次試用時再清。"""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

PREFIX = "meter-ems-"
NAME = re.compile(re.escape(PREFIX) + r"[a-z0-9_]{8}")          # tempfile.mkdtemp 取的名字
OLD_S = 24 * 3600
DBS = tuple(n + x for n in ("demo.db", "other-system.db") for x in ("", "-wal", "-shm", "-journal"))
MINE = frozenset([*DBS, *(n + x for n in ("api_keys.json", "dashboards.json", "users.json") for x in ("", ".tmp"))])


def make() -> Path:
    return Path(tempfile.mkdtemp(prefix=PREFIX))


def drop(home: Path) -> None:
    """刪掉自己建立的資料夾。刪不掉就留給下次清。"""
    shutil.rmtree(home, ignore_errors=True)


def _left(home: Path, now: float) -> list[Path] | None:
    """以前留下、可以清掉的資料夾裡有哪些檔案；只要有一點不確定就回傳 None，整個不動。"""
    s = os.lstat(home)
    if not NAME.fullmatch(home.name) or not stat.S_ISDIR(s.st_mode) or getattr(s, "st_reparse_tag", 0):      # 捷徑、連結不算
        return None
    if hasattr(os, "getuid") and s.st_uid != os.getuid():
        return None
    files = [home / n for n in os.listdir(home)]
    if any(f.name not in MINE for f in files):
        return None
    ss = [os.lstat(f) for f in files]
    if not all(stat.S_ISREG(x.st_mode) for x in ss) or any(now - x.st_mtime <= OLD_S for x in (s, *ss)):
        return None
    return sorted(files, key=lambda f: DBS.index(f.name) if f.name in DBS else len(DBS))        # 資料庫先刪：Windows 上還在用就刪不掉，後面的也不動


def sweep(root: str | Path | None = None, now: float | None = None) -> int:
    """清掉以前的試用模式被強制關閉時留下的資料夾，回傳清了幾個。清不掉不影響啟動。"""
    n, now = 0, time.time() if now is None else now
    try:
        homes = [h for h in Path(root or tempfile.gettempdir()).iterdir() if h.name.startswith(PREFIX)]
    except OSError:
        return 0
    for home in homes:
        try:
            files = _left(home, now)
            if files is None:
                continue
            for f in files:                         # 只刪看過的檔案；中途多出東西時 rmdir 會失敗，不會誤刪
                f.unlink()
            home.rmdir()
            n += 1
        except OSError:
            continue
    return n


@contextlib.contextmanager
def ends_cleanly():
    """收到結束的訊號時，先像 Ctrl+C 一樣把該關的關好，再照原本的方式結束。

    uvicorn 收尾後會把 SIGTERM 再送一次，不接住的話程式當場結束，後面的 finally 都不會執行。
    最後仍然用訊號結束，看門程式才分得出「被人關掉」和「自己正常結束」。
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    got: list[int] = []
    closing = threading.Event()

    def ask(sig, _frame):
        if closing.is_set():                        # 收尾中不再被任何結束訊號打斷，避免遺失最後一批資料
            return
        got.append(sig)
        if sig == getattr(signal, "SIGHUP", None) and signal.getsignal(signal.SIGTERM) is not ask:
            signal.raise_signal(signal.SIGTERM)     # uvicorn 執行中會接手 SIGTERM，但不認得 SIGHUP：用它懂的方式請它收尾
        else:
            closing.set()
            raise KeyboardInterrupt
    old = {}
    for name, ok in (("SIGINT", (signal.SIG_DFL, signal.default_int_handler)), ("SIGTERM", (signal.SIG_DFL,)), ("SIGHUP", (signal.SIG_DFL,))):
        sig = getattr(signal, name, None)
        if sig is not None and signal.getsignal(sig) in ok:      # nohup 執行的要照樣不理會
            old[sig] = signal.signal(sig, ask)
    try:
        yield
    finally:
        for sig, h in old.items():
            signal.signal(sig, h)
        if got and got[0] != signal.SIGINT:
            with contextlib.suppress(OSError, ValueError):                   # 視窗已經關掉，沒有地方可以印
                sys.stdout.flush()
            signal.raise_signal(got[0])
