"""從既有系統的資料庫收集：SQL Server、PostgreSQL、MySQL／MariaDB、SQLite。

只執行設定檔裡的 SELECT，並把連線設成唯讀（SQL Server 沒有這種設定，請用只有讀取權限的帳號）。
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .config import Device, Line, secret
from .errors import CommError
from .files import strip_login
from .payload import number
from .sources import SourceWorker

MAX_ROWS = 5000


def connect(line: Line):
    """用到哪一種資料庫才載入哪一種驅動程式。"""
    o, t = line.options, line.timeout_s
    kind, user, pw, db = o["type"], str(o.get("username") or ""), secret(line) or "", str(o["database"])
    if kind == "sqlite":
        path = Path(db).resolve()
        if not path.is_file():
            raise CommError(f"找不到資料庫檔案 {path}", "connect")
        return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=t, isolation_level=None, check_same_thread=False)
    tls = None
    if o.get("tls") and kind != "sqlserver":
        import ssl
        tls = ssl.create_default_context(cafile=o.get("ca_file"))
    if kind == "postgresql":
        import pg8000.dbapi
        c = pg8000.dbapi.connect(user=user, password=pw, host=line.host, port=line.port, database=db, timeout=t, ssl_context=tls)
        setup = ["set default_transaction_read_only = on", f"set statement_timeout = {int(t * 1000)}"]
    elif kind == "mysql":
        import pymysql
        c = pymysql.connect(host=line.host, port=line.port, user=user, password=pw, database=db, connect_timeout=t, read_timeout=t,
                            write_timeout=t, charset="utf8mb4", ssl=tls)
        setup = ["set session transaction read only"]
    else:
        import pytds
        # 用 host\\執行個體 的寫法時，埠號要由 SQL Server Browser 查
        named = "\\" in line.host
        c = pytds.connect(dsn=line.host, port=None if named else line.port, database=db, user=user, password=pw, timeout=t, login_timeout=t,
                          appname="meter-ems", readonly=True, cafile=o.get("ca_file") if o.get("tls") else None, autocommit=True)
        # 不和正在寫入的系統搶鎖
        setup = ["set transaction isolation level read uncommitted", f"set lock_timeout {int(t * 1000)}"]
    if kind == "mysql":
        c.autocommit(True)
    else:
        c.autocommit = True
    cur = c.cursor()
    for s in setup:
        cur.execute(s)
    cur.close()
    return c


class DbClient:
    def __init__(self, line: Line):
        self.line, self.conn = line, None
        secret(line)                                # 環境變數沒設時，啟動就要說
        logging.getLogger("pytds").setLevel(logging.CRITICAL)

    def _open(self):
        if self.conn is None:
            try:
                self.conn = connect(self.line)
            except CommError:
                raise
            except Exception as e:
                raise CommError(f"連不到資料庫（{brief(e)}）", "connect") from None
        return self.conn

    def _query(self, sql: str) -> list[dict]:
        cur = self._open().cursor()
        try:
            cur.execute(sql.rstrip().rstrip(";"))
            names = [str(x[0]).lower() for x in cur.description or ()]
            rows = cur.fetchmany(MAX_ROWS + 1)
            if len(rows) > MAX_ROWS:                # 只拿前面幾筆的話，最新的可能剛好沒拿到
                raise CommError(f"查詢結果超過 {MAX_ROWS:,} 列，請在 query 加上時間條件", "protocol")
            return [dict(zip(names, r)) for r in rows]
        finally:
            cur.close()

    def load(self, sql: str) -> list[dict]:
        try:
            return self._query(sql)
        except CommError:
            raise
        except Exception as e:                      # 各家驅動程式的錯誤分類不一致：重連後能查別的，就是這句查詢的問題
            why = brief(e)
            self.close()
            try:
                self._query("select 1 as ok")
            except CommError:
                raise
            except Exception as again:              # 重連後又斷：是連線的問題
                self.close()
                raise CommError(f"資料庫連線不穩（{brief(again)}）", "connect") from None
            raise CommError(f"查詢失敗（{why}）", "exception", 0) from None

    def close(self) -> None:
        c, self.conn = self.conn, None
        try:
            if c:
                c.close()
        except Exception:
            pass


def brief(e: Exception) -> str:
    a = e.args[0] if e.args else e
    if isinstance(a, dict):                         # pg8000 的錯誤是一個字典
        a = a.get("M", a)
    elif len(e.args) > 1 and isinstance(e.args[1], str):
        a = e.args[1]
    return " ".join(str(a).split())[:200] or type(e).__name__


def parse_time(v, offset_h: float) -> float:
    if isinstance(v, (int, float, Decimal)):        # Unix 時間，秒或毫秒
        return float(v) / 1000 if v > 1e11 else float(v)
    if isinstance(v, str):
        v = datetime.fromisoformat(v.strip().replace("/", "-"))
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone(timedelta(hours=offset_h)))
    return v.timestamp()


class DatabaseWorker(SourceWorker):
    nothing = "查詢結果裡找不到設定的點位，請核對 column 和 where"

    def __init__(self, line: Line, devices: list[Device], sink, client=None, **kw):
        super().__init__(line, devices, sink, client, **kw)
        o = line.options
        self.max_age = float(o.get("max_age_s", max(900, 3 * line.interval_s)))
        self.offset = 0.0 if o.get("time_utc") else o.get("utc_offset_h", 8.0)

    @staticmethod
    def make_client(line: Line):
        return DbClient(line)

    @property
    def address(self) -> str:
        o = self.line.options
        return Path(str(o["database"])).name if o["type"] == "sqlite" else f"{strip_login(self.line.host)}／{o['database']}"

    def _load(self, device: Device, src: str) -> list[dict]:
        """有 time_column 時只留夠新的列：對方的收集停了，最後一筆會一直留在表裡，不能當成現在的值。"""
        rows = super()._load(device, src)
        if not rows:
            raise CommError("查詢沒有結果", "protocol")
        col = device.time_column
        if not col:
            return rows
        if col not in rows[0]:
            raise CommError(f"查詢結果沒有 {col} 欄位", "protocol")
        now, fresh, newest = self.clock(), [], None
        for r in rows:
            try:
                t = parse_time(r[col], self.offset)
            except (ValueError, TypeError, AttributeError, OverflowError):
                continue
            newest = t if newest is None else max(newest, t)
            if abs(now - t) <= self.max_age:
                fresh.append(r)
        if fresh:
            return fresh
        if newest is None:
            raise CommError(f"{col} 看不懂，要是日期時間", "protocol")
        when = datetime.fromtimestamp(newest, timezone(timedelta(hours=self.line.options.get("utc_offset_h", 8.0))))
        raise CommError(f"最新一筆是 {when:%Y-%m-%d %H:%M}，" + ("比現在晚，請核對時區（time_utc）" if newest > now else "太舊，沒有採用"), "protocol")

    def extract(self, _device, r, rows):
        for row in rows:
            if all(text(row[k]) == v for k, v in r.where):
                return (r.query, r.column, r.where), number(row[r.column])
        raise KeyError(r.where)


def text(v) -> str:
    return str(v).strip()                           # char(20) 之類的欄位後面會補空白
