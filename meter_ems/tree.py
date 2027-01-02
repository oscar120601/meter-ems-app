"""用電階層：同一批電表，依位置、依配電上下層或依設備往下查。

加總規則（所有合計共用這一份，不要在別處另外寫）：
- 每顆電表扣掉直屬下層的電表，剩下的是它自己的「餘額」。下層有缺資料時算不出餘額，就當成缺資料，不補猜測值。
- 分類：餘額留在自己的分類。全部分類加上總表的餘額，剛好等於總表。
- 位置和設備：電表和它全部的下層都在同一處，才算在那裡；下層分散在別處的，只算下層。
  所以裝在變電室的總盤，不會被當成變電室的用電；總盤多出來的部分是「還沒分到空間」。
- 含在別的電表裡（sub）、又不知道上層是誰的，看得到讀值，但不進任何合計。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from functools import lru_cache

FLOOR = re.compile(r"^(.*\S)\s+(\S*(?:F|f|樓|層))$")
NOWHERE = "未標示位置"
UNPLACED = "還沒分到空間"            # 總盤扣掉下層之後多出來的
VIEWS = {"place": "loc.", "equip": "eq."}


def cross(cat: str, where: str) -> str:
    """位置（或設備）和用電分類都符合的合計代號，例如「cat.空調@loc.A 棟」。只在查詢時用，不會存起來。"""
    return f"{cat}@{where}"


def _split(text: str) -> list[str]:
    return [x.strip() for x in text.split("/") if x.strip()]


def spot(c) -> list[str]:
    """用電的地方，由大到小。設定檔有寫 path 就用 path，沒有就拆樓層欄位，例如「A 棟 3F」。"""
    xs = _split(c.path or c.area)
    if not c.path and len(xs) == 1 and (m := FLOOR.match(xs[0])):
        xs = [m[1], m[2]]
    return xs or [NOWHERE]


def _key(c, where: list[str]) -> list[str]:
    return [*where, c.category.replace("/", "／")]


def place(c) -> list[str]:
    """位置再加上用電分類。"""
    return _key(c, spot(c))


def _natural(s: str):
    """2F 排在 10F 前面。"""
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", s) if x]


def _common(a: list[str], b: list[str]) -> list[str]:
    n = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return a[:n]


def add_up(pieces, d: dict[str, float]) -> tuple[float | None, int]:
    """(合計, 算得出來的有幾份)。一份是一顆電表減掉幾顆下層，缺任何一顆，那一份就算不出來。"""
    vs = [d[i] - sum(d[m] for m in minus) for i, minus in pieces if i in d and all(m in d for m in minus)]
    return (sum(vs) if vs else None), len(vs)


def net(pieces, data: dict[str, dict[int, float]]) -> dict[str, dict[int, float]]:
    """{電表: {時間: 值}} → 扣掉下層之後的 {電表: {時間: 值}}，下層缺資料的時間不列。"""
    out = {}
    for i, minus in pieces:
        if i in data:
            subs = [data.get(m, {}) for m in minus]
            out[i] = {t: v - sum(s[t] for s in subs) for t, v in data[i].items() if all(t in s for s in subs)} if minus else data[i]
    return out


@dataclass
class Unit:
    """一顆電表，和要扣掉的直屬下層。"""
    c: object
    minus: tuple[str, ...]

    @property
    def name(self) -> str:
        return self.c.name + ("（扣掉下層）" if self.minus else "")

    @property
    def piece(self):
        return self.c.id, self.minus


class Flow:
    """電表的上下層關係，和每一種合計由哪些電表加減出來。只看設定檔，不讀資料。"""

    def __init__(self, site):
        self.power = [c for c in site.circuits if "power_kw" in c.points or "energy_kwh" in c.points]
        self.by, self.boards = {c.id: c for c in self.power}, {n.id: n for n in site.nodes}
        self.mains = [c for c in self.power if c.role == "main"]
        self.counted: list = []                 # 算進合計的電表，不含總表
        self.loose: list = []                   # 不知道上層是誰的
        self._links()
        ids, kids = self._below(None)

        @lru_cache(None)
        def label(i: str) -> list[str]:
            """屬於哪套設備。設備是選填，沒寫就跟上層同一套。"""
            up = self.above(i, ids)
            return _split(self.by[i].equip) or (label(up) if up else [])

        @lru_cache(None)
        def shared(i: str, of: str) -> tuple:
            """這顆電表和全部下層共同的位置或設備；分散在不同地方就是空的。"""
            mine = spot(self.by[i]) if of == "loc." else label(i)
            for k in kids.get(i, ()):
                mine = _common(mine, list(shared(k, of)))
            return tuple(mine)
        self.label = label
        self.where = {of: {c.id: list(shared(c.id, of)) for c in self.counted} for of in VIEWS.values()}
        self.categories = sorted({c.category for c in self.counted})
        self.sets = self._sets()
        self.places = [k for k in self.sets if k.startswith("loc.")]
        spots = {"loc." + "/".join(xs[:n]) for xs in self.where["loc."].values() for n in range(1, len(xs) + 1)}
        self.spots = [k for k in self.places if k in spots]                 # 選單用：只列真的有用電的位置，不列位置底下的分類
        self.equips = [k for k in self.sets if k.startswith("eq.")]
        self.pieces = lru_cache(None)(self._pieces)
        self._spots = {*self.spots, *self.equips}
        self.units = lru_cache(None)(self._units)

    def _links(self) -> None:
        """決定每顆電表和每個盤接在誰底下。只有一個總表時，沒寫上層的分路就算在總表下面。"""
        one = self.mains[0].id if len(self.mains) == 1 else None
        up = {x.id: x.parent or None for x in [*self.power, *self.boards.values()]}
        up = {i: p if p in up else None for i, p in up.items()}
        for c in self.power:
            if c.role == "branch" and not c.parent:
                up[c.id] = one
        for c in self.power:                    # 盤沒寫上層，但下面有分路：分路一定在總表底下
            i = c.id
            while c.role == "branch" and i in up and up[i]:
                i = up[i]
                if i in self.boards and up[i] is None:
                    up[i] = one
                    break
        self.up, sure = up, {}

        def known(i: str | None) -> bool:
            if i is None:
                return False
            if i not in sure:
                x = self.by.get(i)
                sure[i] = x is not None and x.role in ("main", "branch") or known(up[i])
            return sure[i]
        for c in self.power:
            if c.role == "info":
                continue
            if c.role != "main" and known(c.id):
                self.counted.append(c)
            elif c.role == "sub" or c.parent and c.role != "main":
                self.loose.append(c)
        self.known = known

    def above(self, i: str, ids) -> str | None:
        """往上找最近一顆在 ids 裡的電表，跳過沒有電表的盤。碰到總表就是最上層，回傳 None。"""
        i = self.up[i]
        while i is not None and i not in ids:
            i = None if i in self.by and self.by[i].role == "main" else self.up[i]
        return i

    def _passes(self, i: str, board: str, ids) -> bool:
        """這顆電表往上走，碰到下一顆電表之前會不會經過這個盤。"""
        i = self.up[i]
        while i is not None and i not in ids and i != board:
            i = self.up[i]
        return i == board

    def _sets(self) -> dict[str, list[str]]:
        """{合計代號: 餘額算在這裡的電表}。總盤裝設的地方就算沒有用電，也留一個空的，舊儀表板才不會找不到。"""
        out: dict[str, dict] = {f"cat.{n}": {} for n in self.categories}
        rest: dict[str, dict] = {}
        for c in self.counted:
            out[f"cat.{c.category}"][c.id] = 1
            own = place(c)
            for n in range(1, len(own) + 1):
                rest.setdefault("loc." + "/".join(own[:n]), {})
            for of, at in self.where.items():
                xs = at[c.id]
                if of == "loc." and xs:
                    xs = _key(c, xs)
                for n in range(1, len(xs) + 1):
                    rest.setdefault(of + "/".join(xs[:n]), {})[c.id] = 1
        return {k: list(v) for k, v in [*out.items(), *sorted(rest.items(), key=lambda x: _natural(x[0]))]}

    def is_spot(self, key: str) -> bool:
        """整頁位置能選的：空間或設備的某一層。"""
        return key in self._spots

    def both(self, key: str) -> tuple[str, str] | None:
        """「分類@位置」拆成 (分類, 位置)；不是這種代號就回傳 None。名稱裡本來就有 @ 也分得出來。"""
        if not key.startswith("cat.") or key in self.sets:
            return None
        for m in re.finditer("@(?=loc\\.|eq\\.)", key):
            cat, where = key[:m.start()], key[m.end():]
            if cat in self.sets and where in self._spots:
                return cat, where
        return None

    def has(self, key: str) -> bool:
        return key in self.sets or key in self.boards or self.both(key) is not None

    def inside(self, key: str) -> set[str]:
        """餘額算在這個合計裡的電表。"""
        if two := self.both(key):
            return set(self.sets[two[0]]) & set(self.sets[two[1]])
        return set(self.sets.get(key, ()))

    def _have(self, q: str | None) -> dict[str, None]:
        return {c.id: None for c in self.counted if q is None or q in c.points}

    def _below(self, q: str | None) -> tuple[dict, dict[str, list[str]]]:
        ids = self._have(q)
        kids: dict[str, list[str]] = {}
        for i in ids:
            if p := self.above(i, ids):
                kids.setdefault(p, []).append(i)
        return ids, kids

    def area(self, c) -> str:
        """這顆電表的餘額算在哪裡，用來分組。"""
        xs = self.where["loc."][c.id]
        return UNPLACED if not xs else c.area or c.path if xs == spot(c) else "/".join(xs)

    def _units(self, q: str | None = None) -> list[Unit]:
        """每顆電表扣掉直屬下層。排名、下班用電這類逐一列出的表用這個，加起來才不會重複。"""
        ids, kids = self._below(q)
        return [Unit(self.by[i], tuple(kids.get(i, ()))) for i in ids]

    def _pieces(self, key: str, q: str | None = None) -> list[tuple[str, tuple[str, ...]]]:
        """一個合計要讀哪些電表：[(加這顆, (減這幾顆))]。上下層都在裡面時互相抵銷，只讀上層那顆。

        q：只看有這個量測項目的電表。中間那層沒有功率時，下層的功率直接算到再上一層。
        """
        ids, kids = self._below(q)
        if key == "total":                      # 沒有總表：把最上層的分路加起來
            return [(i, ()) for i in ids if self.above(i, ids) is None]
        if key in self.boards:                  # 沒有電表的盤：底下最近的電表加起來
            return [(i, ()) for i in ids if self._passes(i, key, ids)]
        want = self.inside(key) & ids.keys()

        def less(i):
            for k in kids.get(i, ()):
                if k in want:
                    yield from less(k)
                else:
                    yield k
        return [(i, tuple(less(i))) for i in ids if i in want and self.above(i, ids) not in want]


class Tree:
    def __init__(self, q, fig):
        self.q, self.site, self.store, self.fig = q, q.site, q.store, fig

    @property
    def flow(self):
        return self.q.flow                      # 空間或設備改名之後會換一份

    @property
    def power(self):
        return self.flow.power

    @property
    def feeder(self) -> list[str]:
        """配電樹要列的電表和盤。"""
        f = self.flow
        shown = {c.id for c in [*f.mains, *f.counted]}
        return [i for i in f.up if i in shown or i in f.boards] if f.mains or any(c.parent for c in f.power) or f.boards else []

    def report(self, view: str, period: str) -> dict:
        return self.q._cached(("tree", view, period), 60, lambda: self._report(view, *self.fig.spans(period)))

    def between(self, view: str, t0: int, t1: int) -> dict:
        return self._report(view, t0, t1, 2 * t0 - t1, t0)

    def _report(self, view, t0, t1, p0, p1):
        # 只算到最近的整刻：各電表不是同一秒讀到，算到現在的話，還沒輪到讀的會被看成未計量
        end = int(time.time()) // 900 * 900
        if t1 > end:
            t1 = max(t0, end)
            p1 = min(p1, p0 + t1 - t0)
        now, before = self.q.kwh(self.power, t0, t1), self.q.kwh(self.power, p0, p1)
        first, live = self.store.first_seen(), self.q.live()
        began = lambda c: min((first[p] for p in (f"{c.id}:{k}" for k in ("energy_kwh", "power_kw")) if p in first), default=1 << 60)
        old = {c.id: before[c.id] for c in self.power if c.id in before and began(c) <= p0 + 900}       # 前一期不是整段都有資料就不比
        kw = {c.id: x["v"] for c in self.power if (x := live.get(f"{c.id}:power_kw")) and not x["stale"]}
        # 現在讀不到的迴路，度數停在斷線前，不能拿來算未計量
        off = {c.id for c in self.power if t1 == end and (x := [live[p] for p in (f"{c.id}:energy_kwh", f"{c.id}:power_kw") if p in live]) and all(v["stale"] for v in x)}
        sure = {k: v for k, v in now.items() if k not in off}
        f, names, nodes = self.flow, {c.id: c for c in self.power}, {}
        loose = [c for c in self.power if c.role == "branch" and not c.parent and len(f.mains) > 1] + f.loose

        def add(key, name, kind, parent, pieces, **more):
            """pieces：這一層用哪些電表加減出來。"""
            v, k, p = add_up(pieces, now), add_up(pieces, kw), add_up(pieces, old)
            nodes[key] = {"key": key, "name": name, "kind": kind, "parent": parent, "kwh": v[0], "kw": k[0], "kw_miss": len(pieces) - k[1],
                          "prev_kwh": p[0] if p[1] == len(pieces) else None, "have": add_up(pieces, sure)[1], "need": len(pieces), "rest_kwh": None, **more}

        add("total", "總用電", "root", None, [(c.id, ()) for c in self.q.total_circuits])
        of = VIEWS.get(view, "loc.")
        own = {"total"} if view != "feeder" and (f.mains or any(not f.where[of][u.c.id] for u in f.units())) else set()
        if view == "feeder":
            below: dict[str, list[str]] = {}
            skip = lambda x: x in f.boards or x in f.by and f.by[x].role == "info"
            for c in f.counted:                         # 每一層底下最近的電表，中間隔著沒有電表的盤或不算用電的迴路也算
                i = f.up[c.id]
                while i is not None:
                    if i not in f.by or f.by[i].role != "info":
                        below.setdefault(i, []).append(c.id)
                    i = f.up[i] if skip(i) else None
            unsure, order = {c.id for c in loose}, self.feeder
            order_set = set(order)
            for i in order:
                up = f.up[i]
                while up is not None and up not in order_set:
                    up = f.up[up] if skip(up) else None
                if i in f.boards:
                    n = f.boards[i]
                    if f.known(i) or below.get(i):
                        add(i, n.name, "board", up or "total", f.pieces(i), check=n.check, note=n.note)
                else:
                    c = names[i]
                    add(i, c.name, "circuit", up or "total", [(i, ())], check=c.check or ("待確認" if i in unsure else ""), note=c.note)
            for i, n in nodes.items():
                ks = below.get(i, [])
                if n["kind"] == "circuit" and ks and n["have"] == n["need"] and all(k in sure for k in ks):
                    n["rest_kwh"] = n["kwh"] - sum(sure[k] for k in ks)
            if f.loose:                                 # 不知道上層的自成一組。它們之間可能互相包含，所以不給合計
                nodes["?"] = {"key": "?", "name": "上層待確認", "kind": "loose", "parent": None, "kwh": None, "kw": None, "kw_miss": 0, "prev_kwh": None, "have": 0, "need": len(f.loose), "rest_kwh": None}
                for c in f.loose:
                    up = f.up[c.id]
                    add(c.id, c.name, "circuit", up if up in f.by and f.by[up] in f.loose else "?", [(c.id, ())], check=c.check or "待確認", note=c.note)
        else:
            for k in f.places if of == "loc." else f.equips:
                top = "/" not in k
                add(k, k[len(of):] if top else k.rsplit("/", 1)[-1], "place", "total" if top else k.rsplit("/", 1)[0], f.pieces(k))
            for u in f.units():
                if xs := f.where[of][u.c.id]:
                    add(u.c.id, u.name, "circuit", of + "/".join(_key(u.c, xs) if of == "loc." else xs), [u.piece])
        kids: dict[str, list] = {}
        for n in nodes.values():
            if n["parent"]:
                kids.setdefault(n["parent"], []).append(n)
        for k in own & kids.keys():                     # 總表有自己的電表，才知道下層少了多少
            n = nodes[k]
            if n["kwh"] is not None and n["have"] == n["need"] and all(x["have"] == x["need"] for x in kids[k]):
                n["rest_kwh"] = n["kwh"] - sum(x["kwh"] or 0 for x in kids[k])
        return {"from": t0, "to": t1, "prev_from": p0, "prev_to": p1, "view": view, "feeder": bool(self.feeder), "equip": bool(f.equips), "loose": [c.name for c in loose] if view == "feeder" else [], "nodes": list(nodes.values())}
