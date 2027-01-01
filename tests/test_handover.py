"""點交總表（任務單 24-8：S1、S2、S3）。"""
import io
import json
import threading
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

from meter_ems import accounts as A
from meter_ems import config
from meter_ems import templates as T
from meter_ems.bacnet import BacnetWorker
from meter_ems.database import DatabaseWorker
from meter_ems.errors import CommError
from meter_ems.fixes import Fixes
from meter_ems.handover import Handover
from meter_ems.mqtt import MqttWorker
from meter_ems.opcua import OpcUaWorker
from meter_ems.quality import Quality
from meter_ems.queries import STALE_S, Queries
from meter_ems.rest import RestWorker
from meter_ems.scheduler import LineWorker
from meter_ems.server import create_app
from meter_ems.snmp import SnmpWorker
from meter_ems.store import B15, Store
from meter_ems.virtual import Virtuals
from tests.test_heat import NoLines, make_site, put
from tests.test_widgets_layout import WEB, _run_node

DAY = 86400
PW = "correct-horse"
H = {"X-EMS": "1"}


class FakeCollector:
    def __init__(self, workers):
        self.workers = workers


def _js(name: str) -> str:
    return json.dumps((WEB / name).read_text(encoding="utf-8"))


def test_handover_point_count_multi_channel_sensor_virtual(tmp_path):
    """多迴路電表、感測器、虛擬點位都各一列，沒有重複或漏掉。"""
    devs = [
        {"id": "d1", "line": "L", "topic": "d1", "name": "多迴路盤", "circuits": [
            {"id": "c1", "name": "空調1", "category": "空調", "area": "A 棟 3F", "role": "branch",
             "points": {"power_kw": {"path": "p1"}, "energy_kwh": {"path": "e1"}}},
            {"id": "c2", "name": "照明1", "category": "照明", "area": "A 棟 3F", "role": "branch",
             "points": {"power_kw": {"path": "p2"}, "energy_kwh": {"path": "e2"}}},
        ]},
        {"id": "s1", "line": "L", "topic": "s1", "name": "溫濕度計", "category": "環境", "role": "info",
         "points": {"temp_c": {"path": "t"}, "humidity_pct": {"path": "h"}}},
    ]
    virts = [
        {"name": "樓層合計", "kind": "meter", "terms": [{"id": "c1"}, {"id": "c2"}]},
        {"name": "體感指標", "kind": "value", "quantity": "calc",
         "terms": [{"id": "s1", "quantity": "temp_c", "k": 1.0}]},
    ]
    s, st, q, _an, (v1, v2) = make_site(tmp_path, devs, virtuals=virts)
    qa = Quality(q)
    vm = Virtuals(q)
    ho = Handover(q, qa, NoLines, vm)
    r = ho.report()

    pids = [x["pid"] for x in r["rows"]]
    assert len(pids) == len(set(pids))
    expected = {
        "c1:power_kw", "c1:energy_kwh", "c2:power_kw", "c2:energy_kwh",
        "s1:temp_c", "s1:humidity_pct",
        f"{v1}:power_kw", f"{v1}:energy_kwh", f"{v2}:calc",
    }
    assert set(pids) == expected
    assert r["summary"]["total"] == 9
    by = {x["pid"]: x for x in r["rows"]}
    assert by["c1:power_kw"]["place"] == "A 棟/3F"
    assert by["s1:temp_c"]["place"] == "未標示位置"
    assert by["s1:temp_c"]["role"] == "不算用電"
    assert by[f"{v1}:power_kw"]["device"] == "算出來的"
    assert by[f"{v1}:energy_kwh"]["virtual_counter"] is True


