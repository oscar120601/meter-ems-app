"""寫檔與檔案鎖。"""
from __future__ import annotations

import os
import re
from pathlib import Path

_URL_LOGIN = re.compile(r"(://)[^/\s]*@")


def strip_login(text: str) -> str:
    """去掉網址「://」後面、第一個「/」之前最後一個「@」以前的帳號密碼，不改動其他內容。"""
    return _URL_LOGIN.sub(r"\1", text) if text else text

try:
    import fcntl
except ImportError:                             # Windows
    fcntl = None
    import msvcrt


def write_text(path: Path, text: str, private: bool = False) -> None:
    """先寫到暫存檔並確定進了硬碟，再換掉原本的檔案。突然停電時，留下的不是舊的就是新的，不會是空檔。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644), "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    if fcntl:                                   # Windows 不能、也不必對資料夾做這件事
        d = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(d)
        except OSError:
            pass
        finally:
            os.close(d)


def only_me(path: str | Path) -> None:
    """只讓執行這個程式的帳號讀寫：裡面有密碼。Windows 用資料夾本身的權限。"""
    if fcntl:
        try:
            os.chmod(path, 0o600)
        except OSError:                         # 網路磁碟可能不支援
            pass


class Lock:
    """同一個資料庫只能有一個程式在收集。程式結束或當掉時，作業系統會自動放開。"""

    def __init__(self, db: str | Path):
        self.path, self.f = Path(f"{db}.lock"), None

    def take(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")
        try:
            if fcntl:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            f.close()
            return False
        self.f = f
        return True

    def release(self) -> None:
        f, self.f = self.f, None
        if f:
            if not fcntl:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            f.close()


def running(db: str | Path) -> bool:
    """有沒有程式正在用這個資料庫收集。"""
    if not Path(f"{db}.lock").exists():
        return False
    k = Lock(db)
    if k.take():
        k.release()
        return False
    return True
