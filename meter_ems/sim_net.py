"""試用與測試用的 BACnet、MQTT、OPC UA、REST API、資料庫、SNMP（只開在本機 127.0.0.1）。"""
from __future__ import annotations

import asyncio
import json
import socket
import socketserver
import sqlite3
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import scratch


def free_udp() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class BacnetDevices:
    """每台設備一個 UDP 埠。values(device) 回傳 {物件: 目前值}。"""

    def __init__(self, devices, values, refresh_s: float = 2.0):
        self.values, self.refresh_s = values, refresh_s
        self.loop = asyncio.SelectorEventLoop()          # 原因同 bacnet.py
        self.apps = []
        threading.Thread(target=self.loop.run_forever, daemon=True, name="sim-bacnet").start()
        asyncio.run_coroutine_threadsafe(self._start(devices), self.loop).result(20)

    async def _start(self, devices):
        from argparse import Namespace

        from bacpypes3.app import Application
        from bacpypes3.local.analog import AnalogInputObject
        from bacpypes3.local.binary import BinaryInputObject
        from bacpypes3.pdu import IPv4Address
        for n, d in enumerate(devices, 1):
            port = free_udp()
            # 遮罩用 32：不開廣播，macOS 不能綁定 127.0.0.255
            app = Application.from_args(Namespace(name=d.id, instance=1000 + n, network=0, vendoridentifier=999,
                                                  address=f"127.0.0.1/32:{port}", foreign=None, ttl=30, bbmd=None))
            for link in app.link_layers.values():
                # bacpypes3 在 Windows 上把收到的封包都標成廣播，設備端會因此不理會讀取請求；改回單播
                await link.server.ready()
                await asyncio.sleep(0)
                link.server.local_protocol.destination = IPv4Address(f"127.0.0.1:{port}")
            objs = {}
            for o, v in self.values(d).items():
                kind, i = o.split(",")
                cls = {"analog-input": AnalogInputObject, "binary-input": BinaryInputObject}[kind]
                extra = {"units": "no-units"} if cls is AnalogInputObject else {"polarity": "normal"}
                objs[o] = cls(objectIdentifier=(kind, int(i)), objectName=f"{d.id} {o}", presentValue=v, statusFlags=[0, 0, 0, 0],
                              eventState="normal", outOfService=False, **extra)
                app.add_object(objs[o])
            d.address = f"127.0.0.1:{port}"
            self.apps.append(app)
            self.loop.create_task(self._refresh(d, objs))

    async def _refresh(self, d, objs):
        while True:
            await asyncio.sleep(self.refresh_s)
            for o, v in self.values(d).items():
                objs[o].presentValue = v

    def shutdown(self):
        for a in self.apps:
            self.loop.call_soon_threadsafe(a.close)
        self.loop.call_soon_threadsafe(self.loop.stop)

    def server_close(self):
        pass


class MiniBroker(socketserver.ThreadingTCPServer):
    """最小的 MQTT 3.1.1 伺服器：接受連線和訂閱，定時把 messages() 的內容送給每個訂閱者。"""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, messages, period_s: float = 2.0):
        self.messages, self.period_s = messages, period_s
        super().__init__(("127.0.0.1", 0), _Session)
        threading.Thread(target=self.serve_forever, daemon=True, name="sim-mqtt").start()


def _length(n: int) -> bytes:
    out = b""
    while True:
        n, b = divmod(n, 128)
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def topic_matches_sub(sub: str, topic: str) -> bool:
    from paho.mqtt.client import topic_matches_sub as match
    return match(sub, topic)


