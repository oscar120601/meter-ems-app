"""OPC UA 收集與點位瀏覽（用 asyncua）。只讀取，不寫入，也不呼叫方法。"""
from __future__ import annotations

import asyncio
import csv
import logging
import socket
import threading
from dataclasses import dataclass
from pathlib import Path

from asyncua import Client, ua

from . import templates as T
from .config import Device, Line, secret
from .errors import CommError
from .files import strip_login
from .payload import number
from .scheduler import LineWorker

log = logging.getLogger("meter_ems")
MAX_NODES = 100                     # 一次最多讀幾個節點
APP_URI = "urn:meter-ems:client"
SPLIT = {ua.StatusCodes.BadTooManyOperations, ua.StatusCodes.BadResponseTooLarge, ua.StatusCodes.BadEncodingLimitsExceeded,
         ua.StatusCodes.BadRequestTooLarge}
LOGIN = {ua.StatusCodes.BadUserAccessDenied, ua.StatusCodes.BadIdentityTokenRejected, ua.StatusCodes.BadIdentityTokenInvalid}
CERT = {ua.StatusCodes.BadSecurityChecksFailed, ua.StatusCodes.BadCertificateUntrusted, ua.StatusCodes.BadCertificateInvalid}


@dataclass
class NodeRead:
    regs: list[T.Node]

    @property
    def size(self) -> int:
        return 4 * len(self.regs)

    def covers(self, r) -> bool:
        return r in self.regs


def make_reads(regs, _gap: int = 0) -> list[NodeRead]:
    regs = sorted(set(regs), key=lambda r: r.node)
    return [NodeRead(regs[i:i + MAX_NODES]) for i in range(0, len(regs), MAX_NODES)]


class OpcUaClient:
    """在自己的執行緒跑 asyncio，對外提供同步的讀取。連線會一直留著，斷了下次讀取時重連。"""

    guard = None                    # 找點位時用：每次問之前先呼叫，可以丟 Stopped 停下來

    def __init__(self, url: str, timeout: float = 3.0, username: str = "", password: str | None = None,
                 security: str = "", cert: str = "", key: str = ""):
        self.url, self.timeout, self.username, self.password = url, timeout, username, password
        self.security, self.cert, self.key = security, cert, key
        self.client: Client | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        for n in ("asyncua", "asyncua.client.client", "asyncua.client.ua_client"):
            logging.getLogger(n).setLevel(logging.CRITICAL)             # 斷線由排程記錄，不要每次都印整串錯誤

    def _call(self, coro, timeout: float):
        if self.loop is None:
            self.loop = asyncio.new_event_loop()
            threading.Thread(target=self.loop.run_forever, daemon=True, name="opcua").start()
        f = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return f.result(timeout)
        except BaseException:
            f.cancel()
            raise

    async def _connect(self) -> Client:
        c = Client(self.url, timeout=self.timeout)
        c.name, c.application_uri = "meter-ems", APP_URI
        if self.username:
            c.set_user(self.username)
            c.set_password(self.password or "")
        if self.security:
            await c.set_security_string(f"{self.security},SignAndEncrypt,{self.cert},{self.key}")
        await c.connect()
        return c

    def run(self, coro_fn, timeout: float | None = None):
        """執行 coro_fn(client)，並把 asyncua 的各種錯誤轉成共用的 CommError。"""
        if self.guard:
            self.guard()
        try:
            if self.client is None:
                self.client = self._call(self._connect(), self.timeout * 3 + 2)
            return self._call(coro_fn(self.client), timeout or self.timeout + 2)
        except ua.UaStatusCodeError as e:
            if e.code in SPLIT:
                raise CommError("一次讀太多點位，伺服器不接受", "exception", 2) from None
            self.drop()
            if e.code in LOGIN:
                raise CommError("OPC UA 伺服器拒絕登入，請核對帳號密碼", "connect") from None
            if e.code in CERT:
                raise CommError("OPC UA 伺服器還沒信任本軟體的憑證，請到伺服器端按信任", "connect") from None
            raise CommError(f"OPC UA 伺服器回應錯誤（{type(e).__name__}）", "connect") from None
        except (TimeoutError, asyncio.CancelledError):
            self.drop()
            raise CommError("OPC UA 伺服器沒有回應", "connect") from None
        except FileNotFoundError as e:
            self.drop()
            raise CommError(f"找不到憑證檔 {e.filename}", "connect") from None
        except Exception as e:
            self.drop()
            why = strip_login(str(e).split("\n")[0])[:150] or type(e).__name__
            raise CommError(f"連不到 {strip_login(self.url)}（{why}）", "connect") from None

    def read(self, nodes: list[str]) -> tuple[dict[str, float], dict[str, str]]:
        """回傳 ({節點: 值}, {節點: 沒有值的原因})。"""
        async def go(c: Client):
            return await c.read_attributes([c.get_node_from_string(n) for n in nodes])
        ok, bad = {}, {}
        for n, dv in zip(nodes, self.run(go)):
            code = dv.StatusCode
            if code is not None and not code.is_good():             # 品質不良的值可能是斷線前的舊值，不採用
                bad[n] = code.name
                continue
            try:
                ok[n] = number(dv.Value.Value)
            except (AttributeError, TypeError, ValueError, OverflowError):
                bad[n] = "不是數值"
        return ok, bad

    def drop(self) -> None:
        c, self.client = self.client, None
        if c is not None:
            try:
                self._call(c.disconnect(), 3)
            except Exception:
                pass

    def close(self) -> None:
        self.drop()
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)
        self.loop = None


