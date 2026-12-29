"""事件註記：更換變頻器、停電、保養等。標在趨勢圖上，節能前後比較和匯出也會帶出來。"""
from __future__ import annotations

import time

from .quality import AUTO
from .quality import KINDS as METER_KINDS

KINDS = {"saving": "節能改善", "equipment": "設備更換", "outage": "停電", "service": "保養維修", "operation": "營運變動", "other": "其他"}
COLS = ("id", "from", "to", "kind", "title", "note", "key", "who", "made")
MAX_LIST = 500


class Events:
    def __init__(self, q, quality):
        self.q, self.store, self.quality = q, q.store, quality

    def _members(self, key: str) -> set[str]:
        """這個對象包含哪些實際的迴路。"""
        cs = self.q.groups.get(key, [key])
        return {p.rsplit(":", 1)[0] for c in cs for p in self.q.sources(c)} or set(cs)

    def name(self, key: str) -> str:
        return "全案場" if not key else self.q.key_name(key)

    def list(self, t0: int = 0, t1: int = 1 << 60, keys: list[str] | None = None, meters: bool = True) -> list[dict]:
        """和期間重疊的事件，新的在前。有給 keys 就只列全案場的，和跟這些對象有關的。"""
        c = self.store.reader()
        try:
            rows = c.execute("select id, t0, t1, kind, title, note, key, who, made from event where t0<? and coalesce(t1, t0)>=? order by t0 desc limit ?", (t1, t0, MAX_LIST)).fetchall()
        finally:
            c.close()
        out = [dict(zip(COLS, r)) for r in rows]
        if meters:                                      # 換表、歸零已經在「資料品質」登記過，直接帶過來
            out += [{"id": None, "from": x["ts"], "to": None, "kind": "meter", "title": (METER_KINDS | AUTO)[x["kind"]], "note": x["note"], "key": x["circuit"], "who": x["who"], "made": x["made"]}
                    for x in self.quality.events() if t0 <= x["ts"] < t1]
        if keys is not None:
            want = set().union(*(self._members(k) for k in keys)) if keys else set()
            out = [x for x in out if not x["key"] or self._members(x["key"]) & want]
        out.sort(key=lambda x: -x["from"])
        return [x | {"kind_name": KINDS.get(x["kind"], "電表"), "where": self.name(x["key"])} for x in out]

    def save(self, id: int | None, t0: int, t1: int | None, kind: str, title: str, note: str, key: str, who: str) -> dict:
        title = title.strip()[:60]
        if not title:
            raise ValueError("請填事件名稱")
        if kind not in KINDS:
            raise ValueError("沒有這種事件")
        if t1 is not None and t1 <= t0:
            raise ValueError("結束時間要晚於開始時間")
        if key and not (key in self.q.groups or key in self.q.by):
            raise ValueError("找不到這個迴路")
        row = (t0, t1, kind, title, note.strip()[:500], key, who, int(time.time()))
        with self.store.lock:
            db = self.store.db
            if id is None:
                id = db.execute("insert into event(t0, t1, kind, title, note, key, who, made) values(?,?,?,?,?,?,?,?)", row).lastrowid
                n = 1
            else:
                n = db.execute("update event set t0=?, t1=?, kind=?, title=?, note=?, key=?, who=?, made=? where id=?", (*row, id)).rowcount
            db.commit()
        if not n:
            raise ValueError("找不到這個事件，可能已經刪除")
        return {"id": id}

    def remove(self, id: int) -> None:
        with self.store.lock:
            n = self.store.db.execute("delete from event where id=?", (id,)).rowcount
            self.store.db.commit()
        if not n:
            raise ValueError("找不到這個事件，可能已經刪除")
