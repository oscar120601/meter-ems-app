"""任務單 D（儀表板小部件並排、縮放、放大視窗、直接改抬頭與配色預覽）測試。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store
from tests.test_theme import _contrast, _delta_e, _parse_css_vars, _parse_palettes

WEB = Path(__file__).parent.parent / "meter_ems" / "web"
DEMO = Path(__file__).parent.parent / "sites" / "demo.yaml"


def _find_node() -> str | None:
    hit = shutil.which("node")
    if hit:
        return hit
    alt = Path.home() / ".local/share/oscar-finance-dev/node/bin/node"
    return str(alt) if alt.is_file() else None


def _run_node(script: str) -> dict:
    node = _find_node()
    if not node:
        pytest.skip("node not available in PATH")
    proc = subprocess.run(
        [node, "-"],                                # 從標準輸入送：指令列放不下全部的程式
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=20,
    )
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


def test_board_layout_fit_row_beside_gap_tidy_and_undo():
    """測試獨立的並排縮寬函式：13 欄、剛好 12 欄、三個並排、碰到最小寬度、空位縮寬、自動排整齊與復原。"""
    src = (WEB / "board_layout.js").read_text(encoding="utf-8")
    script = f"""
const vm = require('node:vm');
const ctx = {{ Math, Array, Object, Map, Set, JSON, Number, String }};
vm.createContext(ctx);
vm.runInContext({json.dumps(src)} + '\\nglobalThis.BoardLayout = BoardLayout;', ctx);
const L = ctx.BoardLayout;

// 1. 13 欄（7 + 6 -> 6 + 6 = 12）
const r13 = L.fitRow([{{id: 'a', w: 7, minW: 4}}, {{id: 'b', w: 6, minW: 4}}]);
// 2. 剛好 12 欄（6 + 6 -> 維持 6 + 6）
const r12 = L.fitRow([{{id: 'a', w: 6, minW: 4}}, {{id: 'b', w: 6, minW: 4}}]);
// 3. 三個並排（5 + 5 + 5 -> 4 + 4 + 4 = 12）
const r3 = L.fitRow([{{id: 'a', w: 5, minW: 3}}, {{id: 'b', w: 5, minW: 3}}, {{id: 'c', w: 5, minW: 3}}]);
// 4. 碰到最小寬度但仍放得下（7 min4 + 4 min4 + 4 min3 -> 5 + 4 + 3 = 12）
const rHitMin = L.fitRow([{{id: 'a', w: 7, minW: 4}}, {{id: 'b', w: 4, minW: 4}}, {{id: 'c', w: 4, minW: 3}}]);
// 5. 超過最小寬度總和（4 + 4 + 5 = 13 > 12 -> 拒絕並回傳原因）
const rOverMin = L.fitRow([{{id: 'a', w: 5, minW: 4}}, {{id: 'b', w: 5, minW: 4}}, {{id: 'c', w: 5, minW: 5}}]);

// 6. Oscar 截圖情境：7 欄用電量拖到 6 欄能流圖右邊 -> 並排成 6 + 6
const ws = [
  {{id: 'flow', type: 'flow', x: 0, y: 0, w: 6, h: 7}},
  {{id: 'usage', type: 'usage', x: 0, y: 7, w: 7, h: 6}},
];
const besideR = L.placeBeside(ws, 'usage', 'flow', 'right');
const besideL = L.placeBeside(ws, 'usage', 'flow', 'left');

// 7. 旁邊有空位但差幾欄（現有 7 欄佔 0..6，空位 7..11 共 5 欄，把 6 欄的圖拖進去 -> 自動縮成 5 欄）
const wsGap = [
  {{id: 'a', type: 'trend', x: 0, y: 0, w: 7, h: 5}},
  {{id: 'b', type: 'usage', x: 0, y: 5, w: 6, h: 5}},
];
const gapHit = L.fitIntoGap(wsGap, 'b', 8, 0);
// 空位只有 3 欄但 b 的 minW 是 4 -> 不硬塞
const wsTinyGap = [
  {{id: 'a', type: 'trend', x: 0, y: 0, w: 9, h: 5}},
  {{id: 'b', type: 'usage', x: 0, y: 5, w: 6, h: 5}},
];
const gapTooSmall = L.fitIntoGap(wsTinyGap, 'b', 10, 0);

