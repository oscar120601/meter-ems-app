"""匯出 Excel 與 CSV。"""
from __future__ import annotations

import csv
import io
import tempfile
import time
from datetime import datetime, timedelta, timezone

from .config import Circuit
from .queries import Queries
from .quantities import QUANTITIES
from .store import B15

XLSX_CELLS = 600_000
CSV_CELLS = 5_000_000
RAW = 0
BUCKETS = {RAW: "每筆原始讀值", 60: "每 1 分鐘", 300: "每 5 分鐘", 900: "每 15 分鐘", 3600: "每小時", 86400: "每天"}


class TooBig(ValueError):
    pass


def safe(v):
    """避免名稱被試算表當成公式。"""
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


class Exporter:
    def __init__(self, q: Queries, fixes=None):
        self.fixes, self.q, self.site, self.store = fixes, q, q.site, q.store
        self.tz = timezone(timedelta(hours=self.site.utc_offset_h))

    def when(self, t: float) -> datetime:
        return datetime.fromtimestamp(t, self.tz).replace(tzinfo=None)

    def table(self, circuits: list[Circuit], quantities: list[str], t0: int, t1: int, bucket: int, limit: int, agg: str = "avg"):
        """回傳 (欄位名稱, 逐列產生器)。"""
        pids = [(c, q) for c in circuits for q in quantities if q in c.points]
        if not pids:
            raise ValueError("選到的迴路沒有這些量測項目")
        if bucket == RAW:
            pids = [(c, q) for c, q in pids if c.role != "virtual"]
            if not pids:
                raise ValueError("虛擬點位是算出來的，沒有原始讀值，請改選 1 分鐘以上的間隔")
            n = self.store.count_raw([f"{c.id}:{q}" for c, q in pids], t0, t1)
            if n * 7 > limit:
                raise TooBig(f"原始讀值有 {n:,} 筆")
            return ["時間", "迴路", "樓層", "量測項目", "數值", "單位", "修正"], self._raw(pids, t0, t1)
        times = range((t0 + self.q.off) // bucket * bucket - self.q.off, t1, bucket)
        if len(times) > 1 and times[-1] + bucket > time.time():
            times = times[:-1]                      # 還沒結束的那一格數字會偏低，不匯出
        width = 1 + sum(2 if QUANTITIES[q].counter and c.role != "virtual" else 3 if agg == "band" else 1 for c, q in pids)
        if len(times) * width > limit:
            raise TooBig(f"有 {len(times):,} 列 × {width:,} 欄")
        head, cols = ["時間"], []
        if agg == "demand" and bucket < B15:
            raise ValueError("最大 15 分鐘平均要用 15 分鐘以上的間隔")
        split = lambda want: [f"{c.id}:{q}" for c, q in pids if (agg != "avg" and not QUANTITIES[q].counter and (agg != "demand" or q == "power_kw")) == want]
        avgs = self.store.series(split(False), t0, t1, bucket, self.q.off) | self.q.reduced(split(True), t0, t1, bucket, agg)
        names = {"avg": "", "max": "最大", "min": "最小", "last": "最後一筆", "demand": "最大 15 分鐘平均", "band": "平均"}
        ends = self.store.lasts([f"{c.id}:{q}" for c, q in pids if QUANTITIES[q].counter and c.role != "virtual"], t0, t1, bucket, self.q.off)
        used = self.store.energy_buckets([f"{c.id}:{q}" for c, q in pids if QUANTITIES[q].counter], t0, t1, bucket, self.q.off)
        for c, q in pids:
            m, k = QUANTITIES[q], f"{c.id}:{q}"
            unit = f"（{m.unit}）" if m.unit else ""
            if m.counter:                           # 度數取該時段最後的讀數，另外列出這段用了多少
                if c.role != "virtual":             # 虛擬點位沒有自己的讀數
                    head.append(f"{c.point_name(q)}讀數{unit}")
                    cols.append((ends[k], 2))
                head.append(f"{c.name} {m.use}{unit}" if not c.labels.get(q, ("", ""))[1] else f"{c.point_name(q)} {m.use}{unit}")
                cols.append(({t: v[0] for t, v in used.get(k, {}).items()}, 3))
            else:
                use = names[agg] if agg != "demand" or q == "power_kw" else ""
                head.append(f"{c.point_name(q)}{use and ' ' + use}{unit}")
                cols.append(({t: v[0] for t, v in avgs[k].items()}, 3))
                if agg == "band":
                    head += [f"{c.point_name(q)} 最小{unit}", f"{c.point_name(q)} 最大{unit}"]
                    cols += [({t: v[1] for t, v in avgs[k].items()}, 3), ({t: v[2] for t, v in avgs[k].items()}, 3)]

        def rows():
            for t in times:
                r = [round(s[t], d) if t in s else None for s, d in cols]
                if any(v is not None for v in r):
                    yield [self.when(t), *r]
        return head, rows()

    def _raw(self, pids, t0, t1):
        for c, q in pids:
            m = QUANTITIES[q]
            fixed = self.fixes.marks([f"{c.id}:{q}"], t0, t1, RAW, 0).get(f"{c.id}:{q}", {}) if self.fixes else {}
            for t, v in self.store.raw(f"{c.id}:{q}", t0, t1):
                yield [self.when(t), c.name, c.area, m.name, round(v, 4), m.unit, "已修正" if t in fixed else ""]

    def notes(self, t0: int, t1: int, extra: list[tuple[str, object]] = ()) -> list[list]:
        return [["案場", self.site.name], ["期間", f"{self.when(t0):%Y-%m-%d %H:%M} 到 {self.when(t1):%Y-%m-%d %H:%M}"],
                ["時區", f"UTC{self.site.utc_offset_h:+g}"], ["匯出時間", f"{self.when(time.time()):%Y-%m-%d %H:%M}"],
                *([["資料來源", "試用模式的模擬資料，不是真實讀值"]] if self.site.demo else []), *map(list, extra)]


def write_csv(head, rows):
    """逐段產生 CSV，用 UTF-8 BOM，Excel 直接開不會亂碼。"""
    buf = io.StringIO()
    w = csv.writer(buf)
    buf.write("\ufeff")
    w.writerow([safe(h) for h in head])
    for i, r in enumerate(rows):
        w.writerow([f"{v:%Y-%m-%d %H:%M:%S}" if isinstance(v, datetime) else safe(v) for v in r])
        if i % 1000 == 0:
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate()
    yield buf.getvalue()


def write_xlsx(sheets: list[tuple[str, list | None, object]]):
    """sheets：[(名稱, 標題列或 None, 資料列)]。回傳已寫好的暫存檔。"""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = Workbook(write_only=True)
    fill, bold, wrap = PatternFill("solid", fgColor="0067B1"), Font(bold=True, color="FFFFFF"), Alignment(wrap_text=True, vertical="center")
    for name, head, rows in sheets:
        ws = wb.create_sheet(name)
        if head:
            ws.freeze_panes = "B2"
            for i, h in enumerate(head, 1):
                ws.column_dimensions[get_column_letter(i)].width = 18 if h == "時間" else min(60, max(12, 2 * len(str(h)) if len(sheets) > 1 and name != "資料" else 16))
            cells = []
            for h in head:
                c = WriteOnlyCell(ws, value=safe(h))
                c.font, c.fill, c.alignment = bold, fill, wrap
                cells.append(c)
            ws.append(cells)
        else:
            ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 18, 90
        for r in rows:
            out = []
            for v in r:
                if isinstance(v, datetime):
                    v = WriteOnlyCell(ws, value=v)
                    v.number_format = "yyyy-mm-dd hh:mm:ss" if v.value.second else "yyyy-mm-dd hh:mm"
                out.append(safe(v))
            ws.append(out)
        if head:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(head))}1"
    f = tempfile.SpooledTemporaryFile(max_size=20_000_000)
    wb.save(f)
    f.seek(0)
    return f
