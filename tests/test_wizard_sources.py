"""設定精靈處理 Modbus 以外的來源：找點位、測試讀取、存檔，對模擬設備實際連線。"""
import json
import socket
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_wizard import env  # noqa: F401

from meter_ems import config, finder, wizard
from meter_ems.finder import guess, hint, rows_to_points
from meter_ems.payload import leaves, pick
from meter_ems.quantities import QUANTITIES
from meter_ems.scheduler import Collector
from meter_ems.sim import SimSite
from meter_ems.units import UNITS, standard
from meter_ems.wizard import Wizard

DEMO = Path(__file__).parent.parent / "sites" / "demo.yaml"


@pytest.fixture(scope="module")
def plant():
    """試用模式的模擬設備：每一種格式都有。"""
    s = config.load(DEMO)
    x = SimSite(s)
    at = x.start()
    yield SimpleNamespace(site=s, at=at, line={ln.protocol: ln for ln in s.lines}, dev={d.line.protocol: d for d in s.devices})
    x.stop()


def wiz(tmp_path, site, workers=()):
    return Wizard(tmp_path / "site.yaml", site, SimpleNamespace(workers=list(workers)), None)


def find(w, line, **ask):
    fid, end = w.find(line, ask)["id"], time.time() + 60
    while (r := w.look(fid, 0))["running"]:
        assert time.time() < end
        time.sleep(.05)
    return r


def web_line(plant, proto):
    ln, (host, port) = plant.line[proto], plant.at[plant.line[proto].id]
    extra = {"database": {"type": "sqlite", "database": ln.options.get("database")}, "snmp": {"community": "public"}, "rest": {"port": None}}.get(proto, {})
    return {"id": "N1", "name": "新的", "protocol": proto, "host": host, "port": port, "interval_s": 10, "slow_interval_s": 10, **extra}


CASES = [
    ("bacnet-ip", lambda p: {"target": p.dev["bacnet-ip"].address}, "CH1 analog-input,1（analog-input,1）", "power_kw"),
    ("snmp", lambda p: {"target": p.dev["snmp"].address}, "輸出功率", "power_kw"),
    ("opc-ua", lambda p: {}, "Air.Comp1.kW", "power_kw"),
    ("mqtt", lambda p: {"seconds": 10, "filter": "building/#"}, "building/room1/state　temperature", "temp_c"),
    ("rest", lambda p: {"url": "inverters"}, "items.[id=INV1].total_kwh", "energy_kwh"),
    ("database", lambda p: {"query": "select tag, value, logged_at from latest"}, "PUMP1_KW", "power_kw"),
]


@pytest.mark.parametrize("proto,ask,name,q", CASES, ids=[c[0] for c in CASES])
def test_find_then_test_then_save(plant, tmp_path, monkeypatch, proto, ask, name, q):
    monkeypatch.setattr(finder, "LISTEN_S", (3,))
    a = ask(plant)
    if "seconds" in a:
        a["seconds"] = 3
    w, line = wiz(tmp_path, plant.site), web_line(plant, proto)
    r = find(w, line, **a)
    assert not r["error"], r["error"]
    p = next(x for x in r["points"] if x["name"] == name)
    assert isinstance(p["value"], (int, float)) and p["q"] == ("" if proto == "bacnet-ip" else q)
    u = UNITS[QUANTITIES[q].dim][p["uid"]] if p["uid"] else standard(QUANTITIES[q].dim)
    circuit = {"id": "N1-1", "name": "測試", "points": {q: {**p["spec"], "scale": p["scale"], "unit": p["uid"]}}, **{k: p[k] for k in ("url", "query") if k in p}}
    dev = {"id": "N1-1", "name": "測試", "line": "N1", "circuits": [circuit], **{k: p[k] for k in ("address", "time_column") if k in p}}
    t = w.test(line, dev)
    assert t["ok"] and t["circuits"][0]["values"][0]["v"] == pytest.approx(p["value"] * p["scale"] * u.k + u.add, rel=.2), t
    if proto == "database":
        assert dev["time_column"] == "logged_at" and p["spec"]["where"] == {"tag": "PUMP1_KW"}
    s = config.parse({"lines": [wizard._line({}, line)], "devices": [wizard._source({}, dev, proto)]})
    assert s.point_ids() == [f"N1-1:{q}"] and "circuits" not in wizard._source({}, dev, proto)


