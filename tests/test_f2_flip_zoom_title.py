"""F2：翻頁後放大的標題維持翻到的那一期（任務單 24-8，4.10）。"""
import calendar
import json

from tests.test_flip_table import _js
from tests.test_widgets_layout import _run_node

OFF = 8 * 3600


def test_f2_flip_zoom_title_trend_and_mixed_small_and_enlarge():
    """度數與功率的趨勢圖、綜合圖：翻頁→放大→縮小→還原→再翻→回到現在，小圖與放大視窗標題皆維持翻期、縮放列與檔名維持放大範圍。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2027, 1, 1, 14, 37)

    from meter_ems.quantities import QUANTITIES
    from meter_ems.units import choices
    qs = {k: {"name": v.name, "unit": v.unit, "group": v.group, "digits": v.digits,
              "counter": v.counter, "use": v.use, "states": v.states, "dim": v.dim,
              "units": [] if v.states else choices(v.dim)} for k, v in QUANTITIES.items()}
    site = {
        "name": "測試廠", "utc_offset_h": 8, "categories": ["空調"],
        "places": [], "equips": [], "boards": {}, "quantities": qs,
        "circuits": [{"id": "m1", "name": "冰機1", "role": "branch", "category": "空調",
                      "quantities": ["power_kw", "energy_kwh"]}],
    }

    out = _run_node(f"""
const vm = require('node:vm');
const SITE = {json.dumps(site, ensure_ascii=False)};
const NOW = {now};

function makeEl(tag = 'div') {{
  const cls = new Set(), attrs = {{}}, children = [];
  const e = {{
    tagName: tag.toUpperCase(), isConnected: true, clientWidth: 640, clientHeight: 320,
    offsetHeight: 40, scrollHeight: 300, scrollWidth: 600,
    innerHTML: '', textContent: '', value: '', hidden: false, disabled: false, dataset: {{}},
    style: {{setProperty() {{}}, removeProperty() {{}}}},
    classList: {{
      add(...a) {{ a.forEach((x) => cls.add(x)); }},
      remove(...a) {{ a.forEach((x) => cls.delete(x)); }},
      toggle(x, on) {{ if (on == null) on = !cls.has(x); on ? cls.add(x) : cls.delete(x); return on; }},
      contains(x) {{ return cls.has(x); }},
    }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return attrs[k] ?? null; }},
    addEventListener() {{}}, removeEventListener() {{}},
    querySelector: () => null, querySelectorAll: () => [],
    append(...xs) {{ children.push(...xs); }}, remove() {{}}, showModal() {{}}, close() {{}},
    getBoundingClientRect: () => ({{left: 0, right: 640, top: 0, bottom: 320}}),
    children,
  }};
  return e;
}}

