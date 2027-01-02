"""儀表板圖表切換成表格、往前往後翻一期（任務單 24-4：P0～P2、T1～T2）。"""
import calendar
import json

from tests.test_widgets_layout import WEB, _run_node

DAY, OFF = 86400, 8 * 3600


def _js(name: str) -> str:
    return json.dumps((WEB / name).read_text(encoding="utf-8"))


def _widgets_vm(body: str, now_ts: int) -> dict:
    """載入真實的 theme / zoom / plot / widgets，搭配含千分位的 nf 與 ResizeObserver 假物件。"""
    from meter_ems.quantities import QUANTITIES
    from meter_ems.units import choices
    qs = {k: {"name": v.name, "unit": v.unit, "group": v.group, "digits": v.digits,
              "counter": v.counter, "use": v.use, "states": v.states, "dim": v.dim,
              "units": [] if v.states else choices(v.dim)} for k, v in QUANTITIES.items()}
    site = {
        "name": "測試廠", "utc_offset_h": 8, "categories": ["空調", "照明"],
        "places": [], "equips": [], "boards": {}, "quantities": qs,
        "circuits": [{"id": "m1", "name": "冰機1", "role": "branch", "category": "空調",
                      "quantities": ["power_kw", "energy_kwh", "temp_c"]}],
    }
    return _run_node(f"""
const vm = require('node:vm');
const SITE = {json.dumps(site, ensure_ascii=False)};
const NOW = {now_ts};
const ctx = {{
  SITE, DAY: 86400, ME: {{user: {{role: 'viewer'}}}},
  nowS: () => NOW,
  nf: (v, d = 0) => v == null ? '—' : Number(v).toLocaleString('en-US', {{minimumFractionDigits: d, maximumFractionDigits: d}}),
  esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${{c.charCodeAt(0)}};`),
  local: (t) => new Date((t + 28800) * 1000),
  toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
  md: (t) => new Date((t + 28800) * 1000).toISOString().slice(5, 10),
  kwh: (v) => v == null ? '—' : Number(v).toLocaleString('en-US', {{maximumFractionDigits: 1}}),
  isGroup: (id) => id === 'total' || id.startsWith('cat.'), groupName: (s) => s,
  circuitOf: (id) => SITE.circuits.find((c) => c.id === id), ownName: () => '',
  qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [], full: (v) => Math.round(v * 100) + '%',
  api: async () => ({{}}),
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  addEventListener() {{}}, removeEventListener() {{}},
  localStorage: {{getItem: () => null, setItem() {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  document: {{documentElement: {{dataset: {{}}}}, addEventListener() {{}}, querySelectorAll: () => []}},
  console, setTimeout, clearTimeout,
}};
vm.createContext(ctx);
for (const [src, name] of [
  [{_js("theme.js")}, 'Theme'],
  [{_js("zoom.js")}, 'Zoom'],
  [{_js("plot.js")}, 'Plot'],
  [{_js("widgets.js")}, 'Widgets'],
]) vm.runInContext(src + `\\nglobalThis.${{name}} = ${{name}};`, ctx);
const W = ctx.Widgets, Zoom = ctx.Zoom;
(async () => {{
{body}
}})().then((r) => console.log(JSON.stringify(r))).catch((e) => {{ console.error(e); process.exit(1); }});
""")


def _zoom_vm(body: str) -> dict:
    src = (WEB / "zoom.js").read_text(encoding="utf-8")
    return _run_node(f"""
const vm = require('node:vm');
const ctx = {{ Math, Date, Number, String, Array, Object, Map, Set, JSON, addEventListener() {{}}, document: {{}} }};
vm.createContext(ctx);
vm.runInContext({json.dumps(src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
const Z = ctx.Zoom;
const out = (() => {{
{body}
}})();
console.log(JSON.stringify(out));
""")


def test_p0_flip_span_all_rows_calendar_edges_and_roundtrip():
    """P0：所有日曆期間翻期（含跨年、2 月、閏年、31→30 天、往前 3 次再往後 3 次、不重疊不漏、過半夜不動）。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    # 台北 2027-01-01 01:00（UTC 還是 2026-12-31 17:00，驗證只用案場時區）
    jan1 = at(2027, 1, 1, 1, 0)
    mar15_26 = at(2026, 3, 15, 10, 0)
    mar15_28 = at(2028, 3, 15, 10, 0)     # 閏年
    oct15_26 = at(2026, 10, 15, 10, 0)
    dec15_26 = at(2026, 12, 15, 10, 0)
    dec30_26 = at(2026, 12, 30, 23, 55)
    dec31_26 = at(2026, 12, 31, 0, 5)     # 過半夜 10 分鐘後

    out = _zoom_vm(f"""
const OFF = {OFF}, D = {DAY};
// 1. 跨年與台北 01:00（UTC 仍前一天）
const crossYear = {{
  todayBack: Z.flipSpan('today', -1, {jan1}, OFF, 'days'),
  todayBackThenFwd: Z.flipSpan(Z.flipSpan('today', -1, {jan1}, OFF, 'days'), 1, {jan1}, OFF, 'days'),
  monthBack: Z.flipSpan('month', -1, {jan1}, OFF, 'month'),
  monthBackThenFwd: Z.flipSpan(Z.flipSpan('month', -1, {jan1}, OFF, 'month'), 1, {jan1}, OFF, 'month'),
  custom1DayOnJan1: Z.flipSpan('2027-01-01~2027-01-01', -1, {jan1}, OFF),  // 1 號到今天只有 1 天：按天翻，不按月
  fmtCrossYear: Z.fmtRange({jan1} - 7200, {jan1}, false, OFF, {jan1}),
}};

// 2. 2 月平年（28 天）、閏年（29 天）、31 天月翻到 30 天月
const febNonLeap = Z.flipSpan('month', -1, {mar15_26}, OFF);
const febLeap = Z.flipSpan('month', -1, {mar15_28}, OFF);
const octToSep = Z.flipSpan('2026-10-01~2026-10-31', -1, {dec15_26}, OFF);
const sepToOct = Z.flipSpan(octToSep, 1, {dec15_26}, OFF);
const mtdDec15 = Z.flipSpan('2026-12-01~2026-12-15', -1, {dec15_26}, OFF);  // 1 號到今天（不只一天）→ 上個月整月
const mtdBack = Z.flipSpan(mtdDec15, 1, {dec15_26}, OFF);

// 3. 每一種期間往前翻 3 次再往後翻 3 次，確認前後相接不重疊也不漏，且包含昨天、上個月都能回到原選項
const roundtrip = (start, now, hint) => {{
  let cur = start, seq = [cur];
  const ranges = [Z.pageRange(cur, now, OFF)];
  for (let i = 0; i < 3; i++) {{
    cur = Z.flipSpan(cur, -1, now, OFF, hint, start);
    seq.push(cur);
    ranges.push(Z.pageRange(cur, now, OFF));
  }}
  let contiguous = true;
  for (let i = 1; i < ranges.length; i++) {{
    // 往前一期：前一期 end 必須剛好等於這期 from（對「本月」來說 end 是下月 1 號，所以比較 m0）
    if (ranges[i].end !== ranges[i - 1].from) contiguous = false;
  }}
  for (let i = 0; i < 3; i++) cur = Z.flipSpan(cur, 1, now, OFF, hint, start);
  const backRange = Z.pageRange(cur, now, OFF);
  return {{
    start, endSpan: cur, contiguous,
    sameWindow: backRange.from === ranges[0].from && backRange.end === ranges[0].end,
    seq,
  }};
}};

