"""熱圖後端計算、API 與前端畫面（任務單 24-3：H1～H4）。"""
import calendar
import json
import time

import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.analysis import Analysis
from meter_ems.names import swap
from meter_ems.quantities import QUANTITIES
from meter_ems.queries import Queries
from meter_ems.server import create_app
from meter_ems.store import B15, Store
from meter_ems.units import choices
from meter_ems.virtual import Virtuals
from tests.test_widgets_layout import WEB, _run_node

DAY = 86400


class NoLines:
    workers = []


def make_site(tmp_path, devices, lines=None, virtuals=None, site=None):
    d = {
        "site": {"name": "熱圖測試", "utc_offset_h": 8, **(site or {})},
        "lines": lines or [{"id": "L", "protocol": "mqtt", "host": "x"}],
        "devices": devices,
    }
    s = config.parse(d)
    st = Store(tmp_path / "heat.db")
    st.register(s.point_ids())
    q = Queries(s, st)
    vids = []
    if virtuals:
        vs = Virtuals(q)
        for v in virtuals:
            vids.append(vs.save(v, "test")["id"])
    return s, st, q, Analysis(q), vids


def put(st, pid, rows, rolled_to=None):
    st.db.executemany(
        "insert or replace into agg15 values(?,?,?,?,?,?,15)",
        [(st.ids[pid], t, a, lo, hi, last) for t, a, lo, hi, last in rows],
    )
    if rolled_to is not None:
        st.db.execute("insert or replace into meta values('rolled_to', ?)", (str(rolled_to),))
    st.db.commit()


def test_heat_quantities_and_virtual_match_hand_calculation(tmp_path):
    """H1：溫度取平均、水量每小時用量、運轉狀態比例，以及單一迴路、合計（含扣減）、虛擬點位。"""
    devs = [
        {"id": "m1", "line": "L", "topic": "m1", "name": "冰機1", "category": "空調", "role": "branch",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}, "temp_c": {"path": "t"}, "run_state": {"path": "r"}}},
        {"id": "m2", "line": "L", "topic": "m2", "name": "冰機2", "category": "空調", "role": "branch",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}, "temp_c": {"path": "t"}}},
        {"id": "sub", "line": "L", "topic": "sub", "name": "子盤", "category": "照明", "role": "branch", "parent": "m1",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}},
        {"id": "w1", "line": "L", "topic": "w1", "name": "冰水流量計", "role": "info",
         "points": {"water_m3": {"path": "w"}}},
    ]
    virts = [
        {"name": "兩台功率和", "kind": "meter", "terms": [{"id": "m1"}, {"id": "m2"}]},
        {"name": "平均溫度", "kind": "value", "quantity": "temp_c",
         "terms": [{"id": "m1", "quantity": "temp_c", "k": 0.5}, {"id": "m2", "quantity": "temp_c", "k": 0.5}]},
    ]
    s, st, q, a, (v_kw, v_t) = make_site(tmp_path, devs, virtuals=virts)
    d = q.day0(time.time()) - DAY
    rolled = d + DAY

    # 寫入一整天（加上前一格給累積量當基準）
    ts_all = [d + i * B15 for i in range(-4, 96)]
    put(st, "m1:power_kw", [(t, 20.0, 20.0, 20.0, 20.0) for t in ts_all], rolled)
    put(st, "m2:power_kw", [(t, 10.0, 10.0, 10.0, 10.0) for t in ts_all], rolled)
    put(st, "sub:power_kw", [(t, 4.0, 4.0, 4.0, 4.0) for t in ts_all], rolled)
    put(st, "m1:energy_kwh", [(t, 100.0 + k * 5.0, 100.0 + k * 5.0, 100.0 + k * 5.0, 100.0 + k * 5.0) for k, t in enumerate(ts_all)], rolled)
    put(st, "m2:energy_kwh", [(t, 200.0 + k * 2.5, 200.0 + k * 2.5, 200.0 + k * 2.5, 200.0 + k * 2.5) for k, t in enumerate(ts_all)], rolled)
    put(st, "sub:energy_kwh", [(t, 50.0 + k * 1.0, 50.0 + k * 1.0, 50.0 + k * 1.0, 50.0 + k * 1.0) for k, t in enumerate(ts_all)], rolled)
    # 溫度：0 點 4 格為 20, 22, 24, 26（平均 23.0）；1 點不寫（留空）；m2 固定 30
    put(st, "m1:temp_c", [(d + i * B15, 20.0 + 2 * i, 20.0, 26.0, 26.0) for i in range(4)] + [(d + i * B15, 25.0, 25.0, 25.0, 25.0) for i in range(8, 96)], rolled)
    put(st, "m2:temp_c", [(t, 30.0, 30.0, 30.0, 30.0) for t in ts_all], rolled)
    # 水量：每 15 分鐘 0.5 m³ → 每小時 2.0 m³
    put(st, "w1:water_m3", [(t, 10.0 + k * 0.5, 10.0 + k * 0.5, 10.0 + k * 0.5, 10.0 + k * 0.5) for k, t in enumerate(ts_all)], rolled)
    # 運轉狀態：0 點 4 格為 1, 1, 0, 0 → 平均 0.5（畫面乘 100 = 50%）
    put(st, "m1:run_state", [(d + i * B15, 1.0 if i < 2 else 0.0, 0.0, 1.0, 0.0) for i in range(4)], rolled)

    w = (d, d + DAY)
    # 溫度取平均不相加，缺值那小時留空
    ht = a.heat("m1", 2, "temp_c", w)["days"][0]["kw"]
    assert ht[0] == pytest.approx(23.0) and ht[1] is None and ht[2] == pytest.approx(25.0)

    # 水量是每小時用量
    hw = a.heat("w1", 2, "water_m3", w)["days"][0]["kw"]
    assert hw[0] == pytest.approx(2.0) and hw[12] == pytest.approx(2.0)

    # 運轉狀態回傳 0~1 比例（前端用 histOf 轉 %）
    hr = a.heat("m1", 2, "run_state", w)["days"][0]["kw"]
    assert hr[0] == pytest.approx(0.5) and hr[1] is None

    # 單一迴路功率、電能
    assert a.heat("m1", 2, "power_kw", w)["days"][0]["kw"][0] == pytest.approx(20.0)
    assert a.heat("m1", 2, "energy_kwh", w)["days"][0]["kw"][0] == pytest.approx(20.0)

    # 合計：cat.空調 = (m1 - sub) + m2 = (20 - 4) + 10 = 26 kW；電能 = (20 - 4) + 10 = 26 kWh
    assert a.heat("cat.空調", 2, "power_kw", w)["days"][0]["kw"][0] == pytest.approx(26.0)
    assert a.heat("cat.空調", 2, "energy_kwh", w)["days"][0]["kw"][0] == pytest.approx(26.0)
    # total = m1 + m2 = 30（sub 在 m1 底下，total 不重複計）
    assert a.heat("total", 2, "power_kw", w)["days"][0]["kw"][0] == pytest.approx(30.0)

    # 虛擬點位：功率相加 30、電能相加 30、溫度平均 (23 + 30) / 2 = 26.5（1 點 m1 缺值，虛擬點位也留空）
    assert a.heat(v_kw, 2, "power_kw", w)["days"][0]["kw"][0] == pytest.approx(30.0)
    assert a.heat(v_kw, 2, "energy_kwh", w)["days"][0]["kw"][0] == pytest.approx(30.0)
    hvt = a.heat(v_t, 2, "temp_c", w)["days"][0]["kw"]
    assert hvt[0] == pytest.approx(26.5) and hvt[1] is None and hvt[2] == pytest.approx(27.5)


