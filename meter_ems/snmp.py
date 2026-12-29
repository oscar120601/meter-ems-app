"""SNMP 收集與點位掃描（用 pysnmp）。只送 GET 和 GETNEXT／GETBULK，不送 SET。

常見來源：UPS、機房 PDU、網路型溫濕度計、交換器。一條線路是「用同一組帳號的一群設備」，
每台設備寫自己的 IP；同一條線路一次只問一台，沒回應就降頻，設備拒絕就拆小再問。
"""
from __future__ import annotations

import asyncio
import csv
import logging
import re
import struct
import threading
from dataclasses import dataclass
from pathlib import Path

from pyasn1.type import univ
from pysnmp.hlapi.v3arch import asyncio as sn
from pysnmp.error import PySnmpError
from pysnmp.proto import errind, rfc1155, rfc1902, rfc1905

from . import templates as T
from . import units
from .config import Device, Line, secret
from .errors import CommError
from .payload import number
from .quantities import QUANTITIES
from .scheduler import LineWorker

log = logging.getLogger("meter_ems")
PORT = 161
MAX_OIDS = 20                       # 一次最多問幾個；太多時回應會超過一個封包
AUTH = {"MD5": sn.usmHMACMD5AuthProtocol, "SHA": sn.usmHMACSHAAuthProtocol, "SHA224": sn.usmHMAC128SHA224AuthProtocol,
        "SHA256": sn.usmHMAC192SHA256AuthProtocol, "SHA384": sn.usmHMAC256SHA384AuthProtocol, "SHA512": sn.usmHMAC384SHA512AuthProtocol}
PRIV = {"DES": sn.usmDESPrivProtocol, "AES": sn.usmAesCfb128Protocol, "AES192": sn.usmAesCfb192Protocol, "AES256": sn.usmAesCfb256Protocol}
TOO_BIG, NO_SUCH_NAME, GEN_ERR = 1, 2, 5
WHY = {     # SNMPv3 設備會說明為什麼不給讀；v1、v2c 名稱不對時設備通常完全不回應
    errind.UnknownUserName: "設備沒有這個 SNMPv3 使用者", errind.UnknownSecurityName: "設備沒有這個 SNMPv3 使用者",
    errind.WrongDigest: "SNMPv3 驗證密碼或驗證方式不對", errind.AuthenticationFailure: "SNMPv3 驗證密碼或驗證方式不對",
    errind.DecryptionError: "SNMPv3 加密密碼或加密方式不對", errind.UnsupportedSecurityLevel: "設備要求的 SNMPv3 安全等級和設定不同",
}


@dataclass
class OidRead:
    regs: list[T.Oid]

    @property
    def size(self) -> int:
        return 4 * len(self.regs)

    def covers(self, r) -> bool:
        return r in self.regs


def make_reads(regs, _gap: int = 0) -> list[OidRead]:
    regs = sorted(set(regs), key=lambda r: (_key(r.oid), r.scale, r.add))
    return [OidRead(regs[i:i + MAX_OIDS]) for i in range(0, len(regs), MAX_OIDS)]


def _key(oid: str) -> tuple:
    return tuple(int(x) for x in oid.split("."))


def value(v) -> float:
    """SNMP 的值換成數字；設備常把小數寫成文字，例如 "23.5"。"""
    if isinstance(v, univ.OctetString):
        b = bytes(v)
        if len(b) == 7 and b[:3] == b"\x9f\x78\x04":                # net-snmp 的浮點數
            return struct.unpack(">f", b[3:])[0]
        return number(b.decode("utf-8", "replace").strip("\0 \r\n"))
    if isinstance(v, univ.Integer):
        return float(int(v))
    raise ValueError("不是數值")


