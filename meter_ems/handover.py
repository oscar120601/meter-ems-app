"""點交總表：把每個點位的設定、通訊狀態、最後讀值、近 7 天完整率與換表次數整理成一張表。"""
from __future__ import annotations

import threading
import time
from urllib.parse import urlsplit

from . import templates as T
from .files import strip_login
from .quality import DAY, Quality
from .quantities import QUANTITIES
from .queries import STALE_S, Queries
from .store import B15
from .tree import _split, spot

RATE_TTL_S = 300                                    # 完整率暫存 5 分鐘；讀值和狀態不暫存
ROLE_NAMES = {"main": "總表", "branch": "分路", "sub": "已含在其他迴路", "info": "不算用電", "virtual": "虛擬點位"}
PROTO_NAMES = {"modbus-tcp": "Modbus TCP", "bacnet-ip": "BACnet/IP", "mqtt": "MQTT", "opc-ua": "OPC UA",
               "rest": "REST API", "database": "資料庫", "snmp": "SNMP", "virtual": "虛擬點位"}
DEV_DOWN = {"line_down": "線路連不上", "offline": "沒回應，降頻重試", "silent": "太久沒送資料"}


def clean_rest_url(url: str) -> str:
    """REST 網址只留路徑：問號後面（含權杖）與帳號密碼一律拿掉，也不列主機 IP。"""
    s = strip_login(str(url or "")).strip()
    if not s:
        return ""
    if "://" in s:
        s = urlsplit(s).path or "/"
    s = s.split("?", 1)[0].split("#", 1)[0]
    return s


def _safe_where(device) -> str:
    """設備位址（不含線路閘道器／伺服器 IP、密碼、權杖或 SQL）。"""
    p = device.line.protocol
    if p == "modbus-tcp":
        return f"站號 {device.unit}"
    if p in ("bacnet-ip", "snmp"):
        return device.address
    if p == "database":
        return ""
    if p == "rest":
        return clean_rest_url(device.ref)
    return strip_login(device.ref)


def _fmt_reg(r) -> str:
    """單一讀取來源的位址描述（不洩漏密碼、權杖或 SQL）。"""
    if isinstance(r, T.Reg):
        return f"功能碼 {r.function}，位址 {r.address}，{r.type}" + (f"（{r.order}）" if r.size > 1 and r.order != "ABCD" else "")
    if isinstance(r, T.Obj):
        return r.object if r.property == "present-value" else f"{r.object}（{r.property}）"
    if isinstance(r, T.Node):
        return r.node
    if isinstance(r, T.Oid):
        return r.oid
    if isinstance(r, T.Topic):
        return f"{r.topic} → {r.path}" if r.path else r.topic
    if isinstance(r, T.Field):
        path = clean_rest_url(r.url)
        return f"{path} → {r.path}" if (path and r.path) else (path or r.path)
    if isinstance(r, T.Column):
        if r.where:
            cond = "，".join(f"{k}={v}" for k, v in r.where)
            return f"欄位 {r.column}（條件：{cond}）"
        return f"欄位 {r.column}"
    return ""


def _fmt_address(p: T.PointDef) -> str:
    return " ＋ ".join(x for r in p.regs if (x := _fmt_reg(r)))


def _fmt_num(v: float) -> str:
    return f"{v:.6g}"


def _fmt_scale(p: T.PointDef) -> str:
    """原始值換成畫面單位的倍率，有加減值與取絕對值也一併寫出。"""
    if len(p.regs) == 1:
        r = p.regs[0]
        mul = r.scale * p.k
        off = r.add * p.k + p.shift
        s = f"×{_fmt_num(mul)}"
        if abs(off) > 1e-12:
            s += f" ＋ {_fmt_num(off)}" if off > 0 else f" − {_fmt_num(abs(off))}"
        if r.absolute:
            s += "（取絕對值）"
        return s
    parts = []
    for r in p.regs:
        mul = r.scale * p.k
        off = r.add * p.k
        s = f"×{_fmt_num(mul)}"
        if abs(off) > 1e-12:
            s += f" ＋ {_fmt_num(off)}" if off > 0 else f" − {_fmt_num(abs(off))}"
        if r.absolute:
            s += "（取絕對值）"
        parts.append(s)
    out = "、".join(parts)
    if abs(p.shift) > 1e-12:
        out += f"，再＋{_fmt_num(p.shift)}" if p.shift > 0 else f"，再−{_fmt_num(abs(p.shift))}"
    return out


