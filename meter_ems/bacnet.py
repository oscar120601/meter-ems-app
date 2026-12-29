"""BACnet/IP 收集與設備掃描（用 bacpypes3）。只讀取，不寫入，也不訂閱 COV。

沿用 LineWorker 的排程：同一條線路一次只問一台，沒回應就降頻，設備拒絕就拆小再問。
"""
from __future__ import annotations

import asyncio
import csv
import logging
import re
import socket
import threading
from argparse import Namespace
from dataclasses import dataclass
from pathlib import Path

from bacpypes3.apdu import AbortPDU, ErrorPDU, ErrorRejectAbortNack
from bacpypes3.app import Application
from bacpypes3.basetypes import ErrorType, PropertyIdentifier
from bacpypes3.constructeddata import AnyAtomic
from bacpypes3.pdu import Address, LocalBroadcast
from bacpypes3.primitivedata import ObjectIdentifier

from . import templates as T
from .config import Device, Line
from .errors import CommError
from .importers import write_csv  # noqa: F401
from .quantities import QUANTITIES
from .scheduler import LineWorker
from .units import UNITS as MEASURE
from .units import standard

log = logging.getLogger("meter_ems")
MAX_OBJECTS = 20                    # 一次最多問幾個物件；太多時小型控制器會回不出來
NO_ANSWER = {8, 10}                 # abort 原因：applicationExceededReplyTime、tsmTimeout，當成沒回應
BAD_POINT = {"unknown-object", "unknown-property"}
TEMPORARY = ("operational-problem", "internal-error", "configuration-in-progress", "communication-disabled", "timeout")


@dataclass
class ObjRead:
    regs: list[T.Obj]

    @property
    def size(self) -> int:
        return 4 * len(self.regs)

    def covers(self, r) -> bool:
        return r in self.regs


def make_reads(regs, _gap: int = 0) -> list[ObjRead]:
    regs = sorted(set(regs), key=lambda r: (r.object.split(",")[0], int(r.object.split(",")[1]), r.property))
    return [ObjRead(regs[i:i + MAX_OBJECTS]) for i in range(0, len(regs), MAX_OBJECTS)]


