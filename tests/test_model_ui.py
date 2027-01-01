"""新增電表型號的畫面：用 node 跑真的 wizard_model.js，核對帶過去、選對的數字、存好後回到原本的地方。"""
import json
import re

from test_models import model, pm5560
from test_widgets_layout import WEB, _run_node

from meter_ems import intake, intake_file, models
from meter_ems import templates as T
from meter_ems import units as U
from meter_ems.quantities import QUANTITIES

M = "Modbus（閘道器或網路電表）"
ROWS = [{"s": "line", "n": 1, "v": {"連線名稱": "新閘道", "通訊格式": M, "IP 位址或網址": "10.0.0.9"}},
        *[{"s": "meter", "n": i, "v": {"連線": "新閘道", "站號": str(i), "型號": v, "迴路名稱": f"表{i}"}} for i, v in ((7, "PM5560"), (8, "PM5560"), (9, "別種"))]]
DATA = {"site": {}, "nodes": [], "lines": [{"id": "G", "name": "閘道", "protocol": "modbus-tcp", "host": "10.0.0.1"}, {"id": "Q", "name": "無線", "protocol": "mqtt"}],
        "devices": [{"id": "d1", "line": "G", "unit": 5, "name": "空調箱", "template": "dpm-c530"}],
        "templates": [{"id": "dpm-c530", "name": "台達 DPM-C530"}], "models": [], "intake": intake_file.forms(),
        "quantities": [{"id": q.id, "name": q.name, "unit": q.unit, "dim": q.dim, "group": q.group} for q in QUANTITIES.values() if q.id != "calc"],
        "units": {dim: [{"id": u.id, "name": u.name, "k": u.k, "add": u.add} for u in us.values()] for dim, us in U.UNITS.items() if len(us) > 1},
        "model": {"styles": intake.STYLES, "funcs": [[int(f[0]), f] for f in intake.FUNCS], "types": [[t, n] for n, t in intake.TYPES.items() if t]}}
PM = model()
SAVED = {"id": "m-pm5560", "name": "施耐德 PM5560", "used": [], "templates": [*DATA["templates"], {"id": "m-pm5560", "name": "施耐德 PM5560"}],
         "models": [{"id": "m-pm5560", "name": "施耐德 PM5560", "n": 4, "used": [], "easy": True, "mine": True, "checked": "2026-12-29", "rev": "r1", "channels": 0}]}
OK = {"rows": [{"bad": []} for _ in range(20)], "err": 0}
ENGINEER = r"yaml(?!,|\")|template|scale|holding|register|範本"