def test_database_lists_tables_first(plant, tmp_path):
    r = find(wiz(tmp_path, plant.site), web_line(plant, "database"))
    assert r["points"] == [{"table": "latest", "schema": None, "columns": [{"name": "tag", "type": "text"}, {"name": "value", "type": "real"}, {"name": "logged_at", "type": "real"}]}]
    r = find(wiz(tmp_path, plant.site), web_line(plant, "database"), query="delete from latest")
    assert "SELECT" in r["error"]


def test_find_explains_failures(plant, tmp_path):
    w = wiz(tmp_path, plant.site)
    with socket.socket() as s:                                      # 沒有人在聽的埠
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert "連不到" in find(w, {"id": "a", "protocol": "mqtt", "host": "127.0.0.1", "port": port})["error"]
    assert "連不到" in find(w, {"id": "a", "protocol": "opc-ua", "host": "127.0.0.1", "port": port})["error"]
    assert "IP" in find(w, {"id": "a", "protocol": "snmp"})["error"]
    ok = plant.dev["snmp"].address
    r = find(w, {"id": "a", "protocol": "snmp", "timeout_s": .5}, target=f"127.0.0.1:{port}, {ok}")      # 一台不通，另一台照樣列出來
    assert r["points"] and f"127.0.0.1:{port}：設備沒有回應" in r["error"]
    for line in ({"id": "a", "protocol": "rest", "host": "http://169.254.169.254"}, {"id": "a", "protocol": "mqtt", "host": "169.254.1.1"}):
        with pytest.raises(ValueError, match="不是設備"):
            w.find(line, {})
    for line, ask in ((web_line(plant, "rest"), {}), ({"id": "a", "protocol": "snmp"}, {"target": ok}), ({"id": "a", "protocol": "opc-ua", "host": "opc.tcp://127.0.0.1:4840"}, {})):
        with pytest.raises(ValueError, match="不是設備"):             # 從別台電腦操作時，不能叫主機連自己
            w.find(line, ask, False)
    with pytest.raises(ValueError, match="SQLite"):
        w.find(web_line(plant, "database"), {}, False)


def test_stop_keeps_what_was_found(plant, tmp_path):
    w = wiz(tmp_path, plant.site)
    fid = w.find(web_line(plant, "mqtt"), {"seconds": 60})["id"]
    end = time.time() + 20
    while not w.look(fid, 0)["points"] and time.time() < end:
        time.sleep(.1)
    with pytest.raises(ValueError, match="另一條"):
        w.find(web_line(plant, "opc-ua"), {})
    w.look(fid, 0, True)
    w.found[1].thread.join(10)
    r = w.look(fid, 1)
    assert not r["running"] and "已停止" in r["note"] and len(r["points"]) == r["count"] - 1 >= 1


def test_bacnet_borrows_the_running_line(plant, tmp_path):
    """正在收集的 BACnet 線路占用 UDP 埠，找點位和測試都要借它的連線，收集也不能因此停掉。"""
    ln, d = plant.line["bacnet-ip"], plant.dev["bacnet-ip"]
    s = config.parse({"lines": [{"id": "B", "protocol": "bacnet-ip", "host": "127.0.0.1", "port": plant.at[ln.id][1], "interval_s": 1, "slow_interval_s": 1}],
                      "devices": [{"id": "c", "line": "B", "address": d.address, "points": {"power_kw": {"object": "analog-input,1"}}}]})
    got = []
    col = Collector(s, lambda t, r: got.extend(r))
    col.start()
    try:
        end = time.time() + 20
        while not got and time.time() < end:
            time.sleep(.1)
        w = wiz(tmp_path, s, col.workers)
        line = {"id": "B", "protocol": "bacnet-ip", "host": "127.0.0.1", "port": s.lines[0].port}
        r = find(w, line, target=d.address)
        assert not r["error"] and len(r["points"]) == 5
        assert w.test(line, {"id": "x", "name": "x", "address": d.address, "circuits": [{"id": "x", "points": {"flow_lpm": {"object": "analog-input,5"}}}]})["ok"]
        n = len(got)
        time.sleep(2.5)
        assert len(got) > n
    finally:
        col.stop()


