"""歷史資料庫（SQLite）。

sample：每次讀到的值，保留 raw_days 天。
agg15 ：每 15 分鐘的平均、最低、最高與最後一筆。需量、電費、月報都用它。電能用「最後一筆」算增量。
trend ：趨勢記錄選 5、30、60 分鐘時多存的一份，內容和 agg15 相同，g 是一筆幾秒。選 15 分鐘就是 agg15，不另外存。
agg15 和 trend 的每一種間隔，每個點位最多各留 trend_max 筆，滿了才刪最舊的。
查詢時：5 分鐘的用在原始值過期之後；30、60 分鐘的用在 agg15 已經刪掉的更早期間。
"""
from __future__ import annotations

import json
import logging
import queue
import sqlite3
import threading
import time
from bisect import bisect_right
from pathlib import Path

from .files import only_me

log = logging.getLogger("meter_ems")
B15 = 900
B5 = 300
TREND_MAX = 3 * 365 * 288            # 每 5 分鐘一筆存 3 年；同樣的筆數，15 分鐘是 9 年、30 分鐘 18 年、1 小時 36 年
FILL_S = 1.5                         # 補算舊資料時，每次最多佔用幾秒
MAX_PENDING = 500_000               # 寫不進資料庫時，記憶體裡最多先留幾筆
RETRY_S, REPEAT_S = 30, 600         # 寫入失敗最多隔多久再試、多久記一次
SCHEMA = """
create table if not exists point(id integer primary key, pid text unique not null);
create table if not exists sample(p integer, ts integer, v real, primary key(p, ts)) without rowid;
create table if not exists agg15(p integer, ts integer, avg real, lo real, hi real, last real, n integer,
                                 primary key(p, ts)) without rowid;
create table if not exists trend(p integer, g integer, ts integer, avg real, lo real, hi real, last real, n integer, primary key(p, g, ts)) without rowid;
create table if not exists meter_event(id integer primary key, pid text not null, ts integer not null, kind text not null,
                                       old real, new real, note text not null default '', who text not null default '', made integer not null);
create table if not exists fix_batch(id integer primary key, pid text not null, t0 integer not null, t1 integer not null, how text not null, value real,
                                     count integer not null, lo real, hi real, note text not null, who text not null, made integer not null, undone integer, undone_by text);
create table if not exists fix(batch integer not null, p integer not null, ts integer not null, grain integer not null, old, new real);
create index if not exists fix_p on fix(p, ts);
create index if not exists fix_b on fix(batch);
create table if not exists config_rev(id integer primary key, made integer not null, who text not null, why text not null, files text not null, changes text not null);
create table if not exists virtual(id text primary key, name text not null, spec text not null, note text not null default '', who text not null default '', made integer not null);
create table if not exists event(id integer primary key, t0 integer not null, t1 integer, kind text not null, title text not null, note text not null default '',
                                 key text not null default '', who text not null default '', made integer not null);
create index if not exists event_t on event(t0);
create table if not exists report_note(month text primary key, note text not null, who text not null default '', made integer not null);
create table if not exists report_mail(id integer primary key, month text not null, made integer not null, who text not null, recipients text not null, note text not null default '');
create table if not exists uptime(t0 integer primary key, t1 integer not null, clean integer not null default 0);
create table if not exists meta(k text primary key, v text);
create index if not exists agg15_ts on agg15(ts);
create index if not exists sample_ts on sample(ts);
"""


class _Lock:
    """寫入用的鎖。中途出錯時把寫到一半的內容退回，不會混進下一次的寫入。"""

    def __init__(self, store):
        self.store, self.lock, self.depth = store, threading.RLock(), 0

    def __enter__(self):
        self.lock.acquire()
        self.depth += 1

    def __exit__(self, kind, *_):
        self.depth -= 1
        try:
            if kind and not self.depth and self.store.db.in_transaction:
                self.store.db.rollback()
        finally:
            self.lock.release()


