"""v0.24.0 綜合圖改進：從樹加入儀表（任務單 2026-12-30 第 4.1、7 節）。用 node 跑真的 names、tree、pick、boards。"""
import json

import pytest

from tests.test_places_ui import BASE, js
from tests.test_widgets_layout import WEB, _run_node

SITE = """
globalThis.addEventListener ||= () => {}; const api = async () => ({}), nf = String, kwh = String;
const c = (id, name, spot, quantities, more = {}) => ({id, name, spot, quantities, role: 'branch', category: '空調', ...more});
let SITE = {places: ['loc.A', 'loc.A/2F'], equips: ['eq.冰水'], boards: {LP: '照明盤'}, board_tags: {LP: 'PNL-1'},
  quantities: {current_a: {name: '電流', unit: 'A'}, power_kw: {name: '有效功率', unit: 'kW'}, energy_kwh: {name: '正向電能', unit: 'kWh', counter: true}, temp_c: {name: '溫度', unit: '°C'}, humidity_pct: {name: '相對濕度', unit: '%'}},
  circuits: [c('m1', '空調箱', ['A', '2F'], ['current_a', 'energy_kwh', 'power_kw'], {tag: 'AHU', equip: ['冰水'], labels: {power_kw: ['AHU.KW', '風車功率']}}), c('m2', '插座', ['A', '2F'], ['current_a', 'energy_kwh']),
    c('x1', '未查盤', ['A', '2F'], ['power_kw'], {loose: true, check: '待確認'}), c('pv', '太陽能', ['A', '2F'], ['power_kw'], {role: 'info'}), c('t1', '室外', ['屋頂'], ['humidity_pct', 'temp_c']),
    {id: 'v1', name: '合計一', role: 'virtual', quantities: ['power_kw']}]};
const n = (key, name, kind, parent) => ({key, name, kind, parent, kwh: 1, kw: 1, kw_miss: 0, prev_kwh: 1, have: 1, need: 1, rest_kwh: null, check: '', note: ''});
const place = {nodes: [n('total', '總用電', 'root', null), n('loc.A', 'A', 'place', 'total'), n('loc.A/2F', '2F', 'place', 'loc.A'), n('m1', '空調箱', 'circuit', 'loc.A/2F'), n('m2', '插座', 'circuit', 'loc.A/2F')]};
const feeder = {nodes: [n('total', '總用電', 'root', null), n('LP', '照明盤', 'board', 'total'), n('m1', '空調箱', 'circuit', 'LP'), n('m2', '插座', 'circuit', 'LP'), n('?', '上層待確認', 'loose', null), {...n('x1', '未查盤', 'circuit', '?'), check: '待確認'}]};
const all = (roots) => { const o = []; const w = (x) => { o.push(x); x.kids.forEach(w); }; roots.forEach(w); return o; }, keyOf = (r) => r.p ? r.p.key : r.n.key;
"""


def _pick(body: str, head: str = "") -> dict:
    return _run_node(BASE + js("names.js", "tree.js", "pick.js") + SITE + head + "\nconst out = {};\n" + body + "\nconsole.log(JSON.stringify(out));")


def test_build_does_not_depend_on_the_tree_page():
    """trBuild 指定看法時，不管用電階層頁停在哪裡，結果都一樣；用電階層頁本來的結果不變。"""
    out = _pick("""
      const flat = (N) => JSON.stringify([...N.values()].map((x) => [x.key, x.name, x.kind, x.parent, x.check, x.text, x.kids.map((k) => k.key)]));
      out.same = Object.entries({place, feeder, equip: {nodes: place.nodes.slice(0, 1)}}).map(([v, r]) => { TR.view = v; const page = flat(trBuild(r)); TR.view = v === 'place' ? 'feeder' : 'place'; return page === flat(trBuild(r, v)) && page !== flat(trBuild(r)); });""")
    assert out["same"] == [True, True, True]


def test_every_meter_sensor_and_virtual_point_is_somewhere():
    out = _pick("""
      out.place = all(Pick.build(place, 'place')).map((x) => x.key); out.feeder = all(Pick.build(feeder, 'feeder')).map((x) => x.key); out.equip = all(Pick.build({nodes: place.nodes.slice(0, 1)}, 'equip')).map((x) => x.key);
      out.tag = trTag(all(Pick.build(feeder, 'feeder')).find((x) => x.key === 'x1'));""")
    assert {"m1", "m2", "x1", "pv", "t1", "v1", "loc.屋頂"} <= set(out["place"]) and len(set(out["place"])) == len(out["place"])      # 不算用電的、上層待確認的、只有感測器的空間
    assert {"LP", "m1", "x1", "v1"} <= set(out["feeder"]) and "t1" not in out["feeder"]
    assert {"eq.冰水", "m1", "v1"} <= set(out["equip"])
    assert "上層待確認" in out["tag"]