def test_heat_missing_slot_missing_circuit_current_hour_and_slow_water(tmp_path):
    """H1：合計缺一迴路、缺一 15 分鐘格、現在這一小時留空；讀取間隔 30 分鐘的水表有值且斷線留空。"""
    lines = [
        {"id": "L", "protocol": "mqtt", "host": "x"},
        {"id": "L30", "protocol": "mqtt", "host": "x", "slow_interval_s": 1800},
    ]
    devs = [
        {"id": "a", "line": "L", "topic": "a", "name": "A", "category": "照明", "points": {"power_kw": {"path": "p"}}},
        {"id": "b", "line": "L", "topic": "b", "name": "B", "category": "照明", "points": {"power_kw": {"path": "p"}}},
        {"id": "w30", "line": "L30", "topic": "w30", "name": "慢速水表", "role": "info", "points": {"water_m3": {"path": "w"}}},
    ]
    s, st, q, a, _ = make_site(tmp_path, devs, lines=lines)
    now = int(time.time())
    today = q.day0(now)
    yday = today - DAY
    cur_h = (now + q.off) // 3600 * 3600 - q.off
    rolled = cur_h

    # a 昨天 0 點缺 00:30（只有 3 格）；1 點完整；2 點完整
    a_rows = [(yday + i * B15, 10.0, 10.0, 10.0, 10.0) for i in range(12) if i != 2]
    # b 昨天 0 點完整；1 點缺整個小時；2 點完整
    b_rows = [(yday + i * B15, 5.0, 5.0, 5.0, 5.0) for i in range(12) if not (4 <= i < 8)]
    # 寫入「現在這一小時」的 4 個 15 分鐘格到 sample（未結束的那一小時仍應留空）
    put(st, "a:power_kw", a_rows, rolled)
    put(st, "b:power_kw", b_rows, rolled)
    st.insert([(st.ids["a:power_kw"], cur_h + k * 60, 99.0) for k in range(0, 60, 15)])
    st.insert([(st.ids["b:power_kw"], cur_h + k * 60, 99.0) for k in range(0, 60, 15)])

    h = a.heat("total", 2)["days"]
    assert h[0]["kw"][0] is None          # 0 點缺一個 15 分鐘
    assert h[0]["kw"][1] is None          # 1 點缺 b 迴路
    assert h[0]["kw"][2] == pytest.approx(15.0)
    cur_idx = (cur_h - today) // 3600
    assert h[1]["kw"][cur_idx] is None    # 現在這一小時一律留空

    # 讀取間隔 30 分鐘的水表：每 30 分鐘 +1.5 m³（每小時 3.0 m³）；03:00~05:59 斷線
    w_rows = []
    v = 100.0
    for half in range(-2, 24):            # 00:00 前一小時到 11:30
        t = yday + half * 1800
        v += 1.5
        if not (6 <= half < 12):          # 03:00 ~ 05:30 斷線
            w_rows.append((t, v, v, v, v))
    put(st, "w30:water_m3", w_rows, rolled)
    hw = a.heat("w30", 2, "water_m3", (yday, yday + DAY))["days"][0]["kw"]
    assert hw[0] == pytest.approx(3.0)
    assert hw[1] == pytest.approx(3.0)
    assert hw[2] == pytest.approx(3.0)
    assert hw[3] is None and hw[4] is None and hw[5] is None
    assert hw[6] is None                  # 06:00 恢復那一小時，前一小時沒讀到 → 留空
    assert hw[7] == pytest.approx(3.0)    # 07:00 恢復正常


