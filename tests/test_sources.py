"""OPC UA、REST API、資料庫：設定檢查、解碼，以及對真的伺服器程式實際連線。"""
import asyncio
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from meter_ems import __main__ as cli
from meter_ems import config, database, opcua
from meter_ems.database import DatabaseWorker
from meter_ems.errors import CommError
from meter_ems.payload import pick
from meter_ems.rest import RestWorker
from meter_ems.templates import ConfigError


def site(line, *devices, folder=None):
    devs = [{"id": f"d{i}", "line": "X", **d} for i, d in enumerate(devices, 1)]
    return config.parse({"lines": [{"id": "X", "interval_s": 10, "slow_interval_s": 10, "timeout_s": 1, **line}], "devices": devs}, folder=folder)


def db(query="select kw from t", point=None, **line):
    return site({"protocol": "database", "type": "sqlite", "database": "x.db", **line}, {"query": query, "points": {"power_kw": point or {"column": "kw"}}})


def drain(w):
    while w.step() == 0:
        pass


def worker(cls, s):
    now, out = [time.time()], {}
    return cls(s.lines[0], s.devices, lambda t, v: out.update(v), clock=lambda: now[0], sleep=lambda x: None), now, out


# ---------------------------------------------------------------- 設定檔
@pytest.mark.parametrize("make,word", [
    (lambda: site({"protocol": "opc-ua", "host": "1.2.3.4"}, {"points": {"power_kw": {"node": "Meter1.kW"}}}), "ns=2"),
    (lambda: site({"protocol": "opc-ua", "host": "1.2.3.4"}, {"points": {"power_kw": {"node": "ns=2;s={prefix}.kW"}}}), "缺少 prefix"),
    (lambda: site({"protocol": "opc-ua", "host": "1.2.3.4", "security": "Basic256Sha256"}, {"points": {"power_kw": {"node": "i=1"}}}), "cert"),
    (lambda: site({"protocol": "rest", "host": "1.2.3.4"}, {"url": "a", "points": {"power_kw": {}}}), "http://"),
    (lambda: site({"protocol": "rest", "host": "http://a"}, {"points": {"power_kw": {"path": "x"}}}), "缺少 url"),
    (lambda: site({"protocol": "rest", "host": "http://a"}, {"url": "http://b/x", "points": {"power_kw": {"path": "x"}}}), "host"),
    (lambda: db(type="oracle"), "type"),
    (lambda: db(type="mysql"), "host"),
    (lambda: db(point={"where": {"a": 1}}), "column"),
])
def test_config_errors(make, word):
    with pytest.raises(ConfigError, match=word):
        make()


@pytest.mark.parametrize("sql", ["delete from t", "select 1; drop table t", "select * into x from t", "with a as (delete from t returning *) select * from a",
                                 "exec sp_who", "select 1 -- x", "update t set a=1", "select * from t for update", "", "select 1 /*! into outfile 'x' */"])
def test_only_select_is_allowed(sql):
    with pytest.raises(ConfigError):
        db(sql)


@pytest.mark.parametrize("sql", ["select kw from t where tag = 'delete; me -- x'", "SELECT TOP 1 [Update], kw FROM dbo.Log ORDER BY ts DESC;",
                                 "with a as (select * from t) select replace(kw, ',', '') kw, updated_at from a"])
def test_normal_queries_pass(sql):
    db(sql)


def test_pick_by_key():
    d = {"items": [{"id": "A", "v": {"kw": 1}}, {"id": 7, "v": {"kw": 2}}], "a.b": 3}
    assert pick(d, "items.[id=7].v.kw") == 2 and pick(d, "items[id=A].v.kw") == 1 and pick(d, "items.1.id") == 7 and pick(d, "a.b") == 3
    for bad in ("items.[id=Z].v", "items.9", "nope", "a.b.c"):
        with pytest.raises((KeyError, IndexError, TypeError, ValueError)):
            pick(d, bad)


# ---------------------------------------------------------------- REST API
@pytest.fixture
def api():
    state = {"hits": [], "doc": {}, "code": 200, "headers": {}, "delay": 0}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            state["hits"].append((self.path, self.headers.get("Authorization")))
            time.sleep(state["delay"])
            body = state["doc"] if isinstance(state["doc"], bytes) else json.dumps(state["doc"]).encode()
            self.send_response(state["code"])
            for k, v in state["headers"].items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *_):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["host"] = f"http://127.0.0.1:{srv.server_port}/api"
    yield state
    srv.shutdown()
    srv.server_close()


def two_meters(api, **line):
    return site({"protocol": "rest", "host": api["host"], **line},
                *[{"url": "/meters?區=1", "points": {"power_kw": {"path": f"m.[id={i}].w", "scale": .001}, "energy_kwh": {"path": f"m.[id={i}].kwh"}}} for i in (1, 2)])