SITE = """site: {name: 案場}
lines:
- {id: M, protocol: mqtt, host: 10.0.0.9, username: u, password: very-secret, silent_s: 900}
- {id: O, protocol: opc-ua, host: 10.0.0.8, username: u, password_env: OPC_PW, security: Basic256Sha256, cert: a.der, key: a.pem}
- {id: R, protocol: rest, host: "http://10.0.0.7", headers: {X-Key: very-secret}, verify_tls: false}
- {id: S, protocol: snmp, community: very-secret}
devices:
- {id: m1, line: M, name: 房間, topic: b/r1, area: 1F, parent: "", role: info, points: {temp_c: {topic: "{topic}/s", path: t, scale: 0.1, abs: true}}}
- {id: o1, line: O, name: 空壓機, prefix: A, circuits: [{id: o1-a, name: 甲, reverse_ok: true, points: {power_kw: {node: "ns=2;s={prefix}.kW", plus: [{node: "ns=2;s=B.kW"}]}}}]}
- {id: r1, line: R, url: x, points: {power_kw: {path: p}}}
- {id: s1, line: S, name: UPS, address: 10.0.0.60, points: {power_kw: {oid: 1.3.6.1.2.1.33.1.4.4.1.4.1, scale: 0.001}}}
"""


def test_round_trip_keeps_secrets_and_unknown_fields(env):  # noqa: F811
    c, _, f = env()
    f.write_text(SITE, encoding="utf-8")
    d = c.post("/api/wizard/load", json={}).json()
    text = json.dumps(d, ensure_ascii=False)
    assert "very-secret" not in text and "OPC_PW" not in text and "a.pem" not in text
    assert [x["saved"] for x in d["lines"]] == [["password"], ["password"], [], ["community"]]
    b = {k: d[k] for k in ("rev", "site", "lines", "devices")}
    assert c.post("/api/wizard/save", json=b).json()["saved"]
    new, old = yaml.safe_load(f.read_text(encoding="utf-8")), yaml.safe_load(SITE)
    assert new["lines"] == old["lines"] and new["devices"] == old["devices"]        # 什麼都沒改，內容就要一模一樣

    b["rev"] = c.post("/api/wizard/load", json={}).json()["rev"]
    b["lines"][0]["password"] = "typed"
    b["lines"][3]["community"] = ""
    b["devices"][0]["circuits"].append({"id": "m1-2", "name": "第二間", "points": {"temp_c": {"topic": "b/r2", "scale": 1, "add": 0, "junk": 1}}})
    b["devices"][3]["address"] = "10.0.0.61"
    r = c.post("/api/wizard/save", json=b)                          # 存好的 community 不能送給新的位址
    assert r.status_code == 400 and "10.0.0.61" in r.json()["detail"] and "community" in r.json()["detail"]
    b["lines"][3]["community"] = "very-secret"
    assert c.post("/api/wizard/save", json=b).json()["saved"]
    new = yaml.safe_load(f.read_text(encoding="utf-8"))
    assert new["lines"][0]["password"] == "typed" and new["lines"][3]["community"] == "very-secret" and new["devices"][3]["address"] == "10.0.0.61"
    m = new["devices"][0]
    assert "points" not in m and [x["id"] for x in m["circuits"]] == ["m1", "m1-2"] and m["circuits"][0]["topic"] == "b/r1" and m["circuits"][1]["points"] == {"temp_c": {"topic": "b/r2"}}
    s = config.load(f)
    assert s.circuits[0].points["temp_c"].regs[0].topic == "b/r1/s" and s.circuits[0].area == "1F"