def test_heat_api_compat_and_validation(tmp_path):
    """H1 API：沒給新參數時格式不變；非法點位、合計選溫度、超過 366 天、只給 from 都回 400。"""
    devs = [
        {"id": "a", "line": "L", "topic": "a", "name": "A", "category": "照明",
         "points": {"power_kw": {"path": "p"}, "temp_c": {"path": "t"}}},
    ]
    s, st, q, a, _ = make_site(tmp_path, devs)
    d = q.day0(time.time())
    put(st, "a:power_kw", [(d - DAY + i * B15, 8.0, 8.0, 8.0, 8.0) for i in range(96)], d)
    api = TestClient(create_app(s, st, NoLines))

    # 舊呼叫：不給 quantity、from、to
    r = api.get("/api/heat", params={"key": "total", "days": 2})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"days"} and len(body["days"]) == 2
    assert set(body["days"][0]) == {"day", "holiday", "kw"} and body["days"][0]["kw"][0] == pytest.approx(8.0)

    # 合法新參數：from/to 366 天（上限剛好通過）
    ok366 = api.get("/api/heat", params={"key": "a", "quantity": "power_kw", "from": d - 365 * DAY, "to": d + DAY})
    assert ok366.status_code == 200 and len(ok366.json()["days"]) == 366

    # 各種 400 錯誤
    for bad in (
        {"key": "nope"},
        {"key": "a", "quantity": "not_a_quantity"},
        {"key": "a", "quantity": "water_m3"},                # 這個迴路沒有這個點位
        {"key": "total", "quantity": "temp_c"},              # 合計不能選溫度
        {"key": "cat.照明", "quantity": "temp_c"},
        {"key": "a", "from": d - 366 * DAY, "to": d + DAY},  # 367 天 > 366
        {"key": "a", "from": d, "to": d - DAY},              # 開始晚於結束
        {"key": "a", "from": d - DAY, "to": d + 2 * DAY},    # 結束晚於今天
        {"key": "a", "from": d - DAY},                       # 只給 from
        {"key": "a", "to": d},                               # 只給 to
        {"key": "a", "from": "abc", "to": str(d)},           # 非數字
    ):
        res = api.get("/api/heat", params=bad)
        assert res.status_code == 400, (bad, res.status_code, res.text)
        assert res.json()["detail"]


