"""SNMP：設定、解碼、掃描，以及對模擬設備實際連線。"""
from types import SimpleNamespace

import pytest

from meter_ems import __main__ as cli
from meter_ems import config, snmp
from meter_ems.errors import CommError
from meter_ems.sim_net import SnmpAgents
from meter_ems.snmp import SENSOR, UPS, SnmpClient, SnmpWorker
from meter_ems.templates import ConfigError

KW = f"{UPS}.4.4.1.4.1"
OWN = "1.3.6.1.4.1.9999"
V3 = ("ems", snmp.AUTH["SHA256"], "authpass1", snmp.PRIV["AES"], "privpass1")


def site(points=None, line=None, **dev):
    return config.parse({"lines": [{"id": "S", "protocol": "snmp", "interval_s": 1, "slow_interval_s": 1, "timeout_s": .5, **(line or {})}],
                         "devices": [{"id": "d", "line": "S", "address": "10.0.0.5", "points": points or {"power_kw": {"oid": KW, "scale": .001}}, **dev}]})


@pytest.fixture
def agent():
    vals = {KW: 4200, f"{SENSOR}.1.7": 8, f"{SENSOR}.2.7": 9, f"{SENSOR}.3.7": 1, f"{SENSOR}.4.7": 235,
            f"{OWN}.1.0": "23.5", f"{OWN}.2.0": "normal", f"{OWN}.3.0": -5}
    dev = SimpleNamespace(id="u", name="UPS-1", address="")
    srv = SnmpAgents([dev], lambda _d: vals, users=(V3,))
    yield SimpleNamespace(address=dev.address, vals=vals, srv=srv)
    srv.shutdown()


def client(version, **kw):
    c = {"3": {"username": "ems", "auth": "SHA256", "auth_password": "authpass1", "priv": "AES", "priv_password": "privpass1"}}.get(version, {})
    return SnmpClient(version, timeout=1, **{**c, **kw})


@pytest.mark.parametrize("make,word", [
    (lambda: site({"power_kw": {"oid": "UPS-MIB::x"}}), "1.3.6"),
    (lambda: site({"power_kw": {}}), "oid"),
    (lambda: site(address="http://10.0.0.5"), "address"),
    (lambda: site(line={"version": "4"}), "version"),
    (lambda: site(line={"version": 3}), "username"),
    (lambda: site(line={"version": 3, "username": "a", "auth": "SHA"}), "auth_password"),
    (lambda: site(line={"version": 3, "username": "a", "auth": "SHA", "auth_password": "short"}), "8 個字"),
    (lambda: site(line={"version": 3, "username": "a", "auth": "CRC", "auth_password": "longenough"}), "SHA256"),
    (lambda: site(line={"version": 3, "username": "a", "priv": "AES", "priv_password": "longenough"}), "auth"),
])
def test_config_errors(make, word):
    with pytest.raises(ConfigError, match=word):
        make()


@pytest.mark.parametrize("version", ["1", "2c", "3"])
def test_read_and_scan(agent, version):
    c = client(version)
    try:
        assert c.read(agent.address, [KW, f"{OWN}.1.0", f"{OWN}.3.0"])[0] == {KW: 4200, f"{OWN}.1.0": 23.5, f"{OWN}.3.0": -5}
        if version == "1":                                          # v1 只要有一個不存在，就整筆拒絕
            with pytest.raises(CommError) as e:
                c.read(agent.address, [KW, f"{OWN}.9.0"])
            assert e.value.refused
        else:
            assert c.read(agent.address, [KW, f"{OWN}.2.0", f"{OWN}.9.0"]) == ({KW: 4200}, {f"{OWN}.2.0", f"{OWN}.9.0"})
        rows = {r["OID"]: r for r in snmp.scan(c, agent.address)}
        assert set(rows) == {KW, f"{SENSOR}.4.7", f"{OWN}.1.0", f"{OWN}.3.0"}       # 文字和感測器的說明欄位不列
        assert rows[KW]["量測代號"] == "power_kw" and (rows[KW]["scale"], rows[KW]["換算單位"]) == ("", "w") and rows[KW]["設備名稱"] == "UPS-1"
        assert rows[f"{SENSOR}.4.7"]["量測代號"] == "temp_c" and rows[f"{SENSOR}.4.7"]["scale"] == "0.1"
    finally:
        c.close()