const rts = {{
  today: roundtrip('today', {dec15_26}, Z.spanHint('today', {dec15_26}, OFF)),
  yesterday: roundtrip('yesterday', {dec15_26}, Z.spanHint('yesterday', {dec15_26}, OFF)),
  d7: roundtrip('7d', {dec15_26}, Z.spanHint('7d', {dec15_26}, OFF)),
  d30: roundtrip('30d', {dec30_26}, Z.spanHint('30d', {dec30_26}, OFF)),            // 12/30 往回 30 天剛好是 11 月整月，測 hint='days' 不跑掉
  month: roundtrip('month', {dec15_26}, Z.spanHint('month', {dec15_26}, OFF)),
  last_month: roundtrip('last_month', {dec15_26}, Z.spanHint('last_month', {dec15_26}, OFF)),
  custom5: roundtrip('2026-12-01~2026-12-05', {dec15_26}, Z.spanHint('2026-12-01~2026-12-05', {dec15_26}, OFF)),
  customMonth: roundtrip('2026-10-01~2026-10-31', {dec15_26}, Z.spanHint('2026-10-01~2026-10-31', {dec15_26}, OFF)),
}};

// 4. 往後翻超過今天停在最新、已經最新不能按、翻到以前過半夜不動
const clampCustom5 = Z.flipSpan('2026-12-10~2026-12-14', 1, {dec15_26}, OFF);     // 12/15~12/19 超過 12/15 → 停在 12/11~12/15
const clampCustom7 = Z.flipSpan('2026-12-06~2026-12-12', 1, {dec15_26}, OFF);     // 停在最新 7 天 → 換回 '7d'
const canNext = {{
  today: Z.canFlipNext('today', {dec15_26}, OFF),
  yesterday: Z.canFlipNext('yesterday', {dec15_26}, OFF),
  d7: Z.canFlipNext('7d', {dec15_26}, OFF),
  d30: Z.canFlipNext('30d', {dec15_26}, OFF),
  month: Z.canFlipNext('month', {dec15_26}, OFF),
  last_month: Z.canFlipNext('last_month', {dec15_26}, OFF),
  pastCustom: Z.canFlipNext('2026-12-01~2026-12-05', {dec15_26}, OFF),
  todayCustom: Z.canFlipNext('2026-12-11~2026-12-15', {dec15_26}, OFF),
}};
const flippedBeforeMidnight = Z.flipSpan('today', -1, {dec30_26}, OFF, 'days');
const rBefore = Z.pageRange(flippedBeforeMidnight, {dec30_26}, OFF);
const rAfter = Z.pageRange(flippedBeforeMidnight, {dec31_26}, OFF);

return {{
  crossYear, febNonLeap, febLeap, octToSep, sepToOct, mtdDec15, mtdBack,
  rts, clampCustom5, clampCustom7, canNext,
  midnightSame: rBefore.from === rAfter.from && rBefore.end === rAfter.end,
  flippedBeforeMidnight,
}};
""")
    # 1. 跨年與案場時區
    assert out["crossYear"]["todayBack"] == "2026-12-31~2026-12-31"
    assert out["crossYear"]["todayBackThenFwd"] == "today"
    assert out["crossYear"]["monthBack"] == "2026-12-01~2026-12-31"
    assert out["crossYear"]["monthBackThenFwd"] == "month"
    assert out["crossYear"]["custom1DayOnJan1"] == "2026-12-31~2026-12-31"
    assert "2026/12/31" in out["crossYear"]["fmtCrossYear"] and "2027/1/1" in out["crossYear"]["fmtCrossYear"]

    # 2. 2 月平／閏年、31→30 天、1 號到今天
    assert out["febNonLeap"] == "2026-02-01~2026-02-28"
    assert out["febLeap"] == "2028-02-01~2028-02-29"
    assert out["octToSep"] == "2026-09-01~2026-09-30"
    assert out["sepToOct"] == "2026-10-01~2026-10-31"
    assert out["mtdDec15"] == "2026-11-01~2026-11-30"
    assert out["mtdBack"] == "month"

    # 3. 往前 3 次再往後 3 次皆相接不重疊不漏並回到原選項（含昨天、上個月）
    for k, rt in out["rts"].items():
        assert rt["contiguous"] and rt["sameWindow"] and rt["endSpan"] == rt["start"], (k, rt)

    # 4. 超過今天停在最新、canFlipNext、過半夜不變
    assert out["clampCustom5"] == "2026-12-11~2026-12-15"
    assert out["clampCustom7"] == "7d"
    assert out["canNext"] == {
        "today": False, "yesterday": True, "d7": False, "d30": False,
        "month": False, "last_month": True, "pastCustom": True, "todayCustom": False,
    }
    assert out["flippedBeforeMidnight"] == "2026-12-29~2026-12-29" and out["midnightSame"] is True


def test_p0_flip_range_usage_and_heat_days():
    """P0：趨勢圖精確到分鐘翻期、用電量看 n 格（小時／天／月與 >12 月限制）、熱圖最近 n 天翻期。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2026, 12, 15, 14, 37) + 42    # 有秒數，確認對齊分鐘

    out = _zoom_vm(f"""
const NOW = {now}, OFF = {OFF};

// 1. 趨勢圖等：3h / 24h / 7d / 30d / 1y 往前 3 次再往後 3 次回 null（恢復即時）
const spans = [10800, 86400, 604800, 2592000, 31536000];
const rangeRes = spans.map((s) => {{
  let cur = null, hist = [];
  for (let i = 0; i < 3; i++) {{ cur = Z.flipRange(cur, s, -1, NOW); hist.push(cur); }}
  const contiguous = hist[1][1] === hist[0][0] && hist[2][1] === hist[1][0] && hist.every(([a, b]) => b - a === s && a % 60 === 0);
  for (let i = 0; i < 3; i++) cur = Z.flipRange(cur, s, 1, NOW);
  return {{s, contiguous, backToLive: cur === null}};
}});

// 2. 用電量看 n 格：hour / day / month（含 12 格與 13 格禁用）
const uTest = (bucket, n) => {{
  let cur = null, hist = [];
  for (let i = 0; i < 3; i++) {{ cur = Z.flipUsage(cur, bucket, n, -1, NOW, OFF); hist.push(cur); }}
  const contiguous = hist[1][1] === hist[0][0] && hist[2][1] === hist[1][0];
  for (let i = 0; i < 3; i++) cur = Z.flipUsage(cur, bucket, n, 1, NOW, OFF);
  return {{contiguous, backToLive: cur === null, first: hist[0].map((t) => Z.isoDay(t, OFF))}};
}};
const uHour = uTest('hour', 14);
const uDay = uTest('day', 14);
const uMonth6 = uTest('month', 6);
const uMonth12 = uTest('month', 12);
const uMonth13 = Z.flipUsage(null, 'month', 13, -1, NOW, OFF);

// 3. 熱圖最近 n 天（7/14/30/60）
const h14 = (() => {{
  let cur = null, hist = [];
  for (let i = 0; i < 3; i++) {{ cur = Z.flipDays(cur, 14, -1, NOW, OFF); hist.push(cur); }}
  const rs = hist.map((s) => Z.pageRange(s, NOW, OFF));
  const contiguous = rs[1].end === rs[0].from && rs[2].end === rs[1].from;
  for (let i = 0; i < 3; i++) cur = Z.flipDays(cur, 14, 1, NOW, OFF);
  return {{hist, contiguous, backToLive: cur === null}};
}})();

return {{rangeRes, uHour, uDay, uMonth6, uMonth12, uMonth13, h14}};
""")
    assert all(x["contiguous"] and x["backToLive"] for x in out["rangeRes"])
    assert out["uHour"]["contiguous"] and out["uHour"]["backToLive"]
    assert out["uDay"]["contiguous"] and out["uDay"]["backToLive"]
    assert out["uMonth6"]["contiguous"] and out["uMonth6"]["backToLive"]
    # 2026-12 含當月 6 個月是 2026-07~12，往前一期是 2026-01-01 到 2026-07-01（完整 6 個月）
    assert out["uMonth6"]["first"] == ["2026-01-01", "2026-07-01"]
    assert out["uMonth12"]["contiguous"] and out["uMonth12"]["backToLive"]
    assert out["uMonth12"]["first"] == ["2025-01-01", "2026-01-01"]
    assert out["uMonth13"] == {"disabled": True, "why": "超過 12 個月不能翻頁"}
    assert out["h14"]["contiguous"] and out["h14"]["backToLive"]
    assert out["h14"]["hist"][0] == "2026-11-18~2026-12-01"