def run(js, start="", rows=ROWS):
    """start 空的就先開好一個已經貼上點位表的型號。reads：位址照手冊、減 1 各讀一次的結果。"""
    reads = {str(s): models.trial(pm5560(), lambda: None, 7, model(shift=s)) for s in (0, -1)}
    src = "".join((WEB / f).read_text(encoding="utf-8").replace("'use strict';", "") for f in ("wizard_sources.js", "wizard_import.js", "wizard_grid.js", "wizard_model.js"))
    dump = lambda x: json.dumps(x, ensure_ascii=False)
    return _run_node(f"""
const vm = require('node:vm'), sent = [], el = {{}}, view = {{innerHTML: ''}}, reads = {dump(reads)};
const ctx = {{console, JSON, setTimeout: () => 0, clearTimeout() {{}}, crypto: globalThis.crypto, hm: () => '10:32', md: () => '12/29', innerWidth: 1200, addEventListener() {{}}, scrollTo() {{}}, shown: 'setup',
  document: {{querySelector: () => null, querySelectorAll: () => [], activeElement: null}}, $: (q) => q === '#view' ? view : el[q] || null, SITE: {{circuits: [], boards: {{}}}},
  esc: (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({{'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}})[c]), local: (t) => new Date(t * 1000 + 288e5), p2: (n) => String(n).padStart(2, '0'),
  wzDraw() {{ ctx.drawn = (ctx.drawn || 0) + 1; }}, wzStep: async () => {{}}, wzSay(t, c = 'bad-t') {{ ctx.said = t; ctx.WZ.msg = t ? {{text: t, cls: c}} : null; }}, wzModel(d, v) {{ d.template = v; }},
  wzOpt: (l, v) => l.map(([k, n]) => `<option value="${{k}}" ${{String(k) === String(v ?? '') ? 'selected' : ''}}>${{n}}</option>`).join(''),
  wzPost: async (path, body) => {{ body = JSON.parse(JSON.stringify(body)); sent.push([path, body]); if (ctx.fail) throw new Error(ctx.fail);
    if (path === 'model-read') {{ const r = structuredClone(reads[body.model.shift]); if (body.at != null && body.at !== r.at) throw new Error('換一點要重讀'); return r; }}
    return structuredClone({{'model-check': ctx.chk || {dump(OK)}, 'model-paste': {dump(models.paste(chr(10).join(["名稱\t位址\t資料型別\t單位", "Frequency\t3110\tFLOAT32\tHz"])))}, 'model-save': {dump(SAVED)}, 'model-drop': {{name: 'x', templates: [], models: []}}, 'model-take': ctx.take, 'draft-list': []}}[path] ?? (body.rows ? {{rows: body.rows.map(() => ({{st: 'ok', issues: [], diff: []}})), notes: [], opts: {{}}, count: {{}}, rev: 1, t: 1}} : {{rev: 1, t: 1}})); }}}};
vm.createContext(ctx);
vm.runInContext('const WZ = {{first: [], results: {{}}}}; globalThis.WZ = WZ;\\n' + {json.dumps(src)} + '\\nObject.assign(globalThis, {{wmEditNew, wmFrom, wmClick, wmEdit, wmDraw, wmRead, wmPick, wmList, wmLines, wmTry, wmPatch, wmCheck, wmState, wmOpt, wmVal, wmNum, wiDirty}});', ctx);
ctx.WZ.data = {dump(DATA)};
const pick = (o, more = {{}}) => ({{value: '+new', dataset: {{}}, closest: (q) => q in o ? o[q] : null, ...more}}), btn = (d = {{}}, o = {{}}) => ({{dataset: d, closest: (q) => o[q] || null}}), set = (d, value) => ctx.wmEdit({{dataset: d, value, id: ''}});
const imp = () => ctx.WZ.imp = {{rows: {dump(rows)}, res: {{opts: {{型號: []}}, rows: [], count: {{}}, notes: []}}, notes: [], show: '', limit: 100, back: []}};
{start or "ctx.wmEditNew({to: 'dev', id: 'd1'}); const W = ctx.WZ.mod; Object.assign(W.m, " + dump(PM) + "); W.shown = null; ctx.wmDraw();"}
(async () => {{ {js} }})().then((x) => console.log(JSON.stringify(x)));
""")


def test_the_way_in_brings_line_and_unit():
    r = run("""
const got = () => { const {line, unit, back, m} = ctx.WZ.mod; return [line, unit, back.to, m.name]; }, out = [];
imp(); ctx.wmFrom(pick({}, {dataset: {g: '型號', i: '2'}})); out.push(got());
ctx.wmFrom(pick({'[data-i]': {dataset: {i: '1'}}, '[data-fix]': {}})); out.push(got());
ctx.wmClick('wm-for', btn({}, {'[data-i]': {dataset: {i: '3'}}})); out.push(got());
ctx.WZ.imp = null; ctx.wmFrom(pick({'.wz-m': {dataset: {dev: 'd1'}}})); out.push(got());
ctx.WZ.bulk = 'G'; ctx.wmFrom(pick({})); out.push(got()); return out;""", start=";")
    assert r == [["新閘道", "8", "grid", ""], ["新閘道", "7", "check", "PM5560"], ["新閘道", "9", "check", "別種"], ["閘道", 5, "dev", ""], ["", "", "bulk", ""]]


def test_menu_ends_with_add_and_lines_that_can_be_tried():
    r = run("imp(); return {menu: ctx.wmOpt('dpm-c530', []), lines: ctx.wmLines().map((x) => [x.name, x.line.host])};", start=";")
    assert r["menu"].rstrip().endswith("＋ 新增選單裡沒有的型號</option>")
    assert r["lines"] == [["閘道", "10.0.0.1"], ["新閘道", "10.0.0.9"]]                # 不是 Modbus 的不列；正在匯入、還沒存檔的也能試


def test_nothing_for_engineers_and_everything_escaped():
    r = run("W.m.pts[0].n = '<b>x</b>'; W.m.name = '\"><i>'; ctx.wmDraw(); const a = view.innerHTML; ctx.wmEditNew({to: 'list'}); const b = view.innerHTML; ctx.wmClick('wm-list', btn()); return [a, b, view.innerHTML];")
    assert "&lt;b&gt;x" in r[0] and "<b>x" not in r[0] and "<i>" not in r[0]
    for h in r:
        shown = re.sub(r'(accept|class|id|data-\w+|value)="[^"]*"', "", h)              # 只看人看得到的字
        assert not re.search(ENGINEER, shown, re.I), re.search(ENGINEER, shown, re.I)


