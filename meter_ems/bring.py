"""更新版本：找到或選擇舊資料夾，把設定和資料複製過來。只複製，舊資料夾裡的東西一律不動。

先複製到新資料夾的 data/bring-in.partial，檢查過才放到正式位置，site.yaml 最後放。
所以中途取消或斷電，下次打開還是試用模式，可以重來。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import autostart, config
from .accounts import USER_FILE, Accounts, on_this_computer
from .api import KEY_FILE
from .backup import SPARE, readable
from .boards import FILE as BOARD_FILE
from .boards import IMAGES
from .drafts import FOLDER as DRAFTS
from .files import Lock, only_me, running
from .templates import ConfigError

log = logging.getLogger("meter_ems")
STAGE, LOCK = "bring-in.partial", "bring-in"
DB = "site.db"
SIDE = ("", "-wal", "-journal")                     # -shm 是暫時的索引，不必帶
NAMES = {KEY_FILE: "API 金鑰", BOARD_FILE: "儀表板", "weather.json": "氣溫紀錄"}        # 壞掉時可以不帶
OURS = {"demo.yaml", "templates/demo_ahu.yaml"}     # 新版自己附的，用新版的
JUNK = (".tmp", ".lock", ".partial")
MAX_DIRS = 500
BLOCK = 1 << 20
NEAR_S, NEAR_DIRS, NEAR_MAX = 3.0, 5000, 5          # 自動找舊版：最多幾秒、看幾個資料夾、列幾個
PRIVATE = {"desktop", "documents", "downloads", "library", "movies", "music", "pictures"}       # 個人資料夾底下這些，Mac 一看就會跳出詢問


class Ask(BaseModel):
    path: str = Field("", max_length=2000)


class Go(Ask):
    skip: list[str] = Field([], max_length=100)     # 壞掉、使用者同意不帶的檔案


class Stopped(Exception):
    pass


@dataclass
class Plan:
    root: Path
    info: dict
    files: list[tuple[Path, str]] = field(default_factory=list)      # (來源, 在暫存資料夾裡的位置)
    bad: dict[str, str] = field(default_factory=dict)                # {位置: 說明}


def _link(p) -> bool:
    return os.path.islink(p) or getattr(os.path, "isjunction", lambda _: False)(p)


def _is(p: Path, kind=Path.is_file) -> bool:
    try:
        return kind(p)
    except OSError:
        return False


def _old(p: Path) -> bool:
    return _is(p / "sites" / "site.yaml")


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _inside(p: Path, folder: Path) -> bool:
    """p 是不是 folder 自己或在它裡面。"""
    p = Path(os.path.abspath(p))
    return any(_same(x, folder) for x in (p, *p.parents))


def _path(text: str) -> Path:
    t = text.strip().strip('"').strip("'")           # Windows 的「複製為路徑」會加引號
    p = Path(t).expanduser() if t.startswith("~") else Path(t)
    if not t or "\0" in t or not p.is_absolute():
        raise ValueError("請填完整的資料夾路徑，或從清單裡點選")
    return Path(os.path.abspath(p))


def _subs(p: Path):
    """p 底下的資料夾名稱，略過隱藏的和捷徑。"""
    with os.scandir(p) as it:
        for e in it:
            try:
                if not e.name.startswith((".", "$")) and e.is_dir(follow_symlinks=False) and not getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0) & 2:
                    yield e.name
            except OSError:
                pass


def _shallow(p: Path) -> bool:
    """個人資料夾、它的上層和磁碟最上層：東西很多又和這套系統無關，不再往裡看。"""
    home = Path.home().resolve()
    return p in (home, *home.parents) or os.path.ismount(p)


def _equal(a: Path, b: Path) -> bool:
    """兩個檔案或資料夾的內容完全相同。有一點不確定就當作不同。"""
    try:
        if _link(a) or _link(b) or a.is_dir() != b.is_dir():
            return False
        if a.is_dir():
            n = sorted(x.name for x in a.iterdir())
            return n == sorted(x.name for x in b.iterdir()) and all(_equal(a / x, b / x) for x in n)
        if not a.is_file() or a.stat().st_size != b.stat().st_size:
            return False
        with open(a, "rb") as f, open(b, "rb") as g:
            while part := f.read(BLOCK):
                if part != g.read(BLOCK):
                    return False
        return True
    except OSError:
        return False


def _why(e: OSError) -> str:
    return f"{e.strerror or e}" + (f"：{e.filename}" if e.filename else "")


def _drives() -> list[Path]:
    return [Path(f"{c}:\\") for c in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.exists(f"{c}:\\")] if sys.platform == "win32" else []


def _names(text: str) -> list:
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", text)]


def _put(src: Path, dst: Path) -> None:
    """換到正式位置。sites 和 data 不在同一顆硬碟時不能直接改名，改成複製。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        if src.is_dir():
            raise
        tmp = dst.with_name(dst.name + ".tmp")
        shutil.copyfile(src, tmp)
        only_me(tmp)
        os.replace(tmp, dst)
        src.unlink()


