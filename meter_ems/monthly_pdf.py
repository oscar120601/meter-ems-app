"""把用電月報畫成 A4 的 PDF。字型一起打包，收到的人不必安裝中文字型。"""
from __future__ import annotations

import io
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from .quality import percent

FONTS = Path(__file__).parent / "fonts"
REG, BOLD = "EMS", "EMS-Bold"
W, H = A4
L, R, TOP, BOTTOM = 44, W - 44, H - 74, 54
INK, MUTED, LINE, SOFT = HexColor("#1b2430"), HexColor("#5b6675"), HexColor("#d5dbe3"), HexColor("#f2f5f9")
BLUE, PALE, WARN = HexColor("#0067b1"), HexColor("#9cc3e4"), HexColor("#b3261e")
NO_START = "，。、；：！？）」』％%)]}…"       # 不放在一行的開頭
_lock = threading.Lock()


def _fonts() -> None:
    with _lock:
        if REG not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(BOLD, str(FONTS / "NotoSansTC-Bold.ttf")))
            pdfmetrics.registerFont(TTFont(REG, str(FONTS / "NotoSansTC-Regular.ttf")))


def width(s: str, size: float, font: str = REG) -> float:
    return pdfmetrics.stringWidth(s, font, size)


def wrap(text: str, size: float, room: float, font: str = REG) -> list[str]:
    """中文逐字換行，英文和數字整串不拆開。"""
    out = []
    for para in str(text).splitlines() or [""]:
        line = ""
        for word in re.findall(r"[!-~]+|\s+|.", para):
            parts = [word] if width(word, size, font) <= room else list(word)
            for w in parts:
                if line and width(line + w, size, font) > room and w not in NO_START:
                    out.append(line.rstrip())
                    line = w.lstrip()
                else:
                    line += w
        out.append(line.rstrip())
    return out


def fit(s: str, size: float, room: float, font: str = REG) -> str:
    s = " ".join(str(s).split())
    if width(s, size, font) <= room:
        return s
    while s and width(s + "…", size, font) > room:
        s = s[:-1]
    return s + "…"


def nice(top: float) -> float:
    """座標軸的刻度間隔，大約 4 格。"""
    if top <= 0:
        return 1
    raw = top / 4
    p = 10 ** len(str(int(raw))) / 10 if raw >= 1 else 1
    while p > raw:
        p /= 10
    return next(k * p for k in (1, 2, 2.5, 5, 10) if k * p >= raw)


def change(v: float | None) -> str:
    return "—" if v is None else "持平" if abs(v) < .005 else f"{'▲ 多' if v > 0 else '▼ 少'} {abs(v):.1%}"


