"""直接在網頁填的表格和草稿的畫面：用 node 跑，核對帶出的內容、貼上、連動和暫存狀態。"""
import json
import re

from test_intake_ui import M, NOW, TPL, run

from meter_ems import intake

L = {"s": "line", "n": 1, "v": {"連線名稱": "無線", "通訊格式": "MQTT", "IP 位址或網址": "10.0.0.2"}}
EL = "const el = (g, i, value) => ({dataset: {g, i: String(i)}, value, tagName: 'INPUT'}), btn = (d, i) => ({dataset: d, closest: (q) => q === '[data-i]' && i != null ? {dataset: {i: String(i)}} : null});\n"
# 列數會變：主機的回覆照送出去的列數給，多出來的當作沒有問題
WEB = EL + "Object.assign(I, {web: true, rows: ROWS}); Object.defineProperty(ctx, 'reply', {get: () => ({...res, rows: sent.at(-1)[1].rows.map((_, k) => res.rows[k] || {st: 'ok', issues: [], diff: []})})}); await ctx.wgOpen(I, SH, LN);\n"


def grid(js, rows=(), sh="meter", ln="", now=NOW):
    rows = list(rows)
    return run(WEB.replace("ROWS", "rows").replace("SH", json.dumps(sh)).replace("LN", json.dumps(ln)) + js, rows, now)


def test_blank_rows_are_ready_but_never_sent():
    r = grid("return {n: I.rows.length, v: I.rows[1].v, real: ctx.wgReal(I).length, html: ctx.wgGrid(I), sent: sent.at(-1)[1].rows};")
    assert r["n"] == 3 and r["v"] == {"連線": "閘道"} and r["real"] == 0 and r["sent"] == []
    assert "加 5 列" in r["html"] and "還差" not in r["html"] and not re.search(r"yaml|template|scale|範本代號", r["html"], re.I)