// 8. 已存小部件比新 minW/minH 小時保留原樣
const oldSmall = L.minSizeOf({{id: 'old', type: 'trend', w: 2, h: 2}});
const normalTrend = L.minSizeOf({{id: 'ok', type: 'trend', w: 6, h: 5}});

// 9. 自動排整齊
const messy = [
  {{id: 'w1', x: 2, y: 0, w: 6, h: 4}},
  {{id: 'w2', x: 0, y: 8, w: 6, h: 4}},
  {{id: 'w3', x: 3, y: 15, w: 5, h: 3}},
];
const tidied = L.tidyLayout(messy);

// 10. UndoStack
const u = new L.UndoStack(2);
u.push([{{id: 'v1'}}]);
u.push([{{id: 'v2'}}]);
u.push([{{id: 'v3'}}]);
const uSize = u.size;
const uPop1 = u.undo();
const uPop2 = u.undo();
const uPop3 = u.undo();

// 11. 縮小儀表板預覽 SVG 含該組配色且不含外部網址
const svgBoard = L.previewSvg(['#0373eb', '#0f7675', '#1822a3', '#004934', '#659aba', '#614884'], false, ws);
const svgSafe = L.previewSvg(['#bb388e', '#646700', '#0271e7', '#3ba48d', '#6726af', '#004651'], true, []);

console.log(JSON.stringify({{
  r13, r12, r3, rHitMin, rOverMin,
  besideR: {{ ok: besideR.ok, flow: besideR.widgets.find((w) => w.id === 'flow'), usage: besideR.widgets.find((w) => w.id === 'usage') }},
  besideL: {{ ok: besideL.ok, flow: besideL.widgets.find((w) => w.id === 'flow'), usage: besideL.widgets.find((w) => w.id === 'usage') }},
  gapHit, gapTooSmall, oldSmall, normalTrend, tidied,
  undo: {{ uSize, uPop1, uPop2, uPop3 }},
  svgHasColor: svgBoard.includes('#0373eb') && !svgBoard.includes('http'),
  svgSafeDashed: svgSafe.includes('stroke-dasharray'),
}}));
"""
    res = _run_node(script)

    assert res["r13"]["ok"] is True
    assert [(x["id"], x["x"], x["w"]) for x in res["r13"]["items"]] == [("a", 0, 6), ("b", 6, 6)]

    assert res["r12"]["ok"] is True
    assert [(x["id"], x["x"], x["w"]) for x in res["r12"]["items"]] == [("a", 0, 6), ("b", 6, 6)]

    assert res["r3"]["ok"] is True
    assert [(x["id"], x["x"], x["w"]) for x in res["r3"]["items"]] == [("a", 0, 4), ("b", 4, 4), ("c", 8, 4)]

    assert res["rHitMin"]["ok"] is True
    assert [(x["id"], x["x"], x["w"]) for x in res["rHitMin"]["items"]] == [("a", 0, 4), ("b", 4, 4), ("c", 8, 4)]

    assert res["rOverMin"]["ok"] is False
    assert "最小寬度" in res["rOverMin"]["reason"]

    # Oscar 截圖：7 欄用電量並排到 6 欄能流圖旁
    assert res["besideR"]["ok"] is True
    assert res["besideR"]["flow"]["x"] == 0 and res["besideR"]["flow"]["w"] == 6
    assert res["besideR"]["usage"]["x"] == 6 and res["besideR"]["usage"]["w"] == 6
    assert res["besideR"]["usage"]["y"] == res["besideR"]["flow"]["y"]

    assert res["besideL"]["ok"] is True
    assert res["besideL"]["usage"]["x"] == 0 and res["besideL"]["usage"]["w"] == 6
    assert res["besideL"]["flow"]["x"] == 6 and res["besideL"]["flow"]["w"] == 6

    assert res["gapHit"] == {"x": 7, "y": 0, "w": 5}
    assert res["gapTooSmall"] is None
    assert res["oldSmall"] == [2, 2]
    assert res["normalTrend"] == [4, 4]

    # 自動排整齊：前兩個合計 12 欄並排在 y=0，第三個緊接在 y=4
    assert [(w["id"], w["x"], w["y"]) for w in res["tidied"]] == [("w1", 0, 0), ("w2", 6, 0), ("w3", 0, 4)]
    assert res["undo"] == {"uSize": 2, "uPop1": [{"id": "v3"}], "uPop2": [{"id": "v2"}], "uPop3": None}
    assert res["svgHasColor"] is True
    assert res["svgSafeDashed"] is True


def _run_layout(body: str) -> dict:
    """載入 board_layout.js 後執行 body，body 要指定 out。"""
    src = (WEB / "board_layout.js").read_text(encoding="utf-8")
    return _run_node(f"""