class Store:
    def __init__(self, path: str | Path, raw_days: int = 90, trend_min: int = 15, trend_max: int = TREND_MAX):
        self.path, self.raw_days, self.grain, self.trend_max = str(path), raw_days, trend_min * 60, trend_max
        self._pruned = float("-inf")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock, self.born = _Lock(self), time.monotonic()
        self.db = self._open()
        only_me(path)                         # 設定紀錄裡有整份設定檔，包含密碼；-wal 和 -shm 會跟著主檔的權限
        self.db.executescript(SCHEMA)
        self.db.commit()
        self.ids = {pid: i for i, pid in self.db.execute("select id, pid from point")}
        self.latest: dict[str, tuple[float, float]] = {}
        self.virtual: dict = {}               # {點位: 公式}，查詢時由來源算出來
        self.q: queue.Queue = queue.Queue()
        self.pending: list[tuple] = []        # 已取出但還沒寫成功的資料
        self.beat = time.monotonic()          # 寫入執行緒最後一次成功的時間，用來判斷有沒有卡住或寫不進去
        self.stop_flag = threading.Event()
        self.thread: threading.Thread | None = None

    def _open(self):
        c = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        c.execute("pragma journal_mode=wal")
        c.execute("pragma synchronous=normal")
        c.execute("pragma journal_size_limit=67108864")          # 長時間查詢撐大的 -wal，之後縮回 64 MB 以內
        return c

    def reader(self):
        """查詢各用自己的連線，不會擋到寫入。"""
        c = sqlite3.connect(self.path, timeout=30)
        c.execute("pragma query_only=1")
        return c

    def register(self, pids) -> None:
        with self.lock:
            self.db.executemany("insert or ignore into point(pid) values(?)", [(p,) for p in pids])
            self.db.commit()
            self.ids = {pid: i for i, pid in self.db.execute("select id, pid from point")}

    # ---------- 寫入 ----------
    def wrapped(self, pid: str, ts: int, old: float, new: float) -> None:
        """計數器計滿重新起算：和換表用同一種登記，度數才接得起來。"""
        with self.lock:
            if not self.db.execute("select 1 from meter_event where pid=? and ts/900=?", (pid, ts // B15)).fetchone():
                self.db.execute("insert into meter_event(pid, ts, kind, old, new, note, who, made) values(?,?,'wrap',?,?,'32 位元計數器，程式自動接上','',?)", (pid, ts, old, new, ts))
                self.db.commit()

    def sink(self, ts: float, values: list[tuple[str, float]]) -> None:
        for pid, v in values:
            self.latest[pid] = (ts, v)
        self.q.put((int(ts), values))

    def flush(self) -> int:
        rows = self.pending
        while True:
            try:
                ts, vals = self.q.get_nowait()
            except queue.Empty:
                break
            rows += [(self.ids[p], ts, v) for p, v in vals if p in self.ids]
        if len(rows) > MAX_PENDING:           # 一直寫不進去：丟掉最舊的，不能把記憶體吃光
            log.error("資料庫寫不進去，放棄最舊的 %d 筆", len(rows) - MAX_PENDING)
            del rows[:-MAX_PENDING]
        if rows:
            self.insert(rows)             # 寫入失敗會留在 pending，下次再寫
            self.pending = []
        return len(rows)

    def insert(self, rows) -> None:
        with self.lock:
            try:
                self.db.executemany("insert or replace into sample values(?,?,?)", rows)
                self.db.commit()
            except sqlite3.Error:
                self.db.rollback()
                raise

    def rollup(self, t0: int, t1: int) -> None:
        """重算 [t0, t1) 之間的 15 分鐘彙總（t0、t1 會對齊到整刻）。"""
        t0, t1 = t0 // B15 * B15, t1 // B15 * B15
        if t1 <= t0:
            return
        with self.lock:
            self.db.execute("""
                insert or replace into agg15
                select g.p, g.b, g.a, g.lo, g.hi, s.v, g.n from
                  (select p, ts/900*900 b, avg(v) a, min(v) lo, max(v) hi, max(ts) m, count(*) n
                     from sample where ts>=? and ts<? group by p, ts/900) g
                  join sample s on s.p=g.p and s.ts=g.m""", (t0, t1))
            if self.grain == B5:
                self._trend5("ts>=? and ts<?", (t0, t1))
            elif self.grain > B15:                  # 還沒滿的一格先算一半，下次彙總會重算
                self._coarse("ts>=? and ts<?", (t0 // self.grain * self.grain, -(-t1 // self.grain) * self.grain))
            self.db.commit()

    def _trend5(self, where: str, args) -> None:
        self.db.execute(f"""insert or replace into trend
            select g.p, {B5}, g.b, g.a, g.lo, g.hi, s.v, g.n from
              (select p, ts/{B5}*{B5} b, avg(v) a, min(v) lo, max(v) hi, max(ts) m, count(*) n from sample where {where} group by p, ts/{B5}) g
              join sample s on s.p=g.p and s.ts=g.m""", args)

    def _coarse(self, where: str, args, g: int = 0) -> None:
        g = g or self.grain
        # SQLite 保證：和 max() 一起選的欄位（last），取自最大值那一列
        self.db.execute(f"""insert or replace into trend select p, {g}, b, a, lo, hi, last, n from
            (select p, ts/{g}*{g} b, sum(avg*n)/sum(n) a, min(lo) lo, max(hi) hi, max(ts), last, sum(n) n from agg15 where {where} group by p, ts/{g})""", args)

    def retrend(self, p: int, cells, raw: bool) -> None:
        """這些 15 分鐘格的數值改過之後，重算趨勢記錄。raw：原始值還在，5 分鐘的可以重算。"""
        done = self._mark() or 0
        cells = {t for t in cells if t < done}      # 還沒彙總的，彙總時自然會用新的數值
        for t in sorted(cells):
            if raw:
                had = self.db.execute("delete from trend where p=? and g=? and ts>=? and ts<?", (p, B5, t, t + B15)).rowcount
                if had or self.grain == B5:
                    self._trend5("p=? and ts>=? and ts<?", (p, t, t + B15))
        for g in (1800, 3600):
            for b in sorted({t // g * g for t in cells}):
                had = self.db.execute("delete from trend where p=? and g=? and ts=?", (p, g, b)).rowcount
                if had or self.grain == g:
                    self._coarse("p=? and ts>=? and ts<?", (p, b, b + g), g)

    def _mark(self) -> int | None:
        return self._meta("rolled_to")

    def _meta(self, k: str, v: int | None = None) -> int | None:
        if v is not None:
            self.db.execute("insert or replace into meta values(?, ?)", (k, str(int(v))))
            return v
        r = self.db.execute("select v from meta where k=?", (k,)).fetchone()
        return int(r[0]) if r else None

    def maintain(self, now: float | None = None) -> None:
        now = int(now or time.time())
        end = (now - 5) // B15 * B15          # 晚 5 秒結算，等最後幾筆寫進來
        with self.lock:
            start = self._mark()
            if start is None:
                r = self.db.execute("select min(ts) from sample").fetchone()[0]
                if r is None:
                    return
                start = r // B15 * B15
            if end < start:                     # 主機時鐘曾經超前又調回來：退回重算，否則這段會看不到
                self.db.execute("insert or replace into meta values('rolled_to', ?)", (str(end),))
                self.db.commit()
            if end > start:
                self.rollup(start, end)
                self._originals(start, end)
                self.db.execute("insert or replace into meta values('rolled_to', ?)", (str(end),))
                # 只刪已經彙總過的舊資料
                old = min(end, now - self.raw_days * 86400)
                first = self.db.execute("select min(ts) from sample").fetchone()[0]
                if first is not None and (old - first <= 2 * 86400 or self.settled()):
                    self.db.execute("delete from sample where ts<?", (old,))
                self.db.commit()
            self._keep(start, end)
        if time.monotonic() - self._pruned > 86400:
            self._pruned = time.monotonic()
            self.prune()

    def _keep(self, start: int, end: int) -> None:
        """改了間隔、第一次升級，或中途用舊版程式收集過：把還有的資料補進趨勢記錄。每次只做一兩秒，不擋住收集。"""
        if self.grain == B15:
            if self._meta("trend_g") not in (None, B15):
                self._meta("trend_g", B15)
                self.db.commit()
            return
        if self._meta("trend_g") != self.grain or (self._meta("trend_to") or 0) < min(start, end):
            self._meta("trend_g", self.grain)
            self._meta("trend_fill", 0)
        if self._meta("trend_to") != end:
            self._meta("trend_to", end)
            self.db.commit()
        stop, done = time.monotonic() + FILL_S, self._meta("trend_fill")
        for (p,) in self.db.execute("select id from point where id>? order by id", (done,)).fetchall() if done >= 0 else ():
            if time.monotonic() > stop:
                return
            self._fill(p, end)
            self._meta("trend_fill", p)
            self.db.commit()
        if done >= 0:
            self._meta("trend_fill", -1)            # 補完了；之後新增的點位沒有更早的資料，不必補
            self.db.commit()

    def _fill(self, p: int, end: int) -> None:
        if self.grain > B15:
            r = self.db.execute("select min(ts) from agg15 where p=?", (p,)).fetchone()[0]
            if r is not None:                       # 換過 30 和 60 分鐘：重疊的那段只留新的，否則會重複計算
                self.db.execute("delete from trend where p=? and g in (1800, 3600) and g<>? and ts>=?", (p, self.grain, r // 3600 * 3600))
                self._coarse("p=? and ts<?", (p, end))
            return
        r = self.db.execute("select min(ts) from sample where p=?", (p,)).fetchone()[0]
        if r is not None and r < end:
            c = r // B15 * B15                      # 最早的一格可能已經過期一半，那就從下一格開始
            n = self.db.execute("select n from agg15 where p=? and ts=?", (p, c)).fetchone()
            whole = n and n[0] == self.db.execute("select count(*) from sample where p=? and ts>=? and ts<?", (p, c, c + B15)).fetchone()[0]
            self._trend5("p=? and ts>=? and ts<?", (p, c if whole else c + B15, end))

    def prune(self) -> None:
        """每個點位每種間隔最多留 trend_max 筆。用筆數不用時間算：主機時鐘跳到未來也不會誤刪。"""
        with self.lock:
            if self.grain > B15 and self._meta("trend_fill") != -1:
                return                              # 較長間隔的還沒補完，不能先刪 15 分鐘的
            ids = [i for i, in self.db.execute("select id from point").fetchall()]
        for p in ids:
            with self.lock:
                for table, cond in (("agg15", ""), *(("trend", f" and g={g}") for g in (B5, 1800, 3600))):
                    a, b = (self.db.execute(f"select {f}(ts) from {table} where p=?{cond}", (p,)).fetchone()[0] for f in ("min", "max"))
                    if a is None or (b - a) // (int(cond[7:]) if cond else B15) < self.trend_max:
                        continue
                    r = self.db.execute(f"select ts from {table} where p=?{cond} order by ts desc limit 1 offset ?", (p, self.trend_max - 1)).fetchone()
                    if r:                           # 對齊整點，30、60 分鐘的才接得起來
                        self.db.execute(f"delete from {table} where p=?{cond} and ts<?", (p, r[0] // 3600 * 3600))
                self.db.commit()

    def settled(self) -> bool:
        """程式連續執行超過一天。剛開機時主機時鐘可能還沒校正，這時候不大量刪除舊資料。"""
        return time.monotonic() - self.born > 86400

    def _originals(self, t0: int, t1: int) -> None:
        """彙總之前就修正過的格：把修正前的彙總存下來，原始值過期之後才還原得回去。"""
        cells: dict[tuple[int, int], dict[int, dict[int, float]]] = {}
        for b, p, t, old in self.db.execute("""select f.batch, f.p, f.ts, f.old from fix f join fix_batch x on x.id=f.batch and x.undone is null
                                               where f.grain=0 and f.ts>=? and f.ts<? order by f.batch desc""", (t0, t1)):
            cells.setdefault((p, t // B15 * B15), {}).setdefault(b, {})[t] = old
        for (p, c), batches in cells.items():
            now = dict(self.db.execute("select ts, v from sample where p=? and ts>=? and ts<?", (p, c, c + B15)))
            for b, old in batches.items():              # 從最晚的修正往回推，得到每一批修正之前的樣子
                now |= old
                if not self.db.execute("select 1 from fix where batch=? and p=? and ts=? and grain=?", (b, p, c, -B15)).fetchone():
                    v = list(now.values())
                    self.db.execute("insert into fix(batch, p, ts, grain, old, new) values(?,?,?,?,?,null)", (b, p, c, -B15, json.dumps([sum(v) / len(v), min(v), max(v), now[max(now)], len(v)])))
                    if self.grain == B5:
                        self.db.executemany("insert into fix(batch, p, ts, grain, old, new) values(?,?,?,?,?,null)", [(b, p, t, -B5, x) for t, x in self._fives(now)])

    @staticmethod
    def _fives(now: dict[int, float]) -> list[tuple[int, str]]:
        """原始值 → 每 5 分鐘的 [(時間, 平均最低最高最後筆數的 JSON)]"""
        cells: dict[int, dict[int, float]] = {}
        for t, v in now.items():
            cells.setdefault(t // B5 * B5, {})[t] = v
        return [(t, json.dumps([sum(x.values()) / len(x), min(x.values()), max(x.values()), x[max(x)], len(x)])) for t, x in cells.items()]

    def _loop(self):
        last, wait, told = 0.0, 1.0, float("-inf")
        while not self.stop_flag.wait(wait):
            try:
                self.flush()
                if time.time() - last > 60:
                    last = time.time()
                    self.maintain()
                self.beat, wait = time.monotonic(), 1.0
            except Exception as e:                  # 任何錯誤都不能讓寫入停掉
                wait = min(RETRY_S, wait * 2)
                if time.monotonic() - told > REPEAT_S:
                    told = time.monotonic()
                    log.error("寫入資料庫失敗（%s），會一直重試", e, exc_info=not isinstance(e, sqlite3.Error))

    def start(self):
        self.thread = threading.Thread(target=self._loop, daemon=True, name="store")
        self.thread.start()

    def close(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(timeout=10)
        try:
            self.flush()
        except Exception as e:
            log.error("關閉前還有 %d 筆寫不進資料庫（%s）", len(self.pending), e)
        finally:
            with self.lock:
                self.db.close()

    # ---------- 查詢 ----------
    @staticmethod
    def _rolled(c) -> tuple[int, int]:
        """(彙總做到哪裡, 彙總看到哪裡為止)。主機時鐘調回來時會留下未來的彙總，不能和原始值重複計算。"""
        r = c.execute("select v from meta where k='rolled_to'").fetchone()
        return (int(r[0]), int(r[0])) if r else (0, 1 << 60)

    @staticmethod
    def _cuts(c, ids, t0: int, t1: int, end15: int) -> dict[int, int]:
        """原始值過期的期間有 5 分鐘記錄時：{點位: 從什麼時候起看原始值}，更早的看 5 分鐘記錄。整段都有原始值就回傳空的。"""
        out, use = {}, False
        for p in ids:
            r = c.execute("select min(ts) from sample where p=?", (p,)).fetchone()[0]
            if r is None:
                out[p] = min(t1, end15)
            else:                                   # 原始值的第一格可能已經過期一半，那一格整格看 5 分鐘記錄
                b = r // B15 * B15
                out[p] = b + B15 if c.execute("select 1 from trend where p=? and g=? and ts>=? and ts<? limit 1", (p, B5, b, b + B15)).fetchone() else b
            use = use or out[p] > t0 and c.execute("select 1 from trend where p=? and g=? and ts>=? and ts<? limit 1", (p, B5, t0, min(t1, out[p], end15))).fetchone() is not None
        return out if use else {}

    @staticmethod
    def _floors(c, ids, t0: int) -> dict[int, int]:
        """15 分鐘彙總已經刪掉的期間有 30、60 分鐘記錄時：{點位: 從什麼時候起看 15 分鐘彙總}。"""
        out = {}
        for p in ids:
            if c.execute("select 1 from trend where p=? and g=1800 limit 1", (p,)).fetchone() or c.execute("select 1 from trend where p=? and g=3600 limit 1", (p,)).fetchone():
                r = c.execute("select min(ts) from agg15 where p=?", (p,)).fetchone()[0]
                f = 1 << 60 if r is None else r // 3600 * 3600
                if t0 < f:
                    out[p] = f
        return out

    @staticmethod
    def _values(d: dict[int, int]) -> str:
        return "(values " + ",".join(f"({p},{t})" for p, t in d.items()) + ")"

    def grain_at(self, pids: list[str], t0: int, t1: int) -> int:
        """這段期間的開頭最細有多細（秒）：60 是有原始值。"""
        ids = [self.ids[p] for q in pids for p in (self.virtual[q].pids if q in self.virtual else [q]) if p in self.ids]
        out = 60
        c = self.reader()
        try:
            for p, f in self._floors(c, ids, t0).items():
                r = c.execute("select max(g) from trend where p=? and g>? and ts>=? and ts<?", (p, B15, t0 // 3600 * 3600, min(t1, f))).fetchone()[0]
                out = max(out, r or 0)
            for p in ids:
                old = c.execute("select min(ts) from agg15 where p=? and ts>=? and ts<?", (p, t0, t1)).fetchone()[0]
                if old is None or c.execute("select 1 from sample where p=? and ts>=? and ts<? limit 1", (p, old, old + B15)).fetchone():
                    continue
                out = max(out, B5 if c.execute("select 1 from trend where p=? and g=? and ts>=? and ts<? limit 1", (p, B5, old, old + B15)).fetchone() else B15)
        finally:
            c.close()
        return out

    def trend_from(self, g: int) -> int | None:
        """這種間隔的記錄最早從什麼時候開始有。"""
        c = self.reader()
        try:
            return min((t for t, in c.execute("select (select min(ts) from trend where p=point.id and g=?) from point", (g,)) if t is not None), default=None)
        finally:
            c.close()

    @staticmethod
    def bucket_for(span: int) -> int:
        for limit, b in ((3 * 3600, 60), (12 * 3600, 300), (10 * 86400, 900), (60 * 86400, 3600), (400 * 86400, 21600)):
            if span <= limit:
                return b
        return 86400

    def series(self, pids: list[str], t0: int, t1: int, bucket: int, offset_s: int = 0) -> dict[str, dict[int, tuple]]:
        """{點位: {時間: (平均, 最低, 最高)}}。15 分鐘以上用彙總，尚未彙總的尾段用原始值補上。"""
        ids = {self.ids[p]: p for p in pids if p in self.ids}
        out: dict[str, dict[int, tuple]] = {p: {} for p in pids}
        for p in pids:
            if p in self.virtual:
                out[p] = self._formula(self.virtual[p], t0, t1, bucket, offset_s)
        if not ids:
            return out
        marks = ",".join("?" * len(ids))
        c = self.reader()
        try:
            rolled, end15 = self._rolled(c)
            o = offset_s
            raw_from, raw_if, count, parts = t0, "", {}, []
            pick = f"select t.p,(t.ts+{o})/{bucket}*{bucket}-{o} b,sum(t.avg*t.n)/sum(t.n),min(t.lo),max(t.hi),sum(t.n) from"
            if bucket >= B15:
                if bucket > B15 and (f := self._floors(c, ids, t0)):        # 要 15 分鐘一格時不拿 30、60 分鐘的來充數，需量才不會偏低
                    parts.append((f"with f(p, t) as {self._values(f)} {pick} f cross join trend t on t.p=f.p and t.g in (1800, 3600) and t.ts>=? and t.ts<min(f.t, ?) group by t.p,b", (t0, t1)))
                parts.append((f"{pick} agg15 t where t.p in ({marks}) and t.ts>=? and t.ts<? group by t.p,b", (*ids, t0, min(t1, end15))))
                raw_from = max(t0, rolled)
            elif bucket % B5 == 0 and (f := self._cuts(c, ids, t0, t1, end15)):
                parts.append((f"with f(p, t) as {self._values(f)} {pick} f cross join trend t on t.p=f.p and t.g={B5} and t.ts>=? and t.ts<min(f.t, ?) group by t.p,b", (t0, min(t1, end15))))
                raw_if = " and ts>=case p " + " ".join(f"when {p} then {t}" for p, t in f.items()) + " end"
            parts.append((f"select p,(ts+{o})/{bucket}*{bucket}-{o} b,avg(v),min(v),max(v),count(*) from sample "
                          f"where p in ({marks}) and ts>=? and ts<?{raw_if} group by p,b", (*ids, raw_from, t1)))
            for sql, args in parts:
                for p, b, a, lo, hi, n in c.execute(sql, args):
                    old = out[ids[p]].get(b)
                    if old:                          # 這一格前後段來自不同的表：照筆數加權
                        m = count[p, b]
                        a, lo, hi, n = (old[0] * m + a * n) / (m + n), min(lo, old[1]), max(hi, old[2]), m + n
                    out[ids[p]][b], count[p, b] = (a, lo, hi), n
        finally:
            c.close()
        return out

    @staticmethod
    def _step(f, bucket: int) -> int:
        """虛擬點位先算每幾秒的值，再取平均、最低、最高。"""
        return B15 if bucket >= B15 else next((b for b in (60, 120, 300, 600) if f.fine <= b < bucket and bucket % b == 0), bucket)

    def formula_step(self, pid: str, bucket: int) -> int:
        return self._step(self.virtual[pid], bucket) if pid in self.virtual else 0

    def _formula(self, f, t0: int, t1: int, bucket: int, o: int) -> dict[int, tuple]:
        """虛擬點位：同一格的來源都有資料才算。15 分鐘以上先算每 15 分鐘的值，再取平均、最低、最高。"""
        w = {self.ids[p]: (f.num.get(p, 0.0), f.den.get(p, 0.0)) for p in f.pids if p in self.ids}
        if len(w) < len(f.pids):
            return {}
        step = self._step(f, bucket)
        cte = "with w(p, a, b) as (values " + ",".join(f"({i},{a!r},{b!r})" for i, (a, b) in w.items()) + ")"
        marks = ",".join(map(str, w))
        c = self.reader()
        try:
            rolled, end15 = self._rolled(c)
            parts, args = [], []
            raw_from, raw_if, more, more_args = t0, "", "", []
            if bucket < B15 and bucket % B5 == 0 and (cut := self._cuts(c, w, t0, t1, end15)):
                step = next((b for b in (B5, 600) if f.fine <= b <= bucket and bucket % b == 0), bucket)
                more = (f"select t.p, (t.ts+{o})/{step}*{step}-{o} t, sum(t.avg*t.n)/sum(t.n) v from (select column1 p, column2 t from {self._values(cut)}) f "
                        f"cross join trend t on t.p=f.p and t.g={B5} and t.ts>=? and t.ts<min(f.t, ?) group by 1, 2 union all ")
                more_args = [t0, min(t1, end15)]
                raw_if = " and ts>=case p " + " ".join(f"when {p} then {t}" for p, t in cut.items()) + " end"
            if bucket >= B15:
                if bucket > B15 and (fl := self._floors(c, w, t0)):
                    parts.append(f"select s.ts t, sum(s.avg*w.a) a, sum(s.avg*w.b) b from trend s join w on w.p=s.p where s.p in ({marks}) and s.g in (1800, 3600) and s.ts>=? and s.ts<? group by s.ts having count(*)={len(w)}")
                    args += [t0, min(t1, *fl.values())]
                parts.append(f"select s.ts t, sum(s.avg*w.a) a, sum(s.avg*w.b) b from agg15 s join w on w.p=s.p where s.p in ({marks}) and s.ts>=? and s.ts<? group by s.ts having count(*)={len(w)}")
                args += [t0, min(t1, end15)]
                raw_from = max(t0, rolled)
            parts.append(f"select m.t t, sum(m.v*w.a) a, sum(m.v*w.b) b from ({more}select p, (ts+{o})/{step}*{step}-{o} t, avg(v) v from sample where p in ({marks}) and ts>=? and ts<?{raw_if} group by 1, 2) m "
                         f"join w on w.p=m.p group by m.t having count(*)={len(w)}")
            args += [*more_args, raw_from, t1]
            x, mean = ("a", "avg(a)") if not f.den else ("a/b", "sum(a)/nullif(sum(b), 0)")
            rows = c.execute(f"{cte} select (t+{o})/{bucket}*{bucket}-{o} k, {mean}, min({x}), max({x}) from ({' union all '.join(parts)}) {'where abs(b)>1e-9' if f.den else ''} group by k", args).fetchall()
        finally:
            c.close()
        return {k: (v, lo, hi) for k, v, lo, hi in rows if v is not None}

    def lasts(self, pids: list[str], t0: int, t1: int, bucket: int, offset_s: int = 0) -> dict[str, dict[int, float]]:
        """{點位: {時間: 該格最後一筆}}"""
        ids = {self.ids[p]: p for p in pids if p in self.ids}
        out: dict[str, dict[int, float]] = {p: {} for p in pids}
        for p in pids:
            if f := self.virtual.get(p):
                got = self._lasts(f.pids, t0, t1, bucket, offset_s)
                for t in got[f.pids[0]]:
                    x = {k: s[t] for k, s in got.items() if t in s}
                    at = [a for a, _ in x.values()]
                    if max(at) - min(at) <= B15 and (v := f.value({k: b for k, (_, b) in x.items()})) is not None:       # 不同時間的讀值不能相加減
                        out[p][t] = v
        if ids:
            out |= {p: {t: v for t, (_, v) in s.items()} for p, s in self._lasts(list(ids.values()), t0, t1, bucket, offset_s).items()}
        return out

    def _lasts(self, pids: list[str], t0: int, t1: int, bucket: int, offset_s: int) -> dict[str, dict[int, tuple[int, float]]]:
        """{點位: {時間: (讀到的時間, 最後一筆)}}"""
        ids = {self.ids[p]: p for p in pids if p in self.ids}
        out: dict[str, dict[int, tuple[int, float]]] = {p: {} for p in pids}
        if not ids:
            return out
        marks, o = ",".join("?" * len(ids)), offset_s
        c = self.reader()
        try:
            rolled, end15 = self._rolled(c)
            raw_from = max(t0, rolled) if bucket >= B15 else t0
            # SQLite 保證：和 max() 一起選的欄位，取自最大值那一列
            f, sql = {}, f"select t.p,(t.ts+{o})/{bucket}*{bucket}-{o} b,max(t.ts),t.last from f cross join trend t on t.p=f.p and t.g in "
            if bucket >= B15 and (f := self._floors(c, ids, t0)):
                old = c.execute(f"with f(p, t) as {self._values(f)} {sql} (1800, 3600) and t.ts>=? and t.ts<min(f.t, ?) group by t.p,b", (t0, t1))
            elif bucket < B15 and bucket % B5 == 0 and (f := self._cuts(c, ids, t0, t1, end15)):
                old = c.execute(f"with f(p, t) as {self._values(f)} {sql} ({B5}) and t.ts>=? and t.ts<min(f.t, ?) group by t.p,b", (t0, min(t1, end15)))
            for p, b, at, v in old if f else ():
                out[ids[p]][b] = at, v
            if bucket >= B15:
                for p, b, at, v in c.execute(f"select p,(ts+{o})/{bucket}*{bucket}-{o} b,max(ts),last from agg15 where p in ({marks}) and ts>=? and ts<? group by p,b", (*ids, t0, min(t1, end15))):
                    out[ids[p]][b] = at, v
            for p, b, at, v in c.execute(f"select p,(ts+{o})/{bucket}*{bucket}-{o} b,max(ts),v from sample where p in ({marks}) and ts>=? and ts<? group by p,b", (*ids, raw_from, t1)):
                out[ids[p]][b] = at, v
        finally:
            c.close()
        return out

    def total15(self, pids: list[str], t0: int, t1: int) -> dict[int, tuple[float, int]]:
        """多個點位每 15 分鐘平均的合計：{時間: (合計, 有幾個點位)}。只看已經彙總的，一年份也能幾秒內算完。"""
        ids = [self.ids[p] for p in pids if p in self.ids]
        if not ids:
            return {}
        c = self.reader()
        try:
            return {t: (v, n) for t, v, n in c.execute(f"select ts, sum(avg), count(*) from agg15 where p in ({','.join('?' * len(ids))}) and ts>=? and ts<? group by ts", (*ids, t0, min(t1, self._rolled(c)[1])))}
        finally:
            c.close()

    def thin(self, pids: list[str], t0: int, t1: int, part: float = 1) -> set[int]:
        """讀到的筆數不到平常一半的 15 分鐘格。斷線剛恢復時可能只讀到一兩筆，平均起來不是真的需量。
        part：要看的那一格目前過了幾成，用來判斷還沒結束的格。
        """
        ids = [self.ids[p] for q in pids for p in (self.virtual[q].pids if q in self.virtual else [q]) if p in self.ids]
        if not ids:
            return set()
        who, back = f"p in ({','.join(map(str, ids))})", min(t0, t1 - 86400)
        c = self.reader()
        try:
            rolled, end15 = self._rolled(c)
            return {t for t, in c.execute(f"""
              with x as materialized (select p, ts, n from agg15 where {who} and ts>=? and ts<?
                                      union all select p, ts/{B15}*{B15}, count(*) from sample where {who} and ts>=? and ts<? group by 1, 2),
              m as (select p, avg(n) a from x group by p)
              select distinct x.ts from x join m on m.p=x.p where x.n<m.a*{part / 2} and x.ts>=?""", (back, min(t1, end15), max(back, rolled), t1, t0))}
        finally:
            c.close()

    def first_seen(self) -> dict[str, int]:
        """每個點位最早一筆的時間。"""
        name = {i: p for p, i in self.ids.items()}
        c = self.reader()
        try:
            out: dict[str, int] = {}
            for table in ("agg15", "sample"):
                # 逐點位用主鍵找最小值，資料再多也很快
                for p, t in c.execute(f"select id, (select min(ts) from {table} where p=point.id) from point"):
                    if t is not None and p in name:
                        out[name[p]] = min(t, out.get(name[p], t))
            return out
        finally:
            c.close()

    def raw(self, pid: str, t0: int, t1: int) -> list[tuple[int, float]]:
        c = self.reader()
        try:
            return c.execute("select ts, v from sample where p=? and ts>=? and ts<? order by ts", (self.ids.get(pid, -1), t0, t1)).fetchall()
        finally:
            c.close()

    def has_raw(self, pids: list[str], t0: int, t1: int) -> bool:
        """這段期間的開頭有沒有原始值；從備份還原或太久以前的只剩 15 分鐘彙總。"""
        ids = [self.ids[p] for q in pids for p in (self.virtual[q].pids if q in self.virtual else [q]) if p in self.ids]
        if not ids:
            return True
        c = self.reader()
        try:
            for p in ids:
                old = c.execute("select min(ts) from agg15 where p=? and ts>=? and ts<?", (p, t0, t1)).fetchone()[0]
                if old is not None and not c.execute("select 1 from sample where p=? and ts>=? and ts<? limit 1", (p, old, old + B15)).fetchone():
                    return False
            return True
        finally:
            c.close()

    def count_raw(self, pids: list[str], t0: int, t1: int) -> int:
        c = self.reader()
        try:
            return sum(c.execute("select count(*) from sample where p=? and ts>=? and ts<?", (self.ids[p], t0, t1)).fetchone()[0] for p in pids if p in self.ids)
        finally:
            c.close()

    def energy(self, pids: list[str], t0: int, t1: int) -> dict[str, float]:
        """累積值在 [t0, t1) 的增量。只加正的差值，電表歸零或更換時不會算出負用電。"""
        return {p: g for p, g in ((p, sum(v[0] for v in s.values())) for p, s in self._increase(pids, t0, t1, None, 0).items())}

    def energy_buckets(self, pids: list[str], t0: int, t1: int, bucket: int, offset_s: int = 0) -> dict[str, dict[int, tuple]]:
        """{點位: {時間: (增量, 筆數, 倒退次數)}}"""
        return {p: {t: v[:3] for t, v in s.items()} for p, s in self._increase(pids, t0, t1, bucket, offset_s).items()}

    def energy_spans(self, pids: list[str], t0: int, t1: int) -> dict[str, dict[int, tuple[float, int]]]:
        """{點位: {時間: (15 分鐘的增量, 從哪一格之後開始累計)}}。斷線後的第一格包含整段斷線期間的用電。"""
        return {p: {t: (v[0], v[3] // B15 * B15) for t, v in s.items()} for p, s in self._increase(pids, t0, t1, B15, 0).items()}

    def _increase(self, pids, t0, t1, bucket, o) -> dict[str, dict[int, tuple]]:
        fs = {p: self.virtual[p] for p in pids if p in self.virtual}
        if not fs:
            return self._measured(pids, t0, t1, bucket, o)
        out = self._measured([p for p in pids if p not in fs], t0, t1, bucket, o)
        # 先逐格對齊再加總，總量、每天和每 15 分鐘的數字才會一致。每小時才讀一次的來源可能從來不在同一個 15 分鐘，就改用大一點的格
        steps = [bucket] if bucket and bucket < B15 else [x for x in (B15, 3600, 86400) if not bucket or x <= bucket]
        left = dict(fs)
        for step, wider in zip(steps, [*steps[1:], 0]):
            got = self._measured(list(dict.fromkeys(x for f in left.values() for x in f.pids)), t0, t1, step, o) if left else {}
            todo, left = left, {}
            for p, f in todo.items():           # 每個來源各自算增量再加減；換表、讀錯都已經在來源處理好
                if not all(x in got for x in f.pids):
                    continue
                s: dict[int, tuple] = {}
                for t, v in self._combine(f, *self._reach_back(f, {x: got[x] for x in f.pids}, t0, t1, step, o), step, o).items():
                    if t + step > t0:
                        b = (t + o) // bucket * bucket - o if bucket else 0
                        a = s.get(b)
                        s[b] = (a[0] + v[0], a[1] + v[1], a[2] + v[2], min(a[3], v[3])) if a else v
                if s:
                    out[p] = s
                elif wider and min(max(got[x]) for x in f.pids) - max(min(v[3] for v in got[x].values()) for x in f.pids) >= 4 * wider:
                    left[p] = f                 # 同時在讀很久了卻沒有共同的格，才是讀取的時間錯開；剛裝好或輪流斷線的不是
        return out

    def _reach_back(self, f, got: dict[str, dict[int, tuple]], t0: int, t1: int, step: int, o: int) -> tuple[dict[str, dict[int, tuple]], int]:
        """查詢起點落在某個來源的斷線中間時，它恢復後的第一格包含起點以前的用電。
        往前找到所有來源都有讀到的一格，從那裡一起加。回傳 (各來源的增量, 從什麼時候算起)。
        """
        cell = lambda t: (t + o) // step * step - o
        for _ in range(8):                          # 來源輪流斷線時要多找幾次；通常不用找
            pe = [cell(min(v[3] for v in s.values())) for s in got.values()]
            if min(pe) == max(pe) or min(pe) + step >= cell(t0):
                break
            t0 = min(pe) + step
            got = self._measured(f.pids, t0, t1, step, o)
        return got, t0

    @staticmethod
    def _combine(f, got: dict[str, dict[int, tuple]], t0: int, step: int, o: int) -> dict[int, tuple]:
        """有來源斷線時，它恢復後的第一格是好幾格的用電；其他來源也要從同一格加起，才不會一邊多一邊少。"""
        cell = lambda t: (t + o) // step * step - o
        times = {x: sorted(s) for x, s in got.items()}
        first = {x: min(v[3] for v in s.values()) for x, s in got.items()}
        base = None
        if len({cell(e) for e in first.values()}) > 1 and not all(e < t0 and cell(e) + step >= cell(t0) for e in first.values()):
            # 起點不一樣（例如有一台比較晚才裝）：從第一個大家都有讀到的格開始算
            both = set.intersection(*({cell(first[x]), *ts} for x, ts in times.items()))
            if not both:
                return {}
            base = min(both)
        used, out = {x: 0 for x in got}, {}
        if base is not None:
            used = {x: bisect_right(ts, base) for x, ts in times.items()}
        for t in times[f.pids[0]]:
            if base is not None and t <= base or not all(t in s for s in got.values()):
                continue
            cells = {}
            for x, ts in times.items():
                j = bisect_right(ts, t, used[x])
                cells[x], used[x] = [got[x][k] for k in ts[used[x]:j]], j
            out[t] = (f.value({x: sum(v[0] for v in c) for x, c in cells.items()}), min(sum(v[1] for v in c) for c in cells.values()), sum(v[2] for c in cells.values() for v in c),
                      min(v[3] for c in cells.values() for v in c))
        return out

    def _measured(self, pids, t0, t1, bucket, o) -> dict[str, dict[int, tuple]]:
        ids = {self.ids[p]: p for p in pids if p in self.ids}
        if not ids:
            return {}
        when = f"(d.ts+{o})/{bucket}*{bucket}-{o}" if bucket else "0"
        c = self.reader()
        try:
            pairs, args = self._pairs(c, list(ids), t0, t1, bool(bucket) and bucket < B15)
            rows = c.execute(f"""{pairs}
              select d.p, {when} b, sum(case when ev.p is null then max(0, d.v-d.pv)
                                             else max(0, coalesce(ev.old, d.pv)-d.pv) + max(0, d.v-coalesce(ev.new, d.v)) end),
                     count(*), sum(ev.p is null and d.v<d.pv), min(d.pe)
              from d left join ev on ev.p=d.p and ev.ts>d.pe and ev.ts<=d.e group by d.p, b""", args).fetchall()
        finally:
            c.close()
        out: dict[str, dict[int, tuple]] = {}
        for p, b, g, n, back, pe in rows:
            out.setdefault(ids[p], {})[b] = (g, n, back, pe)
        return out

    def _pairs(self, c, ids: list[int], t0: int, t1: int, fine: bool = False) -> tuple[str, tuple]:
        """累積值前後兩筆配對的 SQL：d(p, ts, e, v, pv, pe)，e 是那一筆最晚的時間；ev 是已登記的換表。

        讀錯的會略過，否則回來那一筆會被算成整顆電表的用電：
          1. 變成 0 又回到原本以上，不管連續幾筆。如果 0 之後的讀數用一般的用電速度就到得了，才是真的歸零。
          2. 單獨一筆暴增或暴減，下一筆又回來。
        前後各多看幾筆，讀錯剛好落在查詢的頭尾時，答案才會和查長一點的期間一樣。
        fine：要看每一筆原始值（1 分鐘、5 分鐘的間隔），原始值已經過期的部分才用彙總。
        """
        marks = ",".join("?" * len(ids))
        rolled, end15 = self._rolled(c)
        tail = t1 // B15 * B15                      # 結束時間不在整刻：最後一格用原始值，不能整格都算進來
        if fine and rolled:
            old = rolled - self.raw_days * 86400
            r = c.execute(f"select min(ts) from sample where p in ({marks}) and ts>=? and ts<?", (*ids, old, rolled)).fetchone()[0]
            if r is not None:
                rolled = end15 = min(rolled, -(-max(old, r) // B15) * B15)
        elif tail < min(t1, rolled):
            end15 = tail
        cut = min(rolled, end15)                    # 這之後看原始值
        who = ",".join(f"({i})" for i in ids)
        near = lambda table, cond, order, n: f"select ts from {table} n where n.p=who.p and {cond} order by ts {order} limit {n}"
        s0, s1 = max(t0, cut), max(t1, cut)
        more, skip, skip0, skip1 = "", "", "", ""   # 趨勢記錄補進來的部分
        old = lambda g, cond, order, n: f"select * from (select ts from trend n where n.p=who.p and n.g={g} and {cond} order by ts {order} limit {n})"
        has = lambda cond: f"select 1 from trend t where t.p=who.p and t.g={B5} and {cond}"
        row = lambda g: f"select a.p, a.ts, a.ts+{g - 1}, a.last from who join trend a on a.p=who.p and a.g={g} and a.ts"
        if fine and t0 < cut and any(c.execute("select 1 from trend where p=? and g=? and ts>=? and ts<? limit 1", (i, B5, t0 - B15, min(t1, cut))).fetchone() for i in ids):
            # 有 5 分鐘記錄的地方就不看 15 分鐘彙總
            skip = f" and not exists (select 1 from trend t where t.p=agg15.p and t.g={B5} and t.ts>=agg15.ts and t.ts<agg15.ts+{B15})"
            skip0, skip1 = f" where not exists ({has(f'ts<{t0}')})", f" where not exists ({has(f'ts>={t1} and ts<{cut}')})"
            more = f"""
            union {row(B5)}>={t0} and a.ts<{min(t1, cut)}
            union {row(B5)} in ({old(B5, f"ts<{t0}", "desc", 3)} union {old(B5, f"ts<{t0} and last>0", "desc", 1)} union {old(B5, f"ts>={t1} and ts<{cut}", "asc", 3)})"""
        elif not fine and (fl := self._floors(c, ids, t0)):
            for g in (1800, 3600):
                top = "coalesce((select f.column2 from " + self._values(fl) + " f where f.column1=a.p), 0)"
                more += f"""
            union {row(g)}>={t0} and a.ts<{t1} and a.ts<{top}
            union {row(g)} in ({old(g, f"ts<{t0}", "desc", 3)} union {old(g, f"ts<{t0} and last>0", "desc", 1)} union {old(g, f"ts>={t1}", "asc", 3)}) and a.ts<{top}"""
        return f"""
          with who(p) as (values {who}),
          x0 as (
            select p, ts, ts+{B15 - 1} e, last v from agg15 where p in ({marks}) and ts>=? and ts<?{skip}
            union all select p, ts, ts, v from sample where p in ({marks}) and ts>=? and ts<?
            union select a.p, a.ts, a.ts+{B15 - 1}, a.last from who join agg15 a on a.p=who.p and a.ts in (
              select * from ({near("agg15", f"ts<{min(t0, end15)}", "desc", 3)}){skip0} union select * from ({near("agg15", f"ts<{min(t0, end15)} and last>0", "desc", 1)}){skip0}
              union select * from ({near("agg15", f"ts>={t1} and ts<{end15}", "asc", 3)}){skip1})
            union select a.p, a.ts, a.ts, a.v from who join sample a on a.p=who.p and a.ts in (
              select * from ({near("sample", f"ts>={cut} and ts<{s0}", "desc", 3)}) union select * from ({near("sample", f"ts>={cut} and ts<{s0} and v>0", "desc", 1)})
              union select * from ({near("sample", f"ts>={s1}", "asc", 3)})){more}),
          x as materialized (select * from x0),
          mix as materialized (select p from x group by p having min(v)<=0 and max(v)>0),       -- 大多數電表沒有讀到 0，不必做下一步
          zx as (select *, row_number() over (partition by p order by ts) i from x where p in (select p from mix)),
          lost as (select p, ts, b from (select p, ts, i, v, lead(ts) over w b, lead(i) over w j, lead(v) over w nv, lead(v, 2) over w nn from zx where v>0 window w as (partition by p order by ts))
                   where j>i+1 and nv>=v and (nn is null or nv>1.5*(nn-nv))),
          y as (select p, ts, e, v, lag(v) over w pv, lead(v) over w nv from x
                where v>0 or p not in (select p from mix) or not exists (select 1 from lost where lost.p=x.p and lost.ts<x.ts and lost.b>x.ts) window w as (partition by p order by ts)),
          z as (select p, ts, e, v from y where v<=0 or pv is null or nv is null or nv<pv or v between pv and nv),
          d as (select * from (select p, ts, e, v, lag(v) over w pv, lag(e) over w pe from z window w as (partition by p order by ts)) where pv is not null and ts>={t0} and ts<{t1}),
          ev as (select point.id p, m.ts ts, m.kind kind, m.old old, m.new new from meter_event m join point on point.pid=m.pid)
          """, (*ids, t0, min(t1, end15), *ids, s0, t1)

    def steps(self, pids: list[str], t0: int, t1: int, limit_kw: dict[str, float]) -> list[dict]:
        """累積值倒退，或增加得比 limit_kw 還快的地方。已經登記過的不列。"""
        ids = {self.ids[p]: p for p in pids if p in self.ids}
        if not ids:
            return []
        c = self.reader()
        try:
            pairs, args = self._pairs(c, list(ids), t0, t1)
            lim = ",".join(f"({i},{float(limit_kw.get(p, 1e12))!r})" for i, p in ids.items())
            rows = c.execute(f"""{pairs}, lim(p, kw) as (values {lim})
              select d.p, d.ts, d.pe, d.pv, d.v from d join lim on lim.p=d.p
              where (d.v<d.pv or d.v-d.pv > 5 + lim.kw*(d.e-d.pe)/3600.0)
                and not exists (select 1 from ev where ev.p=d.p and ev.ts>d.pe and ev.ts<=d.e) order by d.ts desc limit 200""", args).fetchall()
        finally:
            c.close()
        return [{"pid": ids[p], "ts": t, "prev_ts": pe, "old": pv, "new": v, "kind": "drop" if v < pv else "jump"} for p, t, pe, pv, v in rows]

    def pairs_near(self, pid: str, t0: int, t1: int) -> list[tuple]:
        """[(時間, 前一筆, 這一筆, 前一筆的時間, 這一筆最晚的時間)]，登記換表時用來找實際切換的那一筆。
        期間的頭尾如果落在沒有資料的空檔，會往外延伸到有資料為止。
        """
        if pid not in self.ids:
            return []
        c = self.reader()
        try:
            i = self.ids[pid]
            later = [r[0] for t in ("agg15", "sample") for r in c.execute(f"select min(ts) from {t} where p=? and ts>=?", (i, t1)) if r[0] is not None]
            pairs, args = self._pairs(c, [i], t0, (min(later) // B15 + 1) * B15 if later else t1)
            return c.execute(f"{pairs} select ts, pv, v, pe, e from d order by ts", args).fetchall()
        finally:
            c.close()

    # ---------- 缺漏 ----------
    def slots(self, pids: list[str], t0: int, t1: int) -> tuple[dict[str, tuple[int, int, int]], dict[str, list[tuple[int, int]]]]:
        """每個點位有資料的 15 分鐘格：({點位: (格數, 第一格, 最後一格)}, {點位: [(缺漏起, 缺漏迄)]})"""
        ids = {self.ids[p]: p for p in pids if p in self.ids}
        have: dict[str, tuple[int, int, int]] = {}
        gaps: dict[str, list[tuple[int, int]]] = {}
        if not ids:
            return have, gaps
        marks = ",".join("?" * len(ids))
        c = self.reader()
        try:
            rolled, end15 = self._rolled(c)
            args = (*ids, t0, min(t1, end15), *ids, max(t0, rolled), t1)
            cte = f"""with s as (select p, ts b from agg15 where p in ({marks}) and ts>=? and ts<?
                                 union all select distinct p, ts/{B15}*{B15} from sample where p in ({marks}) and ts>=? and ts<?)"""
            for p, n, a, b in c.execute(f"{cte} select p, count(*), min(b), max(b) from s group by p", args):
                have[ids[p]] = (n, a, b)
            for p, a, b in c.execute(f"{cte} select p, pb, b from (select p, b, lag(b) over (partition by p order by b) pb from s) where b-pb>{B15} order by b", args):
                gaps.setdefault(ids[p], []).append((a + B15, b))
        finally:
            c.close()
        return have, gaps