class _Session(socketserver.StreamRequestHandler):
    def handle(self):
        topics: set[str] = set()
        lock, alive = threading.Lock(), threading.Event()
        alive.set()

        def send(data: bytes):
            with lock:
                self.wfile.write(data)

        def publish():
            while alive.is_set():
                try:
                    for t, body in self.server.messages().items():
                        if t in topics or any(topic_matches_sub(x, t) for x in list(topics)):
                            name = t.encode()
                            pkt = struct.pack(">H", len(name)) + name + (body if isinstance(body, bytes) else json.dumps(body).encode())
                            send(b"\x30" + _length(len(pkt)) + pkt)
                except OSError:
                    return
                time.sleep(self.server.period_s)
        try:
            while True:
                h = self.rfile.read(1)
                if not h:
                    return
                n = shift = 0
                while True:
                    b = self.rfile.read(1)[0]
                    n |= (b & 127) << shift
                    shift += 7
                    if not b & 128:
                        break
                body = self.rfile.read(n)
                kind = h[0] >> 4
                if kind == 1:
                    send(b"\x20\x02\x00\x00")
                    threading.Thread(target=publish, daemon=True).start()
                elif kind == 8:
                    i, codes = 2, b""
                    while i < n:
                        k = struct.unpack(">H", body[i:i + 2])[0]
                        topics.add(body[i + 2:i + 2 + k].decode())
                        i += 3 + k
                        codes += b"\x00"
                    send(b"\x90" + _length(2 + len(codes)) + body[:2] + codes)
                elif kind == 12:
                    send(b"\xd0\x00")
                elif kind == 14:
                    return
        except (OSError, IndexError):
            pass
        finally:
            alive.clear()


class OpcServer:
    """OPC UA 伺服器，節點就是設定檔裡寫的那些。"""

    def __init__(self, _line, values, refresh_s: float = 2.0):
        import logging
        logging.getLogger("asyncua").setLevel(logging.ERROR)
        self.values, self.refresh_s = values, refresh_s
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.address = s.getsockname()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="sim-opcua").start()
        asyncio.run_coroutine_threadsafe(self._start(), self.loop).result(30)

    async def _start(self):
        from asyncua import Server, ua
        self.server = srv = Server()
        await srv.init()
        srv.set_endpoint("opc.tcp://%s:%d" % self.address)
        srv.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        self.nodes = {}
        for r, v in self.values().items():
            nid = ua.NodeId.from_string(r.node)
            while len(await srv.get_namespace_array()) <= nid.NamespaceIndex:
                await srv.register_namespace(f"urn:demo:{len(await srv.get_namespace_array())}")
            self.nodes[r.node] = await srv.nodes.objects.add_variable_with_id(nid, ua.QualifiedName(r.node.split("=")[-1], nid.NamespaceIndex), ua.Variant.from_python(float(v)))
        await srv.start()
        self.task = self.loop.create_task(self._refresh())

    async def _refresh(self):
        while True:
            await asyncio.sleep(self.refresh_s)
            for r, v in self.values().items():
                await self.nodes[r.node].write_value(float(v))

    def shutdown(self):
        async def stop():
            self.task.cancel()
            await self.server.stop()
        try:
            asyncio.run_coroutine_threadsafe(stop(), self.loop).result(10)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)

    def server_close(self):
        pass


