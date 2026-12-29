"""點位匯入的畫面：用 node 跑 wizard_import.js，核對顯示和修改的規則；不出現給工程師看的字。"""
import json
import re

from test_widgets_layout import WEB, _run_node

from meter_ems import intake, intake_file
from meter_ems import templates as T

M = "Modbus（閘道器或網路電表）"
TPL = T.load_dir(T.BUILTIN_DIR)
ROWS = [{"s": "line", "n": 2, "v": {"連線名稱": "閘道", "通訊格式": M, "IP 位址或網址": "10.0.0.1"}},
        *[{"s": "meter", "n": i, "v": {"連線": "閘道", "站號": str(i), "型號": "PM5560", "迴路名稱": f"表{i}"}, "keep": {"id": f"k{i}"}} for i in (2, 3)],
        {"s": "meter", "n": 4, "v": {"連線": "閘道", "站號": "4", "型號": "DPM-C530A", "迴路名稱": "<b>壞</b>"}},
        {"s": "meter", "n": 5, "v": {"連線": "閘道", "站號": "5", "型號": "台達 DPM-C530", "迴路名稱": "新名"}}]
NOW = {"site": {}, "nodes": [], "lines": [{"id": "G", "name": "閘道", "protocol": "modbus-tcp", "host": "10.0.0.1", "port": 502}], "devices": [{"id": "G-5", "line": "G", "unit": 5, "name": "舊名", "template": "dpm-c530"}]}


def run(js, rows=ROWS, now=NOW):
    res = intake.check(rows, now, TPL) | {"problem": ""}
    src = "".join((WEB / f).read_text(encoding="utf-8").replace("'use strict';", "") for f in ("wizard_import.js", "wizard_grid.js", "wizard_model.js"))
    return _run_node(f"""
const vm = require('node:vm'), sent = [];
const ctx = {{console, JSON, setTimeout: () => 0, clearTimeout() {{}}, crypto: globalThis.crypto, hm: () => '10:32', md: () => '12/29', innerWidth: 1200, addEventListener() {{}}, scrollTo() {{}}, document: {{querySelector: () => null, querySelectorAll: () => []}}, $: () => null, SITE: {{circuits: [], boards: {{}}}}, shown: 'setup',
  esc: (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({{'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}})[c]), wzDraw() {{ ctx.onDraw?.(); }}, wzStep: async () => {{}}, wzSay(t) {{ ctx.said = t; }},
  wzOpt: (l, v) => l.map(([k, n]) => `<option value="${{k}}" ${{String(k) === String(v ?? '') ? 'selected' : ''}}>${{n}}</option>`).join(''),
  wzPost: async (path, body) => {{ sent.push([path, JSON.parse(JSON.stringify(body))]); if (ctx.fail) throw new Error('連不到'); if (path.startsWith('draft-')) return ctx.draft ? ctx.draft(path, body) : path === 'draft-list' ? [] : {{rev: (body.rev || 0) + 1, t: 1}}; return ctx.reply; }}}};
vm.createContext(ctx);
const rows = {json.dumps(rows, ensure_ascii=False)}, res = {json.dumps(res, ensure_ascii=False)}, now = {json.dumps(now, ensure_ascii=False)};
ctx.reply = res;
vm.runInContext('const WZ = {{first: [], results: {{}}}}; globalThis.WZ = WZ;\\n' + {json.dumps(src)} + '\\nObject.assign(globalThis, {{wiCheck, wiRow, wiRename, wiPut, wiMap, wiClick, wiChange, wiAdd, wiDirty, wiPick, wiDraw, wiEdit, wiTest, wdTouch, wdSave, wdText, wdState, wdItems, wdCount, wgClick, wgEdit, wgOpen, wgPaste, wgTsv, wgGrid, wgCols, wgMore, wgReal, wgSet, wgTest, wgMsg, wgAdd, wgNext, wgBlank}});', ctx);
ctx.WZ.data = {{...now, templates: {json.dumps([{"name": x.name, "channels": (x.channels or {}).get("count", 0), "group": (x.channels or {}).get("group_size", 0)} for x in TPL.values()], ensure_ascii=False)}, intake: {json.dumps(intake_file.forms(), ensure_ascii=False)}}};
const I = ctx.WZ.imp = {{rows, res, notes: [], show: '', limit: 100, back: []}};
(async () => {{ {js} }})().then((x) => console.log(JSON.stringify(x)));
""")


def test_every_row_is_shown_with_its_state():
    r = run("return {all: wiCheckText('')}; function wiCheckText(s) { I.show = s; return ctx.wiCheck(I); }")["all"]
    assert r.count('<tr data-i="') == 5 and "&lt;b&gt;壞" in r and "<b>壞" not in r
    assert "這 2 列都改" in r and "舊名" in r and "→ 新名" in r and "有錯的 2 列不會加入。已經有的 2 列維持原樣" in r and "加入 1 列" in r
    assert not re.search(r"yaml|template|scale|holding|範本代號", r, re.I)