class Bring:
    def __init__(self, wz, data: Path):
        self.wz, self.data = wz, Path(data)
        self.job: dict = {"state": "idle"}
        self.begin, self.cancel = threading.Lock(), threading.Event()
        self.thread: threading.Thread | None = None
        self.looking, self.looker, self.seen = threading.Lock(), None, {}

    # ---------- 能不能用 ----------
    def why_not(self) -> str:
        if self.wz.path is None or self.wz.restart is None:
            return "這次的啟動方式不能帶入，請雙擊啟動檔，或用 start 指令啟動"
        if self.wz.path.exists():
            return "這個資料夾已經有設定了，不能再帶入。要用舊的，請另外解壓縮一份新版"
        return "" if self.wz.site.demo else "只有試用模式可以帶入"

    def sweep(self) -> None:
        """清掉上次做到一半的。正在帶入的那一個拿著鎖，不會誤刪。"""
        stage = self.data / STAGE
        if not stage.is_dir() or _link(stage):
            return
        lock = Lock(self.data / LOCK)
        try:
            if lock.take():
                shutil.rmtree(stage, ignore_errors=True)
                lock.release()
        except OSError:
            pass

    # ---------- 選資料夾 ----------
    def folders(self, text: str) -> dict:
        new = self.wz.path.parent.parent.resolve()
        p = _path(text) if text.strip() else self._first(new)
        home = Path.home()
        try:
            out = list(_subs(p))
        except FileNotFoundError:
            raise ValueError(f"找不到這個資料夾：{p}") from None
        except NotADirectoryError:
            raise ValueError(f"這是檔案，不是資料夾：{p}") from None
        except OSError as e:
            raise ValueError(f"打不開 {p}（{e.strerror or e}）。請確認這個帳號可以讀取") from None
        out.sort(key=lambda n: [(isinstance(x, str), x) for x in _names(n)])
        places = [("新版的上一層", new.parent), ("個人資料夾", home), *[(n, home / d) for n, d in (("下載項目", "Downloads"), ("桌面", "Desktop")) if (home / d).is_dir()], *[(str(d), d) for d in _drives()]]
        # 個人資料夾底下不先往裡面看：Mac 會為每一個都跳出詢問
        return {"path": str(p), "up": str(p.parent) if p.parent != p else "", "old": _old(p), "more": max(0, len(out) - MAX_DIRS), "places": [{"name": n, "path": str(d)} for n, d in places],
                "dirs": [{"name": n, "path": str(p / n), "old": not _same(p, home) and _old(p / n)} for n in out[:MAX_DIRS]]}

    def _first(self, new: Path) -> Path:
        """清單從哪裡開始。Windows「全部解壓縮」會多包一層，那一層只有新版自己，就再往上一層。"""
        up = new.parent
        try:
            if set(_subs(up)) <= {new.name} and os.access(up.parent, os.R_OK | os.X_OK):
                return up.parent
        except OSError:
            pass
        return up

    # ---------- 自動找 ----------
    def near(self) -> dict:
        """附近的舊版，資料最新的在前面。硬碟沒有反應時不能一直等，所以另外開一條線去找。"""
        with self.looking:
            if not (self.looker and self.looker.is_alive()):
                self.seen = {"items": [], "more": False}
                self.looker = threading.Thread(target=self._near, args=(self.seen,), daemon=True, name="bring-near")
                self.looker.start()
            seen, t = self.seen, self.looker
        t.join(NEAR_S + 1.5)
        l = sorted(seen["items"], key=lambda x: (not x["why"], x["last"] or "", x["at"]), reverse=True)
        return {"items": [{k: v for k, v in x.items() if k != "at"} for x in l[:NEAR_MAX]], "more": seen["more"] or len(l) > NEAR_MAX or t.is_alive()}

    def _near(self, seen: dict) -> None:
        try:
            end, new = time.monotonic() + NEAR_S, self.wz.path.parent.parent.resolve()
            got: dict[str, Path] = {}
            for p in self._around(new, end, seen):
                if _old(p) and not _inside(p, new):
                    got.setdefault(os.path.normcase(p.resolve()), p)
            for p in sorted(got.values(), key=self._at, reverse=True):
                if time.monotonic() > end + 1:
                    seen["more"] = True
                    break
                seen["items"].append(self._brief(p))
        except Exception:                           # 找不到頂多自己選，不能影響畫面
            log.exception("自動找舊版時出錯")
            seen["more"] = True

    def _around(self, new: Path, end: float, seen: dict):
        """開機自動啟動登記的資料夾，再來是新版的上一層、上兩層，各往裡最多兩層。"""
        if p := autostart.folder():
            yield p
        left, done, home = NEAR_DIRS, set(), Path.home().resolve()
        for top in dict.fromkeys((new.parent, new.parent.parent)):
            yield top
            todo = [(top, 1)]
            for p, depth in todo:                   # 邊走邊加，近的先看
                if p in done or p == new:
                    continue
                done.add(p)
                try:
                    for n in _subs(p):
                        left -= 1
                        if left < 0 or time.monotonic() > end:
                            seen["more"] = True
                            return
                        if _link(p / n) or p == home and n.lower() in PRIVATE:
                            continue
                        yield p / n
                        if depth < 2 and not _shallow(top):
                            todo.append((p / n, depth + 1))
                except OSError:                     # 沒有權限的跳過
                    pass

    def _at(self, root: Path) -> float:
        """最後改過的時間。沒有歷史資料的才看設定檔。"""
        def t(x: str) -> float:
            try:
                return (root / x).stat().st_mtime
            except OSError:
                return 0
        return max(t(f"data/{DB}{s}") for s in SIDE) or t("sites/site.yaml")

    def _brief(self, root: Path) -> dict:
        out = {"path": str(root), "name": "", "last": None, "db": _is(root / "data" / DB), "running": False, "why": "", "at": self._at(root)}
        try:
            _, site = self._site(root / "sites")
            out |= {"name": site.name, "running": self._busy(root / "data" / DB), "last": self._days(root / "data" / DB, site, 1)[1] if out["db"] else None}
        except ValueError as e:
            out["why"] = str(e)
        except Exception:                           # 設定檔亂寫時，什麼錯都有可能
            out["why"] = "舊的設定讀不出來"
        return out

    def find(self, text: str) -> Path:
        """使用者可能選到外面一層，或裡面的 sites、data。"""
        p = _path(text)
        if not _is(p, Path.is_dir):
            raise ValueError(f"找不到這個資料夾，或沒有權限讀取：{p}")
        if _old(p):
            return p
        if p.name.lower() in ("sites", "data") and _old(p.parent):
            return p.parent
        try:
            inner = [x for x in sorted(p.iterdir()) if not _link(x) and _old(x)]
        except OSError as e:
            raise ValueError(f"打不開 {p}（{e.strerror or e}）") from None
        if len(inner) == 1:
            return inner[0]
        if inner:
            raise ValueError(f"裡面有 {len(inner)} 個舊版，請點進去選一個：{'、'.join(x.name for x in inner[:5])}")
        raise ValueError("這裡沒有 sites 裡的 site.yaml。請選 MeterEMS 執行檔所在的資料夾；舊版如果只試用過，就沒有設定可以帶")

    # ---------- 核對 ----------
    def plan(self, text: str) -> Plan:
        if w := self.why_not():
            raise ValueError(w)
        root, new = self.find(text), self.wz.path.parent.parent
        if _inside(root, new) or _inside(root / "data", self.data):
            raise ValueError("這是新版自己的資料夾，請選舊版的")
        sites, data = root / "sites", root / "data"
        for p in (sites, sites / "site.yaml", data, data / DB, data / USER_FILE):       # 帳號檔沒帶到，新版會變成不用登入
            if _link(p):
                raise ValueError(f"{p} 是捷徑，實際的檔案在別處。請照使用說明手動複製")
        if self._busy(data / DB):
            raise ValueError("舊版還在收集，請先關掉舊版，再按一次。有設定開機自動啟動的，只關視窗會再自己打開，要先在舊資料夾執行 autostart off")
        raw, site = self._site(sites)
        p = Plan(root, {"path": str(root), "name": site.name, "devices": len(site.devices), "circuits": len(site.circuits), "points": len(site.point_ids())})
        notes: list[str] = []
        try:
            self._list(p, sites, data, notes)
        except OSError as e:
            raise ValueError(f"舊資料夾有檔案讀不到（{_why(e)}）") from None
        if (data / USER_FILE).is_file() and not readable(data / USER_FILE):
            raise ValueError("舊版的帳號檔 users.json 讀不出來，帶過來也沒有人能登入。請先從備份還原這個檔案")
        p.bad = {rel: NAMES.get(src.name, f"點位草稿 {src.name}") for src, rel in p.files if src.parent == data and src.name in NAMES and not readable(src) or src.parent == data / DRAFTS and not self._json(src)}
        self._paths(raw, root, notes)
        if (data / "backups").is_dir():
            notes.append("以前的自動備份沒有帶過來，還在舊資料夾的 data 裡的 backups")
        try:
            if autostart.status().startswith("已設定"):
                notes.append("這台電腦設定過開機自動啟動，登記的可能是舊版。帶入後請在新資料夾執行「autostart on」，不然下次開機會打開舊版")
        except (OSError, ValueError):
            pass
        size = sum(src.stat().st_size for src, _ in p.files)
        p.info |= {"bytes": size, "notes": notes, "bad": [{"id": k, "name": v} for k, v in p.bad.items()], **self._facts(data, site)}
        self._room(size)
        return p

    def _busy(self, db: Path) -> bool:
        try:
            return running(db)
        except OSError:                             # 唯讀的磁碟不能鎖，改由複製前後的比對把關
            return False

    def _site(self, sites: Path):
        """讀得懂才能帶。錯誤訊息不能引用原文，裡面可能有密碼。"""
        try:
            raw = yaml.safe_load((sites / "site.yaml").read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            m = getattr(e, "problem_mark", None)
            raise ValueError(f"舊的 site.yaml 格式有誤{f'，在第 {m.line + 1} 行附近' if m else ''}") from None
        except UnicodeDecodeError:
            raise ValueError("舊的 site.yaml 不是 UTF-8 文字檔，讀不出來") from None
        except OSError as e:
            raise ValueError(f"舊的 site.yaml 讀不到（{_why(e)}）") from None
        if not isinstance(raw, dict):
            raise ValueError("舊的 site.yaml 是空的，或內容不對")
        try:
            return raw, config.load(sites / "site.yaml")
        except ConfigError as e:
            raise ValueError(f"這個版本讀不懂舊的設定：{e}。舊資料夾可能比較新，或設定本來就有錯") from None
        except OSError as e:
            raise ValueError(f"舊的設定或範本讀不到（{_why(e)}）") from None

    def _list(self, p: Plan, sites: Path, data: Path, notes: list[str]) -> None:
        def walk(top: Path, rel: str):
            for x in sorted(top.iterdir()):
                r = f"{rel}/{x.name}"
                if _link(x):
                    notes.append(f"{r} 是捷徑，沒有帶過來")
                elif x.is_dir():
                    yield from walk(x, r)
                elif x.is_file() and not x.name.endswith(JUNK):
                    yield x, r
        for src, rel in walk(sites, "sites"):
            mine = rel.removeprefix("sites/")
            if mine in OURS:
                own = self.wz.path.parent / mine
                if own.is_file():
                    if mine != "demo.yaml" and own.read_bytes() != src.read_bytes():
                        notes.append(f"{rel} 和新版附的不同，用的是新版那份。自己改過的話，請從舊資料夾複製")
                    continue
            p.files.append((src, rel))
        if not data.is_dir():
            return
        names = [DB + x for x in SIDE] if (data / DB).is_file() else []
        for n in (*names, USER_FILE, *NAMES):
            if _link(data / n):
                notes.append(f"data/{n} 是捷徑，沒有帶過來")
            elif (data / n).is_file():
                p.files.append((data / n, f"data/{n}"))
        for d in (IMAGES, DRAFTS):
            if _link(data / d):
                notes.append(f"data/{d} 是捷徑，沒有帶過來")
            elif (data / d).is_dir():
                p.files += [(s, r) for s, r in walk(data / d, f"data/{d}") if not s.name.endswith(".new")]

    def _json(self, f: Path) -> bool:
        try:
            return isinstance(json.loads(f.read_text(encoding="utf-8")), dict)
        except (OSError, ValueError):
            return False

    def _paths(self, raw: dict, root: Path, notes: list[str]) -> None:
        """設定檔裡寫的檔案位置：指到舊資料夾的照用，但要提醒；沒有帶到的也要說。"""
        sites = root / "sites"
        for ln in raw.get("lines") or []:
            for k in config.FILES + (("database",) if ln.get("type") == "sqlite" else ()):
                if not ln.get(k):
                    continue
                f, name = Path(str(ln[k])), ln.get("name") or ln.get("id")
                if f.is_absolute():
                    if _inside(f, root):
                        notes.append(f"線路「{name}」用到舊資料夾裡的 {f.name}，帶入後仍然讀舊的那份。刪掉舊資料夾之前要先改設定")
                elif not _inside(sites / f, sites):
                    notes.append(f"線路「{name}」用到的 {f.name} 不在 sites 裡，沒有帶過來，請自己複製到新資料夾的相同位置")
                elif k == "database" and _is(sites / f):
                    notes.append(f"線路「{name}」的資料來源 {f.name} 放在舊資料夾的 sites，帶過來的是現在的內容，之後不會跟著更新")
        b = raw.get("backup")
        if isinstance(b, dict) and b.get("dir") and Path(str(b["dir"])).is_absolute() and _inside(Path(str(b["dir"])), root):
            notes.append("自動備份的位置指到舊資料夾。刪掉舊資料夾之前要先改設定")

    def _facts(self, data: Path, site) -> dict:
        """給人核對用的數字。用 immutable 打開，不會在舊資料夾產生或刪掉任何檔案；還在 -wal 的最新資料這時看不到。"""
        out = {"db": (data / DB).is_file(), "users": 0, "boards": 0, "first": None, "last": None, "tail": any(_is(data / (DB + x)) and (data / (DB + x)).stat().st_size > 0 for x in SIDE[1:])}
        try:
            out["users"] = len(Accounts(data).users())
        except (OSError, ValueError):
            pass
        if (data / BOARD_FILE).is_file():
            try:
                out["boards"] = len(json.loads((data / BOARD_FILE).read_text(encoding="utf-8"))["boards"])
            except (OSError, ValueError, KeyError, TypeError):
                out["boards"] = None
        if out["db"]:
            out["first"], out["last"] = self._days(data / DB, site)
        return out

    def _days(self, db: Path, site, limit: float = 0) -> tuple[str | None, str | None]:
        """第一天和最後一天。limit 是最多查幾秒，0 是不限。"""
        c, end = None, time.monotonic() + limit
        try:
            c = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
            if limit:
                c.set_progress_handler(lambda: time.monotonic() > end, 10_000)
            a, b = c.execute("select (select min(ts) from agg15), (select max(ts) from agg15)").fetchone()
            day = lambda t: f"{datetime.fromtimestamp(t, timezone(timedelta(hours=site.utc_offset_h))):%Y-%m-%d}" if t else None
            return day(a), day(b)
        except (sqlite3.Error, OSError, OverflowError, ValueError):
            return None, None                       # 真的壞了，複製之後的檢查會擋下來
        finally:
            if c:
                c.close()

    def _room(self, size: int) -> None:
        p = self.data
        while not p.exists():
            p = p.parent
        free = shutil.disk_usage(p).free
        if free < size + SPARE:
            raise ValueError(f"空間不夠，約需 {(size + SPARE) / 1e9:.1f} GB，只剩 {free / 1e9:.1f} GB")

    # ---------- 帶入 ----------
    def start(self, text: str, skip: list[str]) -> dict:
        with self.begin:
            if self.job["state"] in ("run", "done"):
                raise ValueError("正在帶入，請等它完成")
            p = self.plan(text)
            if left := [v for k, v in p.bad.items() if k not in skip]:
                raise ValueError(f"{'、'.join(left)}讀不出來。不帶這些也可以的話，請先勾選")
            p.files = [(s, r) for s, r in p.files if r not in p.bad]
            self.cancel.clear()
            self.job = {"state": "run", "phase": "複製", "done": 0, "total": p.info["bytes"], "notes": []}
            self.thread = threading.Thread(target=self._run, args=(p,), daemon=True, name="bring")
            self.thread.start()
        return self.job

    def stop(self) -> dict:
        self.cancel.set()
        return self.job

    def _check(self) -> None:
        if self.cancel.is_set():
            raise Stopped

    def _run(self, p: Plan) -> None:
        stage, mine, old = self.data / STAGE, Lock(self.data / LOCK), Lock(p.root / "data" / DB)
        job, got = self.job, False
        try:
            got = mine.take()
            if not got:
                raise ValueError("另一個視窗正在帶入")
            if _link(stage):
                raise ValueError(f"{stage} 是捷徑，請先移開")
            if stage.exists():
                shutil.rmtree(stage)
            if old.path.is_file():                  # 複製時不讓舊版開始收集。沒有鎖檔就不建立，不在舊資料夾留下東西
                try:
                    free = old.take()
                except OSError:
                    free = True
                if not free:
                    raise ValueError("舊版還在收集，請先關掉舊版，再按一次")
            self._copy(p, stage)
            old.release()
            job["phase"] = "檢查"
            self._verify(p, stage)
            job["phase"] = "放到新資料夾"
            job["notes"] = self._place(p, stage)
            job["state"] = "done"
            log.info("已從 %s 帶入 %d 個檔案", p.root, len(p.files))
            threading.Timer(3, self.wz.again).start()       # 先讓畫面看到結果
        except Stopped:
            job["state"] = "cancelled"
        except ValueError as e:
            job.update(state="failed", error=str(e))
        except OSError as e:
            job.update(state="failed", error=f"沒有完成（{_why(e)}）。舊資料夾沒有改動，可以再試一次")
        except Exception:
            log.exception("帶入舊資料時出錯")
            job.update(state="failed", error="沒有完成，原因寫在主機的訊息裡。舊資料夾沒有改動，可以再試一次")
        finally:
            old.release()
            if got:
                if not _link(stage):
                    shutil.rmtree(stage, ignore_errors=True)
                mine.release()

    def _copy(self, p: Plan, stage: Path) -> None:
        def stamp():
            return [(s.st_size, s.st_mtime_ns) for s in (src.stat() for src, _ in p.files)], [(p.root / "data" / (DB + x)).exists() for x in SIDE]
        was = stamp()
        for src, rel in p.files:
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            with open(src, "rb") as a, open(dst, "xb", opener=lambda f, flags: os.open(f, flags, 0o600)) as b:      # 裡面有密碼，一開始就只有自己能讀
                while part := a.read(BLOCK):
                    self._check()
                    b.write(part)
                    self.job["done"] += len(part)
                b.flush()
                os.fsync(b.fileno())
            s = src.stat()
            os.utime(dst, ns=(s.st_atime_ns, s.st_mtime_ns))
        if stamp() != was:
            raise ValueError("複製時舊資料夾有變動，可能舊版又打開了。請關掉舊版再試一次")

    def _verify(self, p: Plan, stage: Path) -> None:
        self._check()
        for x in OURS:                              # 設定可能用到新版附的範本，要放在一起才讀得懂
            own, to = self.wz.path.parent / x, stage / "sites" / x
            if own.is_file() and not to.exists():
                to.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(own, to)
        self._site(stage / "sites")
        for src, rel in p.files:
            if src.name in (USER_FILE, *NAMES) and rel.startswith("data/") and not readable(stage / rel):
                raise ValueError(f"{src.name} 複製後讀不出來，請再試一次")
        db = stage / "data" / DB
        if not db.is_file():
            return
        c = sqlite3.connect(db)
        try:
            c.set_progress_handler(lambda: self.cancel.is_set(), 100_000)
            have = {n for n, in c.execute("select name from sqlite_master where type='table'")}      # 這一步會把 -wal 接上
            if not {"point", "agg15"} <= have:
                raise ValueError("舊的 site.db 不是這套系統的資料庫")
            if c.execute("pragma quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError
            c.execute("pragma wal_checkpoint(truncate)")
        except sqlite3.DatabaseError:
            self._check()                           # 取消時也會走到這裡
            raise ValueError("舊的歷史資料庫已經損壞，沒有帶入。請改用備份還原，見使用說明") from None
        finally:
            c.close()
        if db.with_name(DB + "-wal").exists():
            raise ValueError("資料庫沒有收成一個檔案，請再試一次")

    def _place(self, p: Plan, stage: Path) -> list[str]:
        """放到正式位置。中途出錯就一個一個放回去。"""
        moved, notes = [], []
        tag = f"before-bring-in-{datetime.now():%Y%m%d-%H%M%S}"

        def move(a: Path, b: Path):
            _put(a, b)
            moved.append((a, b))

        def aside(f: Path):
            if f.exists():
                move(f, f.with_name(f"{f.name}.{tag}"))
                notes.append(f"新資料夾原本有 {f.name}，改名為 {f.name}.{tag} 留著，確認沒問題後可以自己刪除")
        with self.wz.saving:                        # 和設定精靈同一把鎖，不會兩邊一起寫
            self._check()
            if w := self.why_not():
                raise ValueError(w)
            # 上次放到一半斷電，留下的和這次要放的完全相同，就直接用，不必再留一份
            same = {n for n in (DB, USER_FILE, *NAMES, IMAGES) if _equal(self.data / n, stage / "data" / n)}
            try:
                for n in (*(DB + x for x in (*SIDE, "-shm")), USER_FILE, *NAMES, IMAGES):
                    if n not in same:
                        aside(self.data / n)
                sites = [x for x in sorted(stage.glob("sites/**/*")) if x.is_file() and x != stage / "sites" / "site.yaml"]
                for f in sites:
                    to = self.wz.path.parent / f.relative_to(stage / "sites")
                    if not (to.is_file() and to.read_bytes() == f.read_bytes()):
                        aside(to)
                        move(f, to)
                for f in sorted((stage / "data").iterdir()) if (stage / "data").is_dir() else ():
                    if f.name != DRAFTS and f.name not in same:
                        move(f, self.data / f.name)
                for f in sorted((stage / "data" / DRAFTS).glob("*")):
                    if not (self.data / DRAFTS / f.name).exists():
                        move(f, self.data / DRAFTS / f.name)
                move(stage / "sites" / "site.yaml", self.wz.path)       # 有這個檔案才算完成
            except BaseException:
                for a, b in reversed(moved):
                    try:
                        _put(b, a)
                    except OSError:
                        log.exception("沒有放回原位：%s", b)
                raise
        return notes


def install(app, wz, gate, run, data: Path) -> None:
    """帶入後就是舊的帳號和密碼，所以只能在主機本人的瀏覽器操作，有設定碼也不行。"""
    api, br = APIRouter(prefix="/api/bring"), Bring(wz, data)
    app.state.bring = br
    br.sweep()                                      # 已經有設定時也清：做到一半改用設定精靈的，會留下很大的檔案

    def here(request: Request, working: bool = False) -> None:
        if not on_this_computer(request):
            raise HTTPException(403, "只能在執行這套系統的那台電腦上帶入")
        gate(request, "")
        if not working and (w := br.why_not()):
            raise HTTPException(400, w)

    @api.post("/load")
    def load(request: Request):
        """畫面用來決定要不要放入口，不能用也不算錯。"""
        try:
            here(request)
        except HTTPException as e:
            return {"ok": False, "why": e.detail}
        return {"ok": True, "job": br.job}

    @api.post("/list")
    def folders(b: Ask, request: Request):
        here(request)
        return run(br.folders, b.path)

    @api.post("/near")
    def near(request: Request):
        here(request)
        return br.near()

    @api.post("/check")
    def check(b: Ask, request: Request):
        here(request)
        return run(lambda: br.plan(b.path).info)

    @api.post("/start")
    def start(b: Go, request: Request):
        here(request)
        return run(br.start, b.path, b.skip)

    @api.post("/status")
    def status(request: Request):
        here(request, True)
        return br.job

    @api.post("/cancel")
    def cancel(request: Request):
        here(request, True)
        return br.stop()

    app.include_router(api)