def test_p1_page_flip_debounce_back_and_reset_with_fake_timers():
    """P1：連按 5 次只查最後一期（用假計時器）、回到原選項、手動改期間清掉回到按鈕、編輯／全螢幕無按鈕且離開恢復預設。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2026, 12, 15, 10, 0)
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    boards_src = (WEB / "boards.js").read_text(encoding="utf-8")

    out = _run_node(f"""
const vm = require('node:vm');
const NOW = {now}, OFF = {OFF};
// 假計時器（不真的等 300ms）
let nextTid = 1, timers = new Map();
const fakeSetTimeout = (fn, ms) => {{ const id = nextTid++; timers.set(id, {{fn, ms}}); return id; }};
const fakeClearTimeout = (id) => {{ timers.delete(id); }};
const flushTimers = () => {{ const run = [...timers.entries()]; timers.clear(); run.forEach(([, t]) => t.fn()); }};

// 輕量假 DOM，足以驅動 pageBar / wireSpan / flipPage / setSpan / render 的整頁時間邏輯
const byId = new Map();
const mkNode = (tag, html = '') => {{
  const cls = new Set();
  const node = {{
    tagName: tag.toUpperCase(), innerHTML: html, value: '', textContent: '', hidden: false, disabled: false,
    className: '', id: '', dataset: {{}},
    classList: {{ add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c), toggle: (c, on) => on ? cls.add(c) : cls.delete(c) }},
    replaceWith(n) {{ curTimeBar = n; }},
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {{}}, focus() {{}},
  }};
  return node;
}};
let curTimeBar = mkNode('div'), lastBarHtml = '', reloadCalls = [];

// 剖析 pageBar() 產生的 HTML 抽出元素狀態（b-prev, b-next, b-back, b-span, b-from, b-to, b-tinfo）
function parseBar(html) {{
  lastBarHtml = html;
  byId.clear();
  for (const id of ['b-prev', 'b-next', 'b-back', 'b-span', 'b-from', 'b-to', 'b-tinfo']) {{
    if (html.includes(`id="${{id}}"`)) {{
      const n = mkNode('el');
      n.id = id;
      const mVal = new RegExp(`id="${{id}}"[^>]*value="([^"]*)"`).exec(html);
      if (mVal) n.value = mVal[1];
      n.disabled = new RegExp(`id="${{id}}"[^>]*disabled`).test(html);
      byId.set(id, n);
    }}
  }}
  const mBack = /id="b-back">([^<]+)</.exec(html);
  if (mBack && byId.get('b-back')) byId.get('b-back').textContent = mBack[1];
  return curTimeBar;
}}

