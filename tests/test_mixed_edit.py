"""v0.24.0 綜合圖改進：圖例名稱、換單位、資料點（任務單 2026-12-30 第 7 節）。前端用 node 跑真的程式。"""
import json
import math

import pytest
from fastapi.testclient import TestClient

from meter_ems.boards import Widget
from meter_ems.export import safe
from meter_ems.quantities import QUANTITIES
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.units import UNITS, choices
from tests.test_mixed_chart import WEB, _open, _run_node, _site

Q = {k: {"name": v.name, "unit": v.unit, "group": v.group, "digits": v.digits, "counter": v.counter, "use": v.use, "states": v.states, "dim": v.dim,
         "units": [] if v.states else choices(v.dim)} for k, v in QUANTITIES.items()}
HEAT = next(k for k, v in QUANTITIES.items() if v.dim == "heat" and v.counter)
DIFF = next(k for k, v in QUANTITIES.items() if v.dim == "temp_diff")
ALL = ["power_kw", "energy_kwh", "current_a", "voltage_a", "voltage_b", "pf", "temp_c", "humidity_pct", HEAT, DIFF]


def _js(name):
    return json.dumps((WEB / name).read_text(encoding="utf-8"))


def _vm(body: str) -> dict:
    """載入真的 theme、zoom、plot、widgets，量測項目用後端真的單位表。body 裡可以用 W、Plot、SITE、t0、run()。"""
    site = {"name": "測試", "utc_offset_h": 8, "categories": ["空調"], "places": [], "equips": [], "boards": {}, "quantities": Q,
            "circuits": [{"id": i, "name": n, "role": "branch", "category": "空調", "quantities": ALL} for i, n in (("a", "空調"), ("b", "照明"), ("c", "插座"))]}
    return _run_node(f"""
const vm = require('node:vm');
const SITE = {json.dumps(site, ensure_ascii=False)};
const ctx = {{
  SITE, DAY: 86400, addEventListener() {{}}, removeEventListener() {{}},
  document: {{documentElement: {{dataset: {{}}}}, addEventListener() {{}}, querySelectorAll: () => []}},
  localStorage: {{getItem: () => null, setItem() {{}}}}, getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  nf: (v, d = 0) => v == null ? '—' : Number(v).toFixed(d), esc: (s) => String(s).replace(/[&<>"']/g, (c) => `&#${{c.charCodeAt(0)}};`),
  local: (t) => new Date((t + 28800) * 1000), toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16), md: (t) => new Date((t + 28800) * 1000).toISOString().slice(5, 10),
  kwh: String, isGroup: (id) => id === 'total' || id.startsWith('cat.'), groupName: (s) => s, circuitOf: (id) => SITE.circuits.find((c) => c.id === id),
  ownName: (k) => ctx._own?.[k] || '', qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [], full: (v) => Math.round(v * 100) + '%', nowS: () => 1800000000, api: async () => ({{}}),
}};
vm.createContext(ctx);
for (const [src, name] of [[{_js("theme.js")}, 'Theme'], [{_js("zoom.js")}, 'Zoom'], [{_js("plot.js")}, 'Plot'], [{_js("widgets.js")}, 'Widgets']]) vm.runInContext(src + `\\nglobalThis.${{name}} = ${{name}};`, ctx);
const W = ctx.Widgets, Plot = ctx.Plot, t0 = 1800000000 - 86400, eight = ['#2685ff', '#8cf1fb', '#676ba5', '#00dda2', '#58a8c6', '#cbbcff', '#fde482', '#fb69d4'];
// data：點位 → 每 15 分鐘一格的值。畫出來的線、柱子（不含範圍陰影和單獨的點）放在 lines
async function run(opts, data, c = {{}}) {{
  const pts = (k) => data[k].map((v, i) => [t0 + i * (c.bk || 900), ...(Array.isArray(v) ? v : [v])]);
  const g = async (path) => {{ const keys = new URL('http://x/' + path).searchParams.getAll('key'), use = path.startsWith('usage');
    return {{bucket: c.bk || 900, why: '', events: [], series: keys.map((key) => ({{key, complete: 1, points: pts(use && !data[key] ? Object.keys(data).find((k) => k.startsWith(key + ':') && Plot && SITE.quantities[ctx.qOf(k)].counter) : key)}}))}}; }};
  const m = await W.TYPES.mixed.data({{range: '24h', ebucket: 900, ...opts}}, g, {{w: 760, h: 400, big: false, range: null, colors: () => eight, eight: () => eight, ...c}});
  const o = m.blocks[0].option;
  return {{m, o, table: m.table, note: m.blocks.at(-1).text, legend: o?.legend?.data.map((x) => x.name), lines: o?.series.filter((s) => !s.silent), lone: o?.series.filter((s) => s.type === 'scatter')}};
}}
(async () => {{ const say = (x) => console.log(JSON.stringify(x)); {body} }})();
""")