def test_heat_h4_outage_recovery_empty_but_idle_and_daily_unchanged(tmp_path):
    """H4：只有度數的電表斷線 3 小時後恢復那一小時留空，前後正常；idle 和 daily 總量不變。"""
    devs = [
        {"id": "a", "line": "L", "topic": "a", "name": "純度數表", "category": "空調", "role": "branch",
         "points": {"energy_kwh": {"path": "e"}}},
    ]
    s, st, q, a, _ = make_site(tmp_path, devs)
    d = q.day0(time.time()) - DAY
    rolled = d + DAY

    # 每 15 分鐘 1 度（正常每小時 4 kW / 4 kWh）；當天 02:00~04:45（i=8..19）斷線，總增量仍為 96 度
    e, rows = 100.0, []
    for i in range(-8, 96):
        e += 1.0
        t = d + i * B15
        if not (8 <= i < 20):
            rows.append((t, e, e, e, e))
    put(st, "a:energy_kwh", rows, rolled)

    # 熱圖（舊呼叫與明確指定 energy_kwh）：02~05 點都留空，前後都是 4.0
    for got in (a.heat("a", 2)["days"][0]["kw"], a.heat("a", 2, "energy_kwh")["days"][0]["kw"]):
        assert got[:8] == [4.0, 4.0, None, None, None, None, 4.0, 4.0]
        assert got[23] == pytest.approx(4.0)

    # 重要：_kw15、idle、daily 的總量不變（這一天 96 度，包含斷線期間累積在 05:00 讀回來的 12 度）
    kw15 = a._kw15([q.by["a"]], d, d + DAY)["a"]
    assert kw15[d + 20 * B15] == pytest.approx(52.0)         # 13 度 × 4 = 52 kW，_kw15 未改
    daily = a.daily("a", d, d + DAY)
    # 當天 96 - 12 = 84 格 < 87 會被 daily 的完整性過濾掉；改測只斷線 1 小時（92 格 >= 87）確認總量等於 96 度
    e2, rows2 = 500.0, []
    for i in range(-8, 96):
        e2 += 1.0
        t = d + i * B15
        if not (8 <= i < 12):                                # 02:00~02:45 斷線 1 小時
            rows2.append((t, e2, e2, e2, e2))
    put(st, "a:energy_kwh", rows2, rolled)
    q.clear()
    h2 = a.heat("a", 2)["days"][0]["kw"]
    assert h2[:5] == [4.0, 4.0, None, None, 4.0]             # 02 點斷線、03 點恢復皆留空
    assert a.daily("a", d, d + DAY)[d] == pytest.approx(96.0)
    idle = a.idle(1, 8, 18)
    assert idle["rows"][0]["kwh"] == pytest.approx(96.0)


def test_heat_large_energy_group_fast_path_matches_outage_and_event(tmp_path):
    """確認 >5 迴路 × >62 天累積電能的快算路徑正確處理斷線與已登記換表事件，合計等於各顆相加。"""
    devs = [
        {"id": f"c{i}", "line": "L", "topic": f"c{i}", "name": f"C{i}", "category": "空調",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}}
        for i in range(6)
    ]
    s, st, q, a, _ = make_site(tmp_path, devs)
    d1 = q.day0(time.time())
    d0 = d1 - 65 * DAY
    last_day = d1 - DAY
    swap_ts = last_day + 12 * 3600 + B15  # c1 在最後一天 12:15 換表（舊表讀到 9999，新表從 10 起跳）
    for idx in range(6):
        rows = []
        v = 100.0
        for t in range(d0 - B15, d1, B15):
            if idx == 1 and t == swap_ts:
                v = 10.0
            else:
                v += 1.0
            if idx == 0 and last_day + 2 * 3600 <= t < last_day + 5 * 3600:
                continue
            rows.append((t, v, v, v, v))
        put(st, f"c{idx}:energy_kwh", rows, d1)
    # 登記 c1 換表事件（old=換表前最後讀數、new=新表起始讀數 9.0，讓該格增量仍為 1.0 度）
    old_v = st.db.execute("select last from agg15 where p=? and ts=?", (st.ids["c1:energy_kwh"], swap_ts - B15)).fetchone()[0]
    st.db.execute("insert into meter_event(pid, ts, kind, old, new, note, who, made) values(?,?,?,?,?,?,?,?)",
                  ("c1:energy_kwh", swap_ts, "replace", old_v, 9.0, "換新表", "test", int(time.time())))
    st.db.commit()

    r = a.heat("total", 65, "energy_kwh", (d0, d1))["days"]
    assert len(r) == 65
    assert r[0]["kw"][0] == pytest.approx(24.0)
    # 最後一天：00、01 點正常 24；02~05 點因 c0 斷線恢復皆留空；06 點與換表的 12 點皆正常 24
    assert r[-1]["kw"][:7] == [24.0, 24.0, None, None, None, None, 24.0]
    assert r[-1]["kw"][12] == pytest.approx(24.0)
    # 逐格比對合計等於 6 顆各自相加
    parts = [[v for x in a.heat(f"c{i}", 65, "energy_kwh", (d0, d1))["days"] for v in x["kw"]] for i in range(6)]
    got = [v for x in r for v in x["kw"]]
    want = [None if None in z else sum(z) for z in zip(*parts)]
    for x, y in zip(got, want):
        assert (x is None) == (y is None) and (x is None or x == pytest.approx(y, abs=1e-6))