const SITE = {{ name: '測試', utc_offset_h: 8, categories: [], circuits: [], quantities: {{}} }};
const ctx = {{
  Math, Date, Number, String, Array, Object, Map, Set, JSON, RegExp, URL, encodeURIComponent, decodeURIComponent,
  SITE, DAY: 86400, PAGES: {{}}, plots: [], shown: 'boards',
  setTimeout: fakeSetTimeout, clearTimeout: fakeClearTimeout, setInterval: () => 1, clearInterval() {{}},
  addEventListener() {{}}, removeEventListener() {{}},
  history: {{ replaceState() {{}} }}, location: {{ hash: '' }},
  document: {{
    activeElement: null, hidden: false, body: mkNode('body'), documentElement: {{ dataset: {{}} }},
    createElement: () => ({{ set innerHTML(h) {{ this.content = {{ firstElementChild: parseBar(h) }}; }} }}),
    getElementById: (id) => byId.get(id) || null,
    querySelector: (s) => s === '.b-time' ? curTimeBar : null,
    querySelectorAll: () => [],
    addEventListener() {{}},
  }},
  $: (s) => s.startsWith('#') ? byId.get(s.slice(1)) || null : null,
  esc: (s) => String(s ?? ''),
  nowS: () => NOW,
  toDate: (t) => new Date((t + OFF) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + OFF) * 1000).toISOString().slice(11, 16),
  api: async () => ({{}}), post: async () => ({{}}), onTheme() {{}}, clearPlots() {{}},
  Theme: {{ palette: () => ['#2685ff'], extend: () => ['#2685ff'], mix: (c) => c, lowContrast: () => false, on: () => () => {{}} }},
  BoardLayout: {{ ICONS: {{}}, UndoStack: class {{ clear() {{}} }} }},
  Widgets: {{
    TYPES: {{ trend: {{ page: true, opts: {{}} }}, heat: {{ page: true, opts: {{}} }} }},
    PALETTES: {{}}, STYLES: {{}}, AGGS: {{}}, HEX: /^#/, LINES: new Set(['trend']), ZOOMABLE: new Set(['trend']),
    follows: (w) => !w.opts?.own_time,
    timeText: (w, p) => p ? p.label : '',
    setWhere: () => null, movable: () => false, placeText: () => '', placeName: (p) => p || '全館',
  }},
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
// 暴露 boards.js 的 B、pageBar、wireSpan、flipPage、setSpan、pageSpan 供驗證
const instrumented = {json.dumps(boards_src)}.replace(
  'return [\\'儀表板\\', page, 0];',
  'globalThis.__B = {{ B, pageBar, wireSpan, flipPage, setSpan, pageSpan, reloadFollowing }}; return [\\'儀表板\\', page, 0];'
);
vm.runInContext(instrumented, ctx);

const {{ B, pageBar, wireSpan, flipPage, setSpan, pageSpan }} = ctx.__B;
const w1 = {{ id: 'w1', type: 'trend', opts: {{}} }};
const w2 = {{ id: 'w2', type: 'heat', opts: {{ own_time: true }} }};
B.cur = {{ id: 'b1', name: 'B1', span: 'month', widgets: [w1, w2] }};
const v1 = {{ el: mkNode('div'), renew() {{ reloadCalls.push(pageSpan()); }} }};
const v2 = {{ el: mkNode('div'), renew() {{ reloadCalls.push('OWN:' + pageSpan()); }} }};
B.views.set('w1', v1); B.views.set('w2', v2);

// 初始渲染整頁時間列（本月）
parseBar(pageBar()); wireSpan();
const initHasPrev = byId.has('b-prev'), initNextDisabled = byId.get('b-next').disabled, initHasBack = byId.has('b-back');

// 連按 5 次往前一期（12月 → 11、10、9、8、7 月），中間不觸發查詢，且圖已加上 loading 變淡
for (let i = 0; i < 5; i++) byId.get('b-prev').onclick();
const duringDebounceCalls = reloadCalls.length;
const duringSpan = pageSpan();
const dimmed = v1.el.classList.contains('loading');
const notDimmedOwn = !v2.el.classList.contains('loading');
const backText = byId.get('b-back')?.textContent || '';
const nextEnabled = !byId.get('b-next').disabled;

// 300ms 到期後，只查一次最後那一期（7 月）
flushTimers();
const afterCalls = [...reloadCalls];

// 按「回到本月」回到原選項且回到按鈕消失
byId.get('b-back').onclick();
const afterBackSpan = pageSpan();
const afterBackHasBtn = byId.has('b-back');

// 翻一次後再手動改選單為 7d，「回到本月」消失
byId.get('b-prev').onclick();
const flippedAgain = byId.has('b-back');
byId.get('b-span').value = '7d';
byId.get('b-span').onchange();
const manualClearedBack = !byId.has('b-back') && pageSpan() === '7d';

// 選「各小部件自己的時間」時不出現 ‹ ›
setSpan('');
const noneHasStep = byId.has('b-prev') || byId.has('b-next');

// 編輯模式與全螢幕不出現 ‹ ›，且 B.cur.span 從頭到尾沒被改過
B.draft = {{ id: 'b1', span: 'month', widgets: [] }};
parseBar(pageBar());
const editHasStep = byId.has('b-prev') || byId.has('b-next');
B.draft = null;
B.kiosk = true;
parseBar(pageBar());
const kioskHasStep = byId.has('b-prev') || byId.has('b-next');

console.log(JSON.stringify({{
  initHasPrev, initNextDisabled, initHasBack,
  duringDebounceCalls, duringSpan, dimmed, notDimmedOwn, backText, nextEnabled,
  afterCalls, afterBackSpan, afterBackHasBtn, flippedAgain, manualClearedBack,
  noneHasStep, editHasStep, kioskHasStep, savedSpanUnchanged: B.cur.span === 'month',
}}));
""")
    assert out["initHasPrev"] is True and out["initNextDisabled"] is True and out["initHasBack"] is False
    assert out["duringDebounceCalls"] == 0
    assert out["duringSpan"] == "2026-07-01~2026-07-31"
    assert out["dimmed"] is True and out["notDimmedOwn"] is True
    assert out["backText"] == "回到本月" and out["nextEnabled"] is True
    assert out["afterCalls"] == ["2026-07-01~2026-07-31"]
    assert out["afterBackSpan"] == "month" and out["afterBackHasBtn"] is False
    assert out["flippedAgain"] is True and out["manualClearedBack"] is True
    assert out["noneHasStep"] is False and out["editHasStep"] is False and out["kioskHasStep"] is False
    assert out["savedSpanUnchanged"] is True


def test_p2_single_widget_flip_all_nine_types_and_unified_window():
    """P2：9 種圖表單張翻期查詢正確、own_time 獨立翻、用電量維持格大小與整月無頭尾提醒、13 格禁用、統一 windowOf 一致性。"""
    from tests.test_heat import _heat_vm
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2026, 12, 15, 14, 30)

    out = _heat_vm("""
const runOne = async (cfg, flip) => {
  const urls = [];
  const win = W.windowOf(cfg, null, flip, null, NOW);
  const g = async (u) => {
    urls.push(u);
    if (u.startsWith('share?')) return {from: win.from || D0, to: win.to || NOW, rows: [{id: 'm1', name: '冰機1', category: '空調', area: '1F', kwh: 50}], total_kwh: 50};
    if (u.startsWith('heat?')) return {days: [{day: win.from || D0, holiday: false, kw: [5, ...Array(23).fill(null)]}]};
    if (u.startsWith('usage?')) {
      const f = win.from || D0, t = win.end || (D0 + 86400);
      return {from: f, to: t, open: null, series: [{key: 'cat.空調', points: [[f, 120]]}, {key: 'm1', points: [[f, 120]]}, {key: 'total', points: [[f, 120]]}]};
    }
    const f = win.from || (NOW - 86400);
    return {bucket: 900, series: [
      {key: 'm1:power_kw', points: Array.from({length: 12}, (_, i) => [f + i * 900, 10 + i])},
      {key: 'm1:temp_c', points: Array.from({length: 12}, (_, i) => [f + i * 900, 22 + i * 0.2])},
      {key: 'total:power_kw', points: Array.from({length: 12}, (_, i) => [f + i * 900, 15 + i])},
    ]};
  };
  const o = {...W.TYPES[cfg.type].opts, ...cfg.opts};
  const m = await W.TYPES[cfg.type].data(o, g, {page: null, win, w: 600, h: 400, colors: () => ['#2685ff', '#8cf1fb'], eight: () => ['#2685ff', '#8cf1fb']});
  const actual = m.meta?.actual || null;
  const win2 = W.windowOf(cfg, null, flip, null, NOW, actual);
  return {urls, win: win2, blocks: m.blocks, text: m.blocks.filter((b) => b.type === 'text').map((b) => b.text)};
};

// 1. 9 種小部件全部往前翻一期
const cfgs = {
  trend: {type: 'trend', title: '', opts: {range: '24h', points: [{key: 'm1:power_kw', style: 'line'}]}},
  mixed: {type: 'mixed', title: '', opts: {range: '24h', points: [{key: 'm1:power_kw', style: 'line', side: 'L', slot: 0}]}},
  usage: {type: 'usage', title: '', opts: {quantity: 'energy_kwh', by: 'category', bucket: 'hour', n: 12}},
  pie: {type: 'pie', title: '', opts: {period: '7d', by: 'category'}},
  rank: {type: 'rank', title: '', opts: {period: '30d', top: 10}},
  heat: {type: 'heat', title: '', opts: {point: 'm1:power_kw', days: 14}},
  flow: {type: 'flow', title: '', opts: {period: 'month', to: 'area'}},
  scatter: {type: 'scatter', title: '', opts: {range: '7d', x: 'm1:temp_c', y: 'm1:power_kw'}},
  hist: {type: 'hist', title: '', opts: {range: '7d', point: 'm1:power_kw'}},
};
const nine = {};
for (const [k, cfg] of Object.entries(cfgs)) {
  const fl = W.stepFlip(cfg, null, -1, NOW);
  const res = await runOne(cfg, fl);
  const back = W.stepFlip(cfg, fl, 1, NOW);
  nine[k] = {
    url: res.urls[0],
    flippedFixed: res.win.fixed,
    label: res.win.label,
    file: res.win.file,
    png: res.win.png,
    backToLive: back === null,
    backFixed: W.windowOf(cfg, null, back, null, NOW).fixed,
  };
}

// 2. 整頁時間開啟時：勾 own_time 的能單獨翻，沒勾的不顯示單張按鈕
const pg = Zoom.pageRange('month', NOW, 28800);
const infoFollow = W.flipInfo(cfgs.pie, pg, null, NOW);
const infoOwn = W.flipInfo({...cfgs.pie, opts: {...cfgs.pie.opts, own_time: true}}, pg, null, NOW);
const infoNonFlip = W.flipInfo({type: 'cost', opts: {}}, null, null, NOW);

// 3. 用電量每格 1 個月（6 格）：翻頁後 bucket 仍是 month、沒有「頭尾兩個月」提醒；13 格不能翻
const uMonth6Cfg = {type: 'usage', title: '', opts: {quantity: 'energy_kwh', by: 'category', bucket: 'month', n: 6}};
const uMonth6Flip = W.stepFlip(uMonth6Cfg, null, -1, NOW);
const uMonth6Res = await runOne(uMonth6Cfg, uMonth6Flip);
const uMonth13Info = W.flipInfo({type: 'usage', opts: {bucket: 'month', n: 13}}, null, null, NOW);

// 4. 只有度數的趨勢圖翻頁：改送 from/to 並回傳 meta.actual，標題日期對齊整格
const enOnlyCfg = {type: 'trend', title: '', opts: {range: '24h', points: [{key: 'm1:energy_kwh', style: 'bar'}]}};
const enOnlyFlip = W.stepFlip(enOnlyCfg, null, -1, NOW);
const enOnlyRes = await runOne(enOnlyCfg, enOnlyFlip);

// 5. 自訂日期熱圖：按鈕寫「回到原本的日期」
const heatCustomCfg = {type: 'heat', title: '', opts: {point: 'm1:power_kw', days: 'custom', from: '2026-12-01', to: '2026-12-05'}};
const heatCustomFlip = W.stepFlip(heatCustomCfg, null, -1, NOW);
const heatCustomInfo = W.flipInfo(heatCustomCfg, null, heatCustomFlip, NOW);

return {nine, infoFollow, infoOwn, infoNonFlip, uMonth6Res, uMonth13Info, enOnlyRes, heatCustomInfo};
""", now_ts=now)

    # 1. 9 種全部送出 from/to，且翻回最新時回到 null（fixed=false，恢復自動更新）
    for k, r in out["nine"].items():
        assert "from=" in r["url"] and "to=" in r["url"], (k, r["url"])
        assert r["flippedFixed"] is True, (k, r)
        assert r["backToLive"] is True and r["backFixed"] is False, (k, r)
        assert r["label"] and r["file"] and r["png"], (k, r)

    # 2. own_time 可獨立翻，跟著整頁時間的不顯示，非 9 種也不顯示
    assert out["infoFollow"]["show"] is False
    assert out["infoOwn"]["show"] is True and out["infoOwn"]["canPrev"] is True
    assert out["infoNonFlip"]["show"] is False

    # 3. 用電量維持格子大小（hour 仍為 hour、month 仍為 month 且無「頭尾兩個月」提醒），13 格禁用
    assert "bucket=hour" in out["nine"]["usage"]["url"]
    assert "bucket=month" in out["uMonth6Res"]["urls"][0]
    assert not any("頭尾兩個月" in t for t in out["uMonth6Res"]["text"])
    assert out["uMonth13Info"]["canPrev"] is False and out["uMonth13Info"]["why"] == "超過 12 個月不能翻頁"

    # 4. 只有度數的趨勢圖翻頁送 from/to（不是 n=），標題與檔名統一來自 windowOf
    assert "from=" in out["enOnlyRes"]["urls"][0] and "n=" not in out["enOnlyRes"]["urls"][0]
    assert out["enOnlyRes"]["win"]["label"] and out["enOnlyRes"]["win"]["file"]

    # 5. 自訂日期熱圖回到按鈕文字
    assert out["heatCustomInfo"]["flipped"] is True and out["heatCustomInfo"]["backText"] == "回到原本的日期"


def test_t1_tabular_types_decimals_order_mixed_note_and_scroll():
    """T1：16 種圖表清單、大字與說明保留、小數位數 5 種規則、缺資料為「—」、排序與自動更新保留上下左右捲動。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2026, 12, 15, 14, 30)

    out = _widgets_vm("""
// 1. 16 種支援切換，phase 與非圖表不支援
const want16 = ['trend', 'mixed', 'usage', 'pie', 'rank', 'heat', 'week', 'flow', 'scatter', 'hist', 'duration', 'cost', 'contract', 'forecast', 'chiller', 'saving'];
const excluded = ['phase', 'kpi', 'number', 'gauge', 'compare', 'progress', 'table', 'picture', 'alerts', 'demand', 'offline', 'issues', 'lamps', 'remind', 'note', 'clock'];
const tabList = [...W.TABULAR];
const all15In = want16.every((k) => W.TABULAR.has(k)) && tabList.length === 16;
const noneExclIn = excluded.every((k) => !W.TABULAR.has(k));

// 2. 五種小數位數規則 + 缺資料為「—」+ 靠右 + 千分位
const fmtRes = W.formatTableBlock({type: 'rank'}, {
  head: ['迴路', '名次', '基本電費', '合計（元）', '用電量（kWh）', '溫度（°C）', '係數'],
  rows: [
    ['空調', 1, 12345.6, 54321.4, 1500.25, 25.123, 0.01234],
    ['照明', 2, null, 1200, 0.5, null, 0.0004],
  ],
});
const fmtTbl = fmtRes.at(-1);

// 3. 排序：時間序列新到舊、用電預測由近往後、排名維持原序
const orderTrend = W.formatTableBlock({type: 'trend'}, {head: ['時間', '值'], rows: [['10:00', 1], ['10:15', 2], ['10:30', 3]]}).at(-1).rows.map((r) => r[0]);
const orderForecast = W.formatTableBlock({type: 'forecast'}, {head: ['日期', '值'], rows: [['2026-12-16', 1], ['2026-12-17', 2], ['2026-12-18', 3]]}).at(-1).rows.map((r) => r[0]);
const orderRank = W.formatTableBlock({type: 'rank'}, {head: ['名次', '值'], rows: [[1, 100], [2, 80], [3, 60]]}).at(-1).rows.map((r) => r[0]);
const orderPie = W.formatTableBlock({type: 'pie'}, {head: ['項目', '值'], rows: [['空調', 60], ['照明', 40]]}).at(-1).rows.map((r) => r[0]);

// 4. toTableBlocks：保留 cards（大字）與 text（說明）、空資料保留 noData、綜合圖看表格省略「資料點太密」
const costModel = {
  blocks: [
    {type: 'cards', items: [{label: '本月', value: '50,000', unit: '元'}]},
    {type: 'chart', option: {}},
    {type: 'text', small: true, text: '由電表讀值試算'},
  ],
  table: {head: ['月份', '合計（元）'], rows: [['2026-11', 48000], ['2026-12', 50000]]},
};
const costBlocks = W.toTableBlocks({type: 'cost'}, costModel);

const emptyModel = {blocks: [{type: 'text', center: true, text: '這段期間沒有資料'}]};
const emptyBlocks = W.toTableBlocks({type: 'pie'}, emptyModel);

const mixedModel = {
  blocks: [
    {type: 'chart', option: {}},
    {type: 'text', small: true, text: '15 分鐘一格。資料點太密，沒有畫出來，放大時間或選較粗的間隔就會出現', tableText: '15 分鐘一格'},
  ],
  table: {head: ['時間', '值'], rows: [['10:00', 10]]},
};
const mixedBlocks = W.toTableBlocks({type: 'mixed'}, mixedModel);

// 5. View.draw 自動更新時維持表格並保留上下（scrollTop）與左右（scrollLeft）捲動位置
globalThis.ResizeObserver = class { observe() {} disconnect() {} };
const tblEl = {scrollTop: 180, scrollLeft: 95};
let inner = '';
const el = {
  clientWidth: 600, clientHeight: 400, scrollHeight: 400, isConnected: true,
  classList: {toggle() {}, contains: () => false, remove() {}, add() {}},
  children: [],
  querySelectorAll: (sel) => sel.includes('.b-table') ? [tblEl] : [],
  get innerHTML() { return inner; },
  set innerHTML(v) { inner = v; tblEl.scrollTop = 0; tblEl.scrollLeft = 0; },
};
const view = new W.View(el, {type: 'cost', opts: {}}, () => ['#2685ff'], false, null, null, null, true);
view.draw(costModel);
// 第一次畫好後使用者捲動，再模擬自動更新重新 draw
tblEl.scrollTop = 240; tblEl.scrollLeft = 135;
view.draw(costModel);
const keptScroll = [tblEl.scrollTop, tblEl.scrollLeft];
const hasStickyClass = inner.includes('b-table sticky-first');
view.close();

return {
  all15In, noneExclIn,
  fmtRight: fmtTbl.right, fmtRows: fmtTbl.rows, fmtSticky: fmtTbl.stickyFirst,
  orderTrend, orderForecast, orderRank, orderPie,
  costTypes: costBlocks.map((b) => b.type),
  costOrder: costBlocks.find((b) => b.type === 'table').rows.map((r) => r[0]),
  emptyTypes: emptyBlocks.map((b) => b.type),
  mixedTableNote: mixedBlocks.find((b) => b.type === 'text').text,
  mixedChartNote: mixedModel.blocks[1].text,
  keptScroll, hasStickyClass,
};
""", now_ts=now)

    assert out["all15In"] is True and out["noneExclIn"] is True
    assert out["fmtRight"] == [1, 2, 3, 4, 5, 6] and out["fmtSticky"] is True
    # 名次(整數0)、基本電費(金額0)、合計（元）(金額0)、用電量(>=1000 -> 1)、溫度(>=1 -> 2)、係數(<1 -> 4)
    assert out["fmtRows"][0] == ["空調", "1", "12,346", "54,321", "1,500.3", "25.12", "0.0123"]
    assert out["fmtRows"][1] == ["照明", "2", "—", "1,200", "0.5", "—", "0.0004"]
    assert out["orderTrend"] == ["10:30", "10:15", "10:00"]
    assert out["orderForecast"] == ["2026-12-16", "2026-12-17", "2026-12-18"]
    assert out["orderRank"] == ["1", "2", "3"]
    assert out["orderPie"] == ["空調", "照明"]
    assert out["costTypes"] == ["cards", "table", "text"]
    assert out["costOrder"] == ["2026-12", "2026-11"]
    assert out["emptyTypes"] == ["text"]
    assert "資料點太密" not in out["mixedTableNote"] and "資料點太密" in out["mixedChartNote"]
    assert out["keptScroll"] == [240, 135] and out["hasStickyClass"] is True