# ---------------------------------------------------------------- 單位：換算表
def test_choices_come_from_the_unit_table():
    assert [c[0] for c in choices("energy")] == ["kwh", "wh", "mwh", "gwh"]
    assert "gj" in [c[0] for c in choices("heat")] and "gj" not in [c[0] for c in choices("energy")]        # 都叫 kWh，可以換的不同
    assert choices("percent") == [] and choices("none") == [] and choices("ph") == []                         # 只有一種就不給選
    for dim, units in UNITS.items():
        for uid, _name, short, k, add in choices(dim):
            assert (units[uid].k, units[uid].add) == (k, add)
        shorts = [c[2] for c in choices(dim)]
        assert len(set(shorts)) == len(shorts), dim            # 圖上看得出是哪一種（美制、英制加侖不能都寫「加侖」）


def test_site_lists_units_for_the_page(tmp_path):
    site = _site()
    st = _open(tmp_path / "s.db")
    try:
        q = TestClient(create_app(site, st, Collector(site, st))).get("/api/site").json()["quantities"]
    finally:
        st.close()
    assert q["energy_kwh"]["units"][2] == ["mwh", "MWh", "MWh", 1000, 0]
    assert q["humidity_pct"]["units"] == [] and q["temp_c"]["dim"] == "temperature"
    assert all(v["units"] == [] for v in q.values() if v["states"])


def test_every_unit_converts_there_and_back():
    out = _vm("""
      const bad = [];
      for (const [k, q] of Object.entries(SITE.quantities)) for (const [id] of q.units) for (const v of [0, 1500, -12.34, 0.003]) {
        const u = Plot.unitOf(q, id), there = Plot.toUnit(v, u), back = u.id ? there * u.k + u.add : there;
        if (Math.abs(back - v) > 1e-9 * Math.max(1, Math.abs(v)) || Plot.toUnit(null, u) !== null) bad.push([k, id, v, back]);
      }
      const at = (k, id, v) => +Plot.toUnit(v, Plot.unitOf(SITE.quantities[k], id)).toFixed(6);
      say({bad, mwh: at('energy_kwh', 'mwh', 1500), f: at('temp_c', 'f', 25), k: at('temp_c', 'k', 25), df: at('%s', 'f', 5), gj: at('%s', 'gj', 1000), none: Plot.unitOf(SITE.quantities.energy_kwh, 'gj').id});""" % (DIFF, HEAT))
    assert out == {"bad": [], "mwh": 1.5, "f": 77, "k": 298.15, "df": 9, "gj": 3.6, "none": ""}


# ---------------------------------------------------------------- 單位：同一邊同一種量要一樣
def test_changing_one_unit_changes_the_same_kind_on_that_side():
    out = _vm("""
      const p = [{key: 'a:energy_kwh', side: 'L'}, {key: 'b:energy_kwh', side: 'L'}, {key: 'a:%s', side: 'L'}, {key: 'c:energy_kwh', side: 'R'}, {key: 'a:power_kw', side: 'L'}];
      const r = W.mixSetUnit(p, 1, 'mwh'), after = p.map((x) => x.unit || ''), names = W.mixUnits(p).map((u) => u.name);
      p[3].side = 'L'; W.mixFollow(p, [3]); const moved = p[3].unit;                       // 從右邊移過來，跟著左邊
      p.push({key: 'total:energy_kwh', side: 'L'}); W.mixFollow(p, [5]); const added = p[5].unit;
      const back = W.mixSetUnit(p, 0, ''); say({r, after, names, moved, added, back: p.map((x) => 'unit' in x), others: back.others});""" % HEAT)
    assert out["r"] == {"others": 1, "side": "L", "unit": "MWh", "range": ""}
    assert out["after"] == ["mwh", "mwh", "", "", ""]                           # 熱能、右邊、功率都不動
    assert out["names"] == ["MWh", "MWh", "kWh", "kWh", "kW"]
    assert out["moved"] == "mwh" and out["added"] == "mwh"
    assert out["back"] == [False] * 6 and out["others"] == 3


