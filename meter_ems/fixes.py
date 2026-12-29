"""異常數值修正：刪除（不列入計算）、改值、內插。原始值和修改紀錄都留著，可以還原。

每分鐘的原始值還在時，改原始值再重算 15 分鐘彙總；原始值已經過期的，直接改 15 分鐘彙總。
趨勢記錄（5、30、60 分鐘）跟著一起改。
fix.grain：0 原始值、900 彙總；負的是修正前的備份，-900 是 15 分鐘彙總、-300 是 5 分鐘記錄。
"""
from __future__ import annotations

import json
import math
import time
from bisect import bisect_left

from .queries import Queries
from .quantities import QUANTITIES
from .store import B5, B15

HOW = {"delete": "刪除", "set": "改值", "interp": "用前後值推算"}
MAX_ROWS = 20_000                   # 一批最多幾筆，選太多多半是條件寫錯
SHOW = 3000


class Fixes:
    def __init__(self, q: Queries, clock=time.time):
        self.q, self.store, self.clock = q, q.store, clock
        self.real = {c.id: c for c in q.site.circuits}
        self.pids = set(q.site.point_ids())

    # ---------------------------------------------------------------- 選取
    def _split(self, db) -> int:
        """從這個時間起，原始值是完整的；更早的只剩 15 分鐘彙總。"""
        r = db.execute("select v from meta where k='rolled_to'").fetchone()
        rolled = int(r[0]) if r else 0
        old = rolled - self.store.raw_days * 86400
        return (old // B15 + 1) * B15 if rolled else 0

    def _view(self, db, i: int, col: str, t0: int, t1: int, c15: str = "1", c0: str = "1", args=(), limit: int = -1) -> list[tuple]:
        """每一格有原始值就看原始值，沒有（過期，或從備份還原）就看 15 分鐘彙總。"""
        cut = self._split(db)
        return db.execute(f"""
          select ts, {B15}, {col} v from agg15 a where p=? and ts>=? and ts<? and {c15}
             and (ts<? or not exists (select 1 from sample s where s.p=a.p and s.ts>=a.ts and s.ts<a.ts+{B15}))
          union all select ts, 0, v from sample where p=? and ts>=? and ts<? and {c0}
          order by ts limit ?""", (i, t0, t1, *args, cut, i, max(t0, cut), t1, *args, limit)).fetchall()

    def _rows(self, db, pid: str, t0: int, t1: int, above, below) -> list[tuple]:
        """符合條件的：[(時間, 0 原始值或 900 彙總, 數值)]，時間由小到大。"""
        if pid not in self.pids:
            raise ValueError("找不到這個點位")
        if not 0 < t1 - t0 <= 3700 * 86400:
            raise ValueError("結束時間要晚於開始時間，期間最多 10 年")
        if any(v is not None and not math.isfinite(v) for v in (above, below)):
            raise ValueError("條件要是數字")
        col = self._col(pid)
        # 彙總看最高和最低，才找得到被平均掉的尖峰
        lo, hi = ("lo", "hi") if col == "avg" else (col, col)
        if above is None and below is None:
            c15, c0, args = "1", "1", ()
        elif below is None:
            c15, c0, args = f"{hi}>?", "v>?", (above,)
        elif above is None:
            c15, c0, args = f"{lo}<?", "v<?", (below,)
        elif above < below:                         # 介於兩者之間
            c15, c0, args = f"({col}>? and {col}<?)", "(v>? and v<?)", (above, below)
        else:                                       # 超出範圍
            c15, c0, args = f"({hi}>? or {lo}<?)", "(v>? or v<?)", (above, below)
        out = self._view(db, self.store.ids[pid], col, t0, t1, c15, c0, args, MAX_ROWS + 1)
        if len(out) > MAX_ROWS:
            raise ValueError(f"選到超過 {MAX_ROWS:,} 筆，請縮短期間或加上條件")
        return out

    @staticmethod
    def _col(pid: str) -> str:
        return "last" if QUANTITIES[pid.rsplit(":", 1)[1]].counter else "avg"

    def preview(self, pid: str, t0: int, t1: int, above=None, below=None) -> dict:
        c = self.store.reader()
        try:
            rows = self._rows(c, pid, t0, t1, above, below)
            cut = self._split(c)
        finally:
            c.close()
        v = [r[2] for r in rows]
        return {"count": len(rows), "raw": sum(r[1] == 0 for r in rows), "raw_from": cut, "min": min(v, default=None), "max": max(v, default=None),
                "rows": [[t, x, g] for t, g, x in (rows if len(rows) <= SHOW else rows[::math.ceil(len(rows) / SHOW)])]}

    # ---------------------------------------------------------------- 修正
    def _guess(self, db, i: int, rows: list[tuple], col: str) -> list[float]:
        """用選取範圍以外、前後最近的一筆，照時間比例推算。"""
        at = lambda t, g: t if not g else t + B15 - 1 if col == "last" else t + B15 // 2      # 彙總的度數是那一格最後一筆，不是開頭
        picked, ts = {r[:2] for r in rows}, [at(r[0], r[1]) for r in rows]
        keep = [(at(t, g), v) for t, g, v in self._view(db, i, col, rows[0][0] - 86400, rows[-1][0] + 86400) if (t, g) not in picked]
        near, out = [t for t, _ in keep], []
        for t in ts:
            k = bisect_left(near, t)
            if k == 0 or k == len(near):
                raise ValueError("選取範圍的前後一天內要各有一筆正常的數值，才能推算")
            (a, x), (b, y) = keep[k - 1], keep[k]
            out.append(x + (y - x) * (t - a) / (b - a))
        return out

    def apply(self, pid: str, t0: int, t1: int, above, below, how: str, value: float | None, note: str, who: str, count: int) -> dict:
        if how not in HOW:
            raise ValueError("沒有這種修正方式")
        if how == "set" and (value is None or not math.isfinite(value)):
            raise ValueError("請填要改成的數值")
        if how == "set" and pid in self.pids:
            m = QUANTITIES[pid.rsplit(":", 1)[1]]
            if not m.lo <= value <= m.hi:
                raise ValueError(f"{m.name}的合理範圍是 {m.lo:g} 到 {m.hi:g}")
        if not note.strip():
            raise ValueError("請填修正原因")
        with self.store.lock:
            db = self.store.db
            rows = self._rows(db, pid, t0, t1, above, below)
            if not rows:
                raise ValueError("沒有符合條件的數值")
            if len(rows) != count:
                raise ValueError(f"符合的筆數從 {count:,} 變成 {len(rows):,}，請重新查詢後再修正")
            i = self.store.ids[pid]
            new = [None] * len(rows) if how == "delete" else [float(value)] * len(rows) if how == "set" else self._guess(db, i, rows, self._col(pid))
            try:
                batch = db.execute("insert into fix_batch(pid, t0, t1, how, value, count, lo, hi, note, who, made) values(?,?,?,?,?,?,?,?,?,?,?)",
                                   (pid, rows[0][0], rows[-1][0], how, value if how == "set" else None, len(rows), min(r[2] for r in rows), max(r[2] for r in rows), note.strip()[:200], who, int(self.clock()))).lastrowid
                cells = sorted({t // B15 * B15 for t, _, _ in rows})
                old15 = {}
                for k in range(0, len(cells), 500):
                    part = cells[k:k + 500]
                    old15 |= {r[0]: r[1:] for r in db.execute(f"select ts, avg, lo, hi, last, n from agg15 where p=? and ts in ({','.join('?' * len(part))})", (i, *part))}
                db.executemany("insert into fix(batch, p, ts, grain, old, new) values(?,?,?,?,?,?)", [(batch, i, t, g, json.dumps(old15[t]) if g else x, n) for (t, g, x), n in zip(rows, new)])
                # 原始值以後會過期，先把當時的彙總也存下來，過期後才還原得回去
                raw_cells = {t // B15 * B15 for t, g, _ in rows if not g}
                db.executemany("insert into fix(batch, p, ts, grain, old, new) values(?,?,?,?,?,null)", [(batch, i, t, -B15, json.dumps(old15[t])) for t in raw_cells if t in old15])
                for t in cells:
                    db.executemany("insert into fix(batch, p, ts, grain, old, new) values(?,?,?,?,?,null)", [(batch, i, r[0], -B5, json.dumps(r[1:])) for r in db.execute(
                        "select ts, avg, lo, hi, last, n from trend where p=? and g=? and ts>=? and ts<?", (i, B5, t, t + B15)).fetchall()])
                if how == "delete":
                    db.executemany("delete from sample where p=? and ts=?", [(i, t) for t, g, _ in rows if not g])
                    db.executemany("delete from agg15 where p=? and ts=?", [(i, t) for t, g, _ in rows if g])
                    db.executemany("delete from trend where p=? and g=? and ts>=? and ts<?", [(i, B5, t, t + B15) for t, g, _ in rows if g])
                else:
                    db.executemany("update sample set v=? where p=? and ts=?", [(n, i, t) for (t, g, _), n in zip(rows, new) if not g])
                    db.executemany("update agg15 set avg=?, lo=?, hi=?, last=? where p=? and ts=?", [(n, n, n, n, i, t) for (t, g, _), n in zip(rows, new) if g])
                    db.executemany("update trend set avg=?, lo=?, hi=?, last=? where p=? and g=? and ts>=? and ts<?", [(n, n, n, n, i, B5, t, t + B15) for (t, g, _), n in zip(rows, new) if g])
                self._reroll(db, i, raw_cells)
                self.store.retrend(i, raw_cells, raw=True)
                self.store.retrend(i, {t for t, g, _ in rows if g}, raw=False)
                db.commit()
            except Exception:
                db.rollback()
                raise
        self.q.clear()
        return {"batch": batch, "count": len(rows)}

    def _reroll(self, db, i: int, cells) -> None:
        """重算這些格的 15 分鐘彙總；還沒彙總的不必管。"""
        r = db.execute("select v from meta where k='rolled_to'").fetchone()
        rolled = int(r[0]) if r else 0
        for t in cells:
            if t >= rolled:
                continue
            db.execute("delete from agg15 where p=? and ts=?", (i, t))
            db.execute("""insert into agg15 select p, ?, avg(v), min(v), max(v), (select v from sample where p=? and ts>=? and ts<? order by ts desc limit 1), count(*)
                          from sample where p=? and ts>=? and ts<? group by p""", (t, i, t, t + B15, i, t, t + B15))

    def undo(self, batch: int, who: str) -> None:
        with self.store.lock:
            db = self.store.db
            if not db.execute("select 1 from fix_batch where id=? and undone is null", (batch,)).fetchone():
                raise ValueError("找不到這筆修正，可能已經還原")
            if db.execute("""select 1 from fix a join fix b on b.p=a.p and b.ts/900=a.ts/900 and b.batch>a.batch
                             join fix_batch x on x.id=b.batch and x.undone is null where a.batch=? limit 1""", (batch,)).fetchone():
                raise ValueError("同一段時間後來又修正過，請先還原較晚的那一筆")
            rows = db.execute("select p, ts, grain, old from fix where batch=? and grain<>?", (batch, -B5)).fetchall()
            fives = db.execute("select p, ts, old from fix where batch=? and grain=?", (batch, -B5)).fetchall()
            cut = self._split(db)
            saved = {t for _, t, g, _ in rows if g}
            if any(not g and t < cut and t // B15 * B15 not in saved for _, t, g, _ in rows):
                raise ValueError("原始值已經過期，也沒有修正前的彙總，不能還原")
            try:
                # 較晚的修正都先還原了，所以那一格的彙總就是當時存下來的樣子
                db.executemany("insert or replace into agg15 values(?,?,?,?,?,?,?)", [(p, t, *json.loads(old)) for p, t, g, old in rows if g])
                db.executemany("insert or replace into sample values(?,?,?)", [(p, t, old) for p, t, g, old in rows if not g and t >= cut])
                self._reroll(db, rows[0][0], {t // B15 * B15 for _, t, g, _ in rows if not g and t >= cut} - saved)
                i, cells = rows[0][0], {t // B15 * B15 for _, t, _, _ in rows}
                whole = {t // B15 * B15 for _, t, g, _ in rows if not g and t >= cut}
                # 原始值還在就重算；過期的放回當時存的 5 分鐘記錄，當時沒存就留空，改看 15 分鐘彙總
                db.executemany("delete from trend where p=? and g=? and ts>=? and ts<?", [(i, B5, t, t + B15) for t in cells - whole])
                db.executemany("insert or replace into trend values(?,?,?,?,?,?,?,?)", [(p, B5, t, *json.loads(old)) for p, t, old in fives if t // B15 * B15 not in whole])
                self.store.retrend(i, whole, raw=True)
                self.store.retrend(i, cells - whole, raw=False)
                db.execute("update fix_batch set undone=?, undone_by=? where id=?", (int(self.clock()), who, batch))
                db.commit()
            except Exception:
                db.rollback()
                raise
        self.q.clear()

    # ---------------------------------------------------------------- 標示與紀錄
    def marks(self, pids: list[str], t0: int, t1: int, bucket: int, off: int) -> dict[str, dict[int, int]]:
        """{點位: {那一格的時間: 修正了幾筆}}，圖表和匯出標示「已修正」。"""
        out: dict[str, dict[int, int]] = {}
        for v in [p for p in pids if p in self.store.virtual]:       # 虛擬點位：來源修正過就算修正過
            for s in self.marks(self.store.virtual[v].pids, t0, t1, bucket, off).values():
                for t, n in s.items():
                    out.setdefault(v, {})[t] = out.get(v, {}).get(t, 0) + n
        ids = {self.store.ids[p]: p for p in pids if p in self.store.ids}
        if not ids:
            return out
        when = f"(f.ts+{off})/{bucket}*{bucket}-{off}" if bucket else "f.ts"
        c = self.store.reader()
        try:
            for p, b, n in c.execute(f"""select f.p, {when} b, count(distinct f.ts) from fix f join fix_batch x on x.id=f.batch and x.undone is null
                                         where f.grain>=0 and f.p in ({','.join('?' * len(ids))}) and f.ts>=? and f.ts<? group by f.p, b""", (*ids, t0, t1)):
                out.setdefault(ids[p], {})[b] = n
        finally:
            c.close()
        return out

    def list(self, pids=None, t0: int = 0, t1: int = 1 << 60, limit: int = 300) -> list[dict]:
        cols = ("id", "pid", "from", "to", "how", "value", "count", "min", "max", "note", "who", "made", "undone", "undone_by")
        c = self.store.reader()
        try:
            rows = c.execute("select id, pid, t0, t1, how, value, count, lo, hi, note, who, made, undone, undone_by from fix_batch where t1>=? and t0<? order by id desc limit ?", (t0, t1, limit)).fetchall()
        finally:
            c.close()
        out = []
        for r in rows:
            x = dict(zip(cols, r))
            if pids is not None and x["pid"] not in pids:
                continue
            cid, k = x["pid"].rsplit(":", 1)
            m = QUANTITIES[k]
            out.append(x | {"how_name": HOW[x["how"]], "name": self.real[cid].point_name(k) if cid in self.real else f"{cid} {m.name}", "unit": m.unit, "digits": m.digits})
        return out