def test_reading_needs_a_unit_and_an_address():
    r = run("""const out = []; W.unit = ''; await ctx.wmRead(); out.push(ctx.said); W.unit = 248; await ctx.wmRead(); out.push(ctx.said);
W.unit = 7; W.line = '+ip'; await ctx.wmRead(); out.push(ctx.said); W.host = '10.0.0.3'; await ctx.wmRead(); const b = sent.at(-1)[1]; return {out, line: b.line, unit: b.unit, n: sent.length, said: ctx.said, busy: W.busy};""")
    assert r["out"] == ["請先填站號，1 到 247"] * 2 + ["請先填 IP 位址"]
    assert r["line"] == {"id": "new", "protocol": "modbus-tcp", "host": "10.0.0.3", "port": 502} and r["unit"] == 7 and r["n"] == 1
    assert r["said"] == "" and r["busy"] is False                                    # 讀完了，「讀取中」要收起來


def test_choosing_the_right_number_sets_the_whole_model():
    r = run("""W.unit = 7; await ctx.wmRead(); const first = ctx.wmTry(W);
await ctx.wmPick(-1, 'CDAB'); const m = structuredClone(W.m); return {first, m, again: sent.at(-1), html: ctx.wmTry(W), state: ctx.wmState(W)};""")
    assert "設備說沒有這個位址" in r["first"] and "<details open>" in r["first"] and "386.2" in r["first"] and "其他的點" not in r["first"]
    assert r["m"]["shift"] == -1 and r["m"]["order"] == "CDAB" and re.fullmatch(r"\d{4}-\d\d-\d\d", r["m"]["checked"])
    assert r["again"][0] == "model-read" and r["again"][1]["model"]["shift"] == -1      # 位址變了，全部重新讀
    assert r["html"].count('aria-pressed="true"') == 1 and "✓ 選了這個" in r["html"] and "42,600" in r["html"] and "42.6 kW" in r["html"] and "其他的點" in r["html"]
    assert "和面板核對過了" in r["state"]


def test_choosing_for_one_point_leaves_the_others():
    r = run("""W.unit = 7; await ctx.wmRead(); await ctx.wmPick(-1, 'CDAB'); W.own = true; W.res.at = 0; await ctx.wmPick(0, 'ABCD'); const a = [W.m.order, W.m.pts[0].o, W.m.pts[1].o];
await ctx.wmPick(0, 'CDAB'); a.push(W.m.pts[0].o); W.res.near['-1'] = W.res.near['1'] = W.res.near['0']; const n = sent.length; await ctx.wmPick(-1, 'CDAB'); a.push(ctx.said, sent.length - n, W.m.shift);
await ctx.wmPick(1, 'CDAB'); return [...a, W.m.shift, W.m.pts[0].d, sent.length > n];""")
    assert r[:4] == ["CDAB", "ABCD", "", ""]
    assert "差了 2 以上" in r[4] and r[5] == 0 and r[6] == -1
    assert r[7:] == [-1, 0, True]                                                  # 只有這一點照手冊，其他的還是減 1


def test_changing_what_is_read_cancels_the_check():
    r = run("""const out = [], back = () => { W.m.checked = '2026-12-29'; W.res = {}; };
for (const [d, v] of [[{w: 'name'}, '新名'], [{p: 'n', i: '0'}, '電壓'], [{p: 'a', i: '0'}, '99'], [{p: 't', i: '0'}, 'u16'], [{p: 's', i: '0'}, '0.1'], [{w: 'fn'}, '4'], [{w: 'style'}, '1']]) { back(); set(d, v); out.push([!!W.m.checked, W.dirty]); }
return {out, a: W.m.pts[0].a, name: W.m.name, fn: W.m.fn, state: ctx.wmState(W)};""")
    assert [x[0] for x in r["out"]] == [True, True, False, False, False, False, False] and all(x[1] for x in r["out"])
    assert (r["a"], r["name"], r["fn"]) == ("99", "新名", 4) and "還沒和面板核對" in r["state"]


def test_unit_follows_the_quantity_and_a_point_stays_in_sight():
    r = run("""set({p: 'q', i: '0'}, 'temp_c'); const a = W.m.pts[0].u; set({p: 'q', i: '0'}, ''); const h = view.innerHTML; set({p: 'q', i: '1'}, 'power_kw'); return [a, W.m.pts[0].u, h.includes('data-p="q" data-i="0"'), W.m.pts[1].u];""")
    assert r == ["", "", True, ""]                                                  # 單位不猜；剛改成不收集的那一列不會突然不見