def test_manual_range_follows_only_when_the_axis_has_one_kind():
    out = _vm("""
      const e = [{key: 'a:energy_kwh', side: 'L'}, {key: 'b:energy_kwh', side: 'L'}], ax = {L: {lo: 0, hi: 1500, name: '用電'}, R: {lo: 1, hi: 2}};
      const one = W.mixSetUnit(e, 0, 'mwh', ax), axOne = JSON.parse(JSON.stringify(ax)); W.mixSetUnit(e, 0, '', ax); const axBack = JSON.parse(JSON.stringify(ax));
      const t = [{key: 'a:temp_c', side: 'L'}], at = {L: {lo: 20}}; const temp = W.mixSetUnit(t, 0, 'f', at);
      const two = [{key: 'a:energy_kwh', side: 'L'}, {key: 'a:power_kw', side: 'L'}], ax2 = {L: {hi: 1500}}, mix = W.mixSetUnit(two, 0, 'mwh', ax2);
      const same = W.mixSetUnit(two, 0, 'mwh', ax2); say({one, axOne, axBack, temp, at, mix, ax2, same: same.range});""")
    assert out["one"]["range"] == "moved" and out["axOne"] == {"L": {"lo": 0, "hi": 1.5, "name": "用電"}, "R": {"lo": 1, "hi": 2}}
    assert out["axBack"]["L"] == {"lo": 0, "hi": 1500, "name": "用電"}
    assert out["temp"]["range"] == "moved" and out["at"] == {"L": {"lo": 68}}                                    # 只填一邊也要換，溫度要加 32
    assert out["mix"]["range"] == "check" and out["ax2"] == {"L": {"hi": 1500}}
    assert out["same"] == ""                                                                                       # 選同一個不用再提醒


# ---------------------------------------------------------------- 單位：圖、提示、表格、檔案
def test_chart_table_and_axis_use_the_new_unit():
    out = _vm("""
      const data = {'a:energy_kwh': [1500, null, 0.4, 3000], 'b:temp_c': [25, 26, null, 27]};
      const r = await run({points: [{key: 'a:energy_kwh', style: 'bar', side: 'L', unit: 'mwh'}, {key: 'b:temp_c', side: 'R', unit: 'f'}]}, data);
      const tip = r.o.tooltip.formatter([{axisValue: (t0 + 60 + 28800) * 1000}]);
      const tb = await run({points: [{key: 'a:energy_kwh', side: 'L', unit: 'mwh'}], view: 'table'}, data);
      say({legend: r.legend, axes: r.o.yAxis.map((y) => [y.name, y.min]), bar: r.lines[0].data.map((x) => x[1]), temp: r.lines[1].data.map((x) => x[1]), tip, head: r.table.head, rows: r.table.rows, view: JSON.stringify(tb.m.blocks.at(-1))});""")
    assert out["legend"] == ["空調 MWh（左）", "照明 °F（右）"]
    assert out["axes"][0] == ["MWh", 0] and out["axes"][1][0] == "°F" and out["axes"][1][1] > 60       # °F 也不用從 0 開始
    assert out["bar"] == [1.5, None, 0.0004, 3] and out["temp"][:3] == [pytest.approx(77), pytest.approx(78.8), None]
    assert "<b>1.5" in out["tip"] and "MWh" in out["tip"] and "77.0" in out["tip"] and "（左）" not in out["tip"]
    assert out["head"][1].endswith("（MWh）") and out["head"][2].endswith("（°F）")
    assert out["rows"][2][1] == 0.0004                                                       # 0.4 kWh 不能變成 0
    assert out["rows"][1][1] is None
    assert "0.0004" in out["view"]


@pytest.mark.parametrize("unit", ["mwh", "gwh", "wh"])
def test_files_keep_enough_digits(unit):
    k = UNITS["energy"][unit].k
    out = _vm(f"const r = await run({{points: [{{key: 'a:energy_kwh', unit: '{unit}'}}]}}, {{'a:energy_kwh': [0.001, 1234.567, 0]}}); say(r.table.rows.map((x) => x[1]));")
    for want, got in zip([0.001, 1234.567, 0], out):
        assert math.isclose(got * k, want, abs_tol=.001 + 1e-9)
    assert out[0] > 0


