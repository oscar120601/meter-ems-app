"""回收桶：刪除的儀表板和虛擬點位先存進資料庫 90 天，誤刪可以直接救回來。"""
from __future__ import annotations

import json
import math
import threading
import time

KEEP_DAYS = 90
KEEP_MAX = 50
KINDS = ("board", "virtual")


class Trash:
    """存在資料庫 trash 表，和資料庫一起備份還原。"""

    def __init__(self, store, clock=None):
        self.store, self._clock = store, clock
        self.lock = threading.RLock()

    def _now(self) -> int:
        return int(time.time() if self._clock is None else self._clock())

    def put(self, kind: str, item_id: str, name: str, payload: dict, who: str = "") -> int:
        """先寫進回收桶，寫成功後呼叫端才刪除原本的項目。"""
        if kind not in KINDS:
            raise ValueError("未知的回收桶種類")
        now = self._now()
        raw = json.dumps(payload, ensure_ascii=False)
        try:
            with self.lock, self.store.lock:
                db = self.store.db
                cur = db.execute("insert into trash(kind, item_id, name, payload, who, deleted) values(?,?,?,?,?,?)",
                                 (kind, item_id, name[:80], raw, who[:80], now))
                tid = cur.lastrowid
                cutoff = now - KEEP_DAYS * 86400
                db.execute("delete from trash where kind=? and deleted<?", (kind, cutoff))
                db.execute("delete from trash where kind=? and id not in (select id from trash where kind=? order by deleted desc, id desc limit ?)",
                           (kind, kind, KEEP_MAX))
                db.commit()
            return tid
        except Exception as e:
            raise ValueError(f"寫進回收桶失敗，尚未刪除：{e}") from None

    def list(self, kind: str) -> list[dict]:
        now = self._now()
        cutoff = now - KEEP_DAYS * 86400
        c = self.store.reader()
        try:
            rows = c.execute("select id, item_id, name, who, deleted from trash where kind=? and deleted>=? order by deleted desc, id desc limit ?",
                             (kind, cutoff, KEEP_MAX)).fetchall()
        finally:
            c.close()
        out = []
        for tid, item_id, name, who, deleted in rows:
            left = max(1, math.ceil((deleted + KEEP_DAYS * 86400 - now) / 86400))
            out.append({"id": tid, "kind": kind, "item_id": item_id, "name": name, "who": who, "deleted": deleted, "days_left": left})
        return out

    def get(self, trash_id: int, kind: str) -> dict | None:
        now = self._now()
        cutoff = now - KEEP_DAYS * 86400
        c = self.store.reader()
        try:
            r = c.execute("select id, kind, item_id, name, payload, who, deleted from trash where id=? and kind=? and deleted>=?",
                          (trash_id, kind, cutoff)).fetchone()
        finally:
            c.close()
        if not r:
            return None
        return {"id": r[0], "kind": r[1], "item_id": r[2], "name": r[3], "payload": json.loads(r[4]), "who": r[5], "deleted": r[6]}

    def pop(self, trash_id: int) -> bool:
        with self.lock, self.store.lock:
            n = self.store.db.execute("delete from trash where id=?", (trash_id,)).rowcount
            self.store.db.commit()
        return n > 0

    def item_ids(self, kind: str) -> set[str]:
        now = self._now()
        cutoff = now - KEEP_DAYS * 86400
        c = self.store.reader()
        try:
            return {r[0] for r in c.execute("select item_id from trash where kind=? and deleted>=?", (kind, cutoff))}
        finally:
            c.close()

    def swap_boards(self, fn) -> None:
        """空間或設備改名時，回收桶裡的儀表板（含整頁位置和小部件）也要一起換。"""
        with self.lock, self.store.lock:
            db = self.store.db
            changed = False
            for tid, raw in db.execute("select id, payload from trash where kind='board'").fetchall():
                b = json.loads(raw)
                new_w = [w | {"opts": fn(w["opts"])} for w in b.get("widgets") or []]
                new_p = fn(b.get("place", ""))
                if new_w != (b.get("widgets") or []) or new_p != b.get("place", ""):
                    b["widgets"], b["place"] = new_w, new_p
                    db.execute("update trash set payload=? where id=?", (json.dumps(b, ensure_ascii=False), tid))
                    changed = True
            if changed:
                db.commit()
