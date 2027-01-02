"""畫面上的樹、依空間或設備找點位、設定精靈的上層選單（任務單 J 4.3）。用 node 跑真的前端程式。"""
import json
import re

from tests.test_widgets_layout import WEB, _run_node


def js(*names):
    return "\n".join((WEB / n).read_text(encoding="utf-8").replace("'use strict';", "") for n in names)


def line(name, start):
    return next(x for x in (WEB / name).read_text(encoding="utf-8").splitlines() if x.startswith(start))


BASE = "\n".join(["const document = {addEventListener() {}}, PAGES = {}, ME = {}, DAY = 86400;", *(line("app.js", x) for x in ("const esc", "const isGroup", "const isSpot", "const groupName", "const qOf", "const label")),
                  *(x for x in (WEB / "app.js").read_text(encoding="utf-8").splitlines() + (WEB / "analysis.js").read_text(encoding="utf-8").splitlines() if re.match(r"const circuitOf\b", x))])
SITE = """
const c = (id, name, spot, more = {}) => ({id, name, spot, quantities: ['power_kw', 'energy_kwh'], role: 'branch', category: '照明', ...more});
let SITE = {places: ['loc.A 棟', 'loc.A 棟/3F'], equips: ['eq.冰水系統'], boards: {LP: '照明盤'}, board_tags: {LP: 'PNL-1'}, quantities: {power_kw: {name: '有效功率'}, energy_kwh: {name: '度數', counter: true}, temp_c: {name: '溫度'}},
  circuits: [c('c1', '走廊燈', ['A 棟', '3F']), c('c2', '主機', ['A 棟', 'B1F', '機房'], {equip: ['冰水系統', '1 號'], tag: 'CH1', labels: {power_kw: ['CH1.KW', '主機功率']}}),
    c('t1', '出水溫度', ['A 棟', 'B1F', '機房'], {quantities: ['temp_c'], equip: ['冰水系統', '1 號'], role: 'info'}), c('x1', '不明', ['A 棟', '10F'], {loose: true, role: 'sub'}), c('v1', '算的', null, {role: 'virtual'}), c('r1', '水塔', ['A 棟', 'RF'])]};
"""


def test_names_and_finding_points_by_place():
    got = _run_node(BASE + js("names.js") + SITE + """
const ok = (q) => q !== 'energy_kwh';
console.log(JSON.stringify({floors: ['1F', 'B2F', '3F', 'RF', '10F', 'B1F', '機房'].sort(byFloor), list: spotList('spot'), tree: spotList('equip'),
  at: pointsAt('spot', 'A 棟/B1F', ok), equip: pointsAt('equip', '冰水系統', ok), high: pointsAt('spot', 'A 棟/3F', ok),
  tags: ['c1:power_kw', 'c2:power_kw', 'c2:energy_kwh', 'v1:power_kw', 'loc.A 棟:power_kw'].map(pointTag), names: ['c1:power_kw', 'c2:power_kw'].map(fullName), board: tagOf('LP')}));""")
    assert got["floors"] == ["RF", "10F", "3F", "1F", "B1F", "B2F", "機房"]
    assert [x[0] for x in got["list"]] == ["A 棟", "A 棟/RF", "A 棟/10F", "A 棟/3F", "A 棟/B1F", "A 棟/B1F/機房"] and got["list"][-1][2] == 2
    assert [x[0] for x in got["tree"]] == ["冰水系統", "冰水系統/1 號"]
    assert [x[:2] for x in got["at"]] == [["c2:power_kw", "主機功率"], ["t1:temp_c", "出水溫度 溫度"]] and "CH1.KW" in got["at"][0][2]
    assert [x[0] for x in got["equip"]] == ["eq.冰水系統:power_kw", "c2:power_kw", "t1:temp_c"]            # 有合計的地方先列合計
    assert [x[0] for x in got["high"]] == ["loc.A 棟/3F:power_kw", "c1:power_kw"]
    assert got["tags"] == ["c1:power_kw", "CH1.KW", "CH1:energy_kwh", "", ""] and got["names"] == ["走廊燈 有效功率", "主機功率"] and got["board"] == "PNL-1"