class SnmpAgents:
    """每台設備一個 UDP 埠。values(device) 回傳 {OID: 值}；整數以外的值用文字送，和很多實際設備一樣。"""

    def __init__(self, devices, values, community: str = "public", users: tuple = ()):
        self.values, self.community, self.users, self.engines, self.requests = values, community, users, [], 0
        self.loop = asyncio.SelectorEventLoop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="sim-snmp").start()
        asyncio.run_coroutine_threadsafe(self._start(devices), self.loop).result(20)

    async def _start(self, devices):
        for d in devices:
            port = free_udp()
            self.engines.append(self._agent(d, port))
            d.address = f"127.0.0.1:{port}"

    def _agent(self, d, port: int):
        from pysnmp.carrier.asyncio.dgram import udp
        from pysnmp.entity import config, engine
        from pysnmp.entity.rfc3413 import cmdrsp, context
        from pysnmp.proto.api import v2c
        from pysnmp.smi import instrum
        sim = self

        class Table(instrum.AbstractMibInstrumController):
            def _all(self):
                got = {"1.3.6.1.2.1.1.1.0": "demo agent", "1.3.6.1.2.1.1.5.0": getattr(d, "name", d.id), **sim.values(d)}
                return {tuple(int(x) for x in k.split(".")): v for k, v in got.items()}

            @staticmethod
            def _wrap(v):
                return v if not isinstance(v, (int, float, str)) else v2c.Gauge32(v) if isinstance(v, int) and v >= 0 else v2c.Integer32(v) if isinstance(v, int) else v2c.OctetString(str(v).encode())

            def read_variables(self, *binds, **_):
                sim.requests += 1
                got = self._all()
                return [(k, self._wrap(got[tuple(k)]) if tuple(k) in got else v2c.NoSuchObject("")) for k, _v in binds]

            def read_next_variables(self, *binds, **_):
                got = self._all()
                out = []
                for k, _v in binds:
                    n = min((x for x in got if x > tuple(k)), default=None)
                    out.append((k, v2c.EndOfMibView("")) if n is None else (v2c.ObjectIdentifier(n), self._wrap(got[n])))
                return out

        eng = engine.SnmpEngine()
        config.add_transport(eng, udp.DOMAIN_NAME, udp.UdpAsyncioTransport().open_server_mode(("127.0.0.1", port)))
        config.add_v1_system(eng, "area", self.community)
        for model in (1, 2):
            config.add_vacm_user(eng, model, "area", "noAuthNoPriv", (1, 3, 6))
        for name, *keys in self.users:                              # (名稱, 驗證方式, 驗證密碼, 加密方式, 加密密碼)
            config.add_v3_user(eng, name, *keys)
            config.add_vacm_user(eng, 3, name, "authPriv", (1, 3, 6))
        ctx = context.SnmpContext(eng)
        ctx.unregister_context_name(b"")
        ctx.register_context_name(b"", Table())
        for r in (cmdrsp.GetCommandResponder, cmdrsp.NextCommandResponder, cmdrsp.BulkCommandResponder):
            r(eng, ctx)
        return eng

    def shutdown(self):
        async def stop():
            for e in self.engines:
                e.close_dispatcher()
        asyncio.run_coroutine_threadsafe(stop(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)

    def server_close(self):
        pass


def nest(root, path: str, v) -> None:
    """依 path 的寫法把值放進巢狀的 JSON。"""
    from .payload import STEP
    steps = [m for m in STEP.finditer(path)]
    for i, m in enumerate(steps):
        if m[1]:
            item = next((x for x in root if x.get(m[1]) == m[2]), None)
            if item is None:
                root.append(item := {m[1]: m[2]})
            root = item
        elif i == len(steps) - 1:
            root[m[0]] = v
        else:
            root = root.setdefault(m[0], [] if steps[i + 1][1] else {})


class JsonApi(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, _line, values):
        self.values = values
        super().__init__(("127.0.0.1", 0), _Api)
        self.address = (f"http://127.0.0.1:{self.server_port}", self.server_port)       # 線路的 host 是完整網址
        threading.Thread(target=self.serve_forever, daemon=True, name="sim-rest").start()


class _Api(BaseHTTPRequestHandler):
    def do_GET(self):
        doc: dict = {}
        for r, v in self.server.values().items():
            if "/" + r.url == self.path:
                nest(doc, r.path, round(v, 3))
        body = json.dumps(doc).encode()
        self.send_response(200 if doc else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class LogTable:
    """像別套監控系統的資料表：latest(tag, value, logged_at)，每 2 秒更新。"""
    address = ("", 0)

    def __init__(self, line, values, refresh_s: float = 2.0):
        self.values, self.refresh_s = values, refresh_s
        self.home = scratch.make()
        self.path = self.home / "other-system.db"
        line.options["database"] = str(self.path)
        self.stop_flag = threading.Event()
        self._write("create table latest(tag text primary key, value real, logged_at real)")
        self.thread = threading.Thread(target=self._loop, daemon=True, name="sim-database")
        self.thread.start()

    def _write(self, *setup):
        now = time.time()
        with sqlite3.connect(self.path, timeout=10) as db:
            for s in setup:
                db.execute(s)
            db.executemany("insert or replace into latest values(?,?,?)", [(r.where[0][1], v, now) for r, v in self.values().items()])
        db.close()

    def _loop(self):
        while not self.stop_flag.wait(self.refresh_s):
            self._write()

    def shutdown(self):
        self.stop_flag.set()

    def server_close(self):
        self.thread.join(timeout=15)                # 等它寫完這一次，才能刪檔案
        scratch.drop(self.home)