@pytest.mark.parametrize("kind", ["spike", "dip", "reset", "tail_spike"])
def test_heat_large_energy_group_matches_parts_on_glitches(tmp_path, kind):
    """第 1 輪必改 1：6 顆電表 × 65 天遇暴增、暴減、未登記歸零與尾段跨 sample 暴增，合計須等於各顆相加。"""
    devs = [
        {"id": f"c{i}", "line": "L", "topic": f"c{i}", "name": f"C{i}", "category": "空調",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}}
        for i in range(6)
    ]
    s, st, q, a, _ = make_site(tmp_path, devs)
    d1 = q.day0(time.time())
    d0 = d1 - 65 * DAY
    hit_mid = d1 - DAY + 10 * 3600 + 3 * B15          # 最後一天 10:45
    hit_end = d1 - B15                                # agg15 最後一格 23:45
    for idx in range(6):
        v, rows = 10000.0 + idx, []
        for t in range(d0 - B15, d1, B15):
            v += 1.0
            rows.append([t, v])
        if idx == 0:
            if kind == "spike":
                for row in rows:
                    if row[0] == hit_mid:
                        row[1] += 500000.0
            elif kind == "dip":
                for row in rows:
                    if row[0] == hit_mid:
                        row[1] = 3.0
            elif kind == "reset":
                drop = None
                for row in rows:
                    if row[0] >= d1 - DAY + 10 * 3600 + 2 * B15:
                        drop = row[1] - 1.0 if drop is None else drop
                        row[1] -= drop
            elif kind == "tail_spike":
                for row in rows:
                    if row[0] == hit_end:
                        row[1] += 500000.0
        put(st, f"c{idx}:energy_kwh", [(t, x, x, x, x) for t, x in rows], d1)
        if kind == "tail_spike":
            # 下一筆正常讀值落在未彙總的 sample 尾段
            st.insert([(st.ids[f"c{idx}:energy_kwh"], d1 + 60, v + 1.0)])
    got = [v for x in a.heat("total", 65, "energy_kwh", (d0, d1))["days"] for v in x["kw"]]
    parts = [[v for x in a.heat(f"c{i}", 65, "energy_kwh", (d0, d1))["days"] for v in x["kw"]] for i in range(6)]
    want = [None if None in z else sum(z) for z in zip(*parts)]
    for x, y in zip(got, want):
        assert (x is None) == (y is None) and (x is None or x == pytest.approx(y, abs=1e-6))


def test_heat_unrolled_tail_and_cache(tmp_path):
    """未彙總尾段（sample）能與 agg15 接起來，且相同條件會命中 60 秒快取、clear 後重算。"""
    devs = [
        {"id": "a", "line": "L", "topic": "a", "name": "A", "category": "照明",
         "points": {"power_kw": {"path": "p"}}},
    ]
    s, st, q, a, _ = make_site(tmp_path, devs)
    d = q.day0(time.time()) - DAY
    # 00:00、00:15 在 agg15（值 10）；00:30、00:45 在未彙總的 sample（值 20）→ 0 點平均 15.0
    put(st, "a:power_kw", [(d, 10.0, 10.0, 10.0, 10.0), (d + B15, 10.0, 10.0, 10.0, 10.0)], d + 2 * B15)
    st.insert([(st.ids["a:power_kw"], d + 2 * B15 + 60, 20.0), (st.ids["a:power_kw"], d + 3 * B15 + 60, 20.0)])

    r1 = a.heat("a", 2, "power_kw", (d, d + DAY))
    assert r1["days"][0]["kw"][0] == pytest.approx(15.0)
    # 改資料庫但未 clear()：應命中快取回傳舊物件
    st.insert([(st.ids["a:power_kw"], d + 3 * B15 + 120, 100.0)])
    r2 = a.heat("a", 2, "power_kw", (d, d + DAY))
    assert r2 is r1
    # clear() 後重算反映新資料
    q.clear()
    r3 = a.heat("a", 2, "power_kw", (d, d + DAY))
    assert r3["days"][0]["kw"][0] == pytest.approx(25.0)