def test_points_and_the_main_one():
    out = _pick("""
      const N = new Map(all([...Pick.build(place, 'place'), ...Pick.build(feeder, 'feeder')]).map((x) => [x.key, x])), p = (k) => Pick.points(N.get(k)).map((x) => [x.key, x.name]);
      out.m1 = p('m1'); out.a = p('loc.A'); out.board = p('LP'); out.total = p('total'); out.roof = p('loc.屋頂'); out.unknown = p('?'); out.group = p('*virtual');
      out.main = ['m1', 'm2', 't1', 'v1'].map((k) => Pick.main(circuitOf(k)));
      SITE.circuits.forEach((x) => { x.quantities = x.quantities.filter((q) => q !== 'power_kw'); }); out.noPower = p('loc.A');""")
    assert out["m1"] == [["m1:power_kw", "風車功率"], ["m1:energy_kwh", "正向電能"], ["m1:current_a", "電流"]]           # 功率、用電量排前面
    assert out["a"] == [["loc.A:power_kw", "合計功率"], ["loc.A:energy_kwh", "合計用電量"]]
    assert [x[0] for x in out["board"]] == ["LP:power_kw", "LP:energy_kwh"] and len(out["total"]) == 2                      # 沒有電表的盤也有合計
    assert out["roof"] == out["unknown"] == out["group"] == []
    assert out["main"] == ["m1:power_kw", "m2:energy_kwh", "t1:humidity_pct", "v1:power_kw"]                              # 功率 → 用電量 → 第一個
    assert [x[0] for x in out["noPower"]] == ["loc.A:energy_kwh"]


def test_only_open_parts_are_listed_and_search_finds_all_names():
    out = _pick("""
      const T = Pick.build(place, 'place'), show = (o) => Pick.rows(T, o).rows.map(keyOf);
      out.shut = show({}); out.open = show({open: new Set(['total', 'loc.A'])});
      out.byQuantity = show({text: '電流'}); out.byTag = show({text: 'ahu.kw'}); out.byName = show({text: '風車'}); out.byMeter = show({text: '空調箱'}); out.byPlace = show({text: '2f'}); out.sum = show({text: '合計功率'}); out.none = show({text: 'zzz'});""")
    assert out["shut"] == ["total", "*virtual"]
    assert out["open"] == ["total", "total:power_kw", "total:energy_kwh", "loc.屋頂", "loc.A", "loc.A:power_kw", "loc.A:energy_kwh", "loc.A/2F", "*virtual"]
    assert out["byQuantity"][:3] == ["total", "loc.A", "loc.A/2F"] and sorted(out["byQuantity"][3:]) == ["m1", "m1:current_a", "m2", "m2:current_a"]
    assert out["byTag"][-1] == out["byName"][-1] == "m1:power_kw"
    assert out["byMeter"][-1] == "m1" and out["byPlace"][-1] == "loc.A/2F"           # 自己就符合的，底下照平常收著
    assert "loc.A:power_kw" in out["sum"] and out["none"] == []


def test_search_stops_at_100_and_says_how_many_are_left():
    out = _pick("""
      const Q = Object.fromEntries([...Array(20)].map((_, i) => ['q' + i, {name: '讀值' + i, unit: ''}])); SITE.quantities = {...SITE.quantities, ...Q};
      SITE.circuits = [...Array(120)].map((_, i) => c('c' + i, '電表 ' + i, ['A', '2F'], Object.keys(Q))); const T = Pick.build({nodes: place.nodes.slice(0, 3)}, 'place');
      const t0 = Date.now(), r = Pick.rows(T, {text: '讀值'}); for (let i = 0; i < 20; i++) Pick.rows(T, {text: '讀值' + i}); out.ms = (Date.now() - t0) / 21;
      out.points = r.rows.filter((x) => x.p).length; out.cut = r.cut; out.meters = r.rows.filter((x) => !x.p && x.d === 3).length; out.exact = Pick.rows(T, {text: 'c7:q3'}).cut;""")
    assert out["points"] == 100 and out["cut"] == 2300 and out["meters"] == 5        # 2,400 個點位；沒列出點位的電表也不多列
    assert out["exact"] == 0 and out["ms"] < 100