def test_handover_status_all_seven_levels_precedence_and_virtual_sources(tmp_path):
    """4.3 全部 7 種狀態、優先順序（同時符合兩種時用前面那種），以及虛擬點位來源有問題。"""
    devs = [
        {"id": "d_down", "line": "L", "topic": "d_down", "name": "斷線表", "category": "空調",
         "points": {"power_kw": {"path": "p"}}},
        {"id": "d_off", "line": "L", "topic": "d_off", "name": "離線表", "category": "空調",
         "points": {"power_kw": {"path": "p"}}},
        {"id": "d_sil", "line": "L", "topic": "d_sil", "name": "靜默表", "category": "空調",
         "points": {"power_kw": {"path": "p"}}},
        {"id": "d_wait", "line": "L", "topic": "d_wait", "name": "等待表", "category": "空調",
         "points": {"power_kw": {"path": "p"}}},
        {"id": "d_ok", "line": "L", "topic": "d_ok", "name": "正常表", "category": "空調",
         "points": {
             "power_kw": {"path": "p"},
             "energy_kwh": {"path": "e"},
             "temp_c": {"path": "t"},
             "current_a": {"path": "a"},
         }},
        {"id": "d_unst", "line": "L", "topic": "d_unst", "name": "不穩表", "category": "空調",
         "points": {
             "power_kw": {"path": "p"},
             "energy_kwh": {"path": "e"},
             "temp_c": {"path": "t"},
             "current_a": {"path": "a"},
         }},
    ]
    virts = [
        {"name": "異常虛擬", "kind": "value", "quantity": "power_kw",
         "terms": [{"id": "d_ok", "quantity": "power_kw"}, {"id": "d_off", "quantity": "power_kw"}]},
        {"name": "正常虛擬", "kind": "value", "quantity": "power_kw",
         "terms": [{"id": "d_ok", "quantity": "power_kw"}]},
    ]
    s, st, q, _an, (v_bad, v_good) = make_site(tmp_path, devs, virtuals=virts)
    now = 1_800_000_000.0
    st.latest["d_ok:power_kw"] = (now - 10, 55.0)               # 正常
    st.latest["d_ok:temp_c"] = (now - STALE_S - 60, 24.5)       # stale
    # d_ok:energy_kwh -> 設為 unsupported；d_ok:current_a -> 從來沒有資料 (no_data)
    st.latest["d_unst:power_kw"] = (now - 10, 30.0)             # unstable (第 6 級)
    st.latest["d_unst:temp_c"] = (now - STALE_S - 60, 22.0)     # stale + unstable -> stale 優先 (第 5 級)
    # d_unst:current_a -> no_data + unstable -> no_data 優先 (第 4 級)
    # d_unst:energy_kwh -> unsupported + unstable -> unsupported 優先 (第 2 級)
    # d_off:power_kw -> offline + unsupported -> offline 優先 (第 1 級)

    class StubWorker:
        def device_status(self):
            return [
                {"id": "d_down", "state": "line_down"},
                {"id": "d_off", "state": "offline"},
                {"id": "d_sil", "state": "silent"},
                {"id": "d_wait", "state": "wait"},
                {"id": "d_ok", "state": "ok"},
                {"id": "d_unst", "state": "unstable"},
            ]

        def unsupported_points(self):
            return {"d_off:power_kw", "d_ok:energy_kwh", "d_unst:energy_kwh"}

    qa = Quality(q, clock=lambda: now)
    vm = Virtuals(q)
    ho = Handover(q, qa, FakeCollector([StubWorker()]), vm, clock=lambda: now)
    by = {x["pid"]: x for x in ho.report()["rows"]}

    assert (by["d_down:power_kw"]["status_text"], by["d_down:power_kw"]["problem"]) == ("線路連不上", True)
    assert (by["d_off:power_kw"]["status_text"], by["d_off:power_kw"]["problem"]) == ("沒回應，降頻重試", True)   # 1 > 2
    assert (by["d_sil:power_kw"]["status_text"], by["d_sil:power_kw"]["problem"]) == ("太久沒送資料", True)
    assert (by["d_ok:energy_kwh"]["status_text"], by["d_ok:energy_kwh"]["problem"]) == ("讀不到這個點位", True)
    assert (by["d_wait:power_kw"]["status_text"], by["d_wait:power_kw"]["problem"]) == ("等待第一次讀取", False)
    assert (by["d_ok:current_a"]["status_text"], by["d_ok:current_a"]["problem"]) == ("還沒有資料", True)
    assert (by["d_ok:temp_c"]["status_text"], by["d_ok:temp_c"]["problem"]) == ("太久沒更新", True)
    assert (by["d_unst:power_kw"]["status_text"], by["d_unst:power_kw"]["problem"]) == ("偶爾沒回應", True)
    assert (by["d_ok:power_kw"]["status_text"], by["d_ok:power_kw"]["problem"]) == ("正常", False)

    # 同時符合兩種時，前面那種優先
    assert by["d_unst:energy_kwh"]["status_text"] == "讀不到這個點位"   # 2 > 6
    assert by["d_unst:current_a"]["status_text"] == "還沒有資料"        # 4 > 6
    assert by["d_unst:temp_c"]["status_text"] == "太久沒更新"           # 5 > 6

    # 虛擬點位：來源有問題 vs 來源都正常
    assert (by[f"{v_bad}:power_kw"]["status_text"], by[f"{v_bad}:power_kw"]["problem"]) == ("來源有問題", True)
    assert [x["pid"] for x in by[f"{v_bad}:power_kw"]["problem_sources"]] == ["d_off:power_kw"]
    assert (by[f"{v_good}:power_kw"]["status_text"], by[f"{v_good}:power_kw"]["problem"]) == ("正常", False)
    assert by[f"{v_good}:power_kw"]["problem_sources"] == []