# ---------------------------------------------------------------- 前端熱圖（H1～H3）
def _heat_vm(body: str, now_ts: int | None = None) -> dict:
    """在真實 Node VM 跑 theme.js + zoom.js + plot.js + widgets.js。"""
    q_meta = {
        k: {
            "name": v.name, "unit": v.unit, "group": v.group, "digits": v.digits,
            "counter": v.counter, "use": v.use, "states": v.states, "dim": v.dim,
            "units": [] if v.states else choices(v.dim),
        }
        for k, v in QUANTITIES.items()
    }
    site = {
        "name": "測試廠", "utc_offset_h": 8, "categories": ["空調", "照明"],
        "places": ["loc.1F"], "equips": [], "boards": {}, "quantities": q_meta,
        "circuits": [
            {"id": "m1", "name": "冰機1", "role": "branch", "category": "空調",
             "quantities": ["power_kw", "energy_kwh", "temp_c", "run_state"]},
            {"id": "kwh_only", "name": "純度數表", "role": "branch", "category": "照明",
             "quantities": ["energy_kwh"]},
            {"id": "w1", "name": "水表1", "role": "info", "category": "",
             "quantities": ["water_m3"]},
        ],
    }
    js = lambda name: json.dumps((WEB / name).read_text(encoding="utf-8"))
    now_s = now_ts or calendar.timegm((2026, 12, 30, 14, 30, 0)) - 8 * 3600
    return _run_node(f"""
const vm = require('node:vm');
const SITE = {json.dumps(site, ensure_ascii=False)};
const NOW = {now_s};
const ctx = {{
  SITE, DAY: 86400, addEventListener() {{}}, removeEventListener() {{}},
  document: {{documentElement: {{dataset: {{}}}}, addEventListener() {{}}, querySelectorAll: () => []}},
  localStorage: {{getItem: () => null, setItem() {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  nf: (v, d = 0) => v == null ? '—' : Number(v).toFixed(d),
  esc: (s) => String(s).replace(/[&<>"']/g, (c) => `&#${{c.charCodeAt(0)}};`),
  local: (t) => new Date((t + 28800) * 1000),
  toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
  md: (t) => {{ const d = new Date((t + 28800) * 1000); return `${{d.getUTCMonth() + 1}}/${{d.getUTCDate()}}`; }},
  kwh: String,
  isGroup: (id) => id === 'total' || /^(cat|loc|eq)\\./.test(id) || !!SITE.boards?.[id],
  groupName: (id) => id === 'total' ? '總用電' : id.slice(id.indexOf('.') + 1),
  circuitOf: (id) => SITE.circuits.find((c) => c.id === id),
  ownName: () => '',
  qOf: (k) => k.slice(k.lastIndexOf(':') + 1),
  numbered: (x) => x || [],
  full: (v) => Math.round(v * 100) + '%',
  nowS: () => NOW,
  api: async () => ({{}}),
}};
vm.createContext(ctx);
for (const [src, name] of [[{js("theme.js")}, 'Theme'], [{js("zoom.js")}, 'Zoom'], [{js("plot.js")}, 'Plot'], [{js("widgets.js")}, 'Widgets']]) {{
  vm.runInContext(src + `\\nglobalThis.${{name}} = ${{name}};`, ctx);
}}
const W = ctx.Widgets, Zoom = ctx.Zoom, D0 = Math.floor((NOW + 28800) / 86400) * 86400 - 28800;
(async () => {{
{body}
}})().then((res) => console.log(JSON.stringify(res))).catch((e) => {{ console.error(e); process.exit(1); }});
""")


def test_heat_ui_color_scale_and_units():
    """H1 前端：全部同值（含浮點尾數誤差）、微小真變化、有負值、溫度非 0 起點、運轉狀態 0~100%、小負載 2 位小數與標題。"""
    out = _heat_vm("""
const run = async (opts, kwRow) => {
  const o = {...W.TYPES.heat.opts, ...opts};
  const m = await W.TYPES.heat.data(o, async () => ({days: [{day: D0 - 86400, holiday: false, kw: kwRow}]}), {page: null, w: 600, h: 400});
  const opt = m.blocks[0].option;
  const tip1 = opt.series[0].data[1] ? opt.tooltip.formatter({value: opt.series[0].data[1], marker: ''}) : '';
  return {vm: opt.visualMap, tip1, head: m.table.head.slice(0, 4), row0: m.table.rows[0].slice(0, 4), data0: opt.series[0].data[0]};
};
const row = (a, b) => [a, b, ...Array(22).fill(null)];
return {
  sameTemp: await run({point: 'm1:temp_c'}, row(25, 25)),
  noisyTemp: await run({point: 'm1:temp_c'}, row(23.1, 23.1 + 7e-15)),
  tinyTemp: await run({point: 'm1:temp_c'}, row(0.001, 0.002)),
  smallTemp: await run({point: 'm1:temp_c'}, row(2.5, 5.5)),
  sameZero: await run({point: 'm1:power_kw'}, row(0, 0)),
  smallLoad: await run({key: 'm1'}, [0.35, 0.04, ...Array(22).fill(0.1)]),
  negPower: await run({point: 'm1:power_kw'}, row(-5, 10)),
  tempRange: await run({point: 'm1:temp_c'}, row(22.5, 27.5)),
  state: await run({point: 'm1:run_state'}, row(0.25, 0.75)),
  water: await run({point: 'w1:water_m3'}, row(1.2, 3.4)),
  titles: {
    listName: W.TYPES.heat.name,
    oldPower: W.title({type: 'heat', title: '', opts: {key: 'total', days: 14}}),
    energy: W.title({type: 'heat', title: '', opts: {point: 'm1:energy_kwh', days: 14}}),
    temp: W.title({type: 'heat', title: '', opts: {point: 'm1:temp_c', days: 14}}),
    custom: W.title({type: 'heat', title: '我的溫度', opts: {point: 'm1:temp_c', days: 14}}),
  },
};
""")
    # 全部同值（含小數第 15 位浮點誤差）：畫得出來且整張同色（min 與 max 撐開），色條兩端都是真實數值
    assert out["sameTemp"]["vm"]["min"] < out["sameTemp"]["vm"]["max"]
    assert out["sameTemp"]["vm"]["text"] == ["25.0 °C", "25.0"]
    assert out["noisyTemp"]["vm"]["max"] - out["noisyTemp"]["vm"]["min"] > 1e-6
    assert out["noisyTemp"]["vm"]["text"] == ["23.1 °C", "23.1"]
    # 很小但真的有變化（0.001～0.002）：不能被誤判成同值
    assert out["tinyTemp"]["vm"]["min"] == 0.001 and out["tinyTemp"]["vm"]["max"] == 0.002
    # 小負載功率／累積用量（最大值 < 10）：至少 2 位小數；溫度等其他點位維持原本位數（1 位）
    assert out["sameZero"]["vm"]["min"] < out["sameZero"]["vm"]["max"]
    assert out["sameZero"]["vm"]["text"] == ["0.00 kW", "0.00"]
    assert out["smallLoad"]["vm"]["text"][0] == "0.35 kW" and "0.04 kW" in out["smallLoad"]["tip1"]
    assert out["smallTemp"]["vm"]["text"] == ["5.5 °C", "2.5"]
    # 有負值功率：從最小值開始
    assert out["negPower"]["vm"]["min"] == -5 and out["negPower"]["vm"]["max"] == 10
    assert out["negPower"]["vm"]["text"] == ["10.0 kW", "-5.0"]
    # 溫度：最小到最大，不是從 0 開始
    assert out["tempRange"]["vm"]["min"] == 22.5 and out["tempRange"]["vm"]["max"] == 27.5
    assert out["tempRange"]["vm"]["text"] == ["27.5 °C", "22.5"]
    # 運轉狀態：固定 0~100%，數值已乘 100
    assert out["state"]["vm"]["min"] == 0 and out["state"]["vm"]["max"] == 100
    assert out["state"]["vm"]["text"] == ["100 %", "0"]
    assert out["state"]["data0"][2] == 25 and out["state"]["head"][2] == "0 點（%）"
    # 水量（累積用量且最大值 3.4 < 10）：0 到最大、2 位小數、單位 m³
    assert out["water"]["vm"]["min"] == 0 and out["water"]["vm"]["max"] == 3.4
    assert out["water"]["vm"]["text"][0] == "3.40 m³" and out["water"]["head"][2] == "0 點（m³）"
    # 名稱與標題
    assert out["titles"] == {"listName": "熱圖", "oldPower": "用電熱圖", "energy": "用電熱圖", "temp": "熱圖", "custom": "我的溫度"}