def test_t2_row_limits_enlarge_png_and_excel():
    """T2：200 列無提示、201 列提示（時間「最新」／非時間「前」）、放大 2,000 列、預設表格趨勢圖、圖片 totalRows 與 Excel 完整列數。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2026, 12, 15, 14, 30)

    out = _widgets_vm("""
const mkRows = (n) => Array.from({length: n}, (_, i) => [`R${i + 1}`, i + 1]);

// 1. 200 列沒有提示，201 列有提示
const b200 = W.formatTableBlock({type: 'trend'}, {head: ['時間', '值'], rows: mkRows(200)});
const b201Time = W.formatTableBlock({type: 'trend'}, {head: ['時間', '值'], rows: mkRows(201)});
const b201Rank = W.formatTableBlock({type: 'rank'}, {head: ['名次', '值'], rows: mkRows(201)});

// 2. 放大視窗上限 2,000 列
const bBig2000 = W.formatTableBlock({type: 'trend'}, {head: ['時間', '值'], rows: mkRows(2000)}, {big: true});
const bBig2001 = W.formatTableBlock({type: 'trend'}, {head: ['時間', '值'], rows: mkRows(2001)}, {big: true});

// 3. 原本設定就是表格（view: 'table'）的趨勢圖有 672 列：畫面列 200 列 + 提示，Excel 仍是 672 列，PNG 另有 632 列且無重複提示
const pts = Array.from({length: 672}, (_, i) => [NOW - (672 - i) * 900, 100 + i * 0.1]);
const g = async () => ({bucket: 900, series: [{key: 'm1:power_kw', points: pts}]});
const cfg = {type: 'trend', opts: {points: [{key: 'm1:power_kw', style: 'line'}], range: '7d', view: 'table'}};
const mUi = await W.TYPES.trend.data({...W.TYPES.trend.opts, ...cfg.opts}, g, {page: null, win: W.windowOf(cfg, null, null, null, NOW), asTable: true, w: 600, h: 400, big: false, colors: () => ['#2685ff'], eight: () => ['#2685ff']});
const mPng = await W.TYPES.trend.data({...W.TYPES.trend.opts, ...cfg.opts}, g, {page: null, win: W.windowOf(cfg, null, null, null, NOW), asTable: true, forPng: true, w: 1136, h: 520, big: false, colors: () => ['#2685ff'], eight: () => ['#2685ff']});
const pngBlocks = W.toTableBlocks(cfg, mPng, {big: false, forPng: true});
const pngTbl = pngBlocks.find((b) => b.type === 'table');