@pytest.mark.parametrize("version,change,word", [
    ("2c", {"community": "nope"}, "community"),
    ("3", {"username": "who"}, "使用者"),
    ("3", {"auth_password": "wrongpass"}, "驗證密碼"),
    ("3", {"priv_password": "wrongpass"}, "密碼"),
])
def test_wrong_login_is_explained(agent, version, change, word):
    c = client(version, **change)
    try:
        for _ in range(2):                                          # 再問一次說明也要一樣，不能只有第一次看得懂
            with pytest.raises(CommError, match=word) as e:
                c.read(agent.address, [KW])
            assert e.value.kind != "connect"                        # 只是這一台有問題，不能讓整條線路停下來
    finally:
        c.close()


def test_float_types():
    from pysnmp.proto.api import v2c
    assert snmp.value(v2c.OctetString(hexValue="9f780441bc0000")) == 23.5
    assert snmp.value(v2c.Counter64(2 ** 40)) == 2 ** 40
    for bad in (v2c.NoSuchObject(""), v2c.ObjectIdentifier("1.3.6"), v2c.OctetString("OK")):
        with pytest.raises(ValueError):
            snmp.value(bad)


@pytest.mark.parametrize("version", ["1", "2c"])
def test_worker_drops_missing_points_and_survives_dead_device(agent, version):
    out, now = {}, [1000.0]
    s = config.parse({"lines": [{"id": "S", "protocol": "snmp", "version": version, "interval_s": 10, "slow_interval_s": 10, "timeout_s": .5}],
                      "devices": [{"id": "a", "line": "S", "address": agent.address, "points": {
                          "power_kw": {"oid": KW, "scale": .001}, "temp_c": {"oid": f"{SENSOR}.4.7", "scale": .1}, "humidity_pct": {"oid": f"{OWN}.8.0"}}},
                          {"id": "b", "line": "S", "address": "127.0.0.1:9", "points": {"temp_c": {"oid": KW}}}]})
    w = SnmpWorker(s.lines[0], s.devices, lambda t, v: out.update(v), clock=lambda: now[0], sleep=lambda x: None)
    try:
        for _ in range(4):
            while w.step() == 0:
                pass
            now[0] += 10
        assert out == {"a:power_kw": pytest.approx(4.2), "a:temp_c": pytest.approx(23.5)}
        st = {d["id"]: d for d in w.device_status()}
        assert st["a"]["state"] == "ok" and st["a"]["unsupported"] == 1 and st["b"]["state"] == "offline" and "SNMP" in st["b"]["error"]
        assert not w.down_error
    finally:
        w.client.close()


def test_scan_import_and_test_commands(agent, tmp_path, monkeypatch, capsys):
    f, y = tmp_path / "s.csv", tmp_path / "site.yaml"
    assert cli.main(["snmp-scan", "--target", "127.0.0.1:9", "--target", agent.address, "--out", str(f)]) == 0
    text = f.read_text(encoding="utf-8-sig")
    assert f"{agent.address},UPS-1,{KW},輸出功率,4200.0,W,,w,power_kw,,," in text
    text = text.replace(",power_kw,,,", ",power_kw,機房 UPS,資訊,機房").replace(f"{OWN}.1.0,,23.5,,,,,,,", f"{OWN}.1.0,,23.5,,,,temp_c,機房 UPS,,")
    f.write_text(text, encoding="utf-8-sig")
    assert cli.main(["snmp-import", str(f), "--name", "測試", "--out", str(y)]) == 0
    capsys.readouterr()
    assert cli.main(["test", "--site", str(y)]) == 0
    got = capsys.readouterr().out
    assert "4.2 kW" in got and "23.5 °C" in got
    monkeypatch.setenv("A", "authpass1")
    monkeypatch.setenv("P", "privpass1")
    assert cli.main(["snmp-scan", "--target", agent.address, "--version", "3", "--username", "ems", "--auth", "sha-256", "--priv", "aes",
                     "--auth-password-env", "A", "--priv-password-env", "P", "--out", str(tmp_path / "v3.csv")]) == 0