def test_heat_ui_period_legacy_and_rename():
    """H2 前端：整頁時間、不跟著、自訂日期、日期錯誤、晚開始提醒；舊設定不變總用電、純度數迴路、空間改名。"""
    out = _heat_vm("""
const calls = [];
const mkG = (days) => async (u) => { calls.push(u); return {days}; };
const dayRow = (day, v = 5) => ({day, holiday: false, kw: [v, ...Array(23).fill(null)]});

// 1. 舊設定 {key: 'cat.空調', days: 30} 合併預設值後不能變總用電
const oldCat = {type: 'heat', title: '', opts: {key: 'cat.空調', days: 30}};
await W.TYPES.heat.data({...W.TYPES.heat.opts, ...oldCat.opts}, mkG([dayRow(D0 - 86400)]), {page: null, w: 600, h: 400});
const oldCatUrl = calls.pop();

// 2. 舊設定指向只有度數的迴路 → 自動查 energy_kwh
const oldKwh = {type: 'heat', title: '', opts: {key: 'kwh_only', days: 14}};
await W.TYPES.heat.data({...W.TYPES.heat.opts, ...oldKwh.opts}, mkG([dayRow(D0 - 86400)]), {page: null, w: 600, h: 400});
const oldKwhUrl = calls.pop();

// 3. 跟著整頁時間（month 的 end 是下個月 1 號，送出的 to 不能超過今天+1天），且資料晚開始要提示
const pg = Zoom.pageRange('month', NOW, 28800);
const cfgFollow = {type: 'heat', title: '', opts: {days: 14}};
const mPage = await W.TYPES.heat.data({...W.TYPES.heat.opts, ...cfgFollow.opts}, mkG([dayRow(pg.from + 5 * 86400)]), {page: pg, w: 600, h: 400});
const pageUrl = calls.pop();

// 4. 勾了 own_time：不跟著整頁時間，用自己的期間
const cfgOwn = {type: 'heat', title: '', opts: {days: 30, own_time: true}};
const ownFollows = W.follows(cfgOwn);
const ownTimeText = W.timeText(cfgOwn, pg);

// 5. 自訂日期（含結束那天）與標題旁期間（不能寫「最近 custom 天」）
const cfgCustom = {type: 'heat', title: '', opts: {point: 'm1:temp_c', days: 'custom', from: '2026-12-01', to: '2026-12-10'}};
await W.TYPES.heat.data({...W.TYPES.heat.opts, ...cfgCustom.opts}, mkG([dayRow(Zoom.dayOf('2026-12-01'))]), {page: null, w: 600, h: 400});
const customUrl = calls.pop();
const customSpan = W.spanText(cfgCustom);

// 6. 日期錯誤：寫在部件裡，不送出查詢
const badCalls = [];
const mBad = await W.TYPES.heat.data({...W.TYPES.heat.opts, days: 'custom', from: '2026-12-20', to: '2026-12-10'}, async (u) => { badCalls.push(u); return {days: []}; }, {page: null, w: 600, h: 400});

return {
  oldCatUrl, oldKwhUrl, pageUrl,
  pageTo: +new URL('http://x/' + pageUrl).searchParams.get('to'),
  todayEnd: D0 + 86400,
  pageTimeText: W.timeText(cfgFollow, pg),
  pageGapText: mPage.blocks.find((b) => b.type === 'text')?.text || '',
  ownFollows, ownTimeText, customUrl, customSpan,
  customTo: +new URL('http://x/' + customUrl).searchParams.get('to'),
  expectedCustomTo: Zoom.dayOf('2026-12-10') + 86400,
  badText: mBad.blocks[0].text, badCalls: badCalls.length,
};
""")
    assert "key=cat.%E7%A9%BA%E8%AA%BF&quantity=power_kw&days=30" in out["oldCatUrl"]
    assert "key=kwh_only&quantity=energy_kwh&days=14" in out["oldKwhUrl"]
    assert out["pageTo"] == out["todayEnd"]
    assert out["pageTimeText"] == "12/1–12/30"
    assert "這段期間的資料從" in out["pageGapText"] and "才開始" in out["pageGapText"]
    assert out["ownFollows"] is False and out["ownTimeText"] == "最近 30 天"
    assert out["customTo"] == out["expectedCustomTo"]
    assert "custom" not in out["customSpan"] and "12/1" in out["customSpan"] and "12/10" in out["customSpan"]
    assert "之前" in out["badText"] and out["badCalls"] == 0

    # 空間改名後，舊格式 key 與新格式 point 都會跟著換
    assert swap({"key": "loc.1F", "days": 30}, "loc.1F", "loc.一樓") == {"key": "loc.一樓", "days": 30}
    assert swap({"point": "loc.1F:power_kw", "days": 30}, "loc.1F", "loc.一樓") == {"point": "loc.一樓:power_kw", "days": 30}