def test_band_converts_all_three_values_and_flat_warning_uses_shown_numbers():
    out = _vm("""
      const b = await run({points: [{key: 'a:temp_c', agg: 'band', unit: 'f'}]}, {'a:temp_c': [[25, 20, 30], [null, null, null], [10, 0, 20]]});
      const pts = (u) => [{key: 'a:power_kw', side: 'L', ...u}, {key: 'a:energy_kwh', style: 'bar', side: 'L'}], data = {'a:power_kw': [100, 90], 'a:energy_kwh': [25, 22]};
      const near = await run({points: pts({})}, data), far = await run({points: pts({unit: 'mw'})}, data);
      say({rows: b.table.rows.map((r) => r.slice(1)), near: near.m.meta.warns.map((x) => x.kind), far: far.m.meta.warns.map((x) => [x.kind, x.unit])});""")
    assert out["rows"][0] == [77, 68, 86] and out["rows"][-1] == [50, 32, 68]
    assert out["near"] == [] and out["far"] == [["flat", "MW"]]


def test_digits_follow_the_unit():
    out = _vm("const q = SITE.quantities.energy_kwh; say(['', 'wh', 'mwh', 'gwh'].map((u) => Plot.unitDigits(1, Plot.unitOf(q, u))));")
    assert out == [1, 0, 4, 4]


def test_old_settings_look_the_same():
    """v0.23.0 存的圖沒有名稱、單位、資料點，畫出來和原本一樣。"""
    out = _vm("""
      const r = await run({points: [{key: 'a:energy_kwh', style: 'bar', side: 'L'}, {key: 'b:temp_c', side: 'R'}, {key: 'c:humidity_pct', side: 'R'}]}, {'a:energy_kwh': [10, 12, 9], 'b:temp_c': [25, 26, 27], 'c:humidity_pct': [60, 61, 62]});
      say({legend: r.legend, series: r.lines.map((s) => [s.type, !!s.showSymbol, s.symbolSize, s.data.map((x) => x[1])]), lone: r.lone.length, rows: r.table.rows.map((x) => x.slice(1)), grid: [r.o.grid].flat().map((x) => [x.left, x.right])[0]});""")
    assert out["legend"] == ["空調 kWh（左）", "照明 °C（右）", "插座 %（右）"]
    assert out["series"] == [["bar", False, 6, [10, 12, 9]], ["line", False, 6, [25, 26, 27]], ["line", False, 6, [60, 61, 62]]]
    assert out["lone"] == 0 and out["rows"][0] == [10, 25, 60] and out["grid"] == [58, 58]


# ---------------------------------------------------------------- 圖例名稱
def test_names_reach_legend_tip_table_and_csv():
    out = _vm("""
      const names = ['冰機 <b>"大"</b>, 1 號', '=1+1', '=1+1'], pts = ['a', 'b', 'c'].map((c, i) => ({key: c + ':power_kw', side: 'L', name: names[i]}));
      const r = await run({points: pts}, {'a:power_kw': [1, 2, 3], 'b:power_kw': [4, 5, 6], 'c:power_kw': [7, 8, 9]});
      say({legend: r.legend, tip: r.o.tooltip.formatter([{axisValue: (t0 + 60 + 28800) * 1000}]), head: r.table.head});""")
    assert out["legend"][0] == '冰機 <b>"大"</b>, 1 號 kW（左）'
    assert len(set(out["legend"])) == 3 and out["legend"][1].startswith("=1+1")                 # 同名自動加編號
    assert "<b>\"大" not in out["tip"] and "冰機 &#60;b&#62;" in out["tip"]
    assert out["head"][1].startswith('冰機 <b>"大"</b>, 1 號')
    assert not str(safe("=1+1（kW）")).startswith("=")


# ---------------------------------------------------------------- 資料點
def test_dot_sizes_at_the_edges():
    out = _vm("say([20, 8, 7.99, 4, 3.99, 0.5].map(Plot.dotSize));")
    assert out == [7, 7, 4, 4, 0, 0]