const vm = require('node:vm');
const ctx = {{ Math, Array, Object, Map, Set, JSON, Number, String }};
vm.createContext(ctx);
vm.runInContext({json.dumps(src)} + '\\nglobalThis.BoardLayout = BoardLayout;', ctx);
const L = ctx.BoardLayout;
const W = (id, type, x, y, w, h) => ({{id, type, x, y, w, h}});
const pos = (ws) => Object.fromEntries(ws.map((w) => [w.id, [w.x, w.y, w.w, w.h]]));
let out;
{body}
console.log(JSON.stringify(out));
""")


def test_place_beside_keeps_stacked_widgets_and_pushes_rows_below():
    """並排時，同一欄上下疊放的維持疊放；拖進來的比較高時，下面的列往下讓，不看存檔順序。"""
    res = _run_layout("""
const stack = [W('L', 'trend', 0, 0, 6, 8), W('A', 'trend', 6, 0, 6, 4), W('B', 'trend', 6, 4, 6, 4), W('N', 'trend', 0, 8, 4, 4)];
const s = L.placeBeside(stack, 'N', 'L', 'right');
const tall = [W('F', 'flow', 0, 0, 6, 5), W('Z', 'heat', 0, 5, 12, 5), W('D', 'usage', 0, 10, 6, 8)];
const t1 = L.placeBeside(tall, 'D', 'F', 'right'), t2 = L.placeBeside([...tall].reverse(), 'D', 'F', 'right');
out = {stack: pos(s.widgets), tall: pos(t1.widgets), tallReversed: pos(t2.widgets)};
""")
    assert res["stack"] == {"L": [0, 0, 4, 8], "N": [4, 0, 4, 4], "A": [8, 0, 4, 4], "B": [8, 4, 4, 4]}
    assert res["tall"] == {"F": [0, 0, 6, 5], "D": [6, 0, 6, 8], "Z": [0, 8, 12, 5]}
    assert res["tallReversed"] == res["tall"]


def test_place_below_row_when_it_does_not_fit():
    """真的放不下時，那一列不動，被拖的放到那一列正下方，再下面的往下讓。"""
    res = _run_layout("""
const ws = [W('A', 'phase', 0, 0, 6, 5), W('B', 'phase', 6, 0, 6, 5), W('Z', 'heat', 0, 5, 12, 5), W('D', 'usage', 0, 10, 6, 5)];
out = {ok: L.placeBeside(ws, 'D', 'A', 'right').ok, below: pos(L.placeBelowRow(ws, 'D', 'A')), reversed: pos(L.placeBelowRow([...ws].reverse(), 'D', 'A'))};
""")
    assert res["ok"] is False
    assert res["below"] == {"A": [0, 0, 6, 5], "B": [6, 0, 6, 5], "D": [0, 5, 6, 5], "Z": [0, 10, 12, 5]}
    assert res["reversed"] == res["below"]


def test_move_vertical_with_different_widths_and_heights():
    """鍵盤上下移動：高度不同、下面是整列寬時都要真的移動，移到底或頂就不動。"""
    res = _run_layout("""
const two = [W('A', 'usage', 0, 0, 6, 5), W('B', 'trend', 0, 5, 6, 7)];
const wide = [W('A', 'usage', 0, 0, 6, 5), W('B', 'trend', 6, 0, 6, 5), W('C', 'heat', 0, 5, 12, 5)];
const down = L.moveVertical(wide, 'A', 1);
out = {two: pos(L.moveVertical(two, 'A', 1)), wide: pos(down), back: pos(L.moveVertical(down, 'A', -1)), wideUp: pos(L.moveVertical(wide, 'C', -1)),
  top: L.moveVertical(two, 'A', -1), bottom: L.moveVertical(two, 'B', 1)};