def test_unsupported_points_all_seven_protocols_and_device_status_unchanged(tmp_path):
    """7 種通訊格式（Modbus、BACnet、OPC UA、SNMP、REST、資料庫、MQTT）都指得出是哪一點讀不到，且 device_status() 欄位與數量不變。"""
    expected_keys = {"id", "name", "line", "where", "template", "circuits", "state", "last_ok", "error", "retry_at", "unsupported"}
    now = 1_800_000_000.0
    clk = lambda: now
    sink = lambda *_a: None

    # 1. Modbus
    s_mb = config.parse({
        "site": {"name": "t"},
        "lines": [{"id": "L", "protocol": "modbus-tcp", "host": "127.0.0.1", "interval_s": 10, "slow_interval_s": 10}],
        "devices": [{"id": "m1", "line": "L", "unit": 1, "name": "M1", "category": "空調",
                     "points": {"power_kw": {"address": 10, "type": "u16"}, "current_a": {"address": 20, "type": "u16"}}}],
    })
    class FakeModbus:
        calls = 0
        def read(self, unit, fn, start, count):
            self.calls += 1
            if start <= 20 < start + count:
                raise CommError("illegal address", "exception", 2)
            return [100] * count
        def close(self): pass
    c_mb = FakeModbus()
    w_mb = LineWorker(s_mb.lines[0], s_mb.devices, sink, client=c_mb, clock=clk, sleep=lambda _: None)
    w_mb.step()
    assert w_mb.unsupported_points() == {"m1:current_a"}
    ds_mb = w_mb.device_status()
    assert set(ds_mb[0]) == expected_keys and ds_mb[0]["unsupported"] == 1
    before = c_mb.calls
    assert w_mb.unsupported_points() == {"m1:current_a"}
    assert c_mb.calls == before  # 查狀態不能多問一次設備

    # 2. BACnet
    s_bn = config.parse({
        "site": {"name": "t"},
        "lines": [{"id": "L", "protocol": "bacnet-ip", "host": "127.0.0.1", "interval_s": 10, "slow_interval_s": 10}],
        "devices": [{"id": "b1", "line": "L", "address": "10.0.0.2", "name": "B1", "category": "空調",
                     "points": {"power_kw": {"object": "analog-input,1"}, "temp_c": {"object": "analog-input,2"}}}],
    })
    class FakeBacnet:
        def read(self, addr, items):
            return {("analog-input,1", "present-value"): 12.3}, {("analog-input,2", "present-value")}
        def close(self): pass
    w_bn = BacnetWorker(s_bn.lines[0], s_bn.devices, sink, client=FakeBacnet(), clock=clk, sleep=lambda _: None)
    w_bn.step()
    assert w_bn.unsupported_points() == {"b1:temp_c"}
    assert set(w_bn.device_status()[0]) == expected_keys and w_bn.device_status()[0]["unsupported"] == 1

    # 3. OPC UA
    s_op = config.parse({
        "site": {"name": "t"},
        "lines": [{"id": "L", "protocol": "opc-ua", "host": "127.0.0.1", "interval_s": 10, "slow_interval_s": 10}],
        "devices": [{"id": "o1", "line": "L", "name": "O1", "category": "空調",
                     "points": {"power_kw": {"node": "ns=2;s=OK"}, "temp_c": {"node": "ns=2;s=BAD"}}}],
    })
    class FakeOpcUa:
        url = "opc.tcp://127.0.0.1:4840"
        def read(self, nodes):
            return {"ns=2;s=OK": 42.0}, {"ns=2;s=BAD": "BadNodeIdUnknown"}
        def close(self): pass
    w_op = OpcUaWorker(s_op.lines[0], s_op.devices, sink, client=FakeOpcUa(), clock=clk, sleep=lambda _: None)
    w_op.step()
    assert w_op.unsupported_points() == {"o1:temp_c"}
    assert set(w_op.device_status()[0]) == expected_keys and w_op.device_status()[0]["unsupported"] == 1

    # 4. SNMP
    s_sn = config.parse({
        "site": {"name": "t"},
        "lines": [{"id": "L", "protocol": "snmp", "interval_s": 10, "slow_interval_s": 10}],
        "devices": [{"id": "n1", "line": "L", "address": "10.0.0.3", "name": "N1", "category": "空調",
                     "points": {"power_kw": {"oid": "1.3.6.1.4.1.1.1"}, "temp_c": {"oid": "1.3.6.1.4.1.1.2"}}}],
    })
    class FakeSnmp:
        wraps = set()
        def read(self, addr, oids):
            return {"1.3.6.1.4.1.1.1": 88.0}, {"1.3.6.1.4.1.1.2"}
        def close(self): pass
    w_sn = SnmpWorker(s_sn.lines[0], s_sn.devices, sink, client=FakeSnmp(), clock=clk, sleep=lambda _: None)
    w_sn.step()
    assert w_sn.unsupported_points() == {"n1:temp_c"}
    assert set(w_sn.device_status()[0]) == expected_keys and w_sn.device_status()[0]["unsupported"] == 1

    # 5. REST
    s_rs = config.parse({
        "site": {"name": "t"},
        "lines": [{"id": "L", "protocol": "rest", "host": "http://127.0.0.1:9000", "interval_s": 10, "slow_interval_s": 10}],
        "devices": [{"id": "r1", "line": "L", "url": "status", "name": "R1", "category": "空調",
                     "points": {"power_kw": {"path": "kw"}, "temp_c": {"path": "missing_field"}}}],
    })
    class FakeRest:
        def load(self, url):
            return {"kw": 15.5}
        def close(self): pass
    w_rs = RestWorker(s_rs.lines[0], s_rs.devices, sink, client=FakeRest(), clock=clk, sleep=lambda _: None)
    w_rs.step()
    assert w_rs.unsupported_points() == {"r1:temp_c"}
    assert set(w_rs.device_status()[0]) == expected_keys and w_rs.device_status()[0]["unsupported"] == 1

    # 6. Database
    s_db = config.parse({
        "site": {"name": "t"},
        "lines": [{"id": "L", "protocol": "database", "type": "sqlite", "database": str(tmp_path / "x.db"),
                   "interval_s": 10, "slow_interval_s": 10}],
        "devices": [{"id": "db1", "line": "L", "query": "select tag, val from m", "name": "DB1", "category": "空調",
                     "points": {"power_kw": {"column": "val", "where": {"tag": "KW"}},
                                "temp_c": {"column": "val", "where": {"tag": "NO_SUCH"}}}}],
    })
    class FakeDb:
        def load(self, sql):
            return [{"tag": "KW", "val": 21.0}]
        def close(self): pass
    w_db = DatabaseWorker(s_db.lines[0], s_db.devices, sink, client=FakeDb(), clock=clk, sleep=lambda _: None)
    w_db.step()
    assert w_db.unsupported_points() == {"db1:temp_c"}
    assert set(w_db.device_status()[0]) == expected_keys and w_db.device_status()[0]["unsupported"] == 1

    # 7. MQTT
    s_mq = config.parse({
        "site": {"name": "t"},
        "lines": [{"id": "L", "protocol": "mqtt", "host": "127.0.0.1", "interval_s": 10, "slow_interval_s": 10}],
        "devices": [{"id": "q1", "line": "L", "topic": "m/q1", "name": "Q1", "category": "空調",
                     "points": {"power_kw": {"path": "kw"}, "temp_c": {"path": "missing"}}}],
    })
    w_mq = MqttWorker(s_mq.lines[0], s_mq.devices, sink, clock=clk)
    w_mq.down = ""
    w_mq.handle("m/q1", b'{"kw": 33.2}')
    assert w_mq.unsupported_points() == {"q1:temp_c"}
    assert set(w_mq.device_status()[0]) == expected_keys and w_mq.device_status()[0]["unsupported"] == 1


