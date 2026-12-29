"""改名字：點名、描述名稱、空間和設備的名稱。改完馬上生效，也寫回 site.yaml，不用重新啟動。

程式內部的代號（迴路的 id）從頭到尾不變，所以歷史資料、告警和虛擬點位的公式不受影響。
空間和設備沒有自己的代號，是用路徑組成的：改名字等於改底下每個迴路的路徑，儀表板和事件上用到的合計代號也一起換。
"""
from __future__ import annotations

import copy

import yaml

from . import config, importers
from .files import write_text
from .quantities import QUANTITIES
from .tree import NOWHERE, UNPLACED, VIEWS, _split, spot

NOTE = "# 由這套系統寫入。可以直接修改，改完要重新啟動；之前的版本在「設定紀錄」頁。\n"
SAME = "剛被別人改過，請重新整理後再改"
STALE = "設定檔改過，但還沒有重新啟動。請先重新啟動這套系統再改名字"


def move(path: list[str], old: list[str], new: list[str]) -> list[str] | None:
    """路徑在 old 底下就換成 new 底下，不是就回傳 None。"""
    return new + path[len(old):] if path[:len(old)] == old else None


def new_place(c, old: list[str], new: list[str]) -> dict[str, str]:
    """這個迴路的位置改名之後，area 和 path 各要寫什麼。能照原本的寫法就照原本的。"""
    to, out = move(spot(c), old, new), {}
    said = lambda area, path="": spot(config.Circuit("", "", "", area, "", {}, path=path))
    if c.path:
        out["path"] = "/".join(to)
        if c.area and (a := move(said(c.area), old, new)):
            out["area"] = "/".join(a) if "/" in c.area else " ".join(a)
        elif c.area.strip() == old[-1]:
            out["area"] = new[-1]
        return out
    out["area"] = next((x for x in ("/".join(to) if "/" in c.area else " ".join(to), "/".join(to)) if said(x) == to), " ".join(to))
    return out if said(out["area"]) == to else out | {"path": "/".join(to)}        # 名稱裡有空格加樓層，光寫 area 會被拆開


def swap(x, old: str, new: str):
    """把儀表板設定裡的合計代號換掉，包含它底下的，和後面接量測項目的。兩個空間合併後變成一樣的只留一個。"""
    if isinstance(x, str):
        return new + x[len(old):] if x == old or x.startswith((old + "/", old + ":")) else x
    if isinstance(x, dict):
        return {k: swap(v, old, new) for k, v in x.items()}
    if isinstance(x, list):
        out = []
        for i, a in enumerate(x):
            b = swap(a, old, new)
            if b not in out or a in x[:i]:          # 原本就重複的（同一個點位畫平均和最大）照留
                out.append(b)
        return out
    return x