def test_expanding_the_100th_matched_meter_still_lists_its_points():
    """4.A1：剛好 100 顆和 101 顆符合時，展開第 100 顆看得到點位；第 101 顆不列且 cut 正確。"""
    out = _pick("""
      const run = (n, open) => {
        SITE.circuits = [...Array(n)].map((_, i) => c('c' + i, '電表 ' + i, ['A', '2F'], ['power_kw', 'energy_kwh']));
        const T = Pick.build({nodes: place.nodes.slice(0, 3)}, 'place'), r = Pick.rows(T, {text: '電表', open: new Set(open)});
        return {m99: r.rows.some((x) => !x.p && x.n.key === 'c99'), p99: r.rows.filter((x) => x.p && x.n.key === 'c99').map((x) => x.p.key),
                m100: r.rows.some((x) => !x.p && x.n.key === 'c100'), p100: r.rows.filter((x) => x.p && x.n.key === 'c100').length, cut: r.cut};
      };
      out.a100 = run(100, ['c99']); out.a101 = run(101, ['c99', 'c100']);""")
    assert out["a100"] == {"m99": True, "p99": ["c99:power_kw", "c99:energy_kwh"], "m100": False, "p100": 0, "cut": 0}
    assert out["a101"] == {"m99": True, "p99": ["c99:power_kw", "c99:energy_kwh"], "m100": False, "p100": 0, "cut": 1}


DRAG = """
const on = {}; globalThis.addEventListener = (k, f) => { (on[k] ||= new Set()).add(f); }; globalThis.removeEventListener = (k, f) => { on[k]?.delete(f); };
const fire = (k, e = {}) => { const ev = {stopped: 0, preventDefault() { this.stopped++; }, stopPropagation() { this.stopped++; }, buttons: 1, ...e}; [...(on[k] || [])].forEach((f) => f(ev)); return ev; };
const cls = () => ({s: new Set(), add(...x) { x.forEach((y) => this.s.add(y)); }, remove(...x) { x.forEach((y) => this.s.delete(y)); }, toggle(x, v) { v ? this.s.add(x) : this.s.delete(x); }});
const chartBox = {id: 'chart', classList: cls(), contains: (x) => x === 'inside'}; let ghosts = 0, drops = 0, under = 'inside';
document.elementFromPoint = () => under; document.createElement = () => ({innerHTML: '', content: {firstElementChild: {style: {}, remove() { ghosts--; }}}});
const layer = {append() { ghosts++; }}, start = (e = {}) => Pick.drag({pointerType: 'mouse', button: 0, clientX: 0, clientY: 0, ...e}, {name: 'x', layer, zones: () => [chartBox], drop: () => { drops++; }});
const left = () => Object.entries(on).filter(([k]) => k !== 'click').reduce((n, [, s]) => n + s.size, 0), go = () => { start(); fire('pointermove', {clientX: 40, clientY: 40}); };
const state = () => { const r = [drops, ghosts, chartBox.classList.s.size, left()]; drops = 0; return r; };
"""


def test_dropping_on_the_chart_adds_and_everything_else_cancels():
    # 每個結果：[加入幾次, 還留著的拖曳影子, 還亮著的區域, 還沒拿掉的事件]
    out = _pick("""
      go(); out.lit = [...chartBox.classList.s]; fire('pointerup', {clientX: 40, clientY: 40}); out.drop = state();
      start(); fire('pointermove', {clientX: 3, clientY: 3}); fire('pointerup'); out.click = state();
      go(); const e = fire('keydown', {key: 'Escape'}); out.esc = [e.stopped, ...state()]; fire('pointerup'); out.escUp = state();
      go(); under = 'outside'; fire('pointermove', {clientX: 80, clientY: 80}); out.away = [...chartBox.classList.s]; fire('pointerup'); under = 'inside'; out.outside = state();
      go(); fire('blur'); fire('pointerup'); out.blur = state(); go(); fire('pointercancel'); out.cancel = state();
      go(); fire('pointermove', {clientX: 50, clientY: 50, buttons: 0}); fire('pointerup'); out.released = state();
      start({pointerType: 'touch'}); out.touch = state(); start({button: 2}); out.right = state();
      start(); out.escIdle = fire('keydown', {key: 'Escape'}).stopped; fire('pointerup'); state();""", DRAG)
    assert sorted(out["lit"]) == ["pk-drop", "pk-over"] and out["away"] == ["pk-drop"]
    assert out["drop"] == [1, 0, 0, 0]
    assert out["esc"] == [2, 0, 0, 0, 0]                       # Esc 擋下來，不會連設定視窗一起關掉
    for k in ("click", "escUp", "outside", "blur", "cancel", "released", "touch", "right"):
        assert out[k] == [0, 0, 0, 0], k
    assert out["escIdle"] == 0                                  # 還沒開始拖時，Esc 照平常關視窗