def client_for(line: Line) -> OpcUaClient:
    o = line.options
    url = line.host if "://" in line.host else f"opc.tcp://{line.host}:{line.port}"
    return OpcUaClient(url, line.timeout_s, str(o.get("username") or ""), secret(line), str(o.get("security") or ""),
                       str(o.get("cert") or ""), str(o.get("key") or ""))


class OpcUaWorker(LineWorker):
    make_reads = staticmethod(make_reads)
    make_client = staticmethod(client_for)
    probe_s = 60                                    # 問的是伺服器，不是串在同一條線上的電表，可以早點再試

    @property
    def address(self) -> str:
        return strip_login(self.client.url)

    def _fetch(self, device: Device, rd: NodeRead) -> dict:
        ok, bad = self.client.read(list(dict.fromkeys(r.node for r in rd.regs)))
        h = self.health[device.id]
        h.unsupported -= {r for r in rd.regs if r.node in ok}
        h.unsupported |= {r for r in rd.regs if r.node in bad}      # 伺服器重新載入設定時會短暫找不到節點，所以每次都再問
        if not ok:
            why = next(iter(bad.values()))
            raise CommError("伺服器上沒有這些節點，請核對 node" if why == "BadNodeIdUnknown" else f"伺服器回報品質不良（{why}）", "protocol")
        return ok


# ---------------------------------------------------------------- 瀏覽點位
COLUMNS = ["節點", "路徑", "名稱", "目前值", "量測代號", "迴路名稱", "分類", "樓層", "scale"]
MAX_SCAN = 20000


def scan(client: OpcUaClient, start: str = "", limit: int = MAX_SCAN) -> list[dict]:
    return list(iter_scan(client, start, limit))


def iter_scan(client: OpcUaClient, start: str = "", limit: int = MAX_SCAN):
    """從 Objects（或指定的節點）往下找所有數值變數。一層一層、一個一個問。"""
    async def children(c: Client, nid):
        mask = ua.NodeClass.Object | ua.NodeClass.Variable
        return [(d.NodeId, d.BrowseName.Name or "", d.NodeClass) for d in await c.get_node(nid).get_children_descriptions(nodeclassmask=mask)]
    root = ua.NodeId.from_string(start) if start else ua.NodeId(ua.ObjectIds.ObjectsFolder)
    seen, todo, found, n = {root}, [(root, "")], [], 0
    while todo and n < limit:
        nid, path = todo.pop(0)
        for cid, name, kind in client.run(lambda c, n=nid: children(c, n), client.timeout * 5):
            if cid in seen or cid.NamespaceIndex == 0:              # 0 是伺服器自己的狀態資訊
                continue
            seen.add(cid)
            where = f"{path}/{name}" if path else name
            if kind == ua.NodeClass.Variable:
                found.append((cid.to_string(), where, name))
                n += 1
            todo.append((cid, where))
        while len(found) >= 50:
            yield from _values(client, found[:50])
            del found[:50]
    if n >= limit:
        log.warning("點位超過 %d 個，只列出前面的；可以用 --start 指定從哪個節點開始", limit)
    if found:
        yield from _values(client, found)


