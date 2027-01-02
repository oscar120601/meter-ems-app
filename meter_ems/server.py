"""網頁與唯讀 API。畫面只查資料庫，開再多瀏覽器也不會增加電表的通訊量。"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, bring, site_settings, wizard
from .accounts import Accounts, install
from .alerts import Alerts
from .analysis import Analysis
from .api import Keys, make_router
from .boards import ELECTRICITY, MAX_PLACE, PERIOD, Boards, Figures, check_place, check_window
from .boards import make_router as boards_router
from .chiller import Chillers
from .config import Site
from .events import KINDS as EVENT_KINDS
from .events import Events
from .fixes import Fixes
from .forecast import Forecast
from .handover import Handover
from .units import choices
from .weather import Weather
from .export import BUCKETS, CSV_CELLS, XLSX_CELLS, Exporter, TooBig, write_csv, write_xlsx
from .quantities import QUANTITIES
from .history import History
from .monthly import MAX_NOTE, Monthly
from .monthly_mail import MonthlyMail
from .names import Names
from .notify import SendError
from .quality import Quality, percent
from .queries import AGGS, Queries
from .tariff import PERIODS, PLANS, Cost
from .trash import KEEP_DAYS as TRASH_DAYS
from .trash import KEEP_MAX as TRASH_MAX
from .trash import Trash
from .tree import UNPLACED, Tree, _split, spot
from .uptime import Uptime
from .virtual import NameTaken, Virtuals

WEB = Path(__file__).parent / "web"
MAX_KEYS = 12
REST = {"place": UNPLACED, "equip": "不屬於任何設備", "feeder": "沒有量到"}          # 上層減掉下層，剩下的叫什麼
STUCK_S = 600                       # 寫入執行緒這麼久沒動作就算卡住


class MeterEvent(BaseModel):
    pid: str
    ts: int
    kind: str
    old: float | None = None
    new: float | None = None
    note: str = ""


class EventId(BaseModel):
    id: int


class Pick(BaseModel):
    pid: str
    t0: int
    t1: int
    above: float | None = None
    below: float | None = None


class Fix(Pick):
    how: str
    value: float | None = None
    note: str
    count: int


class VirtualTerm(BaseModel):
    id: str = Field(max_length=200)
    k: float = 1
    quantity: str = ""


class VirtualAlert(BaseModel):
    above: float | None = None
    below: float | None = None
    for_min: float = 10


class VirtualMeter(BaseModel):
    id: str = ""
    name: str = Field(max_length=60)
    kind: str
    terms: list[VirtualTerm] = Field(max_length=200)
    den: list[VirtualTerm] = Field([], max_length=200)
    quantity: str = ""
    note: str = Field("", max_length=200)
    alert: VirtualAlert | None = None


class VirtualRef(BaseModel):
    id: str


class ReportNote(BaseModel):
    month: str
    text: str = Field(max_length=MAX_NOTE)


class ReportMail(BaseModel):
    month: str
    only_me: bool = False


class Event(BaseModel):
    id: int | None = None
    t0: int = Field(ge=0, le=1 << 40)
    t1: int | None = Field(None, ge=0, le=1 << 40)
    kind: str
    title: str = Field(max_length=60)
    note: str = Field("", max_length=500)
    key: str = Field("", max_length=300)


class VirtualRestore(BaseModel):
    id: int
    name: str | None = Field(None, max_length=60)


class Rename(BaseModel):
    key: str = Field(max_length=300)
    tag: str = Field("", max_length=100)
    name: str = Field("", max_length=200)
    was_tag: str = Field("", max_length=100)
    was_name: str = Field("", max_length=200)
    merge: bool = False


def create_app(site: Site, store, collector, keys: Keys | None = None, backup=None, accounts: Accounts | None = None, hostclock=None, site_file=None, setup_file=None, restart=None, data=None) -> FastAPI:
    app = FastAPI(title=site.title, version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    acc = accounts or Accounts(Path(store.path).parent, site.utc_offset_h)
    if accounts is not None and not getattr(accounts, "_tz_set", False):
        acc.off_s = int(round(site.utc_offset_h * 3600))
    install(app, acc, site.title, store=store)
    q = Queries(site, store)
    statuses = lambda: [d for w in collector.workers for d in w.device_status()]
    app.state.history = hist = History(store, site_file, off=q.off)
    app.state.wizard = wz = wizard.Wizard(Path(setup_file) if setup_file else None, site, collector, hist, restart, Path(data or Path(store.path).parent))
    rules = wizard.install(app, wz, acc)
    site_settings.install(app, wz, *rules)
    bring.install(app, wz, *rules, Path(data or Path(store.path).parent))
    fx = Fixes(q)
    an, ex = Analysis(q, statuses), Exporter(q, fx)
    money = Cost(an)
    cool = Chillers(q)
    app.state.weather = wx = Weather(site.weather, Path(store.path).parent, q.day0)
    app.state.forecast = fc = Forecast(an, money, wx)
    trash = Trash(store)
    app.state.trash = trash
    vm = Virtuals(q, trash=trash)
    app.state.uptime = up = Uptime(store)
    qa = Quality(q, up)
    ho = Handover(q, qa, collector, vm)
    app.state.handover = ho
    ev = Events(q, qa)
    figures = Figures(q, an)
    monthly = Monthly(an, money, cool, qa, ev, fx)
    tree = Tree(q, figures)
    boards = Boards(Path(store.path).parent, site, lambda k: q.flow.is_spot(k), trash=trash)
    names = Names(q, wz.saving, hist, boards, vm)
    app.state.alerts = al = Alerts(site, store, q, collector, backup, quality=qa, hostclock=hostclock)
    # 還沒開始收集（測試、剛啟動）不算不正常；開始之後每個執行緒都要活著
    started = lambda t: t is None or t.is_alive()
    app.state.healthy = lambda: (store.thread is None or store.thread.is_alive() and time.monotonic() - store.beat < STUCK_S) and started(al.thread) and all(
        not getattr(w, "ident", None) or w.is_alive() for w in collector.workers)
    al.healthy = app.state.healthy
    one_export = threading.Lock()               # 一次只做一份匯出，避免大檔把主機拖慢

    def listed(c) -> dict:
        """給畫面用的迴路資料。spot 是裝在哪裡，equip 是屬於哪套設備。"""
        f = q.flow
        eq = _split(c.equip) or (f.label(c.id) if c.id in f.by else [])
        more = {"tag": c.tag, "spot": spot(c), "equip": eq, "labels": c.labels, "loose": any(c is x for x in f.loose), "check": c.check, "note": c.note}
        return {k: v for k, v in more.items() if v}

    @app.get("/api/site")
    def get_site():
        return {
            "title": site.title, "name": site.name, "demo": site.demo, "version": __version__, "utc_offset_h": site.utc_offset_h,
            "categories": q.categories, "work_hours": site.work_hours, "raw_days": site.raw_days, "trend_min": site.trend_min, "carbon_factor": site.at(time.time()).carbon_factor,
            "quantities": {k: {"name": v.name, "unit": v.unit, "group": v.group, "digits": v.digits, "counter": v.counter, "use": v.use, "states": v.states, "dim": v.dim, "units": [] if v.states else choices(v.dim)}
                           for k, v in QUANTITIES.items()},
            "circuits": [{"id": c.id, "name": c.name, "category": c.category, "area": c.area, "role": c.role,
                          "device": c.device.id if c.device else "", "quantities": list(c.points), **({"text": c.text} if c.role == "virtual" else listed(c))} for c in list(q.by.values())],
            "places": q.flow.spots, "equips": q.flow.equips, "boards": {n.id: n.name for n in site.nodes}, "board_tags": {n.id: n.tag for n in site.nodes if n.tag}, "sums": {k: q.pieces(k, "power_kw") for k in q.groups}, "event_kinds": EVENT_KINDS,
        }

    @app.get("/api/overview")
    def overview(request: Request, place: str = Query("", max_length=MAX_PLACE), energy: str = ELECTRICITY):
        r = dict(q.overview(check_place(q, place, energy)))
        ds = [d for w in collector.workers for d in w.device_status()]
        r["devices_total"] = len(ds)
        r["devices_ok"] = sum(d["state"] == "ok" for d in ds)
        r["alerts"] = len(al.open)
        r["problems"] = [d for d in ds if d["state"] not in ("ok", "wait")][:20]
        if request.state.user and request.state.user["role"] == "viewer":        # 查修用的內容只給自己人
            del r["alerts"], r["problems"]
        return r

    @app.get("/api/live")
    def live():
        return q.live()

    @app.get("/api/series")
    def series(key: list[str] = Query(...), start: int = Query(..., alias="from"), end: int = Query(..., alias="to"), bucket: int = Query(0, ge=0, le=86400),
               agg: str = Query("avg", pattern="^(avg|max|min|last|demand|band)$")):
        if not 0 < end - start <= 3700 * 86400:
            raise HTTPException(400, "時間範圍不對")
        if len(key) > MAX_KEYS:
            raise HTTPException(400, f"一次最多 {MAX_KEYS} 個點位")
        if any(":" not in k for k in key):
            raise HTTPException(400, "點位格式不對")
        r = q.series(list(dict.fromkeys(key)), start, min(end, int(time.time()) + 60), bucket, agg)
        pids = {s["key"]: [p for c in q.members(s["key"].rsplit(":", 1)[0], s["quantity"]) for p in q.sources(c, s["quantity"])] for s in r["series"]}
        rate = qa.rates(list({p for v in pids.values() for p in v}), start, end)
        vm_ids = {i for i, c in list(q.by.items()) if c.role == "virtual"}
        for s in r["series"]:                       # 每條線這段期間的資料完整率；合計是各迴路平均
            v = [rate[p] for p in pids[s["key"]] if rate[p] is not None]
            s["complete"] = (min(v) if s["key"].rsplit(":", 1)[0] in vm_ids else sum(v) / len(v)) if v else None
        marks = fx.marks([p for v in pids.values() for p in v], start, end, r["bucket"], q.off)
        for s in r["series"]:                       # 哪幾格有修正過的數值
            got: dict[int, int] = {}
            for p in pids[s["key"]]:
                for t, n in marks.get(p, {}).items():
                    got[t] = got.get(t, 0) + n
            s["fixed"] = sorted(got.items())
        r["events"] = ev.list(start, end, [k.rsplit(":", 1)[0] for k in key])
        return r

    # ---------- 資料品質 ----------
    @app.get("/api/quality")
    def quality(days: int = Query(7, ge=1, le=366)):
        return qa.report(days) | {"clock": hostclock.status() if hostclock else None}

    def change(fn, *a):
        try:
            r = fn(*a)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        al.recheck()
        return r or {"ok": True}

    def person(request: Request) -> str:
        """改數據要留下是誰改的，所以要先啟用登入；試用模式除外。"""
        u = request.state.user
        if u is None and not site.demo:
            raise HTTPException(400, "請先到「帳號」頁建立管理者帳號，才能記錄是誰修改的")
        return u["name"] if u else "試用"

    @app.post("/api/meter-events")
    def add_event(b: MeterEvent, request: Request):
        u = request.state.user
        return change(qa.add, b.pid, b.ts, b.kind, b.old, b.new, b.note.strip(), u["name"] if u else "")

    @app.post("/api/meter-events/remove")
    def remove_event(b: EventId):
        return change(qa.remove, b.id)

    # ---------- 異常數值修正 ----------
    @app.get("/api/fixes")
    def fixes():
        return fx.list()

    @app.post("/api/fixes/preview")
    def fix_preview(b: Pick):
        return change(fx.preview, b.pid, b.t0, b.t1, b.above, b.below)

    @app.post("/api/fixes")
    def fix_apply(b: Fix, request: Request):
        return change(fx.apply, b.pid, b.t0, b.t1, b.above, b.below, b.how, b.value, b.note, person(request), b.count)

    @app.post("/api/fixes/undo")
    def fix_undo(b: EventId, request: Request):
        return change(fx.undo, b.id, person(request))

    # ---------- 虛擬點位 ----------
    who = lambda request: request.state.user["name"] if request.state.user else ""

    @app.get("/api/virtual")
    def virtual():
        return vm.list()

    @app.post("/api/virtual")
    def virtual_save(b: VirtualMeter, request: Request):
        return change(vm.save, b.model_dump(), who(request))

    @app.post("/api/virtual/preview")
    def virtual_preview(b: VirtualMeter):
        return change(vm.preview, b.model_dump() | {"name": b.name.strip() or "試算"})

    @app.post("/api/virtual/remove")
    def virtual_remove(b: VirtualRef, request: Request):
        return change(vm.remove, b.id, who(request))

    @app.get("/api/virtual/trash")
    def virtual_trash():
        return {"items": trash.list("virtual"), "keep_days": TRASH_DAYS, "keep_max": TRASH_MAX}

    @app.post("/api/virtual/restore")
    def virtual_restore(b: VirtualRestore, request: Request):
        try:
            return vm.restore(b.id, who(request), b.name)
        except NameTaken as e:
            raise HTTPException(409, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    # ---------- 改名字 ----------
    @app.post("/api/rename")
    def rename(b: Rename, request: Request):
        return change(names.rename, b.key, b.tag, b.name, b.was_tag, b.was_name, b.merge, person(request))         # 只有管理者進得來，見 accounts.py

    # ---------- 事件註記 ----------
    @app.get("/api/events")
    def events(start: int = Query(0, alias="from"), end: int = Query(1 << 60, alias="to"), key: list[str] = Query([])):
        return ev.list(start, end, key or None)

    @app.post("/api/events")
    def event_save(b: Event, request: Request):
        return change(ev.save, b.id, b.t0, b.t1, b.kind, b.title, b.note, b.key, who(request))

    @app.post("/api/events/remove")
    def event_remove(b: EventId):
        return change(ev.remove, b.id)

    # ---------- 設定變更紀錄 ----------
    @app.get("/api/settings")
    def settings():
        return hist.list()

    @app.post("/api/settings/restore")
    def settings_restore(b: EventId, request: Request):
        who = person(request)
        if request.state.user and request.state.user["role"] != "admin":
            raise HTTPException(403, "只有管理者能還原設定")
        with app.state.wizard.saving:               # 和設定精靈、系統設定同一把鎖，才不會互相蓋掉
            return change(hist.restore, b.id, who)

    @app.get("/api/comm")
    def comm():
        return {"now": time.time(), "lines": [w.status() for w in collector.workers],
                "devices": [d for w in collector.workers for d in w.device_status()]}

    @app.get("/api/handover")
    def handover():
        return ho.report()

    # ---------- 分析 ----------
    def span(start: int, end: int, days: int = 800):
        if not 0 < end - start <= days * 86400:
            raise HTTPException(400, f"期間要在 {days} 天以內，而且結束要晚於開始")
        return start, end

    def known(key: str) -> str:
        if not q.is_group(key) and not an.circuits_of(key):
            raise HTTPException(400, "找不到這個迴路")
        return key

    @app.get("/api/issues")
    def issues():
        return an.issues()

    @app.get("/api/idle")
    def idle(days: int = Query(14, ge=1, le=366), h0: float = Query(None, ge=0, le=24), h1: float = Query(None, ge=0, le=24)):
        a, b = site.work_hours if h0 is None or h1 is None else (h0, h1)
        if a >= b:
            raise HTTPException(400, "上班時間要早於下班時間")
        return an.idle(days, a, b)

    @app.get("/api/heat")
    def heat(key: str = "total", days: int = Query(14, ge=1, le=62), quantity: str = "", start: str | None = Query(None, alias="from"), end: str | None = Query(None, alias="to")):
        key = known(key)
        window = None
        if start is not None or end is not None:
            if not all(x and re.fullmatch(r"\d{1,12}", x) for x in (start, end)):
                raise HTTPException(400, "開始和結束時間要一起給，而且要是數字")
            window = (int(start), int(end))
            check_window(window[0], window[1], q.day0(time.time()))
        if quantity:
            if quantity not in QUANTITIES:
                raise HTTPException(400, "沒有這種量測項目")
            if q.is_group(key):
                if quantity not in ("power_kw", "energy_kwh"):
                    raise HTTPException(400, "合計只能選有效功率或正向電能")
            elif quantity not in an.by[key].points:
                raise HTTPException(400, "這個迴路沒有這個點位")
        return an.heat(key, days, quantity, window)

    @app.get("/api/duration")
    def duration(key: str = "total", start: str | None = Query(None, alias="from"), end: str | None = Query(None, alias="to")):
        key = known(key)
        if not all(x and re.fullmatch(r"\d{1,12}", x) for x in (start, end)):
            raise HTTPException(400, "開始和結束時間要一起給，而且要是數字")
        t0, t1 = int(start), int(end)
        check_window(t0, t1, q.day0(time.time()))
        if not q.demand_pieces(key):
            raise HTTPException(400, "這個對象沒有有效功率點位" if q.is_group(key) else "這個迴路沒有有效功率點位")
        return money.duration(key, t0, t1)

    @app.get("/api/compare")
    def compare(key: str, b0: int, b1: int, a0: int, a1: int, temp: str = ""):
        span(b0, b1), span(a0, a1)
        if b1 > a0:
            raise HTTPException(400, "改善後的期間要在改善前之後，不能重疊")
        if temp and (temp not in an.by or "temp_c" not in an.by[temp].points):
            raise HTTPException(400, "這個點位沒有溫度")
        return an.compare(known(key), (b0, b1), (a0, a1), temp) | {"events": ev.list(b0, a1, [key])}

    @app.get("/api/tree")
    def get_tree(view: str = Query("place", pattern="^(place|feeder|equip)$"), period: str = Query("today", pattern=PERIOD), start: int | None = Query(None, alias="from"), end: int | None = Query(None, alias="to")):
        if start is None or end is None:
            return tree.report(view, period)
        span(start, end)
        return tree.between(view, start, min(end, int(time.time()) + 1))

    @app.get("/api/report/tree")
    def report_tree(view: str = Query("place", pattern="^(place|feeder|equip)$"), period: str = Query("today", pattern=PERIOD), start: int | None = Query(None, alias="from"), end: int | None = Query(None, alias="to")):
        r = get_tree(view, period, start, end)
        kids: dict = {}
        for n in r["nodes"]:
            kids.setdefault(n["parent"], []).append(n)
        rows = []

        def walk(n, depth, top):
            v = n["kwh"]
            rows.append([depth, "　" * depth + n["name"], None if v is None else round(v, 1), None if v is None or not top else round(v / top, 4), None if n["prev_kwh"] is None else round(n["prev_kwh"], 1),
                         None if v is None or not n["prev_kwh"] else round(v / n["prev_kwh"] - 1, 4), "" if n["have"] == n["need"] else f"{n['need']} 個電表中有 {n['need'] - n['have']} 個沒有資料"])
            for x in sorted(kids.get(n["key"], []), key=lambda x: -(x["kwh"] or 0)):
                walk(x, depth + 1, v)
            if n["rest_kwh"] is not None:
                rows.append([depth + 1, "　" * (depth + 1) + REST[view], round(n["rest_kwh"], 1), round(n["rest_kwh"] / v, 4) if v else None, None, None, "總表減掉下面全部" if view != "feeder" else "這一層的電表減掉下層電表"])
        walk(kids[None][0], 0, 0)
        info = ex.notes(r["from"], r["to"], [("分法", {"feeder": "依配電上下層", "equip": "依設備"}.get(view, "依位置")), ("前一期", f"{ex.when(r['prev_from']):%Y-%m-%d %H:%M} 到 {ex.when(r['prev_to']):%Y-%m-%d %H:%M}"), ("說明", f"占上層和變化都是 0 到 1 的比例。「{REST[view]}」是負的，表示下層電表加起來比上層多，請查 CT 比或重複計算。"),
                                             *([("沒有設定上層", "、".join(r["loose"]))] if r["loose"] else []), *qa.notes(q.flow.counted, r["from"], r["to"])])
        return send(chunks(write_xlsx([("用電階層", ["層級", "名稱", "用電量（kWh）", "占上層", "前一期（kWh）", "變化", "備註"], rows), ("說明", None, info)])), f"用電階層_{ex.when(r['from']):%Y%m%d}", "xlsx")

    @app.get("/api/alerts")
    def alerts():
        return al.status()

    # ---------- 電費 ----------
    def cost_args(plan: str, contract: float | None):
        if plan and plan not in PLANS:
            raise HTTPException(400, "沒有這種電價")
        return plan, contract

    @app.get("/api/cost")
    def cost(plan: str = "", contract: float | None = Query(None, gt=0, le=1e6)):
        a = cost_args(plan, contract)
        return money.report(*a)

    @app.get("/api/cost/month")
    def cost_month(month: str = Query(..., pattern=r"^\d{4}-\d\d$"), plan: str = "", contract: float | None = Query(None, gt=0, le=1e6)):
        a = cost_args(plan, contract)
        r = money.month(month, *a)
        if r is None:
            raise HTTPException(400, "這個月沒有資料")
        return r

    # ---------- 空調效率 ----------
    @app.get("/api/chiller")
    def chiller(plant: str = "", days: int = Query(14, ge=1, le=366)):
        ps = [{"id": p.id, "name": p.name} for p in cool.plants.values()]
        if not ps:
            return {"plants": [], "report": None}
        plant = plant or ps[0]["id"]
        if plant not in cool.plants:
            raise HTTPException(400, "找不到這套冰水系統")
        now = int(time.time())
        return {"plants": ps, "report": cool.report(plant, q.day0(now) - (days - 1) * 86400, now)}

    # ---------- 匯出 ----------
    def send(body, name: str, kind: str):
        media = "text/csv; charset=utf-8" if kind == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return StreamingResponse(body, media_type=media, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'{site.name}_{name}.{kind}', safe='')}"})

    def chunks(f):
        try:
            while b := f.read(65536):
                yield b
        finally:
            f.close()

    EVENT_HEAD = ["開始", "結束", "類型", "事件", "對象", "備註", "登記的人"]

    def event_rows(xs):
        return [[ex.when(x["from"]), None if x["to"] is None else ex.when(x["to"]), x["kind_name"], x["title"], x["where"], x["note"], x["who"]] for x in xs[::-1]]

    @app.get("/api/export")
    def export(request: Request, circuit: list[str] = Query(...), quantity: list[str] = Query(...), start: int = Query(..., alias="from"), end: int = Query(..., alias="to"),
               bucket: int = 900, format: str = "xlsx", agg: str = Query("avg", pattern="^(avg|max|min|last|demand|band)$")):
        span(start, end, 3700)
        if bucket not in BUCKETS or format not in ("xlsx", "csv") or any(k not in QUANTITIES for k in quantity):
            raise HTTPException(400, "匯出的選項不對")
        cs = [an.by[c] for c in dict.fromkeys(circuit) if c in an.by]
        end = min(end, int(time.time()) + 1)
        name = f"{ex.when(start):%Y%m%d}-{ex.when(end - 1):%Y%m%d}_{BUCKETS[bucket].replace(' ', '')}"
        try:
            head, rows = ex.table(cs, list(dict.fromkeys(quantity)), start, end, bucket, XLSX_CELLS if format == "xlsx" else CSV_CELLS, agg)
            if format == "csv":
                return send(write_csv(head, rows), name, "csv")
            info = ex.notes(start, end, [("間隔", BUCKETS[bucket]), ("取值方式", AGGS[agg] if bucket else "原始讀值"),
                                         ("說明", "一般量測是該時段的取值；最大 15 分鐘平均只用在功率，其他量測改用平均；讀數是該時段最後一筆；用電量是該時段增加的度數。空白表示沒有資料，還沒結束的時段不列出。斷線期間的用電量會算在恢復後的第一格。" if bucket else "每一次實際讀到的值。"),
                                         *qa.notes(cs, start, end)])
            full = {c.id: r for c, r, _ in qa.rate(cs, start, end)[1]}
            viewer = bool(request.state.user) and request.state.user["role"] == "viewer"        # 線路位址和修正明細只給自己人
            items = [[c.id, c.tag or c.id, c.name, c.area, c.category, *([] if viewer else [c.device.line.name if c.device else "虛擬點位", c.device.where if c.device else c.text]), None if full.get(c.id) is None else percent(full[c.id])] for c in cs]
            pts = [[c.point_tag(k), c.point_name(k), c.id, QUANTITIES[k].name, QUANTITIES[k].unit] for c in cs for k in dict.fromkeys(quantity) if k in c.points]
            log = [[x["name"], ex.when(x["from"]), ex.when(x["to"]), x["how_name"], x["count"], x["min"], x["max"], x["value"], x["note"], x["who"], ex.when(x["made"])]
                   for x in fx.list({p for c in cs for k in quantity if k in c.points for p in q.sources(c.id, k)}, start, end, 5000) if not x["undone"]]
            if log:
                info.append(["已修正的數值", f"這段期間有 {len(log)} 批數值修正過" + ("" if viewer else "，見「修正紀錄」頁")])
            extra = [("修正紀錄", ["點位", "從", "到", "修正方式", "筆數", "原本最低", "原本最高", "改成", "原因", "修改的人", "修改時間"], log)] if log and not viewer else []
            happened = event_rows(ev.list(start, end, [c.id for c in cs]))
            if happened:
                extra.append(("事件", EVENT_HEAD, happened))
            with one_export:
                return send(chunks(write_xlsx([("資料", head, rows), ("迴路清單", ["代號", "點名", "描述名稱", "樓層", "分類", *([] if viewer else ["線路", "位址"]), "資料完整率"], items), ("點位清單", ["點名", "描述名稱", "迴路代號", "量測項目", "單位"], pts), *extra, ("說明", None, info)])), name, "xlsx")
        except TooBig as e:
            raise HTTPException(400, f"資料太多（{e}），請縮短期間、拉長間隔或少選一些迴路" + ("，或改用 CSV" if format == "xlsx" else "")) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    # ---------- 用電月報 ----------
    def month_report(month: str) -> dict:
        ms = monthly.months()
        if not ms:
            raise HTTPException(400, "還沒有用電資料，收集滿一天後就能產生月報")
        month = month or next((x["month"] for x in ms if x["done"]), ms[0]["month"])       # 沒指定就用最近一個已結束的月份
        if (r := monthly.report(month)) is None:
            raise HTTPException(400, "這個月沒有資料")
        return r | {"months": ms}

    @app.get("/api/monthly")
    def get_monthly(month: str = Query("", max_length=7)):
        return month_report(month)

    @app.post("/api/monthly/note")
    def monthly_note(b: ReportNote, request: Request):
        return change(monthly.save_note, b.month, b.text, who(request))

    def monthly_file(r: dict) -> tuple[str, bytes]:
        from .monthly_pdf import render
        with one_export:
            return f"{site.name}_用電月報_{r['month'].replace('-', '')}.pdf", render(site, r, ex.when(time.time()))

    app.state.mail = al.mail = mail = MonthlyMail(site, store, monthly, monthly_file, al.record)

    @app.get("/api/monthly/mail")
    def monthly_mail():
        return mail.status()

    @app.post("/api/monthly/mail")
    def monthly_mail_send(b: ReportMail, request: Request):
        try:
            return mail.send(b.month, person(request), b.only_me)
        except SendError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/report/monthly")
    def report_monthly(month: str = Query("", max_length=7), inline: bool = False):
        name, body = monthly_file(month_report(month))
        name = quote(name, safe="")
        return Response(body, media_type="application/pdf", headers={"Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{name}"})

    # ---------- 用電預測 ----------
    @app.get("/api/forecast")
    def forecast(key: str = "total"):
        return fc.report(known(key))

    @app.get("/api/report/forecast")
    def report_forecast(key: str = "total"):
        r = forecast(key)
        if not r["ready"]:
            raise HTTPException(400, r["why"])
        d = lambda v, n=1: None if v is None else round(v, n)
        day = lambda t: f"{ex.when(t):%Y-%m-%d}"
        m, k, c = r["month_kwh"], r.get("month_kw"), r["cost"]
        info = [["案場", site.name], ["對象", r["name"]], ["製作時間", f"{ex.when(r['now']):%Y-%m-%d %H:%M}"], ["整月用電預估（kWh）", d(m["total"])], ["可能範圍（kWh）", f"{m['lo']:,.0f} 到 {m['hi']:,.0f}"], ["這個月已用（kWh）", d(m["so_far"])],
                *([["這個月最高需量預估（kW）", d(k["likely"])], ["最高需量可能到（kW）", d(k["hi"])]] if k else []), *([["整月電費概估（元）", d(c["total"], 0)]] if c else []),
                ["算法", r["method"]], ["回頭驗證的平均誤差", f"{r['error']:.1%}（{r['checked']} 天）"], ["使用的完整資料", f"{r['have_days']} 天"], *[["注意", x] for x in r["warnings"]],
                ["說明", "可能範圍是過去的實際誤差，十次大約有八次落在裡面。" + ("已依氣溫調整，" if r["weather"]["days"] else "沒有考慮天氣，也") + "沒有考慮設備增減和活動。"], *([["資料來源", "試用模式的模擬資料，不是真實讀值"]] if site.demo else [])]
        kind = lambda x: "假日" if x["holiday"] else "上班日"
        rows = [[day(x["day"]), kind(x), d(x["kwh"]), d(x["lo"]), d(x["hi"]), d(x.get("kw")), d(x.get("kw_hi")), d(x.get("limit_kw")), {"bad": "很可能超約", "warn": "可能超約"}.get(x.get("risk"), "")] for x in r["days"]]
        past = [[day(x["day"]), kind(x), d(x["kwh"]), d(x["guess"]), None if x["kwh"] is None or x["guess"] is None else d(x["guess"] - x["kwh"])] for x in r["history"]]
        return send(chunks(write_xlsx([("預測", ["日期", "類型", "用電（kWh）", "最低可能", "最高可能", "最高需量（kW）", "需量可能到（kW）", "契約容量（kW）", "提醒"], rows),
                                       ("過去的預測和實際", ["日期", "類型", "實際（kWh）", "前一天的預測（kWh）", "相差（kWh）"], past), ("說明", None, info)])), f"用電預測_{ex.when(r['now']):%Y%m%d}", "xlsx")

    @app.get("/api/report/issues")
    def report_issues():
        r = an.issues()
        level = {"bad": "異常", "warn": "要查看", "info": "提醒"}
        rows = [[level[x["level"]], x["name"], x["area"], x["where"], x["title"], x["detail"], x["hint"], ""] for x in r["issues"]]
        info = ex.notes(r["from"], r["to"], [("檢查迴路數", r["checked"]), ("說明", "依最近一天的讀值自動判讀，改線前請先在現場確認。")])
        return send(chunks(write_xlsx([("異常迴路", ["程度", "迴路", "樓層", "線路與位址", "狀況", "讀值依據", "建議先查", "現場查修結果"], rows), ("說明", None, info)])), f"異常迴路_{ex.when(r['now']):%Y%m%d}", "xlsx")

    @app.get("/api/report/idle")
    def report_idle(days: int = Query(14, ge=1, le=366), h0: float = Query(None, ge=0, le=24), h1: float = Query(None, ge=0, le=24)):
        r = idle(days, h0, h1)
        d = lambda v, n=2: None if v is None else round(v, n)
        rows = [[x["name"], x["area"], x["category"], d(x["kwh"], 1), d(x["off_kwh"], 1), d(x["off_share"], 3), d(x["work_kw"]), d(x["night_kw"]), d(x["holiday_kw"]), d(x["deep_kw"]), d(x["ratio"], 3),
                 "下班後幾乎沒降" if x["flag"] else "", d(x["coverage"], 3)] for x in r["rows"]]
        info = ex.notes(r["from"], r["to"], [("上班時間", f"{r['hours'][0]:g} 點到 {r['hours'][1]:g} 點"), ("假日天數", r["holidays"]), ("說明", "非上班時段＝平日下班後加上假日全天。比例都是 0 到 1。用電量由 15 分鐘平均功率計算，和電表度數可能有小差異。"), *qa.notes(q.flow.counted, r["from"], r["to"])])
        head = ["迴路", "樓層", "分類", "總用電（kWh）", "非上班時段用電（kWh）", "非上班占比", "上班平均（kW）", "平日下班後平均（kW）", "假日平均（kW）", "半夜 0–5 點平均（kW）", "非上班／上班功率比", "提醒", "資料完整度"]
        return send(chunks(write_xlsx([("下班與假日用電", head, rows), ("說明", None, info)])), f"下班與假日用電_{days}天", "xlsx")

    @app.get("/api/report/compare")
    def report_compare(key: str, b0: int, b1: int, a0: int, a1: int, temp: str = ""):
        r = compare(key, b0, b1, a0, a1, temp)
        if r.get("error"):
            raise HTTPException(400, r["error"])
        name = q.key_name(key)
        day = lambda t: f"{ex.when(t):%Y-%m-%d}"
        info = [["案場", site.name], ["比較對象", name], ["改善前", f"{day(b0)} 到 {day(b1 - 1)}，採用 {r['before_days']} 天"], ["改善後", f"{day(a0)} 到 {day(a1 - 1)}，採用 {r['after_days']} 天"],
                ["沒有改善的話（推算，kWh）", round(r["baseline_kwh"], 1)], ["實際用電（kWh）", round(r["actual_kwh"], 1)], ["節省（kWh）", round(r["saved_kwh"], 1)],
                ["節省比例", f"{r['saved_ratio']:.1%}"], ["誤差（約 95% 信心）", f"±{r['error_kwh']:.1f} kWh"], ["減少碳排（kgCO₂e）", round(r["co2_kg"], 1)], ["推算方式", r["model"]],
                ["溫度來源", an.by[temp].name if temp else "未使用"], ["R²", round(r["r2"], 3)], ["推算誤差 CV(RMSE)", round(r["cv"], 3)], *[["注意", w] for w in r["warnings"]],
                *([["資料來源", "試用模式的模擬資料，不是真實讀值"]] if site.demo else [])]
        rows = [[day(p["day"]), "改善後" if p["after"] else "改善前", "假日" if p["holiday"] else "上班日", None if p["temp"] is None else round(p["temp"], 1), round(p["kwh"], 1), round(p["base"], 1)] for p in r["points"]]
        return send(chunks(write_xlsx([("結果", None, info), ("每日明細", ["日期", "期間", "類型", "平均氣溫（°C）", "實際（kWh）", "推算基準（kWh）"], rows), *([("期間內的事件", EVENT_HEAD, event_rows(r["events"]))] if r["events"] else [])])), f"節能前後比較_{name.replace('/', ' ')}", "xlsx")

    @app.get("/api/report/chiller")
    def report_chiller(plant: str = "", days: int = Query(14, ge=1, le=366)):
        r = chiller(plant, days)["report"]
        if r is None or r["total"] is None:
            raise HTTPException(400, r["warnings"][0] if r and r["warnings"] else "沒有設定冰水系統")
        d = lambda v, n=1: None if v is None else round(v, n)
        head = ["運轉時數", "主機用電（kWh）", "附屬設備用電（kWh）", "冷凍噸時（RTh）", "主機 kW/RT", "含附屬設備 kW/RT", "主機 COP"]
        line = lambda x: [x["hours"], d(x["kwh"]), d(x["aux_kwh"]), d(x["rth"]), d(x["kw_rt"], 3), d(x["system_kw_rt"], 3), d(x["cop"], 2)]
        m = r["total"]
        info = ex.notes(r["from"], r["to"], [("冰水系統", r["name"]), ("主機 kW/RT", d(m["kw_rt"], 3)), ("主機 COP", d(m["cop"], 2)), ("主機用電（kWh）", d(m["kwh"])), ("冷凍噸時（RTh）", d(m["rth"])),
                                             ("目標 kW/RT", r["target"] or "未設定"), ("達到目標可省（kWh）", d(r["saving_kwh"]) if r["target"] else "未設定"), ("平均溫差（°C）", d(r["dt_c"], 2)), ("低溫差時數", r["low_dt_h"]),
                                             ("額定冷凍噸", r["rated_rt"] or "未設定，負載率以期間最高值計算"), ("資料完整度", f"{r['coverage']:.0%}"), *[("注意", x) for x in r["warnings"]],
                                             ("計算方式", "冷凍能力＝水流量（L/s）× 4.186 × 回水與出水溫差；1 RT＝3.517 kW。效率用總用電除以總冷凍噸時。")])
        return send(chunks(write_xlsx([("每日效率", ["日期", *head], [[f"{ex.when(x['day']):%Y-%m-%d}", *line(x)] for x in r["days"]]),
                                       ("各負載率", ["負載率", *head], [[f"{x['lo']}% 以上" if x["lo"] == 90 else f"{x['lo']}–{x['lo'] + 10}%", *line(x)] for x in r["bins"]]), ("說明", None, info)])), f"空調效率_{r['name']}_{days}天", "xlsx")

    @app.get("/api/report/cost")
    def report_cost(month: str = Query(..., pattern=r"^\d{4}-\d\d$"), plan: str = "", contract: float | None = Query(None, gt=0, le=1e6)):
        r, m = cost(plan, contract), money.month(month, plan, contract, 3000)      # 一個月最多 2,976 格，全部列出
        if m is None:
            raise HTTPException(400, "這個月沒有資料")
        d = lambda v, n=0: None if v is None else round(v, n)
        at = lambda t: None if t is None else ex.when(t)
        ps = r["periods"]
        head = ["月份", "狀態", *[f"{n}度數" for n in ps.values()], "總度數", *[f"{n}最高需量（kW）" for n in ps.values()], "最高需量（kW）", "發生時間", "基本電費", "流動電費", "平均功率因數", "功率因數調整", "超約附加費", "合計（元）", "平均每度（元）", "資料完整度"]
        rows = [[x["month"], "完整月份" if x["done"] and x["whole"] else "未滿一個月", *[d(x["period_kwh"].get(k)) for k in ps], d(x["kwh"]), *[d(x["peaks"].get(k), 1) for k in ps], d(x["max_kw"], 1), at(x["max_at"]),
                 d(x["basic"]), d(x["energy"]), d(x["pf"], 3), d(x["pf_adjust"]), d(x["over_cost"]), d(x["total"]), d(x["per_kwh"], 2), d(x["coverage"], 3)] for x in r["months"]]
        a = r["advice"]
        used = m["contract_kw"] or (a and a["best_kw"])
        info = ex.notes(m["from"], m["to"], [("電價", m["plan_name"]), ("單價", f"台電 {m['rates_from']}起的公告單價，含營業稅" if m["rates_from"] else "依案場設定檔"), ("經常契約容量（kW）", used),
                                             *[("依月份的設定", f"{x['month']} 和 {x['change_vs']} 不同：{x['change']}" if x["change_vs"] else f"{x['month']} 起{x['change']}") for x in r["months"] if x["change"]],
                                             *([("建議契約容量（kW）", a["best_kw"]), ("建議依據", f"用 {len(a['used'])} 個月的需量試算：{'、'.join(a['used'])}"), *[("注意", x) for x in a["notes"]]] if a else []),
                                             *[("注意", x) for x in r["warnings"]], ("說明", "由電表讀值試算，和台電帳單會有差異，實際金額以帳單為準。"), *qa.notes(q.total_circuits, m["from"], m["to"])])
        items = [[x["name"], x["area"], x["category"], *[d(x["period_kwh"][k], 1) for k in m["periods"]], d(x["kwh"], 1), d(x["cost"])] for x in m["rows"]]
        over = [[at(x["t"]), PERIODS[x["period"]], d(x["kw"], 1), d(x["limit"], 1), d(x["kw"] - x["limit"], 1)] for x in m["over"]]
        curve = [[k, d(v)] for k, v in a["curve"]] if a else []
        return send(chunks(write_xlsx([("每月電費", head, rows), (f"{month} 各迴路", ["迴路", "樓層", "分類", *[f"{n}度數" for n in m["periods"].values()], "總度數", "流動電費（元）"], items),
                                       (f"{month} 超約時刻", ["時間", "時段", "需量（kW）", "可用容量（kW）", "超出（kW）"], over), ("契約容量試算", ["經常契約容量（kW）", "基本電費加超約附加費（元）"], curve), ("說明", None, info)])), f"電費試算_{month}", "xlsx")

    # ---------- 儀表板 ----------
    app.include_router(boards_router(boards, figures, al, ex, send, chunks, write_xlsx))

    # 金鑰檔、帳號檔和資料庫放一起，更新版本時會跟著資料一起搬
    app.include_router(make_router(q, keys or Keys(Path(store.path).parent), an.issues))

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    app.mount("/", StaticFiles(directory=WEB), name="web")
    return app