def test_handover_last_value_memory_db_zero_and_virtual(tmp_path):
    """最後讀值：記憶體有、只有資料庫有（重啟後）、都沒有、數值 0 不當成沒有、虛擬非累積與累積點位。"""
    devs = [
        {"id": "m1", "line": "L", "topic": "m1", "name": "M1", "category": "空調",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}, "temp_c": {"path": "t"}, "run_state": {"path": "r"}}},
        {"id": "m2", "line": "L", "topic": "m2", "name": "M2", "category": "照明",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}},
    ]
    virts = [
        {"name": "合計表", "kind": "meter", "terms": [{"id": "m1"}, {"id": "m2"}]},
    ]
    s, st, q, _an, (v1,) = make_site(tmp_path, devs, virtuals=virts)
    now = 1_800_000_000
    # m1:power_kw 在記憶體裡且為 0.0（不能當成沒有！）
    st.latest["m1:power_kw"] = (now - 30, 0.0)
    # m2:power_kw 記憶體是空的（模擬剛重開機），只在資料庫 agg15 裡有值
    put(st, "m2:power_kw", [(now - 3600, 11.0, 10.0, 12.0, 12.5)], now - 900)
    # m1:temp_c 只在 sample 裡有值
    st.insert([(st.ids["m1:temp_c"], now - 120, 23.4)])
    # m1:run_state 在記憶體裡是 0（停止）
    st.latest["m1:run_state"] = (now - 10, 0.0)
    # m1:energy_kwh 兩邊都沒有

    qa = Quality(q, clock=lambda: now)
    vm = Virtuals(q)
    ho = Handover(q, qa, NoLines, vm, clock=lambda: now)
    by = {x["pid"]: x for x in ho.report()["rows"]}

    assert by["m1:power_kw"]["value"] == 0.0 and by["m1:power_kw"]["status"] == "ok" and by["m1:power_kw"]["no_data"] is False
    assert by["m2:power_kw"]["value"] == 12.5 and by["m2:power_kw"]["ts"] == now - 3600
    assert by["m1:temp_c"]["value"] == 23.4 and by["m1:temp_c"]["ts"] == now - 120
    assert by["m1:run_state"]["value"] == 0.0 and by["m1:run_state"]["states"] == ["停止", "運轉"]
    assert by["m1:energy_kwh"]["value"] is None and by["m1:energy_kwh"]["ts"] is None and by["m1:energy_kwh"]["no_data"] is True
    # 虛擬非累積點位（power_kw）即使來源之一只在資料庫，也能算出 0.0 + 12.5 = 12.5
    assert by[f"{v1}:power_kw"]["value"] == pytest.approx(12.5) and by[f"{v1}:power_kw"]["virtual_counter"] is False
    # 虛擬累積點位（energy_kwh）固定不顯示即時讀值
    assert by[f"{v1}:energy_kwh"]["value"] is None and by[f"{v1}:energy_kwh"]["virtual_counter"] is True


def test_handover_completeness_matches_quality_and_edge_cases(tmp_path):
    """完整率和資料品質相同；從來沒有資料、這 7 天都沒有、只有 2 天、慢速點位、虛擬點位。"""
    lines = [
        {"id": "L", "protocol": "mqtt", "host": "x", "interval_s": 60, "slow_interval_s": 1800},
    ]
    devs = [
        {"id": "c_full", "line": "L", "topic": "a", "name": "完整表", "category": "空調",
         "points": {"power_kw": {"path": "p"}, "temp_c": {"path": "t"}}},         # temp_c 是 slow (1800s)
        {"id": "c_old", "line": "L", "topic": "b", "name": "七天無資料", "category": "空調",
         "points": {"power_kw": {"path": "p"}}},
        {"id": "c_2d", "line": "L", "topic": "c", "name": "兩天表", "category": "空調",
         "points": {"power_kw": {"path": "p"}}},
        {"id": "c_never", "line": "L", "topic": "d", "name": "從無資料", "category": "空調",
         "points": {"power_kw": {"path": "p"}}},
    ]
    virts = [
        {"name": "虛擬和", "kind": "value", "quantity": "power_kw",
         "terms": [{"id": "c_full", "quantity": "power_kw"}, {"id": "c_2d", "quantity": "power_kw"}]},
    ]
    s, st, q, _an, (v1,) = make_site(tmp_path, devs, lines=lines, virtuals=virts)
    now = q.day0(1_800_000_000) + 12 * 3600
    t0 = q.day0(now) - 6 * DAY
    rolled = now

    # c_full:power_kw 整個 7 天缺 1 格（驗證完整率與 Quality 相同且不到 100%）
    slots_7d = list(range(t0, now, B15))
    put(st, "c_full:power_kw", [(t, 10.0, 10.0, 10.0, 10.0) for t in slots_7d[:-1]], rolled)
    # c_full:temp_c 慢速點位每 30 分鐘一筆（每 2 格一筆）→ 完整率應為 1.0
    put(st, "c_full:temp_c", [(t, 24.0, 24.0, 24.0, 24.0) for t in range(t0, now, 1800)], rolled)
    # c_old:power_kw 只有 10 天前一筆，這 7 天都沒有 → rate == 0.0
    put(st, "c_old:power_kw", [(t0 - 3 * DAY, 5.0, 5.0, 5.0, 5.0)], rolled)
    # c_2d:power_kw 從 2 天前才開始且完整 → rate == 1.0 且 rate_from == now - 2*DAY
    start_2d = now - 2 * DAY
    put(st, "c_2d:power_kw", [(t, 8.0, 8.0, 8.0, 8.0) for t in range(start_2d, now, B15)], rolled)

    qa = Quality(q, clock=lambda: now)
    vm = Virtuals(q)
    ho = Handover(q, qa, NoLines, vm, clock=lambda: now)

    hr = ho.report()
    qr = qa.report(7)
    by_h = {x["pid"]: x for x in hr["rows"]}
    by_q = {x["id"]: x for x in qr["circuits"]}

    assert by_h["c_full:power_kw"]["rate"] == pytest.approx(by_q["c_full"]["rate"])
    assert by_h["c_full:power_kw"]["rate"] < 1.0
    assert by_h["c_full:temp_c"]["rate"] == pytest.approx(1.0)
    assert by_h["c_old:power_kw"]["rate"] == 0.0
    assert by_h["c_2d:power_kw"]["rate"] == pytest.approx(1.0)
    assert by_h["c_2d:power_kw"]["rate_from"] == start_2d
    assert by_h["c_never:power_kw"]["rate"] is None
    assert by_h[f"{v1}:power_kw"]["rate"] == pytest.approx(qa.rates([f"{v1}:power_kw"], t0, now)[f"{v1}:power_kw"])
    assert by_h[f"{v1}:power_kw"]["rate_from"] == start_2d