@pytest.mark.parametrize("i,change,word", [
    (0, {"host": "10.9.9.9"}, "重新輸入密碼"), (1, {"port": 4841}, "重新輸入密碼"), (2, {"host": "http://10.9.9.9"}, "headers"),
])
def test_saved_password_never_follows_a_new_address(env, i, change, word):  # noqa: F811
    """只要換了伺服器就要重新輸入，否則改個位址就能把存好的密碼騙出來。"""
    c, _, f = env()
    f.write_text(SITE, encoding="utf-8")
    line = c.post("/api/wizard/load", json={}).json()["lines"][i] | change
    for r in (c.post("/api/wizard/find", json={"line": line, "ask": {}}), c.post("/api/wizard/test", json={"line": line, "device": {"id": "x", "circuits": [{"id": "x", "points": {}}]}})):
        assert r.status_code == 400 and word in r.json()["detail"]


def test_removing_the_account_removes_its_password():
    old = {"id": "M", "protocol": "mqtt", "host": "h", "username": "u", "password": "p"}
    assert wizard._line(old, {"id": "M", "protocol": "mqtt", "host": "h", "username": ""}) == {"id": "M", "protocol": "mqtt", "host": "h"}
    snmp = {"id": "S", "protocol": "snmp", "version": "3", "username": "u", "auth": "SHA", "auth_password": "12345678", "priv": "AES", "priv_password": "12345678"}
    assert "priv_password" not in wizard._line(snmp, {**{k: v for k, v in snmp.items() if "password" not in k}, "priv": ""})


def test_find_needs_permission(env):  # noqa: F811
    c, _, _ = env(("10.0.0.5", 5), "10.0.0.2")
    for path, body in (("find", {"line": {}, "ask": {}}), ("found", {"id": "x"}), ("find-stop", {"id": "x"})):
        assert c.post(f"/api/wizard/{path}", json=body).status_code == 403


def test_guess_and_leaves():
    assert [guess(x) for x in ("total_kwh", "ActivePower", "PowerFactor", "RoomTemp", "RH", "kVArh", "Status", "CH1_KW", "冰水閥開度")] == \
        ["energy_kwh", "power_kw", "pf", "temp_c", "humidity_pct", "energy_kvarh", "", "power_kw", "valve_pct"]
    assert [hint(x).get("uid") for x in ("power_w", "kw", "TotalPower_kW", "energy_wh", "kwh", "ActivePower")] == ["w", "kw", "kw", "wh", "kwh", None]
    data = {"list": [{"name": "a.b", "v": 1}, {"name": "c", "v": "2"}], "n": [3, None, "x"], "same": [{"id": 1, "v": 5}, {"id": 1, "v": 6}], "t": True}
    got = dict(leaves(data))
    assert all(float(pick(data, k)) == v for k, v in got.items()) and got["list.[name=c].v"] == 2 and got["same.1.v"] == 6 and got["n.0"] == 3 and got["t"] == 1


def test_rows_to_points():
    got = list(rows_to_points([{"kw": 1.5, "kwh": "20", "note": "ok", "ts": "2026-12-25 10:00:00"}], "q"))
    assert [(p["spec"], p["q"], p["time_column"]) for p in got] == [({"column": "kw"}, "power_kw", "ts"), ({"column": "kwh"}, "energy_kwh", "ts")]
    with pytest.raises(ValueError, match="分辨"):
        list(rows_to_points([{"kw": 1}, {"kw": 2}], "q"))
    got = list(rows_to_points([{"meter_id": 7, "kw": 1}, {"meter_id": 8, "kw": 2}], "q"))
    assert [p["spec"] for p in got] == [{"column": "kw", "where": {"meter_id": "7"}}, {"column": "kw", "where": {"meter_id": "8"}}]


