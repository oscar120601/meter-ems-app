"""補審（v0.22.0）找到的問題：先重現，再確認修好。"""
import json
import os
import stat
import time
from types import SimpleNamespace

import pytest
from pysnmp.proto.api import v2c
from test_snmp import V3, client, site
from test_wizard import env  # noqa: F401
from test_wizard_sources import SITE

from meter_ems import config, wizard
from meter_ems.errors import CommError
from meter_ems.sim_net import SnmpAgents
from meter_ems.snmp import FULL, UPTIME, SnmpWorker
from meter_ems.store import Store

OID = "1.3.6.1.4.1.9999.7.0"
S = {"id": "S", "protocol": "snmp"}
posix = pytest.mark.skipif(os.name == "nt", reason="Windows 用資料夾的權限")


# ---------------------------------------------------------------- 密碼
def test_settings_history_hides_community_and_key(env):  # noqa: F811
    c, app, f = env()
    h = app.state.history
    f.write_text(SITE, encoding="utf-8")
    h.note()
    f.write_text(SITE.replace("community: very-secret", "community: next-secret") + "weather: {place: 臺北市, point: m1, key: cwa-secret}\n", encoding="utf-8")
    h.note()
    with h.store.lock:                                              # 舊版本留下、沒有遮到的紀錄
        h.store.db.execute("update config_rev set changes=? where id=(select min(id) from config_rev)",
                           (json.dumps([{"file": "site.yaml", "where": "線路 › S › community", "old": "very-secret", "new": None}], ensure_ascii=False),))
        h.store.db.commit()
    text = c.get("/api/settings").text
    assert "community" in text and "secret" not in text, text


@pytest.mark.parametrize("change", [{}, {"version": "2c"}, {"community": ""}])
def test_saved_community_only_goes_to_known_devices(env, change):  # noqa: F811
    c, _, f = env()
    f.write_text(SITE, encoding="utf-8")
    line = c.post("/api/wizard/load", json={}).json()["lines"][3] | change
    for to in ("10.9.9.9", "10.0.0.60, 10.9.9.9", "10.0.0.60:1161"):
        r = c.post("/api/wizard/find", json={"line": line, "ask": {"target": to}})
        assert r.status_code == 400 and "重新輸入" in r.json()["detail"], to
    r = c.post("/api/wizard/test", json={"line": line, "device": {"id": "x", "address": "10.9.9.9", "circuits": [{"id": "x", "points": {"power_kw": {"oid": OID}}}]}})
    assert "重新輸入" in r.text


def test_which_saved_secret_counts():
    old = S | {"version": "3", "username": "u", "auth": "SHA", "auth_password": "12345678", "community": "left-over"}
    ask = lambda old, new, to: wizard._snmp_trust(old, new, ["10.0.0.60"], [to])
    for o, n, word in ((old, S | {"version": "3"}, "SNMPv3"), (old, S | {"version": "2c"}, "community"), (S | {"community_env": "X"}, S, "community")):
        with pytest.raises(ValueError, match=word):
            ask(o, n, "10.9.9.9")
        ask(o, n, "10.0.0.60:161")
    ask(old, S | {"version": "3", "auth_password": "typed-new"}, "10.9.9.9")     # 重新輸入過就可以
    ask(S | {"community": "public"}, S, "10.9.9.9")
    ask({}, S | {"community": "x"}, "10.9.9.9")


@posix
def test_files_with_passwords_are_private(env, tmp_path):  # noqa: F811
    c, app, f = env()
    f.chmod(0o644)
    d = c.post("/api/wizard/load", json={}).json()
    assert c.post("/api/wizard/save", json={k: d[k] for k in ("rev", "site", "lines", "devices")}).json()["saved"]
    mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)
    assert mode(f) == 0o600 and mode(app.state.history.store.path) == 0o600


# ---------------------------------------------------------------- 不能叫主機連自己或雲端的內部位址
@pytest.mark.parametrize("target,line", [
    ("5:169.254.169.254", {}), ("5:127.0.0.1:47809", {}), ("127.0.0.1", {}), ("5:0x7f000001bac0", {}), ("0xa9fea9febac0", {}), ("10.0.0.5", {"foreign": "169.254.169.254"}),
])
def test_bacnet_addresses_are_checked_in_every_form(env, target, line):  # noqa: F811
    c, _, _ = env(("10.0.0.5", 5), "127.0.0.1")
    w = c.app.state.wizard
    ln = {"id": "b", "protocol": "bacnet-ip", "host": "10.0.0.2", "port": 47810} | line
    with pytest.raises(ValueError, match="不是設備"):
        w.find(ln, {"target": target}, False)