def test_dots_only_when_asked_and_not_on_bars():
    out = _vm("""
      const n = 96, data = {'a:power_kw': Array(n).fill(5), 'b:energy_kwh': Array(n).fill(2)}, pts = [{key: 'a:power_kw', style: 'curve'}, {key: 'b:energy_kwh', style: 'bar'}];
      const show = async (o, c) => { const r = await run({points: pts, ...o}, data, c); return {dots: r.lines.map((s) => !!s.showSymbol), size: r.lines[0].symbolSize, sym: r.lines[0].symbol, note: r.note.includes('資料點太密')}; };
      const dense = {'a:power_kw': Array(288).fill(5), 'b:energy_kwh': Array(288).fill(2)};
      const tight = await run({points: pts, dots: true}, dense, {bk: 300}), tight0 = await run({points: pts}, dense, {bk: 300}), zoomed = await run({points: pts.slice(0, 1), dots: true}, dense, {bk: 300, range: [t0, t0 + 7200]});
      say({off: await show({}), on: await show({dots: true}), safe: await show({dots: true}, {safe: true}), tight: [tight.lines[0].showSymbol, tight.note], tight0: tight0.note, zoomed: [zoomed.lines[0].showSymbol, zoomed.note.includes('太密')]});""")
    assert out["off"]["dots"] == [False, False] and out["on"]["dots"] == [True, False]
    assert out["on"]["size"] == 4 and out["on"]["sym"] == "emptyCircle" and out["safe"]["sym"] != "emptyCircle"
    assert out["on"]["note"] is False
    assert out["tight"][0] is False and "資料點太密，沒有畫出來" in out["tight"][1] and "太密" not in out["tight0"]
    assert out["zoomed"] == [True, False]


@pytest.mark.parametrize("dots", ["false", "true"])
def test_a_single_reading_between_gaps_is_always_drawn(dots):
    out = _vm(f"""
      const v = Array(300).fill(null); v[10] = 7; v[20] = 0; v[21] = 1; v[50] = 9; v[299] = 3;
      const line = await run({{points: [{{key: 'a:power_kw'}}], dots: {dots}}}, {{'a:power_kw': v}}, {{bk: 288}});
      const bar = await run({{points: [{{key: 'a:energy_kwh', style: 'bar'}}], dots: {dots}}}, {{'a:energy_kwh': v}}, {{bk: 288}});
      const full = await run({{points: [{{key: 'a:power_kw'}}], dots: {dots}}}, {{'a:power_kw': Array(300).fill(5)}}, {{bk: 288}});
      say({{alone: Plot.alone([[1, null], [2, 0], [3, null], [4, 1], [5, 2]]).map((x) => x[0]), count: line.lone.length, pts: line.lone[0]?.data, name: line.lone[0]?.name, tip: line.lone[0]?.tooltip?.show, legend: line.legend, bar: bar.lone.length, none: full.lone.length, t0}});""")
    assert out["alone"] == [2]
    assert out["count"] == 1 and out["name"] == out["legend"][0] and out["tip"] is False
    assert out["pts"] == [[(out["t0"] + i * 288 + 28800) * 1000, v] for i, v in ((10, 7), (50, 9), (299, 3))]
    assert out["bar"] == 0 and out["none"] == 0


def test_legend_names_follow_source_and_never_duplicate():
    """4.A3 表格 6 格 + 三個同名，名稱都不重複。"""
    out = _vm("""
      ctx._own = {'b:pf': '主盤功因', 'a:voltage_a': '主盤', 'a:voltage_b': '主盤', 'b:power_kw': '分路', 'c:power_kw': '分路'};
      const r1 = await run({points: [
        {key: 'a:pf', side: 'L', name: '總功因'},
        {key: 'b:pf', side: 'L'},
        {key: 'c:pf', side: 'L'},
      ]}, {'a:pf': [0.95, 0.96], 'b:pf': [0.91, 0.92], 'c:pf': [0.93, 0.94]});
      const r2 = await run({points: [
        {key: 'a:power_kw', side: 'L', name: '冰機'},
        {key: 'b:power_kw', side: 'L', name: '冰機'},
        {key: 'c:power_kw', side: 'L', name: '冰機'},
      ]}, {'a:power_kw': [1, 2], 'b:power_kw': [3, 4], 'c:power_kw': [5, 6]});
      const r3 = await run({points: [
        {key: 'a:voltage_a', side: 'L'},
        {key: 'a:voltage_b', side: 'L'},
        {key: 'b:power_kw', side: 'R'},
        {key: 'c:power_kw', side: 'R'},
      ]}, {'a:voltage_a': [220, 221], 'a:voltage_b': [222, 223], 'b:power_kw': [10, 11], 'c:power_kw': [12, 13]});
      ctx._own = {};
      const r4 = await run({points: [
        {key: 'a:voltage_a', side: 'L'},
        {key: 'a:voltage_b', side: 'L'},
      ]}, {'a:voltage_a': [220, 221], 'a:voltage_b': [222, 223]});
      say({r1: r1.legend, r1h: r1.table.head.slice(1), r2: r2.legend, r2h: r2.table.head.slice(1), r3: r3.legend, r4: r4.legend});""")
    assert out["r1"] == ["總功因（左）", "主盤功因（左）", "插座 功因（左）"]
    assert out["r1h"] == ["總功因", "主盤功因", "插座 功因"]
    assert out["r2"] == ["冰機 kW（左）", "冰機 kW（左） 2", "冰機 kW（左） 3"]
    assert out["r2h"] == ["冰機（kW）", "冰機 2（kW）", "冰機 3（kW）"]
    assert out["r3"] == ["主盤 R 相電壓 V（左）", "主盤 S 相電壓 V（左）", "分路 有效功率 kW（右）", "分路 有效功率 kW（右） 2"]
    assert out["r4"] == ["空調 R 相電壓 V（左）", "空調 S 相電壓 V（左）"]