def test_handover_cache_invalidation_and_single_flight(tmp_path):
    """暫存：5 分鐘內不重算但讀值會更新；修正、換表、新增虛擬點位後立即失效；多人同時開只算一次。"""
    devs = [
        {"id": "m1", "line": "L", "topic": "m1", "name": "M1", "category": "空調",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}},
    ]
    s, st, q, _an, _ = make_site(tmp_path, devs)
    now = [float(q.day0(1_800_000_000) + 12 * 3600)]
    mono = [1000.0]
    t0 = q.day0(now[0]) - 6 * DAY
    put(st, "m1:power_kw", [(t, 20.0, 20.0, 20.0, 20.0) for t in range(t0, int(now[0]), B15)], int(now[0]))
    put(st, "m1:energy_kwh", [(t, 100.0 + i, 100.0 + i, 100.0 + i, 100.0 + i) for i, t in enumerate(range(t0, int(now[0]), B15))], int(now[0]))
    st.latest["m1:power_kw"] = (now[0] - 10, 20.0)

    qa = Quality(q, clock=lambda: now[0])
    fx = Fixes(q, clock=lambda: now[0])
    vm = Virtuals(q)
    ho = Handover(q, qa, NoLines, vm, clock=lambda: now[0], mono=lambda: mono[0])

    calls = 0
    call_lock = threading.Lock()
    orig_detail = qa._detail
    entered = threading.Event()
    release = threading.Event()
    gate = False

    def spy_detail(pids, a, b):
        nonlocal calls
        with call_lock:
            calls += 1
        if gate:
            entered.set()
            release.wait(timeout=5)
        return orig_detail(pids, a, b)

    qa._detail = spy_detail

    # 1. 多人同時打開（6 條執行緒併發）：只算一次，全部拿到結果
    gate = True
    results = []
    errors = []

    def worker():
        try:
            results.append(ho.report())
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for th in threads:
        th.start()
    assert entered.wait(timeout=5)
    time.sleep(0.05)  # 讓其餘執行緒都在等同一把鎖
    release.set()
    for th in threads:
        th.join(timeout=5)
    gate = False
    assert not errors and len(results) == 6
    assert calls == 1

    # 2. 5 分鐘內再開不重算完整率，但記憶體讀值更新會立刻反映
    mono[0] += 60
    now[0] += 60
    st.latest["m1:power_kw"] = (now[0] - 5, 99.5)
    r2 = ho.report()
    assert calls == 1
    assert {x["pid"]: x for x in r2["rows"]}["m1:power_kw"]["value"] == 99.5

    # 3. 超過 5 分鐘後重算
    mono[0] += 300
    ho.report()
    assert calls == 2

    # 4. 修正數值後 q.clear() 立即讓暫存失效
    cnt = fx.preview("m1:power_kw", int(now[0]) - 3600, int(now[0]))["count"]
    fx.apply("m1:power_kw", int(now[0]) - 3600, int(now[0]), None, None, "set", 25.0, "測試修正", "admin", cnt)
    ho.report()
    assert calls == 3

    # 5. 登記換表後 q.clear() 立即讓暫存失效
    # 寫入整刻對齊的舊表→新表連續讀數（兩筆以上才不會被當成單筆暴減濾掉）
    ts_ev = int(now[0]) // B15 * B15 - B15
    put(st, "m1:energy_kwh", [(ts_ev - B15, 900.0, 900.0, 900.0, 900.0), (ts_ev, 10.0, 10.0, 10.0, 10.0), (ts_ev + B15, 12.0, 12.0, 12.0, 12.0)], ts_ev + 2 * B15)
    qa.add("m1:energy_kwh", ts_ev, "change", 900.0, 0.0, "換新表", "admin")
    ho.report()
    assert calls == 4

    # 6. 新增虛擬點位立刻看得到，並重算完整率
    saved = vm.save({"name": "新虛擬", "kind": "value", "quantity": "power_kw", "terms": [{"id": "m1", "quantity": "power_kw"}]}, "admin")
    r_v = ho.report()
    assert calls == 5
    assert any(x["pid"] == f"{saved['id']}:power_kw" for x in r_v["rows"])