def test_one_fix_changes_every_row_with_the_same_problem():
    r = run("""
const el = (o) => ({closest: (q) => q === '[data-i]' ? {dataset: {i: '1'}} : {dataset: {fix: '0'}, querySelector: () => ({value: '台達 DPM-C530'})}});
await ctx.wiClick('wi-fix', el()); const a = sent.at(-1)[1].rows.map((x) => x.v['型號']), said = ctx.said;
await ctx.wiClick('wi-back', el()); return {a, said, back: I.rows.map((x) => x.v['型號']), left: I.back.length};""")
    assert r["a"] == [None, "台達 DPM-C530", "台達 DPM-C530", "DPM-C530A", "台達 DPM-C530"] and "2 列" in r["said"]
    assert r["back"][1:3] == ["PM5560", "PM5560"] and r["left"] == 0


def test_renaming_a_line_follows_and_old_ids_are_dropped_when_the_unit_changes():
    r = run("""return {re: ctx.wiRename(rows, 0, {...rows[0].v, '連線名稱': '新閘道'}).map((x) => x.v['連線']), same: ctx.wiPut(rows[1], {...rows[1].v, '型號': 'x'}).keep, moved: ctx.wiPut(rows[1], {...rows[1].v, '站號': '9'}).keep ?? null};""")
    assert r == {"re": [None, "新閘道", "新閘道", "新閘道", "新閘道"], "same": {"id": "k2"}, "moved": None}


def test_a_failed_check_changes_nothing():
    r = run("ctx.fail = true; await ctx.wiChange(rows.slice(1)); return {n: I.rows.length, said: ctx.said, busy: I.busy};")
    assert r == {"n": 5, "said": "連不到", "busy": False}


def test_adding_and_undoing():
    r = run("""
ctx.reply = {site: {name: 'x'}, lines: now.lines, devices: [...now.devices, {id: 'G-4', line: 'G', unit: 4}], nodes: [], added: {meter: 1}, new_lines: []};
const b = {closest: () => null}; ctx.wdTouch(I); const dirty = [ctx.wiDirty()];
await ctx.wiAdd(); dirty.push(ctx.wiDirty()); const n = ctx.WZ.data.devices.length, text = ctx.WZ.undo.text;
const used = ctx.WZ.used.map(({rev, left}) => ({rev, left})), saved = sent.find((x) => x[0] === 'draft-save')[1].rows.length; ctx.wiClick('wi-undo', b); dirty.push(ctx.wiDirty()); return {n, text, back: ctx.WZ.data.devices.length, dirty, used, saved, after: ctx.WZ.used.length};""")
    assert r == {"n": 2, "text": "已加入 1 個電表迴路。有錯的 2 列沒有加入，留在草稿裡", "back": 1, "dirty": [True, True, False], "used": [{"rev": 1, "left": [1, 2]}], "saved": 5, "after": 0}


def test_leaving_half_way_asks_first():
    """存得進去就直接離開；存不進去要再按一次才放棄。"""
    r = run("""const b = {closest: () => null}; ctx.wdTouch(I); ctx.fail = true; await ctx.wiClick('wi-close', b); const a = [!!ctx.WZ.imp, ctx.said, ctx.wiDirty()]; await ctx.wiClick('wi-close', b); return [...a, !!ctx.WZ.imp];""")
    assert r[0] and "還沒暫存" in r[1] and r[2] and r[3] is False
    r = run("""const b = {closest: () => null}; ctx.wdTouch(I); await ctx.wiClick('wi-close', b); return [ctx.WZ.imp, ctx.said, sent.filter((x) => x[0] === 'draft-save').length];""")
    assert r[0] is None and r[1].startswith("已暫存") and r[2] == 1


def test_changed_devices_must_be_tested_again():
    r = run("""
ctx.reply = {site: {}, lines: now.lines, devices: [{...now.devices[0], name: '新名'}, {id: 'S', line: 'G', unit: 8}], nodes: [], added: {upd: 1}, new_lines: []};
now.devices.push({id: 'S', line: 'G', unit: 8}); ctx.WZ.results = {'G-5': {ok: true}, S: {ok: true}};
await ctx.wiAdd(); return {left: Object.keys(ctx.WZ.results), text: ctx.WZ.undo.text};""")
    assert r["left"] == ["S"] and r["text"].startswith("更新 1 列")


def test_a_result_that_cannot_be_read_blocks_adding():
    r = run("res.problem = '壞了'; return ctx.wiCheck(I);")
    assert "加進去以後設定會讀不懂：壞了" in r and re.search(r'data-a="wi-add" disabled', r)