def _boards_fn():
    s = (WEB / "boards.js").read_text(encoding="utf-8")
    i = s.index("  function metersField(")
    return s[i:s.index("  // 主軸、副軸的標題和範圍", i)]


def test_adding_from_the_tree_uses_the_same_rules_as_the_list():
    """直接執行 metersField：從樹加入的軸、呈現方式、顏色和單位，和「依類型」勾選的一樣；重複和滿 8 個不能再加。"""
    body = """
      let made, uiEl; const node = () => ({hidden: false, value: '', textContent: '', innerHTML: '', dataset: {}, scrollTop: 0, setAttribute() {}, focus() {}, contains: () => false, append() {}, querySelectorAll: () => [], querySelector: () => null});
      const field = () => { const m = {}; const box = {querySelector: (s) => m[s] ||= node(), querySelectorAll: () => [], closest: () => null}; uiEl = m; return box; };
      const el = field, STYLES = Widgets.STYLES, AGGS = Widgets.AGGS, HEX = Widgets.HEX, W = Widgets, CURVE_NOTE = '', srcList = (q) => SITE.circuits.filter((x) => x.quantities.includes(q)).map((x) => [x.id, x.name, '']);
      Pick.make = (o) => { made = o; return {load() {}, redraw() {}, stop() {}}; };
      """ + _boards_fn() + """
      const d = () => ({opts: {points: []}, look: () => ({eight: () => Array(8).fill('#2685ff')})}), a = d(), b = d(), keys = %s;
      const A = metersField({k: 'points', n: '儀表', max: 8}, a, () => {}, () => {}); A.dock({append() {}}, true); const uiA = uiEl;
      metersField({k: 'points', n: '儀表', max: 8}, b, () => {}, () => {}); const uiB = uiEl;
      keys.forEach((k) => { made.add(k, false); uiB['.m-list'].onchange({target: {value: k, checked: true}}); });
      out.same = JSON.stringify(a.opts.points) === JSON.stringify(b.opts.points); out.first = a.opts.points.slice(0, 3); out.n = a.opts.points.length;
      made.add('m1:power_kw', true); out.dup = uiA['[data-said]'].textContent; out.has = [made.has('m1:power_kw'), made.has('m2:power_kw')];
      const more = d(); metersField({k: 'points', n: '儀表', max: 8}, more, () => {}, () => {}).dock({append() {}}, true); const uiM = uiEl;
      made.add('m1:power_kw', true); out.meter = uiM['[data-said]'].textContent; made.add('total:energy_kwh', false); out.sum = uiM['[data-said]'].textContent;
      ['m1:energy_kwh', 'm2:energy_kwh', 'm1:current_a', 'm2:current_a', 't1:temp_c', 't1:humidity_pct'].forEach((k) => made.add(k)); out.full = [more.opts.points.length, made.full()];
      made.add('x1:power_kw'); out.over = [more.opts.points.length, uiM['[data-said]'].textContent]; A.stop(); setTimeout(() => process.exit(0), 50);""" % json.dumps([f"m1:{q}" for q in ("power_kw", "energy_kwh", "current_a")] + ["t1:temp_c"])
    head = ("const localStorage = {getItem: () => null, setItem() {}}, getComputedStyle = () => ({getPropertyValue: () => '#131c2e'}), numbered = (x) => x, nowS = () => 0, clearPlots = () => {}; document.documentElement = {dataset: {}}; document.querySelectorAll = () => [];"
            + js("theme.js", "zoom.js", "plot.js", "widgets.js"))
    out = _pick(body, head)
    assert out["same"] and out["n"] == 4 and out["has"] == [True, False]
    assert out["first"][0]["side"] == "L" and out["first"][1]["style"] == "bar"
    assert "已經在圖裡" in out["dup"]
    assert "風車功率" in out["meter"] and "主軸（左）" in out["meter"] and "展開後再加" in out["meter"]
    assert "「總用電」的合計用電量" in out["sum"] and "展開" not in out["sum"]
    assert out["full"] == [8, True] and out["over"][0] == 8 and "已選滿 8 個，移除一個才能再加" in out["over"][1]


@pytest.mark.parametrize("name", ["tree.js", "names.js", "app.js"])
def test_picker_loads_after_what_it_uses(name):
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert html.index(f'src="{name}"') < html.index('src="pick.js"') < html.index('src="boards.js"')