class SnmpClient:
    """在自己的執行緒跑 asyncio，對外提供同步的讀取。"""

    guard = None                    # 找點位時用：每次問之前先呼叫，可以丟 Stopped 停下來

    def __init__(self, version: str = "2c", community: str = "public", timeout: float = 3.0, username: str = "",
                 auth: str = "", auth_password: str = "", priv: str = "", priv_password: str = ""):
        self.version, self.timeout = version, timeout
        if version == "3":
            keys = {"authKey": auth_password, "authProtocol": AUTH[auth]} if auth else {}
            keys |= {"privKey": priv_password, "privProtocol": PRIV[priv]} if priv else {}
            self.user = sn.UsmUserData(username, **keys)
        else:
            self.user = sn.CommunityData(community, mpModel=0 if version == "1" else 1)
        self.engines: dict[str, sn.SnmpEngine] = {}             # v3 要記住每台設備的識別碼和時間，一台一份才不會互相影響
        self.wraps: set[tuple[str, str]] = set()                    # 哪些點位是 32 位元計數器，滿了會從 0 重新起算
        self.loop: asyncio.AbstractEventLoop | None = None

    def run(self, address: str, coro_fn, timeout: float | None = None):
        if self.guard:
            self.guard()
        if self.loop is None:
            self.loop = asyncio.SelectorEventLoop()                 # 原因同 bacnet.py
            threading.Thread(target=_spin, args=(self.loop,), daemon=True, name="snmp").start()
        f = asyncio.run_coroutine_threadsafe(coro_fn(), self.loop)
        try:
            return f.result(timeout or self.timeout * 3 + 2)        # v3 第一次要先問對方的識別碼和時間
        except TimeoutError:
            f.cancel()
            self.reset(address)
            raise CommError(self.silent, "timeout") from None
        except CommError:
            if self.version == "3":                                 # 設備重開後，記住的識別碼和時間可能不能再用
                self.reset(address)
            raise
        except OSError as e:
            self.reset(address)
            raise CommError(f"網路錯誤（{e}）", "connect") from None
        except Exception as e:
            self.reset(address)
            raise CommError(f"回應格式不符（{type(e).__name__}）", "protocol") from None

    @property
    def silent(self) -> str:
        return "設備沒有回應" if self.version == "3" else "設備沒有回應，請核對 IP，以及設備的 SNMP 是否開啟、community 是否相同"

    def _slot(self, address: str) -> str:
        return address if self.version == "3" else ""

    def reset(self, address: str | None = None) -> None:
        """address：只重來這一台；沒寫就全部。"""
        gone = [e for k in ([self._slot(address)] if address is not None else list(self.engines)) if (e := self.engines.pop(k, None))]
        if gone and self.loop:
            async def shut():
                for e in gone:
                    e.close_dispatcher()
            try:
                asyncio.run_coroutine_threadsafe(shut(), self.loop).result(3)
            except Exception:                                       # 收不掉也不影響下一次
                pass

    def close(self) -> None:
        self.reset()
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)
        self.loop = None

    async def _ask(self, cmd, address: str, oids: list[str], *head) -> list:
        host, _, port = address.partition(":")
        eng = self.engines.get(self._slot(address))
        if eng is None:
            eng = self.engines[self._slot(address)] = sn.SnmpEngine()
        try:                                                        # 重試由排程決定
            to = await sn.UdpTransportTarget.create((host, int(port or PORT)), timeout=self.timeout, retries=0)
        except PySnmpError:
            raise CommError(f"找不到「{host}」這台設備的位址", "protocol") from None
        err, status, _, binds = await cmd(eng, self.user, to, sn.ContextData(), *head,
                                          *[sn.ObjectType(sn.ObjectIdentity(o)) for o in oids], lookupMib=False)
        if err:
            if isinstance(err, errind.RequestTimedOut):
                raise CommError(self.silent, "timeout")
            raise CommError(next((m for k, m in WHY.items() if isinstance(err, k)), f"設備拒絕讀取（{err}）"), "protocol")
        if int(status) == GEN_ERR:
            raise CommError("設備暫時不能讀取", "exception", 4)
        if int(status):
            raise CommError("設備說沒有這些點位" if int(status) == NO_SUCH_NAME else "設備拒絕讀取", "exception", 2)
        return [(str(k), v) for k, v in binds]

    def read(self, address: str, oids: list[str]) -> tuple[dict[str, float], set[str]]:
        """回傳 ({OID: 值}, 設備說不存在或不是數值的 OID)。"""
        out, gone = {}, set()
        for k, v in self.run(address, lambda: self._ask(sn.get_cmd, address, oids)):
            if isinstance(v, (rfc1902.Counter32, rfc1155.Counter)):
                self.wraps.add((address, k))
            try:
                out[k] = value(v)
            except ValueError:
                gone.add(k)
        return out, gone

    def walk(self, address: str, start: str, limit: int = 5000) -> list[tuple[str, object]]:
        """從 start 往下列出所有的值。"""
        out, at = [], start
        while len(out) < limit:
            if self.version == "1":
                try:
                    got = self.run(address, lambda: self._ask(sn.next_cmd, address, [at]))
                except CommError as e:
                    if e.refused:                                   # v1 用這個錯誤表示已經到最後
                        break
                    raise
            else:
                got = self.run(address, lambda: self._ask(sn.bulk_cmd, address, [at], 0, 25))
            for k, v in got:
                if not k.startswith(start + ".") or _key(k) <= _key(at) or isinstance(v, rfc1905.EndOfMibView):
                    return out
                out.append((k, v))
                at = k
            if not got:
                break
        return out


