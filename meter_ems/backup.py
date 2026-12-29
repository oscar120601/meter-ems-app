"""每天自動備份資料庫和設定，以及還原。收集不中斷。

每份備份是一個資料夾（20261225），裡面有資料庫、案場設定、自訂範本和 API 金鑰。
15 分鐘彙總全部備份；更細的原始讀值很大，預設不備份。
5 分鐘的趨勢記錄另外存成 trend.db，只在最新一份備份裡留著，不然 7 份備份會佔 7 倍空間。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .files import Lock, only_me, running
from .notify import _check
from .store import SCHEMA
from .templates import ConfigError

log = logging.getLogger("meter_ems")
NAME = re.compile(r"\d{8}")
FILES = ("cert", "key", "ca_file")
TREND = "trend.db"
SPARE = 500_000_000                 # 備份後至少要留給收集用的空間


@dataclass
class BackupConfig:
    enabled: bool = True
    folder: str = ""                # 空白就放在資料庫旁邊的 backups
    keep: int = 7
    hour: int = 3
    raw: bool = False


def parse(d) -> BackupConfig:
    if d is None:
        return BackupConfig()
    if d is False:
        return BackupConfig(enabled=False)
    _check(d, {"dir", "keep", "hour", "raw"}, "backup")
    c = BackupConfig(True, str(d.get("dir") or ""), int(d.get("keep", 7)), int(d.get("hour", 3)), bool(d.get("raw", False)))
    if c.keep < 1 or not 0 <= c.hour <= 23:
        raise ConfigError("backup：keep 至少 1 份，hour 要在 0 到 23 之間")
    return c


class Backup:
    def __init__(self, site, db_path, site_file=None, clock=time.time):
        self.cfg: BackupConfig = site.backup or BackupConfig()
        self.site, self.db, self.site_file, self.clock = site, Path(db_path), Path(site_file) if site_file else None, clock
        f = Path(self.cfg.folder) if self.cfg.folder else self.db.parent / "backups"
        self.folder = f if f.is_absolute() else self.db.parent / f
        self.tz = timezone(timedelta(hours=site.utc_offset_h))
        self.error, self.next, self.running = "", 0.0, False
        self.started = clock()
        self.stop_flag = threading.Event()
        self.thread: threading.Thread | None = None

    def list(self) -> list[dict]:
        out = []
        try:
            for p in self.folder.iterdir():
                f = p / self.db.name
                if NAME.fullmatch(p.name) and f.is_file():
                    five = p / TREND
                    out.append({"name": p.name, "time": f.stat().st_mtime, "bytes": f.stat().st_size + (five.stat().st_size if five.is_file() else 0), "trend": five.is_file()})
        except OSError:
            pass
        return sorted(out, key=lambda x: x["name"], reverse=True)

    def run(self) -> Path:
        """做一份備份。先寫到 .partial，檢查過才改成正式名稱，再刪掉過期的。"""
        lock = Lock(f"{self.db}.backup")            # 自動備份和手動備份同時跑，會互相刪掉做到一半的；鎖放在本機，有些 NAS 不支援
        if not lock.take():
            raise ValueError("另一份備份正在進行，請稍後再試")
        try:
            return self._run()
        finally:
            lock.release()

    def _run(self) -> Path:
        name = f"{datetime.fromtimestamp(self.clock(), self.tz):%Y%m%d}"
        tmp, out = self.folder / f"{name}.partial", self.folder / name
        last = self.folder / f"{name}.old.partial"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            for old in self.folder.glob("*.old.partial"):   # 上次剛好在換新的那一刻斷電：舊的那份還是好的，放回去
                if NAME.fullmatch(old.name[:8]) and not (self.folder / old.name[:8]).exists():
                    os.replace(old, self.folder / old.name[:8])
            for old in self.folder.glob("*.partial"):       # 上次做到一半留下的
                if NAME.fullmatch(old.name[:8]):
                    shutil.rmtree(old)
            tmp.mkdir()
            self._copy_db(tmp / self.db.name)
            five = self._copy_trend(tmp / TREND)
            for f in (self.site_file, self.db.parent / "api_keys.json", self.db.parent / "users.json", self.db.parent / "dashboards.json", self.db.parent / "weather.json"):
                if f and f.is_file():
                    shutil.copy2(f, tmp)
            if self.site_file and (t := self.site_file.parent / "templates").is_dir():
                shutil.copytree(t, tmp / "templates")
            if (i := self.db.parent / "images").is_dir():
                shutil.copytree(i, tmp / "images", ignore=shutil.ignore_patterns("*.tmp", "*.new"))
            for ln in self.site.lines:              # 連線用的憑證，依線路分開放，檔名相同也不會蓋掉
                for f in (Path(str(ln.options[k])) for k in FILES if ln.options.get(k)):
                    if f.is_file():
                        to = tmp / "certs" / re.sub(r"[^\w-]", "_", ln.id)
                        to.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, to)
            if out.exists():                        # 今天已經備份過：新的放好之後才刪舊的
                os.replace(out, last)
            try:
                os.replace(tmp, out)
            except OSError:
                if last.exists():
                    os.replace(last, out)
                raise
            shutil.rmtree(last, ignore_errors=True)
        except (OSError, sqlite3.Error, ValueError) as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise ValueError(f"備份到 {self.folder} 失敗：{e}") from None
        for old in self.list()[self.cfg.keep:]:
            shutil.rmtree(self.folder / old["name"], ignore_errors=True)
        if five:                                    # 新的已經放好，舊的 5 分鐘記錄才刪
            for old in self.list():
                if old["name"] != name:
                    (self.folder / old["name"] / TREND).unlink(missing_ok=True)
        return out

    def _copy_trend(self, dst: Path) -> bool:
        """5 分鐘的趨勢記錄。沒有就不產生檔案。"""
        src = sqlite3.connect(self.db, timeout=30)
        try:
            if not has_five(src):
                return False
            sqlite3.connect(dst).close()
            only_me(dst)
            src.execute("attach database ? as b", (str(dst),))
            src.execute("pragma b.synchronous=normal")
            src.execute("begin")
            src.execute("create table b.point(id integer primary key, pid text unique not null)")
            src.execute("create table b.trend(p integer, g integer, ts integer, avg real, lo real, hi real, last real, n integer, primary key(p, g, ts)) without rowid")
            src.execute("insert into b.point select id, pid from main.point")
            n = src.execute("insert into b.trend select * from main.trend where g=300").rowcount
            src.execute("commit")
            if src.execute("pragma b.quick_check").fetchone()[0] != "ok" or src.execute("select count(*) from b.trend").fetchone()[0] != n:
                raise ValueError("5 分鐘記錄的備份檢查沒通過")
            src.execute("detach database b")
            return True
        finally:
            src.close()

    def _copy_db(self, dst: Path) -> None:
        src = sqlite3.connect(self.db, timeout=30)
        try:
            page = src.execute("pragma page_size").fetchone()[0]
            size = page * src.execute("pragma page_count").fetchone()[0]
            if not self.cfg.raw:                    # 用上一份的大小估計，第一次用整個資料庫估
                prev = self.list()
                size = min(size, prev[0]["bytes"] * 1.2) if prev and (prev[0]["trend"] or not has_five(src)) else size
            size += sum(f.stat().st_size for f in (self.db.parent / "images").glob("*")) if (self.db.parent / "images").is_dir() else 0
            free = shutil.disk_usage(dst.parent).free
            if free < size + SPARE:
                raise ValueError(f"空間不夠，約需 {(size + SPARE) / 1e9:.1f} GB，只剩 {free / 1e9:.1f} GB")
            new = sqlite3.connect(dst)
            only_me(dst)
            try:
                new.executescript(SCHEMA)
            finally:
                new.close()
            src.execute("attach database ? as b", (str(dst),))
            src.execute("pragma b.synchronous=normal")
            src.execute("begin")                    # 整份來自同一個時間點
            tables = [t for (t,) in src.execute("select name from main.sqlite_master where type='table' and name not like 'sqlite_%'")]
            have = {t for (t,) in src.execute("select name from b.sqlite_master where type='table'")}
            count = {}
            for t in tables:
                if t not in have:
                    sql = src.execute("select sql from main.sqlite_master where name=?", (t,)).fetchone()[0]
                    src.execute(re.sub(r"(?i)^create table\s+", "create table b.", sql, count=1))
                # 還沒彙總的最後幾分鐘一定要帶，否則還原後會少一段
                where = " where g<>300" if t == "trend" else "" if t != "sample" or self.cfg.raw else " where ts>=coalesce((select cast(v as integer) from main.meta where k='rolled_to'), 0)"
                src.execute(f"insert into b.{t} select * from main.{t}{where}")
                count[t] = src.execute("select changes()").fetchone()[0]
            src.execute("commit")
            src.execute("detach database b")
        finally:
            src.close()
        chk = sqlite3.connect(dst)
        try:
            if chk.execute("pragma quick_check").fetchone()[0] != "ok" or any(chk.execute(f"select count(*) from {t}").fetchone()[0] != n for t, n in count.items()):
                raise ValueError("備份檔檢查沒通過")
        finally:
            chk.close()

    # ---------------------------------------------------------------- 排程
    def due(self, now: float) -> bool:
        """過了備份時間而今天還沒備份。半夜沒開機的電腦，開機 5 分鐘後補做。"""
        if not self.cfg.enabled or self.site.demo or now < self.next and self.next - now <= 3600 or now - self.started < 300:
            return False
        d = datetime.fromtimestamp(now, self.tz)
        return d.hour >= self.cfg.hour and not (self.folder / f"{d:%Y%m%d}" / self.db.name).is_file()

    def step(self) -> None:
        now = self.clock()
        if not self.due(now):
            return
        self.running = True
        try:
            t = time.time()
            p = self.run()
            self.error = ""
            log.info("已備份到 %s（%.0f 秒）", p, time.time() - t)
        except ValueError as e:
            self.error, self.next = str(e), now + 3600
            log.error("%s，一小時後再試", e)
        finally:
            self.running = False

    def _loop(self):
        while not self.stop_flag.wait(30):
            try:
                self.step()
            except Exception:
                log.exception("備份出錯，稍後再試")

    def start(self):
        self.thread = threading.Thread(target=self._loop, daemon=True, name="backup")
        self.thread.start()

    def stop(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(timeout=10)

    def status(self) -> dict:
        same = None
        try:
            same = os.stat(self.db.parent).st_dev == os.stat(self.folder if self.folder.exists() else self.folder.parent).st_dev
        except OSError:
            pass
        return {"enabled": self.cfg.enabled and not self.site.demo, "folder": str(self.folder), "hour": self.cfg.hour, "keep": self.cfg.keep, "raw": self.cfg.raw,
                "error": self.error, "running": self.running, "same_disk": same, "files": self.list()}


def has_five(c) -> bool:
    return c.execute("select 1 from sqlite_master where name='trend'").fetchone() is not None and any(
        c.execute("select 1 from trend where p=? and g=300 limit 1", (p,)).fetchone() for p, in c.execute("select id from point").fetchall())


def _merge_trend(src: Path, db: Path) -> str:
    """把 5 分鐘記錄放回還原好的資料庫。這一份沒有就用最新一份的，只取到這份備份的時間為止。回傳要告訴使用者的話。"""
    mine = src / TREND
    others = sorted((x for x in src.resolve().parent.glob(f"*/{TREND}") if NAME.fullmatch(x.parent.name)), reverse=True)
    f = mine if mine.is_file() else others[0] if others else None
    if f is None:
        return ""
    c = sqlite3.connect(db, isolation_level=None)
    try:
        c.executescript(SCHEMA)
        c.execute("attach database ? as b", (str(f),))
        if c.execute("pragma b.quick_check").fetchone()[0] != "ok":
            return "5 分鐘的趨勢記錄檔已經損壞，沒有還原；15 分鐘的資料不受影響"
        done = c.execute("select cast(v as integer) from main.meta where k='rolled_to'").fetchone()
        c.execute("begin")
        c.execute("""insert or ignore into main.trend select m.id, t.g, t.ts, t.avg, t.lo, t.hi, t.last, t.n
                     from b.point o join main.point m on m.pid=o.pid join b.trend t on t.p=o.id and t.g=300 where t.ts<?""", (done[0] if done else 0,))
        c.execute("commit")
        return "" if f == mine else f"5 分鐘的趨勢記錄取自 {f.parent.name} 那份備份，因為只有最新一份會留著；那之間修正過的數值，兩邊可能不同"
    except sqlite3.DatabaseError:
        return "5 分鐘的趨勢記錄檔讀不出來，沒有還原；15 分鐘的資料不受影響"
    finally:
        c.close()


def readable(p: Path) -> bool:
    """和程式啟動時用同一套檢查：內容要真的能用，不是格式對就好。"""
    from .accounts import Accounts
    from .api import Keys
    from .boards import Board
    try:
        if p.name == "users.json":
            Accounts(p.parent).load()
        elif p.name == "api_keys.json":
            Keys(p.parent).load()
        elif p.name == "weather.json":
            json.loads(p.read_text(encoding="utf-8"))["obs"].items()
        else:
            [Board(**b) for b in json.loads(p.read_text(encoding="utf-8"))["boards"]]
        return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def restore(src: Path, data: Path, name: str) -> list[str]:
    """把備份放回去。原本的資料庫改名留著，不刪除。"""
    f = src / name
    if not f.is_file():
        raise ConfigError(f"{src} 裡沒有 {name}，請指定備份的日期資料夾，例如 data/backups/20261225")
    c = sqlite3.connect(f"{f.resolve().as_uri()}?mode=ro", uri=True)
    try:
        if c.execute("pragma quick_check").fetchone()[0] != "ok":
            raise ConfigError("這份備份檔已經損壞，請改用別天的")
        last = c.execute("select max(ts) from agg15").fetchone()[0]
    except sqlite3.DatabaseError:
        raise ConfigError("這份備份檔已經損壞，請改用別天的") from None
    finally:
        c.close()
    db = data / name
    wal = db.with_name(name + "-wal")
    if running(db):
        raise ConfigError("這套系統還在執行，請先關掉程式再還原")
    if wal.exists() and time.time() - wal.stat().st_mtime < 120:
        raise ConfigError("這套系統好像還在執行，請先關掉程式，等兩分鐘再還原")
    data.mkdir(parents=True, exist_ok=True)
    tmp = data / f"{name}.restoring"
    shutil.copy2(f, tmp)
    notes = [x for x in (_merge_trend(src, tmp),) if x]
    tag = f"before-restore-{datetime.now():%Y%m%d-%H%M%S}"
    had = db.exists()
    for x in ("", "-wal", "-shm"):                  # 主檔不見了也要移走：留著舊的 -wal，會把舊資料寫進還原好的資料庫
        old = db.with_name(name + x)
        if old.exists():
            os.replace(old, db.with_name(f"{name}.{tag}{x}"))
    if had:
        notes.append(f"原本的資料庫改名為 {name}.{tag}，確認沒問題後可以自己刪除")
    os.replace(tmp, db)
    for x in ("api_keys.json", "users.json", "dashboards.json", "weather.json"):
        f, now = src / x, data / x
        if not f.is_file():
            continue
        if now.exists() and readable(now):
            if now.read_bytes() != f.read_bytes():
                notes.append(f"{x} 目前的檔案是好的，沒有覆蓋；要用備份的版本請自己複製")
            continue
        if now.exists():
            os.replace(now, data / f"{x}.{tag}")
            notes.append(f"{x} 已經損壞，改用備份的版本，原本的改名為 {x}.{tag}")
        shutil.copy2(f, now)
    if (src / "images").is_dir():
        shutil.copytree(src / "images", data / "images", dirs_exist_ok=True)
    return [f"已還原到 {db}，資料到 {datetime.fromtimestamp(last + 900):%Y-%m-%d %H:%M}（這台電腦的時間）" if last else f"已還原到 {db}", *notes,
            "案場設定不會自動覆蓋；需要時請自己從備份資料夾複製 site.yaml 和 templates" + ("，連線憑證在 certs" if (src / "certs").is_dir() else "")]