def test_rest_shares_one_request_and_reports_missing(api):
    w, now, out = worker(RestWorker, two_meters(api, token="abc"))
    api["doc"] = {"m": [{"id": 1, "w": 1500, "kwh": "12.5"}, {"id": 2, "w": 2500}]}
    drain(w)
    assert out == {"d1:power_kw": 1.5, "d1:energy_kwh": 12.5, "d2:power_kw": 2.5}
    assert api["hits"] == [("/api/meters?%E5%8D%80=1", "Bearer abc")]                    # 兩台設備同一個網址，只問一次
    assert [d["unsupported"] for d in w.device_status()] == [0, 1]
    api["doc"]["m"][1]["kwh"] = 5
    now[0] += 10
    drain(w)
    assert out["d2:energy_kwh"] == 5 and len(api["hits"]) == 2 and w.device_status()[1]["unsupported"] == 0


@pytest.mark.parametrize("change,word,line_down", [
    ({"code": 401}, "權杖", True), ({"code": 429}, "interval_s", True), ({"code": 404}, "404", False), ({"code": 500}, "500", False),
    ({"code": 302, "headers": {"Location": "http://evil.example/"}}, "evil", False), ({"doc": b"<html>"}, "JSON", False), ({"doc": {"m": []}}, "path", False),
    ({"delay": 1.5}, "沒有回應", False),
])
def test_rest_failures_are_explained(api, change, word, line_down):
    api["doc"] = {"m": [{"id": 1, "w": 1}]}
    api.update(change)
    w, now, out = worker(RestWorker, two_meters(api, username="u", password="p"))
    w.step()
    st = w.status(), w.device_status()[0]
    assert not out and word in st[1]["error"] and bool(st[0]["down"]) == line_down
    assert api["hits"][0][1] == "Basic dTpw"


# ---------------------------------------------------------------- 資料庫
def test_sqlite_long_table_stale_rows_and_readonly(tmp_path):
    con = sqlite3.connect(tmp_path / "x.db")
    con.execute("create table latest(tag text, value real, at text)")
    stamp = lambda ago: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 8 * 3600 - ago))
    con.executemany("insert into latest values(?,?,?)", [("A ", 11, stamp(30)), ("B", 22, stamp(86400))])
    con.commit()
    dev = lambda tag: {"query": "select tag, value, at from latest", "time_column": "at", "points": {"power_kw": {"where": {"tag": tag}, "column": "Value"}}}
    s = site({"protocol": "database", "type": "sqlite", "database": "x.db"}, dev("A"), dev("B"), folder=tmp_path)
    w, now, out = worker(DatabaseWorker, s)
    drain(w)
    assert out == {"d1:power_kw": 11.0} and w.reads >= 2                    # B 是昨天的值，不能當成現在
    assert w.device_status()[1]["state"] == "unstable"
    with pytest.raises(sqlite3.OperationalError):
        w.client.conn.execute("delete from latest")
    con.execute("update latest set at = ?", (stamp(86400),))
    con.commit()
    now[0] += 10
    drain(w)
    assert "太舊" in w.device_status()[0]["error"]
    con.execute("update latest set at = ?", (stamp(-8 * 3600),))
    con.commit()
    now[0] += 10
    drain(w)
    assert "時區" in w.device_status()[0]["error"]


def test_db_bad_query_is_not_line_down(tmp_path):
    sqlite3.connect(tmp_path / "x.db").execute("create table t(kw real)").connection.commit()
    s = site({"protocol": "database", "type": "sqlite", "database": "x.db"}, {"query": "select nope from t", "points": {"power_kw": {"column": "nope"}}}, folder=tmp_path)
    w, _, _ = worker(DatabaseWorker, s)
    w.step()
    assert "nope" in w.device_status()[0]["error"] and not w.down_error
    s = site({"protocol": "database", "type": "sqlite", "database": "none.db"}, {"query": "select 1 a", "points": {"power_kw": {"column": "a"}}}, folder=tmp_path)
    w, _, _ = worker(DatabaseWorker, s)
    w.step()
    assert "none.db" in w.down_error and not (tmp_path / "none.db").exists()


def test_parse_time():
    assert database.parse_time("2026/12/25 08:00", 8) == database.parse_time("2026-12-25T00:00:00Z", 8) == 1798156800
    assert database.parse_time(1798156800000, 8) == 1798156800


SERVERS = {"postgresql": (15432, "ems", "ems", "timestamp", "now() at time zone 'Asia/Taipei'"),
           "mysql": (13306, "ems", "ems", "datetime", "utc_timestamp() + interval 8 hour"),
           "sqlserver": (11433, "sa", "master", "datetime", "dateadd(hour, 8, getutcdate())")}