return {
  b200Count: b200.length,
  b201TimeNote: b201Time[0].text, b201TimeShown: b201Time[1].rows.length, b201TimeTotal: b201Time[1].totalRows,
  b201RankNote: b201Rank[0].text, b201RankShown: b201Rank[1].rows.length,
  bBig2000Count: bBig2000.length,
  bBig2001Note: bBig2001[0].text, bBig2001Shown: bBig2001[1].rows.length,
  uiTrunc: mUi.blocks.find((b) => b.trunc)?.text || '',
  uiShown: mUi.blocks.find((b) => b.type === 'table').rows.length,
  excelTotal: mUi.table.rows.length,
  pngHasTrunc: pngBlocks.some((b) => b.trunc),
  pngExtra: (pngTbl.totalRows ?? pngTbl.rows.length) - 40,
};
""", now_ts=now)

    assert out["b200Count"] == 1
    assert out["b201TimeNote"] == "只列最新 200 列，共 201 列。完整內容請下載 Excel"
    assert out["b201TimeShown"] == 200 and out["b201TimeTotal"] == 201
    assert out["b201RankNote"] == "只列前 200 列，共 201 列。完整內容請下載 Excel"
    assert out["b201RankShown"] == 200
    assert out["bBig2000Count"] == 1
    assert out["bBig2001Note"] == "只列最新 2,000 列，共 2,001 列。完整內容請下載 Excel"
    assert out["bBig2001Shown"] == 2000
    assert out["uiTrunc"] == "只列最新 200 列，共 672 列。完整內容請下載 Excel"
    assert out["uiShown"] == 200
    assert out["excelTotal"] == 672
    assert out["pngHasTrunc"] is False
    assert out["pngExtra"] == 632


def test_shared_viewer_edit_kiosk_narrow_fold_and_no_save_pollution():
    """共用：檢視者可切換與翻頁、編輯與全螢幕不顯示按鈕、窄寬與觸控收進「更多」、操作不污染存檔設定。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2026, 12, 15, 14, 30)

    out = _run_node(f"""
const vm = require('node:vm');
const SITE = {{name: '測試', utc_offset_h: 8, categories: ['空調'], circuits: [{{id: 'm1', name: '冰機1', role: 'branch', category: '空調', quantities: ['power_kw', 'energy_kwh']}}], quantities: {{power_kw: {{name: '功率', unit: 'kW', group: '電力', digits: 1, counter: false}}, energy_kwh: {{name: '電度', unit: 'kWh', group: '電力', digits: 1, counter: true, use: '用電量'}}}}, boards: {{}}}};
const board = {{
  id: 'b1', name: '總覽', span: 'month', palette: 'delta',
  widgets: [
    {{id: 'w1', type: 'pie', title: '用電分類占比分析圖表', x: 0, y: 0, w: 3, h: 5, opts: {{period: '7d', by: 'category', own_time: true}}}},
    {{id: 'w2', type: 'trend', title: '總功率', x: 3, y: 0, w: 6, h: 5, opts: {{range: '24h', view: 'chart', points: [{{key: 'm1:power_kw', style: 'line'}}]}}}},
  ],
}};
const snapBefore = JSON.stringify(board);

let isCoarse = false;
function makeEl(tag, html = '') {{
  const attrs = {{}};
  const cls = new Set();
  return {{
    tagName: tag.toUpperCase(), _html: html, dataset: {{}}, style: {{}},
    hidden: false, disabled: false, isConnected: true,
    clientWidth: 260, clientHeight: 300, scrollHeight: 300, scrollWidth: 260,
    textContent: '', value: '', children: [],
    classList: {{
      add: (...xs) => xs.forEach((x) => cls.add(x)),
      remove: (...xs) => xs.forEach((x) => cls.delete(x)),
      toggle: (x, f) => (f === undefined ? (cls.has(x) ? cls.delete(x) : cls.add(x)) : (f ? cls.add(x) : cls.delete(x))),
      contains: (x) => cls.has(x),
    }},
    setAttribute(k, v) {{ attrs[k] = String(v); }},
    getAttribute(k) {{ return attrs[k] ?? null; }},
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {{}}, removeEventListener() {{}},
    append(...xs) {{ this.children.push(...xs); }},
    replaceChildren(...xs) {{ this.children = [...xs]; }},
    get innerHTML() {{ return this._html; }},
    set innerHTML(v) {{ this._html = String(v); }},
  }};
}}

const ctx = {{
  SITE, DAY: 86400, ME: {{user: {{role: 'viewer'}}}},
  nowS: () => {now},
  nf: (v, d = 0) => v == null ? '—' : Number(v).toLocaleString('en-US', {{minimumFractionDigits: d, maximumFractionDigits: d}}),
  esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${{c.charCodeAt(0)}};`),
  local: (t) => new Date((t + 28800) * 1000),
  toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
  md: (t) => new Date((t + 28800) * 1000).toISOString().slice(5, 10),
  kwh: String, isGroup: (id) => id === 'total' || id.startsWith('cat.'), groupName: (s) => s,
  circuitOf: (id) => SITE.circuits.find((c) => c.id === id), ownName: () => '',
  qOf: (k) => k.slice(k.lastIndexOf(':') + 1), numbered: (x) => x || [], full: (v) => Math.round(v * 100) + '%',
  api: async () => ({{}}),
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  addEventListener() {{}}, removeEventListener() {{}},
  matchMedia: () => ({{matches: isCoarse}}),
  localStorage: {{getItem: () => null, setItem() {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e', paddingLeft: '14', paddingRight: '14'}}),
  document: {{
    documentElement: {{dataset: {{}}}},
    addEventListener() {{}}, querySelectorAll: () => [],
    createElement: (t) => makeEl(t),
  }},
}};
vm.createContext(ctx);
for (const [src, name] of [
  [{_js("theme.js")}, 'Theme'],
  [{_js("zoom.js")}, 'Zoom'],
  [{_js("plot.js")}, 'Plot'],
  [{_js("board_layout.js")}, 'BoardLayout'],
  [{_js("widgets.js")}, 'Widgets'],
]) {{
  vm.runInContext(src + `\\nglobalThis.${{name}} = ${{name}};`, ctx);
}}

// 載入真實 boards.js 並把 fitHead、pageBar、B 暴露出來直接測
ctx.PAGES = {{}};
const boardsRaw = {_js("boards.js")};
const boardsTest = boardsRaw.replace(
  "return ['儀表板', page, 0];",
  "globalThis._BT = {{B, pageBar, fitHead}}; return ['儀表板', page, 0];"
);
vm.runInContext(boardsTest, ctx);
const {{B, pageBar, fitHead}} = ctx._BT;

// 1. 檢視者模式：pageBar 有翻期按鈕；View 可切換表格與單張翻期，且不改到 board 設定
B.cur = board; B.draft = null; B.kiosk = false;
const viewerPageBar = pageBar();
const w1 = board.widgets[0], w2 = board.widgets[1];
const v1 = new ctx.Widgets.View(makeEl('div'), w1, () => ['#2685ff'], false, null, null, null, null);
const v2 = new ctx.Widgets.View(makeEl('div'), w2, () => ['#2685ff'], false, null, null, null, null);
v1.model = {{blocks: [{{type: 'chart', option: {{}}}}], table: {{head: ['項目', '用電量（kWh）'], rows: [['空調', 120]]}}}};
v2.model = {{blocks: [{{type: 'chart', option: {{}}}}], table: {{head: ['時間', '功率（kW）'], rows: [['10:00', 50]]}}}};
v1.toggleTable(); v2.toggleTable();
v1.flip = ctx.Widgets.stepFlip(w1, null, -1, {now});
v2.flip = ctx.Widgets.stepFlip(w2, null, -1, {now});

// 2. 窄標題與觸控折疊成「更多」
const makeHead = (width) => {{
  const sum = makeEl('summary');
  const xs = [makeEl('button'), makeEl('button'), makeEl('button')];
  const dl = {{querySelector: (s) => s === 'summary' ? sum : null}};
  const head = makeEl('div');
  head.clientWidth = width;
  head.querySelectorAll = (s) => s.includes('.w-x') ? xs : [];
  head.querySelector = (s) => s === '.w-dl' ? dl : null;
  return {{head, sum}};
}};
const hNarrow = makeHead(260); fitHead(hNarrow.head);
const hMidDesk = makeHead(360); fitHead(hMidDesk.head);
isCoarse = true;
const hMidTouch = makeHead(360); fitHead(hMidTouch.head);
isCoarse = false;

// 3. 編輯模式與全螢幕：pageBar 無翻期按鈕；style.css 隱藏 .kiosk .w-act
B.draft = JSON.parse(JSON.stringify(board));
const editPageBar = pageBar();
B.draft = null; B.kiosk = true;
const kioskPageBar = pageBar();
const cssSrc = {_js("style.css")};
const kioskHidesAct = /\\.kiosk\\s+\\.w-act\\s*\\{{\\s*display\\s*:\\s*none/.test(cssSrc);

v1.close(); v2.close();
console.log(JSON.stringify({{
  viewerHasFlipBtn: viewerPageBar.includes('id="b-prev"') && viewerPageBar.includes('id="b-next"'),
  v1AsTable: v1.asTable, v2AsTable: v2.asTable,
  v1Flipped: !!v1.flip, v2Flipped: !!v2.flip,
  boardUntouched: JSON.stringify(board) === snapBefore,
  hasNoTempProps: !('asTable' in w1) && !('asTable' in w1.opts) && !('flip' in w1) && !('flip' in w1.opts),
  narrowCompact: hNarrow.head.classList.contains('compact'),
  narrowLabel: hNarrow.sum.getAttribute('aria-label'),
  midDeskCompact: hMidDesk.head.classList.contains('compact'),
  midDeskLabel: hMidDesk.sum.getAttribute('aria-label'),
  midTouchCompact: hMidTouch.head.classList.contains('compact'),
  midTouchLabel: hMidTouch.sum.getAttribute('aria-label'),
  editHasFlipBtn: editPageBar.includes('id="b-prev"'),
  kioskHasFlipBtn: kioskPageBar.includes('id="b-prev"'),
  kioskHidesAct,
}}));
""")
    assert out["viewerHasFlipBtn"] is True
    assert out["v1AsTable"] is True and out["v2AsTable"] is True
    assert out["v1Flipped"] is True and out["v2Flipped"] is True
    assert out["boardUntouched"] is True and out["hasNoTempProps"] is True
    assert out["narrowCompact"] is True and out["narrowLabel"] == "更多"
    assert out["midDeskCompact"] is False and out["midDeskLabel"] == "下載"
    assert out["midTouchCompact"] is True and out["midTouchLabel"] == "更多"
    assert out["editHasFlipBtn"] is False and out["kioskHasFlipBtn"] is False
    assert out["kioskHidesAct"] is True