@pytest.mark.parametrize("pts", [
    [{"key": "a:power_kw", "side": "L", "name": "冰機"}, {"key": "b:power_kw", "side": "R", "name": "冰機"}],
    [{"key": "a:voltage_a", "side": "L", "name": "冰機"}, {"key": "b:voltage_b", "side": "R", "name": "冰機"}],
    [{"key": "a:pf", "side": "L", "name": "總功因"}, {"key": "b:pf", "side": "R", "name": "總功因"}],
    [{"key": "a:power_kw", "side": "L", "name": "冰機"}, {"key": "b:power_kw", "side": "L", "name": "冰機"}, {"key": "c:power_kw", "side": "L", "name": "冰機 2"}],
    [{"key": "a:power_kw", "side": "L", "name": "冰機", "agg": "max"}, {"key": "a:power_kw", "side": "R", "name": "冰機", "agg": "max"}],
])
def test_duplicate_names_stay_unique_across_legend_table_and_tooltip(pts):
    """第 1 輪審查必改 1：同名儀表不分左右軸，圖例、表格／CSV／Excel 欄名與滑鼠提示皆不重複。"""
    keys = sorted({p["key"] for p in pts})
    data = {k: [i + 1, i + 2] for i, k in enumerate(keys)}
    out = _vm(f"""
      const r = await run({{points: {json.dumps(pts, ensure_ascii=False)}}}, {json.dumps(data)});
      const tip = r.o.tooltip.formatter([{{axisValue: (t0 + 60 + 28800) * 1000}}]).split('<div>').slice(1).map((x) => x.replace(/<i [^>]*><\\/i>/, '').split('　')[0]);
      say({{legend: r.legend, head: r.table.head.slice(1), tip}});""")
    n = len(pts)
    assert len(set(out["legend"])) == n
    assert len(set(out["head"])) == n
    assert len(set(out["tip"])) == n


def test_tiny_manual_range_resets_to_auto_and_normal_range_converts():
    """4.A5：太小的範圍改回自動（雙邊和單邊），一般範圍和溫度 32°F → 0°C 照常換算。"""
    out = _vm("""
      const e = [{key: 'a:energy_kwh', side: 'L'}], ax1 = {L: {lo: 0, hi: 0.0005, name: '用電'}};
      const tiny = W.mixSetUnit(e, 0, 'gwh', ax1);
      const e2 = [{key: 'a:energy_kwh', side: 'L'}], ax2 = {L: {hi: 0.0005}};
      const oneHi = W.mixSetUnit(e2, 0, 'gwh', ax2);
      const e3 = [{key: 'a:energy_kwh', side: 'L'}], ax3 = {L: {lo: 0.0005}};
      const oneLo = W.mixSetUnit(e3, 0, 'gwh', ax3);
      const e4 = [{key: 'a:energy_kwh', side: 'L'}], ax4 = {L: {lo: 0, hi: 1500}};
      const ok = W.mixSetUnit(e4, 0, 'mwh', ax4);
      const t = [{key: 'a:temp_c', side: 'R', unit: 'f'}], axT = {R: {lo: 32, hi: 86}};
      const temp = W.mixSetUnit(t, 0, '', axT);
      say({tiny, ax1, oneHi, ax2, oneLo, ax3, ok, ax4, temp, axT});""")
    assert out["tiny"]["range"] == "auto" and out["ax1"] == {"L": {"name": "用電"}}
    assert out["oneHi"]["range"] == "auto" and out["ax2"] == {"L": {}}
    assert out["oneLo"]["range"] == "auto" and out["ax3"] == {"L": {}}
    assert out["ok"]["range"] == "moved" and out["ax4"] == {"L": {"lo": 0, "hi": 1.5}}
    assert out["temp"]["range"] == "moved" and out["axT"] == {"R": {"lo": 0, "hi": 30}}