def test_paste_again_adds_and_a_point_can_be_added_or_removed():
    r = run("""const n = W.m.pts.length; el['#wm-text'] = {value: 'x', focus() {}}; await ctx.wmClick('wm-paste', btn()); const p = sent.find((x) => x[0] === 'model-paste')[1], a = W.m.pts.length;
await ctx.wmClick('wm-add', btn()); const b = [W.m.pts.length, W.m.pts.at(-1).mine]; await ctx.wmClick('wm-del', btn({}, {'[data-i]': {dataset: {i: '0'}}})); return {n, a, b, end: W.m.pts.length, first: W.m.pts[0].q, have: p.have, busy: W.busy};""")
    assert r["a"] == r["n"] + 1 and r["b"] == [r["n"] + 2, True] and r["end"] == r["n"] + 1 and r["first"] == PM["pts"][1]["q"] and not r["busy"]
    assert r["have"] == [p["q"] for p in PM["pts"] if p["q"]]                        # 已經有的項目告訴主機，才不會重複收集


def test_saving_goes_back_to_where_it_was_needed():
    r = run("""const out = {}; await ctx.wmClick('wm-save', btn()); out.dev = [ctx.WZ.data.devices[0].template, ctx.WZ.mod, ctx.said, ctx.WZ.data.templates.length];
const go = async (back, name) => { ctx.wmEditNew(back, name); Object.assign(ctx.WZ.mod.m, structuredClone(W.m)); await ctx.wmClick('wm-save', btn()); };
const I = imp(); await go({to: 'grid', i: 1}); out.grid = I.rows.map((x) => x.v['型號'] || '');
const J = imp(); await go({to: 'check', i: 1, was: 'PM5560'}, 'PM5560'); out.check = J.rows.map((x) => x.v['型號'] || '');
ctx.WZ.imp = null; await go({to: 'bulk', line: 'G'}); out.bulk = ctx.WZ.bulkModel; await go({to: 'list'}); out.list = ctx.WZ.mod.list; return out;""")
    assert r["dev"][:2] == ["m-pm5560", None] and "存好了" in r["dev"][2] and r["dev"][3] == 2
    assert r["grid"] == ["", "施耐德 PM5560", "PM5560", "別種"]
    assert r["check"] == ["", "施耐德 PM5560", "施耐德 PM5560", "別種"]                 # 同一個沒看過的型號，一次全部改好
    assert r["bulk"] == "m-pm5560" and r["list"] is True


def test_mistakes_stop_saving_and_nothing_is_lost():
    r = run("""const out = []; W.m.name = ''; await ctx.wmClick('wm-save', btn()); out.push(ctx.said); W.m.name = 'x';
ctx.chk = {rows: W.m.pts.map((_, i) => ({bad: i === 1 ? [['a', '「abc」看不懂']] : []})), err: 1}; await ctx.wmClick('wm-save', btn()); out.push(ctx.said, view.innerHTML.includes('× 「abc」看不懂'), W.busy);
ctx.fail = '連不到'; await ctx.wmClick('wm-save', btn()); return [...out, ctx.said, ctx.WZ.mod === W, W.busy, sent.filter((x) => x[0] === 'model-save').length];""")
    assert r[0] == "請填型號名稱" and r[1] == "還有 1 個點沒完成：「abc」看不懂" and r[2] is True and r[3] is False
    assert r[4] == "連不到" and r[5] is True and r[6] is False and r[7] == 0


def test_leaving_half_way_asks_once():
    r = run("""const out = []; W.dirty = true; out.push(ctx.wiDirty()); ctx.wmClick('wm-close', btn()); out.push(!!ctx.WZ.mod, ctx.said); set({p: 'n', i: '0'}, '改'); ctx.wmClick('wm-close', btn()); out.push(!!ctx.WZ.mod);
ctx.wmClick('wm-close', btn()); out.push(!!ctx.WZ.mod); ctx.wmEditNew({to: 'list'}); ctx.wmClick('wm-close', btn()); out.push(ctx.WZ.mod.list); return out;""")
    assert r[:2] == [True, True] and "還沒存成型號" in r[2] and r[3:] == [True, False, True]     # 又改了，要重新問；沒動過就直接走