def test_the_place_tree_keeps_sensors_and_unknown_meters():
    got = _run_node(BASE + js("names.js", "tree.js") + SITE + """
const n = (key, name, kind, parent, kwh) => ({key, name, kind, parent, kwh, kw: 1, kw_miss: 0, prev_kwh: 1, have: 1, need: 1, rest_kwh: null, check: '', note: ''});
const r = {nodes: [n('total', '總用電', 'total', null, 100), n('loc.A 棟', 'A 棟', 'place', 'total', 60), n('loc.A 棟/3F', '3F', 'place', 'loc.A 棟', 20), n('loc.A 棟/3F/照明', '照明', 'place', 'loc.A 棟/3F', 20), n('c1', '走廊燈', 'circuit', 'loc.A 棟/3F/照明', 20)]};
const N = trBuild(r), kids = (k) => N.get(k).kids.map((x) => x.key);
TR.view = 'equip'; const E = trBuild({nodes: [r.nodes[0]]});
console.log(JSON.stringify({top: kids('total'), a: kids('loc.A 棟'), f3: kids('loc.A 棟/3F'), b1: kids('loc.A 棟/B1F/機房'), x: [N.get('x1').check, N.get('x1').parent, N.get('x1').kwh], tag: N.get('t1').text.includes('t1:temp_c'), has: [...N.keys()].includes('loc.A 棟/3F/照明'), eq: E.get('eq.冰水系統/1 號').kids.map((x) => x.key), path: trPath(N, N.get('t1')).map((x) => x.name)}));""")
    assert got["top"] == ["loc.A 棟"] and got["a"] == ["loc.A 棟/RF", "loc.A 棟/10F", "loc.A 棟/3F", "loc.A 棟/B1F"]
    assert got["f3"] == ["c1"] and not got["has"]                                 # 伺服器多分的一層用途不列，電表直接掛在空間底下
    assert got["b1"] == ["t1"]                                                    # 只有感測器的空間也找得到
    assert got["x"] == ["待確認", "loc.A 棟/10F", None] and got["tag"]
    assert got["eq"] == ["t1"] and got["path"] == ["總用電", "A 棟", "B1F", "機房", "出水溫度"]


WIZ = """
const wzTpl = (d) => WZ.data.templates.find((t) => t.id === d.template) || {channels: 0}, wzMulti = (d) => wzTpl(d).channels > 0, wzOne = (d) => !wzMulti(d) && d.circuits ? d.circuits[0] : d;
const wsIs = (l) => !!l && l.protocol !== 'modbus-tcp', wsQ = (id) => ({power_kw: {media: ['電']}, water_m3: {media: ['水']}, temp_c: {media: []}})[id], wzOpt = () => '', wzNewId = (x) => x;
const WZ = {data: {checks: ['已確認', '推定', '待確認'], lines: [{id: 'A', protocol: 'modbus-tcp'}, {id: 'Q', protocol: 'mqtt'}], models: [], templates: [{id: 'one', channels: 0, media: ['電']}, {id: 'many', channels: 24, media: ['電']}],
  devices: [{id: 'M', line: 'A', template: 'one', name: '總表'}, {id: 'P', line: 'A', template: 'one', name: '泵', parent: 'N2', check: '推定', path: 'A/1F', area: 'A 1F'},
    {id: 'D', line: 'A', template: 'many', circuits: [{id: 'D-1', name: '燈', parent: 'P'}, {id: 'D-2', name: '插座', area: 'B 棟'}]},
    {id: 'q', line: 'Q', circuits: [{id: 'q', name: '水表', points: {water_m3: {}}}, {id: 'q-2', name: '小水表', points: {water_m3: {}, temp_c: {}}}, {id: 'q-3', name: '溫度', points: {temp_c: {}}}]}],
  nodes: [{id: 'N1', name: '低壓盤', parent: 'M'}, {id: 'N2', name: '動力盤', parent: 'N1'}]}};
"""


