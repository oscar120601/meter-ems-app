"""任務單 H（綜合圖小部件、線型、間隔與取值）第 7 節必測項目。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.boards import Board, Widget
from meter_ems.queries import MAX_CELLS, Queries
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import B15, Store
from meter_ems.virtual import Virtuals

WEB = Path(__file__).resolve().parent.parent / "meter_ems" / "web"
NOW = 1_800_000_000 // 3600 * 3600
DAY = 86400


def _node_bin() -> str | None:
    if p := shutil.which("node"):
        return p
    cand = Path.home() / ".local" / "share" / "oscar-finance-dev" / "node" / "bin" / "node"
    if cand.is_file():
        return str(cand)
    # 檢查環境腳本裡的路徑
    env_dir = Path.home() / ".local" / "share" / "oscar-finance-dev"
    for p in env_dir.glob("**/bin/node"):
        if p.is_file():
            return str(p)
    return None


def _run_node(script: str) -> dict:
    node = _node_bin()
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run([node, "-"], input=script, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout)


def _site(raw_days=90, trend_min=15, fast=60, slow=300):
    pts_a = {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}
    pts_t = {"temp_c": {"path": "t"}, "humidity_pct": {"path": "h"}}
    return config.parse({
        "site": {"name": "綜合圖測試", "raw_days": raw_days, "trend_min": trend_min},
        "lines": [{"id": "L", "protocol": "mqtt", "host": "h", "interval_s": fast, "slow_interval_s": slow}],
        "devices": [
            {"id": "a", "line": "L", "name": "空調", "category": "空調", "topic": "a", "points": pts_a},
            {"id": "b", "line": "L", "name": "照明", "category": "照明", "topic": "b", "points": pts_a},
            {"id": "env", "line": "L", "name": "室外", "category": "環境", "topic": "env", "points": pts_t},
        ],
    })


def _open(path, raw_days=90, trend_min=15):
    st = Store(path, raw_days, trend_min)
    st.register(["a:power_kw", "a:energy_kwh", "b:power_kw", "b:energy_kwh", "env:temp_c", "env:humidity_pct"])
    st.born -= 2 * DAY
    return st


def _settle(st, now):
    for _ in range(50):
        st.maintain(now)
        if st.grain == 900 or st._meta("trend_fill") == -1:
            return
    raise AssertionError("trend fill did not finish")


# ==================================================================== 1. plot.js 軸分配、範圍、提醒與間隔
def test_plot_axis_assignment_range_and_warnings():
    """Plot 純函式：1/2/3 種單位、只填一邊、最小值不小於最大值、負溫度、全缺資料、提醒與間隔。"""
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    out = _run_node(f"""
const vm = require('node:vm');
const ctx = {{}};
vm.createContext(ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
const P = ctx.Plot;

// 1. 單位分配：1、2、3 種單位（kW 與 kWh 同邊，第三種放副軸，手動指定優先）
const oneUnit = P.sides([{{unit: 'kW'}}, {{unit: 'kW'}}]);
const twoUnits = P.sides([{{unit: 'kW'}}, {{unit: '°C'}}]);
const threeKwKwhC = P.sides([{{unit: 'kW'}}, {{unit: 'kWh'}}, {{unit: '°C'}}]);
const threeDistinct = P.sides([{{unit: 'kW'}}, {{unit: '°C'}}, {{unit: 'LPM'}}]);
const threeManual = P.sides([{{unit: 'kW', side: 'R'}}, {{unit: 'kWh'}}, {{unit: '°C'}}]);
const tempFirst = P.sides([{{unit: '°C'}}, {{unit: 'kW'}}, {{unit: 'kWh'}}]);

// 2. 範圍計算：一般、柱狀含 0、純溫度（含負溫）不強迫 0、溫度混柱狀要含 0
const rBar = P.axisRange([{{unit: 'kWh', style: 'bar', values: [40, 50, 60]}}]);
const rTempPos = P.axisRange([{{unit: '°C', style: 'area', values: [22, 24, 26]}}]);
const rTempNeg = P.axisRange([{{unit: '°C', style: 'area', values: [-20, -15, -10]}}]);
const rTempNegConst = P.axisRange([{{unit: '°C', style: 'line', values: [-15, -15]}}]);
const rTempBar = P.axisRange([{{unit: '°C', style: 'bar', values: [22, 26]}}]);
const rAreaNonTemp = P.axisRange([{{unit: '%', style: 'area', values: [60, 75, 80]}}]);

// 3. 只填一邊（含填到資料另一頭）
const rOnlyLo = P.axisRange([{{unit: '°C', style: 'area', values: [20, 28]}}], {{lo: 15}});
const rOnlyHi = P.axisRange([{{unit: '°C', style: 'area', values: [20, 28]}}], {{hi: 40}});
const rOnlyLoAbove = P.axisRange([{{unit: '°C', style: 'area', values: [20, 28]}}], {{lo: 50}});
const rOnlyHiBelow = P.axisRange([{{unit: '°C', style: 'area', values: [20, 28]}}], {{hi: 10}});

// 4. 最小值 >= 最大值：axErr 回錯，axisRange 退回自動
const errGt = P.axErr({{lo: 35, hi: 15}});
const errEq = P.axErr({{lo: 20, hi: 20}});
const errOk = P.axErr({{lo: 15, hi: 35}});
const rInvalid = P.axisRange([{{unit: '°C', style: 'area', values: [20, 28]}}], {{lo: 35, hi: 15}});

// 5. 全部缺資料
const rEmpty = P.axisRange([{{unit: 'kW', style: 'line', values: [null, null]}}]);
const rEmptyManual = P.axisRange([{{unit: '°C', style: 'area', values: []}}], {{lo: 15, hi: 35}});
const rNone = P.axisRange([]);

// 6. 提醒：超出範圍、柱狀不含 0、同軸 10 倍差
const rClip = P.axisRange([{{unit: 'kW', style: 'bar', values: [20, 120]}}], {{lo: 30, hi: 100}});
const wClip = P.warnings('L', [{{unit: 'kW', style: 'bar', values: [20, 120]}}], rClip);
const flatRows = [{{unit: 'kW', style: 'line', values: [200, 300]}}, {{unit: '°C', style: 'area', values: [22, 25]}}];
const wFlat = P.warnings('L', flatRows, P.axisRange(flatRows));
const okScaleRows = [{{unit: 'kW', style: 'line', values: [100, 120]}}, {{unit: 'kWh', style: 'bar', values: [40, 50]}}];
const wOkScale = P.warnings('L', okScaleRows, P.axisRange(okScaleRows));

// 7. 間隔檢查：剛好 1500 格 vs 超過 1500 格 vs 期間太短
const ivExact = P.ivBad(1500 * 60, 60);
const ivOver = P.ivBad(1501 * 60, 60);
const iv24h1m = P.ivBad(86400, 60);
const iv7d5m = P.ivBad(7 * 86400, 300);
const iv7d10m = P.ivBad(7 * 86400, 600);
const ivShort = P.ivBad(86400, 86400);
const whyLong = P.ivWhy('long', 60, 900);
const whySlow = P.ivWhy('slow', 60, 300);
const whyOld = P.ivWhy('old', 60, 900);
const whyDemand = P.ivWhy('demand', 300, 900);

console.log(JSON.stringify({{
  oneUnit, twoUnits, threeKwKwhC, threeDistinct, threeManual, tempFirst,
  rBar, rTempPos, rTempNeg, rTempNegConst, rTempBar, rAreaNonTemp,
  rOnlyLo, rOnlyHi, rOnlyLoAbove, rOnlyHiBelow,
  errGt, errEq, errOk, rInvalid,
  rEmpty, rEmptyManual, rNone,
  rClip, wClip, wFlat, wOkScale,
  ivExact, ivOver, iv24h1m, iv7d5m, iv7d10m, ivShort,
  whyLong, whySlow, whyOld, whyDemand,
}}));
""")
    assert out["oneUnit"] == ["L", "L"]
    assert out["twoUnits"] == ["L", "R"]
    assert out["threeKwKwhC"] == ["L", "L", "R"]
    assert out["threeDistinct"] == ["L", "R", "R"]
    assert out["threeManual"] == ["R", "R", "L"]
    assert out["tempFirst"] == ["L", "R", "R"]

    assert out["rBar"]["min"] == 0 and out["rBar"]["max"] >= 60 and not out["rBar"]["out"]
    assert out["rTempPos"]["min"] > 0 and out["rTempPos"]["min"] <= 22 and out["rTempPos"]["max"] >= 26
    assert out["rTempNeg"]["min"] <= -20 and out["rTempNeg"]["max"] <= -10 and out["rTempNeg"]["max"] < 0
    assert out["rTempNegConst"]["min"] < -15 < out["rTempNegConst"]["max"] < 0
    assert out["rTempBar"]["min"] == 0
    assert out["rAreaNonTemp"]["min"] == 0

    assert out["rOnlyLo"]["min"] == 15 and out["rOnlyLo"]["max"] >= 28 and not out["rOnlyLo"]["out"]
    assert out["rOnlyHi"]["max"] == 40 and out["rOnlyHi"]["min"] <= 20 and not out["rOnlyHi"]["out"]
    assert out["rOnlyLoAbove"]["min"] == 50 and out["rOnlyLoAbove"]["max"] > 50 and out["rOnlyLoAbove"]["out"]
    assert out["rOnlyHiBelow"]["max"] == 10 and out["rOnlyHiBelow"]["min"] < 10 and out["rOnlyHiBelow"]["out"]

    assert "最小值" in out["errGt"] and "最小值" in out["errEq"] and out["errOk"] == ""
    assert out["rInvalid"]["min"] < out["rInvalid"]["max"] and not out["rInvalid"]["out"]

    assert out["rEmpty"]["min"] < out["rEmpty"]["max"] and not out["rEmpty"]["out"]
    assert out["rEmptyManual"]["min"] == 15 and out["rEmptyManual"]["max"] == 35 and not out["rEmptyManual"]["out"]
    assert out["rNone"] is None

    assert out["rClip"]["out"] is True
    assert {w["kind"] for w in out["wClip"]} == {"out", "zero"}
    assert len(out["wFlat"]) == 1 and out["wFlat"][0]["kind"] == "flat" and out["wFlat"][0]["unit"] == "°C"
    assert out["wOkScale"] == []

    assert out["ivExact"] == ""
    assert out["ivOver"] == "期間太長"
    assert out["iv24h1m"] == ""
    assert out["iv7d5m"] == "期間太長"
    assert out["iv7d10m"] == ""
    assert out["ivShort"] == "期間太短"
    assert "期間太長" in out["whyLong"] and "每 15 分鐘" in out["whyLong"]
    assert "設備" in out["whySlow"] and "每 5 分鐘" in out["whySlow"]
    assert "沒有" in out["whyOld"]
    assert "15 分鐘" in out["whyDemand"]


# ==================================================================== 2. 間隔規則（後端 Queries.series）
def test_interval_cell_limit_slow_old_and_half_raw(tmp_path, monkeypatch):
    """間隔：剛好 1500 格與超過、比讀取間隔細、超過 90 天、一半有每分鐘一半沒有、24h 1 分鐘與空 keys。"""
    st = _open(tmp_path / "iv.db", raw_days=90, trend_min=15)
    # 寫入 92 天前的資料（超過 90 天，只剩 agg15）與最近 2 天（含原始每分鐘值）
    old_t0 = NOW - 92 * DAY
    mid = NOW - 2 * DAY
    for pid, base in (("a:power_kw", 10.0), ("b:power_kw", 20.0)):
        st.insert([(st.ids[pid], t, base + (t // 60) % 7) for t in range(old_t0, old_t0 + 4 * 3600, 60)])
        st.insert([(st.ids[pid], t, base + (t // 60) % 13) for t in range(mid, NOW, 60)])
    # 也寫 90 天邊界前 2 小時（過期）+ 後 2 小時（保留），模擬「一半有每分鐘資料一半沒有」
    edge = NOW - 90 * DAY
    for pid in ("a:power_kw", "b:power_kw"):
        st.insert([(st.ids[pid], t, 50.0 + (t // 60) % 5) for t in range(edge - 2 * 3600, edge + 2 * 3600, 60)])
    _settle(st, NOW + 10)
    # 確認 edge 之前真的沒原始值、edge 之後真的有原始值
    assert st.db.execute("select count(*) from sample where ts>=? and ts<?", (edge - 2 * 3600, edge)).fetchone()[0] == 0
    assert st.db.execute("select count(*) from sample where ts>=? and ts<?", (edge, edge + 2 * 3600)).fetchone()[0] > 0

    site = _site(raw_days=90, trend_min=15, fast=60, slow=300)
    q = Queries(site, st)
    monkeypatch.setattr(time, "time", lambda: NOW + 10)

    # 1. 剛好 1,500 格 vs 超過 1,500 格（用 60 秒與 300 秒測）
    r_exact = q.series(["a:power_kw"], NOW - MAX_CELLS * 60, NOW, want=60)
    assert r_exact["bucket"] == 60 and r_exact["why"] == ""
    r_over = q.series(["a:power_kw"], NOW - (MAX_CELLS + 1) * 60, NOW, want=60)
    assert r_over["bucket"] > 60 and r_over["why"] == "long"

    # 驗收條件 6：24 小時選 1 分鐘真的得到每分鐘一筆（1440 筆）
    r_24h = q.series(["a:power_kw"], NOW - DAY, NOW, want=60)
    assert r_24h["bucket"] == 60 and r_24h["why"] == ""
    assert len(r_24h["series"][0]["points"]) == 1440

    # 7 天選 5 分鐘超過 1500 格 -> long；選 10 分鐘 (1008 格) -> 600
    assert q.series(["a:power_kw"], NOW - 7 * DAY, NOW, want=300)["why"] == "long"
    r_7d10 = q.series(["a:power_kw"], NOW - 7 * DAY, NOW, want=600)
    assert r_7d10["bucket"] == 600 and r_7d10["why"] == ""

    # 2. 比讀取間隔細：慢點位 env:temp_c (slow=300s) 選 60s -> slow, 300；合計 total (fast=60s) 需 2 倍 (120s) 選 60s -> slow, 120
    r_slow_single = q.series(["env:temp_c"], NOW - 3600, NOW, want=60)
    assert r_slow_single["bucket"] == 300 and r_slow_single["why"] == "slow"
    r_slow_group = q.series(["total:power_kw"], NOW - 3600, NOW, want=60)
    assert r_slow_group["bucket"] == 120 and r_slow_group["why"] == "slow"

    # 3. 超過 90 天：選 60s -> old, 900
    r_old = q.series(["a:power_kw"], old_t0, old_t0 + 4 * 3600, want=60)
    assert r_old["bucket"] == B15 and r_old["why"] == "old"
    assert len(r_old["series"][0]["points"]) == 16

    # 4. 一半有每分鐘資料一半沒有（橫跨 90 天過期邊界）：選 60s -> old, 900，整段 4 小時 16 格完整無缺
    r_half = q.series(["a:power_kw"], edge - 2 * 3600, edge + 2 * 3600, want=60)
    assert r_half["bucket"] == B15 and r_half["why"] == "old"
    assert len(r_half["series"][0]["points"]) == 16

    # 5. 空 keys 且 want > 0 不拋 ValueError
    assert q.series([], NOW - 3600, NOW, want=60)["series"] == []

    st.close()


# ==================================================================== 3. 取值（單一迴路、多迴路合計、虛擬電表 × 5/15/60 分鐘）
@pytest.mark.parametrize("bucket", [300, 900, 3600])
def test_aggregations_single_group_and_virtual(tmp_path, monkeypatch, bucket):
    """單一迴路、多迴路合計、虛擬電表，在 5、15、60 分鐘下的 avg / max / min 數值精確核對。"""
    st = _open(tmp_path / f"agg_{bucket}.db", raw_days=90, trend_min=15)
    # 讀週期 30 秒，合計與虛擬電表最細對齊到 60 秒（30*2），在 5 分鐘下也能區分 max 與 avg
    site = _site(raw_days=90, trend_min=15, fast=30, slow=300)
    q = Queries(site, st)
    vs = Virtuals(q)
    vs.save({"name": "淨用電", "kind": "meter", "terms": [{"id": "a", "k": 2}, {"id": "b", "k": 1}]}, "測試")
    vid = next(i for i, c in q.by.items() if c.role == "virtual")

    t0, t1 = NOW - 2 * 3600, NOW
    # 故意設計 a 和 b 在不同分鐘各自尖峰：各自最大值不在同一刻，總和最大 != 最大值相加
    fa = lambda m: 100.0 if m % 15 == 2 else (10.0 if m % 15 == 10 else 30.0 + (m % 5) * 4)
    fb = lambda m: 80.0 if m % 15 == 7 else (5.0 if m % 15 == 10 else 20.0 + (m % 3) * 5)
    rows = []
    for t in range(t0, t1, 60):
        m = (t - t0) // 60
        rows.append((st.ids["a:power_kw"], t, fa(m)))
        rows.append((st.ids["b:power_kw"], t, fb(m)))
        rows.append((st.ids["env:temp_c"], t, 25.0))
    st.insert(rows)
    _settle(st, NOW + 10)
    monkeypatch.setattr(time, "time", lambda: NOW + 10)

    # 1. 單一迴路 a:power_kw（直接看每分鐘原始值）
    for agg in ("avg", "max", "min"):
        r = q.series(["a:power_kw"], t0, t1, want=bucket, agg=agg)
        assert r["bucket"] == bucket and r["why"] == ""
        pts = dict((p[0], p[1]) for p in r["series"][0]["points"])
        assert len(pts) == (t1 - t0) // bucket
        for b0 in range(t0, t1, bucket):
            vals = [fa((t - t0) // 60) for t in range(b0, b0 + bucket, 60)]
            want_v = sum(vals) / len(vals) if agg == "avg" else (max(vals) if agg == "max" else min(vals))
            assert pts[b0] == pytest.approx(want_v), f"single {bucket} {agg}"

    # 2. 多迴路合計 total:power_kw（同分鐘相加後再取 avg/max/min；混入慢點位 env:temp_c 時 fine 仍應是 60 秒）
    for agg in ("avg", "max", "min"):
        r = q.series(["total:power_kw", "env:temp_c"], t0, t1, want=bucket, agg=agg)
        assert r["bucket"] == bucket
        tot = next(x for x in r["series"] if x["key"] == "total:power_kw")
        pts = dict((p[0], p[1]) for p in tot["points"])
        assert len(pts) == (t1 - t0) // bucket
        for b0 in range(t0, t1, bucket):
            sums = [fa((t - t0) // 60) + fb((t - t0) // 60) for t in range(b0, b0 + bucket, 60)]
            want_v = sum(sums) / len(sums) if agg == "avg" else (max(sums) if agg == "max" else min(sums))
            assert pts[b0] == pytest.approx(want_v), f"group {bucket} {agg}"
        if agg in ("max", "min"):
            assert tot["step"] == 60
            # 合計最大一定嚴格小於「各自最大相加」(100+80=180)
            if bucket >= 900 and agg == "max":
                assert max(pts.values()) < 180

    # 3. 虛擬電表 (2*a + b)：5 分鐘先算每 60 秒再取；15 分鐘與 1 小時先算每 15 分鐘再取
    for agg in ("avg", "max", "min"):
        r = q.series([f"{vid}:power_kw"], t0, t1, want=bucket, agg=agg)
        assert r["bucket"] == bucket
        vser = r["series"][0]
        pts = dict((p[0], p[1]) for p in vser["points"])
        assert len(pts) == (t1 - t0) // bucket
        vstep = 60 if bucket < B15 else B15
        if agg in ("max", "min"):
            assert vser["step"] == vstep
        for b0 in range(t0, t1, bucket):
            sub = []
            for s0 in range(b0, b0 + bucket, vstep):
                a_avg = sum(fa((t - t0) // 60) for t in range(s0, s0 + vstep, 60)) / (vstep // 60)
                b_avg = sum(fb((t - t0) // 60) for t in range(s0, s0 + vstep, 60)) / (vstep // 60)
                sub.append(2 * a_avg + b_avg)
            want_v = sum(sub) / len(sub) if agg == "avg" else (max(sub) if agg == "max" else min(sub))
            assert pts[b0] == pytest.approx(want_v), f"virtual {bucket} {agg}"

    st.close()


def test_group_max_over_2_days_uses_raw_when_few_and_reports_step(tmp_path, monkeypatch):
    """超過 2 天、選 15 分鐘取最大時，筆數不多仍用原始值算，不等於平均。"""
    st = _open(tmp_path / "long_grp.db", raw_days=90, trend_min=15)
    site = _site(raw_days=90, trend_min=15, fast=30, slow=300)
    q = Queries(site, st)
    t0, t1 = NOW - 3 * DAY, NOW
    # 只在每小時第 5 分鐘給尖峰
    rows = []
    for t in range(t0, t1, 60):
        spike = 200.0 if (t - t0) % 3600 == 300 else 20.0
        rows.append((st.ids["a:power_kw"], t, spike))
        rows.append((st.ids["b:power_kw"], t, 10.0))
    st.insert(rows)
    _settle(st, NOW + 10)
    monkeypatch.setattr(time, "time", lambda: NOW + 10)

    r_max = q.series(["total:power_kw"], t0, t1, want=900, agg="max")["series"][0]
    r_avg = q.series(["total:power_kw"], t0, t1, want=900, agg="avg")["series"][0]
    assert r_max["step"] == 60
    assert r_max["points"][0][1] == pytest.approx(210.0)
    assert r_max["points"][0][1] > r_avg["points"][0][1] + 100
    st.close()


# ==================================================================== 4. 後端 boards.py ax 欄位驗證
def test_widget_ax_validation():
    w = Widget(id="w1", type="mixed", x=0, y=0, w=6, h=6, opts={
        "ax": {
            "L": {"name": "功率與電量", "lo": 0, "hi": 500},
            "R": {"name": "溫度", "lo": 15.5, "hi": 35.5},
            "X": {"lo": 0, "hi": 10},
        }
    })
    assert w.opts["ax"] == {"L": {"name": "功率與電量", "lo": 0, "hi": 500}, "R": {"name": "溫度", "lo": 15.5, "hi": 35.5}}

    # lo >= hi 清掉範圍但保留標題；bool / inf / 過長名稱濾除
    w_bad = Widget(id="w2", type="mixed", x=0, y=0, w=6, h=6, opts={
        "ax": {
            "L": {"name": "保留標題", "lo": 35, "hi": 15},
            "R": {"name": "x" * 25, "lo": True, "hi": float("inf")},
        }
    })
    assert w_bad.opts["ax"]["L"] == {"name": "保留標題"}
    assert w_bad.opts["ax"]["R"] == {}

    # 只填一邊保留
    w_one = Widget(id="w3", type="mixed", x=0, y=0, w=6, h=6, opts={"ax": {"R": {"lo": -20}}})
    assert w_one.opts["ax"]["R"] == {"lo": -20}


# ==================================================================== 5. 平滑曲線不超界、缺口斷開（用實際 ECharts 演算法驗）
def test_smooth_curve_never_overshoots_and_keeps_gaps_disconnected():
    """用 widgets.js 產生的平滑曲線 option 與 vendored echarts.min.js 實際路徑建構，驗證不超出相鄰高低且缺口斷開。"""
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    theme_src = (WEB / "theme.js").read_text(encoding="utf-8")
    widgets_src = (WEB / "widgets.js").read_text(encoding="utf-8")
    echarts_src = (WEB / "vendor" / "echarts.min.js").read_text(encoding="utf-8")

    out = _run_node(f"""
const vm = require('node:vm');
const SITE = {{
  name: '測試', utc_offset_h: 8, categories: ['空調'], places: [], equips: [], boards: {{}},
  circuits: [{{id: 'a', name: 'A', role: 'branch', quantities: ['power_kw']}}],
  quantities: {{power_kw: {{name: '有效功率', unit: 'kW', digits: 1, group: '電力', counter: false}}}},
}};
const ctx = {{
  SITE, DAY: 86400,
  addEventListener: () => {{}}, removeEventListener: () => {{}},
  document: {{documentElement: {{dataset: {{}}}}, addEventListener: () => {{}}, querySelectorAll: () => []}},
  localStorage: {{getItem: () => null, setItem: () => {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  nf: (v) => String(v), esc: (s) => String(s), local: (t) => new Date((t + 28800) * 1000),
  toDate: () => '2026-12-29', hm: () => '12:00', md: () => '12/29', kwh: (v) => String(v),
  isGroup: () => false, groupName: (s) => s, circuitOf: (id) => SITE.circuits.find((c) => c.id === id),
  ownName: () => '', qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [],
  nowS: () => 1800000000, api: async () => ({{}}),
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(theme_src)} + '\\nglobalThis.Theme = Theme;', ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(widgets_src)} + '\\nglobalThis.Widgets = Widgets;', ctx);

(async () => {{
  const t0 = 1800000000 - 3600;
  // 製造階躍、尖峰、急降，以及中間缺口（600..1500 無資料）
  const rawPts = [
    [t0, 0], [t0 + 60, 0], [t0 + 120, 100], [t0 + 180, 100], [t0 + 240, 10], [t0 + 300, 95],
    [t0 + 900, 20], [t0 + 960, 80], [t0 + 1020, 80], [t0 + 1080, 0],
  ];
  const g = async () => ({{bucket: 60, why: '', events: [], series: [{{key: 'a:power_kw', points: rawPts}}]}});
  const c = {{w: 600, h: 300, big: false, range: [t0, t0 + 1200], colors: () => ['#2685ff'], eight: () => ['#2685ff']}};

  const mMix = await ctx.Widgets.TYPES.mixed.data({{points: [{{key: 'a:power_kw', style: 'curve', side: 'L'}}], range: '3h', bucket: 60}}, g, c);
  const mTrend = await ctx.Widgets.TYPES.trend.data({{points: [{{key: 'a:power_kw', style: 'curve'}}], range: '3h', bucket: 60}}, g, c);
  const sMix = mMix.blocks[0].option.series[0];
  const sTrend = mTrend.blocks[0].option.series[0];

  // 從 vendored echarts.min.js 抓出實際繪製平滑曲線的函式 dC 並執行
  const ecSrc = {json.dumps(echarts_src)};
  const i0 = ecSrc.indexOf('function dC(');
  const i1 = ecSrc.indexOf('var pC=', i0);
  const dCSrc = ecSrc.slice(i0, i1);
  const helper = new Function('oC', 'cC', 'hC', dCSrc + '; return dC;')(
    (x, y) => isNaN(x) || isNaN(y), Math.min, Math.max
  );

  // 把 sMix.data 轉成螢幕座標 (x, y) 並餵給 ECharts 的 dC（smooth=0.5，即 ECharts smooth:true 預設值）
  const flat = [];
  for (const [tx, vy] of sMix.data) {{
    if (vy == null) {{ flat.push(NaN, NaN); }}
    else {{ flat.push((tx - sMix.data[0][0]) / 1000, 300 - vy * 2); }}
  }}
  const cmds = [];
  const path = {{
    moveTo: (x, y) => cmds.push(['M', x, y]),
    lineTo: (x, y) => cmds.push(['L', x, y]),
    bezierCurveTo: (x1, y1, x2, y2, x, y) => cmds.push(['C', x1, y1, x2, y2, x, y]),
  }};
  let idx = 0, len = flat.length / 2;
  while (idx < len) idx += helper(path, flat, idx, len, len, 1, 0.5, null, sMix.connectNulls) + 1;

  // 檢查：(a) 缺口處真的拆出 2 次 moveTo（沒有把缺口連起來）
  const moves = cmds.filter((x) => x[0] === 'M').length;
  // (b) 每一段 bezier 曲線上的 y 都嚴格落在相鄰兩點之間
  let overshoots = 0, px = 0, py = 0;
  for (const cmd of cmds) {{
    if (cmd[0] === 'M') {{ px = cmd[1]; py = cmd[2]; }}
    else if (cmd[0] === 'C') {{
      const [, x1, y1, x2, y2, x, y] = cmd;
      const lo = Math.min(py, y), hi = Math.max(py, y);
      for (let k = 0; k <= 50; k++) {{
        const s = k / 50, mt = 1 - s;
        const by = mt**3 * py + 3 * mt**2 * s * y1 + 3 * mt * s**2 * y2 + s**3 * y;
        if (by < lo - 1e-6 || by > hi + 1e-6) overshoots++;
      }}
      px = x; py = y;
    }}
  }}
  console.log(JSON.stringify({{
    mixSmooth: sMix.smooth,
    trendSmooth: sTrend.smooth,
    mixConnectNulls: sMix.connectNulls,
    trendConnectNulls: sTrend.connectNulls,
    nullCount: sMix.data.filter((d) => d[1] == null).length,
    moves,
    curves: cmds.filter((x) => x[0] === 'C').length,
    overshoots,
    lineLabel: ctx.Widgets.STYLES.line,
    curveLabel: ctx.Widgets.STYLES.curve,
  }}));
}})();
""")
    assert out["mixSmooth"] is True and out["trendSmooth"] is True
    assert out["mixConnectNulls"] is False and out["trendConnectNulls"] is False
    assert out["nullCount"] == 1
    assert out["moves"] == 2  # 缺口兩段分開，不相連
    assert out["curves"] >= 6
    assert out["overshoots"] == 0
    assert out["lineLabel"] == "折線" and out["curveLabel"] == "平滑曲線"


# ==================================================================== 6. 三種單位混合、用電量對齊、手動範圍、配色與移除
def test_mixed_chart_three_units_alignment_axes_colors_and_zoom_limit():
    """三種單位混合（溫度面積、kW 線、kWh 柱狀）、用電量貼齊時段、手動軸範圍放大不變、8 色兩兩不同、移除中間不變色、2 格縮放停住。"""
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    theme_src = (WEB / "theme.js").read_text(encoding="utf-8")
    widgets_src = (WEB / "widgets.js").read_text(encoding="utf-8")

    out = _run_node(f"""
const vm = require('node:vm');
const SITE = {{
  name: '綜合測試', utc_offset_h: 8, categories: ['空調', '照明'], places: [], equips: [], boards: {{}},
  circuits: [
    {{id: 'a', name: '空調', role: 'branch', category: '空調', quantities: ['power_kw', 'energy_kwh']}},
    {{id: 'b', name: '照明', role: 'branch', category: '照明', quantities: ['power_kw', 'energy_kwh']}},
    {{id: 'env', name: '室外', role: 'branch', category: '環境', quantities: ['temp_c', 'humidity_pct']}},
  ],
  quantities: {{
    power_kw: {{name: '有效功率', unit: 'kW', digits: 1, group: '電力', counter: false}},
    energy_kwh: {{name: '正向電能', unit: 'kWh', digits: 1, group: '電力', use: '用電量', counter: true}},
    temp_c: {{name: '溫度', unit: '°C', digits: 1, group: '環境', counter: false}},
    humidity_pct: {{name: '相對濕度', unit: '%', digits: 0, group: '環境', counter: false}},
  }},
}};
let currentCard = '#ffffff';
const ctx = {{
  SITE, DAY: 86400,
  addEventListener: () => {{}}, removeEventListener: () => {{}},
  document: {{documentElement: {{dataset: {{}}}}, addEventListener: () => {{}}, querySelectorAll: () => []}},
  localStorage: {{getItem: () => null, setItem: () => {{}}}},
  getComputedStyle: () => ({{getPropertyValue: (n) => n === '--card' ? currentCard : '#334155'}}),
  nf: (v, d = 0) => Number(v).toFixed(d), esc: (s) => String(s), local: (t) => new Date((t + 28800) * 1000),
  toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
  md: (t) => {{ const d = new Date((t + 28800) * 1000); return (d.getUTCMonth() + 1) + '/' + d.getUTCDate(); }},
  kwh: (v) => String(v), isGroup: (id) => id === 'total' || id.startsWith('cat.'),
  groupName: (s) => s, circuitOf: (id) => SITE.circuits.find((c) => c.id === id),
  ownName: () => '', qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [],
  full: (v) => Math.round(v * 100) + '%', nowS: () => 1800000000, api: async () => ({{}}),
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(theme_src)} + '\\nglobalThis.Theme = Theme;', ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(widgets_src)} + '\\nglobalThis.Widgets = Widgets;', ctx);

(async () => {{
  const W = ctx.Widgets, Th = ctx.Theme, Z = ctx.Zoom;
  const t1 = 1800000000, t0 = t1 - 86400; // 24h
  const kwPts = Array.from({{length: 96}}, (_, i) => [t0 + i * 900, 100 + (i % 12) * 5]);
  const cPts = Array.from({{length: 96}}, (_, i) => [t0 + i * 900, 22 + (i % 8) * 0.5]);
  const kwhPts = Array.from({{length: 24}}, (_, i) => [t0 + i * 3600, 80 + i]);

  const g = async (path) => {{
    if (path.startsWith('usage?')) return {{series: [{{key: 'total', points: kwhPts}}]}};
    return {{bucket: 900, why: '', events: [], series: [
      {{key: 'env:temp_c', points: cPts, complete: 1}},
      {{key: 'total:power_kw', points: kwPts, complete: 1}},
      {{key: 'b:power_kw', points: [], complete: 0}}, // 模擬某儀表缺資料
    ]}};
  }};
  const eight = Th.extend(Th.palette('delta'), 8);
  const c = {{w: 700, h: 360, big: false, range: null, colors: () => eight, eight: () => eight}};

  // 1. 三種單位混合 + 預設樣式 + 缺資料儀表
  const pts = [
    {{key: 'env:temp_c'}},        // 預設 area
    {{key: 'total:power_kw'}},    // 預設 line
    {{key: 'total:energy_kwh'}},  // 預設 bar
    {{key: 'b:power_kw'}},        // 缺資料，不能當 0
  ];
  // 指定手動副軸範圍 15..35
  const opts = {{points: pts, range: '24h', bucket: 0, ebucket: 0, ax: {{R: {{lo: 15, hi: 35}}}}}};
  // 讓 power_kw 先決定主軸，temp_c 走副軸
  opts.points = [{{key: 'total:power_kw'}}, {{key: 'total:energy_kwh'}}, {{key: 'env:temp_c'}}, {{key: 'b:power_kw'}}];
  const m1 = await W.TYPES.mixed.data(opts, g, c);
  const o1 = m1.blocks[0].option;

  // 2. 框選放大後，手動副軸 15..35 維持不變
  const mZoom = await W.TYPES.mixed.data(opts, g, {{...c, range: [t0 + 4 * 3600, t0 + 10 * 3600]}});
  const oZoom = mZoom.blocks[0].option;

  // 3. 把 temp_c 改到主軸（L），驗證圖例與 yAxisIndex 跟著變
  const optsSwapped = {{...opts, points: [{{key: 'total:power_kw', side: 'L'}}, {{key: 'total:energy_kwh', side: 'L'}}, {{key: 'env:temp_c', side: 'L'}}]}};
  const mSwap = await W.TYPES.mixed.data(optsSwapped, g, c);
  const oSwap = mSwap.blocks[0].option;

  // 4. 用電量柱狀時間對齊（每根柱子畫在格子中心 t + 1800），涵蓋整個 24 小時，且 tooltip 在 t0+1800 同時查到 power_kw 與 energy_kwh
  const barSeries = o1.series.find((s) => s.type === 'bar');
  const lineSeries = o1.series.find((s) => s.name.includes('總用電 kW'));
  const tipHtml = o1.tooltip.formatter([{{axisValue: (t0 + 1800 + 8 * 3600) * 1000}}]);

  // 5. 所有 8 組配色在淺色與深色下 Theme.extend(pal, 8) 皆為 8 個兩兩不同且對比度 >= 3
  const palCheck = {{}};
  for (const mode of ['light', 'dark']) {{
    Th.set(mode);
    currentCard = mode === 'light' ? '#ffffff' : '#131c2e';
    for (const id of Object.keys(Th.PALETTES)) {{
      const ex = Th.extend(Th.palette(id), 8);
      let minDist = Infinity, minContrast = Infinity;
      for (let i = 0; i < ex.length; i++) {{
        minContrast = Math.min(minContrast, Th.contrast(ex[i], currentCard));
        for (let j = i + 1; j < ex.length; j++) minDist = Math.min(minDist, Th.apart(ex[i], ex[j]));
      }}
      palCheck[mode + ':' + id] = {{len: ex.length, uniq: new Set(ex).size, minDist, minContrast}};
    }}
  }}

  // 6. 同一個來源的 kW 和 kWh 顏色不同，且移除中間一個時其他顏色不變
  const beforeRm = [
    {{key: 'total:power_kw', slot: 0}},
    {{key: 'total:energy_kwh', slot: 1}},
    {{key: 'env:temp_c', slot: 2}},
  ];
  const colsBefore = W.mixColors(beforeRm, eight);
  const afterRm = [beforeRm[0], beforeRm[2]];
  const colsAfter = W.mixColors(afterRm, eight);
  // 自動配 8 個 slot 時全部不同
  const eightAuto = W.mixSlots(Array.from({{length: 8}}, (_, i) => ({{key: `c${{i}}:power_kw`}})));

  // 7. 放大到不滿兩格時停住並提示，且不重複觸發非 limit 事件
  const z = new Z.View({{span: 86400, minSpan: 300}});
  let fetches = 0, limits = 0;
  z.on((_, reason) => {{ if (reason === 'limit') limits++; else fetches++; }});
  z.setMeta(3600, '', '平均', 7200, '每 1 小時一格，至少要看兩格，不能再放大');
  z.set(t0 + 10000, t0 + 13600); // 第一次拖 1 小時 -> 貼齊到 2 小時並顯示提示
  const span1 = z.range[1] - z.range[0];
  const told1 = z.told;
  z.zoom(0.5); // 已經是 2 小時，再按放大 -> 停住、limits++、不觸發 fetches++
  const span2 = z.range[1] - z.range[0];
  const told2 = z.told;

  console.log(JSON.stringify({{
    yNames: o1.yAxis.map((y) => y.name),
    yR: {{min: o1.yAxis[1].min, max: o1.yAxis[1].max}},
    yRZoom: {{min: oZoom.yAxis[1].min, max: oZoom.yAxis[1].max}},
    seriesMeta: o1.series.map((s) => ({{name: s.name, type: s.type, y: s.yAxisIndex, z: s.z, area: !!s.areaStyle, n: s.data.length}})),
    swapTempY: oSwap.series.find((s) => s.name.includes('室外')).yAxisIndex,
    swapTempName: oSwap.series.find((s) => s.name.includes('室外')).name,
    barCount: barSeries.data.length,
    barFirstMs: barSeries.data[0][0],
    barLastMs: barSeries.data.at(-1)[0],
    expectedFirstMs: (t0 + 1800 + 8 * 3600) * 1000,
    expectedLastMs: (t0 + 23 * 3600 + 1800 + 8 * 3600) * 1000,
    lineFirstMs: lineSeries.data[0][0],
    tableHead: m1.table.head,
    tipHtml,
    palCheck,
    kwKwhDiff: colsBefore[0] !== colsBefore[1],
    keepColorAfterRemove: colsAfter[0] === colsBefore[0] && colsAfter[1] === colsBefore[2],
    eightAutoUniq: new Set(eightAuto).size,
    zLimit: {{span1, span2, told1, told2, fetches, limits}},
  }}));
}})();
""")
    # 驗收 1：主軸 kW／kWh、副軸 °C
    assert out["yNames"] == ["kW／kWh", "°C"]
    # 驗收 3：副軸手動 15..35，放大後仍為 15..35
    assert out["yR"] == {"min": 15, "max": 35}
    assert out["yRZoom"] == {"min": 15, "max": 35}

    # 預設呈現、軸歸屬、繪製層級（面積 2 < 柱狀 3 < 線條 4）、缺資料不補 0
    by_name = {s["name"]: s for s in out["seriesMeta"]}
    assert by_name["總用電 kW（左）"]["type"] == "line" and by_name["總用電 kW（左）"]["y"] == 0 and by_name["總用電 kW（左）"]["z"] == 4
    assert by_name["總用電 kWh（左）"]["type"] == "bar" and by_name["總用電 kWh（左）"]["y"] == 0 and by_name["總用電 kWh（左）"]["z"] == 3
    assert by_name["室外 °C（右）"]["area"] is True and by_name["室外 °C（右）"]["y"] == 1 and by_name["室外 °C（右）"]["z"] == 2
    assert by_name["照明 kW（左）"]["n"] == 0  # 缺資料保持空白

    # 驗收 4：切到另一邊的軸，yAxisIndex 與圖例左右標示同步變
    assert out["swapTempY"] == 0 and "（左）" in out["swapTempName"]

    # 用電量貼齊整個 24 小時且畫在每小時正中央
    assert out["barCount"] == 24
    assert out["barFirstMs"] == out["expectedFirstMs"]
    assert out["barLastMs"] == out["expectedLastMs"]
    assert out["lineFirstMs"] == out["expectedFirstMs"] - 1800 * 1000
    assert "總用電 kW" in out["tipHtml"] and "總用電 kWh" in out["tipHtml"] and "室外 °C" in out["tipHtml"] and "缺資料" in out["tipHtml"]

    # Excel / CSV 欄名：每個儀表一欄並帶單位
    assert out["tableHead"] == ["時間", "總用電（kW）", "總用電（kWh）", "室外（°C）", "照明（kW）"]

    # 8 組配色 × 淺深色皆為 8 個兩兩不同且高對比
    for k, v in out["palCheck"].items():
        assert v["len"] == 8 and v["uniq"] == 8 and v["minDist"] > 0.02 and v["minContrast"] >= 3.0, (k, v)

    assert out["kwKwhDiff"] is True
    assert out["keepColorAfterRemove"] is True
    assert out["eightAutoUniq"] == 8

    # 2 格縮放上限
    assert out["zLimit"]["span1"] == 7200 and out["zLimit"]["span2"] == 7200
    assert "兩格" in out["zLimit"]["told1"] and "兩格" in out["zLimit"]["told2"]
    assert out["zLimit"]["fetches"] == 1 and out["zLimit"]["limits"] == 1


# ==================================================================== 7. 歷史趨勢頁：間隔與每條線各自取值 + 表格不跟著變
def test_history_trend_interval_and_per_line_agg():
    """驗收條件 7：歷史趨勢頁可以選間隔、每條線各自取平均/最大/最小，圖例與副標同步，表格統計維持用平均那份算。"""
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    app_src = (WEB / "app.js").read_text(encoding="utf-8")
    helpers = "\n".join(
        x for x in (WEB / "widgets.js").read_text(encoding="utf-8").splitlines()
        if x.startswith(("const isState", "const valText", "const histOf"))
    )
    names_src = (WEB / "names.js").read_text(encoding="utf-8")

    out = _run_node(f"""
const vm = require('node:vm');
const SITE = {{
  name: '測試', utc_offset_h: 8, categories: ['空調'], places: [], equips: [], boards: {{}},
  circuits: [
    {{id: 'a', name: '空調', role: 'branch', category: '空調', quantities: ['power_kw']}},
    {{id: 'b', name: '照明', role: 'branch', category: '照明', quantities: ['power_kw']}},
  ],
  quantities: {{power_kw: {{name: '有效功率', unit: 'kW', digits: 1, group: '電力', counter: false}}}},
}};
const els = {{}};
const makeEl = (id = '') => ({{
  id, hidden: false, innerHTML: '', textContent: '', value: '', className: '', dataset: {{}}, style: {{}},
  children: [],
  querySelector: () => makeEl(), querySelectorAll: () => [],
  setAttribute() {{}}, focus() {{}}, contains: () => false,
}});
const getEl = (s) => (els[s] ||= makeEl(s));
let chartSpecs = [];
const reqLog = [];
const t0 = 1800000000 - 86400;
const fakeFetch = async (url) => {{
  reqLog.push(url);
  const u = new URL('http://x/' + url);
  const keys = u.searchParams.getAll('key');
  const agg = u.searchParams.get('agg') || 'avg';
  const b = +u.searchParams.get('bucket') || 900;
  const val = agg === 'max' ? 200 : agg === 'min' ? 10 : 50;
  return {{
    ok: true, status: 200,
    json: async () => ({{
      bucket: b, want: +u.searchParams.get('bucket') || 0, why: '', agg, events: [],
      series: keys.map((k) => ({{key: k, complete: 1, points: [[t0, val, 10, 200], [t0 + b, val, 10, 200]]}})),
    }}),
  }};
}};
const ctx = {{
  SITE, fetch: fakeFetch, URL, Date, Math, Set, Map, Promise, Number, Array, Object, String, Boolean, JSON,
  encodeURIComponent, setTimeout, clearTimeout, chartSpecs,
  addEventListener: () => {{}}, removeEventListener: () => {{}},
  numbered: (x) => x || [], eventBox: () => {{}}, full: (v) => Math.round(v * 100) + '%', addEvent: () => {{}},
  Theme: {{on: () => {{}}, palette: () => ['#111111', '#222222', '#333333', '#444444', '#555555', '#666666'], chart: () => ({{}})}},
  document: {{
    activeElement: null,
    addEventListener: () => {{}},
    querySelector: (s) => getEl(s),
    querySelectorAll: () => [],
    createElement: () => makeEl(),
  }},
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(helpers)}, ctx);
vm.runInContext({json.dumps(app_src)} + `
chart = (el, spec) => {{ chartSpecs.push(typeof spec === 'function' ? spec() : spec); }};
globalThis.__h = {{ T, trendFetch, setShown: (s) => (shown = s), setEnv: (s) => (SITE = s) }};
`, ctx);
vm.runInContext('const circuitOf = (id) => SITE.circuits.find((c) => c.id === id);' + {json.dumps(names_src)}, ctx);

(async () => {{
  const h = ctx.__h;
  h.setEnv(SITE);
  h.setShown('trend');
  h.T.view = new ctx.Zoom.View({{span: 86400, minSpan: 300}});
  h.T.iv = 300;
  h.T.picked = [{{key: 'a:power_kw', idx: 0, agg: 'max'}}, {{key: 'b:power_kw', idx: 1, agg: 'min'}}];
  await h.trendFetch();
  console.log(JSON.stringify({{
    reqs: reqLog,
    subtitle: els['#subtitle'].textContent,
    panelsHtml: els['#panels'].innerHTML,
    series: chartSpecs[0].series.map((s) => ({{name: s.name, values: s.values}})),
  }}));
}})();
""")
    # 發了 avg（給表格）+ max + min，且都帶 bucket=300
    assert any("bucket=300&agg=avg" in u for u in out["reqs"])
    assert any("bucket=300&agg=max" in u and "a%3Apower_kw" in u for u in out["reqs"])
    assert any("bucket=300&agg=min" in u and "b%3Apower_kw" in u for u in out["reqs"])
    # 圖上 a 用 max (200)、b 用 min (10)，名稱標明取值
    assert out["series"][0] == {"name": "空調（最大）", "values": [200, 200]}
    assert out["series"][1] == {"name": "照明（最小）", "values": [10, 10]}
    # 副標不再錯誤寫「平均」
    assert "每 5 分鐘一格" in out["subtitle"]
    # 表格仍用 avg 那份算平均（50.0）
    assert ">50.0<" in out["panelsHtml"]


# ==================================================================== 8. 選儀表面板與儀表板存檔：切換類型保留勾選、選滿 8 個、移除中間一個
def test_mixed_board_save_and_reload(tmp_path):
    """驗收條件 3：綜合圖主副軸設定與點位儲存到 dashboards.json 並重新讀取不變。"""
    site = _site()
    st = _open(tmp_path / "board.db")
    try:
        client = TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"})
        b = client.get("/api/dashboards").json()["boards"][0]
        b["widgets"].append({
            "id": "wmix", "type": "mixed", "title": "溫度與用電", "x": 0, "y": 20, "w": 6, "h": 6,
            "opts": {
                "points": [
                    {"key": "env:temp_c", "style": "area", "side": "R", "slot": 0},
                    {"key": "total:power_kw", "style": "line", "side": "L", "slot": 1},
                    {"key": "total:energy_kwh", "style": "bar", "side": "L", "slot": 2},
                ],
                "range": "24h", "bucket": 300, "ebucket": 3600,
                "ax": {"L": {"name": "用電"}, "R": {"lo": 15, "hi": 35}},
            },
        })
        r = client.post("/api/dashboards/save", json=b)
        assert r.status_code == 200, r.text
        got = next(w for w in client.get("/api/dashboards").json()["boards"][0]["widgets"] if w["id"] == "wmix")
        assert got["opts"]["ax"] == {"L": {"name": "用電"}, "R": {"lo": 15, "hi": 35}}
        assert got["opts"]["bucket"] == 300 and got["opts"]["ebucket"] == 3600
        assert [p["side"] for p in got["opts"]["points"]] == ["R", "L", "L"]
    finally:
        st.close()


def test_meters_picker_switch_type_cap_8_and_remove_middle():
    """直接執行 boards.js 的 metersField：切換類型保留勾選、選滿 8 個鎖住其餘並說明原因、移除中間一個其他不變色。"""
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    theme_src = (WEB / "theme.js").read_text(encoding="utf-8")
    widgets_src = (WEB / "widgets.js").read_text(encoding="utf-8")
    boards_src = (WEB / "boards.js").read_text(encoding="utf-8")

    # 擷取 metersField 函式本體以最小 DOM 模擬實際操作
    i0 = boards_src.index("  function metersField(")
    i1 = boards_src.index("  // 主軸、副軸的標題和範圍", i0)
    meters_fn = boards_src[i0:i1]

    out = _run_node(f"""
const vm = require('node:vm');
const SITE = {{
  name: '選點測試', utc_offset_h: 8, categories: ['空調', '照明'], places: [], equips: [], boards: {{}},
  circuits: [
    {{id: 'c1', name: '空調1', role: 'branch', category: '空調', quantities: ['power_kw', 'energy_kwh']}},
    {{id: 'c2', name: '空調2', role: 'branch', category: '空調', quantities: ['power_kw', 'energy_kwh']}},
    {{id: 'c3', name: '照明1', role: 'branch', category: '照明', quantities: ['power_kw', 'energy_kwh']}},
    {{id: 'c4', name: '照明2', role: 'branch', category: '照明', quantities: ['power_kw']}},
    {{id: 'e1', name: '室外', role: 'branch', category: '環境', quantities: ['temp_c', 'humidity_pct']}},
    {{id: 'e2', name: '機房', role: 'branch', category: '環境', quantities: ['temp_c', 'humidity_pct']}},
  ],
  quantities: {{
    power_kw: {{name: '有效功率', unit: 'kW', digits: 1, group: '電力', counter: false}},
    energy_kwh: {{name: '正向電能', unit: 'kWh', digits: 1, group: '電力', use: '用電量', counter: true}},
    temp_c: {{name: '溫度', unit: '°C', digits: 1, group: '環境', counter: false}},
    humidity_pct: {{name: '相對濕度', unit: '%', digits: 0, group: '環境', counter: false}},
  }},
}};
const makeNode = (cls = '') => ({{
  cls, hidden: false, value: '', textContent: '', innerHTML: '', className: '', scrollTop: 0,
  dataset: {{}}, attrs: {{}},
  setAttribute(k, v) {{ this.attrs[k] = v; }},
  focus() {{}}, contains: () => false, querySelectorAll: () => [],
}});
const slots = {{
  '.m-panel': makeNode('.m-panel'), '.m-open': makeNode('.m-open'), '[data-ty]': makeNode('[data-ty]'),
  '[data-q]': makeNode('[data-q]'), 'input[type=search]': makeNode('search'), '.m-rows': makeNode('.m-rows'),
  '[data-n]': makeNode('[data-n]'), '[data-lim]': makeNode('[data-lim]'), '.m-list': makeNode('.m-list'),
  '[data-done]': makeNode('[data-done]'),
}};
const box = {{
  querySelector: (s) => slots[s] || makeNode(s),
  querySelectorAll: () => [],
}};
const ctx = {{
  SITE,
  addEventListener: () => {{}}, removeEventListener: () => {{}},
  document: {{documentElement: {{dataset: {{}}}}, activeElement: null, addEventListener: () => {{}}, querySelectorAll: () => []}},
  localStorage: {{getItem: () => null, setItem: () => {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#ffffff'}}),
  nf: (v) => String(v), esc: (s) => String(s), local: (t) => new Date((t + 28800) * 1000),
  toDate: () => '2026-12-29', hm: () => '12:00', md: () => '12/29', kwh: (v) => String(v),
  isGroup: (id) => id === 'total' || id.startsWith('cat.'),
  groupName: (s) => s, circuitOf: (id) => SITE.circuits.find((c) => c.id === id),
  ownName: () => '', pointTag: () => '', qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [],
  nowS: () => 1800000000, api: async () => ({{}}),
  el: () => box,
  srcList: (q) => SITE.circuits.filter((c) => c.quantities.includes(q)).map((c) => [c.id, c.name, c.category]),
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(theme_src)} + '\\nglobalThis.Theme = Theme;', ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(widgets_src)} + '\\nglobalThis.Widgets = Widgets;', ctx);
vm.runInContext(`
const W = Widgets, STYLES = W.STYLES, AGGS = W.AGGS, HEX = W.HEX, CURVE_NOTE = '<p>curve</p>';
` + {json.dumps(meters_fn)} + `
globalThis.metersField = metersField;
`, ctx);

const eight = ctx.Theme.extend(ctx.Theme.palette('delta'), 8);
const d = {{opts: {{points: []}}, look: () => ({{eight: () => eight}})}};
ctx.metersField({{k: 'points', n: '儀表', max: 8}}, d, () => {{}}, () => {{}});

// 1. 選「環境」勾 2 個
slots['[data-ty]'].value = '環境'; slots['[data-ty]'].onchange();
const envListHtml = slots['.m-list'].innerHTML;
slots['.m-list'].onchange({{target: {{value: 'e1:temp_c', checked: true}}}});
slots['.m-list'].onchange({{target: {{value: 'e2:temp_c', checked: true}}}});

// 2. 切到「電力」再勾 2 個 -> 原本 2 個環境的仍在，共 4 個
slots['[data-ty]'].value = '電力'; slots['[data-ty]'].onchange();
slots['.m-list'].onchange({{target: {{value: 'c1:power_kw', checked: true}}}});
slots['.m-list'].onchange({{target: {{value: 'c1:energy_kwh', checked: true}}}});
const afterSwitchCount = d.opts.points.length;
const afterSwitchKeys = d.opts.points.map((p) => p.key);

// 3. 繼續勾到滿 8 個，再試著勾第 9 個要被擋下，且清單顯示選滿並停用未勾選的
for (const k of ['c2:power_kw', 'c2:energy_kwh', 'c3:power_kw', 'c3:energy_kwh', 'c4:power_kw']) {{
  slots['.m-list'].onchange({{target: {{value: k, checked: true}}}});
}}
const fullCount = d.opts.points.length;
const fullSlots = d.opts.points.map((p) => p.slot);
const fullLim = slots['[data-lim]'].textContent;
const fullListHtml = slots['.m-list'].innerHTML;

// 4. 移除中間（index 3 = c1:energy_kwh），其他 7 個的 slot（顏色）完全不變
const slotBeforeRm = Object.fromEntries(d.opts.points.map((p) => [p.key, p.slot]));
const fakeBtn = {{dataset: {{rm: ''}}, closest: (s) => s === 'button' ? fakeBtn : {{dataset: {{i: '3'}}}}}};
slots['.m-rows'].onclick({{target: fakeBtn}});
const afterRmCount = d.opts.points.length;
const colorsKept = d.opts.points.every((p) => p.slot === slotBeforeRm[p.key]);
const limAfterRm = slots['[data-lim]'].textContent;

console.log(JSON.stringify({{
  envOnlyTemp: envListHtml.includes('e1:temp_c') && !envListHtml.includes('c1:power_kw'),
  afterSwitchCount, afterSwitchKeys,
  fullCount, fullSlotsUniq: new Set(fullSlots).size, fullLim,
  ninthDisabled: fullListHtml.includes('value="c4:power_kw" disabled'),
  afterRmCount, colorsKept, limAfterRm,
}}));
""")
    assert out["envOnlyTemp"] is True
    assert out["afterSwitchCount"] == 4
    assert out["afterSwitchKeys"] == ["e1:temp_c", "e2:temp_c", "c1:power_kw", "c1:energy_kwh"]
    assert out["fullCount"] == 8 and out["fullSlotsUniq"] == 8
    assert "已選滿 8 個" in out["fullLim"]
    assert out["ninthDisabled"] is True
    assert out["afterRmCount"] == 7 and out["colorsKept"] is True
    assert "已選 7 / 8" in out["limAfterRm"]



# ==================================================================== 9. 第 1 輪審查必改 1：合計取最大／最小，尖峰與低谷留在發生的那一格
@pytest.mark.parametrize("iv,bucket", [(30, 300), (30, 900), (60, 300), (60, 600), (60, 900), (60, 1800), (60, 3600), (300, 900), (300, 1800), (300, 3600)])
@pytest.mark.parametrize("agg,base,spike", [("max", 10.0, 500.0), ("min", 100.0, 0.0)])
def test_group_extrema_stay_in_their_own_cell(tmp_path, monkeypatch, iv, bucket, agg, base, spike):
    """合計先相加的間隔一定要整除顯示間隔且不小於兩次讀取，尖峰或低谷絕不跑到前一格。"""
    st = _open(tmp_path / f"al_{iv}_{bucket}_{agg}.db")
    q = Queries(_site(fast=iv, slow=300), st)
    t0, t1 = NOW - 2 * 3600, NOW
    cell = t0 + bucket                                   # 尖峰／低谷只在第二格最前面那次讀取
    rows = []
    for t in range(t0, t1, iv):
        v = spike if cell <= t < cell + max(iv, 60) else base
        rows += [(st.ids["a:power_kw"], t, v), (st.ids["b:power_kw"], t, 10.0)]
    st.insert(rows)
    _settle(st, NOW + 10)
    monkeypatch.setattr(time, "time", lambda: NOW + 10)

    r_ext = q.series(["total:power_kw"], t0, t1, want=bucket, agg=agg)
    r_avg = q.series(["total:power_kw"], t0, t1, want=bucket, agg="avg")
    assert r_ext["bucket"] == bucket
    step = r_ext["series"][0]["step"]
    assert bucket % step == 0 and step >= iv * 2         # 整除顯示間隔且涵蓋兩次讀取
    if iv == 300 and bucket == 900:
        assert step == 900                               # 切不開時退回顯示間隔並回報 step == bucket
    ext = {x[0]: x[1] for x in r_ext["series"][0]["points"]}
    avg = {x[0]: x[1] for x in r_avg["series"][0]["points"]}
    assert ext[t0] == pytest.approx(base + 10.0)         # 前一格絕不受第二格尖峰／低谷影響
    if agg == "max":
        assert all(ext[t] >= avg[t] - 1e-6 for t in avg)
    else:
        assert all(ext[t] <= avg[t] + 1e-6 for t in avg)
    st.close()


def test_group_step_respects_archived_5min_grain(tmp_path, monkeypatch):
    """只剩 5 分鐘趨勢記錄時，先相加的間隔必須同時整除顯示間隔且為 300 秒的倍數。"""
    st = _open(tmp_path / "al_5m.db", raw_days=2, trend_min=5)
    t0, t1 = NOW - 4 * DAY, NOW - 4 * DAY + 3 * 3600
    for pid in ("a:power_kw", "b:power_kw"):
        st.insert([(st.ids[pid], t, 20.0 + ((t // 60) % 15)) for t in range(NOW - 5 * DAY, NOW, 60)])
    _settle(st, NOW + 10)
    _settle(st, NOW + 910)
    q = Queries(_site(raw_days=2, trend_min=5, fast=60, slow=300), st)
    monkeypatch.setattr(time, "time", lambda: NOW + 910)
    r = q.series(["total:power_kw"], t0, t1, want=900, agg="max")
    step = r["series"][0]["step"]
    assert r["bucket"] == 900 and step == 300 and step % 300 == 0 and 900 % step == 0
    st.close()


# ==================================================================== 10. 第 1 輪審查必改 2：6 個畫面修正各自有會抓錯的測試
def _widgets_vm_prefix() -> str:
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    theme_src = (WEB / "theme.js").read_text(encoding="utf-8")
    widgets_src = (WEB / "widgets.js").read_text(encoding="utf-8")
    return f"""
const vm = require('node:vm');
const SITE = {{
  name: '修正測試', utc_offset_h: 8, categories: ['空調'], places: [], equips: [], boards: {{}},
  circuits: [
    {{id: 'a', name: '空調', role: 'branch', category: '空調', quantities: ['power_kw', 'energy_kwh']}},
    {{id: 'env', name: '室外', role: 'branch', category: '環境', quantities: ['temp_c', 'humidity_pct']}},
  ],
  quantities: {{
    power_kw: {{name: '有效功率', unit: 'kW', digits: 1, group: '電力', counter: false}},
    energy_kwh: {{name: '正向電能', unit: 'kWh', digits: 1, group: '電力', use: '用電量', counter: true}},
    temp_c: {{name: '溫度', unit: '°C', digits: 1, group: '環境', counter: false}},
    humidity_pct: {{name: '相對濕度', unit: '%', digits: 0, group: '環境', counter: false}},
  }},
}};
const ctx = {{
  SITE, DAY: 86400,
  addEventListener: () => {{}}, removeEventListener: () => {{}},
  document: {{documentElement: {{dataset: {{}}}}, addEventListener: () => {{}}, querySelectorAll: () => []}},
  localStorage: {{getItem: () => null, setItem: () => {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  nf: (v, d = 0) => Number(v).toFixed(d), esc: (s) => String(s), local: (t) => new Date((t + 28800) * 1000),
  toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
  md: (t) => {{ const d = new Date((t + 28800) * 1000); return (d.getUTCMonth() + 1) + '/' + d.getUTCDate(); }},
  kwh: (v) => String(v), isGroup: (id) => id === 'total' || id.startsWith('cat.'),
  groupName: (s) => s, circuitOf: (id) => SITE.circuits.find((c) => c.id === id),
  ownName: () => '', qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [],
  full: (v) => Math.round(v * 100) + '%', nowS: () => 1800000000, api: async () => ({{}}),
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(theme_src)} + '\\nglobalThis.Theme = Theme;', ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(widgets_src)} + '\\nglobalThis.Widgets = Widgets;', ctx);
"""


def test_widgets_min_size_hides_overlapping_y_ticks():
    """必改 2-1：widgets.js 最小尺寸（低高度）時 Y 軸啟用 hideOverlap 避免刻度文字重疊，正常高度維持全部顯示。"""
    out = _run_node(_widgets_vm_prefix() + """
(async () => {
  const W = ctx.Widgets, t1 = 1800000000, t0 = t1 - 86400;
  const g = async () => ({bucket: 900, why: '', events: [], series: [
    {key: 'a:power_kw', points: [[t0, 100], [t0 + 900, 200]]},
    {key: 'env:temp_c', points: [[t0, 21], [t0 + 900, 25]]},
  ]});
  const opts = {points: [{key: 'a:power_kw', side: 'L'}, {key: 'env:temp_c', side: 'R'}], range: '24h'};
  const eight = ['#2685ff', '#8cf1fb', '#676ba5', '#00dda2', '#58a8c6', '#cbbcff', '#fde482', '#fb69d4'];
  const small = await W.TYPES.mixed.data(opts, g, {w: 320, h: 190, big: false, range: null, colors: () => eight, eight: () => eight});
  const tall = await W.TYPES.mixed.data(opts, g, {w: 700, h: 360, big: false, range: null, colors: () => eight, eight: () => eight});
  console.log(JSON.stringify({
    smallHide: small.blocks[0].option.yAxis.map((y) => y.axisLabel.hideOverlap),
    tallHide: tall.blocks[0].option.yAxis.map((y) => y.axisLabel.hideOverlap),
  }));
})();
""")
    assert out["smallHide"] == [True, True]
    assert out["tallHide"] == [False, False]


def test_widgets_auto_bucket_ignores_counter_series():
    """必改 2-2：widgets.js 的「自動（…）」間隔（meta.auto）只看非累積點位，不被較細的用電量間隔拉低。"""
    out = _run_node(_widgets_vm_prefix() + """
(async () => {
  const W = ctx.Widgets, t1 = 1800000000, t0 = t1 - 86400;
  const g = async (path) => path.startsWith('usage?')
    ? {series: [{key: 'total', points: [[t0, 20], [t0 + 900, 22]]}]}
    : {bucket: 3600, why: '', events: [], series: [{key: 'total:power_kw', points: [[t0, 80], [t0 + 3600, 90]]}]};
  const eight = ['#2685ff', '#8cf1fb', '#676ba5', '#00dda2', '#58a8c6', '#cbbcff', '#fde482', '#fb69d4'];
  const m = await W.TYPES.mixed.data(
    {points: [{key: 'total:power_kw'}, {key: 'total:energy_kwh'}], range: '24h', bucket: 0, ebucket: 900},
    g, {w: 600, h: 320, big: false, range: null, colors: () => eight, eight: () => eight},
  );
  console.log(JSON.stringify({auto: m.meta.auto, bucket: m.meta.bucket}));
})();
""")
    assert out["auto"] == 3600 and out["bucket"] == 900


def test_widgets_band_follows_curve_and_step_style():
    """必改 2-3：widgets.js 的「平均加範圍」陰影層跟著主線套用平滑曲線（smooth）或階梯線（step）。"""
    out = _run_node(_widgets_vm_prefix() + """
(async () => {
  const W = ctx.Widgets, t1 = 1800000000, t0 = t1 - 3600;
  const g = async () => ({bucket: 900, why: '', events: [], series: [
    {key: 'a:power_kw', points: [[t0, 50, 40, 60], [t0 + 900, 80, 70, 90]]},
    {key: 'env:temp_c', points: [[t0, 22, 20, 24], [t0 + 900, 25, 23, 27]]},
  ]});
  const eight = ['#2685ff', '#8cf1fb', '#676ba5', '#00dda2', '#58a8c6', '#cbbcff', '#fde482', '#fb69d4'];
  const opts = {points: [
    {key: 'a:power_kw', style: 'curve', agg: 'band', side: 'L'},
    {key: 'env:temp_c', style: 'step', agg: 'band', side: 'R'},
  ], range: '3h'};
  const c = {w: 600, h: 320, big: false, range: null, colors: () => eight, eight: () => eight};
  const mix = await W.TYPES.mixed.data(opts, g, c);
  const tr = await W.TYPES.trend.data(opts, g, c);
  const pick = (o) => o.blocks[0].option.series.filter((s) => s.silent).map((s) => ({smooth: !!s.smooth, step: s.step || null}));
  console.log(JSON.stringify({mix: pick(mix), tr: pick(tr)}));
})();
""")
    assert out["mix"] == [
        {"smooth": True, "step": None}, {"smooth": True, "step": None},
        {"smooth": False, "step": "end"}, {"smooth": False, "step": "end"},
    ]
    assert out["tr"] == [
        {"smooth": True, "step": None}, {"smooth": True, "step": None},
        {"smooth": False, "step": "end"}, {"smooth": False, "step": "end"},
    ]


def test_widgets_tooltip_uses_zero_decimal_digits():
    """必改 2-4：widgets.js 綜合圖滑鼠提示照點位 digits 設定，0 位小數（如相對濕度）顯示整數而非補 .0。"""
    out = _run_node(_widgets_vm_prefix() + """
(async () => {
  const W = ctx.Widgets, t1 = 1800000000, t0 = t1 - 3600;
  const g = async () => ({bucket: 900, why: '', events: [], series: [
    {key: 'env:humidity_pct', points: [[t0, 65, 60, 70], [t0 + 900, 68, 62, 72]]},
  ]});
  const eight = ['#2685ff', '#8cf1fb', '#676ba5', '#00dda2', '#58a8c6', '#cbbcff', '#fde482', '#fb69d4'];
  const m = await W.TYPES.mixed.data(
    {points: [{key: 'env:humidity_pct', style: 'line', agg: 'band', side: 'L'}], range: '3h'},
    g, {w: 600, h: 320, big: false, range: null, colors: () => eight, eight: () => eight},
  );
  const html = m.blocks[0].option.tooltip.formatter([{axisValue: (t0 + 300 + 8 * 3600) * 1000}]);
  console.log(JSON.stringify({html}));
})();
""")
    assert "<b>65</b>" in out["html"] and "（60 到 70）" in out["html"] and "65.0" not in out["html"]


def _boards_vm_prefix() -> str:
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    theme_src = (WEB / "theme.js").read_text(encoding="utf-8")
    layout_src = (WEB / "board_layout.js").read_text(encoding="utf-8")
    widgets_src = (WEB / "widgets.js").read_text(encoding="utf-8")
    boards_src = (WEB / "boards.js").read_text(encoding="utf-8")
    # 透過注入匯出點直接執行 boards.js 本體函式，不修改正式檔案
    injected = boards_src.replace(
        "  return ['儀表板', page, 0];",
        "  globalThis.__b = {B, makeZoom, enlarge, axesField, fill}; return ['儀表板', page, 0];",
        1,
    )
    assert injected != boards_src
    return f"""
const vm = require('node:vm');
const SITE = {{
  name: '儀表板測試', utc_offset_h: 8, categories: ['空調'], places: [], equips: [], boards: {{}},
  circuits: [
    {{id: 'a', name: '空調', role: 'branch', category: '空調', quantities: ['power_kw', 'current_a']}},
    {{id: 'env', name: '室外', role: 'branch', category: '環境', quantities: ['temp_c']}},
  ],
  quantities: {{
    power_kw: {{name: '有效功率', unit: 'kW', digits: 1, group: '電力', counter: false}},
    current_a: {{name: 'R 相電流', unit: 'A', digits: 1, group: '電力', counter: false}},
    temp_c: {{name: '溫度', unit: '°C', digits: 1, group: '環境', counter: false}},
  }},
}};
const ctx = {{
  SITE, DAY: 86400, PAGES: {{}},
  addEventListener: () => {{}}, removeEventListener: () => {{}},
  setInterval: () => 1, clearInterval: () => {{}}, setTimeout, clearTimeout,
  document: {{documentElement: {{dataset: {{}}}}, activeElement: null, addEventListener: () => {{}}, querySelectorAll: () => [], body: {{append: () => {{}}}}}},
  localStorage: {{getItem: () => null, setItem: () => {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  $: () => null, nf: (v, d = 0) => Number(v).toFixed(d), esc: (s) => String(s ?? ''),
  local: (t) => new Date((t + 28800) * 1000), toDate: () => '2026-12-29', hm: () => '12:00', md: () => '12/29',
  kwh: (v) => String(v), isGroup: (id) => id === 'total' || id.startsWith('cat.'),
  groupName: (s) => s, circuitOf: (id) => SITE.circuits.find((c) => c.id === id),
  ownName: () => '', qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [],
  full: (v) => Math.round(v * 100) + '%', nowS: () => 1800000000, api: async () => ({{}}),
  onTheme: () => {{}}, plots: [], clearPlots: () => {{}},
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(theme_src)} + '\\nglobalThis.Theme = Theme;', ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(layout_src)} + '\\nglobalThis.BoardLayout = BoardLayout;', ctx);
vm.runInContext({json.dumps(widgets_src)} + '\\nglobalThis.Widgets = Widgets;', ctx);
vm.runInContext({json.dumps(injected)}, ctx);
"""


def test_boards_zoom_limit_does_not_reload_widget():
    """必改 2-5：boards.js 在卡片與放大視窗收到兩格縮放上限（reason='limit'）時，都不會重複呼叫 v.load()。"""
    out = _run_node(_boards_vm_prefix() + """
const {B, enlarge, fill} = ctx.__b;
const loads = [];
ctx.Widgets.View = class FakeView {
  constructor(el, cfg, look, big, z) { this.cfg = cfg; this.big = big; this.zoom = z; }
  load(cached) { loads.push({big: this.big, cached: !!cached}); }
  close() {}
};
const makeNode = () => ({
  innerHTML: '', textContent: '', value: '', className: '', dataset: {},
  style: {}, attributes: {},
  addEventListener() {}, removeAttribute() {}, setAttribute() {},
  showModal() {}, close() {},
  querySelector: () => makeNode(),
  querySelectorAll: () => [],
});
ctx.document.createElement = () => {
  const n = makeNode();
  n.content = {firstElementChild: n};
  return n;
};
const w = {id: 'w1', type: 'mixed', title: '綜合圖', x: 0, y: 0, w: 6, h: 6, opts: {points: [{key: 'a:power_kw'}], range: '24h', bucket: 3600}};
B.cur = {id: 'b1', name: 'B1', palette: 'delta', colors: [], span: '', widgets: [w]};
B.draft = null;

// 1. 測試卡片本身（fill）的 z.on 綁定
const box = makeNode(), node = makeNode();
node.querySelector = () => box;
fill(node, w);
const zCard = B.zooms.get('w1');
zCard.setMeta(3600, '', '平均', 7200, '至少兩格');
const beforeCard = loads.length;
zCard.set(1800000000 - 10800, 1800000000 - 3600);      // 正常縮放 -> 會 load 1 次
const afterSetCard = loads.length;
zCard.zoom(0.5);                                       // 到達兩格上限 (reason='limit') -> 不能再 load
const afterLimitCard = loads.length;

// 2. 測試放大視窗（enlarge）的 z.on 綁定
enlarge(w);
const bigView = [...B.openViews][0];
const zBig = bigView.zoom;
zBig.setMeta(3600, '', '平均', 7200, '至少兩格');
const beforeBig = loads.length;
zBig.zoom(0.5);                                        // 已經是兩格上限 -> 不能再 load
const afterLimitBig = loads.length;

console.log(JSON.stringify({beforeCard, afterSetCard, afterLimitCard, beforeBig, afterLimitBig}));
""")
    assert out["afterSetCard"] == out["beforeCard"] + 1
    assert out["afterLimitCard"] == out["afterSetCard"]
    assert out["afterLimitBig"] == out["beforeBig"]


def test_boards_axes_one_click_uses_current_sides():
    """必改 2-6：boards.js 一鍵把小單位換到另一邊時，依點擊當下的左右軸重算，不會被舊閉包覆蓋剛調整的點位。"""
    out = _run_node(_boards_vm_prefix() + """
const {axesField} = ctx.__b;
const mk = (sel = '') => ({
  sel, innerHTML: '', textContent: '', value: '', placeholder: '', dataset: {},
  querySelector(s) { return this._map?.[s] || mk(s); },
  querySelectorAll(s) { return this._all?.[s] || []; },
  closest(s) { return s === 'form' ? {querySelector: () => ({redraw() {}})} : {querySelector: () => mk()}; },
});
const notes = mk('.m-notes');
const axL = Object.assign(mk('[data-ax=L]'), {dataset: {ax: 'L'}, _map: {'[data-err]': mk(), '[data-use]': mk(), '[data-k=name]': mk()}});
const axR = Object.assign(mk('[data-ax=R]'), {dataset: {ax: 'R'}, _map: {'[data-err]': mk(), '[data-use]': mk(), '[data-k=name]': mk()}});
const box = Object.assign(mk('.f-axes'), {_map: {'.m-notes': notes}, _all: {'[data-ax]': [axL, axR]}});
ctx.document.createElement = () => ({innerHTML: '', content: {firstElementChild: box}});

const d = {opts: {points: [
  {key: 'a:power_kw', side: 'L'},
  {key: 'env:temp_c', side: 'L'},
  {key: 'a:current_a', side: 'L'},
], ax: {}}};
axesField({k: 'ax', n: 'Y 軸'}, d, () => {});
// 預覽回傳同軸 10 倍差提醒：建議把 °C 從左軸換到右軸
box.model({meta: {warns: [{side: 'L', kind: 'flat', unit: '°C', text: '提醒'}]}});
// 點擊按鈕前，使用者先把 current_a 手動改到右軸（R）
d.opts.points[2].side = 'R';
// 再按一鍵把 °C 換到另一邊：current_a 必須保留在 R，不能被舊的 side[2]='L' 蓋回 L
notes.onclick({target: {dataset: {w: '0'}}});
console.log(JSON.stringify({sides: d.opts.points.map((p) => p.side)}));
""")
    assert out["sides"] == ["L", "R", "R"]