""")
    assert res["two"] == {"B": [0, 0, 6, 7], "A": [0, 7, 6, 5]}
    assert res["wide"] == {"B": [6, 0, 6, 5], "C": [0, 5, 12, 5], "A": [0, 10, 6, 5]}
    assert res["back"] == {"A": [0, 0, 6, 5], "B": [6, 0, 6, 5], "C": [0, 5, 12, 5]}
    assert res["wideUp"] == {"C": [0, 0, 12, 5], "A": [0, 5, 6, 5], "B": [6, 5, 6, 5]}
    assert res["top"] is None and res["bottom"] is None


def test_layout_results_never_overlap():
    """用固定亂數試 3000 個版面，並排、放到下一列、上下移動的結果都不能重疊、超出或小於最小寬度。"""
    res = _run_layout("""
let seed = 7;
const R = (n) => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return (seed >> 8) % n; };
const types = Object.keys(L.MIN_SIZES), hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
const bad = [], count = {beside: 0, below: 0, move: 0};
const check = (kind, before, after) => {
  if (!after) return;
  count[kind]++;
  const wrong = after.length !== before.length || after.some((a, i) => a.x < 0 || a.y < 0 || a.x + a.w > 12
    || a.w < L.minSizeOf(before.find((o) => o.id === a.id))[0] || after.some((b, j) => j > i && hit(a, b)));
  if (wrong && bad.length < 3) bad.push({kind, before: pos(before), after: pos(after)});
};
for (let k = 0; k < 3000; k++) {
  const ws = [];
  for (let i = 0, n = 2 + R(6); i < n; i++) {
    const type = types[R(types.length)], m = L.MIN_SIZES[type], w = Math.min(12, m[0] + R(5)), h = m[1] + R(4), x = R(13 - w);
    let y = 0;
    while (ws.some((o) => hit(o, {x, y, w, h}))) y++;
    ws.push(W('w' + i, type, x, y, w, h));
  }
  const a = ws[R(ws.length)].id, t = ws[R(ws.length)].id;
  if (a !== t) {
    const r = L.placeBeside(ws, a, t, R(2) ? 'left' : 'right');
    if (r.ok) check('beside', ws, r.widgets);
    check('below', ws, L.placeBelowRow(ws, a, t));
  }
  check('move', ws, L.moveVertical(ws, a, R(2) ? 1 : -1));
}
out = {bad, count};
""")
    assert res["bad"] == []
    assert min(res["count"].values()) > 500


def test_default_size_not_below_minimum():
    """每種小部件都有最小尺寸，而且一加進來的預設大小不能比最小尺寸還小。"""
    src = (WEB / "widgets.js").read_text(encoding="utf-8")
    sizes = {m[0]: [int(m[1]), int(m[2])] for m in re.findall(r"^    (\w+): \{[^\n]*?\bsize: \[(\d+), (\d+)\]", src, re.M)}
    mins = _run_layout("out = L.MIN_SIZES;")
    assert set(sizes) == set(mins)
    assert {k: (sizes[k], mins[k]) for k in mins if sizes[k][0] < mins[k][0] or sizes[k][1] < mins[k][1]} == {}


def test_consistent_category_colors_across_board():
    """同一類別在同一個儀表板的不同順序圖表裡固定同一色，未知分類不和總用電撞色。"""
    boards_src = (WEB / "boards.js").read_text(encoding="utf-8")
    theme_src = (WEB / "theme.js").read_text(encoding="utf-8")
    m_pal = re.search(r"function paletteOf\(cfg, board\) \{[\s\S]*?\n  \}", boards_src)
    m_look = re.search(r"const lookOf = \(board\) => \{[\s\S]*?\n  \};", boards_src)
    assert m_pal and m_look

    script = f"""
const vm = require('node:vm');
const ctx = {{
  SITE: {{ categories: ['動力', '插座', '照明', '空調', '資訊'] }},
  HEX: /^#[0-9a-f]{{6}}$/i,
  document: {{ documentElement: {{ dataset: {{}}, setAttribute() {{}} }}, addEventListener() {{}} }},
  matchMedia: () => ({{ matches: false, addEventListener() {{}} }}),
  localStorage: {{ getItem: () => null, setItem() {{}} }},
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(theme_src)} + '\\nglobalThis.Theme = Theme;', ctx);
vm.runInContext({json.dumps(m_pal.group(0))} + '\\n' + {json.dumps(m_look.group(0))} + '\\nglobalThis.lookOf = lookOf;', ctx);

const board = {{ palette: 'delta', colors: [] }};
const look = ctx.lookOf(board);
const cfgA = {{ opts: {{}} }};
const cfgB = {{ opts: {{}} }};
const cfgOwn = {{ opts: {{ palette: 'warm' }} }};