@pytest.mark.skipif(not os.environ.get("EMS_TEST_DB"), reason="沒有開測試用的資料庫伺服器")
@pytest.mark.parametrize("kind", SERVERS)
def test_real_database(kind):
    port, user, name, typ, now_sql = SERVERS[kind]
    top = "select top 1 kw, kwh, at from ems_log order by at desc" if kind == "sqlserver" else "select kw, kwh, at from ems_log order by at desc limit 1"
    line = {"protocol": "database", "type": kind, "host": "127.0.0.1", "port": port, "database": name, "username": user, "password": "Ems_test_2026", "timeout_s": 5}
    dev = {"query": top, "time_column": "at", "points": {"power_kw": {"column": "kw"}, "energy_kwh": {"column": "kwh"}}}
    s = site(line, dev, {**dev, "query": "select nope from ems_log"})
    raw = {"postgresql": lambda: __import__("pg8000.dbapi", fromlist=["x"]).connect(user=user, password="Ems_test_2026", host="127.0.0.1", port=port, database=name),
           "mysql": lambda: __import__("pymysql").connect(host="127.0.0.1", port=port, user=user, password="Ems_test_2026", database=name),
           "sqlserver": lambda: __import__("pytds").connect(dsn="127.0.0.1", port=port, user=user, password="Ems_test_2026", database=name)}[kind]()
    cur = raw.cursor()
    cur.execute("drop table if exists ems_log")
    cur.execute(f"create table ems_log(kw decimal(10,2), kwh float, at {typ})")
    cur.execute(f"insert into ems_log values(12.34, 1000.5, {now_sql})")
    raw.commit()
    w, now, out = worker(DatabaseWorker, s)
    drain(w)
    assert out == {"d1:power_kw": 12.34, "d1:energy_kwh": 1000.5}
    assert "nope" in w.device_status()[1]["error"].lower() and not w.down_error
    cur.execute(f"insert into ems_log values(20, 1001, {now_sql.replace('now() at', '(now() + interval ' + repr('1 second') + ') at').replace('getutcdate()', 'dateadd(second,1,getutcdate())').replace('utc_timestamp()', 'utc_timestamp() + interval 1 second')})")
    raw.commit()
    now[0] += 10                                        # 同一條連線要看得到新資料，不能停在舊的交易快照
    drain(w)
    assert out["d1:power_kw"] == 20
    if kind != "sqlserver":
        with pytest.raises(Exception, match="(?i)read.only"):
            w.client.conn.cursor().execute("delete from ems_log")
        w.client.close()
    else:
        cur.execute("begin tran; update ems_log set kw = 21")            # 別人正在寫入時不會被卡住
        now[0] += 10
        t = time.time()
        drain(w)
        assert time.time() - t < 2 and out["d1:power_kw"] in (20, 21)
        cur.execute("rollback")
    w.client.close()                                    # 斷線後自動重連
    now[0] += 10
    drain(w)
    assert w.device_status()[0]["state"] == "ok"
    bad, _, _ = worker(DatabaseWorker, site({**line, "password": "wrong"}, dev))
    bad.step()
    assert "連不到資料庫" in bad.down_error and "wrong" not in bad.down_error
    w.client.close()


