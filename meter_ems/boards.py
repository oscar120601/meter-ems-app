"""儀表板：版面設定存在 data/dashboards.json，底圖存在 data/images/。小部件要的數據也從這裡給。"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationInfo, field_validator

from .files import write_text
from .quantities import ELECTRIC, QUANTITIES
from .store import B15
from .tree import add_up, net
from .units import choices

FILE, IMAGES = "dashboards.json", "images"
MAX_BOARDS, MAX_WIDGETS, MAX_OPTS, MAX_IMAGE, MAX_IMAGES = 60, 40, 20_000, 5_000_000, 100
DAY = 86400
ID = r"^[A-Za-z0-9_-]{1,40}$"
PICTURE = re.compile(r"[0-9a-f]{32}\.(png|jpg|webp)")
HEX = re.compile(r"#[0-9a-fA-F]{6}")
PERIODS = ("today", "yesterday", "7d", "30d", "month", "last_month")
PERIOD = rf"^({'|'.join(PERIODS)})$"
MAX_DAYS = 366
MAX_PLACE = 300
ELECTRICITY = "electric"                                 # 能源種類，現在只有電；27-1 會再加水、氣、冷量
GONE = "找不到這個位置，請重新選"


class Widget(BaseModel):
    id: str = Field(pattern=ID)
    type: str = Field(pattern=r"^[a-z_]{1,30}$")
    title: str = Field("", max_length=80)
    x: int = Field(ge=0, le=11)
    y: int = Field(ge=0, le=1000)
    w: int = Field(ge=1, le=12)
    h: int = Field(ge=1, le=40)
    opts: dict = {}

    @field_validator("opts")
    @classmethod
    def _clean(cls, o: dict, info: ValidationInfo) -> dict:
        """顏色和上下限會直接放進網頁，格式不對的不收。"""
        if info.data.get("type") == "mixed":
            cls._mixed(o)
        for x in (o, *(p for p in o.get("points") or [] if isinstance(p, dict))):
            for k in ("warn", "bad", "low"):
                if k in x and (isinstance(x[k], bool) or not isinstance(x[k], (int, float)) or not math.isfinite(x[k])):
                    del x[k]
            if "color" in x and not (isinstance(x["color"], str) and HEX.fullmatch(x["color"])):
                del x["color"]
        if "ax" in o:                                    # 綜合圖的主軸、副軸：標題和範圍
            ax = o["ax"] if isinstance(o["ax"], dict) else {}
            ok = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            o["ax"] = {s: {k: v for k, v in ax[s].items() if (k in ("lo", "hi") and ok(v)) or (k == "name" and isinstance(v, str) and len(v) <= 20)} for s in ("L", "R") if isinstance(ax.get(s), dict)}
            for a in o["ax"].values():
                if "lo" in a and "hi" in a and a["lo"] >= a["hi"]:
                    del a["lo"], a["hi"]
        if "colors" in o:
            o["colors"] = [c for c in o["colors"] if isinstance(c, str) and HEX.fullmatch(c)][:6] if isinstance(o["colors"], list) else []
        return o

    @staticmethod
    def _mixed(o: dict) -> None:
        """綜合圖的圖例名稱、顯示單位、資料點。不對的拿掉，圖照樣存得起來。"""
        if not isinstance(o.get("dots", False), bool):
            del o["dots"]
        for p in o.get("points") or []:
            if not isinstance(p, dict):
                continue
            if "name" in p:
                name = " ".join(p["name"].split()) if isinstance(p["name"], str) else ""
                if 0 < len(name) <= 40:
                    p["name"] = name
                else:
                    del p["name"]
            if "unit" in p:
                q = QUANTITIES.get(str(p.get("key", "")).rsplit(":", 1)[-1])
                if not q or q.states or p["unit"] not in [u[0] for u in choices(q.dim)[1:]]:       # 標準單位不用存
                    del p["unit"]


class Board(BaseModel):
    id: str = Field(pattern=ID)
    name: str = Field(min_length=1, max_length=40)
    category: str = Field("", max_length=20)
    viewer: bool = True                                  # 檢視者能不能看
    rotate_s: int = Field(0, ge=0, le=3600)              # 全螢幕時幾秒換下一個，0 不換
    palette: str = Field("delta", pattern=r"^[a-z]{1,20}$")
    colors: list[Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]] = Field([], max_length=6)      # palette 是 custom 時用這幾色
    span: str = Field("", max_length=30)                 # 整頁時間：空白是各小部件自己的時間，其他是 PERIODS 或「2026-12-10~2026-12-16」
    place: str = Field("", max_length=MAX_PLACE)         # 整頁位置：空白是全館，其他是空間或設備某一層的合計代號，例如「loc.A 棟/2F」
    rev: int = 0
    widgets: list[Widget] = Field([], max_length=MAX_WIDGETS)


class Ref(BaseModel):
    id: str
    rev: int


class TrashRef(BaseModel):
    id: int


class Order(BaseModel):
    ids: list[str] = Field(max_length=MAX_BOARDS)


def starter(site) -> list[dict]:
    """還沒存過任何儀表板時，先給三個可以直接用的。"""
    w = lambda i, t, x, y, w_, h, title="", **o: {"id": f"w{i}", "type": t, "title": title, "x": x, "y": y, "w": w_, "h": h, "opts": o}
    b = lambda i, name, cat, viewer, *ws: {"id": i, "name": name, "category": cat, "viewer": viewer, "rotate_s": 0, "rev": 0, "widgets": list(ws)}
    total = "total:power_kw"
    out = [
        b("main", "用電總覽", "管理", True,
          w(1, "gauge", 0, 0, 3, 4, point=total), w(2, "compare", 3, 0, 3, 4, key="total", period="today"), w(3, "kpi", 6, 0, 6, 4, items=["today_kwh", "month_kwh", "co2", "demand"]),
          w(4, "trend", 0, 4, 8, 6, "總功率", points=[{"key": total, "style": "area"}], range="24h"), w(5, "pie", 8, 4, 4, 6, period="today", by="category"),
          w(6, "usage", 0, 10, 7, 6, bucket="day", by="category"), w(7, "rank", 7, 10, 5, 6, period="today", top=8)),
        b("alarm", "告警與設備", "維運", False,
          w(1, "alerts", 0, 0, 7, 6), w(2, "offline", 7, 0, 5, 6), w(3, "issues", 0, 6, 7, 6), w(4, "lamps", 7, 6, 5, 6)),
        b("saving", "節能分析", "管理", True,
          w(1, "heat", 0, 0, 7, 7, key="total", days=14), w(2, "flow", 7, 0, 5, 7, period="30d"), w(3, "contract", 0, 7, 6, 6), w(4, "cost", 6, 7, 6, 6)),
    ]
    if site.chillers:
        out[2]["widgets"].append(w(5, "chiller", 0, 13, 12, 6, days=14))
    return out


def check_window(t0: int, t1: int, today: int) -> None:
    """自訂期間 [t0, t1)。today 是案場今天 0 點。"""
    if t1 <= t0:
        raise HTTPException(400, "開始日期要在結束日期之前")
    if t1 - t0 > MAX_DAYS * DAY:
        raise HTTPException(400, f"期間最長 {MAX_DAYS} 天")
    if t1 > today + DAY:
        raise HTTPException(400, "結束日期最晚只能選今天")


def check_span(span: str, today: int, off: int) -> None:
    if not span or span in PERIODS:
        return
    try:
        a, b = (date.fromisoformat(x) for x in span.split("~"))
    except ValueError:
        raise HTTPException(400, "整頁時間的日期格式不對") from None
    at = lambda d: (d - date(1970, 1, 1)).days * DAY - off
    check_window(at(a), at(b) + DAY, today)


def check_place(q, place: str, energy: str = ELECTRICITY) -> str:
    """整頁位置要存在。找不到就說明，不能默默換成全館。"""
    if energy != ELECTRICITY:
        raise HTTPException(400, "這種能源還不能看合計，目前只有電")
    if place and not q.flow.is_spot(place):
        raise HTTPException(400, GONE)
    return place


class Boards:
    def __init__(self, folder: str | Path, site, is_spot=lambda key: True, trash=None):
        self.path, self.images, self.site, self.is_spot, self.trash = Path(folder) / FILE, Path(folder) / IMAGES, site, is_spot, trash
        self.lock = threading.Lock()

    def load(self) -> list[dict]:
        try:
            return [Board(**b).model_dump() for b in json.loads(self.path.read_text(encoding="utf-8"))["boards"]]
        except FileNotFoundError:
            return starter(self.site)
        except (ValueError, KeyError, TypeError):
            raise HTTPException(500, f"儀表板檔 {self.path.name} 的內容壞了，請從備份還原，或刪除這個檔案回到預設") from None

    def _write(self, boards: list[dict]) -> None:
        write_text(self.path, json.dumps({"boards": boards}, ensure_ascii=False, indent=1))

    @staticmethod
    def _find(bs: list[dict], id: str, rev: int) -> int | None:
        i = next((i for i, b in enumerate(bs) if b["id"] == id), None)
        if i is not None and bs[i]["rev"] != rev:
            raise HTTPException(409, "這個儀表板剛被別人改過，請重新整理後再改")
        return i

    def save(self, b: Board) -> dict:
        if any(len(json.dumps(w.opts, ensure_ascii=False)) > MAX_OPTS for w in b.widgets):
            raise HTTPException(400, "有小部件的設定太長")
        if len({w.id for w in b.widgets}) != len(b.widgets):
            raise HTTPException(400, "小部件代號重複")
        off = round(self.site.utc_offset_h * 3600)
        check_span(b.span, (int(time.time()) + off) // DAY * DAY - off, off)
        with self.lock:
            bs = self.load()
            i = self._find(bs, b.id, b.rev)
            if i is None and b.rev:
                raise HTTPException(409, "這個儀表板已經被刪除")
            if b.place and not self.is_spot(b.place) and all(x.get("place") != b.place for x in bs):
                raise HTTPException(400, GONE)           # 原本就存著、後來不見的位置放行，才不會連別的修改也存不了
            if i is None and len(bs) >= MAX_BOARDS:
                raise HTTPException(400, f"最多 {MAX_BOARDS} 個儀表板")
            d = b.model_dump() | {"rev": b.rev + 1, "name": b.name.strip() or "未命名", "category": b.category.strip()}
            if i is None:
                bs.append(d)
            else:
                bs[i] = d
            self._write(bs)
        return d

    def swap(self, fn) -> None:
        """空間或設備改了名字：整頁位置和小部件用到的合計代號一起換。版本號加一，正在編輯的人才不會又存回舊代號。"""
        with self.lock:
            bs, hit = self.load(), False
            for b in bs:
                new = [w | {"opts": fn(w["opts"])} for w in b["widgets"]]
                at = fn(b.get("place", ""))
                if new != b["widgets"] or at != b.get("place", ""):
                    b["widgets"], b["place"], b["rev"], hit = new, at, b["rev"] + 1, True
            if hit:
                self._write(bs)
            if self.trash is not None:
                self.trash.swap_boards(fn)

    def remove(self, id: str, rev: int, who: str = "") -> None:
        with self.lock:
            bs = self.load()
            i = self._find(bs, id, rev)
            if i is not None:
                if self.trash is not None:
                    try:
                        self.trash.put("board", bs[i]["id"], bs[i]["name"], bs[i], who)
                    except ValueError as e:
                        raise HTTPException(500, str(e)) from None
                del bs[i]
                self._write(bs)

    def restore(self, trash_id: int) -> dict:
        if self.trash is None:
            raise HTTPException(404, "找不到回收桶")
        with self.lock:
            row = self.trash.get(trash_id, "board")
            if row is None:
                raise HTTPException(404, "回收桶裡找不到這個儀表板，可能已經還原或過期")
            bs = self.load()
            if len(bs) >= MAX_BOARDS:
                raise HTTPException(400, f"最多 {MAX_BOARDS} 個儀表板，請先刪除一個再還原")
            b = Board(**row["payload"]).model_dump()
            used = {x["id"] for x in bs}
            if b["id"] in used:
                nid = "b" + secrets.token_hex(4)
                while nid in used:
                    nid = "b" + secrets.token_hex(4)
                b["id"], b["rev"] = nid, 1
            else:
                b["rev"] = b.get("rev", 0) + 1
            bs.append(b)
            self._write(bs)
            self.trash.pop(trash_id)
            return b

    def order(self, ids: list[str]) -> None:
        with self.lock:
            at = {x: i for i, x in enumerate(ids)}
            self._write(sorted(self.load(), key=lambda b: at.get(b["id"], len(at))))

    def add_image(self, data: bytes) -> str:
        """只收點陣圖，看檔頭判斷，不相信檔名；SVG 可以夾帶程式，不收。"""
        kind = "png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "jpg" if data[:3] == b"\xff\xd8\xff" else "webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None
        if kind is None:
            raise HTTPException(400, "底圖只能用 PNG、JPG 或 WebP")
        name = f"{hashlib.sha256(data).hexdigest()[:32]}.{kind}"
        with self.lock:
            self.images.mkdir(parents=True, exist_ok=True)
            if not (self.images / name).exists():
                if sum(1 for _ in self.images.iterdir()) >= MAX_IMAGES:
                    raise HTTPException(400, f"底圖最多 {MAX_IMAGES} 張，請先刪除 data/images 裡不用的")
                tmp = self.images / f"{name}.tmp"
                tmp.write_bytes(data)
                os.replace(tmp, self.images / name)
        return name


class Figures:
    """小部件要的彙整數字。"""

    def __init__(self, q, an):
        self.q, self.an = q, an

    def span(self, period: str) -> tuple[int, int]:
        now = int(time.time())
        d0, m0 = self.q.day0(now), self.q.month0(now)
        return {"today": (d0, now + 1), "yesterday": (d0 - DAY, d0), "7d": (d0 - 6 * DAY, now + 1), "30d": (d0 - 29 * DAY, now + 1),
                "month": (m0, now + 1), "last_month": (self.q.month0(m0 - 1), m0)}[period]

    def spans(self, period: str) -> tuple[int, int, int, int]:
        """(起, 迄, 前一期起, 前一期迄)，前一期取同樣長度。"""
        t0, t1 = self.span(period)
        if period in ("month", "last_month"):
            p0 = self.q.month0(t0 - 1)
            return t0, t1, p0, t0 if period == "last_month" else min(p0 + t1 - t0, t0)
        d = {"today": DAY, "yesterday": DAY, "7d": 7 * DAY, "30d": 30 * DAY}[period]
        return t0, t1, t0 - d, t1 - d

    def share(self, period: str, window: tuple[int, int] | None = None, place: str = "") -> dict:
        """各分路在期間內的用電量。window 是自訂起訖，有給就不看 period。place 有給就只列那個位置的。"""
        def fn():
            t0, t1 = window or self.span(period)
            f = self.q.flow
            cs, units = f.counted, f.units()               # 每顆扣掉下層，逐一列出來加總才不會重複
            if place:
                mine = f.inside(place)
                units = [u for u in units if u.c.id in mine]
                cs = [f.by[i] for i in dict.fromkeys(x for u in units for x in (u.c.id, *u.minus))]
            got = self.q.kwh(cs, t0, t1)
            val = {u.c.id: add_up([u.piece], got)[0] for u in units}
            mains = [c for c in self.q.total_circuits if c.role == "main" and not place]      # 一個位置沒有總表可以比
            return {"from": t0, "to": t1, "first": self.first(cs, t0, t1), "missing": sum(v is None for v in val.values()), "total_kwh": sum(self.q.kwh(mains, t0, t1).values()) if mains else None,
                    "rows": sorted(({"id": u.c.id, "name": u.name, "category": u.c.category, "area": f.area(u.c), "kwh": val[u.c.id]} for u in units if val[u.c.id] is not None), key=lambda x: -x["kwh"])}
        return self.q._cached(("share", window or period, place), 60, fn)

    def first(self, circuits, t0: int, t1: int) -> int | None:
        """期間內最早的一筆資料，用來說明選的期間比資料早。"""
        st = self.q.store
        pids = {p for c in circuits for e in ("energy_kwh", "power_kw") if e in c.points for p in self.q.sources(c.id, e)}
        ids = [st.ids[p] for p in pids if p in st.ids]
        c = st.reader()
        try:
            got = [c.execute(f"select ts from {t} where p=? and ts>=? and ts<? order by ts limit 1", (i, t0, t1)).fetchone() for i in ids for t in ("agg15", "sample")]
        finally:
            c.close()
        return min((x[0] for x in got if x), default=None)

    def compare(self, key: str, period: str) -> dict:
        """到目前為止，和前一期的同樣長度比。"""
        def fn():
            now = int(time.time())
            d0, m0 = self.q.day0(now), self.q.month0(now)
            week = d0 - time.gmtime(d0 + self.q.off).tm_wday * DAY
            t0, p0, p_end = {"today": (d0, d0 - DAY, d0), "week": (week, week - 7 * DAY, week), "month": (m0, self.q.month0(m0 - 1), m0)}[period]
            whole = lambda a, b: v if (r := self.q.sum_kwh(key, a, b))[1] and (v := r[0]) is not None else None      # 缺任何一個迴路就不比，免得看成省電
            return {"from": t0, "now_kwh": self.q.sum_kwh(key, t0, now + 1)[0], "prev_kwh": whole(p0, min(p0 + now - t0, p_end)), "prev_full_kwh": whole(p0, p_end)}
        return self.q._cached(("cmp", key, period), 60, fn)

    def usage(self, keys: list[str], bucket: str, n: int, quantity: str = "energy_kwh", period: str = "", window: tuple[int, int] | None = None, place: str = "") -> dict:
        """每小時、每天或每月的用電量。place 是整頁位置，回傳的代號還是問的那一個。沒有給期間就從現在往回數 n 格，最後一格是還沒結束的這一期。"""
        def fn():
            now = int(time.time())
            q = self.q
            if bucket == "month":
                t0 = q.month0(now)
                for _ in range(n - 1):
                    t0 = q.month0(t0 - 1)
                at = q.month0
            else:
                s = {"hour": 3600, "day": DAY, "15min": B15}[bucket]
                at = lambda t: (int(t) + q.off) // s * s - q.off
                t0 = at(now) - (n - 1) * s
            end = now + 1
            if window or period:
                t0, end = window or self.span(period)
                end = min(end, now + 1)
            step = {"15min": B15, "hour": 3600}.get(bucket, DAY)
            out = []
            for k in keys:
                real = q.at(k, place)
                ps, one = q.pieces(real, None if real == "total" or quantity == "energy_kwh" else quantity), {}
                cs = [self.an.by[i] for i in dict.fromkeys(x for i, minus in ps for x in (i, *minus))]
                met = [f"{c.id}:{quantity}" for c in cs if quantity in c.points]
                for p, d in q.store.energy_buckets(met, t0, end, step, q.off).items():
                    x = one[p.rsplit(":", 1)[0]] = {}
                    for t, v in d.items():
                        x[at(t)] = x.get(at(t), 0.0) + v[0]
                rest = [f"{c.id}:power_kw" for c in cs if quantity == "energy_kwh" and quantity not in c.points]
                for p, d in q.store.series(rest, t0, end, B15, q.off).items():
                    x = one[p.rsplit(":", 1)[0]] = {}
                    for t, v in d.items():
                        x[at(t)] = x.get(at(t), 0.0) + v[0] * min(B15, end - t) / 3600
                sums: dict[int, float] = {}
                for x in net(ps, one).values():
                    for t, v in x.items():
                        sums[t] = sums.get(t, 0.0) + v
                out.append({"key": k, "points": sorted(sums.items())})
            return {"from": t0, "to": end, "now": now, "open": at(now), "series": out}
        return self.q._cached(("usage", tuple(keys), bucket, None if window or period else n, quantity, window or period, place), 60, fn)


def make_router(boards: Boards, fig: Figures, alerts, ex, send, chunks, write_xlsx) -> APIRouter:
    r = APIRouter(prefix="/api")

    def known(keys: list[str]) -> list[str]:
        keys = list(dict.fromkeys(keys))
        if not 0 < len(keys) <= 12 or any(not fig.q.is_group(k) and k not in fig.q.by for k in keys):
            raise HTTPException(400, "找不到這個迴路，或一次超過 12 個")
        return keys

    def window(start: str | None, end: str | None) -> tuple[int, int] | None:
        """自訂起訖（秒）；都沒給就回傳 None。"""
        if start is None and end is None:
            return None
        if not all(x and re.fullmatch(r"\d{1,12}", x) for x in (start, end)):
            raise HTTPException(400, "開始和結束時間要一起給，而且要是數字")
        check_window(int(start), int(end), fig.q.day0(time.time()))
        return int(start), int(end)

    @r.get("/dashboards")
    def dashboards(request: Request):
        u = request.state.user
        bs = boards.load()
        if u and u["role"] == "viewer":
            bs = [b for b in bs if b["viewer"]]
        return {"can_edit": not u or u["role"] != "viewer", "boards": bs}

    @r.post("/dashboards/save")
    def save(b: Board):
        return boards.save(b)

    @r.post("/dashboards/remove")
    def remove(b: Ref, request: Request):
        u = getattr(request.state, "user", None)
        boards.remove(b.id, b.rev, u["name"] if u else "")
        return {"ok": True}

    @r.get("/dashboards/trash")
    def list_trash():
        from .trash import KEEP_DAYS, KEEP_MAX
        return {"items": boards.trash.list("board") if boards.trash else [], "keep_days": KEEP_DAYS, "keep_max": KEEP_MAX}

    @r.post("/dashboards/restore")
    def restore(b: TrashRef):
        return boards.restore(b.id)

    @r.post("/dashboards/order")
    def order(b: Order):
        boards.order(b.ids)
        return {"ok": True}

    @r.post("/dashboards/image")
    async def upload(request: Request):
        data = bytearray()
        async for part in request.stream():
            data += part
            if len(data) > MAX_IMAGE:
                raise HTTPException(413, "底圖不能超過 5 MB")
        return {"name": boards.add_image(bytes(data))}

    @r.get("/dashboards/image/{name}")
    def image(name: str):
        if not PICTURE.fullmatch(name) or not (boards.images / name).is_file():
            raise HTTPException(404, "找不到這張底圖")
        return FileResponse(boards.images / name, headers={"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})

    @r.get("/share")
    def share(period: str = Query("today", pattern=PERIOD), start: str | None = Query(None, alias="from"), end: str | None = Query(None, alias="to"),
              place: str = Query("", max_length=MAX_PLACE), energy: str = ELECTRICITY):
        return fig.share(period, window(start, end), check_place(fig.q, place, energy))

    @r.get("/period")
    def period(key: str = "total", period: str = Query("today", pattern=r"^(today|week|month)$")):
        return fig.compare(known([key])[0], period)

    @r.get("/usage")
    def usage(key: list[str] = Query(...), bucket: str = Query("day", pattern=r"^(15min|hour|day|month)$"), n: int = Query(14, ge=1, le=400), reverse: bool = False, quantity: str = "",
              period: str = Query("", pattern=PERIOD[:-2] + "|)$"), start: str | None = Query(None, alias="from"), end: str | None = Query(None, alias="to"),
              place: str = Query("", max_length=MAX_PLACE), energy: str = ELECTRICITY):
        check_place(fig.q, place, energy)
        if n > {"month": 36, "day": 400, "hour": 400, "15min": 400}[bucket]:
            raise HTTPException(400, "期間太長")
        w = window(start, end)
        t0, t1 = w or (fig.span(period) if period else (0, 0))
        if t1 - t0 > 400 * {"month": 31 * DAY, "day": DAY, "hour": 3600, "15min": B15}[bucket]:
            raise HTTPException(400, "期間太長，請改用大一點的間隔")
        keys, k = known(key), quantity or ("energy_rev_kwh" if reverse else "energy_kwh")
        if k not in QUANTITIES or not QUANTITIES[k].counter:
            raise HTTPException(400, "這個量測項目沒有用量，請選累積值，例如 water_m3")
        if k not in ELECTRIC and any(x not in fig.q.by or k not in fig.q.by[x].points for x in keys):
            raise HTTPException(400, f"「{QUANTITIES[k].name}」只能選有這個點位的迴路，不能用總用電或分類加總")      # 群組是照用電分的，混進水量會變成沒有意義的數字
        return fig.usage(keys, bucket, n, k, period, w, place)

    @r.get("/demand")
    def demand():
        return {"demand": alerts.demand(time.time()), "near": alerts.cfg.contract_ratio}

    @r.post("/table.xlsx")
    async def table(request: Request):
        """把畫面上小部件的表格轉成 Excel。"""
        data = bytearray()
        async for part in request.stream():
            data += part
            if len(data) > 8_000_000:
                raise HTTPException(413, "資料太多，請縮短期間")
        try:
            d = json.loads(data)
            name, head, rows = re.sub(r"[\\/*?:\[\]]", " ", str(d["name"]))[:80], [str(h)[:200] for h in d["head"]], d["rows"]
            if not head or len(head) > 200 or len(rows) > 50_000 or any(len(x) > len(head) for x in rows):
                raise ValueError
            rows = [[v if v is None or isinstance(v, bool) or isinstance(v, (int, float)) and math.isfinite(v) else str(v)[:2000] for v in x] for x in rows]
            extra = []
            if "notes" in d and d["notes"] is not None:
                if not isinstance(d["notes"], list) or len(d["notes"]) > 50 or any(not isinstance(x, list) or len(x) != 2 for x in d["notes"]):
                    raise ValueError
                extra = [[str(x[0])[:60], str(x[1])[:500]] for x in d["notes"]]
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, "表格內容不對") from None
        now = int(time.time())
        info = [x for x in ex.notes(now, now) if x[0] != "期間"] + extra
        return send(chunks(write_xlsx([("資料", head, rows), ("說明", None, info)])), name, "xlsx")

    return r