def test_r1_m1_m2_energy_zoom_cells_and_page_title():
    """第 1 輪必改 1、2：整頁或翻期後的度數圖放大保留每小時（起訖查詢）；整頁時間標題維持 page.label。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2026, 12, 31, 14, 37)

    out = _widgets_vm("""
const off = 28800, D = 86400;
const d = (y, m, dd, h = 0) => Date.UTC(y, m - 1, dd, h) / 1000 - off;
const calls = [];
ctx.api = async (p) => { calls.push(p); return {series: [{key: 'm1', points: [[d(2026, 11, 10, 6), 12]]}]}; };
const look = Object.assign((ids) => ids.map(() => '#111'), {isSafe: () => false, eight: () => Array(8).fill('#123456')});
const mk = (type, {page = null, flip = null, range = null}) => {
  const el = {clientWidth: 600, clientHeight: 300, isConnected: true, classList: {add() {}, remove() {}}, querySelector: () => null, querySelectorAll: () => [], append() {}, children: [], innerHTML: ''};
  const z = range ? {zoomed: true, range, setMeta() {}, attachBar() {}, attachInput() {}} : null;
  const v = new W.View(el, {type, opts: {points: [{key: 'm1:energy_kwh'}], range: '24h'}}, look, false, z, () => page);
  v.flip = flip; v.draw = () => {}; return v;
};

// 必改 1：整頁時間（11/1~11/30）與單張翻期後，放大 6 小時都用 from/to 且維持 <= 3600 秒一格
const nov = Zoom.pageRange('2026-11-01~2026-11-30', NOW, off);
const m1 = [];
let dayNo = 10;
for (const type of ['trend', 'mixed']) {
  for (const how of ['page', 'flip']) {
    const r6h = [d(2026, 11, dayNo, 6), d(2026, 11, dayNo, 12)];
    calls.length = 0;
    const v = mk(type, how === 'page' ? {page: nov, range: r6h} : {flip: {range: [d(2026, 11, dayNo), d(2026, 11, dayNo + 1)]}, range: r6h});
    dayNo++;
    await v.load();
    m1.push({type, how, url: calls[0], bucket: v.model.meta.bucket, hasFromTo: calls[0].includes(`from=${r6h[0]}&to=${r6h[1]}`), hasN: calls[0].includes('n=')});
  }
}