class Page:
    def __init__(self, site, r, made: datetime):
        _fonts()
        self.buf = io.BytesIO()
        self.site, self.r, self.made = site, r, made
        self.tz = timezone(timedelta(hours=site.utc_offset_h))
        self.month = f"{r['month'][:4]} 年 {int(r['month'][5:])} 月"
        self.c = Canvas(self.buf, pagesize=A4, pageCompression=1)
        self.c.setTitle(f"{site.name} {self.month}用電月報")
        self.c.setAuthor(site.report_by or site.title)
        self.n = 0
        self.new()

    def at(self, t: float) -> datetime:
        return datetime.fromtimestamp(t, self.tz)

    # ---------------------------------------------------------------- 頁面與文字
    def new(self) -> None:
        if self.n:
            self.c.showPage()
        self.n += 1
        c = self.c
        self.text(L, H - 40, fit(self.site.name, 9, 300), 9, MUTED)
        self.text(R, H - 40, f"{self.month}用電月報", 9, MUTED, right=True)
        c.setStrokeColor(LINE)
        c.setLineWidth(.7)
        c.line(L, H - 48, R, H - 48)
        self.text(L, 32, "試用模式的模擬資料，不是真實讀值" if self.site.demo else fit(self.site.report_by, 9, 380), 9, WARN if self.site.demo else MUTED)
        self.text(R, 32, f"第 {self.n} 頁", 9, MUTED, right=True)
        self.y = TOP

    def need(self, h: float) -> None:
        if self.y - h < BOTTOM:
            self.new()

    def text(self, x, y, s, size=10, color=INK, font=REG, right=False, center=False) -> None:
        self.c.setFont(font, size)
        self.c.setFillColor(color)
        (self.c.drawRightString if right else self.c.drawCentredString if center else self.c.drawString)(x, y, str(s))

    def para(self, s, size=10, color=INK, x=L, room=None, gap=1.55) -> None:
        for line in wrap(s, size, (R - x) if room is None else room):
            self.need(size * gap)
            self.y -= size * gap
            self.text(x, self.y, line, size, color)

    def head(self, s, sub="", keep=90) -> None:
        """段落標題；keep 是標題下面至少要留多少空間，避免標題單獨留在頁尾。"""
        self.need(keep + 34)
        self.y -= 32 if self.y < TOP - 1 else 14
        self.text(L, self.y, s, 14, INK, BOLD)
        if sub:
            self.text(R, self.y, sub, 9, MUTED, right=True)
        self.y -= 8

    # ---------------------------------------------------------------- 表格與圖
    def table(self, cols, rows, size=9.5) -> None:
        """cols：[(標題, 寬, 靠右)]。"""
        h = size * 2.05

        def top():
            self.y -= h
            self.c.setFillColor(SOFT)
            self.c.rect(L, self.y - h * .3, R - L, h, stroke=0, fill=1)
            x = L
            for t, w, right in cols:
                self.text(x + w - 6 if right else x + 6, self.y, t, size - .5, MUTED, right=right)
                x += w
        self.need(h * 2)
        top()
        for row in rows:
            if self.y - h * 1.3 < BOTTOM:
                self.new()
                top()
            self.y -= h
            x = L
            for (t, w, right), v in zip(cols, row):
                v, color = v if isinstance(v, tuple) else (v, INK)
                if isinstance(v, float):                    # 占比畫成橫條
                    self.c.setFillColor(BLUE)
                    self.c.rect(x + 6, self.y - 1, max(.5, (w - 12) * min(1, max(0, v))), 7, stroke=0, fill=1)
                else:
                    self.text(x + w - 6 if right else x + 6, self.y, fit(v, size, w - 10), size, color, right=right)
                x += w
            self.c.setStrokeColor(LINE)
            self.c.setLineWidth(.5)
            self.c.line(L, self.y - h * .3, R, self.y - h * .3)
        self.y -= h * .3

    def bars(self, vals, light, unit, h=140, line=None) -> None:
        """每天一根直條。vals：[(日, 數值或 None)]；light：那天用淺色。line：(數值, 說明)。"""
        self.need(h + 24)
        x0, x1, y0 = L + 42, R, self.y - h
        top = max([v for _, v in vals if v is not None] + ([line[0]] if line else []) + [0])
        step = nice(top * 1.04)
        full = step * max(1, -(-top * 1.04 // step))
        Y = lambda v: y0 + v / full * (h - 22)
        c = self.c
        self.text(L, self.y - 10, unit, 8.5, MUTED)
        k = 0
        while k * step <= full * 1.001:
            c.setStrokeColor(LINE)
            c.setLineWidth(.5)
            c.line(x0, Y(k * step), x1, Y(k * step))
            self.text(x0 - 6, Y(k * step) - 3, f"{k * step:,.{0 if step >= 1 and step == int(step) else 1}f}", 8, MUTED, right=True)
            k += 1
        w = (x1 - x0) / len(vals)
        for i, (d, v) in enumerate(vals):
            if v is not None and v > 0:
                c.setFillColor(PALE if light(i) else BLUE)
                c.rect(x0 + i * w + w * .14, y0, w * .72, max(.6, Y(v) - y0), stroke=0, fill=1)
            if d == 1 or d % 5 == 0:
                self.text(x0 + (i + .5) * w, y0 - 11, d, 8, MUTED, center=True)
        if line:
            c.setStrokeColor(WARN)
            c.setLineWidth(1)
            c.setDash(4, 3)
            c.line(x0, Y(line[0]), x1, Y(line[0]))
            c.setDash()
            self.text(x1, Y(line[0]) + 4, line[1], 8.5, WARN, right=True)
        self.y = y0 - 16

    def legend(self, items) -> None:
        self.y -= 14
        x = L + 42
        for color, s in items:
            if color:
                self.c.setFillColor(color)
                self.c.rect(x, self.y, 8, 8, stroke=0, fill=1)
                x += 12
            self.text(x, self.y, s, 8.5, MUTED)
            x += width(s, 8.5) + 16

    def tiles(self, items) -> None:
        """重點數字，一列最多三格，不滿三格就放寬。"""
        h = 70
        for i in range(0, len(items), 3):
            self.need(h + 10)
            row = items[i:i + 3]
            w = (R - L - 10 * (len(row) - 1)) / len(row)
            for k, (name, v, unit, sub, warn) in enumerate(row):
                x = L + k * (w + 10)
                self.c.setFillColor(SOFT)
                self.c.roundRect(x, self.y - h, w, h, 5, stroke=0, fill=1)
                self.text(x + 11, self.y - 17, name, 9, MUTED)
                sz = 20
                while sz > 12 and width(v, sz, BOLD) + (4 + width(unit, 9.5) if unit else 0) > w - 22:
                    sz -= 1
                self.text(x + 11, self.y - 41, v, sz, WARN if warn else INK, BOLD)
                if unit:
                    self.text(x + 15 + width(v, sz, BOLD), self.y - 41, unit, 9.5, MUTED)
                self.text(x + 11, self.y - 58, fit(sub, 8.5, w - 18), 8.5, MUTED)
            self.y -= h + 10


def render(site, r, made: datetime) -> bytes:
    p = Page(site, r, made)
    c = p.c
    end = p.at(r["end"] - 1)
    start = p.at(r["start"])

    # ---------------------------------------------------------------- 第一頁：摘要
    p.y = H - 90
    p.text(L, p.y, fit(f"{p.month}用電月報", 24, R - L, BOLD), 24, BLUE, BOLD)
    p.y -= 22
    p.text(L, p.y, fit(site.name, 13, R - L, BOLD), 13, INK, BOLD)
    p.y -= 17
    p.text(L, p.y, f"資料期間 {start:%Y/%m/%d} 到 {end:%Y/%m/%d}{'' if r['done'] else '（未滿一個月）'}　製作日期 {made:%Y/%m/%d}", 9.5, MUTED)
    p.y -= 16
    d, cost, qa = r["demand"], r["cost"], r["quality"]
    prev = r["prev"]
    tiles = [("用電量", f"{r['kwh']:,.0f}", "kWh", f"平均每天 {r['per_day']:,.0f} kWh", False),
             ("和上個月比", "—" if not prev else "持平" if abs(prev["change"]) < .005 else f"{prev['change']:+.1%}", "", "以平均每天用電比較" if prev else "這個月還沒結束，先不比較" if not r["done"] else "沒有兩個完整的月份可以比", False)]
    if d:
        tiles.append(("最高需量", f"{d['kw']:,.0f}", "kW", f"{p.at(d['at']):%m/%d %H:%M}" + (f"，契約容量的 {d['ratio']:.0%}" if d["ratio"] else ""), bool(d["over_count"])))
    if cost:
        tiles.append(("電費試算", f"{cost['total']:,.0f}", "元", f"平均每度 {cost['per_kwh']:.2f} 元，以台電帳單為準" if cost["per_kwh"] else "以台電帳單為準", False))
    eui = r.get("eui")
    if eui:
        area = f"{eui['floor_m2']:,.0f}" if eui["floor_m2"] == int(eui["floor_m2"]) else f"{eui['floor_m2']:,.2f}"
        if eui["note"] == "missing":
            sub = f"缺 {'、'.join(eui['missing'][:2])}{' 等' if len(eui['missing']) > 2 else ''}資料"
        elif eui["note"] == "partial":
            sub = f"面積 {area} m²，到目前為止"
        elif eui["note"] == "from_day":
            sub = f"面積 {area} m²，從 {eui['start_day']} 日開始"
        else:
            sub = f"面積 {area} m²"
        tiles.append(("每平方公尺用電", "—" if eui["month"] is None else f"{eui['month']:,.2f}", "" if eui["month"] is None else "kWh/m²", sub, eui["note"] == "missing"))
    tiles.append(("碳排放量", f"{r['co2_kg'] / 1000:,.2f}", "公噸", f"每度 {r['carbon_factor']:g} 公斤 CO2e", False))
    rate = qa["rate"]
    tiles.append(("資料完整率", "—" if rate is None else percent(rate), "", f"{qa['circuits']} 個電表平均，見最後一節", rate is not None and rate < .95))
    p.tiles(tiles)
    if eui:
        area = f"{eui['floor_m2']:,.0f}" if eui["floor_m2"] == int(eui["floor_m2"]) else f"{eui['floor_m2']:,.2f}"
        if eui["rolling12"] is not None:
            p.para(f"最近 12 個月每平方公尺用電：{eui['rolling12']:,.2f} kWh/m²（{eui['from_ym']}–{eui['to_ym']}，面積 {area} m²）", 9.5, INK)
        else:
            p.para(f"最近 12 個月每平方公尺用電：要連續 12 個月資料完整才能計算，目前有 {eui['complete_months']} 個月", 9.5, MUTED)

    p.head("本月重點", keep=60)
    for x in r["points"]:
        lines = wrap(x["text"], 10.5, R - L - 14)
        p.need(len(lines) * 17)
        c.setFillColor(WARN if x["warn"] else BLUE)
        c.circle(L + 4, p.y - 13, 2.2, stroke=0, fill=1)
        for s in lines:
            p.y -= 17
            p.text(L + 14, p.y, s, 10.5, WARN if x["warn"] else INK)

    if r["note"]["text"]:
        p.head("說明與建議", keep=40)
        p.para(r["note"]["text"], 10.5, gap=1.65)

    days = r["daily"]
    p.head("每天用電量", keep=170)
    p.bars([(p.at(x["day"]).day, x["kwh"]) for x in days], lambda i: days[i]["holiday"], "kWh")
    blank = sum(x["kwh"] is None and r["start"] <= x["day"] and x["day"] + 86400 <= r["end"] for x in days)
    p.legend([(BLUE, "上班日"), (PALE, "假日"), *([(None, f"有 {blank} 天資料不足，沒有畫出來")] if blank else [])])

    # ---------------------------------------------------------------- 用在哪裡
    def split(title, xs, name):
        diff = any(x["change"] is not None for x in xs)         # 沒有東西可以比，就不留一整欄空白
        p.head(title, "變化是和上個月比平均每天用電" if diff else "", keep=min(150, 24 + 20 * len(xs)))
        p.table([(name, 150, False), ("用電量 kWh", 90, True), ("占比", 52, True), ("", R - L - 292 - 82 * diff, False), *([("變化", 82, True)] if diff else [])],
                [[x["name"], f"{x['kwh']:,.0f}", "—" if x["share"] is None else f"{x['share']:.1%}", float(x["share"] or 0), *([change(x["change"])] if diff else [])] for x in xs])
    rest = r["rest_kwh"]
    if len(r["categories"]) > 1:
        xs = list(r["categories"])
        if rest is not None and rest > 0:
            xs.append({"name": "未計量", "kwh": rest, "share": rest / r["kwh"] if r["kwh"] else None, "change": None})
        split("用電類別", xs, "類別")
        if xs[-1]["name"] == "未計量":
            p.para("未計量是總表減掉所有分路，也就是沒有裝分電表的迴路和線路損失。", 8.5, MUTED)
    if len(r["places"]) > 1:
        split("用電位置", r["places"], "位置")
    if len(r["circuits"]) > 1:
        p.head("用電最多的迴路", f"共 {r['circuit_count']} 個迴路，列出前 {len(r['circuits'])} 個", keep=110)
        diff = any(x["change"] is not None for x in r["circuits"])
        p.table([("迴路", R - L - 280 - 74 * diff, False), ("位置", 92, False), ("類別", 62, False), ("用電量 kWh", 78, True), ("占比", 48, True), *([("變化", 74, True)] if diff else [])],
                [[x["name"], x["area"], x["category"], f"{x['kwh']:,.0f}", "—" if x["share"] is None else f"{x['share']:.1%}", *([change(x["change"])] if diff else [])] for x in r["circuits"]], 9)

    # ---------------------------------------------------------------- 需量、電費
    if d:
        p.head("每天最高需量", "15 分鐘平均功率", keep=190)
        by = {p.at(t).day: v for t, v in d["days"]}
        ck = d["contract_kw"]
        p.bars([(p.at(x["day"]).day, by.get(p.at(x["day"]).day)) for x in days], lambda i: days[i]["holiday"], "kW", 130, (ck, f"契約容量 {ck:,.0f} kW") if ck else None)
        if d["over_count"]:
            p.para(f"有 {d['over_days']} 天、共 {d['over_count']} 個 15 分鐘超過契約容量。", 10, WARN)
        if d["who"]:
            p.para(f"最高需量發生時，用電最多的迴路：{'、'.join('%s %.0f kW' % (x['name'], x['kw']) for x in d['who'])}。", 9.5)
    if cost:
        p.head("電費試算", cost["plan_name"], keep=150)
        rows = [["基本電費", f"{cost['basic']:,.0f}", ""], ["流動電費", f"{cost['energy']:,.0f}", "，".join(f"{cost['periods'][k]} {v:,.0f} kWh" for k, v in cost["period_kwh"].items() if v >= .5)],
                ["超約附加費", (f"{cost['over_cost']:,.0f}", WARN if cost["over_cost"] else INK), ""]]
        if cost["pf"] is not None:
            rows.append(["功率因數調整", f"{cost['pf_adjust']:,.0f}", f"平均功率因數 {cost['pf']:.0%}"])
        p.table([("項目", 100, False), ("金額（元）", 90, True), ("說明", R - L - 190, False)], [*rows, ["合計", f"{cost['total']:,.0f}", ""]])
        p.para(("單價依台電 " + cost["rates_from"] + "起的公告，含營業稅。" if cost["rates_from"] else "單價依案場設定。") + "這是用電表讀值試算的金額，計費期間和台電帳單不一定相同，實際以帳單為準。"
               + (f"其中 {cost['guess_kwh']:,.0f} kWh 是斷線恢復後補回的度數，不知道實際時段，已平均分攤到斷線期間。" if cost["guess_kwh"] >= 1 else ""), 8.5, MUTED)

    # ---------------------------------------------------------------- 下班用電、空調、事件
    if r["idle"] and r["idle"]["top"]:
        x = r["idle"]
        p.head("下班後幾乎沒有降低的迴路", f"上班時間以 {x['hours'][0]:g} 點到 {x['hours'][1]:g} 點計算", keep=80)
        p.table([("迴路", 220, False), ("位置", 140, False), ("下班後和假日用電 kWh", R - L - 360, True)], [[a["name"], a["area"], f"{a['off_kwh']:,.0f}"] for a in x["top"]])
        p.para("需要整天運轉的設備屬於正常，其他可以檢查是否忘了關或沒有設定時程。", 8.5, MUTED)
    if r["chillers"]:
        p.head("空調主機效率", "kW/RT 越低越省電", keep=70)
        p.table([("系統", 140, False), ("主機 kW/RT", 76, True), ("含附屬 kW/RT", 86, True), ("目標", 56, True), ("供應冷量 RTh", 82, True), ("運轉時數", R - L - 440, True)],
                [[x["name"], (f"{x['kw_rt']:.2f}", WARN if x["target"] and x["kw_rt"] > x["target"] * 1.02 else INK), "—" if x["system_kw_rt"] is None else f"{x['system_kw_rt']:.2f}", f"{x['target']:.2f}" if x["target"] else "—", f"{x['rth']:,.0f}", f"{x['run_h']:,.0f}"] for x in r["chillers"]])
        if part := [f"{x['name']} {percent(x['coverage'])}" for x in r["chillers"] if x["coverage"] < .95]:
            p.para(f"用電、水流量和溫度同時有資料的時間才能計算，這個月只有：{'、'.join(part)}。", 8.5, MUTED)
    if r["events"]:
        p.head("這個月的事件", keep=60)
        p.table([("時間", 92, False), ("類型", 62, False), ("事件", 170, False), ("對象", 90, False), ("備註", R - L - 414, False)],
                [[f"{p.at(x['from']):%m/%d %H:%M}", x["kind_name"], x["title"], x["where"], x["note"]] for x in r["events"][:30]], 9)
        if len(r["events"]) > 30:
            p.para(f"另外還有 {len(r['events']) - 30} 筆沒有列出。", 8.5, MUTED)

    # ---------------------------------------------------------------- 資料完整率
    p.head("資料完整率", keep=90)
    p.para("沒有讀到用電資料，無法計算完整率。" if rate is None else f"{qa['circuits']} 個電表平均 {percent(rate)}。" + ("每個電表都在 95% 以上。" if not qa["low"] and not qa["none"] else ""), 10.5)
    if qa["low"]:
        p.y -= 4
        p.table([("低於 95% 的電表", 260, False), ("完整率", 90, True), ("缺少的時間", R - L - 350, True)], [[x["name"], percent(x["rate"]), f"{x['missing_s'] / 3600:,.1f} 小時"] for x in qa["low"][:15]])
        if len(qa["low"]) > 15:
            p.para(f"另外還有 {len(qa['low']) - 15} 個電表低於 95%。", 8.5, MUTED)
    if qa["none"]:
        p.para(f"整個月沒有資料的電表：{'、'.join(qa['none'][:15])}{'等 %d 個' % len(qa['none']) if len(qa['none']) > 15 else ''}。", 10, WARN)
    if qa["fixes"]:
        p.para(f"這個月有 {qa['fixes']} 批異常數值經過人工修正，原始值和修正原因都有保留。", 10)
    p.y -= 4
    p.para("完整率是有讀到資料的 15 分鐘格數，除以應有的格數。缺資料的時段不會當成 0；電表有累計度數時，斷線期間的用電量會在恢復後補回總量，但那幾天的每日用電和需量可能看不到。"
           + ("案場沒有總表，用電量是各分路相加，沒裝電表的負載沒有算到。" if r["from_branches"] else ""), 8.5, MUTED)
    c.save()
    return p.buf.getvalue()