def test_the_parent_menu_in_the_wizard():
    got = _run_node(BASE + js("names.js", "wizard_place.js") + WIZ + """
const ids = (id) => wpUps(id).map((o) => o.id), dev = (i) => WZ.data.devices[i], out = {};
out.menu = {P: ids('P'), N1: ids('N1'), 'D-2': ids('D-2'), 'q-2': ids('q-2')};
out.sensor = wpAll().find((o) => o.id === 'q-3').media;
wpEdit(dev(1), 'place', 'A/2F'); out.path = [dev(1).path, dev(1).area]; wpEdit(dev(2).circuits[1], 'place', 'B 棟/3F'); out.area = [dev(2).circuits[1].path ?? null, dev(2).circuits[1].area];
out.other = wpEdit(dev(1), 'name', 'x');
wpSweep(); out.quiet = WZ.msg ?? null;
WZ.data.nodes = []; wpSweep(); out.boards = [dev(1).parent, dev(1).check, WZ.msg.text];                       // 兩個盤都刪掉：往上找到還在的總表
WZ.msg = null; WZ.data.devices.splice(1, 1); wpSweep(); out.meter = [WZ.data.devices[1].circuits[0].parent, WZ.msg.text];
WZ.data.devices.splice(0, 1); wpSweep(); out.none = WZ.data.devices[0].circuits[0].parent;
const x = {parent: 'M', check: '推定'}; wpEdit(x, 'parent', ''); out.clear = x;
console.log(JSON.stringify(out));""")
    assert got["menu"] == {"P": ["M", "D-2", "N1", "N2"], "N1": ["M", "D-2"], "D-2": ["M", "P", "D-1", "N1", "N2"], "q-2": ["q"]}      # 自己、自己底下的，和別種能源的都不能選
    assert got["sensor"] == [] and got["path"] == ["A/2F", "A/2F"] and got["area"] == [None, "B 棟/3F"] and got["other"] is False
    assert got["quiet"] is None and got["boards"][:2] == ["M", "推定"] and "1 個" in got["boards"][2]
    assert got["meter"][0] == "M" and "再上一層" in got["meter"][1] and got["none"] == "" and got["clear"] == {"parent": "", "check": ""}


def test_scripts_are_loaded_in_order():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    at = [html.index(f'src="{x}"') for x in ("app.js", "names.js", "tree.js", "widgets.js", "wizard_place.js", "wizard.js")]
    assert at == sorted(at) and "棟或區域" not in js("tree.js", "app.js")


OWN = """
document.querySelectorAll = () => []; let shown = 'setup', timer = 0; const view = {}, $ = (q) => q === '#view' ? view : null, nf = (v) => String(v), addEventListener = (n, f) => { on[n] = f; }, on = {}, post = async () => ({}), scrollTo = () => {};
"""
OWN_DATA = """
WZ.data = {site: {name: 'x'}, nodes: [], checks: [], models: [], templates: [{id: 'dpm-c530', name: '台達 DPM-C530', channels: 0, media: ['電']}], units: {volume: [{id: 'm3', name: 'm³', k: 1, add: 0}]}, quantities: [{id: 'water_m3', name: '累積水量', dim: 'volume', unit: 'm³', media: ['水']}],
  lines: [{id: 'A', name: '閘道', protocol: 'modbus-tcp', host: '10.0.0.1'}],
  devices: [{id: 'E', line: 'A', unit: 1, name: '電表', template: 'dpm-c530'}, {id: 'W', line: 'A', unit: 9, name: '水表', circuits: [{id: 'W', name: '水表', points: {water_m3: {address: 4, type: 'u32'}, run_hours: {address: 8, type: 'u16'}}}]}]};
const W = WZ.data.devices[1], s = W.circuits[0].points.water_m3;
const el = (k, value, q) => ({value, dataset: {k}, closest: (x) => ({'[data-line]': {dataset: {line: 'A'}}, '.wz-m': {dataset: {dev: 'W'}}, '[data-c]': {dataset: {c: q ? 'W' : ''}}, '[data-q]': q ? {dataset: {q}} : null})[x] ?? null});
"""