def _values(client: OpcUaClient, part: list[tuple]):
    ok, bad = client.read([n for n, _, _ in part])
    for n, where, name in part:
        if bad.get(n) != "不是數值":
            yield dict(zip(COLUMNS, [n, where, name, round(ok[n], 3) if n in ok else bad[n], "", "", "", "", ""]))


def site_from_scan(path: str | Path, name: str, url: str, options: dict | None = None) -> tuple[dict, list[str]]:
    """瀏覽結果 → 案場設定。只轉有填「迴路名稱」的列；同名稱的列合成一個迴路。"""
    from .quantities import QUANTITIES
    devs: dict[str, dict] = {}
    notes = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        if not {"節點", "量測代號", "迴路名稱"} <= set(rd.fieldnames or []):
            raise T.ConfigError("這不是 opcua-scan 產生的檔案：缺少「節點、量測代號、迴路名稱」欄位")
        for i, r in enumerate(rd, 2):
            title, q = (r["迴路名稱"] or "").strip(), (r["量測代號"] or "").strip()
            if not title:
                continue
            if q not in QUANTITIES:
                notes.append(f"第 {i} 列「{title}」：量測代號「{q}」不認得，未轉入")
                continue
            d = devs.setdefault(title, {"id": f"opc{len(devs) + 1}", "name": title, "line": "OPC", "category": r.get("分類") or "未分類",
                                        "area": r.get("樓層") or "", "points": {}})
            if q in d["points"]:
                notes.append(f"第 {i} 列「{title}」：同一個迴路已經有 {q}，未轉入")
                continue
            try:
                scale = float(r.get("scale") or 1)
            except ValueError:
                notes.append(f"第 {i} 列「{title}」：scale「{r['scale']}」不是數字，未轉入")
                continue
            d["points"][q] = {"node": r["節點"], **({"scale": scale} if scale != 1 else {})}
    if not devs:
        raise T.ConfigError("沒有可以轉入的列，請先在 CSV 填「量測代號」和「迴路名稱」")
    return {"site": {"name": name, "utc_offset_h": 8, "carbon_factor": 0.467, "raw_days": 90},
            "lines": [{"id": "OPC", "name": "OPC UA", "protocol": "opc-ua", "host": url, **(options or {}), "interval_s": 60, "slow_interval_s": 300}],
            "devices": list(devs.values())}, notes


def make_cert(folder: str | Path) -> tuple[Path, Path]:
    """產生本軟體連加密伺服器用的自簽憑證，效期 10 年。"""
    from asyncua.crypto.cert_gen import dump_private_key_as_pem, generate_private_key, generate_self_signed_app_certificate
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    from cryptography.x509.oid import ExtendedKeyUsageOID
    d = Path(folder)
    cert, key = d / "opcua-cert.der", d / "opcua-key.pem"
    if cert.exists() or key.exists():
        raise T.ConfigError(f"{d} 裡已經有憑證，伺服器端可能已經信任它，所以不覆蓋")
    k = generate_private_key()
    c = generate_self_signed_app_certificate(k, "meter-ems", {}, [x509.UniformResourceIdentifier(APP_URI), x509.DNSName(socket.gethostname())],
                                             extended=[ExtendedKeyUsageOID.CLIENT_AUTH], days=3650)
    d.mkdir(parents=True, exist_ok=True)
    key.write_bytes(dump_private_key_as_pem(k))
    key.chmod(0o600)
    cert.write_bytes(c.public_bytes(Encoding.DER))
    return cert, key