def test_range_recheck_tracks_each_kind_and_tiny_range_clears_inputs():
    """4.A4 + 4.A5（boards.js）：每一邊記一組未確認的量；移走後改的提醒仍在，全部移走、改範圍或回到自動才消失；太小範圍改回自動並清空輸入欄。"""
    s = (WEB / "boards.js").read_text(encoding="utf-8")
    i = s.index("  function pruneRecheck(")
    src = s[i:s.index("  // 多久一筆", i)]
    out = _vm("""
      const mk = (tag = 'div', ds = {}) => {
        const kids = new Map(), all = new Map();
        const o = {tag, dataset: {...ds}, value: '', textContent: '', innerHTML: '', placeholder: '', hidden: false, scrollTop: 0,
          setAttribute() {}, focus() {}, contains: () => false, append() {},
          querySelector: (q) => kids.get(q) || (kids.set(q, mk(q)), kids.get(q)),
          querySelectorAll: (q) => all.get(q) || [],
          closest: (q) => o._up?.[q] || null, _kids: kids, _all: all, _up: {}};
        return o;
      };
      const form = mk('form'), dlg = mk('dialog');
      dlg._kids.set('[data-stop]', mk('span'));
      const makeField = (html) => {
        const b = mk('fieldset'); b._up.form = form; b._up.dialog = dlg;
        if (html.includes('f-axes')) {
          const axNodes = ['L', 'R'].map((side) => {
            const x = mk('div', {ax: side}), lo = mk('input', {k: 'lo'}), hi = mk('input', {k: 'hi'}), nm = mk('input', {k: 'name'});
            lo._up['[data-ax]'] = hi._up['[data-ax]'] = nm._up['[data-ax]'] = x;
            x._kids.set('[data-use]', mk('span')); x._kids.set('[data-err]', mk('p')); x._kids.set('[data-k=name]', nm);
            x._all.set('input[type=number]', [lo, hi]);
            return x;
          });
          b._all.set('[data-ax]', axNodes);
          axNodes.forEach((x) => b._all.set(`[data-ax=${x.dataset.ax}] input[type=number]`, x._all.get('input[type=number]')));
          form._kids.set('.f-axes', b);
        } else form._kids.set('.f-meters', b);
        return b;
      };
      const {esc, ownName, qOf, Theme, document} = ctx, histOf = (q) => ({...SITE.quantities[q], k: 1});
      const el = makeField, STYLES = W.STYLES, AGGS = W.AGGS, HEX = W.HEX, CURVE_NOTE = '', pointTag = () => '', srcList = () => [];
      """ + src + """
      const d = {opts: {points: [{key: 'a:energy_kwh', side: 'L', slot: 0}, {key: 'a:power_kw', side: 'L', slot: 1}], ax: {L: {lo: 0, hi: 1000}}},
        look: () => ({eight: () => eight}), recheck: {L: new Set(), R: new Set()}};
      const mf = metersField({k: 'points', n: '儀表', max: 8}, d, () => {}, () => {});
      const af = axesField({k: 'ax', n: 'Y 軸'}, d, () => {});
      const notes = () => { af.model(); return af.querySelector('.m-notes').innerHTML; };
      const chUnit = (idx, val) => { const row = {dataset: {i: String(idx)}}; mf.querySelector('.m-rows').onchange({target: {id: 'u', value: val, dataset: {unit: ''}, closest: () => row}}); };
      const rm = (idx) => { const row = {dataset: {i: String(idx)}}, b = {dataset: {rm: ''}, closest: (q) => q === 'button' ? b : row}; mf.querySelector('.m-rows').onclick({target: {closest: (q) => q === 'button' ? b : row}}); };
      chUnit(0, 'mwh'); const n1 = notes();
      chUnit(1, 'mw'); const n2 = notes();
      rm(1); const afterRmPower = notes();
      rm(0); const afterRmEnergy = notes();
      // 改範圍後消失
      d.opts.points.push({key: 'a:energy_kwh', side: 'L', slot: 0}, {key: 'a:power_kw', side: 'L', slot: 1});
      chUnit(0, 'mwh'); const beforeEdit = notes();
      const hiIn = af._all.get('[data-ax]')[0]._all.get('input[type=number]')[1]; hiIn.value = '500'; af.oninput({target: hiIn});
      const afterEdit = notes();
      // 按「回到自動範圍」後消失
      chUnit(0, 'gwh'); const beforeAuto = notes();
      af.querySelector('.m-notes').onclick({target: {dataset: {w: '0'}}});
      const afterAutoBtn = [notes(), d.opts.ax.L];
      // A5：單一量極小範圍換 GWh → 改回自動、提示文字、清空輸入欄
      d.opts.points.splice(0, d.opts.points.length, {key: 'a:energy_kwh', side: 'L', slot: 0});
      d.opts.ax.L = {lo: 0, hi: 0.0005}; af.sync();
      chUnit(0, 'gwh');
      const saidA5 = mf.querySelector('[data-said]').textContent;
      const inputsA5 = af._all.get('[data-ax]')[0]._all.get('input[type=number]').map((x) => x.value);
      mf.stop();
      say({n1: n1.split('m-note').length - 1, n2: n2.split('m-note').length - 1, afterRmPower: afterRmPower.includes('請確認'), afterRmEnergy: afterRmEnergy === '',
           beforeEdit: beforeEdit.includes('請確認'), afterEdit: afterEdit === '', beforeAuto: beforeAuto.includes('請確認'), afterAutoBtn, saidA5, inputsA5, axL: d.opts.ax.L});""")
    assert out["n1"] == 1 and out["n2"] == 1                       # 同一邊只顯示一則提醒
    assert out["afterRmPower"] is True and out["afterRmEnergy"] is True
    assert out["beforeEdit"] is True and out["afterEdit"] is True
    assert out["beforeAuto"] is True and out["afterAutoBtn"] == ["", {}]
    assert "主軸的範圍換算後太小，改回自動" in out["saidA5"] and out["inputsA5"] == ["", ""] and out["axL"] == {}