def test_next_row_follows_the_last_one():
    one = {"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "7", "型號": "台達 DPM-C530", "迴路名稱": "甲", "點名": "A-1", "上層": "總盤", "位置": "B1"}}
    r = grid("ctx.wgClick('wg-add', btn({x: '5'})); return {rows: I.rows.map((x) => x.v), real: ctx.wgReal(I).length, n: I.rows.map((x) => x.n)};", [one])
    assert r["rows"][1] == {"連線": "閘道", "型號": "台達 DPM-C530", "位置": "B1", "站號": "8"} and r["rows"][5]["站號"] == "12"
    assert r["real"] == 1 and r["n"] == [1, 2, 3, 4, 5, 6]                       # 沒動過的列不會送出去
    many = {"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "7", "型號": "台達 DPM-MA3222", "迴路名稱": "甲", "第幾迴路": "19", "接線": "三相"}}
    r = grid("ctx.wgClick('wg-add', btn({x: '5'})); return I.rows.map((x) => [x.v['站號'], x.v['第幾迴路'], x.v['接線']]);", [many])
    assert r[:4] == [["7", "19", "三相"], ["7", "22", "三相"], ["8", "1", "三相"], ["8", "4", "三相"]]
    last = {"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "247", "型號": "台達 DPM-C530", "迴路名稱": "甲"}}
    assert "站號" not in grid("ctx.wgClick('wg-add', btn({})); return I.rows[1].v;", [last])


def test_only_the_fields_that_format_needs():
    pt = {"s": "point", "n": 1, "v": {"連線": "無線", "設備名稱": "水塔", "量測項目": "水位", "站號或設備 IP": "9"}}
    r = grid("return {cols: ctx.wgCols(I), more: ctx.wgMore(I, I.rows[1]), html: ctx.wgGrid(I)};", [L, pt], "point", "無線")
    assert r["cols"] == ["設備名稱", "量測項目", "單位", "點位位址", "內容裡的欄位", "倍率"]
    assert "站號或設備 IP" in r["more"] and "字組順序" not in r["more"]               # 用不到但有內容的不藏起來
    assert "主題＊" in r["html"] and "已填 1 個" in r["html"]
    r = grid("return {cols: ctx.wgCols(I), html: ctx.wgGrid(I)};", [L], "point", "閘道")
    assert r["cols"][0] == "站號或設備 IP" and "位址寫法" in r["cols"] and "內容裡的欄位" not in r["cols"] and "站號＊" in r["html"] and "位址＊" in r["html"]


def test_points_on_a_missing_line_can_still_be_found():
    pt = {"s": "point", "n": 1, "v": {"連線": "打錯", "設備名稱": "水塔"}}
    r = grid("return {ln: I.ln, cols: ctx.wgCols(I), html: ctx.wgGrid(I)};", [pt], "", "")
    assert r["ln"] == "打錯" and r["cols"][0] == "連線" and "找不到" in r["html"]


def test_paste_goes_right_and_down():
    r = grid("""
ctx.wgPaste(I, I.rows.findIndex((x) => x.s === 'meter'), '連線', '連線＊\\t站號\\t型號\\n閘道\\t11\\t台達 DPM-C530\\t"空調""箱\\n一"\\r\\n閘道\\t12\\tPM5560\\t電梯\\r\\n閘道\\t13\\t\\t燈\\r\\n閘道\\t14\\t台達 DPM-C530\\t風機\\t\\t\\t\\t多\\r\\n');
const a = {v: I.rows.map((x) => x.v), said: ctx.said}; ctx.wgClick('wg-undo', btn({})); return {...a, back: I.rows.length};""")
    assert [x["迴路名稱"] for x in r["v"]] == ['空調"箱 一', "電梯", "燈", "風機"] and [x["站號"] for x in r["v"]] == ["11", "12", "13", "14"]
    assert r["v"][1]["型號"] == "PM5560" and not r["v"][2].get("型號")                 # 對不到的留原文；貼上空白就是空白
    assert "貼上了 4 列" in r["said"] and "標題列沒有放進去" in r["said"] and "多出來的 1 欄" in r["said"] and r["back"] == 3


def test_paste_has_a_limit():
    r = grid("ctx.wgPaste(I, 0, '迴路名稱', Array(2003).fill('x').join('\\n')); return {n: I.rows.length, said: ctx.said, shown: ctx.wgGrid(I).match(/<tr data-i=/g).length};")
    assert r["n"] == 2000 and "後面 3 列沒有放進去" in r["said"] and r["shown"] == 300        # 太多列分批顯示，不會卡住


def test_renaming_a_line_and_changing_the_quantity():
    pt = {"s": "point", "n": 1, "v": {"連線": "無線", "設備名稱": "水塔", "量測項目": "水溫", "單位": "°C"}}
    r = grid("ctx.wgEdit(el('連線名稱', 0, '新名')); return [I.rows.map((x) => x.v['連線'] || x.v['連線名稱']), Object.keys(I.res.kinds)];", [L, pt], "line")
    assert r == [["新名", "新名"], ["閘道", "新名"]]
    r = grid("ctx.wgEdit(el('量測項目', 1, '累積水量')); return I.rows[1].v;", [L, pt], "point", "無線")
    assert r["量測項目"] == "累積水量" and r["單位"] == ""                            # 溫度的單位不能留在水量


def test_typing_in_one_cell_is_one_undo_step():
    one = {"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "7", "型號": "台達 DPM-C530", "迴路名稱": "甲"}}
    r = grid("for (const x of ['乙', '乙一', '乙一二']) ctx.wgEdit(el('迴路名稱', 0, x)); ctx.wgEdit(el('站號', 0, '9')); const n = I.back.length; ctx.wgClick('wg-undo', btn({})); ctx.wgClick('wg-undo', btn({})); return [n, I.rows[0].v['迴路名稱'], I.rows[0].v['站號']];", [one])
    assert r == [2, "甲", "7"]


def test_a_late_answer_is_ignored():
    """第一次檢查還沒回來就又改了：晚回來的舊結果不能蓋掉新的。"""
    one = {"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "7", "型號": "台達 DPM-C530", "迴路名稱": "甲"}}
    r = grid("const a = ctx.wgTest(I), b = ctx.wgTest(I); return [await a, await b];", [one])
    assert r == [False, True]


def test_words_from_the_host_replace_what_was_pasted():
    one = {"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "7", "型號": "dpm c530", "迴路名稱": "甲"}}
    assert grid("return I.rows[0].v['型號'];", [one]) == "台達 DPM-C530"


def test_what_is_missing_is_not_shown_as_a_mistake():
    rows = [{"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "999"}}, {"s": "meter", "n": 2, "v": {"連線": "閘道", "站號": "5", "型號": "台達 DPM-C530", "迴路名稱": "<i>"}}]
    r = grid("return [ctx.wgMsg(I, 0), ctx.wgMsg(I, 1), ctx.wgGrid(I)];", rows)
    assert "還差：型號、迴路名稱" in r[0] and "× 站號「999」" in r[0] and "已經有了" in r[1] and "<i>" not in r[2]
    r = grid("ctx.fail = true; delete I.got[0]; await ctx.wgTest(I); return ctx.wgMsg(I, 0);", rows)
    assert "還沒檢查：連不到" in r


def test_copy_and_delete():
    one = {"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "7", "型號": "台達 DPM-C530", "迴路名稱": "甲"}, "keep": {"id": "k"}, "upd": True}
    r = grid("ctx.wgClick('wg-copy', btn({}, 0)); const a = I.rows.map((x) => [x.n, x.v['站號'], !!x.keep, !!x.upd]); ctx.wgClick('wg-del', btn({}, 0)); return [a, I.rows.length, ctx.wgReal(I).length];", [one])
    assert r == [[[1, "7", True, True], [2, "7", False, False]], 1, 1]


def test_going_to_the_check_and_back():
    """畫出核對那一頁的當下，「加入」就要能按。"""
    rows = [L, {"s": "meter", "n": 1, "v": {"連線": "閘道", "站號": "7", "型號": "台達 DPM-C530", "迴路名稱": "甲"}}]
    r = grid("ctx.wgClick('wg-add', btn({})); ctx.onDraw = () => { ctx.shownCheck = I.grid ? '' : ctx.wiCheck(I); }; await ctx.wgNext(I); const a = [I.grid, I.rows.length, /data-a=.wi-add. (?!disabled)/.test(ctx.shownCheck), /上一步，修改/.test(ctx.shownCheck)]; await ctx.wgClick('wg-grid', btn({})); return [...a, I.grid];", rows)
    assert r == [False, 2, True, True, True]
    r = grid("await ctx.wgNext(I); return [I.grid, ctx.said];")
    assert r == [True, "還沒有填任何內容"]
    r = grid("ctx.fail = true; await ctx.wgNext(I); return [I.grid, ctx.said, I.rows.length, !!I.moving];", rows)
    assert r == [True, "連不到", 2, False]


# ---------------------------------------------------------------- 草稿
def test_saying_saved_only_when_it_is():
    r = run("""
const out = [ctx.wdText(I)[1]]; ctx.wdTouch(I); out.push(ctx.wdText(I)[1]); await ctx.wdSave(I); out.push(ctx.wdText(I)[1], ctx.wiDirty());
ctx.wdTouch(I); ctx.fail = true; const ok = await ctx.wdSave(I); out.push(ctx.wdText(I)[1], ok, ctx.wiDirty()); ctx.fail = false; await ctx.wdSave(I); return [...out, ctx.wdText(I)[1], sent.filter((x) => x[0] === 'draft-save').map((x) => x[1].rev)];""")
    assert r[:4] == ["填了就會自動暫存", "暫存中…", "✓ 已自動暫存 10:32", False]
    assert r[4].startswith("× 還沒暫存：連不到") and r[5] is False and r[6] is True and r[7].startswith("✓") and r[8] == [0, 1, 1]


def test_an_imported_file_is_kept_as_well():
    r = run("await ctx.wiTest(I, rows, true); const a = I.dirty; await ctx.wdSave(I); await ctx.wiTest(I, rows, true); const b = I.dirty; await ctx.wiChange(rows.slice(1)); return [a, b, I.dirty, sent.find((x) => x[0] === 'draft-save')[1].web];")
    assert r == [1, 0, 1, False]                    # 匯入後就暫存；打開草稿、內容沒改不用再存；改了要存


def test_changes_made_while_saving_are_saved_too():
    r = run("""
ctx.wdTouch(I); const p = ctx.wdSave(I); I.rows = I.rows.slice(1); ctx.wdTouch(I); await p; const mid = ctx.wdText(I)[1]; await ctx.wdSave(I);
return [mid, I.dirty, sent.filter((x) => x[0] === 'draft-save').map((x) => [x[1].rev, x[1].rows.length])];""")
    assert r == ["暫存中…", 0, [[0, 5], [1, 4]]]


CLASH = "ctx.draft = (p, b) => p === 'draft-save' ? (b.rev === 1 ? {clash: {who: '小<華>', t: 1, n: 7, rev: 2}} : {rev: b.rev + 1, t: 1}) : {name: '對方的', web: true, rev: 2, t: 1, rows: []}; ctx.wdTouch(I); await ctx.wdSave(I); ctx.wdTouch(I); await ctx.wdSave(I);\n" + EL


def test_when_two_people_change_the_same_draft():
    r = run(CLASH + "const id = I.did, s = ctx.wdState(I), n = sent.length; ctx.wdTouch(I); await ctx.wdSave(I); const quiet = sent.length === n; await ctx.wgClick('wd-both', btn({})); return [s, quiet, I.did !== id, sent.at(-1)[1].rev, sent.at(-1)[1].name, ctx.wdText(I)[1], id === sent[0][1].id];")
    assert "還沒暫存" in r[0] and "小&lt;華&gt;" in r[0] and "兩份都留" in r[0] and "用我的蓋過去" in r[0] and "改用對方的" in r[0]
    assert r[1:] == [True, True, 0, "未命名（我改的）", "✓ 已自動暫存 10:32", True]
    r = run(CLASH + "await ctx.wgClick('wd-mine', btn({})); return [sent.at(-1)[1].rev, sent.at(-1)[1].id === I.did, ctx.wdText(I)[1]];")
    assert r == [2, True, "✓ 已自動暫存 10:32"]
    r = run(CLASH + "await ctx.wgClick('wd-theirs', btn({})); const J = ctx.WZ.imp; return [J !== I, J.name, J.rev, J.did === I.did, J.grid];")
    assert r == [True, "對方的", 2, True, True]


def test_the_list_of_drafts():
    r = run("""ctx.WZ.data.drafts = [{id: 'a1', name: '<b>一</b>', who: '小明', t: 1, rev: 3, n: 4}, {id: 'b2', name: '', who: '', t: 1, rev: 0, n: 0, bad: true}, {id: 'c3', name: '已加入', who: '', t: 1, rev: 1, n: 2}]; ctx.WZ.used = [{id: 'c3', rev: 1}]; return [ctx.wdItems(), ctx.wdCount()];""")
    assert "&lt;b&gt;一" in r[0] and "4 列，小明 12/29 10:32 改的" in r[0] and "檔案壞了，只能丟掉" in r[0] and "已加入" not in r[0]
    assert r[0].count("繼續填") == 1 and r[0].count("丟掉</button>") == 2 and "有 2 份" in r[1]


def test_form_rules_come_from_the_template():
    f = intake.FIELDS
    from meter_ems import intake_file
    got = intake_file.forms()
    assert set(got["kinds"]) == set(intake.PROTO) and [x[0] for x in got["fields"]["meter"]] == [x[0] for x in f["meter"]]
    assert "備註" not in [x[0] for x in got["fields"]["line"]] and got["kinds"][M]["hide"] and TPL