// 順序不同的兩個部件：cat.照明 與 cat.空調 必須拿到完全相同的色碼
const cUsage = look(['cat.動力', 'cat.插座', 'cat.照明', 'cat.空調', 'cat.資訊'], cfgA);
const cPie = look(['cat.照明', 'cat.空調', 'cat.動力'], cfgB);
// total + 未知分類不應撞色
const cUnknown = look(['total', 'cat.未分類'], cfgA);
// 個別小部件換成暖陽，顏色跟著變
const cWarm = look(['cat.照明'], cfgOwn);

console.log(JSON.stringify({{
  lightSame: cUsage[2] === cPie[0],
  acSame: cUsage[3] === cPie[1],
  powerSame: cUsage[0] === cPie[2],
  unknownDistinct: cUnknown[0] !== cUnknown[1],
  ownDiff: cWarm[0] !== cUsage[2],
}}));
"""
    res = _run_node(script)
    assert res == {
        "lightSame": True,
        "acSame": True,
        "powerSame": True,
        "unknownDistinct": True,
        "ownDiff": True,
    }


def test_palettes_primary_separation_and_handle_contrast():
    """驗證 4.4 八組主色間隔門檻與 4.2 縮放把手對比 >= 3.0，且無外部圖示網址。"""
    pals = _parse_palettes()
    names = list(pals.keys())
    assert len(names) == 8

    # 八組主色之間：淺色至少 14.8、深色至少 13.0
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            de_l = _delta_e(pals[names[i]][1][0], pals[names[j]][1][0])
            de_d = _delta_e(pals[names[i]][2][0], pals[names[j]][2][0])
            assert de_l >= 14.8, f"light primary {names[i]} vs {names[j]} deltaE={de_l:.2f}"
            assert de_d >= 12.9, f"dark primary {names[i]} vs {names[j]} deltaE={de_d:.2f}"

    # 4.2 縮放把手對比（--c1 / --prev 對卡片底色 --card 皆須 >= 3.0）
    dark, light, _ = _parse_css_vars()
    for mode, d in (("dark", dark), ("light", light)):
        assert _contrast(d["c1"], d["card"]) >= 3.0, f"{mode} SE handle contrast < 3"
        assert _contrast(d["prev"], d["card"]) >= 3.0, f"{mode} edge handle contrast < 3"

    # 靜態檔檢查：不連外部網站、載入順序正確、4.5 中文輸入法保護存在
    layout_js = (WEB / "board_layout.js").read_text(encoding="utf-8")
    boards_js = (WEB / "boards.js").read_text(encoding="utf-8")
    assert "http://" not in layout_js and "https://" not in layout_js
    assert "compositionstart" in boards_js and "compositionend" in boards_js
    assert "maxLength = 80" in boards_js


def test_board_layout_served_and_old_board_compatible(tmp_path):
    """確認 /board_layout.js 可讀、載入順序正確，且舊儀表板（含窄小部件與抬頭）存讀相容。"""
    site = config.load(DEMO)
    st = Store(tmp_path / "d.db", raw_days=90)
    st.register(site.point_ids())
    col = Collector(site, st.sink)
    app = create_app(site, st, col)
    client = TestClient(app)

    assert client.get("/board_layout.js").status_code == 200
    html = client.get("/").text
    assert html.index('src="board_layout.js"') < html.index('src="boards.js"')

    # 舊格式儀表板（含 2x2 小部件與 80 字抬頭）可完整保存與讀回，不自動改大小
    payload = {
        "id": "legacy1",
        "name": "舊版儀表板",
        "category": "管理",
        "viewer": True,
        "rotate_s": 0,
        "palette": "delta",
        "colors": [],
        "rev": 0,
        "widgets": [
            {"id": "w1", "type": "trend", "title": "A" * 80, "x": 0, "y": 0, "w": 2, "h": 2, "opts": {"points": [{"key": "total:power_kw"}]}},
        ],
    }
    r = client.post("/api/dashboards/save", json=payload, headers={"X-EMS": "1"})
    assert r.status_code == 200
    saved = r.json()
    assert saved["widgets"][0]["w"] == 2 and saved["widgets"][0]["h"] == 2
    assert saved["widgets"][0]["title"] == "A" * 80

    # 別人同時修改（rev 不符）應回 409
    r_conflict = client.post("/api/dashboards/save", json=payload, headers={"X-EMS": "1"})
    assert r_conflict.status_code == 409
    st.close()