def test_ordinary_bacnet_addresses_pass():
    assert [wizard._bacnet_ip(a) for a in ("10.0.0.5", "10.0.0.5:47809", "7:10.0.0.5", "7:12", "7:0x0c", "7:0x0a000005bac0")] == [["10.0.0.5"]] * 3 + [[], [], ["10.0.0.5"]]


# ---------------------------------------------------------------- SNMP
@pytest.fixture
def counter():
    vals = {OID: v2c.Counter32(FULL - 1000), UPTIME: v2c.TimeTicks(100 * 86400 * 30)}
    dev = SimpleNamespace(id="u", name="PDU", address="")
    srv = SnmpAgents([dev], lambda _d: vals)
    yield SimpleNamespace(address=dev.address, vals=vals)
    srv.shutdown()


@pytest.mark.parametrize("uptime_s,kind,after,gain", [
    (86400 * 30, v2c.Counter32, 500, 15.0),                         # 計滿：前面 1000 加後面 500，每格 0.01 度
    (3, v2c.Counter32, 500, 0.0),                                   # 設備剛重開
    (86400 * 30, v2c.Counter32, FULL // 2, 0.0),                    # 一次跳太多，不像計滿
    (86400 * 30, v2c.Gauge32, 500, 0.0),                            # 不是計數器
])
def test_full_counter_continues(tmp_path, counter, uptime_s, kind, after, gain):
    s = site({"energy_kwh": {"oid": OID, "scale": .01}}, address=counter.address)
    st = Store(tmp_path / "a.db")
    st.register(s.point_ids())
    w = SnmpWorker(s.lines[0], s.devices, st.sink)
    w.wrapped, w.client = st.wrapped, client("2c")
    t0, pid = int(time.time()) // 900 * 900 - 900, s.point_ids()[0]
    try:
        for i, v in enumerate((FULL - 3000, FULL - 1000, after, after + 100)):
            counter.vals |= {OID: kind(v), UPTIME: v2c.TimeTicks(uptime_s * 100)}
            mem, _ = w.client.read(counter.address, [OID])
            w.raw |= {(counter.address, k): x for k, x in mem.items()}
            w._watch(t0 + i * 60, [(pid, mem[OID] * .01)])
        st.flush()
        got = sum(v[0] for v in st._measured([pid], t0, t0 + 900, 900, 0)[pid].values())
        assert got == pytest.approx(20 + 1 + gain)
        ev = st.reader().execute("select kind, old, new from meter_event").fetchall()
        assert ev == ([("wrap", pytest.approx(FULL * .01 + 5), pytest.approx(5))] if gain else [])
    finally:
        w.client.close()
        st.db.close()


def test_one_silent_v3_device_does_not_disturb_the_others():
    dev = SimpleNamespace(id="u", name="UPS", address="")
    srv = SnmpAgents([dev], lambda _d: {OID: 7}, users=(V3,))
    c = client("3")
    try:
        assert c.read(dev.address, [OID])[0] == {OID: 7}
        eng, n = c.engines[dev.address], srv.requests
        c.timeout = .3
        with pytest.raises(CommError):
            c.read("127.0.0.1:9", [OID])
        c.timeout = 1
        assert c.read(dev.address, [OID])[0] == {OID: 7} and c.engines[dev.address] is eng and "127.0.0.1:9" not in c.engines and srv.requests == n + 1
    finally:
        c.close()
        srv.shutdown()


def test_wrap_events_have_a_name(env):  # noqa: F811
    c, app, _ = env()
    st = app.state.history.store
    pid = next(p for p in st.ids if p.endswith(":energy_kwh"))
    st.wrapped(pid, int(time.time()) - 60, 100.0, 1.0)
    st.wrapped(pid, int(time.time()) - 60, 100.0, 1.0)              # 同一刻只登記一次
    got = c.get("/api/quality").json()["events"]
    assert [x["kind_name"] for x in got] == ["計數器計滿重新起算"]
