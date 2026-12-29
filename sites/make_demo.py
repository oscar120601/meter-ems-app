"""產生 sites/demo.yaml（虛構的範例廠區）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from meter_ems.importers import dump_yaml

lines = [{"id": f"L{i}", "name": n, "protocol": "modbus-tcp", "host": f"192.168.10.2{i}", "port": 502, "baud": 9600,
          "interval_s": 15, "slow_interval_s": 60} for i, n in ((1, "A 棟電表"), (2, "B 棟電表"), (3, "空調設備"))]
lines.append({"id": "L4", "name": "冰水主機（BACnet）", "protocol": "bacnet-ip", "host": "", "port": 47808, "interval_s": 15, "slow_interval_s": 60})
lines.append({"id": "L5", "name": "無線感測（MQTT）", "protocol": "mqtt", "host": "192.168.10.30", "port": 1883, "interval_s": 15})
lines.append({"id": "L6", "name": "空壓系統（OPC UA）", "protocol": "opc-ua", "host": "192.168.10.40", "port": 4840, "interval_s": 15, "slow_interval_s": 60})
lines.append({"id": "L7", "name": "太陽能（REST API）", "protocol": "rest", "host": "http://192.168.10.45/api", "interval_s": 15, "slow_interval_s": 60})
lines.append({"id": "L8", "name": "舊監控系統（資料庫）", "protocol": "database", "type": "sqlite", "database": "other-system.db", "interval_s": 15, "slow_interval_s": 60})
lines.append({"id": "L9", "name": "機房設備（SNMP）", "protocol": "snmp", "version": "2c", "community": "public", "interval_s": 15, "slow_interval_s": 60})
devs, kinds = [], [("空調箱", "空調"), ("照明", "照明"), ("插座", "插座"), ("排風機", "動力")]
devs.append({"id": "MAIN", "name": "總表", "line": "L1", "unit": 30, "template": "dpm-c530", "category": "總表", "area": "機房", "role": "main",
             "only": ["power_kw", "reactive_kvar", "energy_kwh"]})
for li, b in ((1, "A 棟"), (2, "B 棟")):
    u = 0
    for f in (1, 2, 3):
        for k, cat in kinds:
            u += 1
            devs.append({"id": f"{'AB'[li-1]}{f}{'HLPM'[[x[0] for x in kinds].index(k)]}", "name": f"{b} {f}F {k}", "line": f"L{li}",
                         "unit": u, "template": "dpm-c530", "category": cat, "area": f"{b} {f}F"})
    devs.append({"id": f"{'AB'[li-1]}M", "name": f"{b} 多迴路電表", "line": f"L{li}", "unit": 20, "template": "dpm-ma3222",
                 "circuits": [{"id": f"{'AB'[li-1]}M{c}", "name": f"{b} 辦公室照明 {c}", "channel": 3 * c - 2, "category": "照明",
                               "area": f"{b} 1F"} for c in range(1, 5)]})
devs.append({"id": "AHU1", "name": "AHU-1 空調箱回授", "line": "L3", "unit": 1, "template": "demo-ahu", "category": "空調", "area": "A 棟 1F"})
devs.append({"id": "AHU2", "name": "AHU-2 空調箱回授", "line": "L3", "unit": 2, "template": "demo-ahu", "category": "空調", "area": "B 棟 1F"})
devs.append({"id": "OUT", "name": "室外溫濕度", "line": "L3", "unit": 3, "template": "eyc-ths307", "category": "環境", "area": "屋頂"})
devs.append({"id": "CH1", "name": "CH-1 冰水主機", "line": "L4", "address": "192.168.10.51", "category": "空調", "area": "機房", "points": {
    "power_kw": {"object": "analog-input,1"}, "energy_kwh": {"object": "analog-input,2"},
    "water_supply_c": {"object": "analog-input,3"}, "water_return_c": {"object": "analog-input,4"},
    "flow_lpm": {"object": "analog-input,5"}}})
for n, area in ((1, "A 棟 2F"), (2, "B 棟 2F")):
    devs.append({"id": f"ENV{n}", "name": f"{area} 會議室溫濕度", "line": "L5", "topic": f"building/room{n}", "category": "環境", "area": area, "points": {
        "temp_c": {"topic": "{topic}/state", "path": "temperature"}, "humidity_pct": {"topic": "{topic}/state", "path": "humidity"}}})
devs.append({"id": "AIR1", "name": "空壓機 1 號", "line": "L6", "prefix": "Air.Comp1", "category": "動力", "area": "機房", "points": {
    "power_kw": {"node": "ns=2;s={prefix}.kW"}, "energy_kwh": {"node": "ns=2;s={prefix}.kWh"},
    "pressure_kpa": {"node": "ns=2;s={prefix}.Bar", "scale": 100}}})
devs.append({"id": "PV1", "name": "太陽能逆變器", "line": "L7", "url": "inverters", "category": "太陽能", "area": "屋頂", "role": "info", "points": {
    "power_kw": {"path": "items.[id=INV1].power_w", "scale": 0.001}, "energy_kwh": {"path": "items.[id=INV1].total_kwh"},
    "temp_c": {"path": "items.[id=INV1].temperature"}}})
devs.append({"id": "PUMP1", "name": "揚水泵", "line": "L8", "category": "動力", "area": "機房", "time_column": "logged_at",
             "query": "select tag, value, logged_at from latest", "points": {
                 "power_kw": {"where": {"tag": "PUMP1_KW"}, "column": "value"}, "energy_kwh": {"where": {"tag": "PUMP1_KWH"}, "column": "value"},
                 "flow_lpm": {"where": {"tag": "PUMP1_FLOW"}, "column": "value"}}})
devs.append({"id": "UPS1", "name": "機房 UPS", "line": "L9", "address": "192.168.10.60", "circuits": [
    {"id": "UPS1", "name": "機房 UPS 輸出", "category": "資訊", "area": "機房", "points": {
        "power_kw": {"oid": "1.3.6.1.2.1.33.1.4.4.1.4.1", "scale": 0.001}, "temp_c": {"oid": "1.3.6.1.2.1.33.1.2.7.0"}}}]})
d = {"site": {"name": "範例廠區", "contract_kw": 240, "carbon_factor": 0.467, "utc_offset_h": 8, "raw_days": 90,
              "report_by": "範例能源服務公司", "tariff": {"plan": "hv3"}}, "lines": lines, "devices": devs,
     "chillers": [{"id": "CHP", "name": "冰水系統", "water": "CH1", "rated_rt": 22, "target_kw_rt": 0.7}],
     "weather": {"point": "OUT"}}
Path(__file__).with_name("demo.yaml").write_text(dump_yaml(d), encoding="utf-8")
