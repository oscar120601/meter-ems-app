"""設定精靈用的「找點位」：連到一個來源，把它現在有的數值點位列出來，讓人在畫面上勾選。

只讀取。每一種格式各有一個產生器，找到一個就送出一個，按停止或時間到時，已經找到的都還在。
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime

from . import config, units
from .config import Line
from .errors import CommError, Stopped
from .payload import leaves, number
from .quantities import QUANTITIES

MAX_POINTS = 5000
MAX_S = 180                         # 一次最多找多久
LISTEN_S = (10, 30, 60, 120)
WORDS = (   # 從名稱猜量測項目；只是先填好，畫面上會請人核對。前面的先比對，越明確的越前面
    (r"kvarh|無效電能|無效電度", "energy_kvarh"), (r"kvah", ""), (r"run.?(hours?|hrs?|time)|運轉時數|運轉時間", "run_hours"), (r"\bco2\b|二氧化碳", "co2_ppm"), (r"pm ?2[. ]?5", "pm25_ugm3"), (r"pm ?10\b", "pm10_ugm3"), (r"tvoc", "tvoc_ugm3"),
    (r"(cooling|chw|chilled).*(kwh|rth|energy|btu)|冷量", "cooling_kwh"), (r"(heating|hot ?water).*(kwh|energy|btu)|累積熱量", "heating_kwh"),
    (r"kwh|energy|電能|電度|度數", "energy_kwh"), (r"kvar|無效功率", "reactive_kvar"), (r"kva\b|視在功率", "apparent_kva"),
    (r"cooling.*(kw\b|rt\b|ton)|冷凍能力", "cooling_kw"), (r"kw\b|kw_|power(?!.?factor)|功率(?!因)", "power_kw"),
    (r"\bpf\b|power.?factor|功因|功率因", "pf"), (r"humid|\brh\b|濕度", "humidity_pct"), (r"dew|露點", "dewpoint_c"),
    (r"supply ?air.*temp|\bsat\b|送風溫|出風溫", "supply_air_c"), (r"return ?air.*temp|\brat\b|回風溫", "return_air_c"), (r"mixed ?air.*temp|混風溫", "mixed_air_c"),
    (r"(outdoor|outside).*temp|\boat\b|外氣溫", "outdoor_air_c"), (r"(set ?point|\bsp\b).*temp|temp.*(set ?point|\bsp\b)|溫度設定|設定溫度", "setpoint_c"),
    (r"(cw|condenser|cooling ?tower).*(return|in\b)|冷卻水回水", "cw_return_c"), (r"\bcws?t?\b.*(supply|out\b)|冷卻水出水", "cw_supply_c"),
    (r"\bchw ?s|chilled ?water ?supply|冰水出水", "water_supply_c"), (r"\bchw ?r|chilled ?water ?return|冰水回水", "water_return_c"), (r"temp|溫度", "temp_c"),
    (r"freq|\bhz\b|頻率", "freq_hz"), (r"\brpm\b|轉速", "speed_rpm"), (r"volt|電壓", "voltage_ll"), (r"\bamps?\b|current|電流", "current_avg"),
    (r"valve|閥", "valve_pct"), (r"damper|風門", "damper_pct"),
    (r"(gas|瓦斯).*(flow|流量)", "gas_flow_m3h"), (r"\bgas\b|瓦斯", "gas_m3"), (r"(steam|蒸汽).*(flow|流量)", "steam_flow_kgh"), (r"steam|蒸汽", "steam_kg"),
    (r"air ?flow|風量", "airflow_cmh"), (r"air ?(speed|velocity)|風速", "air_speed_ms"), (r"water.*(total|volume|consum|usage|m3)|水量|用水|水表", "water_m3"), (r"flow|流量", "flow_lpm"),
    (r"\bph\b|酸鹼", "water_ph"), (r"conductiv|導電", "conductivity_uscm"), (r"chlorine|餘氯", "chlorine_mgl"), (r"turbid|濁度", "turbidity_ntu"),
    (r"static ?press|靜壓", "static_pressure_kpa"), (r"diff.*press|\bdp\b|壓差|差壓", "diff_pressure_kpa"), (r"press|壓力", "pressure_kpa"), (r"(water|tank).*level|水位|液位", "water_level_m"),
    (r"(run|on.?off).?(status|state)|運轉狀態", "run_state"), (r"fault|alarm|trip|故障", "fault_state"),
)


def guess(name: str) -> str:
    n = re.sub(r"([a-z]{2})([A-Z][a-z])", r"\1 \2", name).replace("_", " ").lower()
    return next((q for w, q in WORDS if re.search(w, n)), "")


def hint(name: str) -> dict:
    """從名稱猜量測項目和單位，例如 flow_gpm、power_w、Temp_F。看不出單位就當成標準單位。"""
    q = guess(name)
    if not q:
        return {"q": q}
    dim = QUANTITIES[q].dim
    last = re.split(r"[\s_.,:()（）\[\]　-]+", name.strip().rstrip(")）]"))[-1]
    uid, ask = units.find(last, dim) if last else (None, "")
    if uid is None and (small := re.search(r"(?<![a-z])(wh?)$|(w)atts?$", name.lower())):        # 「Pump2W」「totalwatts」
        uid = (small[1] or small[2]) if (small[1] or small[2]) in units.UNITS[dim] else None
    if uid is None:
        return {"q": q, **({"ask": ask} if ask and units.doubtful(last) else {})}
    return {"q": q, "uid": uid, "ask": ask}


def point(name: str, value, spec: dict, q: str = "", unit: str = "", scale: float = 1, uid: str = "", ask: str = "", **where) -> dict:
    """unit 是設備自己寫的單位文字；uid 是對到的單位代號，空白表示看不出來；ask 是要請人核對的事。

    where：address 設備位址、device 設備名稱、url、query、time_column。
    """
    return {"name": name, "value": value, "unit": unit, "q": q, "scale": scale, "uid": uid, "ask": ask, "spec": spec, **where}


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ---------------------------------------------------------------- 各種格式
def bacnet(line: Line, ask: dict, guard, client=None):
    from . import bacnet as b
    target = ask["target"]
    own = client is None
    client = client or b.BacnetClient(line.host, line.port, line.timeout_s, str(line.options.get("foreign", "")), target.split(":")[0])
    client.guard = guard
    try:
        for r in b.iter_scan(client, target):
            try:
                v = number({"active": 1, "inactive": 0}.get(r["目前值"], r["目前值"]))
            except ValueError:
                v = None
            q = r["量測代號"]
            yield point(f"{r['物件名稱']}（{r['物件']}）", v, {"object": r["物件"]}, q, "" if r["單位"] == "no-units" else r["單位"], uid="pct" if r["單位"] == "percent" else b.UNITS.get(r["單位"], ("", ""))[1],
                        address=r["設備位址"], device=r["設備名稱"])
    finally:
        client.guard = None                         # 用的可能是正在收集的那條連線
        if own:
            client.close()


def snmp(line: Line, ask: dict, guard):
    from . import snmp as s
    targets = [t for t in re.split(r"[\s,，、;]+", ask["target"]) if t]
    if not targets:
        raise ValueError("請填設備的 IP，好幾台用逗號分開")
    client = s.client_for(line)
    client.guard = guard
    failed = []
    try:
        for t in targets:
            try:
                for r in s.iter_scan(client, t, ask["start"]):
                    yield point(r["說明"] or r["OID"], r["目前值"], {"oid": r["OID"]}, r["量測代號"], r["單位"], float(r["scale"] or 1), r["換算單位"] or (units.standard(QUANTITIES[r["量測代號"]].dim).id if r["量測代號"] else ""), address=t, device=r["設備名稱"])
            except CommError as e:
                failed.append(f"{t}：{e}")
    finally:
        client.close()
    if failed:
        raise CommError("；".join(failed), "protocol")


def opcua(line: Line, ask: dict, guard):
    from . import opcua as o
    client = o.client_for(line)
    client.guard = guard
    try:
        for r in o.iter_scan(client, ask["start"], MAX_POINTS):
            yield point(r["路徑"], _num(r["目前值"]), {"node": r["節點"]}, **hint(r["名稱"]))
    finally:
        client.close()


def mqtt(line: Line, ask: dict, guard):
    from .mqtt import MAX_PAYLOAD, MqttWorker
    w = MqttWorker(line, [], None)
    c, box, news, state = w.client, {}, threading.Event(), {"error": ""}
    want = ask["filter"] or "#"

    def connected(cl, _u, _f, reason, _p):
        state["error"] = f"伺服器拒絕連線（{reason}），請核對帳號密碼" if reason.is_failure else ""
        if not reason.is_failure:
            cl.subscribe(want, 0)
            state["up"] = True

    def subscribed(_c, _u, _mid, reasons, _p):
        if any(r.is_failure for r in reasons):
            state["error"] = f"伺服器不允許訂閱「{want}」，請填允許的主題開頭，例如 building/#"

    def message(_c, _u, m):
        if len(m.payload) <= MAX_PAYLOAD and (m.topic in box or len(box) < MAX_POINTS):
            box[m.topic] = (m.payload, m.retain)
            news.set()

    c.on_connect, c.on_subscribe, c.on_message = connected, subscribed, message
    c.on_connect_fail = lambda *_: state.update(error=f"連不到 {line.host}:{line.port}")
    c.connect_async(line.host, line.port, keepalive=30)
    c.loop_start()
    sent, end = set(), time.monotonic() + ask["seconds"]
    try:
        while time.monotonic() < end:
            guard()
            if state["error"]:
                raise CommError(state["error"], "connect")
            if not news.wait(.3):
                continue
            news.clear()
            for topic, (body, old) in list(box.items()):
                try:
                    data = json.loads(body)
                except ValueError:
                    data = body.decode("utf-8", "replace").strip()
                for path, v in leaves(data):
                    if (topic, path) not in sent:
                        sent.add((topic, path))
                        yield point(f"{topic}　{path}" if path else topic, v, {"topic": topic, **({"path": path} if path else {})}, **hint(path or topic), device=topic,
                                    **({"old": True} if old else {}))
        if "up" not in state:
            raise CommError(f"連不到 {line.host}:{line.port}", "connect")
    finally:
        c.disconnect()
        c.loop_stop()


def rest(line: Line, ask: dict, guard):
    from .rest import RestClient
    guard()
    url = ask["url"].strip().lstrip("/")
    if "://" in url:
        raise ValueError("這裡只寫伺服器位址後面的路徑，例如 inverters")
    for path, v in leaves(RestClient(line).load(url), limit=MAX_POINTS):
        yield point(path or "（整個內容）", v, {"path": path} if path else {}, **hint(path.rsplit(".", 1)[-1]), url=url)


def database(line: Line, ask: dict, guard):
    from .database import DbClient
    db = DbClient(line)
    guard()
    try:
        sql = ask["query"].strip()
        if not sql:
            yield from _tables(db, line.options["type"])
            return
        config.check_query(sql, "查詢")
        rows = db.load(sql)
        if not rows:
            raise CommError("查詢沒有結果", "protocol")
        yield from rows_to_points(rows, sql)
    finally:
        db.close()


def _tables(db, kind: str):
    """列出資料表和欄位，畫面用來幫忙寫查詢。"""
    if kind == "sqlite":
        sql = "select m.name as t, p.name as c, p.type as k from sqlite_master m join pragma_table_info(m.name) p where m.type in ('table', 'view') order by m.name, p.cid"
    else:
        skip = {"postgresql": "('pg_catalog', 'information_schema')", "mysql": "('mysql', 'sys', 'performance_schema', 'information_schema')", "sqlserver": "('sys', 'INFORMATION_SCHEMA')"}[kind]
        sql = f"select table_schema as s, table_name as t, column_name as c, data_type as k from information_schema.columns where table_schema not in {skip} order by table_schema, table_name, ordinal_position"
    out: dict = {}
    try:
        rows = db.load(sql)
    except CommError as e:
        if "超過" in str(e):
            raise CommError("資料表太多，列不完。請直接在查詢欄寫 SELECT", "protocol") from None
        raise
    for r in rows:
        out.setdefault((r.get("s"), r["t"]), []).append({"name": r["c"], "type": str(r["k"]).lower()})
    for (schema, t), cols in out.items():
        yield {"table": t, "schema": schema, "columns": cols}


def rows_to_points(rows: list[dict], sql: str):
    """查詢結果 → 點位。好幾列時，找一個每列都不同的文字欄位來分辨是哪個點位。"""
    cols = list(rows[0])
    when = next((c for c in cols if all(_is_time(c, r[c]) for r in rows)), "")
    extra = {"query": sql, **({"time_column": when} if when else {})}
    tag = ""
    if len(rows) > 1:
        tag = next((c for c in cols if c != when and all(isinstance(r[c], str) and r[c].strip() for r in rows) and len({r[c].strip() for r in rows}) == len(rows)), "")
        tag = tag or next((c for c in cols if c != when and c.endswith("id") and all(isinstance(r[c], int) for r in rows) and len({r[c] for r in rows}) == len(rows)), "")
        if not tag:
            raise ValueError("查詢結果有好幾列，但沒有欄位能分辨每一列是哪個點位。請改成只留最新一列，或加上點位名稱欄位")
    for r in rows:
        for c in cols:
            if c in (tag, when) or isinstance(r[c], bool) or r[c] is None:
                continue
            try:
                v = number(r[c])
            except (ValueError, TypeError):
                continue
            name = str(r[tag]).strip() if tag else ""
            only = sum(x not in (tag, when) for x in cols) == 1
            yield point(name if name and only else f"{name}　{c}".strip(), v, {"column": c, **({"where": {tag: name}} if tag else {})}, **hint(name if name and only else f"{name} {c}".strip()), **extra)


def _is_time(name: str, v) -> bool:
    if isinstance(v, (int, float)) and re.search(r"time|date|stamp|\bts\b|_at$|時間|日期", name):       # Unix 時間，秒或毫秒
        return 1e9 < v < 4e9 or 1e12 < v < 4e12
    return isinstance(v, datetime) or isinstance(v, str) and bool(re.match(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}[ T]\d", v.strip()))


HOW = {"bacnet-ip": bacnet, "snmp": snmp, "opc-ua": opcua, "mqtt": mqtt, "rest": rest, "database": database}


# ---------------------------------------------------------------- 背景工作
class Find:
    """在背景找，畫面定時來問找到哪些。busy：BACnet 正在收集時，借用那條線路（同一個 UDP 埠不能開兩次）。"""

    def __init__(self, line: Line, ask: dict, busy=None):
        self.line, self.busy = line, busy
        self.ask = {"target": str(ask.get("target") or "").strip()[:2000], "start": str(ask.get("start") or "").strip()[:500], "filter": str(ask.get("filter") or "").strip()[:500],
                    "url": str(ask.get("url") or "")[:2000], "query": str(ask.get("query") or "")[:20000],
                    "seconds": int(ask["seconds"]) if ask.get("seconds") in LISTEN_S else 30}
        self.points: list[dict] = []
        self.note, self.error, self.running = "", "", True
        self.stop_flag, self.end = threading.Event(), time.monotonic() + MAX_S
        self.thread = threading.Thread(target=self._run, daemon=True, name="find-points")
        self.thread.start()

    def _guard(self) -> None:
        if self.stop_flag.is_set() or self.busy is not None and self.busy.stop_flag.is_set():
            raise Stopped("已停止，下面是到目前為止找到的")
        if time.monotonic() > self.end:
            raise Stopped(f"找了 {MAX_S // 60} 分鐘還沒找完，下面是到目前為止找到的。可以縮小範圍再找一次")

    def _collect(self, *extra) -> None:
        for p in HOW[self.line.protocol](self.line, self.ask, self._guard, *extra):
            self.points.append(p)
            if len(self.points) >= MAX_POINTS:
                raise Stopped(f"點位超過 {MAX_POINTS:,} 個，只列出前面的。可以縮小範圍再找一次")

    def _run(self) -> None:
        try:
            if self.busy is not None:
                self.busy.ask(lambda: self._collect(self.busy.client), MAX_S + 60)
            else:
                self._collect()
        except Stopped as e:
            self.note = str(e)
        except (CommError, ValueError) as e:        # ConfigError 也是 ValueError
            self.error = str(e)
        except Exception as e:
            self.error = f"沒有預期到的錯誤（{type(e).__name__}：{str(e)[:150]}）"
        finally:
            self.running = False

    def state(self, seen: int = 0) -> dict:
        n = len(self.points)
        return {"running": self.running, "count": n, "points": self.points[seen:n], "note": self.note, "error": self.error}

    def stop(self) -> None:
        self.stop_flag.set()