// 必改 2：跟著整頁時間的度數趨勢圖，載入後標題一律維持 page.label
const m2 = {};
for (const sp of ['month', 'today', '2026-11-01~2026-11-30']) {
  const pg = Zoom.pageRange(sp, NOW, off), v = mk('trend', {page: pg});
  await v.load();
  m2[sp] = W.timeText(v.cfg, pg, null, null, v.actual);
}
return {m1, m2};
""", now_ts=now)

    for row in out["m1"]:
        assert row["bucket"] <= 3600 and row["hasFromTo"] is True and row["hasN"] is False, row
    assert out["m2"] == {
        "month": "12/1–12/31",
        "today": "12/31",
        "2026-11-01~2026-11-30": "11/1–11/30",
    }


def test_r1_m3_custom_days_hint_and_return_to_original_option():
    """第 1 輪必改 3：自訂天數第一次決定 hint 途中遇整月不變月份；自訂熱圖與昨天／上個月單張翻期能回到原本選項。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now_dec15 = at(2026, 12, 15, 10, 0)
    now_dec31 = at(2026, 12, 31, 14, 37)

    out_zoom = _zoom_vm(f"""
const now = {now_dec15}, off = {OFF}, D = {DAY}, res = [];
const W0 = (s) => {{ const r = Z.pageRange(s, now, off); return [r.from, r.end]; }};
for (const base of ['2026-11-01~2026-12-01', '2026-10-31~2026-11-29', '2026-10-01~2026-10-30', '2026-07-01~2026-07-30']) {{
  const hint = Z.spanHint(base), n = Math.round((W0(base)[1] - W0(base)[0]) / D);
  let cur = base, daysOk = true;
  for (let i = 0; i < 3; i++) {{ cur = Z.flipSpan(cur, -1, now, off, hint, base); const [a, b] = W0(cur); if (Math.round((b - a) / D) !== n) daysOk = false; }}
  for (let i = 0; i < 3; i++) cur = Z.flipSpan(cur, 1, now, off, hint, base);
  res.push({{base, hint, daysOk, back: cur}});
}}
return res;
""")
    for r in out_zoom:
        assert r["hint"] == "days" and r["daysOk"] is True and r["back"] == r["base"], r

    out_w = _widgets_vm("""
// 單張 pie（昨天、上個月）與自訂日期熱圖（10/1~10/30 遇 9 月整月）：往前 3 次再往後 3 次皆回 null
const run3 = (cfg) => {
  let f = null;
  for (const s of [-1, -1, -1, 1, 1, 1]) f = W.stepFlip(cfg, f, s, NOW);
  return {f, flipped: W.flipInfo(cfg, null, f, NOW).flipped};
};
return {
  yesterday: run3({type: 'pie', opts: {period: 'yesterday'}}),
  lastMonth: run3({type: 'pie', opts: {period: 'last_month'}}),
  customHeat: run3({type: 'heat', opts: {point: 'm1:power_kw', days: 'custom', from: '2026-10-01', to: '2026-10-30'}}),
};
""", now_ts=now_dec31)
    assert out_w["yesterday"] == {"f": None, "flipped": False}
    assert out_w["lastMonth"] == {"f": None, "flipped": False}
    assert out_w["customHeat"] == {"f": None, "flipped": False}


def test_r1_m4_range_flip_resumes_live_after_time_passes():
    """第 1 輪必改 4：往前翻與往後翻使用不同時間（經過數分鐘），仍回到最新（null）並恢復自動更新。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    t_start = at(2026, 12, 31, 14, 37)

    out = _widgets_vm("""
const cfgs = [
  {type: 'trend', opts: {points: [{key: 'm1:power_kw'}], range: '24h'}},
  {type: 'mixed', opts: {points: [{key: 'm1:power_kw'}], range: '24h'}},
  {type: 'scatter', opts: {range: '7d'}},
  {type: 'hist', opts: {range: '7d'}},
];
return cfgs.map((cfg) => {
  // 往前翻 1 次在 NOW，看 3 分鐘後在 NOW + 180 往後翻 1 次
  const f1 = W.stepFlip(cfg, null, -1, NOW);
  const back1 = W.stepFlip(cfg, f1, 1, NOW + 180);
  // 往前翻 3 次，看 10 分鐘後依序往後翻 3 次
  let f3 = null;
  for (let i = 0; i < 3; i++) f3 = W.stepFlip(cfg, f3, -1, NOW + i * 10);
  for (let i = 0; i < 3; i++) f3 = W.stepFlip(cfg, f3, 1, NOW + 600 + i * 30);
  return {type: cfg.type, flipped: !!f1, back1, back3: f3};
});
""", now_ts=t_start)
    for r in out:
        assert r["flipped"] is True and r["back1"] is None and r["back3"] is None, r


def test_r1_m5_and_suggestions_big_head_loaded_window_and_actual_outer():
    """第 1 輪必改 5（放大視窗窄寬換行）、建議 6（下載沿用已載入期間）、建議 7（度數圖翻期縮放列對齊 actual）。"""
    at = lambda *x: calendar.timegm((*x, 0)) - OFF
    now = at(2026, 12, 31, 14, 37)

    css = (WEB / "style.css").read_text(encoding="utf-8")
    assert ".b-big-title{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 10px;min-width:0;flex:1 1 220px}" in css
    assert ".b-big-head .seg{gap:4px;width:100%}" in css

    out = _widgets_vm("""
const off = 28800;
ctx.api = async () => ({series: [{key: 'm1', points: [[NOW - 86400, 10]]}]});
const look = Object.assign((ids) => ids.map(() => '#111'), {isSafe: () => false, eight: () => Array(8).fill('#123456')});
const el = {clientWidth: 600, clientHeight: 300, isConnected: true, classList: {add() {}, remove() {}}, querySelector: () => null, querySelectorAll: () => [], append() {}, children: [], innerHTML: ''};

// 建議 6：整頁先載入本月，翻頁進入 0.3 秒防抖期間（尚未重載）時，v.loaded.page 仍是原本已載入的那期
let pg = Zoom.pageRange('month', NOW, off);
const v = new W.View(el, {type: 'trend', opts: {points: [{key: 'm1:energy_kwh'}], range: '24h'}}, look, false, null, () => pg);
v.draw = () => {};
await v.load();
const loadedSpanBefore = v.loaded.page.span;
pg = Zoom.pageRange('2026-11-01~2026-11-30', NOW, off);   // 模擬 0.3 秒防抖中整頁已改期，但 v.renew() 還沒執行
const loadedSpanDuringDebounce = v.loaded.page.span;

// 建議 7：單張度數圖翻期後，v.actual 對齊整格，windowOf(..., v.actual) 與縮放列起訖一致
const v2 = new W.View(el, {type: 'trend', opts: {points: [{key: 'm1:energy_kwh'}], range: '24h'}}, look, false, null, () => null);
v2.draw = () => {};
v2.flip = W.stepFlip(v2.cfg, null, -1, NOW);
await v2.load();
const wnWithActual = W.windowOf(v2.cfg, null, v2.flip, null, NOW, v2.actual);
return {
  loadedSpanBefore, loadedSpanDuringDebounce,
  actualMatch: Array.isArray(v2.actual) && wnWithActual.from === v2.actual[0] && wnWithActual.to === v2.actual[1],
};
""", now_ts=now)
    assert out["loadedSpanBefore"] == "month" and out["loadedSpanDuringDebounce"] == "month"
    assert out["actualMatch"] is True