def test_heat_ui_orientation_flip_tooltip_and_table():
    """H3 前端：62 天和 63 天排法不同（超過 62 天轉橫向、0 點在上、無格線）；提示相同；表格皆一天一列。"""
    out = _heat_vm("""
const base = D0 - 70 * 86400;
const build = (n) => Array.from({length: n}, (_, i) => ({
  day: base + i * 86400,
  holiday: i === 5,
  kw: Array.from({length: 24}, (_, h) => i === 5 && h === 9 ? 24.6 : 20.0),
}));
const go = async (n) => {
  const m = await W.TYPES.heat.data({...W.TYPES.heat.opts, point: 'm1:temp_c', days: 14}, async () => ({days: build(n)}), {page: null, w: 600, h: 400});
  const opt = m.blocks[0].option;
  const hit = opt.series[0].data.find((x) => x[2] === 24.6);
  return {
    xLen: opt.xAxis.data.length, x0: opt.xAxis.data[0],
    yLen: opt.yAxis.data.length, y0: opt.yAxis.data[0], yInv: opt.yAxis.inverse,
    border: opt.series[0].itemStyle.borderWidth,
    hit, tip: opt.tooltip.formatter({value: hit, marker: '●'}),
    tableRows: m.table.rows.length, tableCols: m.table.head.length,
  };
};
return {d62: await go(62), d63: await go(63)};
""")
    d62, d63 = out["d62"], out["d63"]
    # 62 天：橫 24 小時、直 62 天、有格線
    assert d62["xLen"] == 24 and d62["x0"] == "0 點" and d62["yLen"] == 62 and d62["yInv"] is True and d62["border"] == 1
    assert d62["hit"] == [9, 5, 24.6]
    # 63 天：橫 63 天、直 24 小時（0 點在最上面）、無格線
    assert d63["xLen"] == 63 and d63["yLen"] == 24 and d63["y0"] == "0 點" and d63["yInv"] is True and d63["border"] == 0
    assert d63["hit"] == [5, 9, 24.6]
    # 兩種排法同一格的提示完全相同，含日期、星期、假、幾點、數值與單位
    assert d62["tip"] == d63["tip"]
    assert "星期" in d62["tip"] and " 假" in d62["tip"] and "9 點" in d62["tip"] and "24.6 °C" in d62["tip"]
    # 表格維持一天一列
    assert d62["tableRows"] == 62 and d62["tableCols"] == 26
    assert d63["tableRows"] == 63 and d63["tableCols"] == 26