def test_handover_meter_changes_and_other_events(tmp_path):
    """換表兩次（含超過 7 天前）、歸零一次 → 寫 2、展開有其他登記；非累積與虛擬寫 None。"""
    devs = [
        {"id": "m1", "line": "L", "topic": "m1", "name": "M1", "category": "空調",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}},
    ]
    virts = [{"name": "虛擬表", "kind": "meter", "terms": [{"id": "m1"}]}]
    s, st, q, _an, (v1,) = make_site(tmp_path, devs, virtuals=virts)
    now = 1_800_000_000
    with st.lock:
        st.db.executemany(
            "insert into meter_event(pid, ts, kind, old, new, note, who, made) values(?,?,?,?,?,?,?,?)",
            [
                ("m1:energy_kwh", now - 30 * DAY, "change", 1000, 0, "第一次換表", "a", now),
                ("m1:energy_kwh", now - 2 * DAY, "change", 500, 0, "第二次換表", "a", now),
                ("m1:energy_kwh", now - 1 * DAY, "reset", 100, 0, "歸零", "a", now),
                ("m1:energy_kwh", now - 3600, "wrap", 4294967295, 1, "計滿", "", now),
            ],
        )
        st.db.commit()
    qa = Quality(q, clock=lambda: now)
    vm = Virtuals(q)
    by = {x["pid"]: x for x in Handover(q, qa, NoLines, vm, clock=lambda: now).report()["rows"]}
    assert by["m1:energy_kwh"]["changes"] == 2
    assert by["m1:energy_kwh"]["other_events"] == {"reset": 1, "wrap": 1}
    assert by["m1:power_kw"]["changes"] is None
    assert by[f"{v1}:energy_kwh"]["changes"] is None


def test_handover_no_secrets_in_api_or_excel_and_permissions(tmp_path):
    """敏感內容（密碼、權杖、community、SNMPv3、帶帳密網址、?token=、SQL、閘道器 IP）在 API 和 Excel 都找不到；權限正確。"""
    SECRETS = [
        "SECRET_MQTT_PW", "SECRET_OPC_PW", "SECRET_REST_TOKEN", "SECRET_REST_PW",
        "SECRET_QUERY_TOK", "SECRET_URL_PASS", "SECRET_SNMP_COMM", "SECRET_V3_AUTH",
        "SECRET_V3_PRIV", "SECRET_DB_PW", "SELECT secret_col FROM secret_tbl",
        "192.168.99.88", "192.168.99.77", "192.168.99.66",
    ]
    d = {
        "site": {"name": "機密測試廠", "utc_offset_h": 8},
        "lines": [
            {"id": "L_MB", "name": "Modbus線", "protocol": "modbus-tcp", "host": "192.168.99.88", "port": 502},
            {"id": "L_MQ", "name": "MQTT線", "protocol": "mqtt", "host": "192.168.99.77",
             "username": "u1", "password": "SECRET_MQTT_PW"},
            {"id": "L_OP", "name": "OPC線", "protocol": "opc-ua", "host": "192.168.99.66",
             "username": "u2", "password": "SECRET_OPC_PW"},
            {"id": "L_RS", "name": "REST線", "protocol": "rest",
             "host": "https://user:SECRET_URL_PASS@192.168.99.88/base",
             "token": "SECRET_REST_TOKEN", "password": "SECRET_REST_PW"},
            {"id": "L_SN", "name": "SNMP線", "protocol": "snmp", "version": "3",
             "community": "SECRET_SNMP_COMM", "username": "snmpu",
             "auth": "SHA", "auth_password": "SECRET_V3_AUTH", "priv": "AES", "priv_password": "SECRET_V3_PRIV"},
            {"id": "L_DB", "name": "DB線", "protocol": "database", "type": "postgresql",
             "host": "192.168.99.88", "database": "bms", "username": "dbu", "password": "SECRET_DB_PW"},
        ],
        "devices": [
            {"id": "mb1", "line": "L_MB", "unit": 3, "name": "主表", "category": "空調",
             "points": {"energy_kwh": {"address": 100, "type": "u32", "scale": 0.1,
                                       "plus": [{"address": 102, "type": "u32", "scale": 1000}]}}},
            {"id": "mq1", "line": "L_MQ", "topic": "m/1", "name": "MQ表", "category": "照明",
             "points": {"power_kw": {"path": "p"}}},
            {"id": "op1", "line": "L_OP", "prefix": "M1", "name": "OP表", "category": "照明",
             "points": {"power_kw": {"node": "ns=2;s={prefix}.kW"}}},
            {"id": "rs1", "line": "L_RS", "url": "api/meter1?token=SECRET_QUERY_TOK", "name": "RS表", "category": "照明",
             "points": {"power_kw": {"path": "data.kw"}}},
            {"id": "sn1", "line": "L_SN", "address": "10.1.2.3", "name": "SN表", "category": "照明",
             "points": {"power_kw": {"oid": "1.3.6.1.4.1.1.1"}}},
            {"id": "db1", "line": "L_DB", "query": "SELECT secret_col FROM secret_tbl WHERE id=1", "name": "DB表", "category": "照明",
             "points": {"power_kw": {"column": "secret_col", "where": {"tag": "CH1"}}}},
        ],
    }
    s = config.parse(d)
    st = Store(tmp_path / "sec.db")
    st.register(s.point_ids())
    app = create_app(s, st, NoLines)
    app.acc = A.Accounts(tmp_path)
    app.acc.add("boss", PW, "admin")
    app.acc.add("eng", PW, "engineer")
    app.acc.add("owner", PW, "viewer")

    def login(name):
        c = TestClient(app, headers=H)
        assert c.post("/api/login", json={"name": name, "password": PW}).status_code == 200
        return c

    # 權限：未登入 401、檢視者 403、工程人員 200、管理者 200
    assert TestClient(app, headers=H).get("/api/handover").status_code == 401
    assert login("owner").get("/api/handover").status_code == 403
    eng_c = login("eng")
    boss_c = login("boss")
    assert eng_c.get("/api/handover").status_code == 200
    resp = boss_c.get("/api/handover")
    assert resp.status_code == 200
    data = resp.json()

    api_dump = json.dumps(data, ensure_ascii=False)
    for sec in SECRETS:
        assert sec not in api_dump, f"API 洩漏敏感內容: {sec}"

    by = {x["pid"]: x for x in data["rows"]}
    # REST 路徑留著但問號後面已移除；DB 只留欄位與條件無 SQL；Modbus plus 兩個暫存器都列出
    assert by["rs1:power_kw"]["address"] == "api/meter1 → data.kw"
    assert by["rs1:power_kw"]["where"] == "api/meter1"
    assert by["db1:power_kw"]["address"] == "欄位 secret_col（條件：tag=CH1）"
    assert by["db1:power_kw"]["where"] == ""
    assert "位址 100" in by["mb1:energy_kwh"]["address"] and "位址 102" in by["mb1:energy_kwh"]["address"]

    # 用前端真實 buildExport 產生 Excel payload，送給真實 /api/table.xlsx 並檢查兩個分頁都沒有敏感字
    out = _run_node(f"""
      const vm = require('node:vm');
      const SITE = {{name: '機密測試廠', version: '0.23.0', utc_offset_h: 8}};
      const ctx = {{
        SITE, PAGES: {{}},
        nf: (v, d = 0) => v == null ? '—' : Number(v).toLocaleString('en-US', {{minimumFractionDigits: d, maximumFractionDigits: d}}),
        esc: (s) => String(s ?? ''),
        toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
        hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
        md: (t) => {{ const d = new Date((t + 28800) * 1000); return (d.getUTCMonth() + 1) + '/' + d.getUTCDate(); }},
        stamp: () => '',
        $: () => null, document: {{querySelectorAll: () => []}},
      }};
      vm.createContext(ctx);
      vm.runInContext({_js("handover.js")} + '\\nglobalThis.HandoverUI = HandoverUI;', ctx);
      const data = {json.dumps(data, ensure_ascii=False)};
      console.log(JSON.stringify(ctx.HandoverUI.buildExport(data, data.rows)));
    """)
    xresp = boss_c.post("/api/table.xlsx", json=out["payload"])
    assert xresp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(xresp.content))
    all_xlsx = "\n".join(str(v) for ws in wb.worksheets for r in ws.iter_rows(values_only=True) for v in r if v is not None)
    for sec in SECRETS:
        assert sec not in all_xlsx, f"Excel 洩漏敏感內容: {sec}"
    assert "內含設備位址，交給別人以前請先確認" in all_xlsx