def _spin(loop: asyncio.AbstractEventLoop) -> None:
    try:
        loop.run_forever()
    finally:
        loop.close()


def client_for(line: Line) -> SnmpClient:
    o = line.options
    return SnmpClient(str(o.get("version", "2c")), secret(line, "community") or "public", line.timeout_s, str(o.get("username") or ""),
                      str(o.get("auth") or ""), secret(line, "auth_password") or "", str(o.get("priv") or ""), secret(line, "priv_password") or "")


UPTIME = "1.3.6.1.2.1.1.3.0"        # 設備開機多久了，單位 0.01 秒
FULL = 2 ** 32
NEAR = FULL // 20                   # 兩次讀取之間不會走超過 5%；超過就不當成計滿


class SnmpWorker(LineWorker):
    make_reads = staticmethod(make_reads)
    make_client = staticmethod(client_for)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.counters = {f"{c.id}:{q}": (d.address, p) for d in self.devices for c in d.circuits for q, p in c.points.items() if QUANTITIES[q].counter}
        self.raw: dict[tuple[str, str], float] = {}
        self.last: dict[str, tuple[float, float, dict[str, float]]] = {}       # {點位: (時間, 讀數, 各 OID 的原始值)}
        self.store, self.sink = self.sink, self._watch

    def _watch(self, now: float, rows: list) -> None:
        self.store(now, rows)
        for pid, v in rows:
            if pid in self.counters:
                try:
                    self._full(pid, v, now)
                except Exception:
                    log.exception("計數器計滿登記失敗（%s），請在「資料品質」手動登記", pid)

    def _full(self, pid: str, v: float, now: float) -> None:
        """32 位元計數器計滿後從 0 起算：登記成一筆換表，前後的度數才接得起來。

        設備重開也會從 0 起算，那種情況不知道重開前走了多少，不能自動補；用設備的開機時間分辨。
        """
        address, p = self.counters[pid]
        raw = {r.oid: self.raw[address, r.oid] for r in p.regs}
        was, self.last[pid] = self.last.get(pid), (now, v, raw)
        if not was or not any(raw[o] < was[2][o] for o in raw):
            return
        grown = 0.0                                 # 設備的單位，最後才換成標準單位；位移不影響增加多少
        for r in p.regs:
            step = raw[r.oid] - was[2][r.oid]
            if step < 0:
                step += FULL
                if (address, r.oid) not in self.client.wraps or step > NEAR:
                    return
            grown += step * r.scale
        if grown <= 0 or not self._stayed_on(address, now - was[0]):
            return
        self.wrapped(pid, int(now), was[1] + grown * p.k, v)

    def _stayed_on(self, address: str, seconds: float) -> bool:
        try:
            up = self.client.read(address, [UPTIME])[0].get(UPTIME)
        except CommError:
            return False
        return up is not None and up / 100 > seconds + 2

    @property
    def address(self) -> str:
        first = self.devices[0].address if self.devices else ""
        return first if len(self.devices) < 2 else f"{first} 等 {len({d.address for d in self.devices})} 台"

    def _fetch(self, device: Device, rd: OidRead) -> dict:
        mem, gone = self.client.read(device.address, list(dict.fromkeys(r.oid for r in rd.regs)))
        if gone:                                    # 不存在的點位記下來，之後不再問
            self.health[device.id].unsupported |= {r for r in rd.regs if r.oid in gone}
            rd.regs[:] = [r for r in rd.regs if r.oid not in gone]
        self.raw |= {(device.address, k): v for k, v in mem.items()}
        return mem


