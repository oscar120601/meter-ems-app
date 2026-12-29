"""BACnet/IP 與 MQTT：設定、解碼、排程、掃描，以及對模擬設備實際連線。"""
import csv
import shutil
import subprocess
import time

import pytest

from meter_ems import bacnet, config
from meter_ems.errors import CommError
from meter_ems.mqtt import MqttWorker
from meter_ems.scheduler import Collector
from meter_ems.sim import SimSite
from meter_ems.templates import ConfigError


def bac(points, **dev):
    return config.parse({"lines": [{"id": "B", "protocol": "bacnet-ip", "interval_s": 1, "slow_interval_s": 1, "timeout_s": 0.5}],
                         "devices": [{"id": "d", "line": "B", "address": "10.0.0.5", "points": points, **dev}]})


def mq(points, line=None, **dev):
    return config.parse({"lines": [{"id": "M", "protocol": "mqtt", "host": "127.0.0.1", "interval_s": 1, "slow_interval_s": 1, **(line or {})}],
                         "devices": [{"id": "d", "line": "M", "topic": "plant/m1", "points": points, **dev}]})


# ---------------------------------------------------------------- 設定檔
@pytest.mark.parametrize("make,word", [
    (lambda: bac({"temp_c": {"object": "AI1"}}), "analog-input,1"),
    (lambda: bac({"temp_c": {"object": "analog-input,1"}}, address="controller"), "address"),
    (lambda: bac({}), "沒有任何點位"),
    (lambda: mq({"temp_c": {"topic": "a/#"}}), "不能用"),
    (lambda: mq({"temp_c": {}}, topic=""), "缺少 topic"),
    (lambda: bac({"temp_c": {"object": "analog-input,1"}}, template="dpm-c530"), "modbus-tcp"),
])
def test_config_errors(make, word):
    with pytest.raises(ConfigError, match=word):
        make()


def test_missing_password_env(monkeypatch):
    monkeypatch.delenv("NOPE", raising=False)
    s = mq({"temp_c": {}}, {"username": "u", "password_env": "NOPE"})
    with pytest.raises(ConfigError, match="NOPE"):
        MqttWorker(s.lines[0], s.devices, None)


# ---------------------------------------------------------------- BACnet
class FakeBacnet:
    address = "fake"

    def __init__(self, limit=99, gone=()):
        self.limit, self.gone, self.calls = limit, set(gone), []

    def read(self, address, items):
        self.calls.append(len(items))
        if len(items) > self.limit:
            raise CommError("設備拒絕讀取（segmentation-not-supported）", "exception", 2)
        return {i: 50.0 for i in items if i[0] not in self.gone}, {i for i in items if i[0] in self.gone}

    def close(self):
        pass


def test_small_controller_gets_smaller_requests():
    qs = ["temp_c", "humidity_pct", "valve_pct", "damper_pct", "airflow_cmh", "speed_hz"]
    s = bac({q: {"object": f"analog-input,{i}"} for i, q in enumerate(qs, 1)})
    now, out, c = [0.0], [], FakeBacnet(limit=2, gone=["analog-input,3"])
    w = bacnet.BacnetWorker(s.lines[0], s.devices, lambda t, v: out.append(dict(v)), c, clock=lambda: now[0], sleep=lambda x: None)
    while w.step() == 0:
        pass
    assert set(out[0]) == {f"d:{q}" for q in qs if q != "valve_pct"}       # 不存在的點位不影響其他點位
    c.calls.clear()
    now[0] = 1.0
    while w.step() == 0:
        pass
    assert max(c.calls) <= 2 and sum(c.calls) == 5                          # 記住拆法，也不再問不存在的點位
    assert w.device_status()[0]["unsupported"] == 1 and w.bad == 0


def test_bacnet_scan_import_and_read(tmp_path):
    """對模擬設備走一次完整流程：掃描 → 填名稱 → 轉設定檔 → 收集。"""
    s = bac({"power_kw": {"object": "analog-input,1", "scale": 0.001}, "temp_c": {"object": "analog-input,2", "scale": 5 / 9, "add": -160 / 9}})
    sim = SimSite(s)
    host, port = sim.start()["B"]
    cli = bacnet.BacnetClient("127.0.0.1/24", port, 1)
    try:
        rows = bacnet.scan(cli, s.devices[0].address, wait=1)
        assert [r["物件"] for r in rows] == ["analog-input,1", "analog-input,2"] and rows[0]["設備編號"] == 1001
        with pytest.raises(CommError) as e:
            cli.read("127.0.0.1:9", [("analog-input,1", "present-value"), ("analog-input,2", "present-value")])
        assert e.value.kind == "timeout"
        vals, gone = cli.read(s.devices[0].address, [("analog-input,1", "present-value"), ("analog-input,9", "present-value")])
        assert len(vals) == 1 and gone == {("analog-input,9", "present-value")}
    finally:
        cli.close()
    rows[0].update(量測代號="power_kw", 迴路名稱="冰水主機", 分類="空調")
    rows[1].update(量測代號="temp_c", 迴路名稱="冰水主機", 單位="degrees-fahrenheit")
    bacnet.write_csv(rows, tmp_path / "scan.csv")
    d, notes = bacnet.site_from_scan(tmp_path / "scan.csv", "測試")
    assert not notes and d["devices"][0]["circuits"][0]["points"]["temp_c"] == {"object": "analog-input,2", "unit": "f"}
    s.lines[0].host, s.lines[0].port = host, port
    got = {}
    col = Collector(s, lambda t, v: got.update(v))
    col.start()
    try:
        wait_for(lambda: len(got) == 2)
        assert 0 < got["d:power_kw"] < 20 and 15 < got["d:temp_c"] < 35
    finally:
        col.stop()
        sim.stop()