class Names:
    def __init__(self, q, lock, history, boards, virtuals):
        self.q, self.site, self.lock, self.history, self.boards, self.virtuals = q, q.site, lock, history, boards, virtuals

    # ---------------------------------------------------------------- 設定檔
    def _read(self) -> dict | None:
        """設定檔的內容；試用模式沒有設定檔，只改記憶體裡的。"""
        f = self.history.file
        if f is None:
            return None
        try:
            return yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as e:
            raise ValueError(f"設定檔讀不到或格式有誤：{e}") from None

    def _write(self, d: dict | None, who: str, why: str) -> None:
        if d is None:
            return
        f = self.history.file
        config.parse(copy.deepcopy(d), f.parent / "templates", f.parent)          # 先確定改完還讀得懂
        self.history.note()                                                     # 直接改檔案還沒記到的，先留一版
        try:
            write_text(f, NOTE + importers.dump_yaml(d), private=True)
        except OSError as e:
            raise ValueError(f"設定檔寫不進去：{e.strerror or e}。請確認 {f.parent} 可以寫入") from None
        self.history.note(who, why)

    @staticmethod
    def _rows(d: dict | None) -> dict[str, dict]:
        """{迴路代號: 設定檔裡寫這個迴路的那一段}"""
        return {str(c.get("id", x.get("id"))): c for x in (d or {}).get("devices") or [] for c in x.get("circuits") or [x]}

    # ---------------------------------------------------------------- 改名字
    def rename(self, key: str, tag: str, name: str, was_tag: str, was_name: str, merge: bool, who: str) -> dict:
        """was_*：畫面上看到的舊名字。和現在不同，表示剛被別人改過。"""
        with self.lock:
            if key.startswith(tuple(VIEWS.values())) and key not in self.q.by:
                return self._place(key, name, merge, who)
            return self._one(key, tag, name, was_tag, was_name, who)

    def _one(self, key: str, tag: str, name: str, was_tag: str, was_name: str, who: str) -> dict:
        cid, _, k = key.partition(":")
        c = self.q.flow.boards.get(cid) if not k else None
        c = c or self.q.by.get(cid)
        if c is None or k and k not in c.points:
            raise ValueError("找不到這個點位，請重新整理")
        if getattr(c, "role", "") == "virtual":
            raise ValueError("這是算出來的點位，請到它自己的頁面改名稱")
        w = f"「{c.name}」" if not k else f"「{c.point_name(k)}」"
        tag, name = config.clean_tag(tag, w), config.clean_name(name, w)
        now = c.labels.get(k, ("", "")) if k else (c.tag, c.name)
        if now != (was_tag, was_name):
            raise ValueError(SAME)
        if k:
            tag, name = "" if tag == f"{c.tag or c.id}:{k}" else tag, "" if name == f"{c.name} {QUANTITIES[k].name}" else name
        else:
            tag, name = "" if tag == c.id else tag, name or c.id
        if (tag, name) == now:
            return {"ok": True, "same": 0}
        put = lambda t, n: c.labels.update({k: (t, n)}) if k else (setattr(c, "tag", t), setattr(c, "name", n))
        d = self._read()
        if d is not None:
            row = next((x for x in d.get("nodes") or [] if str(x.get("id")) == cid), None) if isinstance(c, config.Node) else self._rows(d).get(cid)
            if row is None:
                raise ValueError(STALE)
            at = (row.get("labels") or {}).get(k) or {} if k else row
            if (str(at.get("tag") or "").strip(), str(at.get("name") or ("" if k else cid)).strip()) != (now[0], now[1].strip()):
                raise ValueError(STALE)
            new = {x: y for x, y in (("tag", tag), ("name", name if k or name != cid else "")) if y}
            if k:
                row["labels"] = {**(row.get("labels") or {}), k: new}
                if not new:
                    del row["labels"][k]
                if not row["labels"]:
                    del row["labels"]
            else:
                for x in ("tag", "name"):
                    row.pop(x, None)
                row.update(new)
        put(tag, name)
        try:
            config.check_tags(self.site.circuits, self.site.nodes)
            self._write(d, who, "改名字")
        except ValueError:                          # 沒寫成功：記憶體也改回去，畫面和檔案才會一致
            put(*now)
            raise
        if k and not tag and not name:
            c.labels.pop(k, None)
        dev = getattr(c, "device", None)
        if dev and not k and dev.id == c.id and len(dev.circuits) == 1:          # 只有一個迴路的電表，設備名稱就是迴路名稱
            dev.name = c.name
        self.virtuals.reload()                      # 公式的文字說明有用到名稱；也順便清掉算好的結果
        shown = c.point_name(k) if k else c.name
        same = sum(x.point_name(p) == shown for x in self.site.circuits for p in x.points) if k else sum(x.name == shown for x in [*self.site.circuits, *self.site.nodes])
        return {"ok": True, "same": same - 1, "saved": d is not None}

    def _place(self, key: str, name: str, merge: bool, who: str) -> dict:
        of = next(v for v in VIEWS.values() if key.startswith(v))
        what, old = "空間" if of == "loc." else "設備", _split(key[len(of):])
        name = config.clean_name(name, f"「{old[-1]}」") if old else ""
        mine = spot if of == "loc." else (lambda c: _split(c.equip))
        cs = [c for c in self.site.circuits if mine(c)[:len(old)] == old] if old else []
        if not cs:
            raise ValueError(f"找不到這個{what}，可能剛被別人改過，請重新整理")
        if old == [NOWHERE] and of == "loc.":
            raise ValueError("這些迴路還沒有填位置，請到設定精靈填寫")
        if not name or "/" in name or name in (NOWHERE, UNPLACED):
            raise ValueError(f"請填{what}名稱，而且不能有「/」")
        new = [*old[:-1], name]
        if new == old:
            return {"ok": True, "key": key}
        there = [c for c in self.site.circuits if mine(c)[:len(new)] == new]
        if there and not merge:
            return {"ok": False, "ask": f"這一層已經有「{name}」（{len(there)} 個迴路）。改成一樣的名稱會把兩邊合併成一個，之後不能自動分開。要合併嗎？"}
        want = {c.id: move(mine(c), old, new) for c in cs}
        edits = {c.id: new_place(c, old, new) if of == "loc." else {"equip": "/".join(want[c.id])} for c in cs}
        d = self._read()
        if d is not None:
            rows, dev = self._rows(d), {str(c.get("id", x.get("id"))): x for x in d.get("devices") or [] for c in x.get("circuits") or [x]}
            for c in cs:
                row, up = rows.get(c.id), dev.get(c.id, {})
                got = {k: str((row or {}).get(k, up.get(k) if k != "equip" else "") or "") for k in ("area", "path", "equip")}
                if row is None or any(got[k] != getattr(c, k) for k in edits[c.id]):
                    raise ValueError(STALE)
                row.update(edits[c.id])
        self._write(d, who, f"{what}改名字")
        for c in cs:
            for k, v in edits[c.id].items():
                setattr(c, k, v)
        self.q.link()
        self.virtuals.reload()
        to = of + "/".join(new)
        self.boards.swap(lambda o: swap(o, key, to))
        with self.q.store.lock:
            db = self.q.store.db
            for i, k in db.execute("select id, key from event where key<>''").fetchall():
                if (n := swap(k, key, to)) != k:
                    db.execute("update event set key=? where id=?", (n, i))
            db.commit()
        return {"ok": True, "key": to, "saved": d is not None}