def test_modbus_devices_without_a_model_can_be_corrected_on_screen():
    """逐點填的 Modbus 設備：有型號的照原本的卡片，沒有型號的可以改站號、位址、型別、字組順序。改了就要重新試讀。"""
    got = _run_node(BASE + OWN + js("names.js", "wizard_sources.js", "wizard_place.js", "wizard_import.js", "wizard_grid.js", "wizard_model.js", "wizard.js") + SITE.replace("let SITE", "var SITE") + OWN_DATA + """
const html = wzMeters();
WZ.results = {W: {ok: true}};
wsEdit(el('reg', '12', 'water_m3')); const cleared = !WZ.results.W;
wsEdit(el('type', 'f32', 'water_m3')); wsEdit(el('word_order', 'CDAB', 'water_m3')); wsEdit(el('unit', '7'));
WZ.imp = {rows: null, map: null, notes: []}; wzDraw();
console.log(JSON.stringify({own: html.split('data-dev="W"')[1], cleared, s, unit: W.unit, pick: view.innerHTML}));""")
    assert 'data-k="reg"' in got["own"] and got["own"].count('data-k="word_order"') == 1               # 16 位元的沒有字組順序
    assert got["cleared"] and got["s"] == {"address": 12, "type": "f32", "word_order": "CDAB"} and got["unit"] == 7
    assert "把 Excel 或 CSV 拖到這裡" in got["pick"]


def test_reloading_half_way_through_an_import_is_stopped():
    got = _run_node(BASE + OWN + js("names.js", "wizard_sources.js", "wizard_place.js", "wizard_import.js", "wizard_grid.js", "wizard_model.js", "wizard.js") + SITE.replace("let SITE", "var SITE") + OWN_DATA + """
const n = () => { let x = 0; on.beforeunload({preventDefault() { x++; }}); return x; }, out = [n()];
WZ.imp = {rows: [], dirty: 1}; out.push(n()); WZ.imp = {rows: []}; out.push(n()); WZ.imp = null; WZ.undo = {lines: []}; out.push(n());
WZ.used = [{id: 'x', rev: 1}]; out.push(wzBody(false).drafts.length, wzMeters().includes('data-a="wi-open"'));      // 存檔時告訴主機哪份草稿用掉了；剛加入也能再匯入下一份
console.log(JSON.stringify(out));""")
    assert got == [0, 1, 0, 1, 1, True]                      # 草稿存好了就不必攔


def test_matching_columns_and_exporting_found_points():
    """一個欄位只能對一次；太大的檔案不送出去；找到的點位有勾選就只匯出勾選的。"""
    got = _run_node(BASE + OWN + js("names.js", "wizard_sources.js", "wizard_place.js", "wizard_import.js", "wizard_grid.js", "wizard_model.js", "wizard.js") + SITE.replace("let SITE", "var SITE") + OWN_DATA + """
const cols = [{i: 0, name: '甲', field: '站號', sample: []}, {i: 1, name: '乙', field: '', sample: []}];
WZ.imp = {notes: [], map: {sheets: ['a'], sheet: 0, row: 1, s: 'meter', cols, count: 1, must: {meter: []}, fields: {meter: ['站號']}}};
wiEdit({value: '站號', dataset: {wm: 'col', i: '1'}});
WZ.imp = {notes: []}; let asked = 0; globalThis.FileReader = class { constructor() { asked++; } }; wiFile({size: 5000001, name: 'a.xlsx'}); const said = WZ.msg.text;
const sent = []; globalThis.fetch = async (u, o) => { sent.push(JSON.parse(o.body)); return {ok: false, status: 400, json: async () => ({detail: 'x'})}; };
const l = WZ.data.lines[0], p = (name, on) => ({name, title: name, on, address: '10.0.0.5', spec: {object: 'analog-input,3'}, q: ''});
wsState(l).points = [p('甲', true), p('乙', false)]; wiFound(l); wsState(l).points = [p('甲', false), p('乙', false)]; wiFound(l);
console.log(JSON.stringify({cols: cols.map((c) => c.field), said, asked, sent: sent.map((x) => [x.kind, x.rows.length])}));""")
    assert got == {"cols": ["", "站號"], "said": got["said"], "asked": 0, "sent": [["found", 1], ["found", 2]]} and "5 MB" in got["said"]