def local_ip(target: str = "") -> str:
    """要連到 target 時，這台電腦會用哪個 IP（不會真的送封包）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((target or "192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def number(v) -> float:
    if isinstance(v, AnyAtomic):
        v = v.get_value()
    return float(v)                 # 開關量是列舉型別：inactive 0、active 1


def _spin(loop: asyncio.AbstractEventLoop) -> None:
    try:
        loop.run_forever()
    finally:
        loop.close()


class BacnetClient:
    """在自己的執行緒跑 asyncio，對外提供同步的讀取。"""

    guard = None                    # 找點位時用：每次問之前先呼叫，可以丟 Stopped 停下來

    def __init__(self, bind: str = "", port: int = 47808, timeout: float = 3.0, foreign: str = "", target: str = ""):
        ip, _, mask = bind.partition("/")
        ip = ip or local_ip(target)
        self.bind = f"{ip}/{mask or (32 if ip.startswith('127.') else 24)}"      # 本機位址沒有廣播，macOS 也不能綁定 127.0.0.255
        self.port, self.timeout, self.foreign = port, timeout, foreign
        self.app: Application | None = None
        self.loop: asyncio.AbstractEventLoop | None = None

    @property
    def address(self) -> str:
        return f"{self.bind.split('/')[0]}:{self.port}"

    def _start(self) -> None:
        ip = self.bind.split("/")[0]
        try:                                        # 先試一次，才能給看得懂的訊息
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.bind((ip, self.port))
        except OSError as e:
            raise CommError(f"本機 {ip} 的 UDP {self.port} 埠不能用，可能有其他 BACnet 軟體正在使用", "connect") from e
        # Windows 預設的 Proactor 迴圈，UDP 收到「對方沒開」之類的錯誤後可能不再接收；Selector 不會
        self.loop = asyncio.SelectorEventLoop()
        threading.Thread(target=_spin, args=(self.loop,), daemon=True, name="bacnet").start()

        async def make():
            app = Application.from_args(Namespace(
                name="meter-ems", instance=4194300, network=0, vendoridentifier=999, address=f"{self.bind}:{self.port}",
                foreign=self.foreign or None, ttl=60, bbmd=None))
            app.device_object.apduTimeout = int(self.timeout * 1000)
            app.device_object.numberOfApduRetries = 0             # 重試由排程決定
            return app
        try:
            self.app = self.call(make(), 10)
        except Exception:
            self.close()                            # 不收掉的話，每次重試都會多留一條執行緒
            raise

    def call(self, coro, timeout: float):
        f = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return f.result(timeout)
        except TimeoutError:
            f.cancel()
            raise CommError("設備沒有回應", "timeout") from None
        except ErrorRejectAbortNack as e:
            check(e)
        except OSError as e:
            raise CommError(f"網路錯誤（{e}）", "connect") from e

    def close(self) -> None:
        if self.loop:
            if self.app:
                async def shut(app):
                    app.close()
                    await asyncio.sleep(0.1)            # 讓系統真的放掉 UDP 埠，馬上重開才不會被占用
                try:
                    self.call(shut(self.app), 5)
                except CommError:
                    pass
            self.loop.call_soon_threadsafe(self.loop.stop)
        self.app = self.loop = None

    def run(self, coro_fn, timeout: float | None = None):
        if self.guard:
            self.guard()
        if self.app is None:
            self._start()
        return self.call(coro_fn(self.app), timeout or self.timeout + 2)

    def read(self, address: str, items: list[tuple[str, str]]) -> tuple[dict, set]:
        """回傳 ({(物件, 屬性): 值}, 設備說不存在的點位)。"""
        async def go(app):
            a = Address(address)
            if len(items) == 1:                     # 有些舊設備不支援一次讀多點
                o, p = items[0]
                v = await app.read_property(a, ObjectIdentifier(o), PropertyIdentifier(p))
                check(v)
                return [(items[0], v)]
            r = await app.read_property_multiple(a, [(ObjectIdentifier(o), [PropertyIdentifier(p)]) for o, p in items])
            check(r)
            names = {(str(ObjectIdentifier(o)), str(PropertyIdentifier(p))): (o, p) for o, p in items}
            return [(names.get((str(o), str(p))), v) for o, p, _, v in r]
        out, gone = {}, set()
        for k, v in self.run(go):
            if k is None:
                continue
            if isinstance(v, ErrorType):
                if str(v.errorCode) in BAD_POINT:
                    gone.add(k)
                continue
            try:
                out[k] = number(v)
            except (TypeError, ValueError):
                gone.add(k)                         # 文字之類不是數值的點位
        return out, gone


def check(r) -> None:
    """把 bacpypes3 回傳的錯誤轉成共用的 CommError。"""
    if r is None:
        raise CommError("回應格式不符", "protocol")
    if not isinstance(r, ErrorRejectAbortNack):
        return
    if isinstance(r, AbortPDU) and int(r.reason) in NO_ANSWER:
        raise CommError("設備沒有回應", "timeout")
    if isinstance(r, ErrorPDU) and "device-busy" in str(r):
        raise CommError("設備忙碌", "exception", 6)
    if isinstance(r, ErrorPDU) and any(x in str(r) for x in TEMPORARY):       # 設備自己暫時有狀況，不是點位不存在
        raise CommError(f"設備暫時不能讀取（{r}）", "exception", 4)
    raise CommError(f"設備拒絕讀取（{r}）", "exception", 2)


class BacnetWorker(LineWorker):
    make_reads = staticmethod(make_reads)

    def __init__(self, line: Line, devices: list[Device], sink, client=None, **kw):
        first = next((d.address for d in devices if d.address.count(".") == 3), "")
        client = client or BacnetClient(line.host, line.port, line.timeout_s, str(line.options.get("foreign", "")),
                                        (re.search(r"\d+(?:\.\d+){3}", first) or [""])[0])       # 可能寫成「網路號碼:IP:埠」
        super().__init__(line, devices, sink, client, **kw)

    @property
    def address(self) -> str:
        return f"本機 {self.client.address}"

    def _fetch(self, device: Device, rd: ObjRead) -> dict:
        mem, gone = self.client.read(device.address, [(r.object, r.property) for r in rd.regs])
        if gone:                                    # 不存在的點位記下來，之後不再問
            h = self.health[device.id]
            h.unsupported |= {r for r in rd.regs if (r.object, r.property) in gone}
            rd.regs[:] = [r for r in rd.regs if (r.object, r.property) not in gone]
        return mem


# ---------------------------------------------------------------- 掃描
UNITS = {   # BACnet 單位 → (先猜的量測代號, 單位代號)
    "watts": ("power_kw", "w"), "kilowatts": ("power_kw", "kw"), "megawatts": ("power_kw", "mw"), "horsepower": ("power_kw", "hp"),
    "watt-hours": ("energy_kwh", "wh"), "kilowatt-hours": ("energy_kwh", "kwh"), "megawatt-hours": ("energy_kwh", "mwh"),
    "volt-amperes-reactive": ("reactive_kvar", "var"), "kilovolt-amperes-reactive": ("reactive_kvar", "kvar"), "megavolt-amperes-reactive": ("reactive_kvar", "mvar"),
    "volt-amperes": ("apparent_kva", "va"), "kilovolt-amperes": ("apparent_kva", "kva"), "megavolt-amperes": ("apparent_kva", "mva"),
    "watt-hours-reactive": ("energy_kvarh", "varh"), "kilowatt-hours-reactive": ("energy_kvarh", "kvarh"), "megawatt-hours-reactive": ("energy_kvarh", "mvarh"),
    "volt-ampere-hours-reactive": ("energy_kvarh", "varh"), "kilovolt-ampere-hours-reactive": ("energy_kvarh", "kvarh"), "megavolt-ampere-hours-reactive": ("energy_kvarh", "mvarh"),
    "power-factor": ("pf", ""), "hertz": ("freq_hz", "hz"), "kilohertz": ("freq_hz", "khz"),
    "milliamperes": ("current_avg", "ma"), "amperes": ("current_avg", "a"), "millivolts": ("voltage_ll", "mv"), "volts": ("voltage_ll", "v"), "kilovolts": ("voltage_ll", "kv"),
    "degrees-celsius": ("temp_c", "c"), "degrees-fahrenheit": ("temp_c", "f"), "kelvin": ("temp_c", "k"),
    "delta-kelvin": ("delta_t_k", "k"), "delta-degrees-celsius": ("delta_t_k", "k"), "delta-degrees-fahrenheit": ("delta_t_k", "f"),
    "percent-relative-humidity": ("humidity_pct", "pct"),
    "liters-per-second": ("flow_lpm", "lps"), "liters-per-minute": ("flow_lpm", "lpm"), "liters-per-hour": ("flow_lpm", "lph"), "cubic-meters-per-day": ("flow_lpm", "m3d"),
    "us-gallons-per-minute": ("flow_lpm", "gpm_us"), "imperial-gallons-per-minute": ("flow_lpm", "gpm_uk"),
    "cubic-meters-per-hour": ("airflow_cmh", "m3h"), "cubic-meters-per-minute": ("airflow_cmh", "m3min"), "cubic-meters-per-second": ("airflow_cmh", "m3s"),
    "cubic-feet-per-minute": ("airflow_cmh", "cfm"), "cubic-feet-per-hour": ("gas_flow_m3h", "cfh"),
    "meters-per-second": ("air_speed_ms", "ms"), "feet-per-minute": ("air_speed_ms", "fpm"), "kilometers-per-hour": ("air_speed_ms", "kmh"),
    "liters": ("water_m3", "l"), "cubic-meters": ("water_m3", "m3"), "us-gallons": ("water_m3", "gal_us"), "imperial-gallons": ("water_m3", "gal_uk"), "cubic-feet": ("water_m3", "ft3"),
    "pascals": ("pressure_kpa", "pa"), "hectopascals": ("pressure_kpa", "hpa"), "kilopascals": ("pressure_kpa", "kpa"), "bars": ("pressure_kpa", "bar"), "millibars": ("pressure_kpa", "mbar"),
    "pounds-force-per-square-inch": ("pressure_kpa", "psi"), "inches-of-water": ("pressure_kpa", "inh2o"), "millimeters-of-water": ("pressure_kpa", "mmh2o"), "millimeters-of-mercury": ("pressure_kpa", "mmhg"),
    "tons-refrigeration": ("cooling_kw", "rt"), "btus-per-hour": ("cooling_kw", "btuh"), "kilo-btus-per-hour": ("cooling_kw", "mbh"),
    "ton-hours": ("cooling_kwh", "rth"), "megajoules": ("cooling_kwh", "mj"), "btus": ("cooling_kwh", "btu"), "mega-btus": ("cooling_kwh", "mmbtu"),
    "kilograms": ("steam_kg", "kg"), "metric-tonnes": ("steam_kg", "t"), "pounds-mass": ("steam_kg", "lb"),
    "kilograms-per-hour": ("steam_flow_kgh", "kgh"), "metric-tonnes-per-hour": ("steam_flow_kgh", "th"), "pounds-mass-per-hour": ("steam_flow_kgh", "lbh"),
    "parts-per-million": ("co2_ppm", "ppm"), "micrograms-per-cubic-meter": ("pm25_ugm3", "ugm3"), "milligrams-per-cubic-meter": ("pm25_ugm3", "mgm3"),
    "ph": ("water_ph", "ph"), "microsiemens-per-centimeter": ("conductivity_uscm", "uscm"), "millisiemens-per-centimeter": ("conductivity_uscm", "mscm"),
    "milligrams-per-liter": ("chlorine_mgl", "mgl"), "nephelometric-turbidity-unit": ("turbidity_ntu", "ntu"),
    "revolutions-per-minute": ("speed_rpm", "rpm"), "hours": ("run_hours", "h"), "minutes": ("run_hours", "min"), "seconds": ("run_hours", "s"),
    "meters": ("water_level_m", "m"), "centimeters": ("water_level_m", "cm"), "millimeters": ("water_level_m", "mm"),
}
COLUMNS = ["設備位址", "設備編號", "設備名稱", "物件", "物件名稱", "目前值", "單位", "量測代號", "迴路名稱", "分類", "樓層"]
SCAN_TYPES = ("analog-input", "analog-output", "analog-value", "binary-input", "binary-output", "binary-value",
              "multi-state-input", "multi-state-output", "multi-state-value", "accumulator", "large-analog-value")


def guess(units: str, name: str) -> str:
    """依單位猜量測項目；名稱看得出更明確的項目（例如送風溫度），而且用得上這個單位，就用名稱猜的。"""
    from .finder import guess as by_name
    q, uid = UNITS.get(units, ("", ""))
    named = by_name(name)
    if units == "percent":
        n = name.lower()
        return next((k for words, k in ((("rh", "humid", "濕度"), "humidity_pct"), (("damper", "dmpr", "風門"), "damper_pct"), (("valve", "vlv", "閥"), "valve_pct")) if any(w in n for w in words)),
                    named if named and QUANTITIES[named].dim == "percent" else "")
    return named if q and named and uid and uid in MEASURE[QUANTITIES[named].dim] and not units.startswith("delta-") else q


def unit_for(units: str, q: str) -> str:
    """BACnet 的單位用在量測項目 q 時的單位代號；已經是標準單位，或這個項目用不上，就回傳空白。"""
    if units == "percent":
        return ""
    uid = UNITS.get(units, ("", ""))[1]
    dim = QUANTITIES[q].dim if q in QUANTITIES else ""
    return uid if dim and uid in MEASURE[dim] and uid != standard(dim).id else ""


def scan(client: BacnetClient, target: str = "", wait: float = 5.0) -> list[dict]:
    return list(iter_scan(client, target, wait))


def iter_scan(client: BacnetClient, target: str = "", wait: float = 5.0):
    """找出設備並列出數值點位。一台一台、一批一批問，掃描時也不會塞住控制器。"""
    async def who(app):
        return await app.who_is(address=Address(target) if target else (None if client.foreign else LocalBroadcast()), timeout=wait)
    for dev in client.run(who, wait + 3):
        addr, inst = str(dev.pduSource), dev.iAmDeviceIdentifier[1]
        try:
            yield from _scan_device(client, addr, inst)
        except CommError as e:
            log.warning("設備 %s（%s）讀不到點位清單：%s", inst, addr, e)


def _scan_device(client: BacnetClient, addr: str, inst: int) -> list[dict]:
    did = ObjectIdentifier(("device", inst))

    async def prop(app, obj, name, i=None):
        v = await app.read_property(Address(addr), obj, PropertyIdentifier(name), i)
        check(v)
        return v
    dev_name = str(client.run(lambda a: prop(a, did, "object-name")))
    try:
        objs = list(client.run(lambda a: prop(a, did, "object-list"), client.timeout * 5))
    except CommError as e:
        if not e.refused:
            raise
        n = int(client.run(lambda a: prop(a, did, "object-list", 0)))      # 清單太長回不出來：一筆一筆讀
        objs = [client.run(lambda a, i=i: prop(a, did, "object-list", i)) for i in range(1, n + 1)]
    objs = [o for o in objs if str(o[0]) in SCAN_TYPES]
    names = ("object-name", "present-value", "units")

    async def many(app, part):
        r = await app.read_property_multiple(Address(addr), [(o, [PropertyIdentifier(p) for p in names]) for o in part])
        check(r)
        out: dict = {}
        for o, p, _, v in r:
            if v is not None and not isinstance(v, ErrorType):
                out.setdefault(str(o), {})[str(p)] = v
        return out

    async def single(app, o):
        out = {}
        for p in names:
            v = await app.read_property(Address(addr), o, PropertyIdentifier(p))
            if v is not None and not isinstance(v, ErrorRejectAbortNack):
                out[p] = v
        return {str(o): out}
    info: dict = {}
    for i in range(0, len(objs), 8):
        part = objs[i:i + 8]
        try:
            info |= client.run(lambda a: many(a, part), client.timeout + 2)
        except CommError as e:
            if not e.refused:
                raise
            for o in part:
                info |= client.run(lambda a: single(a, o), client.timeout * 3 + 2)
    rows = []
    for o in objs:
        x = info.get(str(o), {})
        name, units = str(x.get("object-name", "")), str(x.get("units", ""))
        v = x.get("present-value", "")
        rows.append(dict(zip(COLUMNS, [addr, inst, dev_name, str(o), name, round(float(v), 3) if isinstance(v, float) else str(v),
                                       units, guess(units, name), "", "", ""])))
    return rows


def site_from_scan(path: str | Path, name: str) -> tuple[dict, list[str]]:
    """掃描結果 → 案場設定。只轉有填「迴路名稱」的列；同一設備、同名稱的列合成一個迴路。"""
    devs: dict[str, dict] = {}
    notes = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        if not {"設備位址", "物件", "量測代號", "迴路名稱"} <= set(rd.fieldnames or []):
            raise T.ConfigError("這不是 bacnet-scan 產生的檔案：缺少「設備位址、物件、量測代號、迴路名稱」欄位")
        for i, r in enumerate(rd, 2):
            title, q = (r["迴路名稱"] or "").strip(), (r["量測代號"] or "").strip()
            if not title:
                continue
            if q not in QUANTITIES:
                notes.append(f"第 {i} 列「{title}」：量測代號「{q}」不認得，未轉入")
                continue
            did = f"dev{r['設備編號']}"
            d = devs.setdefault(did, {"id": did, "name": r.get("設備名稱") or did, "line": "BACNET", "address": r["設備位址"], "circuits": []})
            c = next((c for c in d["circuits"] if c["name"] == title), None)
            if c is None:
                c = {"id": f"{did}-{len(d['circuits']) + 1}", "name": title, "category": r.get("分類") or "未分類", "area": r.get("樓層") or "", "points": {}}
                d["circuits"].append(c)
            if q in c["points"]:
                notes.append(f"第 {i} 列「{title}」：同一個迴路已經有 {q}，未轉入")
                continue
            was = r.get("單位") or ""
            uid = unit_for(was, q)
            if was in UNITS and UNITS[was][1] and UNITS[was][1] not in MEASURE[QUANTITIES[q].dim]:
                notes.append(f"第 {i} 列「{title}」：設備的單位 {was} 不能用在{QUANTITIES[q].name}，未轉入")
                continue
            c["points"][q] = {"object": r["物件"], **({"unit": uid} if uid else {})}
    if not devs:
        raise T.ConfigError("沒有可以轉入的列，請先在 CSV 填「迴路名稱」")
    return {"site": {"name": name, "utc_offset_h": 8, "carbon_factor": 0.467, "raw_days": 90},
            "lines": [{"id": "BACNET", "name": "BACnet/IP", "protocol": "bacnet-ip", "host": "", "port": 47808, "interval_s": 60, "slow_interval_s": 300}],
            "devices": list(devs.values())}, notes