# ---------------------------------------------------------------- 存檔
def _mixed(*points, **opts):
    return Widget.model_validate({"id": "w1", "type": "mixed", "x": 0, "y": 0, "w": 6, "h": 6, "opts": {"points": list(points), **opts}}).opts


def test_saving_keeps_good_settings_and_drops_bad_ones():
    o = _mixed({"key": "a:energy_kwh", "name": "  冰機   用電 ", "unit": "mwh"}, {"key": "total:power_kw", "name": "名" * 40, "unit": "mw"}, dots=True)
    assert o["dots"] is True and [(p["name"], p["unit"]) for p in o["points"]] == [("冰機 用電", "mwh"), ("名" * 40, "mw")]
    bad = _mixed({"key": "a:energy_kwh", "name": "名" * 41, "unit": "gj"}, {"key": "a:temp_c", "name": 5, "unit": ["f"]}, {"key": "a:humidity_pct", "name": " ", "unit": "ratio"},
                 {"key": "a:energy_kwh", "unit": "kwh"}, {"key": "a:nope", "unit": "mwh"}, dots="yes")
    assert "dots" not in bad and len(bad["points"]) == 5
    assert all("name" not in p and "unit" not in p for p in bad["points"])


def test_settings_survive_save_copy_and_reload(tmp_path):
    site = _site()
    st = _open(tmp_path / "b.db")
    pts = [{"key": "a:energy_kwh", "style": "bar", "side": "L", "slot": 0, "name": "冰機用電", "unit": "mwh"}]
    try:
        client = TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"})
        b = client.get("/api/dashboards").json()["boards"][0]
        b["widgets"].append({"id": "wmix", "type": "mixed", "x": 0, "y": 20, "w": 6, "h": 6, "opts": {"points": pts, "dots": True}})
        assert client.post("/api/dashboards/save", json=b).status_code == 200
        got = next(w for w in client.get("/api/dashboards").json()["boards"][0]["widgets"] if w["id"] == "wmix")["opts"]
        assert got["points"] == pts and got["dots"] is True
    finally:
        st.close()