# ---------------------------------------------------------------- OPC UA
class Opc:
    """真的 OPC UA 伺服器（asyncua），可以改值、改品質、停掉再開。"""

    def __init__(self, port=0, secure=None):
        import socket
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", port))
            self.port = s.getsockname()[1]
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.do(self._start(secure))

    def do(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(30)

    async def _start(self, secure):
        from asyncua import Server, ua
        from asyncua.crypto.permission_rules import User, UserRole

        class Users:
            def get_user(self, iserver, username=None, password=None, certificate=None):
                return User(role=UserRole.User) if (username, password) == ("ems", "secret") else None
        self.srv = Server(user_manager=Users()) if secure else Server()
        await self.srv.init()
        self.srv.set_endpoint(f"opc.tcp://127.0.0.1:{self.port}")
        if secure:
            await self.srv.set_application_uri("urn:test:server")
            await self.srv.load_certificate(str(secure[0]))
            await self.srv.load_private_key(str(secure[1]))
            self.srv.set_security_policy([ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt])
        await self.srv.register_namespace("urn:plant")
        plant = await self.srv.nodes.objects.add_folder(2, "Plant")
        self.n = {}
        for k, v in {"M1.kW": 1500.0, "M1.kWh": 77, "M1.Run": True, "M1.Name": "abc", "M2.kW": 3.0}.items():
            self.n[k] = await plant.add_variable_with_id(ua.NodeId(k, 2), ua.QualifiedName(k, 2), ua.Variant.from_python(v))
        await self.srv.start()

    def quality(self, k, code):
        from asyncua import ua
        self.do(self.n[k].write_attribute(ua.AttributeIds.Value, ua.DataValue(ua.Variant(9.0, ua.VariantType.Double), StatusCode=ua.StatusCode(code))))

    def stop(self):
        self.do(self.srv.stop())
        self.loop.call_soon_threadsafe(self.loop.stop)


POINTS = {"power_kw": {"node": "ns=2;s={prefix}.kW", "scale": .001}, "energy_kwh": {"node": "ns=2;s={prefix}.kWh"}}


def test_opcua_quality_missing_nodes_and_reconnect():
    from asyncua import ua
    srv = Opc()
    s = site({"protocol": "opc-ua", "host": "127.0.0.1", "port": srv.port}, {"prefix": "M1", "points": POINTS}, {"prefix": "M2", "points": POINTS},
             {"prefix": "M9", "points": POINTS})
    w, now, out = worker(opcua.OpcUaWorker, s)
    try:
        drain(w)
        assert out == {"d1:power_kw": 1.5, "d1:energy_kwh": 77.0, "d2:power_kw": .003}
        st = w.device_status()
        assert [x["unsupported"] for x in st] == [0, 1, 2] and "node" in st[2]["error"]
        out.clear()
        srv.quality("M1.kW", ua.StatusCodes.BadNoCommunication)                 # 品質不良的 9.0 不能存
        now[0] += 10
        drain(w)
        assert "d1:power_kw" not in out and out["d1:energy_kwh"] == 77
        srv.stop()
        now[0] += 10
        w.step()
        assert w.down_error and w.device_status()[0]["state"] == "line_down"
        srv = Opc(srv.port)
        out.clear()
        now[0] += 61
        drain(w)
        assert not w.down_error and out["d1:power_kw"] == 1.5                    # 伺服器重開後自己接回來
    finally:
        w.client.close()
        srv.stop()


def test_opcua_encrypted_login_scan_and_import(tmp_path, monkeypatch, capsys):
    cert, key = opcua.make_cert(tmp_path / "srv")
    assert cli.main(["opcua-cert", "--out", str(tmp_path / "opcua")]) == 0
    assert cli.main(["opcua-cert", "--out", str(tmp_path / "opcua")]) == 1       # 不覆蓋伺服器已經信任的憑證
    srv = Opc(secure=(cert, key))
    url = f"opc.tcp://127.0.0.1:{srv.port}"
    sec = {"security": "Basic256Sha256", "cert": "opcua/opcua-cert.der", "key": "opcua/opcua-key.pem"}
    monkeypatch.setenv("OPC_PW", "secret")
    try:
        assert cli.main(["opcua-scan", "--url", url, "--out", str(tmp_path / "s.csv"), "--username", "ems", "--password-env", "OPC_PW", "--security",
                         "Basic256Sha256", "--cert", str(tmp_path / sec["cert"]), "--key", str(tmp_path / sec["key"])]) == 0
        text = (tmp_path / "s.csv").read_text(encoding="utf-8-sig")
        assert "Plant/M1.kW" in text and "M1.Name" not in text                  # 文字點位不列
        text = text.replace("Plant/M1.kW,M1.kW,1500.0,,,,,", "Plant/M1.kW,M1.kW,1500.0,power_kw,空壓機,動力,B1,0.001")
        (tmp_path / "s.csv").write_text(text, encoding="utf-8-sig")
        assert cli.main(["opcua-import", str(tmp_path / "s.csv"), "--url", url, "--name", "測試", "--out", str(tmp_path / "site.yaml")]) == 0
        y = (tmp_path / "site.yaml").read_text(encoding="utf-8")
        y = y.replace("  protocol: opc-ua\n", "  protocol: opc-ua\n  username: ems\n  password_env: OPC_PW\n" + "".join(f"  {k}: {v}\n" for k, v in sec.items()))
        (tmp_path / "site.yaml").write_text(y, encoding="utf-8")
        capsys.readouterr()
        assert cli.main(["test", "--site", str(tmp_path / "site.yaml")]) == 0
        assert "1.5 kW" in capsys.readouterr().out
        bad = opcua.OpcUaClient(url, 2, "ems", "wrong", "Basic256Sha256", str(tmp_path / sec["cert"]), str(tmp_path / sec["key"]))
        with pytest.raises(CommError, match="帳號密碼"):
            bad.read(["ns=2;s=M1.kW"])
        bad.close()
    finally:
        srv.stop()