def test_a_model_in_use_cannot_be_dropped():
    """已經存檔的，和剛在精靈選了、還沒存檔的，都算在用。"""
    r = run(f"""ctx.WZ.data.templates = {json.dumps(SAVED['templates'], ensure_ascii=False)}; ctx.WZ.data.models = {json.dumps(SAVED['models'], ensure_ascii=False)}; ctx.wmList(); const b = btn({{}}, {{'[data-model]': {{dataset: {{model: 'm-pm5560'}}}}}}), out = [view.innerHTML];
ctx.WZ.data.devices[0].template = 'm-pm5560'; await ctx.wmClick('wm-drop', b); out.push(ctx.said, sent.length); ctx.WZ.data.devices[0].template = 'dpm-c530'; ctx.WZ.data.models[0].used = ['水泵']; await ctx.wmClick('wm-drop', b); out.push(ctx.said, sent.length);
ctx.WZ.data.models[0].used = []; await ctx.wmClick('wm-drop', b); out.push(b.textContent, sent.length); await ctx.wmClick('wm-drop', b); out.push(sent.at(-1)); return out;""", start=";")
    assert "12/29 和面板核對過" in r[0] and "台達 DPM-C530" in r[0].split("內建的")[1] and "施耐德" not in r[0].split("內建的")[1]
    assert "空調箱" in r[1] and "1 台" in r[1] and r[2] == 0 and "水泵" in r[3] and r[4] == 0
    assert r[5] == "確定刪除？" and r[6] == 0 and r[7] == ["model-drop", {"id": "m-pm5560", "rev": "r1"}]


def test_a_file_with_the_same_name_asks_first():
    r = run("""ctx.wmList(); const f = (size = 9) => ({id: 'wm-file', value: 'x', dataset: {}, files: [{size, text: async () => '內容'}]}), wait = () => new Promise((r) => setImmediate(r)), out = [];
await ctx.wmEdit(f(4e5)); out.push(ctx.said, sent.length); ctx.take = {same: '施耐德 PM5560', used: ['水泵']}; await ctx.wmEdit(f()); out.push(view.innerHTML, sent.at(-1)[1]);
ctx.take = """ + json.dumps(SAVED | {"used": ["水泵"]}, ensure_ascii=False) + """; await ctx.wmClick('wm-over', btn()); return [...out, sent.at(-1)[1], view.innerHTML, ctx.WZ.data.models.length];""", start=";")
    assert "太大" in r[0] and r[1] == 0 and "已經有「施耐德 PM5560」" in r[2] and "水泵" in r[2] and r[3] == {"text": "內容", "over": False}
    assert r[4]["over"] is True and "已匯入「施耐德 PM5560」" in r[5] and "重新啟動" in r[5] and "wm-over" not in r[5] and r[6] == 1


def test_editing_connection_or_check_keeps_read_button_and_clears_old_result():
    """4.B1：改站號、IP、連接埠和背景檢查完成後，「試讀」是同一個按鈕，舊讀值馬上消失；換回一般連線會收起 IP 欄。"""
    r = run("""
let rewrites = 0, html = '', hasIp = false;
const res = {innerHTML: '', hidden: true, contains: () => false, querySelectorAll: () => []};
const rb = {className: 'main', textContent: '試讀'};
const tryEl = {
  get innerHTML() { return html; },
  set innerHTML(v) { rewrites++; html = v; hasIp = v.includes('data-t="host"'); res.innerHTML = ''; res.hidden = true; rb.className = v.includes('再讀一次') ? '' : 'main'; rb.textContent = v.includes('再讀一次') ? '再讀一次' : '試讀'; },
  contains: () => false, querySelectorAll: () => [],
  querySelector: (q) => q === '#wm-res' ? (html.includes('id="wm-res"') ? res : null) : q === '[data-t=host]' ? (hasIp ? {} : null) : q === '[data-a=wm-read]' ? rb : null,
};
el['#wm-try'] = tryEl;
tryEl.innerHTML = ctx.wmTry(W);
// 切到直接填 IP：要重畫以出現 IP/連接埠欄
set({t: 'line'}, '+ip'); const afterIpLine = [rewrites, hasIp];
W.host = '10.0.0.3'; W.unit = '7';
await ctx.wmRead(); const afterRead = [rewrites, rb.textContent, rb.className, res.innerHTML.length > 0, res.hidden];
const keep = rb;
// 改站號、IP、連接埠與背景檢查：都不能重畫 #wm-try（按鈕是同一個），舊讀值消失
set({t: 'unit'}, '8'); const afterUnit = [rewrites, tryEl.querySelector('[data-a=wm-read]') === keep, res.innerHTML, res.hidden, rb.textContent, rb.className];
await ctx.wmRead();
set({t: 'host'}, '10.0.0.4'); const afterHost = [rewrites, tryEl.querySelector('[data-a=wm-read]') === keep, res.innerHTML, res.hidden];
await ctx.wmRead();
set({t: 'port'}, '503'); const afterPort = [rewrites, tryEl.querySelector('[data-a=wm-read]') === keep, res.innerHTML, res.hidden];
await ctx.wmCheck(W); const afterCheck = [rewrites, tryEl.querySelector('[data-a=wm-read]') === keep];
// 切回已登記連線：重畫並收起 IP 欄
set({t: 'line'}, '閘道'); const afterBack = [rewrites, hasIp];
return {afterIpLine, afterRead, afterUnit, afterHost, afterPort, afterCheck, afterBack};""")
    assert r["afterIpLine"] == [2, True]
    assert r["afterRead"] == [2, "再讀一次", "", True, False]
    assert r["afterUnit"] == [2, True, "", True, "試讀", "main"]
    assert r["afterHost"] == [2, True, "", True]
    assert r["afterPort"] == [2, True, "", True]
    assert r["afterCheck"] == [2, True]
    assert r["afterBack"] == [3, False]