const dialogs = [];
const ctx = {{
  SITE, DAY: 86400, ME: {{user: {{role: 'engineer'}}}}, PAGES: {{}},
  ICONS: {{chart: 'C', table: 'T', download: 'D', close: 'X'}},
  nowS: () => NOW,
  nf: (v, d = 0) => v == null ? '—' : Number(v).toLocaleString('en-US', {{minimumFractionDigits: d, maximumFractionDigits: d}}),
  esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${{c.charCodeAt(0)}};`),
  local: (t) => new Date((t + 28800) * 1000),
  toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
  md: (t) => new Date((t + 28800) * 1000).toISOString().slice(5, 10),
  kwh: (v) => v == null ? '—' : String(v),
  isGroup: (id) => id === 'total' || id.startsWith('cat.'), groupName: (s) => s,
  circuitOf: (id) => SITE.circuits.find((c) => c.id === id), ownName: () => '',
  qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [], full: (v) => Math.round(v * 100) + '%',
  api: async (p) => {{
    if (p.startsWith('usage?')) {{
      return {{series: [{{key: 'm1', points: [[NOW - 100800, 12], [NOW - 97200, 15], [NOW - 93600, 18]]}}]}};
    }}
    return {{bucket: 3600, series: [{{key: 'm1:power_kw', points: [[NOW - 100800, 42, 40, 45], [NOW - 97200, 48, 45, 50]]}}]}};
  }},
  el: (html) => {{
    const d = makeEl('dialog');
    d._html = html;
    const sp = makeEl('span');
    const bk = makeEl('button');
    const pv = makeEl('button');
    const nx = makeEl('button');
    const tb = makeEl('button');
    const body = makeEl('div');
    const btns = {{}};
    for (const k of ['prev', 'next', 'back', 'tbl']) {{
      const b = makeEl('button'); b.dataset.big = k; btns[k] = b;
    }}
    d.querySelector = (s) => ({{
      '.b-span': sp, '[data-big=back]': bk, '[data-big=prev]': pv, '[data-big=next]': nx,
      '[data-big=tbl]': tb, '.w-body': body, '[role=status]': makeEl('span'),
    }}[s] || null);
    d.querySelectorAll = (s) => s === '[data-big]' ? Object.values(btns) : [];
    d._refs = {{sp, bk, pv, nx, tb, body, btns}};
    dialogs.push(d);
    return d;
  }},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  addEventListener() {{}}, removeEventListener() {{}},
  localStorage: {{getItem: () => null, setItem() {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  matchMedia: () => ({{matches: false}}),
  document: {{
    documentElement: {{dataset: {{}}}},
    body: makeEl('body'),
    addEventListener() {{}},
    querySelectorAll: () => [],
    createElement: (t) => {{
      if (t === 'template') {{
        const tpl = {{_html: '', content: {{firstElementChild: null}}}};
        Object.defineProperty(tpl, 'innerHTML', {{
          set(html) {{
            const d = makeEl('dialog');
            d._html = html;
            const sp = makeEl('span');
            const bk = makeEl('button');
            const pv = makeEl('button');
            const nx = makeEl('button');
            const tb = makeEl('button');
            const body = makeEl('div');
            const btns = {{}};
            for (const k of ['prev', 'next', 'back', 'tbl']) {{
              const b = makeEl('button'); b.dataset.big = k; btns[k] = b;
            }}
            d.querySelector = (s) => ({{
              '.b-span': sp, '[data-big=back]': bk, '[data-big=prev]': pv, '[data-big=next]': nx,
              '[data-big=tbl]': tb, '.w-body': body, '[role=status]': makeEl('span'),
            }}[s] || null);
            d.querySelectorAll = (s) => s === '[data-big]' ? Object.values(btns) : [];
            d._refs = {{sp, bk, pv, nx, tb, body, btns}};
            dialogs.push(d);
            tpl.content.firstElementChild = d;
          }},
        }});
        return tpl;
      }}
      return makeEl(t);
    }},
  }},
  echarts: {{init: () => ({{resize() {{}}, setOption() {{}}, dispose() {{}}, on() {{}}, off() {{}}, getZr: () => ({{on() {{}}, off() {{}}}})}})}},
  console, setTimeout, clearTimeout, setInterval: () => 1, clearInterval() {{}},
}};
vm.createContext(ctx);
for (const [src, name] of [
  [{_js("theme.js")}, 'Theme'],
  [{_js("zoom.js")}, 'Zoom'],
  [{_js("plot.js")}, 'Plot'],
  [{_js("board_layout.js")}, 'BoardLayout'],
  [{_js("widgets.js")}, 'Widgets'],
]) vm.runInContext(src + `\\nglobalThis.${{name}} = ${{name}};`, ctx);

const boardsRaw = {_js("boards.js")};
const boardsTest = boardsRaw.replace(
  "return ['儀表板', page, 0];",
  "globalThis._BT = {{B, makeZoom, applyWidgetFlip, enlarge, outerOf}}; return ['儀表板', page, 0];"
);
vm.runInContext(boardsTest, ctx);
const W = ctx.Widgets, Z = ctx.Zoom, {{B, makeZoom, applyWidgetFlip, enlarge, outerOf}} = ctx._BT;
W.View.prototype.draw = function() {{}};
B.cur = {{id: 'b1', name: '測試', palette: 'delta', widgets: []}};
B.draft = null; B.kiosk = false; B.page = '';

const look = Object.assign((ids) => ids.map(() => '#2685ff'), {{isSafe: () => false, eight: () => Array(8).fill('#2685ff')}});

async function runCase(type, key) {{
  const w = {{id: `${{type}}_${{key}}`, type, opts: {{points: [{{key}}], range: '24h'}}}};
  let v;
  const z = makeZoom(w, {{getFlip: () => v?.flip || null, getActual: () => v?.actual || null}});
  v = new W.View(makeEl('div'), w, look, false, z, () => null);
  v.draw = () => {{}};
  B.views.set(w.id, v);
  B.zooms.set(w.id, z);

  // 1. 初始載入
  await v.load();

  // 2. 往前翻一期
  const f1 = W.stepFlip(w, null, -1, NOW);
  applyWidgetFlip(v, z, w, f1, () => {{}});
  await v.load();
  const titleAfterFlip1 = W.timeText(w, null, v.flip, null, v.actual);
  const hadActual = Array.isArray(v.actual);
  const fileAfterFlip1 = W.windowOf(w, null, v.flip, null, NOW, v.actual).file;
  const outerBeforeZoom = outerOf(w, () => v.flip, () => v.actual)();

  // 3. 在翻期上放大兩層（6 小時、再縮成 2 小時）
  const [a0, b0] = outerBeforeZoom;
  const zRange1 = [a0 + 4 * 3600, a0 + 10 * 3600];
  const zRange2 = [a0 + 5 * 3600, a0 + 7 * 3600];
  z.set(zRange1[0], zRange1[1]);
  await v.load();
  const titleAfterZoom1 = W.timeText(w, null, v.flip, null, v.actual);
  const barRangeZoom1 = Z.fmtRange(z.range[0], z.range[1], false, 28800, NOW);
  const fileAfterZoom1 = W.windowOf(w, null, v.loaded.flip, v.loaded.range, NOW, v.loaded.actual).file;
  const loadedActualPreserved = !hadActual || (Array.isArray(v.loaded.actual) && v.loaded.actual[0] === outerBeforeZoom[0] && v.loaded.actual[1] === outerBeforeZoom[1]);

  z.set(zRange2[0], zRange2[1]);
  await v.load();
  const titleAfterZoom2 = W.timeText(w, null, v.flip, null, v.actual);

  // 4. 在「已放大」狀態打開放大視窗（enlarge）：標題也要維持翻期，縮放範圍維持 zRange2
  dialogs.length = 0;
  enlarge(w);
  const bigD = dialogs[0];
  const bigV = [...B.openViews].at(-1);
  bigV.draw = () => {{}};
  await bigV.load();
  const bigTitleInitial = bigD._refs.sp.textContent;
  bigV.zoom.set(a0 + 5 * 3600 + 1800, a0 + 6 * 3600 + 1800);
  await bigV.load();
  const bigTitleZoomed = bigD._refs.sp.textContent;
  // 放大視窗內縮小（zoom 2x）與還原
  bigV.zoom.zoom(2);
  await bigV.load();
  const bigTitleAfterZoomOut = bigD._refs.sp.textContent;
  bigV.zoom.clear();
  await bigV.load();
  const bigTitleAfterReset = bigD._refs.sp.textContent;
  // 放大視窗內再往前翻一期、放大、再回到現在
  bigD._refs.btns.prev.onclick();
  await bigV.load();
  const bigTitleFlip2 = bigD._refs.sp.textContent;
  const bigOuter2 = bigV.zoom.outer();
  bigV.zoom.set(bigOuter2[0] + 3600, bigOuter2[0] + 5 * 3600);
  await bigV.load();
  const bigTitleFlip2Zoomed = bigD._refs.sp.textContent;
  bigD._refs.btns.back.onclick();
  await bigV.load();
  const bigTitleBackLive = bigD._refs.sp.textContent;
  const bigBackHidden = bigD._refs.bk.hidden;
  B.openViews.delete(bigV);

  // 5. 回到小圖：縮小（zoom 2x）→ 退回一層 → 還原 → 再往前翻一期 → 回到現在
  z.zoom(2);
  await v.load();
  const titleAfterZoomOut = W.timeText(w, null, v.flip, null, v.actual);
  z.back();
  await v.load();
  const titleAfterBack = W.timeText(w, null, v.flip, null, v.actual);
  z.clear();
  await v.load();
  const titleAfterReset = W.timeText(w, null, v.flip, null, v.actual);
  const fileAfterReset = W.windowOf(w, null, v.flip, null, NOW, v.actual).file;
  const outerAfterReset = outerOf(w, () => v.flip, () => v.actual)();

  const f2 = W.stepFlip(w, v.flip, -1, NOW);
  applyWidgetFlip(v, z, w, f2, () => {{}});
  await v.load();
  const titleAfterFlip2 = W.timeText(w, null, v.flip, null, v.actual);

  applyWidgetFlip(v, z, w, null, () => {{}});
  await v.load();
  const fiBackLive = W.flipInfo(w, null, v.flip, NOW);

  return {{
    type, key,
    actualSet: hadActual,
    loadedActualPreserved,
    titleAfterFlip1, titleAfterZoom1, titleAfterZoom2, titleAfterZoomOut, titleAfterBack, titleAfterReset,
    barRangeZoom1,
    fileAfterFlip1, fileAfterZoom1, fileAfterReset,
    outerSame: outerBeforeZoom[0] === outerAfterReset[0] && outerBeforeZoom[1] === outerAfterReset[1],
    titleAfterFlip2,
    flip2Different: titleAfterFlip2 !== titleAfterFlip1,
    backLive: !fiBackLive.flipped,
    bigTitleInitial, bigTitleZoomed, bigTitleAfterZoomOut, bigTitleAfterReset,
    bigTitleFlip2, bigTitleFlip2Zoomed, bigTitleBackLive, bigBackHidden,
  }};
}}

(async () => {{
  const results = [];
  for (const type of ['trend', 'mixed']) {{
    for (const key of ['m1:energy_kwh', 'm1:power_kw']) {{
      results.push(await runCase(type, key));
    }}
  }}
  console.log(JSON.stringify(results));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
""")

    assert len(out) == 4
    for r in out:
        assert r["actualSet"] is (r["key"] == "m1:energy_kwh"), r
        assert r["loadedActualPreserved"] is True, r
        # 小圖：翻期後放大、再放大、縮小、退回一層、還原，標題始終等於翻到的那一期
        assert r["titleAfterZoom1"] == r["titleAfterFlip1"], r
        assert r["titleAfterZoom2"] == r["titleAfterFlip1"], r
        assert r["titleAfterZoomOut"] == r["titleAfterFlip1"], r
        assert r["titleAfterBack"] == r["titleAfterFlip1"], r
        assert r["titleAfterReset"] == r["titleAfterFlip1"], r
        # 縮放列顯示放大範圍（與翻期標題不同），且放大時下載檔名用放大範圍、還原後回翻期檔名
        assert r["barRangeZoom1"] != r["titleAfterFlip1"], r
        assert r["fileAfterZoom1"] != r["fileAfterFlip1"], r
        assert r["fileAfterReset"] == r["fileAfterFlip1"], r
        assert r["outerSame"] is True, r
        # 再翻一期標題會更新，回到現在不再是翻期狀態
        assert r["flip2Different"] is True, r
        assert r["backLive"] is True, r
        # 放大視窗：從已放大狀態打開、再放大、縮小、還原、再翻一期並放大、回到現在，標題全程正確
        assert r["bigTitleInitial"] == r["titleAfterFlip1"], r
        assert r["bigTitleZoomed"] == r["titleAfterFlip1"], r
        assert r["bigTitleAfterZoomOut"] == r["titleAfterFlip1"], r
        assert r["bigTitleAfterReset"] == r["titleAfterFlip1"], r
        assert r["bigTitleFlip2"] == r["titleAfterFlip2"], r
        assert r["bigTitleFlip2Zoomed"] == r["titleAfterFlip2"], r
        assert r["bigBackHidden"] is True, r