# ---------------------------------------------------------------- 掃描
COLUMNS = ["設備位址", "設備名稱", "OID", "說明", "目前值", "單位", "scale", "換算單位", "量測代號", "迴路名稱", "分類", "樓層"]
UPS = "1.3.6.1.2.1.33.1"
SENSOR = "1.3.6.1.2.1.99.1.1.1"
STARTS = (UPS, SENSOR, "1.3.6.1.4.1")           # UPS 標準點位、感測器標準點位、各廠牌自己的點位
SYS_NAME, SYS_DESCR = "1.3.6.1.2.1.1.5.0", "1.3.6.1.2.1.1.1.0"
# (說明, 單位, 量測代號, 倍率)。倍率只管小數位，單位由「換算單位」換
KNOWN = {   # RFC 1628（UPS-MIB）；表格欄位的最後一碼是第幾相
    f"{UPS}.2.4": ("電池剩餘電量", "%", "", 1), f"{UPS}.2.5": ("電池電壓", "0.1 V", "", .1), f"{UPS}.2.7": ("電池溫度", "°C", "temp_c", 1),
    f"{UPS}.3.3.1.2": ("輸入頻率", "0.1 Hz", "freq_hz", .1), f"{UPS}.3.3.1.3": ("輸入電壓", "V", "", 1),
    f"{UPS}.3.3.1.4": ("輸入電流", "0.1 A", "", .1), f"{UPS}.3.3.1.5": ("輸入功率", "W", "power_kw", 1),
    f"{UPS}.4.2": ("輸出頻率", "0.1 Hz", "freq_hz", .1), f"{UPS}.4.4.1.2": ("輸出電壓", "V", "", 1),
    f"{UPS}.4.4.1.3": ("輸出電流", "0.1 A", "", .1), f"{UPS}.4.4.1.4": ("輸出功率", "W", "power_kw", 1),
    f"{UPS}.4.4.1.5": ("輸出負載率", "%", "load_pct", 1),
}
# RFC 3433（ENTITY-SENSOR-MIB）的量測種類 → (說明, 單位, 量測代號, 倍率)
KINDS = {3: ("交流電壓", "V", "voltage_ll", 1), 4: ("直流電壓", "V", "", 1), 5: ("電流", "A", "current_avg", 1), 6: ("功率", "W", "power_kw", 1),
         7: ("頻率", "Hz", "freq_hz", 1), 8: ("溫度", "°C", "temp_c", 1), 9: ("相對濕度", "%", "humidity_pct", 1), 11: ("風量", "立方公尺/分", "airflow_cmh", 1),
         10: ("轉速", "rpm", "speed_rpm", 1)}


def _known(oid: str) -> tuple:
    return next((v for k, v in KNOWN.items() if oid.startswith(k + ".")), ("", "", "", 1))


def unit_id(text: str, q: str) -> str:
    """「0.1 V」「W」→ 單位代號；已經是標準單位就空白。"""
    if q not in QUANTITIES:
        return ""
    dim = QUANTITIES[q].dim
    uid = units.find(re.sub(r"^[\d.]+ ", "", text), dim)[0]
    return "" if uid is None or uid == units.standard(dim).id else uid


def scan(client: SnmpClient, address: str, start: str = "") -> list[dict]:
    return list(iter_scan(client, address, start))


