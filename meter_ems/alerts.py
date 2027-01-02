"""告警：設備斷線、快超約、超約、自訂上下限、硬碟快滿、備份失敗。每 30 秒檢查一次。

發生中的告警存在資料庫，程式重開不會重複通知；送不出去會一直重試，換成恢復時就一起說明。
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import notify
from .quantities import ELECTRIC, QUANTITIES
from .store import B15
from .tariff import PERIODS, Rates
from .templates import ConfigError

log = logging.getLogger("meter_ems")
CHECK_S = 30
CLEAR_S = 300                       # 要連續正常 5 分鐘才算恢復，避免時好時壞一直通知
QUIET_S = 7200                      # 快超約在兩小時內再發生，不重複通知
RETRY_S = (60, 300, 900, 3600)
KEEP_DAYS = 400
METER_S = 600                       # 多久檢查一次換表與歸零
SCHEMA = """create table if not exists alert(id integer primary key, key text not null, level text, title text, detail text,
 t0 integer not null, t1 integer, done text not null default '')"""


@dataclass
class Rule:
    point: str
    name: str
    above: float | None
    below: float | None
    for_s: float


@dataclass
class AlertConfig:
    channels: list = field(default_factory=list)
    offline_s: float = 600
    contract_ratio: float = .95
    disk_free_gb: float = 2
    rules: list[Rule] = field(default_factory=list)
    heartbeat: "notify.Heartbeat | None" = None


def parse(d, point_ids) -> AlertConfig:
    if d is None:
        return AlertConfig()
    notify._check(d, {"email", "line", "offline_min", "contract_ratio", "disk_free_gb", "rules", "heartbeat"}, "alerts")
    a = AlertConfig(notify.channels(d), float(d.get("offline_min", 10)) * 60, float(d.get("contract_ratio", .95)), float(d.get("disk_free_gb", 2)))
    if a.offline_s < 60 or not .5 <= a.contract_ratio <= 1 or a.disk_free_gb < 0:
        raise ConfigError("alerts：offline_min 至少 1 分鐘，contract_ratio 要在 0.5 到 1 之間，disk_free_gb 不能是負的")
    a.heartbeat = notify.Heartbeat(d["heartbeat"]) if d.get("heartbeat") else None
    known = set(point_ids)
    for i, r in enumerate(d.get("rules") or [], 1):
        w = f"alerts 的第 {i} 條 rules"
        notify._check(r, {"point", "name", "above", "below", "for_min"}, w)
        p = str(r.get("point") or "")
        if p not in known:
            raise ConfigError(f"{w}：找不到點位「{p}」，要寫成「迴路代號:量測代號」，例如 OUT:temp_c")
        lim = {k: None if r.get(k) is None else float(r[k]) for k in ("above", "below")}
        if lim["above"] is None and lim["below"] is None:
            raise ConfigError(f"{w} 要寫 above（高於）或 below（低於）")
        a.rules.append(Rule(p, str(r.get("name") or ""), lim["above"], lim["below"], float(r.get("for_min", 10)) * 60))
    return a


@dataclass
class Bad:
    """目前不正常的一件事。"""
    key: str
    level: str
    title: str
    detail: str
    wait: float = 0                 # 要持續幾秒才通知


class Alerts:
    def __init__(self, site, store, q, collector, backup=None, clock=time.time, quality=None, hostclock=None):
        self.site, self.store, self.q, self.collector, self.backup, self.clock = site, store, q, collector, backup, clock
        self.quality, self.hostclock, self._meter_bad, self._meter_at = quality, hostclock, [], 0.0
        self.mail = None                            # 自動寄月報，有問題時一起告警
        self.healthy = lambda: True                 # 由 server 換成真的檢查
        self.cfg: AlertConfig = site.alerts or AlertConfig()
        self.tz = timezone(timedelta(hours=site.utc_offset_h))
        self.since: dict[str, float] = {}           # 不正常從什麼時候開始
        self.good: dict[str, float] = {}            # 發生中的告警，從什麼時候開始變正常
        self.state = {c.id: {"last_ok": None, "error": "", "fails": 0, "next": 0.0} for c in self.cfg.channels}
        self.stop_flag = threading.Event()
        self.thread: threading.Thread | None = None
        with store.lock:
            store.db.execute(SCHEMA)
            store.db.execute("create index if not exists alert_t on alert(t0)")
            store.db.commit()
            self.open = {k: i for i, k in store.db.execute("select id, key from alert where t1 is null")}

    # ---------------------------------------------------------------- 檢查項目
    def _devices(self, now):
        """回傳 (不正常的, 確定正常的 key, 所有可能的 key)。還沒讀過的設備兩邊都不算。"""
        bad, ok, known = [], set(), set()
        for w in self.collector.workers:
            ln = w.line
            key = f"line:{ln.id}"
            known.add(key)
            ds = w.device_status()
            down = bool(ds) and all(d["state"] == "line_down" for d in ds)
            if down:
                bad.append(Bad(key, "bad", "線路連不上", f"{ln.name}，{len(ds)} 台設備都讀不到。{ds[0]['error']}", self.cfg.offline_s))
            elif any(d["state"] != "wait" for d in ds):
                ok.add(key)
            for d in ds:
                k = f"device:{d['id']}"
                known.add(k)
                if d["state"] in ("offline", "silent") or d["state"] == "line_down" and not down:
                    bad.append(Bad(k, "bad", "設備斷線", f"{d['name']}（{'，'.join(x for x in (d['line'], d['where']) if x)}）{d['error'] or '太久沒送資料'}", self.cfg.offline_s))
                elif d["state"] == "ok":
                    ok.add(k)
        return bad, ok, known

    def demand(self, now) -> dict | None:
        """這 15 分鐘結束時預計的需量：已經過的平均，加上剩下時間照目前功率算。"""
        cs = [c for c in self.q.power_circuits if "power_kw" in c.points]
        live = self.q.live()
        cur = [x["v"] for c in cs if (x := live.get(f"{c.id}:power_kw")) and not x["stale"]]
        if not cs or not cur or not self.site.at(now).contract_kw:
            return None
        t0 = int(now) // B15 * B15
        s = self.store.series([f"{c.id}:power_kw" for c in cs], t0, int(now) + 1, B15, self.q.off)
        part = [v[t0][0] for v in s.values() if t0 in v]
        f = (now - t0) / B15
        kw = max(0.0, sum(cur))
        so_far = max(0.0, sum(part)) if len(part) == len(cs) else kw
        limit, period = self._limit_at(now)
        return {"now_kw": kw, "predict_kw": so_far * f + kw * (1 - f), "limit_kw": limit, "period": PERIODS[period], "elapsed": now - t0, "from": t0,
                "sure": t0 not in self.store.thin([f"{c.id}:power_kw" for c in cs], t0, int(now) + 1, f)}         # 這一格只讀到一兩筆時，推估不準

    def _demand(self, now):
        d, t0 = self.demand(now), int(now) // B15 * B15 - B15
        if d is None and (self.site.at(now).contract_kw or not self.site.at(t0).contract_kw):       # 這個月起取消契約的，上個月最後一格還是要看
            return
        if d and d["elapsed"] >= 180 and d["sure"] and d["predict_kw"] >= self.cfg.contract_ratio * d["limit_kw"]:
            end = datetime.fromtimestamp(d["from"] + B15, self.tz)
            yield Bad("demand:near", "warn", "快超約", f"照目前用電，{end:%H:%M} 這 15 分鐘的需量約 {d['predict_kw']:,.0f} kW，契約容量 {d['limit_kw']:,.0f} kW（{d['period']}）。現在功率 {d['now_kw']:,.0f} kW")
        power = self.q.members("total", "power_kw")
        last = self.q.group_series(self.q.pieces("total", "power_kw"), "power_kw", t0, t0 + B15, B15)
        v = last[0].get(t0)
        x, _ = self._limit_at(t0)
        if v is not None and x and v > x and last[1].get(t0) == 1 and t0 not in self.store.thin([f"{c}:power_kw" for c in power], t0, t0 + B15):
            a = datetime.fromtimestamp(t0, self.tz)
            yield Bad(f"demand:over:{a:%Y%m%d}", "bad", "已經超約", f"{a:%m/%d %H:%M} 起的 15 分鐘平均 {v:,.0f} kW，契約容量 {x:,.0f} kW。這個月會有超約附加費")

    def recheck(self) -> None:
        """登記換表之後，下一次檢查就重新判斷。"""
        self._meter_at = 0.0

    def _limit_at(self, t) -> tuple[float | None, str]:
        """那個時間可用的契約容量，和屬於哪個時段。那個月沒有契約容量就是 None。"""
        now, d = self.site.at(t), datetime.fromtimestamp(t, self.tz)
        r = Rates(now.card.plan, now.card)
        k = r.day_periods(d.date())[d.hour]
        return r.room(now.contract_kw)[k] if now.contract_kw else None, k

    def _rules(self):
        """設定檔的上下限，加上虛擬點位自己的。回傳 (不正常的, 目前沒有讀值而無法判斷的 key, 虛擬點位的 key)。"""
        live, by, bad, blind = self.q.live(), {c.id: c for c in self.site.circuits}, [], set()
        mine = {f"virtual:{c.id}": c.alert for c in list(self.q.by.values()) if c.role == "virtual" and c.alert}
        for key, r in [*((f"rule:{r.point}:{i}", r) for i, r in enumerate(self.cfg.rules)), *mine.items()]:
            x = live.get(r.point)
            if not x or x["stale"]:
                blind.add(key)
                continue
            cid, q = r.point.rsplit(":", 1)
            u, v = QUANTITIES[q], x["v"]
            what = r.name or by[cid].point_name(q)
            high = r.above is not None and v > r.above
            if high or r.below is not None and v < r.below:
                bad.append(Bad(key, "warn", f"{what}太{'高' if high else '低'}", f"目前 {v:,.{u.digits}f} {u.unit}，設定的{'上' if high else '下'}限是 {r.above if high else r.below:g} {u.unit}", r.for_s))
        return bad, blind, mine.keys()

    def _host(self, now):
        folder = Path(self.store.path).parent
        try:
            free = shutil.disk_usage(folder).free / 1e9
        except OSError:
            return
        if free < self.cfg.disk_free_gb:
            yield Bad("host:disk", "bad", "硬碟快滿了", f"存資料的硬碟只剩 {free:.1f} GB，滿了就無法記錄")
        if self.backup and self.backup.error:
            yield Bad("host:backup", "warn", "自動備份失敗", self.backup.error)
        if self.mail and self.mail.problem:
            yield Bad("host:monthly", "warn", "月報沒有寄出", self.mail.problem)
        if self.hostclock and self.hostclock.bad:
            x = self.hostclock.off
            yield Bad("host:clock", "bad", "主機時間不準", f"主機時間比標準時間{'快' if x > 0 else '慢'} {abs(x):,.0f} 秒，尖離峰電費和需量會算錯。請開啟主機的自動校時")

    def _meters(self, now):
        """還沒登記的換表或歸零。登記後就會恢復。"""
        if self.quality and not 0 <= now - self._meter_at < METER_S:
            self._meter_at, last = now, {}
            for s in self.quality.steps(now - 7 * 86400, now + 1):
                last.setdefault(s["pid"], s)
            u = lambda s: QUANTITIES[s["quantity"]]
            what = lambda s: "電度" if s["quantity"] in ELECTRIC else u(s).name
            self._meter_bad = [Bad(f"meter:{p}", "warn", f"{what(s)}突然{'變小' if s['kind'] == 'drop' else '暴增'}",
                                   f"{s['name']} {u(s).name}從 {s['old']:,.1f} 變成 {s['new']:,.1f} {u(s).unit}。換表或歸零請到「資料品質」頁登記，前後的{'用電量' if s['quantity'] in ELECTRIC else u(s).use}才接得起來") for p, s in last.items()]
        return self._meter_bad

    def check(self, now) -> None:
        bad, ok, known = self._devices(now)
        over, blind, virtual = self._rules()
        bad += [*self._demand(now), *over, *self._host(now), *self._meters(now)]
        keys = {b.key for b in bad}
        self.since = {k: t for k, t in self.since.items() if k in keys}
        for b in bad:
            self.good.pop(b.key, None)
            t = self.since.setdefault(b.key, now)
            if now < t:                             # 主機時鐘被往回調
                t = self.since[b.key] = now
            if b.key not in self.open and now - t >= b.wait:
                self._open(b, t, now)
        for k in list(self.open):
            if k in keys:
                continue
            if k in blind:
                self.good.pop(k, None)              # 沒有讀值，不能算恢復
                continue
            if k.startswith("virtual:") and k not in virtual:
                self._close(k, now, quiet=True)     # 虛擬點位刪除或取消告警，不是恢復正常
                continue
            mine = k.startswith(("line:", "device:"))
            if mine and k in known and k not in ok:
                self.good.pop(k, None)              # 線路斷了或還沒讀過，不能算恢復
                continue
            start = min(now, self.good.setdefault(k, now))
            need = 1800 if k == "demand:near" else 0 if mine and k not in known else CLEAR_S
            if k.startswith("demand:over:") and k.endswith(f"{datetime.fromtimestamp(now, self.tz):%Y%m%d}"):
                continue                            # 超約一天通知一次
            if now - start >= need:
                self._close(k, start)

    # ---------------------------------------------------------------- 記錄
    def _open(self, b: Bad, t: float, now: float) -> None:
        with self.store.lock:
            db = self.store.db
            old = db.execute("select id from alert where key=? and t1>=? order by t1 desc", (b.key, now - QUIET_S)).fetchone() if b.key == "demand:near" else None
            if old is None and b.key.startswith("demand:over:"):
                old = db.execute("select id from alert where key=?", (b.key,)).fetchone()
            if old:
                db.execute("update alert set t1=null where id=?", old)
                self.open[b.key] = old[0]
            else:
                self.open[b.key] = db.execute("insert into alert(key, level, title, detail, t0) values(?,?,?,?,?)", (b.key, b.level, b.title, b.detail, int(t))).lastrowid
            db.commit()
        log.warning("告警：%s，%s", b.title, b.detail)

    def record(self, key: str, level: str, title: str, detail: str, t0: float, t1: float) -> None:
        """記一件已經結束的事，例如 EMS 停過一段時間。會照一般告警通知一次。"""
        with self.store.lock:
            db = self.store.db
            if not db.execute("select 1 from alert where key=?", (key,)).fetchone():
                db.execute("insert into alert(key, level, title, detail, t0, t1) values(?,?,?,?,?,?)", (key, level, title, detail, int(t0), int(t1)))
                db.commit()
        log.warning("%s：%s", title, detail)

    def _close(self, k: str, t: float, quiet: bool = False) -> None:
        i = self.open[k]
        with self.store.lock:
            self.store.db.execute("update alert set t1=?, done=done||? where id=?", (int(t), "".join(f"{c.id}:on,{c.id}:off," for c in self.cfg.channels) if quiet else "", i))
            self.store.db.commit()
        del self.open[k]
        self.good.pop(k, None)

    # ---------------------------------------------------------------- 通知
    def _pending(self, ch: str, now: float):
        """還沒通知的：[(id, 階段, 列)]。階段 on 是發生，off 是恢復；兩者都還沒送就合成一則。"""
        out = []
        with self.store.lock:
            rows = self.store.db.execute("select id, key, level, title, detail, t0, t1, done from alert where t1 is null or t0>? or t1>?", (now - 2 * 86400, now - 2 * 86400)).fetchall()
        for r in rows:
            done = r[7].split(",")
            if f"{ch}:on" not in done:
                out.append((r[0], "both" if r[6] else "on", r))
            elif r[6] and f"{ch}:off" not in done and not r[1].startswith("demand:"):
                out.append((r[0], "off", r))
        return out

    def message(self, items) -> tuple[str, str]:
        at = lambda t: f"{datetime.fromtimestamp(t, self.tz):%m/%d %H:%M}"
        lines = []
        for _, kind, r in items[:20]:
            _, _, level, title, detail, t0, t1, _ = r
            if kind == "off":
                lines.append(f"✅ 已恢復：{title}\n{detail.split('。')[0] if title == '線路連不上' else detail}\n{at(t0)} 到 {at(t1)}")
            else:
                lines.append(f"{'⛔' if level == 'bad' else '⚠'} {title}\n{detail}\n{at(t0)} 起" + (f"，{at(t1)} 已恢復" if t1 else ""))
        if len(items) > 20:
            lines.append(f"還有 {len(items) - 20} 則，請到這套系統的「告警」頁查看。")
        new, back = sum(k != "off" for _, k, _ in items), sum(k == "off" for _, k, _ in items)
        what = items[0][2][3] if new == 1 and not back else "、".join(x for x in (f"{new} 則告警" if new else "", f"{back} 則恢復" if back else "") if x)
        one = lambda s: " ".join(str(s or "").splitlines()).strip()
        return f"[{one(self.site.title)}] {one(self.site.name)}：{one(what)}", "\n\n".join(lines) + ("\n\n（試用模式的模擬資料）" if self.site.demo else "")

    def send(self, now) -> None:
        for ch in self.cfg.channels:
            s = self.state[ch.id]
            if now < s["next"] and s["next"] - now <= RETRY_S[-1]:
                continue
            items = self._pending(ch.id, now)
            if not items:
                continue
            key = f"{self.store.path}/" + ",".join(f"{i}:{r[5]}:{k}" for i, k, r in items)
            try:
                ch.send(*self.message(items), key)
                s.update(error="", last_ok=now)
            except notify.PartlySent as e:
                s.update(error=str(e), last_ok=now)
            except Exception as e:                  # 寄信出錯不能讓檢查停掉
                s["fails"] += 1
                s["next"] = now + RETRY_S[min(s["fails"], len(RETRY_S)) - 1]
                if s["error"] != str(e):
                    log.warning("%s 通知送不出去：%s", ch.name, e)
                s["error"] = str(e)
                continue
            s.update(fails=0, next=0.0)
            with self.store.lock:
                for i, k, _ in items:
                    self.store.db.execute("update alert set done=done||? where id=?", ("".join(f"{ch.id}:{x}," for x in (("on", "off") if k == "both" else (k,))), i))
                self.store.db.commit()

    def step(self) -> None:
        now = self.clock()
        self.check(now)
        self.send(now)
        if self.cfg.heartbeat and self.healthy():       # 自己不正常就不報平安，讓對方通知
            self.cfg.heartbeat.step(now)

    def _loop(self):
        n = 0
        while not self.stop_flag.wait(CHECK_S):
            try:
                self.step()
                if n % 2880 == 0:
                    with self.store.lock:
                        if not self.store.settled():
                            continue                # 剛開機時主機時鐘可能不準，先不刪
                        self.store.db.execute("delete from alert where t1<?", (int(self.clock()) - KEEP_DAYS * 86400,))
                        self.store.db.commit()
                n += 1
            except Exception:
                log.exception("告警檢查出錯，稍後再試")

    def start(self):
        self.thread = threading.Thread(target=self._loop, daemon=True, name="alerts")
        self.thread.start()

    def stop(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(timeout=notify.TIMEOUT + 5)

    # ---------------------------------------------------------------- 給畫面
    def status(self, days: int = 30) -> dict:
        now = self.clock()
        c = self.store.reader()
        try:
            rows = c.execute("select id, key, level, title, detail, t0, t1, done from alert where t1 is null or t0>? order by t1 is not null, t0 desc limit 300", (now - days * 86400,)).fetchall()
        finally:
            c.close()
        return {"now": now, "days": days, "alerts": [dict(zip(("id", "key", "level", "title", "detail", "from", "to"), r)) | {"sent": [ch.name for ch in self.cfg.channels if f"{ch.id}:on" in r[7].split(",")]} for r in rows],
                "channels": [{"name": ch.name, "to": len(ch.to), "last_ok": self.state[ch.id]["last_ok"], "error": self.state[ch.id]["error"]} for ch in self.cfg.channels],
                "rules": {"offline_min": self.cfg.offline_s / 60, "contract_ratio": self.cfg.contract_ratio, "contract_kw": self.site.at(now).contract_kw, "disk_free_gb": self.cfg.disk_free_gb, "custom": len(self.cfg.rules)},
                "heartbeat": self.cfg.heartbeat.status() if self.cfg.heartbeat else None,
                "demand": self.demand(now), "backup": self.backup.status() if self.backup else None}