class Handover:
    """點交總表資料組裝與完整率 5 分鐘單飛暫存。"""

    def __init__(self, q: Queries, qa: Quality, collector, vm=None, clock=time.time, mono=time.monotonic):
        self.q, self.qa, self.site, self.store = q, qa, q.site, q.store
        self.collector, self.vm, self.clock, self.mono = collector, vm, clock, mono
        self._lock = threading.Lock()
        self._rates: tuple | None = None            # (到期, 第幾輪設定, 點位, (算到什麼時候, 從哪天, 明細))

    def _get_rates(self, pids: tuple[str, ...]) -> tuple[int, int, dict[str, dict]]:
        """近 7 天完整率暫存 5 分鐘；多人同時打開時只算一次，其餘等同一份結果。"""
        with self._lock:
            rnd, c = self.q._round, self._rates
            if c is not None and self.mono() < c[0] and c[1] == rnd and c[2] == pids:
                return c[3]
            now = int(self.clock())
            t0 = self.q.day0(now) - 6 * DAY
            out = (now, t0, self.qa._detail(list(pids), t0, now))
            if self.q._round == rnd:                # 算的途中換了設定就不留
                self._rates = (self.mono() + RATE_TTL_S, rnd, pids, out)
            return out

    def _meter_event_counts(self) -> dict[str, dict[str, int]]:
        """各點位的換表／歸零／不計入／計滿次數（全期間，不限 7 天）。"""
        c = self.store.reader()
        try:
            out: dict[str, dict[str, int]] = {}
            for pid, kind, n in c.execute("select pid, kind, count(*) from meter_event group by pid, kind"):
                out.setdefault(pid, {})[kind] = int(n)
            return out
        finally:
            c.close()

    def _parent_name(self, pid_or_id: str) -> str:
        if not pid_or_id:
            return ""
        if pid_or_id in self.q.by:
            return self.q.by[pid_or_id].name
        if pid_or_id in self.q.flow.boards:
            return self.q.flow.boards[pid_or_id].name
        return pid_or_id

    def report(self) -> dict:
        now = self.clock()
        # 1. 收集程式狀態（只讀記憶體，不觸發設備讀取）
        dev_state: dict[str, str] = {}
        bad_pids: set[str] = set()
        for w in self.collector.workers:
            for d in w.device_status():
                dev_state[d["id"]] = d["state"]
            fn = getattr(w, "unsupported_points", None)
            if fn is not None:
                bad_pids |= fn()

        # 2. 列出所有真實點位與虛擬點位（固定照線路、設備、設定檔順序，再接虛擬點位）
        real_specs = [
            (d, c, qk, p, f"{c.id}:{qk}")
            for ln in self.site.lines
            for d in self.site.devices if d.line is ln
            for c in d.circuits
            for qk, p in c.points.items()
        ]
        v_circuits = [c for c in list(self.q.by.values()) if c.role == "virtual"]
        v_notes = {r["id"]: r.get("note", "") for r in self.vm.rows()} if self.vm is not None else {}
        virt_specs = [(vc, qk, f"{vc.id}:{qk}") for vc in v_circuits for qk in vc.points]
        all_pids = tuple([x[4] for x in real_specs] + [x[2] for x in virt_specs])

        # 3. 最後讀值：先用記憶體 q.live()，沒有才逐點用主鍵查資料庫
        live = self.q.live()
        missing_real = [pid for _, _, _, _, pid in real_specs if pid not in live]
        db_last = self.store.latest_db(missing_real) if missing_real else {}

        # 4. 近 7 天完整率（暫存 5 分鐘＋單飛）與換表次數
        rate_at, rate_from_day, detail = self._get_rates(all_pids)
        range_t0 = int(rate_from_day) // B15 * B15
        ev_counts = self._meter_event_counts()

        rows: list[dict] = []
        real_by_pid: dict[str, dict] = {}
        real_vals: dict[str, tuple[float, float]] = {}          # 給剛重開機後的非累積虛擬點位推算最後讀值
        order = 0

        for d, c, qk, p, pid in real_specs:
            m = QUANTITIES[qk]
            if pid in live:
                val, ts = live[pid]["v"], live[pid]["t"]
                stale = (now - ts) > max(STALE_S, 3 * d.line.slow_interval_s)
            elif pid in db_last:
                ts, val = db_last[pid]
                stale = (now - ts) > max(STALE_S, 3 * d.line.slow_interval_s)
            else:
                val, ts, stale = None, None, False
            if val is not None and ts is not None:
                real_vals[pid] = (ts, val)

            # 4.3 狀態（由上往下，先符合的先用）
            if d.id in dev_state:
                ds = dev_state[d.id]
            else:
                ds = "ok" if val is not None else "wait"
            if ds in DEV_DOWN:
                status, status_text, problem = ds, DEV_DOWN[ds], True
            elif pid in bad_pids:
                status, status_text, problem = "unsupported", "讀不到這個點位", True
            elif ds == "wait":
                status, status_text, problem = "wait", "等待第一次讀取", False
            elif val is None:
                status, status_text, problem = "no_data", "還沒有資料", True
            elif stale:
                status, status_text, problem = "stale", "太久沒更新", True
            elif ds == "unstable":
                status, status_text, problem = "unstable", "偶爾沒回應", True
            else:
                status, status_text, problem = "ok", "正常", False

            rd = detail.get(pid) or {"rate": None}
            rate = rd["rate"]
            started_at = rd.get("start") if rate is not None and rd.get("start", range_t0) > range_t0 else None

            if m.counter:
                cnts = ev_counts.get(pid, {})
                changes = cnts.get("change", 0)
                other_events = {k: v for k, v in cnts.items() if k != "change" and v > 0}
            else:
                changes, other_events = None, {}

            eq = _split(c.equip) or (self.q.flow.label(c.id) if c.id in self.q.flow.by else [])
            iv = d.line.interval_s if p.speed == "fast" else d.line.slow_interval_s
            row = {
                "order": order,
                "pid": pid,
                "name": c.point_name(qk),
                "tag": c.point_tag(qk),
                "place": "/".join(spot(c)),
                "device": d.name,
                "line_id": d.line.id,
                "line": d.line.name,
                "where": _safe_where(d),
                "status": status,
                "status_text": status_text,
                "problem": problem,
                "value": val,
                "ts": ts,
                "rate": rate,
                "rate_from": started_at,
                "no_data": val is None and rate is None,
                "changes": changes,
                "other_events": other_events,
                "virtual": False,
                "virtual_counter": False,
                "problem_sources": [],
                "category": c.category,
                "role": ROLE_NAMES.get(c.role, c.role),
                "parent": self._parent_name(c.parent),
                "equip": "/".join(eq),
                "check": c.check,
                "note": c.note,
                "protocol": d.line.protocol,
                "protocol_name": PROTO_NAMES.get(d.line.protocol, d.line.protocol),
                "template": d.template.name,
                "quantity": qk,
                "quantity_name": m.name,
                "unit": m.unit,
                "digits": m.digits,
                "counter": m.counter,
                "states": list(m.states),
                "address": _fmt_address(p),
                "scale": _fmt_scale(p),
                "interval_s": iv,
                "trend_min": self.site.trend_min,
            }
            rows.append(row)
            real_by_pid[pid] = row
            order += 1

        for vc, qk, pid in virt_specs:
            m = QUANTITIES[qk]
            f = vc.formulas[qk]
            bad_srcs = [real_by_pid[sp] for sp in f.pids if sp in real_by_pid and real_by_pid[sp]["problem"]]
            wait_srcs = [real_by_pid[sp] for sp in f.pids if sp in real_by_pid and real_by_pid[sp]["status"] == "wait"]
            if bad_srcs:
                status, status_text, problem = "source_problem", "來源有問題", True
            elif wait_srcs:
                status, status_text, problem = "wait", "等待第一次讀取", False
            else:
                status, status_text, problem = "ok", "正常", False

            if m.counter:
                val, ts, v_counter = None, None, True
            else:
                v_counter = False
                if pid in live:
                    val, ts = live[pid]["v"], live[pid]["t"]
                elif all(sp in real_vals for sp in f.pids):
                    val = f.value({sp: real_vals[sp][1] for sp in f.pids})
                    ts = min(real_vals[sp][0] for sp in f.pids) if val is not None else None
                else:
                    val, ts = None, None

            rd = detail.get(pid) or {"rate": None}
            rate = rd["rate"]
            started_at = rd.get("start") if rate is not None and rd.get("start", range_t0) > range_t0 else None

            row = {
                "order": order,
                "pid": pid,
                "name": vc.point_name(qk),
                "tag": vc.point_tag(qk),
                "place": "/".join(spot(vc)),
                "device": "算出來的",
                "line_id": "",
                "line": "",
                "where": "",
                "status": status,
                "status_text": status_text,
                "problem": problem,
                "value": val,
                "ts": ts,
                "rate": rate,
                "rate_from": started_at,
                "no_data": val is None and rate is None,
                "changes": None,
                "other_events": {},
                "virtual": True,
                "virtual_counter": v_counter,
                "problem_sources": [{"pid": s["pid"], "name": s["name"], "status_text": s["status_text"]} for s in bad_srcs],
                "category": vc.category,
                "role": ROLE_NAMES["virtual"],
                "parent": "",
                "equip": "",
                "check": "",
                "note": v_notes.get(vc.id, ""),
                "protocol": "virtual",
                "protocol_name": PROTO_NAMES["virtual"],
                "template": "",
                "quantity": qk,
                "quantity_name": m.name,
                "unit": m.unit,
                "digits": m.digits,
                "counter": m.counter,
                "states": list(m.states),
                "address": vc.text,
                "scale": "",
                "interval_s": None,
                "trend_min": self.site.trend_min,
            }
            rows.append(row)
            order += 1

        summary = {
            "total": len(rows),
            "problems": sum(r["problem"] for r in rows),
            "low_rate": sum(r["rate"] is not None and r["rate"] < 0.95 for r in rows),
            "no_data": sum(r["no_data"] for r in rows),
        }

        lines = [{"id": ln.id, "name": ln.name} for ln in self.site.lines if any(r["line_id"] == ln.id for r in rows)]
        q_seen = {r["quantity"] for r in rows}
        quantities = [{"id": k, "name": QUANTITIES[k].name, "unit": QUANTITIES[k].unit} for k in QUANTITIES if k in q_seen]
        return {
            "now": now,
            "rate_at": rate_at,
            "rate_from": rate_from_day,
            "summary": summary,
            "lines": lines,
            "quantities": quantities,
            "rows": rows,
        }