def iter_scan(client: SnmpClient, address: str, start: str = ""):
    """列出一台設備上所有數值點位。"""
    names = {}
    for o in (SYS_NAME, SYS_DESCR):                 # 分開問：v1 只要缺一個，整筆都會被拒絕
        try:
            names |= dict(client.run(address, lambda o=o: client._ask(sn.get_cmd, address, [o])))
        except CommError as e:
            if e.kind != "exception":
                raise
    title = next((t for o in (SYS_NAME, SYS_DESCR) if isinstance(names.get(o), univ.OctetString)
                  and (t := bytes(names[o]).decode("utf-8", "replace").strip("\0 \r\n"))), address)[:60]
    for s in (start.strip("."),) if start else STARTS:
        got = client.walk(address, s)
        sensors = _sensors(dict(got)) if s == SENSOR else None
        for oid, v in got:
            try:
                x = value(v)
            except ValueError:
                continue
            if sensors is not None and oid not in sensors:
                continue                            # 感測器表格裡的種類、倍率等說明欄位
            text, unit, q, scale = (sensors or {}).get(oid) or _known(oid)
            yield dict(zip(COLUMNS, [address, title, oid, text, round(x, 6), unit, "" if scale == 1 else f"{scale:.6g}", unit_id(unit, q), q, "", "", ""]))


def _sensors(got: dict) -> dict:
    """感測器表格：依種類、倍率、小數位數算出單位和換算。"""
    out = {}
    for oid in got:
        if not oid.startswith(f"{SENSOR}.4."):
            continue
        n = oid.rsplit(".", 1)[1]
        try:
            kind, mult, digits = (int(got[f"{SENSOR}.{c}.{n}"]) for c in (1, 2, 3))
        except (KeyError, ValueError):
            continue
        text, unit, q, scale = KINDS.get(kind, ("感測器", "", "", 1))
        out[oid] = (text, unit, q, scale * 10.0 ** (3 * (mult - 9) - digits))
    return out


def site_from_scan(path: str | Path, name: str, options: dict | None = None) -> tuple[dict, list[str]]:
    """掃描結果 → 案場設定。只轉有填「迴路名稱」的列；同一台設備、同名稱的列合成一個迴路。"""
    devs: dict[str, dict] = {}
    notes = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        if not {"設備位址", "OID", "量測代號", "迴路名稱"} <= set(rd.fieldnames or []):
            raise T.ConfigError("這不是 snmp-scan 產生的檔案：缺少「設備位址、OID、量測代號、迴路名稱」欄位")
        for i, r in enumerate(rd, 2):
            title, q = (r["迴路名稱"] or "").strip(), (r["量測代號"] or "").strip()
            if not title:
                continue
            if q not in QUANTITIES:
                notes.append(f"第 {i} 列「{title}」：量測代號「{q}」不認得，未轉入")
                continue
            try:
                scale = float(r.get("scale") or 1)
            except ValueError:
                notes.append(f"第 {i} 列「{title}」：scale「{r['scale']}」不是數字，未轉入")
                continue
            uid = (r.get("換算單位") or "").strip()                    # 舊版掃描的檔案沒有這一欄，倍率已經含單位
            try:
                T.unit_of(q, uid, f"第 {i} 列「{title}」")
            except T.ConfigError as e:
                notes.append(f"{e}，未轉入")
                continue
            a = r["設備位址"].strip()
            d = devs.setdefault(a, {"id": f"snmp{len(devs) + 1}", "name": r.get("設備名稱") or a, "line": "SNMP", "address": a, "circuits": []})
            c = next((c for c in d["circuits"] if c["name"] == title), None)
            if c is None:
                c = {"id": f"{d['id']}-{len(d['circuits']) + 1}", "name": title, "category": r.get("分類") or "未分類", "area": r.get("樓層") or "", "points": {}}
                d["circuits"].append(c)
            if q in c["points"]:
                notes.append(f"第 {i} 列「{title}」：同一個迴路已經有 {q}，未轉入")
                continue
            c["points"][q] = {"oid": r["OID"].strip(), **({"scale": scale} if scale != 1 else {}), **({"unit": uid} if uid else {})}
    if not devs:
        raise T.ConfigError("沒有可以轉入的列，請先在 CSV 填「量測代號」和「迴路名稱」")
    return {"site": {"name": name, "utc_offset_h": 8, "carbon_factor": 0.467, "raw_days": 90},
            "lines": [{"id": "SNMP", "name": "SNMP", "protocol": "snmp", **(options or {}), "interval_s": 60, "slow_interval_s": 300}],
            "devices": list(devs.values())}, notes