def test_handover_ui_xss_filters_pagination_export_and_refresh(tmp_path):
    """名稱含 <、引號、= 開頭（畫面與 Excel 安全）；>200 列篩選排序與 Excel 涵蓋全部；自動更新不打斷打字、展開與捲動。"""
    # 造 250 筆資料，含惡意名稱
    now = 1_800_000_000
    rows = []
    for i in range(250):
        name = '=CMD|"calc"!A0 <img src=x onerror=1>' if i == 0 else f'迴路 {i}'
        rows.append({
            "order": i, "pid": f"c{i}:power_kw", "name": name, "tag": f"T{i}",
            "place": f"A 棟/{(i % 5) + 1}F", "device": f"表 {i}", "line_id": "L1" if i % 2 == 0 else "L2",
            "line": "線路一" if i % 2 == 0 else "線路二", "where": f"站號 {i + 1}",
            "status": "unsupported" if i == 240 else "ok",
            "status_text": "讀不到這個點位" if i == 240 else "正常",
            "problem": i == 240, "value": None if i == 240 else 1234.5678 if i == 1 else float(i), "ts": None if i == 240 else now - i * 10,
            "rate": None if i == 240 else (0.9 if i == 235 else 1.0), "rate_from": None,
            "no_data": i == 240, "changes": 2 if i == 230 else 0, "other_events": {},
            "virtual": False, "virtual_counter": False, "problem_sources": [],
            "category": "空調", "role": "分路", "parent": "", "equip": "", "check": "", "note": "",
            "protocol": "modbus-tcp", "protocol_name": "Modbus TCP", "template": "T",
            "quantity": "power_kw", "quantity_name": "有效功率", "unit": "kW", "digits": 1,
            "counter": False, "states": [], "address": "功能碼 3，位址 10，u16", "scale": "×1",
            "interval_s": 10, "trend_min": 15,
        })
    data = {
        "now": now, "rate_at": now, "rate_from": now - 6 * DAY,
        "summary": {"total": 250, "problems": 1, "low_rate": 1, "no_data": 1},
        "lines": [{"id": "L1", "name": "線路一"}, {"id": "L2", "name": "線路二"}],
        "quantities": [{"id": "power_kw", "name": "有效功率", "unit": "kW"}],
        "rows": rows,
    }
    out = _run_node(f"""
      const vm = require('node:vm');
      const byId = new Map();
      const mk = (id = '') => ({{
        id, value: '', hidden: false, disabled: false, dataset: {{}}, innerHTML: '', textContent: '', scrollLeft: 0,
        attrs: {{}}, classList: {{toggle() {{}}}},
        setAttribute(k, v) {{ this.attrs[k] = v; }},
        querySelector: () => null, querySelectorAll: () => [], closest: () => null, focus() {{}}, contains: () => false,
      }});
      const view = mk('view');
      const qInput = mk('ho-q'), fSel = mk('ho-filter'), lSel = mk('ho-line'), ySel = mk('ho-qty');
      const tbody = mk('ho-tbody'), info = mk('ho-info'), more = mk('ho-more'), sub = mk('subtitle'), scroll = mk('ho-scroll');
      const xlsxBtn = mk('ho-xlsx'), msg = mk('ho-msg');
      // 表格重畫後按鈕是新的：舊按鈕拿掉時焦點回到 body，和瀏覽器一樣
      const doc = {{activeElement: null, querySelectorAll: () => []}};
      let html = '', btns = [];
      Object.defineProperty(tbody, 'innerHTML', {{get: () => html, set: (h) => {{
        if (btns.includes(doc.activeElement)) doc.activeElement = null;
        html = h;
        btns = [...h.matchAll(/data-ho-open="([^"]+)"/g)].map((m) => ({{dataset: {{hoOpen: m[1]}}, focus() {{ doc.activeElement = this; }}}}));
      }}}});
      tbody.contains = (e) => btns.includes(e);
      tbody.querySelectorAll = () => btns;
      for (const x of [view, qInput, fSel, lSel, ySel, tbody, info, more, sub, scroll, xlsxBtn, msg]) byId.set(x.id, x);

      const DATA = {json.dumps(data, ensure_ascii=False)};
      let apiCalls = 0;
      const ctx = {{
        SITE: {{name: '測試廠', version: '0.23.0', utc_offset_h: 8}},
        PAGES: {{}}, ME: {{user: {{role: 'engineer'}}}},
        allowed: (id) => id !== 'setup',
        api: async () => {{ apiCalls++; return DATA; }},
        nf: (v, d = 0) => v == null ? '—' : Number(v).toLocaleString('en-US', {{minimumFractionDigits: d, maximumFractionDigits: d}}),
        esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${{c.charCodeAt(0)}};`),
        toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
        hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
        md: (t) => {{ const d = new Date((t + 28800) * 1000); return (d.getUTCMonth() + 1) + '/' + d.getUTCDate(); }},
        stamp: (t) => String(t),
        $: (s) => s.startsWith('#') ? byId.get(s.slice(1)) || null : null,
        document: doc,
      }};
      vm.createContext(ctx);
      vm.runInContext({_js("account.js")} + '\\n' + {_js("handover.js")} + '\\nglobalThis.HandoverUI = HandoverUI; globalThis.HIDE = HIDE;', ctx);
      const HO = ctx.HandoverUI;

      // 1. 檢視者隱藏清單含 handover，工程人員不含
      const viewerHides = ctx.HIDE.viewer.includes('handover');
      const engHides = ctx.HIDE.engineer.includes('handover');

      // 2. 首次渲染（250 筆只列前 200 筆；問題點位 #240 排第 1；XSS 已轉義；Excel 包含全部 250 筆）
      (async () => {{
        await ctx.PAGES.handover[1](() => true, true);
        const firstInputRef = byId.get('ho-q');
        const firstRowPid = /data-pid="([^"]+)"/.exec(tbody.innerHTML)?.[1];
        const xssSafe = !tbody.innerHTML.includes('<img src=x') && tbody.innerHTML.includes('&#60;img');
        const moreText = more.textContent;
        const expAll = HO.buildExport(DATA, HO.sortRows(HO.filterRows(DATA.rows)));

        // 3. 模擬使用者正在打字、展開 #240、水平捲動 120px，然後觸發 60 秒自動更新
        qInput.value = '迴路 235';
        qInput.oninput({{target: qInput}});
        HO.state.open.add('c235:power_kw');
        scroll.scrollLeft = 120;
        btns[0].focus();
        const oldBtn = doc.activeElement;
        await ctx.PAGES.handover[1](() => true, false);
        const afterRefresh = {{
          sameInputNode: byId.get('ho-q') === firstInputRef,
          keptTypedText: qInput.value === '迴路 235' && HO.state.q === '迴路 235',
          keptOpen: HO.state.open.has('c235:power_kw') && tbody.innerHTML.includes('ho-detail'),
          keptScroll: scroll.scrollLeft === 120,
          keptFocus: doc.activeElement !== oldBtn && doc.activeElement?.dataset.hoOpen === 'c235:power_kw',
          matchedBeyond200: tbody.innerHTML.includes('c235:power_kw'),
        }};

        // 4. 複合篩選（線路一 + 有換表）抓到第 230 筆（超過 200 列）
        const combo = HO.filterRows(DATA.rows, {{q: '', filter: 'changed', line: 'L1', qty: 'power_kw'}});
        console.log(JSON.stringify({{
          viewerHides, engHides, firstRowPid, xssSafe, moreText,
          expRowCount: expAll.payload.rows.length,
          expFirstName: expAll.payload.rows[1][0],  // #240 排第一，#0（=CMD...）排第二
          expPayload: expAll.payload,
          expFileName: expAll.fileName,
          afterRefresh,
          comboIds: combo.map((r) => r.pid),
        }}));
      }})();
    """)

    assert out["viewerHides"] is True and out["engHides"] is False
    assert out["firstRowPid"] == "c240:power_kw"
    assert out["xssSafe"] is True
    assert "50" in out["moreText"]
    assert out["expRowCount"] == 250
    assert next(r for r in out["expPayload"]["rows"] if r[1] == "T1")[7] == 1234.6        # 和畫面同位數
    assert out["expFileName"] == "測試廠_點交總表_20270115.xlsx"
    assert out["comboIds"] == ["c230:power_kw"]
    assert out["afterRefresh"] == {
        "sameInputNode": True, "keptTypedText": True,
        "keptOpen": True, "keptScroll": True, "keptFocus": True, "matchedBeyond200": True,
    }

    # 驗證含 = 開頭的名稱經 /api/table.xlsx 匯出後已防公式注入
    s, st, _q, _an, _ = make_site(tmp_path, [{"id": "a", "line": "L", "topic": "a", "name": "A", "category": "空調", "points": {"power_kw": {"path": "p"}}}])
    client = TestClient(create_app(s, st, NoLines), headers=H)
    xresp = client.post("/api/table.xlsx", json=out["expPayload"])
    assert xresp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(xresp.content))
    ws = wb["資料"]
    names_col = [r[0] for r in ws.iter_rows(min_row=2, max_col=1, values_only=True)]
    bad_name = next(x for x in names_col if "CMD" in str(x))
    assert not str(bad_name).startswith("="), f"未防護 Excel 公式注入: {bad_name!r}"
