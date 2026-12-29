"""給 Power BI、Grafana、Excel 等外部軟體取數據的唯讀 API（/api/v1），要帶金鑰。

金鑰只在建立時顯示一次，檔案裡只存雜湊值；停用後不必重新啟動，下一個請求就會被拒絕。
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from .export import safe
from .files import write_text
from .quantities import QUANTITIES
from .queries import Queries

KEY_FILE = "api_keys.json"
MAX_ROWS = 200_000
BUCKETS = (60, 300, 900, 1800, 3600, 86400)


class Keys:
    def __init__(self, folder: str | Path):
        self.path = Path(folder) / KEY_FILE
        self.lock = threading.Lock()
        self._stamp, self._hashes = None, []

    def load(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            keys = json.loads(self.path.read_text(encoding="utf-8"))
            if all(isinstance(k["name"], str) and isinstance(k["hash"], str) for k in keys):
                return keys
        except (ValueError, KeyError, TypeError):
            pass
        raise ValueError(f"{self.path} 的內容壞了，請刪除這個檔案後重新建立金鑰")

    def _save(self, keys: list[dict]) -> None:
        write_text(self.path, json.dumps(keys, ensure_ascii=False, indent=1), private=True)

    def add(self, name: str) -> str:
        keys = self.load()
        if any(k["name"] == name for k in keys):
            raise ValueError(f"已經有叫「{name}」的金鑰，請換個名稱，或先停用舊的")
        key = "ems_" + secrets.token_urlsafe(32)
        self._save([*keys, {"name": name, "hash": _hash(key), "created": time.strftime("%Y-%m-%d %H:%M")}])
        return key

    def remove(self, name: str) -> bool:
        keys = self.load()
        left = [k for k in keys if k["name"] != name]
        if len(left) == len(keys):
            return False
        self._save(left)
        return True

    def ok(self, key: str) -> bool:
        with self.lock:
            try:
                s = self.path.stat()
                stamp = (s.st_mtime_ns, s.st_size, s.st_ino)
            except OSError:
                stamp = None
            if stamp != self._stamp:
                try:
                    self._hashes = [k["hash"] for k in self.load()]
                except (ValueError, OSError):       # 檔案壞了就全部拒絕，不放行
                    self._hashes = []
                self._stamp = stamp
            hashes = self._hashes
        h = _hash(key)
        return any([hmac.compare_digest(h, x) for x in hashes])


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def parse_time(s: str, off_h: float) -> int:
    """2026-12-25、2026-12-25T08:00、有時區的 ISO 時間，或 Unix 秒／毫秒。沒寫時區就當案場時間。"""
    if re.fullmatch(r"\d{9,13}", s):
        return int(s) // (1000 if len(s) >= 12 else 1)
    try:
        d = datetime.fromisoformat(s.replace(" ", "+") if re.search(r"T.* \d\d:\d\d$", s) else s)     # 網址裡的 + 會變成空格
        return int((d if d.tzinfo else d.replace(tzinfo=timezone(timedelta(hours=off_h)))).timestamp())
    except (ValueError, OverflowError):
        raise HTTPException(400, f"看不懂時間「{s[:40]}」，請寫成 2026-12-25 或 2026-12-25T08:00:00") from None


def make_router(q: Queries, keys: Keys, issues) -> APIRouter:
    site = q.site
    by = q.by                                   # 包含虛擬點位
    tz = timezone(timedelta(hours=site.utc_offset_h))
    busy = threading.Semaphore(2)               # 大量查詢最多同時兩個，不影響畫面和收集
    iso = lambda t: datetime.fromtimestamp(t, tz).isoformat(timespec="seconds")

    def auth(request: Request):
        a = request.headers.get("authorization", "")
        key = a[7:].strip() if a[:7].lower() == "bearer " else request.headers.get("x-api-key") or request.query_params.get("api_key") or ""
        if not key or not keys.ok(key):
            raise HTTPException(401, "金鑰不對或已停用" if key else "請帶 API 金鑰", headers={"WWW-Authenticate": "Bearer"})

    r = APIRouter(prefix="/api/v1", dependencies=[Depends(auth)])

    def send(rows: list[dict], cols: list[str], format: str):
        if format == "csv":
            f = io.StringIO()
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows([safe(x[c]) if isinstance(x[c], str) else x[c] for c in cols] for x in rows)
            return Response("\ufeff" + f.getvalue(), media_type="text/csv; charset=utf-8", headers={"Cache-Control": "no-store"})
        if format != "json":
            raise HTTPException(400, "format 只能是 json 或 csv")
        return Response(json.dumps(rows, ensure_ascii=False, separators=(",", ":")), media_type="application/json", headers={"Cache-Control": "no-store"})

    def pick(circuit: list[str]):
        ids = list(dict.fromkeys(x for v in circuit for x in v.split(",") if x))
        if bad := [x for x in ids if x not in by]:
            raise HTTPException(400, f"找不到迴路：{'、'.join(bad[:5])}")
        return [by[x] for x in ids] or list(by.values())

    def span(start: str, end: str, bucket: int):
        """起點往前對齊到整格，尾端還沒結束的那一格不給，避免半格的數字被當成完整的。"""
        if bucket not in BUCKETS:
            raise HTTPException(400, f"bucket 只能是 {'、'.join(map(str, BUCKETS))}（秒）")
        now = int(time.time())
        t1 = min(parse_time(end, site.utc_offset_h) if end else now, now)
        t0 = parse_time(start, site.utc_offset_h) if start else t1 - 86400
        if t0 >= t1:
            raise HTTPException(400, "from 要早於 to，也不能是未來的時間")
        cell = lambda t: (t + q.off) // bucket * bucket - q.off
        if bucket < 900 and t0 < now - site.raw_days * 86400:
            five = q.store.trend_from(300)
            if five is None or t0 < five:
                raise HTTPException(400, f"{site.raw_days} 天以前只留 15 分鐘資料，bucket 請用 900 以上")
            if bucket < 300:
                raise HTTPException(400, f"{site.raw_days} 天以前只留 5 分鐘資料，bucket 請用 300 以上")
        return cell(t0), min(cell(t1 + bucket - 1), cell(now))

    def guard(n: int):
        if n > MAX_ROWS:
            raise HTTPException(400, f"這次會有 {n:,} 列，上限 {MAX_ROWS:,} 列。請縮短期間、加大 bucket，或指定 circuit")

    def limited(fn):
        if not busy.acquire(timeout=20):
            raise HTTPException(503, "目前查詢太多，請稍後再試", headers={"Retry-After": "10"})
        try:
            return fn()
        finally:
            busy.release()

    @r.get("/points")
    def points(format: str = "json"):
        """所有點位。"""
        rows = [{"circuit": c.id, "name": c.name, "area": c.area, "category": c.category, "role": c.role, "device": c.device.name if c.device else "", "line": c.device.line.name if c.device else "",
                 "quantity": k, "quantity_name": QUANTITIES[k].name, "unit": QUANTITIES[k].unit, "tag": c.point_tag(k), "point_name": c.point_name(k)} for c in list(by.values()) for k in c.points]
        return send(rows, ["circuit", "name", "area", "category", "role", "device", "line", "quantity", "quantity_name", "unit", "tag", "point_name"], format)

    @r.get("/latest")
    def latest(circuit: list[str] = Query([]), quantity: list[str] = Query([]), format: str = "json"):
        """每個點位最新的讀值。stale 是 true 表示太久沒更新。"""
        live, qs = q.live(), wanted(quantity)
        rows = [{"time": iso(x["t"]), "circuit": c.id, "name": c.name, "quantity": k, "value": round(x["v"], 4), "unit": QUANTITIES[k].unit, "stale": x["stale"], "tag": c.point_tag(k), "point_name": c.point_name(k)}
                for c in pick(circuit) for k in c.points if (not qs or k in qs) and (x := live.get(f"{c.id}:{k}"))]
        return send(rows, ["time", "circuit", "name", "quantity", "value", "unit", "stale", "tag", "point_name"], format)

    def wanted(quantity: list[str]) -> list[str]:
        qs = list(dict.fromkeys(x for v in quantity for x in v.split(",") if x))
        if bad := [x for x in qs if x not in QUANTITIES]:
            raise HTTPException(400, f"沒有這個量測代號：{'、'.join(bad[:5])}")
        return qs

    @r.get("/history")
    def history(circuit: list[str] = Query([]), quantity: list[str] = Query(["power_kw"]), start: str = Query("", alias="from"), end: str = Query("", alias="to"),
                bucket: int = 900, format: str = "json"):
        """各時段的平均、最低、最高。累積值請改用 energy。"""
        qs = wanted(quantity)
        if any(QUANTITIES[k].counter for k in qs):
            raise HTTPException(400, "累積值（電能、水量、運轉時數）請改用 /api/v1/energy?quantity=…，直接給每個時段的用量")
        t0, t1 = span(start, end, bucket)
        ps = [(c, k) for c in pick(circuit) for k in qs if k in c.points]
        guard(len(ps) * max(0, (t1 - t0) // bucket))
        data = limited(lambda: q.store.series([f"{c.id}:{k}" for c, k in ps], t0, t1, bucket, q.off))
        rows = [{"time": iso(t), "circuit": c.id, "name": c.name, "quantity": k, "value": round(v[0], 4), "min": round(v[1], 4), "max": round(v[2], 4), "unit": QUANTITIES[k].unit}
                for c, k in ps for t, v in sorted(data[f"{c.id}:{k}"].items())]
        return send(rows, ["time", "circuit", "name", "quantity", "value", "min", "max", "unit"], format)

    @r.get("/energy")
    def energy(circuit: list[str] = Query([]), quantity: str = "", start: str = Query("", alias="from"), end: str = Query("", alias="to"), bucket: int = 3600, format: str = "json"):
        """各時段的用電量（kWh）。總表和分路都會列出，加總時要用 role 篩選，否則會重複計算。

        quantity：其他累積值的用量，例如 water_m3；有寫時欄位改成 quantity、value、unit。"""
        if bucket < 900:
            raise HTTPException(400, "energy 的 bucket 最小是 900 秒")
        t0, t1 = span(start, end, bucket)
        k = quantity or "energy_kwh"
        if k not in QUANTITIES or not QUANTITIES[k].counter:
            raise HTTPException(400, f"「{k[:40]}」不是累積值，請改用 /api/v1/history")
        cs = [c for c in pick(circuit) if k in c.points]
        guard(len(cs) * max(0, (t1 - t0) // bucket))
        data = limited(lambda: q.store.energy_buckets([f"{c.id}:{k}" for c in cs], t0, t1, bucket, q.off))
        out = lambda v: {"quantity": k, "value": round(v, 3), "unit": QUANTITIES[k].unit} if quantity else {"kwh": round(v, 3)}
        rows = [{"time": iso(t), "circuit": c.id, "name": c.name, "area": c.area, "category": c.category, "role": c.role, **out(v[0])}
                for c in cs for t, v in sorted(data.get(f"{c.id}:{k}", {}).items())]
        return send(rows, ["time", "circuit", "name", "area", "category", "role", *out(0)], format)

    @r.get("/summary")
    def summary():
        """全案場目前功率、今日與本月用電。"""
        o = q.overview()
        return {"site": site.name, "demo": site.demo, "time": iso(o["now"]), **{k: None if o[k] is None else round(o[k], 4) for k in ("power_kw", "today_kwh", "month_kwh", "demand_kw", "contract_kw", "demand_ratio")},
                "month_co2_kg": round(o["co2_t"] * 1000, 1)}

    @r.get("/issues")
    def get_issues(format: str = "json"):
        """目前的異常迴路。"""
        cols = ["level", "circuit", "name", "area", "category", "where", "title", "detail", "hint"]
        return send([{c: x[c] for c in cols} for x in limited(issues)["issues"]], cols, format)

    return r