def test_stale_read_is_discarded_when_settings_change_in_flight_and_focus_returns():
    """第 1 輪審查必改 2 + 建議 1：讀取中改站號、IP、點位位址（含回應失敗）皆不採用舊結果並提示；鍵盤按試讀讀完後焦點放回按鈕。"""
    r = run("""
const origPost = ctx.wzPost;
let resolvePost, rejectPost;
ctx.wzPost = (path, body) => path === 'model-read' ? new Promise((ok, no) => { resolvePost = () => ok(structuredClone(reads['0'])); rejectPost = () => no(new Error('連線逾時')); }) : origPost(path, body);
const body = {tag: 'BODY'};
let focused = 0;
const rb = {dataset: {a: 'wm-read'}, disabled: false, className: 'main', textContent: '試讀', focus() { focused++; ctx.document.activeElement = rb; }};
ctx.document.body = body;
ctx.document.querySelector = (q) => q === '#wm-try [data-a=wm-read]' ? rb : null;
ctx.document.querySelectorAll = (q) => q.includes('wm-read') ? [rb] : [];

W.line = '+ip'; W.host = '10.0.0.1'; W.port = '502'; W.unit = '9'; W.m.gap = 0;
// 1. 讀取中改站號 → 不採用舊結果與 gap，提示再按一次，按鈕恢復可按
let p = ctx.wmRead();
W.unit = '7';
resolvePost(); await p;
const byUnit = [W.res, W.m.gap, ctx.said, W.busy, rb.disabled];

// 2. 讀取中改 IP 且請求失敗 → 不顯示舊錯誤，改提示再按一次
p = ctx.wmRead();
W.host = '10.0.0.2';
rejectPost(); await p;
const byHostErr = [W.res, ctx.said, W.busy, rb.disabled];

// 3. 讀取中改點位位址 → 不採用舊結果並提示
p = ctx.wmRead();
W.m.pts[0].a = '9999';
resolvePost(); await p;
const byAddr = [W.res, W.m.gap, ctx.said, W.busy];

// 4. 鍵盤焦點在試讀按鈕，讀取中焦點被移到 body，讀完應放回按鈕；若焦點已移到別的欄位則不搶焦點
ctx.document.activeElement = rb;
p = ctx.wmRead();
ctx.document.activeElement = body;      // 模擬 disabled 後瀏覽器把焦點退回 body
resolvePost(); await p;
const focusBack = [focused, ctx.document.activeElement === rb, !!W.res];

const other = {tag: 'INPUT'};
ctx.document.activeElement = rb;
p = ctx.wmRead();
ctx.document.activeElement = other;     // 使用者自己切到別的輸入欄
resolvePost(); await p;
const focusKept = [focused, ctx.document.activeElement === other];
return {byUnit, byHostErr, byAddr, focusBack, focusKept};""")
    assert r["byUnit"] == [None, 0, "連線或站號改了，請再按一次試讀", False, False]
    assert r["byHostErr"] == [None, "連線或站號改了，請再按一次試讀", False, False]
    assert r["byAddr"] == [None, 0, "點位表改了，請再按一次試讀", False]
    assert r["focusBack"] == [1, True, True]
    assert r["focusKept"] == [1, True]
