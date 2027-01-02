"""任務單 E（所有趨勢圖都能框選放大與歷史趨勢 6 條線修正）測試。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store
from tests.test_theme import _contrast, _parse_css_vars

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
        [node, "-"],                    # 從標準輸入給，程式碼太長時命令列放不下
        input=script,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


def test_zoom_js_pure_functions_and_view():
    """直接執行 web/zoom.js 驗證範圍計算、貼齊、歷程、外部範圍、多圖聯動與單位字樣。"""
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    script = f"""
const vm = require('node:vm');
const ctx = {{
  SITE: {{ utc_offset_h: 8, raw_days: 90 }},
  addEventListener: () => {{}},
  document: {{ querySelector: () => null, activeElement: null }},
  esc: (s) => String(s ?? ''),
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
const Z = ctx.Zoom;

// 1. 反拖、太短、超出上下界、跨日、貼齊整點與整天
const rev = Z.clampRange(2000, 1000, {{ now: 5000, minSpan: 300 }});
const tooShort = Z.clampRange(1000, 1060, {{ now: 5000, minSpan: 300 }});
const overMax = Z.clampRange(4800, 5600, {{ now: 5000, minSpan: 300, maxTime: 5000, minTime: 1000 }});
const underMin = Z.clampRange(500, 1100, {{ now: 5000, minSpan: 300, maxTime: 5000, minTime: 1000 }});
const snapHour = Z.clampRange(1700000123, 1700003700, {{ now: 1700100000, snap: 3600, offsetSec: 28800 }});
const snapDay = Z.clampRange(1700000123, 1700050000, {{ now: 1700500000, snap: 86400, offsetSec: 28800 }});
const tA = Z.parseInput('2026-12-27T23:00', 28800);
const tB = Z.parseInput('2026-12-28T01:30', 28800);
const crossDay = Z.fmtRange(tA, tB, false, 28800);
const fileSpan = Z.fmtFileSpan(tA, tB, 28800);
const sameDaySpan = Z.fmtFileSpan(tB, tB + 3600, 28800);
const bucketAvg = Z.fmtBucket(3600);
const bucketKwhH = Z.fmtBucket(3600, '用電量');
const bucketKwhD = Z.fmtBucket(86400, '用電量');

// 2. stepZoom / stepPan
const zIn = Z.stepZoom([1000, 2000], 0.5, {{ now: 5000 }});
const pRight = Z.stepPan([1000, 2000], 0.5, {{ now: 5000 }});

// 3. History
const h = new Z.History(3);
const p1 = h.push([100, 500]);
const dup = h.push([100, 500]);
h.push([200, 400]);
h.push([250, 350]);
const b1 = h.back();
const afterB1 = [...h.current];
const b2 = h.back();
const afterB2 = [...h.current];
const b3 = h.back();
const afterB3 = h.current;

// 4. 外部範圍（預留給任務單 F）
const vOuter = new Z.View({{ span: 86400, outer: [10000, 20000], maxTime: 50000 }});
const outerBase = [...vOuter.range];
vOuter.set(12000, 15000);
const outerZoomed = [vOuter.zoomed, ...vOuter.range];
vOuter.clear();
const outerReset = [vOuter.zoomed, ...vOuter.range];
vOuter.setOuter([30000, 40000], true);
const outerUpdated = [vOuter.zoomed, vOuter.fixed, ...vOuter.range];
vOuter.close();

// 5. 多圖聯動開關（linked: false 只改自己，linked: true 同組一起變）
let linked = false;
const g1 = new Z.View({{ span: 86400, base: [10000, 20000], maxTime: 50000, group: 'board-trend', linked: () => linked }});
const g2 = new Z.View({{ span: 86400, base: [10000, 20000], maxTime: 50000, group: 'board-trend', linked: () => linked }});
g1.set(12000, 16000);
const unlinkedState = [g1.zoomed, g2.zoomed];
g1.clear();
linked = true;
g1.set(12000, 16000);
const linkedState = [g1.zoomed, g2.zoomed, ...g2.range];
g1.clear();
const linkedClear = [g1.zoomed, g2.zoomed];
g1.set(10000, 20000);
const sameBaseNoop = g1.zoomed;
g1.close(); g2.close();

console.log(JSON.stringify({{
  rev, tooShort, overMax, underMin, snapHour, snapDay,
  crossDay, fileSpan, sameDaySpan, bucketAvg, bucketKwhH, bucketKwhD, zIn, pRight,
  hist: {{ p1, dup, b1, afterB1, b2, afterB2, b3, afterB3 }},
  outer: {{ outerBase, outerZoomed, outerReset, outerUpdated }},
  group: {{ unlinkedState, linkedState, linkedClear, sameBaseNoop }},
}}));
"""
    res = _run_node(script)
    assert res["rev"] == [1000, 2000]
    assert res["tooShort"][1] - res["tooShort"][0] == 300
    assert res["overMax"] == [4200, 5000]
    assert res["underMin"] == [1000, 1600]
    assert (res["snapHour"][0] + 28800) % 3600 == 0
    assert (res["snapHour"][1] + 28800) % 3600 == 0
    assert (res["snapDay"][0] + 28800) % 86400 == 0
    assert (res["snapDay"][1] + 28800) % 86400 == 0
    assert "12/27 23:00" in res["crossDay"] and "12/28 01:30" in res["crossDay"]
    assert res["fileSpan"] == "20261227_2300-20261228_0130"
    assert res["sameDaySpan"] == "20261228_0130-0230"
    assert res["bucketAvg"] == "每 1 小時平均"
    assert res["bucketKwhH"] == "每 1 小時用電量"
    assert res["bucketKwhD"] == "每天用電量"
    assert res["zIn"] == [1250, 1750]
    assert res["pRight"] == [1500, 2500]
    assert res["hist"] == {
        "p1": True, "dup": False,
        "b1": True, "afterB1": [200, 400],
        "b2": True, "afterB2": [100, 500],
        "b3": True, "afterB3": None,
    }
    assert res["outer"] == {
        "outerBase": [10000, 20000],
        "outerZoomed": [True, 12000, 15000],
        "outerReset": [False, 10000, 20000],
        "outerUpdated": [False, True, 30000, 40000],
    }
    assert res["group"] == {
        "unlinkedState": [True, False],
        "linkedState": [True, True, 12000, 16000],
        "linkedClear": [False, False],
        "sameBaseNoop": False,
    }


def test_trend_picker_limits_colors_and_gap_alignment():
    """驗證歷史趨勢 6 條/圖、12 條總上限、取消後不撞色，以及缺口留空不補 0。"""
    app_src = (WEB / "app.js").read_text(encoding="utf-8")
    m_const = re.search(r"const MAX_PER_CHART = \d+, MAX_TOTAL_LINES = \d+;", app_src)
    m_toggle = re.search(r"const qOf = [\s\S]*?\nfunction toggle\(key\) \{[\s\S]*?\n\}", app_src)
    m_align = re.search(r"function align\(list, bucket\) \{[\s\S]*?\n\}", app_src)
    m_holes = re.search(r"function holes\(list, bucket, end\) \{[\s\S]*?\n\}", app_src)
    assert m_const and m_toggle and m_align and m_holes

    script = f"""
const T = {{ picked: [] }};
{m_const.group(0)}
{m_toggle.group(0)}
{m_align.group(0)}
{m_holes.group(0)}

for (let i = 1; i <= 7; i++) toggle('C' + i + ':power_kw');
const sixIds = T.picked.map((p) => p.idx);
const countAfter7 = T.picked.length;

const beforeMap = Object.fromEntries(T.picked.map((p) => [p.key, p.idx]));
toggle('C3:power_kw');
toggle('C8:power_kw');
const keptOk = ['C1', 'C2', 'C4', 'C5', 'C6'].every((c) => T.picked.find((p) => p.key === c + ':power_kw').idx === beforeMap[c + ':power_kw']);
const newIdx = T.picked.find((p) => p.key === 'C8:power_kw').idx;
const uniqueAfterSwap = new Set(T.picked.map((p) => p.idx)).size;

for (let i = 1; i <= 6; i++) toggle('C' + i + ':current_a');
const countAt12 = T.picked.length;
toggle('C1:voltage_a');
const countAfter13 = T.picked.length;

const pts = [[1000, 10], [1060, 12], [1600, 15], [1660, 16]];
const [ts, vals] = align([pts], 60);
const gapList = holes([pts], 60, 1660);

console.log(JSON.stringify({{
  countAfter7, sixIds, keptOk, newIdx, uniqueAfterSwap,
  countAt12, countAfter13,
  hasNullGap: vals[0].includes(null),
  hasZeroFill: vals[0].includes(0),
  gapList,
}}));
"""
    res = _run_node(script)
    assert res["countAfter7"] == 6
    assert res["sixIds"] == [0, 1, 2, 3, 4, 5]
    assert res["keptOk"] is True
    assert res["newIdx"] == 2
    assert res["uniqueAfterSwap"] == 6
    assert res["countAt12"] == 12
    assert res["countAfter13"] == 12
    assert res["hasNullGap"] is True
    assert res["hasZeroFill"] is False
    assert res["gapList"] == [[1120, 1600]]


def test_app_guards_stale_pause_errors_overview_and_events():
    """直接執行真實 app.js 與 events.js，守住必改 2、3、4、5 與建議 5。

    特別檢查：
    - 必改 5a：拿掉 trendFetch() 的 req !== T.req 時會失敗
    - 必改 5b：拿掉 trend() 的放大檢查時會失敗
    - 必改 2：放大中新增／刪除事件會重載目前範圍並收起表單
    - 必改 3：歷史趨勢首次失敗、自動更新失敗、放大失敗後再自動更新都會顯示錯誤
    - 必改 4：總覽放大曲線後，上方數字照常更新且不重設放大曲線
    - 建議 5：相同查詢合併在斷線時不會產生 unhandledRejection
    """
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    app_src = (WEB / "app.js").read_text(encoding="utf-8")
    # app.js 和 widgets.js 共用的三個小工具寫在 widgets.js 最前面，這裡只取那三行
    helpers = "\n".join(x for x in (WEB / "widgets.js").read_text(encoding="utf-8").splitlines() if x.startswith(("const isState", "const valText", "const histOf")))
    events_src = (WEB / "events.js").read_text(encoding="utf-8")
    names_src = (WEB / "names.js").read_text(encoding="utf-8")
    script = f"""
const vm = require('node:vm');
const unhandled = [];
process.on('unhandledRejection', (e) => unhandled.push(String(e)));

function makeEl(id = '') {{
  const el = {{
    id, hidden: false, innerHTML: '', textContent: '', value: '', className: '', tabIndex: 0,
    dataset: {{}}, style: {{}}, isConnected: true, clientWidth: 600, clientHeight: 260,
    children: [], classList: {{ add() {{}}, remove() {{}} }},
    setAttribute(k, v) {{ this['attr_' + k] = v; }},
    removeAttribute(k) {{ delete this['attr_' + k]; }},
    addEventListener() {{}},
    removeEventListener() {{}},
    querySelector: (s) => s === '#ev-form' ? null : makeEl(s === 'form' ? 'form' : 'sub'),
    querySelectorAll: () => [],
    contains: () => false,
    getBoundingClientRect: () => ({{ left: 0, top: 0, width: 600, height: 260 }}),
    append() {{}},
    remove() {{}},
    scrollIntoView() {{}},
    focus() {{}},
  }};
  if (id === '#ev-form' || id === 'form') {{
    el.elements = {{ title: makeEl(), kind: makeEl(), t0: makeEl(), t1: makeEl(), key: makeEl(), note: makeEl(), from: makeEl(), to: makeEl() }};
  }}
  return el;
}}
const els = new Map();
const getEl = (s) => {{
  if (!els.has(s)) els.set(s, makeEl(s));
  return els.get(s);
}};
getEl('#error').hidden = true;

let fetchImpl = async () => ({{ ok: true, status: 200, json: async () => ({{}}) }});
let postCalls = [];
let chartDraws = [];
let plotMounts = 0;

const ctx = {{
  console, Date, Math, Number, String, Array, Object, Map, Set, Promise, Error, TypeError,
  encodeURIComponent, decodeURIComponent, parseFloat, isFinite,
  setTimeout: (fn) => {{ ctx._lastTimer = fn; return 1; }},
  clearTimeout: () => {{}},
  addEventListener: () => {{}},
  location: {{ hash: '#trend' }},
  innerWidth: 1440,
  devicePixelRatio: 1,
  document: {{
    title: '', activeElement: null,
    querySelector: (s) => getEl(s),
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(tag), addEventListener: () => {{}},
  }},
  Theme: {{
    on: () => {{}},
    palette: () => ['#111', '#222', '#333', '#444', '#555', '#666'],
    chart: () => ({{ muted: '#999', line: '#333', ink: '#eee', c1: '#111', prev: '#555', areaFill: '#1112', gapFill: '#3333', ev: '#99f', evInk: '#000', evFill: '#99f2' }}),
  }},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  uPlot: class {{
    constructor(_, data) {{
      this.over = {{ getBoundingClientRect: () => ({{ left: 0, top: 0 }}), offsetLeft: 0 }};
      this.bbox = {{ left: 0, top: 0, width: 500, height: 200 }};
      this.cursor = {{ idx: null, left: -1 }};
      this.data = data;
      plotMounts++;
      chartDraws.push(data);
    }}
    posToVal(x) {{ return x; }}
    valToPos(v) {{ return v; }}
    setSize() {{}}
    destroy() {{}}
  }},
  allowed: () => true,
  showLogin: () => {{}},
  showWho: () => {{}},
  brCard: () => {{}},
  Menu: {{ at: () => {{}} }},
  nowS: () => 1700086400,
  toDate: () => '2026-12-28',
  when: () => '12/28 10:00',
  dayStart: (t) => t,
  toInput: () => '2026-12-28T10:00',
  fromInput: () => 1700050000,
  post: async (p, body) => {{ postCalls.push([p, body]); return {{ ok: true }}; }},
  onSubmit: (f, fn) => {{ ctx._evSubmit = fn; }},
  fetch: (...args) => fetchImpl(...args),
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(helpers)}, ctx);
vm.runInContext({json.dumps(app_src)} + '\\nglobalThis.__app = {{ api, T, OV, trend, trendFetch, overview, loadOverviewDay, go, getShown: () => shown, setShown: (s) => (shown = s), setEnv: (s, m) => {{ SITE = s; ME = m; }} }};', ctx);
vm.runInContext('const circuitOf = (id) => SITE.circuits.find((c) => c.id === id);' + {json.dumps(names_src)}, ctx);
vm.runInContext({json.dumps(events_src)} + '\\nglobalThis.__ev = {{ EV, eventBox, addEvent }};', ctx);

const A = ctx.__app;
A.setEnv({{
  name: '測試', utc_offset_h: 8, raw_days: 90,
  categories: ['照明', '空調'],
  places: [],
  circuits: [{{ id: 'C1', name: '迴路1', area: '1F', category: '照明', role: 'branch', quantities: ['power_kw'] }}],
  quantities: {{ power_kw: {{ name: '有效功率', unit: 'kW', digits: 1, group: '電力' }} }},
  event_kinds: {{ saving: '節能' }},
}}, {{ user: {{ role: 'admin' }} }});

(async () => {{
  // 1. 必改 5a：舊查詢晚回來不會蓋掉新查詢畫面（拿掉 req !== T.req 會失敗）
  A.setShown('trend');
  A.T.picked = [{{ key: 'total:power_kw', idx: 0 }}];
  A.T.view = new ctx.Zoom.View({{ span: 86400, maxTime: 1700100000 }});
  let resolveSlow;
  let callNo = 0;
  fetchImpl = () => {{
    callNo++;
    if (callNo === 1) {{
      return new Promise((r) => {{
        resolveSlow = () => r({{ ok: true, status: 200, json: async () => ({{ bucket: 900, events: [], series: [{{ key: 'total:power_kw', points: [[1700010000, 111]], complete: 1 }}] }}) }});
      }});
    }}
    return Promise.resolve({{ ok: true, status: 200, json: async () => ({{ bucket: 60, events: [], series: [{{ key: 'total:power_kw', points: [[1700012000, 222]], complete: 1 }}] }}) }});
  }};
  A.T.view.set(1700010000, 1700020000);
  const pSlow = A.trendFetch();
  A.T.view.set(1700012000, 1700018000);
  const pFast = A.trendFetch();
  await pFast;
  resolveSlow();
  await pSlow;
  const staleProtected = A.T.view.bucket === 60 && getEl('#panels').innerHTML.includes('222.0') && !getEl('#panels').innerHTML.includes('111.0');

  // 2. 必改 5b：放大後 trend() 不會重新查詢拉走畫面（拿掉 trend() 的放大檢查會失敗）
  A.T.err = '';
  let autoCalls = 0;
  fetchImpl = () => {{
    autoCalls++;
    return Promise.resolve({{ ok: true, status: 200, json: async () => ({{ bucket: 60, events: [], series: [{{ key: 'total:power_kw', points: [[1700012000, 333]], complete: 1 }}] }}) }});
  }};
  await A.trend(() => true, false);
  const trendPausedWhenZoomed = autoCalls === 0;

  // 3. 必改 2：放大時新增事件，存檔後會收起表單並重載目前放大範圍（不重設範圍）
  let evFetchUrl = '';
  fetchImpl = (url) => {{
    evFetchUrl = url;
    return Promise.resolve({{ ok: true, status: 200, json: async () => ({{ bucket: 60, events: [{{ id: 9, from: 1700015000, to: null, title: '新增事件測試', kind_name: '節能', where: '全案場', note: '', who: 'admin' }}], series: [{{ key: 'total:power_kw', points: [[1700012000, 333]], complete: 1 }}] }}) }});
  }};
  ctx.__ev.addEvent(1700015000);
  await ctx._evSubmit({{ t0: '2026-12-28T10:00', t1: '', kind: 'saving', title: '新增事件測試', note: '', key: '' }});
  if (ctx._lastTimer) await ctx._lastTimer();
  const eventSavedWhileZoomed = ctx.__ev.EV.form === null && A.T.view.zoomed && evFetchUrl.includes('from=1700012000&to=1700018000') && getEl('#ev').innerHTML.includes('新增事件測試');

  // 4. 必改 3 + 建議 5：首次失敗(3c)、自動更新失敗(3a)、放大失敗後再 go()(3b) 都要顯示 #error 且無 unhandledRejection
  A.T.view.close(); A.T.view = null; A.setShown(null); ctx.location.hash = '#trend';
  fetchImpl = () => Promise.reject(new TypeError('Failed to fetch'));
  await A.go();
  const errFirstLoad = !getEl('#error').hidden;

  // 恢復正常載入（未放大），接著斷線跑自動更新 go() -> 3a
  fetchImpl = () => Promise.resolve({{ ok: true, status: 200, json: async () => ({{ bucket: 900, events: [], series: [{{ key: 'total:power_kw', points: [[1700000000, 100]], complete: 1 }}] }}) }});
  await A.go();
  const errClearedOnRecover = getEl('#error').hidden;
  fetchImpl = () => Promise.reject(new TypeError('Failed to fetch'));
  await A.go();
  const errAutoFail = !getEl('#error').hidden;

  // 恢復後放大，放大查詢失敗，再跑一次 go() -> 3b 不能藏掉錯誤且不能退出放大
  fetchImpl = () => Promise.resolve({{ ok: true, status: 200, json: async () => ({{ bucket: 900, events: [], series: [{{ key: 'total:power_kw', points: [[1700000000, 100]], complete: 1 }}] }}) }});
  await A.go();
  fetchImpl = () => Promise.reject(new TypeError('Failed to fetch'));
  A.T.view.set(1700010000, 1700020000);
  await new Promise((r) => setTimeout(r, 0));
  const errAfterZoomFail = !getEl('#error').hidden;
  await A.go();
  const errKeptAfterNextGo = !getEl('#error').hidden && A.T.view.zoomed;

  // 5. 必改 4：總覽放大曲線時，上方數字照常更新且不重設放大曲線
  A.T.view.close(); A.T.view = null; A.setShown(null); ctx.location.hash = '#overview';
  let ovPower = 123;
  fetchImpl = (url) => {{
    if (url.includes('overview')) {{
      return Promise.resolve({{ ok: true, status: 200, json: async () => ({{
        now: 1700050000, day0: 1700006400, contract_kw: 240, power_kw: ovPower, demand_kw: 150, demand_ratio: 0.625,
        power_need: 1, power_have: 1, today_kwh: ovPower * 10, yesterday_kwh: 1000, month_kwh: 5000, co2_t: 2.3,
        carbon_factor: 0.467, devices_ok: 10, devices_total: 10, alerts: 0,
        categories: [{{ name: '照明', kwh: 500 }}], problems: [],
        today_curve: [[1700006400, 100], [1700007300, 110]], yesterday_curve: [[1699920000, 90]],
      }}) }});
    }}
    return Promise.resolve({{ ok: true, status: 200, json: async () => ({{ bucket: 60, series: [{{ key: 'total:power_kw', points: [[1700010000, 105]] }}] }}) }});
  }};
  await A.go();
  A.OV.view.set(1700010000, 1700020000);
  await new Promise((r) => setTimeout(r, 0));
  const mountsBeforeOvRefresh = plotMounts;
  const rangeBeforeOvRefresh = [...A.OV.view.range];
  ovPower = 987;
  await A.overview(() => true, false);
  const overviewUpdatedTopWithoutResettingCurve =
    getEl('#ov-top').innerHTML.includes('987') &&
    A.OV.view.zoomed &&
    A.OV.view.range[0] === rangeBeforeOvRefresh[0] &&
    A.OV.view.range[1] === rangeBeforeOvRefresh[1] &&
    plotMounts === mountsBeforeOvRefresh;

  // 6. 建議 7：總覽放大查詢失敗時，下一次 go() 靠 keepError() 留住錯誤（/api/overview 成功但 /api/series 仍失敗）
  fetchImpl = (url) => {{
    if (url.includes('overview')) {{
      return Promise.resolve({{ ok: true, status: 200, json: async () => ({{
        now: 1700050000, day0: 1700006400, contract_kw: 240, power_kw: 500, demand_kw: 150, demand_ratio: 0.625,
        power_need: 1, power_have: 1, today_kwh: 5000, yesterday_kwh: 1000, month_kwh: 5000, co2_t: 2.3,
        carbon_factor: 0.467, devices_ok: 10, devices_total: 10, alerts: 0,
        categories: [{{ name: '照明', kwh: 500 }}], problems: [],
        today_curve: [[1700006400, 100], [1700007300, 110]], yesterday_curve: [[1699920000, 90]],
      }}) }});
    }}
    return Promise.reject(new TypeError('Failed to fetch'));
  }};
  A.OV.view.set(1700012000, 1700018000);
  await new Promise((r) => setTimeout(r, 0));
  const ovErrAfterZoomFail = !getEl('#error').hidden;
  await A.go();
  const ovErrKeptAfterGo = !getEl('#error').hidden && A.OV.view.zoomed;

  // 7. 必改 7：總覽放大查詢還沒回來就按「還原」，晚到的放大查詢不能蓋掉整天曲線（拿掉 OV.req++ 會失敗）
  let resolveLateOvZoom;
  let lateCount = 0;
  fetchImpl = (url) => {{
    if (url.includes('overview')) {{
      return Promise.resolve({{ ok: true, status: 200, json: async () => ({{
        now: 1700050000, day0: 1700006400, contract_kw: 240, power_kw: 500, demand_kw: 150, demand_ratio: 0.625,
        power_need: 1, power_have: 1, today_kwh: 5000, yesterday_kwh: 1000, month_kwh: 5000, co2_t: 2.3,
        carbon_factor: 0.467, devices_ok: 10, devices_total: 10, alerts: 0,
        categories: [{{ name: '照明', kwh: 500 }}], problems: [],
        today_curve: [[1700006400, 100], [1700007300, 110]], yesterday_curve: [[1699920000, 90]],
      }}) }});
    }}
    return new Promise((r) => {{
      lateCount++;
      const resolveThis = () => r({{ ok: true, status: 200, json: async () => ({{ bucket: 60, series: [{{ key: 'total:power_kw', points: [[1700012000, 777]] }}] }}) }});
      if (lateCount === 1) resolveLateOvZoom = resolveThis;
      else resolveThis();
    }});
  }};
  A.OV.view.clear();
  await new Promise((r) => setTimeout(r, 0));
  // 發出慢的放大查詢，馬上按還原，讓整天曲線畫完，再讓晚到的放大查詢回來
  A.OV.view.set(1700012000, 1700018000);
  await new Promise((r) => setTimeout(r, 0));
  A.OV.view.clear();
  await new Promise((r) => setTimeout(r, 0));
  const mountsAfterReset = plotMounts;
  const bucketAfterReset = A.OV.view.bucket;
  resolveLateOvZoom();
  await new Promise((r) => setTimeout(r, 10));
  const overviewLateZoomIgnored =
    !A.OV.view.zoomed &&
    A.OV.view.bucket === 900 &&
    bucketAfterReset === 900 &&
    plotMounts === mountsAfterReset;

  await new Promise((r) => setTimeout(r, 20));
  console.log(JSON.stringify({{
    staleProtected,
    trendPausedWhenZoomed,
    eventSavedWhileZoomed,
    errFirstLoad,
    errClearedOnRecover,
    errAutoFail,
    errAfterZoomFail,
    errKeptAfterNextGo,
    overviewUpdatedTopWithoutResettingCurve,
    ovErrAfterZoomFail,
    ovErrKeptAfterGo,
    overviewLateZoomIgnored,
    unhandledCount: unhandled.length,
  }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    res = _run_node(script)
    assert res["staleProtected"] is True
    assert res["trendPausedWhenZoomed"] is True
    assert res["eventSavedWhileZoomed"] is True
    assert res["errFirstLoad"] is True
    assert res["errClearedOnRecover"] is True
    assert res["errAutoFail"] is True
    assert res["errAfterZoomFail"] is True
    assert res["errKeptAfterNextGo"] is True
    assert res["overviewUpdatedTopWithoutResettingCurve"] is True
    assert res["ovErrAfterZoomFail"] is True
    assert res["ovErrKeptAfterGo"] is True
    assert res["overviewLateZoomIgnored"] is True
    assert res["unhandledCount"] == 0


def test_boards_refresh_skips_zoomed_widget():
    """直接執行 boards.js 的 refresh 函式，守住必改 5c（拿掉 v.zoom?.zoomed 時必須失敗）。"""
    boards_src = (WEB / "boards.js").read_text(encoding="utf-8")
    m = re.search(r"const refresh = [^\n]+;", boards_src)
    assert m, "boards.js refresh definition not found"

    script = f"""
const TYPES = {{ trend: {{ every: 60 }} }};
const document = {{ hidden: false }};
const nowS = () => 10000;
{m.group(0)}

let callsZoomed = 0;
refresh({{ zoom: {{ zoomed: true }}, at: 0, load: () => {{ callsZoomed++; }} }}, {{ type: 'trend' }});

let callsLive = 0;
refresh({{ zoom: {{ zoomed: false }}, at: 0, load: () => {{ callsLive++; }} }}, {{ type: 'trend' }});

console.log(JSON.stringify({{ callsZoomed, callsLive }}));
"""
    res = _run_node(script)
    assert res["callsZoomed"] == 0
    assert res["callsLive"] == 1


def test_energy_trend_widget_coarsens_old_zoom_and_uses_kwh_label():
    """直接執行 widgets.js 的 trend()，驗證必改 1（30 天／1 年／混合圖放大到較早日期不消失）與建議 1。"""
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")
    widgets_src = (WEB / "widgets.js").read_text(encoding="utf-8")
    script = f"""
const vm = require('node:vm');
const DAY = 86400;
const NOW = 1766894400; // 2025-12-28 12:00 UTC+8
const ctx = {{
  DAY,
  console, Date, Math, Number, String, Array, Object, Map, Set, Promise, RegExp,
  encodeURIComponent, isFinite,
  setTimeout: () => 1, clearTimeout: () => {{}}, addEventListener: () => {{}},
  document: {{ querySelector: () => null, activeElement: null }},
  SITE: {{
    name: '測試', utc_offset_h: 8, raw_days: 90, categories: ['照明'], places: [],
    circuits: [{{ id: 'M1', name: '總表', role: 'main', area: '1F', category: '', quantities: ['power_kw', 'energy_kwh'] }}],
    quantities: {{
      power_kw: {{ name: '有效功率', unit: 'kW', digits: 1, group: '電力' }},
      energy_kwh: {{ name: '用電量', unit: 'kWh', digits: 1, group: '電力', counter: true }},
    }},
  }},
  ME: {{ user: {{ role: 'admin' }} }},
  Theme: {{
    HEX: /^#[0-9a-f]{{6}}$/i,
    palettes: () => ({{ delta: {{ name: '台達藍', colors: ['#111', '#222', '#333', '#444', '#555', '#666'] }} }}),
    palette: () => ['#111', '#222', '#333', '#444', '#555', '#666'],
    chart: () => ({{ ink: '#eee', muted: '#999', line: '#333', card: '#111', field: '#000', prev: '#555', ev: '#99f', evInk: '#000', evFill: '#99f2', lampOff: '#555', LV: {{ good: '#0f0', warn: '#ff0', bad: '#f00' }} }}),
    inkOn: () => '#fff',
    heatColor: () => '#00f',
    contrast: () => 7,
  }},
  nowS: () => NOW,
  local: (t) => new Date((t + 8 * 3600) * 1000),
  p2: (n) => String(n).padStart(2, '0'),
  hm: (t) => {{ const d = new Date((t + 8 * 3600) * 1000); return String(d.getUTCHours()).padStart(2, '0') + ':' + String(d.getUTCMinutes()).padStart(2, '0'); }},
  md: (t) => {{ const d = new Date((t + 8 * 3600) * 1000); return (d.getUTCMonth() + 1) + '/' + d.getUTCDate(); }},
  toDate: (t) => new Date((t + 8 * 3600) * 1000).toISOString().slice(0, 10),
  fromDate: () => NOW - DAY,
  nf: (v) => String(v),
  kwh: (v) => String(v),
  full: (v) => String(v),
  ownName: () => '',
  esc: (s) => String(s ?? ''),
  isGroup: (id) => id === 'total' || /^(cat|loc)\\./.test(id),
  label: (k) => k,
  qOf: (k) => k.slice(k.lastIndexOf(':') + 1),
  sources: () => [],
  numbered: (l) => l || [],
  api: async () => ({{}}),
  STATE: {{}},
  LEVEL: {{}},
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(widgets_src)} + '\\nglobalThis.Widgets = Widgets;', ctx);

const makeGet = (log) => async (path) => {{
  log.push(path);
  if (path.startsWith('usage?')) {{
    const mb = /bucket=([^&]+)/.exec(path)[1];
    const n = +/n=(\\d+)/.exec(path)[1];
    const step = mb === 'day' ? DAY : mb === 'hour' ? 3600 : 900;
    const atNow = Math.floor((NOW + 8 * 3600) / step) * step - 8 * 3600;
    const pts = [];
    for (let i = n - 1; i >= 0; i--) pts.push([atNow - i * step, 12.5]);
    return {{ series: [{{ key: 'total', points: pts }}] }};
  }}
  const f = +/from=(\\d+)/.exec(path)[1], t = +/to=(\\d+)/.exec(path)[1];
  return {{ bucket: 900, events: [], series: [{{ key: 'total:power_kw', points: [[f, 50], [Math.floor((f + t) / 2), 60]], complete: 1 }}] }};
}};

const cBase = (range) => ({{ w: 800, h: 400, big: false, range, colors: (ids) => ids.map(() => '#111'), safe: false }});

(async () => {{
  // Case 1：30 天用電量圖放大到 26 天前的 1.2 天 -> 改查每天一格、仍有資料、範圍列標「每天用電量」
  const log1 = [];
  const r1 = await ctx.Widgets.TYPES.trend.data(
    {{ range: '30d', bucket: 0, view: 'chart', axes: 'split', points: [{{ key: 'total:energy_kwh' }}] }},
    makeGet(log1),
    cBase([NOW - 26 * DAY, NOW - 24.8 * DAY]),
  );

  // Case 2：功率 + 用電量混合圖放大到 26 天前 -> 用電量柱子不消失，且說明退成每天一格
  const log2 = [];
  const r2 = await ctx.Widgets.TYPES.trend.data(
    {{ range: '30d', bucket: 0, view: 'chart', axes: 'split', points: [{{ key: 'total:power_kw' }}, {{ key: 'total:energy_kwh' }}] }},
    makeGet(log2),
    cBase([NOW - 26 * DAY, NOW - 24.8 * DAY]),
  );

  // Case 3：1 年用電量圖放大到 200 天前 -> 仍有資料（n <= 400）
  const log3 = [];
  const r3 = await ctx.Widgets.TYPES.trend.data(
    {{ range: '1y', bucket: 0, view: 'chart', axes: 'split', points: [{{ key: 'total:energy_kwh' }}] }},
    makeGet(log3),
    cBase([NOW - 200 * DAY, NOW - 198 * DAY]),
  );

  // Case 4：近 1 天內用電量放大 6 小時 -> 維持每小時用電量
  const log4 = [];
  const r4 = await ctx.Widgets.TYPES.trend.data(
    {{ range: '24h', bucket: 0, view: 'chart', axes: 'split', points: [{{ key: 'total:energy_kwh' }}] }},
    makeGet(log4),
    cBase([NOW - 10 * 3600, NOW - 4 * 3600]),
  );

  console.log(JSON.stringify({{
    c1: {{ url: log1[0], rows: r1.table?.rows?.length || 0, meta: r1.meta, hasChart: r1.blocks.some((b) => b.type === 'chart'), xAxis: r1.blocks[0].option.xAxis }},
    c2: {{ urls: log2, energyPts: r2.blocks[0].option.series[1].data.length, note: r2.blocks[1].text, xAxis: r2.blocks[0].option.xAxis }},
    c3: {{ url: log3[0], rows: r3.table?.rows?.length || 0, hasChart: r3.blocks.some((b) => b.type === 'chart') }},
    c4: {{ url: log4[0], rows: r4.table?.rows?.length || 0, meta: r4.meta }},
  }}));
}})();
"""
    res = _run_node(script)
    assert "bucket=day" in res["c1"]["url"]
    assert res["c1"]["hasChart"] is True and res["c1"]["rows"] >= 1
    assert res["c1"]["meta"]["kind"] == "用電量"
    assert "每天一格" in res["c1"]["meta"]["note"]

    assert any("bucket=day" in u for u in res["c2"]["urls"])
    assert res["c2"]["energyPts"] >= 1
    assert "每天一格" in res["c2"]["note"]
    # 必改 6：上下兩格時間軸都必須關閉 containShape 與 boundaryGap，且共用完全相同的 min/max，柱狀圖才不會左右撐寬錯位
    xs = res["c2"]["xAxis"]
    assert len(xs) == 2
    assert xs[0]["min"] == xs[1]["min"] and xs[0]["max"] == xs[1]["max"]
    assert all(x.get("containShape") is False and x.get("boundaryGap") is False for x in xs)
    assert all(x.get("containShape") is False for x in res["c1"]["xAxis"])

    assert "bucket=day" in res["c3"]["url"]
    assert res["c3"]["hasChart"] is True and res["c3"]["rows"] >= 1

    assert "bucket=hour" in res["c4"]["url"]
    assert res["c4"]["rows"] >= 1
    assert res["c4"]["meta"]["kind"] == "用電量"


def test_series_api_zoom_resolution_and_gaps(tmp_path):
    """後端 /api/series：2 小時回 1 分鐘、24 小時回 15 分鐘、超過保留期退回 15 分鐘、缺口不補 0。"""
    site = config.load(DEMO)
    st = Store(tmp_path / "zoom.db", raw_days=90)
    st.register(site.point_ids())
    now = int(time.time()) // 900 * 900
    cid = next(c.id for c in site.circuits if c.role == "branch" and "power_kw" in c.points)
    pid = st.ids[f"{cid}:power_kw"]

    agg_rows = [(pid, t, 50.0, 48.0, 52.0, 50.0, 15) for t in range(now - 86400, now, 900)]
    old_t0 = now - 100 * 86400
    agg_rows += [(pid, t, 40.0, 39.0, 41.0, 40.0, 15) for t in range(old_t0, old_t0 + 7200, 900)]
    raw_rows = [
        (pid, t, 55.0)
        for t in range(now - 3 * 3600, now, 60)
        if not (now - 5400 <= t < now - 4200)
    ]
    with st.lock:
        st.db.executemany("insert or replace into agg15 values(?,?,?,?,?,?,?)", agg_rows)
        st.db.executemany("insert or replace into sample values(?,?,?)", raw_rows)
        st.db.commit()

    col = Collector(site, st.sink)
    app = create_app(site, st, col)
    client = TestClient(app)

    assert client.get("/zoom.js").status_code == 200
    html = client.get("/").text
    assert html.index('src="zoom.js"') < html.index('src="app.js"')

    r24 = client.get(f"/api/series?from={now - 86400}&to={now}&key={cid}:power_kw").json()
    assert r24["bucket"] == 900

    r2 = client.get(f"/api/series?from={now - 7200}&to={now}&key={cid}:power_kw").json()
    assert r2["bucket"] == 60
    pts = r2["series"][0]["points"]
    assert all(p[1] > 0 for p in pts)
    assert not any(now - 5400 <= p[0] < now - 4200 for p in pts)

    rold = client.get(f"/api/series?from={old_t0}&to={old_t0 + 7200}&key={cid}:power_kw").json()
    assert rold["bucket"] == 900
    assert len(rold["series"][0]["points"]) > 0
    st.close()


def test_zoom_static_contracts_and_zbar_contrast():
    """檢查 4.4／4.6 必備畫面規格與建議 4（範圍列按鈕框線對比 >= 3.0）。"""
    app_js = (WEB / "app.js").read_text(encoding="utf-8")
    boards_js = (WEB / "boards.js").read_text(encoding="utf-8")
    css = (WEB / "style.css").read_text(encoding="utf-8")

    assert app_js.index('id="limit"') < app_js.index('class="items"')
    assert "範圍內最後一筆" in app_js
    assert "Theme.palette('delta')" in app_js
    assert "inflight" in app_js
    assert re.search(r"\.picker select\{[^}]*min-height:\s*40px", css)
    assert re.search(r"\.z-host\{[^}]*touch-action:\s*pan-y", css)

    assert "框選放大時，其他趨勢圖一起放大" in boards_js
    assert "if (B.kiosk" in boards_js

    # 建議 4：.zbar button 框線對比 .zbar 底色（--pal-bg）與按鈕底色（--card）皆須 >= 3.0
    m = re.search(r"\.zbar button\{[^}]*border-color:\s*var\(--([a-z0-9-]+)\)", css)
    assert m, ".zbar button must explicitly specify high-contrast border-color"
    tok = m.group(1)
    dark, light, _ = _parse_css_vars()
    for mode, palette in (("dark", dark), ("light", light)):
        assert _contrast(palette[tok], palette["pal-bg"]) >= 3.0, f"{mode} zbar border vs pal-bg < 3"
        assert _contrast(palette[tok], palette["card"]) >= 3.0, f"{mode} zbar border vs card < 3"