def test_port_in_use_is_explained():
    a = bacnet.BacnetClient("127.0.0.1/24", 47955, 1)
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 47955))
        with pytest.raises(CommError, match="47955"):
            a.read("127.0.0.1:9", [("analog-input,1", "present-value")])


def test_scan_csv_requires_names(tmp_path):
    with open(tmp_path / "x.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, bacnet.COLUMNS)
        w.writeheader()
        w.writerow({"設備位址": "1.2.3.4", "設備編號": 1, "物件": "analog-input,1"})
    with pytest.raises(ConfigError, match="迴路名稱"):
        bacnet.site_from_scan(tmp_path / "x.csv", "x")


# ---------------------------------------------------------------- MQTT
def test_payloads_and_rate_limit():
    s = mq({"power_kw": {"path": "power.total", "scale": 0.001}, "energy_kwh": {"path": "e.0"}, "valve_pct": {"topic": "{topic}/valve", "scale": 100}})
    out, now = [], [1000.0]
    w = MqttWorker(s.lines[0], s.devices, lambda t, v: out.append(dict(v)), clock=lambda: now[0])
    w.down, now[0] = "", 1301.0
    assert w.device_status()[0]["state"] == "silent"                      # 從來沒送過資料也要提醒
    for k in range(500):                                                  # 送得再快，一個週期也只存一筆
        w.handle("plant/m1", b'{"power":{"total":%d},"e":[%d]}' % (1000 + 2000 * (k % 2), k))
    w.handle("plant/m1/valve", b"ON")
    w.emit()
    assert out == [{"d:power_kw": 2.0, "d:energy_kwh": 499.0, "d:valve_pct": 100.0}]
    for bad in (b"", b"not json", b'{"power":{}}', b'{"power":{"total":null},"e":[]}', b"[1,2]", b"\xff\xfe", b'{"power":{"total":1e99},"e":[NaN]}'):
        w.handle("plant/m1", bad)
    w.emit()
    assert len(out) == 1 and w.bad >= 14
    w.down = ""
    assert w.device_status()[0]["state"] == "ok"
    now[0] += 301
    assert w.device_status()[0]["state"] == "silent"


def wait_for(ok, seconds=15):
    end = time.time() + seconds
    while not ok():
        assert time.time() < end, "等太久"
        time.sleep(0.1)


@pytest.mark.skipif(not shutil.which("mosquitto"), reason="這台電腦沒有 mosquitto")
def test_real_broker_login_restart_and_retained(tmp_path):
    from meter_ems.sim_net import free_udp
    port = free_udp()
    (tmp_path / "pw").write_text("")
    subprocess.run(["mosquitto_passwd", "-b", str(tmp_path / "pw"), "u", "secret"], check=True)
    (tmp_path / "m.conf").write_text(f"listener {port} 127.0.0.1\nallow_anonymous false\npassword_file {tmp_path}/pw\nuser root\n")
    start = lambda: subprocess.Popen(["mosquitto", "-c", str(tmp_path / "m.conf")], stderr=subprocess.DEVNULL)
    pub = lambda *a: subprocess.run(["mosquitto_pub", "-p", str(port), "-u", "u", "-P", "secret", "-t", "plant/m1", *a]).returncode == 0
    s = mq({"power_kw": {"path": "kw"}}, {"port": port, "username": "u", "password": "secret"})
    bad = mq({"power_kw": {"path": "kw"}}, {"port": port, "username": "u", "password": "wrong"})
    got = []
    w, wb = MqttWorker(s.lines[0], s.devices, lambda t, v: got.append(dict(v))), MqttWorker(bad.lines[0], bad.devices, None)
    broker = start()
    try:
        wait_for(lambda: pub("-r", "-m", '{"kw": 99}'))                   # 保留訊息：連上時會收到，但不能當成現在的值
        w.client.reconnect_delay_set(1, 1)
        w.start(), wb.start()
        wait_for(lambda: not w.down and "拒絕" in wb.down)
        time.sleep(1.5)
        assert not got
        pub("-m", '{"kw": 12.5}')
        wait_for(lambda: got == [{"d:power_kw": 12.5}])
        broker.kill(), broker.wait()                                      # 伺服器重開後要自己接回來
        wait_for(lambda: w.down)
        broker = start()
        wait_for(lambda: not w.down)
        time.sleep(0.3)
        pub("-m", '{"kw": 7}')
        wait_for(lambda: got[-1] == {"d:power_kw": 7.0})
    finally:
        w.stop(), wb.stop()
        broker.kill()
        w.join(5), wb.join(5)
