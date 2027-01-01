"""v0.24.0 第五項：其他自選點位的小部件也能從樹選（任務單 24-5 第 7 節）。用 node 跑真的 names、tree、pick、boards。"""
import json

from tests.test_places_ui import BASE, js
from tests.test_widgets_layout import WEB, _run_node

SITE = """
globalThis.addEventListener ||= () => {};
const api = async () => ({}), nf = String, kwh = String;
const c = (id, name, spot, quantities, more = {}) => ({id, name, spot, quantities, role: 'branch', category: '空調', ...more});
let SITE = {
  name: '測試廠', utc_offset_h: 8, categories: ['空調'],
  places: ['loc.A', 'loc.A/2F'], equips: ['eq.冰水'], boards: {LP: '照明盤'}, board_tags: {LP: 'PNL-1'},
  quantities: {
    power_kw: {name: '有效功率', unit: 'kW', group: '電力', digits: 1, counter: false},
    energy_kwh: {name: '正向電能', unit: 'kWh', group: '電力', digits: 1, counter: true, use: '用電量'},
    current_a: {name: '電流', unit: 'A', group: '電力', digits: 1, counter: false},
    voltage_a: {name: 'A 相電壓', unit: 'V', group: '電力', digits: 1, counter: false},
    temp_c: {name: '溫度', unit: '°C', group: '環境', digits: 1, counter: false},
    humidity_pct: {name: '相對濕度', unit: '%', group: '環境', digits: 1, counter: false},
    water_m3: {name: '水量', unit: 'm³', group: '水', digits: 2, counter: true, use: '用水量'},
  },
  circuits: [
    c('m1', '空調箱', ['A', '2F'], ['current_a', 'energy_kwh', 'power_kw', 'voltage_a'], {tag: 'AHU', equip: ['冰水'], labels: {power_kw: ['AHU.KW', '風車功率']}}),
    c('m2', '插座', ['A', '2F'], ['energy_kwh', 'current_a']),
    c('m3', '照明', ['A', '2F'], ['power_kw', 'current_a', 'voltage_a']),
    c('m4', '冰機1', ['A', '2F'], ['power_kw', 'current_a', 'temp_c'], {equip: ['冰水']}),
    c('m5', '冰機2', ['A', '2F'], ['power_kw', 'current_a', 'temp_c'], {equip: ['冰水']}),
    c('m6', '水泵', ['A', '2F'], ['power_kw', 'current_a', 'voltage_a']),
    c('w1', '自來水表', ['水表間'], ['water_m3']),
    c('e1', '純電度表', ['電度間'], ['energy_kwh']),
    c('t1', '室外溫濕', ['屋頂'], ['temp_c', 'humidity_pct']),
    {id: 'v1', name: '純度數虛擬', role: 'virtual', quantities: ['energy_kwh']},
  ],
};
const n = (key, name, kind, parent) => ({key, name, kind, parent, kwh: 1, kw: 1, kw_miss: 0, prev_kwh: 1, have: 1, need: 1, rest_kwh: null, check: '', note: ''});
const place = {nodes: [
  n('total', '總用電', 'root', null),
  n('loc.A', 'A', 'place', 'total'),
  n('loc.A/2F', '2F', 'place', 'loc.A'),
  n('m1', '空調箱', 'circuit', 'loc.A/2F'),
  n('m2', '插座', 'circuit', 'loc.A/2F'),
  n('m3', '照明', 'circuit', 'loc.A/2F'),
  n('m4', '冰機1', 'circuit', 'loc.A/2F'),
  n('m5', '冰機2', 'circuit', 'loc.A/2F'),
  n('m6', '水泵', 'circuit', 'loc.A/2F'),
]};
const allOpen = (roots) => { const s = new Set(); const w = (x) => { s.add(x.key); x.kids.forEach(w); }; roots.forEach(w); return s; };
const canOf = (fd) => (q, sum) => { const v = SITE.quantities[q]; return !!v && (!v.counter || fd.counter || fd.limits) && !(sum && fd.limits && v.counter); };
"""

# 依真實 HTML 文件順序建樹與查詢的輕量 DOM（不手寫假選擇器對應，確保 querySelector 順序與瀏覽器一致）
MINI_DOM = r"""
const VOID_TAGS = new Set(['INPUT', 'IMG', 'BR', 'HR', 'META', 'LINK']);
const unesc = (s) => s.replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&').replace(/&#(\d+);/g, (_, d) => String.fromCharCode(+d));

function makeEl(tag) {
  const t = tag.toUpperCase();
  const attrs = {}, kids = [], listeners = {};
  const nd = {
    tagName: t, attrs, style: {}, open: false, scrollTop: 0, isConnected: true,
    _parent: null, _text: '', _rect: {left: 0, top: 0, width: 0, height: 0},
    dataset: new Proxy({}, {
      get: (_, k) => attrs['data-' + String(k).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase())],
      set: (_, k, v) => { attrs['data-' + String(k).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase())] = String(v); return true; },
      has: (_, k) => ('data-' + String(k).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase())) in attrs,
    }),
    get className() { return attrs.class || ''; },
    set className(v) { attrs.class = String(v); },
    get hidden() { return 'hidden' in attrs; },
    set hidden(v) { if (v) attrs.hidden = ''; else delete attrs.hidden; },
    get disabled() { return 'disabled' in attrs; },
    set disabled(v) { if (v) attrs.disabled = ''; else delete attrs.disabled; },
    get checked() { return 'checked' in attrs; },
    set checked(v) { if (v) attrs.checked = ''; else delete attrs.checked; },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return k in attrs ? attrs[k] : null; },
    hasAttribute(k) { return k in attrs; },
    removeAttribute(k) { delete attrs[k]; },
    append(...xs) {
      xs.forEach((x) => {
        if (!x || typeof x !== 'object') return;
        if (x._parent) x.remove();
        x._parent = nd; kids.push(x);
      });
    },
    prepend(...xs) {
      for (let i = xs.length - 1; i >= 0; i--) {
        const x = xs[i];
        if (!x || typeof x !== 'object') continue;
        if (x._parent) x.remove();
        x._parent = nd; kids.unshift(x);
      }
    },
    remove() {
      if (!nd._parent) return;
      const pk = nd._parent.children, idx = pk.indexOf(nd);
      if (idx >= 0) pk.splice(idx, 1);
      nd._parent = null;
    },
    replaceChildren(...xs) {
      while (kids.length) kids.pop()._parent = null;
      nd.append(...xs);
    },
    get children() { return kids; },
    get parentElement() { return nd._parent; },
    get firstElementChild() { return kids[0] || null; },
    focus() { document.activeElement = nd; },
    contains(x) { return x === nd || kids.some((k) => k.contains(x)); },
    getBoundingClientRect() { return nd._rect; },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    removeEventListener(ev, fn) { const l = listeners[ev]; if (l) { const i = l.indexOf(fn); if (i >= 0) l.splice(i, 1); } },
    dispatch(ev, e = {}) {
      const event = {target: nd, preventDefault() {}, stopPropagation() {}, ...e};
      for (let cur = nd; cur; cur = cur._parent) {
        if (ev === 'click' && cur.onclick) cur.onclick(event);
        if (ev === 'input' && cur.oninput) cur.oninput(event);
        if (ev === 'change' && cur.onchange) cur.onchange(event);
        (cur._listeners?.[ev] || []).forEach((fn) => fn(event));
      }
    },
    _listeners: listeners,
    matches(sel) { return matchSelector(nd, sel); },
    closest(sel) { for (let cur = nd; cur; cur = cur._parent) if (matchSelector(cur, sel)) return cur; return null; },
    querySelectorAll(sel) {
      const out = [];
      const walk = (p) => { for (const k of p.children) { if (matchSelector(k, sel)) out.push(k); walk(k); } };
      walk(nd);
      return out;
    },
    querySelector(sel) {
      const walk = (p) => {
        for (const k of p.children) {
          if (matchSelector(k, sel)) return k;
          const hit = walk(k);
          if (hit) return hit;
        }
        return null;
      };
      return walk(nd);
    },
    get textContent() { return kids.length ? nd._text + kids.map((k) => k.textContent).join('') : nd._text; },
    set textContent(v) { while (kids.length) kids.pop()._parent = null; nd._text = String(v ?? ''); },
    get innerHTML() { return nd._html || ''; },
    set innerHTML(html) {
      nd._html = String(html ?? '');
      while (kids.length) kids.pop()._parent = null;
      nd._text = '';
      parseInto(nd, nd._html);
      if (t === 'SELECT') {
        const opts = nd.querySelectorAll('option');
        const selOpt = opts.find((o) => 'selected' in o.attrs) || opts[0];
        nd.value = selOpt ? (selOpt.attrs.value ?? selOpt.textContent) : '';
      }
    },
  };
  // 只有表單控制元件才有預設字串 value（div、span 等非表單元素沒有 value，與真實瀏覽器一致！）
  if (t === 'INPUT' || t === 'SELECT' || t === 'TEXTAREA' || t === 'OPTION' || t === 'BUTTON') {
    nd._val = '';
    Object.defineProperty(nd, 'value', {
      get() { return nd._val; },
      set(v) {
        const s = String(v ?? '');
        if (t === 'SELECT') {
          const opts = nd.querySelectorAll('option');
          nd._val = opts.some((o) => (o.attrs.value ?? o.textContent) === s) ? s : '';
        } else nd._val = s;
      },
    });
  }
  return nd;
}

function matchSimple(nd, s) {
  let rest = s.trim();
  if (!rest) return false;
  // 支援 :not(...)
  const notRe = /:not\(([^)]+)\)/g;
  let nm;
  while ((nm = notRe.exec(rest))) { if (matchSimple(nd, nm[1])) return false; }
  rest = rest.replace(/:not\([^)]+\)/g, '');
  for (const am of rest.matchAll(/\[([a-zA-Z0-9_-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g)) {
    const k = am[1], want = am[2] ?? am[3] ?? am[4];
    if (!(k in nd.attrs)) return false;
    if (want !== undefined && nd.attrs[k] !== want) return false;
  }
  rest = rest.replace(/\[[^\]]*\]/g, '');
  const tagM = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(rest);
  if (tagM) { if (nd.tagName !== tagM[0].toUpperCase()) return false; rest = rest.slice(tagM[0].length); }
  for (const cm of rest.matchAll(/\.([a-zA-Z0-9_-]+)/g)) {
    const cls = (nd.attrs.class || '').split(/\s+/);
    if (!cls.includes(cm[1])) return false;
  }
  return true;
}

function matchSelector(nd, sel) {
  return sel.split(',').some((one) => {
    const parts = one.trim().replace(/\s*>\s*/g, ' > ').split(/\s+/);
    let cur = nd, i = parts.length - 1;
    if (!matchSimple(cur, parts[i])) return false;
    i--;
    while (i >= 0) {
      if (parts[i] === '>') {
        i--;
        cur = cur._parent;
        if (!cur || !matchSimple(cur, parts[i])) return false;
        i--;
      } else {
        cur = cur._parent;
        while (cur && !matchSimple(cur, parts[i])) cur = cur._parent;
        if (!cur) return false;
        i--;
      }
    }
    return true;
  });
}

function parseInto(root, html) {
  const stack = [root];
  const re = /<\/([a-zA-Z][a-zA-Z0-9-]*)\s*>|<([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[a-zA-Z0-9_:-]+(?:=(?:"[^"]*"|'[^']*'|[^\s"'>]+))?)*)\s*\/?>|([^<]+)/g;
  let m;
  while ((m = re.exec(html))) {
    const cur = stack[stack.length - 1];
    if (m[1]) {
      const close = m[1].toUpperCase();
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tagName === close) { stack.length = i; break; }
      }
    } else if (m[2]) {
      const node = makeEl(m[2]);
      const attrStr = m[3] || '';
      for (const a of attrStr.matchAll(/([a-zA-Z0-9_:-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g)) {
        const k = a[1], v = a[2] !== undefined ? unesc(a[2]) : a[3] !== undefined ? unesc(a[3]) : a[4] !== undefined ? unesc(a[4]) : '';
        node.attrs[k] = v;
        if (k === 'value' && 'value' in node) node._val = v;
      }
      cur.append(node);
      if (!VOID_TAGS.has(node.tagName)) stack.push(node);
    } else if (m[4]) {
      cur._text += unesc(m[4]);
    }
  }
  // 把所有 select 的預設 value 設成第一個 option（或 selected option）
  root.querySelectorAll('select').forEach((s) => {
    const opts = s.querySelectorAll('option');
    const selOpt = opts.find((o) => 'selected' in o.attrs) || opts[0];
    s._val = selOpt ? (selOpt.attrs.value ?? selOpt.textContent) : '';
  });
}

document.createElement = (tag) => {
  if (tag === 'template') {
    const host = makeEl('div');
    return {
      get innerHTML() { return host.innerHTML; },
      set innerHTML(v) { host.innerHTML = v; },
      get content() { return {firstElementChild: host.firstElementChild}; },
    };
  }
  return makeEl(tag);
};
const el = (html) => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstElementChild; };
"""


def _vm(body: str, extra: str = "") -> dict:
    return _run_node(BASE + js("names.js", "tree.js", "pick.js") + SITE + extra + "\nconst out = {};\n" + body + "\nconsole.log(JSON.stringify(out));")


def _boards_points_harness(body: str, real_pick: bool = False) -> dict:
    """在 node 載入真實的 theme/zoom/plot/widgets/names/tree/pick 與 boards.js 裡的 pointsField/scatterDock/checkList，使用真實 HTML 順序解析。"""
    s = (WEB / "boards.js").read_text(encoding="utf-8")
    i = s.index("  const srcList = ")
    j = s.index("  const CURVE_NOTE = ", i)
    boards_part = s[i:j]
    # 抽 settings() 裡保留欄位與 picture 同名欄位的邏輯
    si = s.index("    const fieldId = ")
    sj = s.index("    const tell = ", si)
    keep_part = s[si:sj]
    mock_pick = "" if real_pick else """
const pickedTrees = [];
Pick.make = (opts) => {
  const t = makeEl('div');
  t._opts = opts; t.load = () => { t._loaded = (t._loaded || 0) + 1; }; t.redraw = () => { t._redraws = (t._redraws || 0) + 1; }; t.stop = () => {};
  pickedTrees.push(t);
  return t;
};
"""
    head = (
        "const localStorage = {getItem: () => null, setItem() {}}, getComputedStyle = () => ({getPropertyValue: () => '#131c2e'});"
        "const numbered = (x) => x, nowS = () => 1800000000, clearPlots = () => {};"
        "globalThis.matchMedia = () => ({matches: true, addEventListener() {}, removeEventListener() {}});"
        "document.documentElement = {dataset: {}}; document.querySelectorAll = () => [];"
        + js("theme.js", "zoom.js", "plot.js", "widgets.js")
        + MINI_DOM
        + """
const W = Widgets, STYLES = W.STYLES, AGGS = W.AGGS, HEX = W.HEX, CURVE_NOTE = '';
function sources(want) {
  const has = (c) => want.some((q) => c.quantities.includes(q)), sum = want.some((q) => ['power_kw', 'energy_kwh'].includes(q)), one = want.length === 1 ? ':' + want[0] : '';
  const row = (c, g) => [c.id, one ? label(c.id + one) : c.name, '', g];
  return [...(sum ? [['total', '總用電', '', ''], ...SITE.places.map((p) => [p, label(p + ':x'), '', '']), ...(SITE.equips || []).map((p) => [p, label(p + ':x'), '', '']), ...Object.keys(SITE.boards || {}).map((p) => [p, label(p + ':x'), '', ''])] : []),
    ...SITE.circuits.filter((c) => c.role === 'virtual' && has(c)).map((c) => row(c, '虛擬點位')),
    ...SITE.circuits.filter((c) => c.role !== 'virtual' && has(c)).map((c) => row(c, '單一迴路'))];
}
"""
        + mock_pick
        + boards_part
        + f"\nconst KEEP_FN = {json.dumps(keep_part)};\n"
    )
    return _vm(body, head)


def test_filter_rules_and_omitted_notes():
    """篩選：儀表指針無累積量；即時數字無合計用電量但有單一電表用電量；趨勢圖都有；省略提示正確。"""
    out = _vm("""
      const T = Pick.build(place, 'place'), open = allOpen(T);
      const run = (fd) => {
        const can = canOf(fd);
        const ks = Pick.rows(T, {open, can}).rows.filter((x) => x.p).map((x) => x.p.key);
        return {ks, omit: Pick.omitted(T, can)};
      };
      out.gauge = run({one: true});
      out.number = run({max: 12, limits: true});
      out.trend = run({max: 8, counter: true, styles: true, agg: true});
    """)
    assert not any(k.endswith(":energy_kwh") or k.endswith(":water_m3") for k in out["gauge"]["ks"])
    assert "total:power_kw" in out["gauge"]["ks"] and "m1:power_kw" in out["gauge"]["ks"]
    assert out["gauge"]["omit"] == "累積量（例如度數）不能用在這裡，沒有列出"

    assert "total:energy_kwh" not in out["number"]["ks"] and "loc.A:energy_kwh" not in out["number"]["ks"]
    assert "m1:energy_kwh" in out["number"]["ks"] and "w1:water_m3" in out["number"]["ks"]
    assert out["number"]["omit"] == "合計用電量不能用在這裡，沒有列出"

    assert {"total:energy_kwh", "loc.A:energy_kwh", "m1:energy_kwh", "w1:water_m3"} <= set(out["trend"]["ks"])
    assert out["trend"]["omit"] == ""


def test_empty_meters_and_branches_are_pruned():
    """空的層：只有累積量的電表在儀表指針的樹上不出現，只剩這種電表的那一層也不出現（瀏覽與搜尋皆然）。"""
    out = _vm("""
      const T = Pick.build(place, 'place'), open = allOpen(T);
      const gaugeCan = canOf({one: true}), trendCan = canOf({counter: true});
      const nodeKeys = (o) => Pick.rows(T, o).rows.filter((x) => !x.p).map((x) => x.n.key);
      out.gaugeBrowse = nodeKeys({open, can: gaugeCan});
      out.gaugeSearchWater = nodeKeys({text: '水表', can: gaugeCan});
      out.gaugeSearchKwh = nodeKeys({text: '電度', can: gaugeCan});
      out.gaugeSearchVirtual = nodeKeys({text: '純度數', can: gaugeCan});
      out.trendBrowse = nodeKeys({open, can: trendCan});
    """)
    for dead in ("w1", "loc.水表間", "e1", "loc.電度間", "v1", "*virtual"):
        assert dead not in out["gaugeBrowse"], (dead, out["gaugeBrowse"])
        assert dead in out["trendBrowse"], (dead, out["trendBrowse"])
    assert out["gaugeSearchWater"] == []
    assert out["gaugeSearchKwh"] == []
    assert out["gaugeSearchVirtual"] == []


def test_whole_meter_picks_first_allowed_quantity():
    """整個電表加入時：主要點位不能選時，改用下一個可以選的（功率 → 用電量 → 其他）。"""
    out = _vm("""
      const gaugeCan = canOf({one: true}), trendCan = canOf({counter: true}), numCan = canOf({limits: true});
      out.m2Trend = Pick.main(circuitOf('m2'), trendCan);
      out.m2Num = Pick.main(circuitOf('m2'), numCan);
      out.m2Gauge = Pick.main(circuitOf('m2'), gaugeCan);
      out.e1Gauge = Pick.main(circuitOf('e1'), gaugeCan);
      out.m1Gauge = Pick.main(circuitOf('m1'), gaugeCan);
    """)
    assert out["m2Trend"] == "m2:energy_kwh"
    assert out["m2Num"] == "m2:energy_kwh"
    assert out["m2Gauge"] == "m2:current_a"
    assert out["e1Gauge"] == ""
    assert out["m1Gauge"] == "m1:power_kw"


def test_list_all_three_find_modes_follow_real_html_order():
    """必改 1、2：照 boards.js 真的 HTML 順序找元素，三種找法（依量測項目、依空間、依設備）清單都有點位。"""
    out = _boards_points_harness("""
      const specs = [
        ['number', {k: 'points', t: 'points', n: '點位', max: 12, limits: true}],
        ['gauge', {k: 'point', t: 'points', n: '點位', max: 1, one: true}],
        ['trend', {k: 'points', t: 'points', n: '點位', max: 8, styles: true, counter: true, agg: true}],
      ];
      out.modes = specs.map(([type, fd]) => {
        const d = {type, opts: fd.one ? {[fd.k]: ''} : {[fd.k]: []}};
        const f = pointsField(fd, d, () => {});
        const by = f.querySelector('select[data-by]');
        // 1. 預設「依量測項目」就有點位
        const qCount = f.querySelectorAll('.checks input').length;
        const qShow = [!f.querySelector('[data-of=q]').hidden, f.querySelector('[data-of=at]').hidden];
        // 2. 切「依空間」並選空間 A：顯示空間選單且清單有點位
        by.value = 'spot'; by.onchange();
        const placeSel = f.querySelector('[data-at]');
        placeSel.value = 'A'; placeSel.onchange();
        const spotCount = f.querySelectorAll('.checks input').length;
        const spotShow = [f.querySelector('[data-of=q]').hidden, !f.querySelector('[data-of=at]').hidden];
        // 3. 切「依設備」：顯示設備選單且清單有點位
        by.value = 'equip'; by.onchange();
        const equipCount = f.querySelectorAll('.checks input').length;
        const equipShow = [f.querySelector('[data-of=q]').hidden, !f.querySelector('[data-of=at]').hidden];
        f.stop();
        return {type, qCount, qShow, spotCount, spotShow, equipCount, equipShow};
      });
    """)
    for r in out["modes"]:
        assert r["qCount"] > 0 and r["qShow"] == [True, True], r
        assert r["spotCount"] > 0 and r["spotShow"] == [True, True], r
        assert r["equipCount"] > 0 and r["equipShow"] == [True, True], r


def test_real_pick_make_button_labels_and_in_use_position():
    """必改 2：真的 Pick.make 畫出來的按鈕文字（單選「選用／使用中」且使用中會移動、多選「加入／已加入」與選滿）。"""
    s = (WEB / "boards.js").read_text(encoding="utf-8")
    i = s.index("  const srcList = ")
    j = s.index("  const CURVE_NOTE = ", i)
    boards_part = s[i:j]
    script = (
        BASE + js("names.js", "tree.js", "pick.js") + SITE.replace("const api = async () => ({})", "const api = async () => place")
        + "const localStorage = {getItem: () => null, setItem() {}}, getComputedStyle = () => ({getPropertyValue: () => '#131c2e'});"
        + "const numbered = (x) => x, nowS = () => 1800000000, clearPlots = () => {};"
        + "globalThis.matchMedia = () => ({matches: true, addEventListener() {}, removeEventListener() {}});"
        + "document.documentElement = {dataset: {}}; document.querySelectorAll = () => [];"
        + js("theme.js", "zoom.js", "plot.js", "widgets.js")
        + MINI_DOM
        + """
const W = Widgets, STYLES = W.STYLES, AGGS = W.AGGS, HEX = W.HEX, CURVE_NOTE = '';
function sources(want) {
  const has = (c) => want.some((q) => c.quantities.includes(q)), sum = want.some((q) => ['power_kw', 'energy_kwh'].includes(q)), one = want.length === 1 ? ':' + want[0] : '';
  const row = (c, g) => [c.id, one ? label(c.id + one) : c.name, '', g];
  return [...(sum ? [['total', '總用電', '', ''], ...SITE.places.map((p) => [p, label(p + ':x'), '', ''])] : []),
    ...SITE.circuits.filter((c) => has(c)).map((c) => row(c, ''))];
}
"""
        + boards_part
        + """
(async () => {
  const snap = (t) => t.querySelectorAll('.pk-add').map((b) => [b.dataset.add, b.textContent, b.getAttribute('aria-disabled')]);
  const openNode = (t, key) => { const b = t.querySelector(`[data-t="${key}"]`); if (b && b.getAttribute('aria-expanded') === 'false') b.dispatch('click'); };

  // 1. 單選（儀表指針）：使用中在目前選的點位，按另一個「選用」後「使用中」移到新點位
  const d1 = {type: 'gauge', opts: {point: 'total:power_kw'}};
  const f1 = pointsField({k: 'point', t: 'points', n: '點位', max: 1, one: true}, d1, () => {});
  const col1 = makeEl('aside'); f1.dock(col1, true);
  const t1 = col1.querySelector('.pk');
  await new Promise((r) => setTimeout(r, 0));
  openNode(t1, 'loc.A'); openNode(t1, 'loc.A/2F');
  const oneBefore = snap(t1);
  t1.querySelectorAll('.pk-add').find((b) => b.dataset.add === 'm1:power_kw').dispatch('click');
  const oneAfter = snap(t1);
  const oneHint = t1.querySelector('.pk-hint').textContent;

  // 2. 多選（趨勢圖，max=2）：按鈕寫「加入／已加入」，選滿後其餘按鈕 aria-disabled 且顯示已選滿
  const d2 = {type: 'trend', opts: {points: [{key: 'total:power_kw'}]}};
  const f2 = pointsField({k: 'points', t: 'points', n: '點位', max: 2, counter: true, styles: true, agg: true}, d2, () => {});
  const col2 = makeEl('aside'); f2.dock(col2, true);
  const t2 = col2.querySelector('.pk');
  await new Promise((r) => setTimeout(r, 0));
  const multiBefore = snap(t2);
  t2.querySelectorAll('.pk-add').find((b) => b.dataset.add === 'total:energy_kwh').dispatch('click');
  openNode(t2, 'loc.A');
  const multiFull = snap(t2);
  const multiFullHint = t2.querySelector('.pk-hint').textContent;
  f1.stop(); f2.stop();
  console.log(JSON.stringify({oneBefore, oneAfter, oneHint, multiBefore, multiFull, multiFullHint}));
})();
"""
    )
    res = _run_node(script)
    b1 = dict((k, (txt, dis)) for k, txt, dis in res["oneBefore"])
    a1 = dict((k, (txt, dis)) for k, txt, dis in res["oneAfter"])
    assert b1["total:power_kw"] == ("使用中", "true")
    assert b1["m1:power_kw"] == ("選用", None)
    assert a1["total:power_kw"] == ("選用", None)
    assert a1["m1:power_kw"] == ("使用中", "true")
    assert "已選滿" not in res["oneHint"]

    b2 = dict((k, (txt, dis)) for k, txt, dis in res["multiBefore"])
    f2 = dict((k, (txt, dis)) for k, txt, dis in res["multiFull"])
    assert b2["total:power_kw"] == ("已加入", "true")
    assert b2["total:energy_kwh"] == ("加入", None)
    assert f2["total:energy_kwh"] == ("已加入", "true")
    assert f2["loc.A:power_kw"] == ("加入", "true")
    assert "已選滿 2 個" in res["multiFullHint"]


def test_all_eight_widgets_match_list_rules_and_saved_config():
    """9 種小部件：樹上點位完全符合 can()、清單選得到的單一電表和感測器樹上都有、樹與清單存檔完全相同、舊不合規點位保留。"""
    out = _boards_points_harness("""
      const T = Pick.build(place, 'place'), open = allOpen(T);
      const specs = [
        ['number', {k: 'points', t: 'points', n: '點位', max: 12, limits: true}, ['m1:power_kw', 'm2:energy_kwh', 't1:temp_c']],
        ['table', {k: 'points', t: 'points', n: '點位', max: 40, limits: true}, ['m1:power_kw', 'w1:water_m3', 't1:humidity_pct']],
        ['picture', {k: 'points', t: 'points', n: '點位', max: 30, limits: true}, ['m1:power_kw', 'm2:energy_kwh']],
        ['trend', {k: 'points', t: 'points', n: '點位', max: 8, styles: true, counter: true, agg: true}, ['total:energy_kwh', 'm1:power_kw', 't1:temp_c']],
        ['heat', {k: 'point', t: 'points', n: '點位', max: 1, one: true, counter: true}, ['m2:energy_kwh']],
        ['week', {k: 'point', t: 'points', n: '點位', max: 1, one: true, counter: true}, ['m2:energy_kwh']],
        ['gauge', {k: 'point', t: 'points', n: '點位', max: 1, one: true}, ['m1:power_kw']],
        ['hist', {k: 'point', t: 'points', n: '點位', max: 1, one: true}, ['t1:temp_c']],
        ['scatter', {k: 'x', t: 'points', n: '橫軸點位', max: 1, one: true}, ['m1:current_a']],
      ];
      out.results = specs.map(([type, fd, pickKeys]) => {
        const can = canPick(fd);
        const treeKeys = new Set(Pick.rows(T, {open, can}).rows.filter((x) => x.p).map((x) => x.p.key));
        const allValid = [...treeKeys].every((k) => can(qOf(k), W.group(k.slice(0, k.lastIndexOf(':')))));
        const singleListKeys = SITE.circuits.flatMap((x) => x.quantities.filter((q) => can(q, false)).map((q) => `${x.id}:${q}`));
        const missingInTree = singleListKeys.filter((k) => !treeKeys.has(k));
        const dTree = {type, opts: fd.one ? {[fd.k]: ''} : {[fd.k]: []}};
        const dList = {type, opts: fd.one ? {[fd.k]: ''} : {[fd.k]: []}};
        const fTree = pointsField(fd, dTree, () => {});
        const fList = pointsField(fd, dList, () => {});
        pickKeys.forEach((k) => {
          fTree.addKey(k, false, null, null);
          const q = qOf(k);
          const sel = fList.querySelector('[data-q]'); sel.value = q; sel.onchange();
          const cb = fList.querySelectorAll('.checks input').find((i) => i.value === k);
          if (cb) { cb.checked = true; cb.onchange(); }
        });
        fTree.stop(); fList.stop();
        return {type, allValid, missingInTree, sameSaved: JSON.stringify(dTree.opts) === JSON.stringify(dList.opts), saved: dTree.opts};
      });
      const legacy = {type: 'gauge', opts: {point: 'm1:energy_kwh', min: 0, max: 100}};
      pointsField({k: 'point', t: 'points', n: '點位', max: 1, one: true}, legacy, () => {}).stop();
      out.legacyKept = legacy.opts;
    """)
    assert len(out["results"]) == 9
    for r in out["results"]:
        assert r["allValid"] is True and r["missingInTree"] == [] and r["sameSaved"] is True, r
    assert out["legacyKept"] == {"point": "m1:energy_kwh", "min": 0, "max": 100}


def test_single_select_replaces_and_saves_string():
    """只選一個（熱圖、儀表指針、分布圖）：直接換掉、使用中位置正確、存檔為字串、其他設定不動、無已選滿提示。"""
    out = _boards_points_harness("""
      const d = {type: 'gauge', opts: {point: 'm1:power_kw', min: 10, max: 200, warn: 150}};
      const f = pointsField({k: 'point', t: 'points', n: '點位', max: 1, one: true}, d, () => {});
      const col = makeEl('aside');
      f.dock(col, true);
      const t = pickedTrees.at(-1);
      const initHas = [t._opts.has('m1:power_kw'), t._opts.has('t1:temp_c'), t._opts.one, t._opts.full()];
      const dupRes = f.addKey('m1:power_kw', false, null, null);
      const repRes = f.addKey('t1:temp_c', false, null, null);
      const afterHas = [t._opts.has('m1:power_kw'), t._opts.has('t1:temp_c')];
      out.initHas = initHas;
      out.dupRes = dupRes;
      out.repRes = repRes;
      out.afterHas = afterHas;
      out.opts = d.opts;
      out.said = f.querySelector('[data-said]').textContent;
      out.sideTitle = f.sideTitle;
      f.stop();
    """)
    assert out["initHas"] == [True, False, True, False]
    assert out["dupRes"] is False and out["repRes"] is True
    assert out["afterHas"] == [False, True]
    assert out["opts"] == {"point": "t1:temp_c", "min": 10, "max": 200, "warn": 150}
    assert isinstance(out["opts"]["point"], str)
    assert out["said"].startswith("改成「室外溫濕」的溫度")


def test_scatter_dual_axis_tree_rules():
    """散佈圖 4.5 全部規則：初始軸、空軸自動切換（含從清單選 S1）、兩軸皆有時不切、使用中只看目前軸、兩軸可同點位、拖到欄位放該軸。"""
    out = _boards_points_harness("""
      const makeScatter = (initX, initY) => {
        const d = {type: 'scatter', opts: {x: initX, y: initY, range: '7d', fit: true}};
        const g = makeEl('dialog'), prev = makeEl('div'), col = makeEl('aside');
        prev.className = 'b-prev'; g.append(prev);
        const fx = pointsField({k: 'x', t: 'points', n: '橫軸點位', max: 1, one: true}, d, () => {});
        const fy = pointsField({k: 'y', t: 'points', n: '縱軸點位', max: 1, one: true}, d, () => {});
        const dock = scatterDock([fx, fy], d, g);
        dock.dock(col, true);
        const t = pickedTrees.at(-1), head = t._opts.head;
        const curAxis = () => head.querySelector('[data-axis=x]').getAttribute('aria-pressed') === 'true' ? 'x' : 'y';
        const setAxis = (ax) => { head.querySelector(`[data-axis=${ax}]`).dispatch('click'); };
        return {d, fx, fy, prev, dock, t, curAxis, setAxis};
      };

      const s00 = makeScatter('', ''), s01 = makeScatter('', 'm1:power_kw'), s10 = makeScatter('m1:power_kw', ''), s11 = makeScatter('m1:power_kw', 't1:temp_c');
      out.initAxes = [s00.curAxis(), s01.curAxis(), s10.curAxis(), s11.curAxis()];

      s00.t._opts.add('t1:temp_c', false, null);
      const afterX = {axis: s00.curAxis(), x: s00.d.opts.x, y: s00.d.opts.y, hasSameOnY: s00.t._opts.has('t1:temp_c'), xSaid: s00.fx.querySelector('[data-said]').textContent};
      s00.t._opts.add('t1:temp_c', false, null);
      const afterY = {axis: s00.curAxis(), x: s00.d.opts.x, y: s00.d.opts.y, hasSameOnY: s00.t._opts.has('t1:temp_c'), ySaid: s00.fy.querySelector('[data-said]').textContent};

      s00.setAxis('x');
      s00.t._opts.add('m1:power_kw', false, null);
      const stayX = {axis: s00.curAxis(), x: s00.d.opts.x, y: s00.d.opts.y};

      s00.t._opts.add('m3:current_a', false, s00.fy);
      const dropOnY = {x: s00.d.opts.x, y: s00.d.opts.y};
      s00.t._opts.add('m4:temp_c', false, s00.prev);
      const dropOnPrev = {x: s00.d.opts.x, y: s00.d.opts.y};

      // S1：兩軸都空時從清單選橫軸，樹也自動切到縱軸
      const sList = makeScatter('', '');
      const cb = sList.fx.querySelectorAll('.checks input').find((i) => i.value === 'm1:power_kw');
      cb.checked = true; cb.onchange();
      out.listAutoSwitch = {axis: sList.curAxis(), x: sList.d.opts.x, y: sList.d.opts.y};

      out.afterX = afterX; out.afterY = afterY; out.stayX = stayX; out.dropOnY = dropOnY; out.dropOnPrev = dropOnPrev;
      [s00, s01, s10, s11, sList].forEach((s) => s.dock.stop());
    """)
    assert out["initAxes"] == ["x", "x", "y", "x"]
    assert out["afterX"]["axis"] == "y" and out["afterX"]["x"] == "t1:temp_c" and out["afterX"]["hasSameOnY"] is False
    assert "橫軸改成" in out["afterX"]["xSaid"]
    assert out["afterY"]["axis"] == "y" and out["afterY"]["x"] == "t1:temp_c" and out["afterY"]["y"] == "t1:temp_c" and out["afterY"]["hasSameOnY"] is True
    assert "縱軸改成" in out["afterY"]["ySaid"]
    assert out["stayX"] == {"axis": "x", "x": "m1:power_kw", "y": "t1:temp_c"}
    assert out["dropOnY"] == {"x": "m1:power_kw", "y": "m3:current_a"}
    assert out["dropOnPrev"] == {"x": "m4:temp_c", "y": "m3:current_a"}
    assert out["listAutoSwitch"] == {"axis": "y", "x": "m1:power_kw", "y": ""}


def test_full_limit_blocks_both_tree_and_list_and_recovers():
    """選滿：樹和清單兩邊都不能再加且都有說明；重複也不會改設定；移除一個後兩邊恢復。"""
    out = _boards_points_harness("""
      const d = {type: 'number', opts: {points: []}};
      const f = pointsField({k: 'points', t: 'points', n: '點位', max: 12, limits: true}, d, () => {});
      const col = makeEl('aside'); f.dock(col, true);
      const t = pickedTrees.at(-1);
      const keys = ['m1:power_kw','m1:current_a','m1:voltage_a','m1:energy_kwh','m2:current_a','m2:energy_kwh','m3:power_kw','m3:current_a','m4:power_kw','m4:current_a','m5:power_kw','m5:current_a'];
      keys.forEach((k) => f.addKey(k, false, null, null));
      const dupOk = f.addKey('m1:power_kw', false, null, null);
      const dupSaid = f.querySelector('[data-said]').textContent;
      const overOk = f.addKey('m6:power_kw', false, null, null);
      const overSaid = f.querySelector('[data-said]').textContent;
      const sel = f.querySelector('[data-q]'); sel.value = 'power_kw'; sel.onchange();
      const m6CbFull = f.querySelectorAll('.checks input').find((i) => i.value === 'm6:power_kw');
      const fullState = {
        len: d.opts.points.length,
        treeFull: t._opts.full(),
        cnt: f.querySelector('[data-n]').textContent,
        limHidden: f.querySelector('[data-lim]').hidden,
        limText: f.querySelector('[data-lim]').textContent,
        listDisabled: !!m6CbFull?.disabled,
      };
      f.querySelectorAll('.pt[data-i]')[0].querySelector('[data-rm]').onclick();
      const m6CbAfter = f.querySelectorAll('.checks input').find((i) => i.value === 'm6:power_kw');
      const afterRemove = {
        len: d.opts.points.length,
        treeFull: t._opts.full(),
        cnt: f.querySelector('[data-n]').textContent,
        limHidden: f.querySelector('[data-lim]').hidden,
        listDisabled: !!m6CbAfter?.disabled,
      };
      out.dup = {dupOk, dupSaid}; out.over = {overOk, overSaid}; out.fullState = fullState; out.afterRemove = afterRemove;
      f.stop();
    """)
    assert out["dup"]["dupOk"] is False and "已經在這裡" in out["dup"]["dupSaid"]
    assert out["over"]["overOk"] is False and "已選滿 12 個，移除一個才能再加" in out["over"]["overSaid"]
    assert out["fullState"] == {
        "len": 12, "treeFull": True, "cnt": "已選 12 / 12",
        "limHidden": False, "limText": "已選滿 12 個，移除一個才能再加", "listDisabled": True,
    }
    assert out["afterRemove"] == {
        "len": 11, "treeFull": False, "cnt": "已選 11 / 12",
        "limHidden": True, "listDisabled": False,
    }


def test_picture_drop_positions_out_of_bounds_no_image_and_existing_pins_unmoved():
    """底圖：四個角落、正中間、超出圖片範圍限制 0..100；無底圖或點按鈕用預設位置；既有數值不動。"""
    out = _boards_points_harness("""
      const d = {type: 'picture', opts: {image: 'floor.png', points: [{key: 'total:power_kw', x: 20, y: 30}, {key: 'm1:current_a'}]}};
      const dlg = makeEl('dialog'), prev = makeEl('div'), bpic = makeEl('div'), picDiv = makeEl('div');
      prev.className = 'b-prev'; bpic.className = 'b-pic';
      bpic.append(picDiv); prev.append(bpic); dlg.append(prev);
      picDiv._rect = {left: 100, top: 50, width: 400, height: 300};
      const f = pointsField({k: 'points', t: 'points', n: '點位', max: 30, limits: true}, d, () => {});
      dlg.append(f);
      // 四個角落 + 正中間
      f.addKey('m1:power_kw', false, prev, {clientX: 100, clientY: 50});   // TL (0, 0)
      f.addKey('m2:current_a', false, prev, {clientX: 500, clientY: 50});  // TR (100, 0)
      f.addKey('m3:power_kw', false, prev, {clientX: 100, clientY: 350});  // BL (0, 100)
      f.addKey('m4:power_kw', false, prev, {clientX: 500, clientY: 350});  // BR (100, 100)
      f.addKey('m5:power_kw', false, prev, {clientX: 300, clientY: 200});  // Center (50, 50)
      // 超出圖片上下左右邊界 → 限制在 0..100
      f.addKey('m3:current_a', false, prev, {clientX: 40, clientY: -20});  // 左上外 → (0, 0)
      f.addKey('m4:current_a', false, prev, {clientX: 620, clientY: 480}); // 右下外 → (100, 100)
      // 按「加入」與拖到點位欄 → 預設位置（沒有 x、y）
      f.addKey('m6:power_kw', false, null, null);
      f.addKey('t1:temp_c', false, f, {clientX: 250, clientY: 150});
      out.withImg = d.opts.points;

      const dNo = {type: 'picture', opts: {image: '', points: []}};
      const fNo = pointsField({k: 'points', t: 'points', n: '點位', max: 30, limits: true}, dNo, () => {});
      dlg.append(fNo);
      fNo.addKey('m1:power_kw', false, prev, {clientX: 300, clientY: 200});
      out.noImg = dNo.opts.points;
      f.stop(); fNo.stop();
    """)
    pts = out["withImg"]
    assert pts[0] == {"key": "total:power_kw", "x": 20, "y": 30}
    assert pts[1] == {"key": "m1:current_a"}
    assert pts[2] == {"key": "m1:power_kw", "x": 0, "y": 0}
    assert pts[3] == {"key": "m2:current_a", "x": 100, "y": 0}
    assert pts[4] == {"key": "m3:power_kw", "x": 0, "y": 100}
    assert pts[5] == {"key": "m4:power_kw", "x": 100, "y": 100}
    assert pts[6] == {"key": "m5:power_kw", "x": 50, "y": 50}
    assert pts[7] == {"key": "m3:current_a", "x": 0, "y": 0}
    assert pts[8] == {"key": "m4:current_a", "x": 100, "y": 100}
    assert pts[9] == {"key": "m6:power_kw"}
    assert pts[10] == {"key": "t1:temp_c"}
    assert out["noImg"] == [{"key": "m1:power_kw"}]


def test_period_change_keeps_points_field_scroll_and_picture_same_key_fields():
    """換期間（4.8、S2、S3）：保留 points 欄位與清單捲動位置；底圖兩個同名 k='points' 不拿錯；aside aria-label 同步。"""
    out = _boards_points_harness("""
      const runKeep = (fields, steps) => {
        const d = {opts: {range: '24h', days: 14, own_time: false}};
        const host = makeEl('div'), v = {model: null};
        const shownFields = () => fields.filter((x) => !x.when || x.when(d.opts));
        const tell = () => {}, changed = () => {};
        let seq = 0;
        const field = (x) => {
          const n = makeEl('div'); n._seq = ++seq; n._type = x.t; n._key = x.k;
          if (x.t === 'points') { const ch = makeEl('div'); ch.className = 'checks'; ch.scrollTop = 60; n.append(ch); }
          return n;
        };
        const draw = eval('(function(){' + KEEP_FN + '; return draw; })()');
        draw();
        const ch = host.querySelector('.checks');
        if (ch) ch.scrollTop = 60;
        // 模擬瀏覽器在 replaceChildren 把節點移除再放回時將 scrollTop 歸零
        const origRC = host.replaceChildren.bind(host);
        host.replaceChildren = (...xs) => {
          host.querySelectorAll('.checks').forEach((c) => { c.scrollTop = 0; });
          origRC(...xs);
        };
        const before = host.children.map((x) => [x._key, x._type, x._seq]);
        steps.forEach((patch) => { Object.assign(d.opts, patch); draw(); });
        const after = host.children.map((x) => [x._key, x._type, x._seq]);
        return {before, after, keptScroll: host.querySelector('.checks')?.scrollTop ?? null};
      };

      out.trend = runKeep(
        [{k: 'points', t: 'points'}, {k: 'range', t: 'select'}, {k: 'bucket', t: 'interval'}],
        [{range: '7d'}, {range: '30d'}, {own_time: true}],
      );
      out.heat = runKeep(
        [{k: 'point', t: 'points'}, {k: 'days', t: 'select'}, {k: 'from', t: 'date', when: (o) => o.days === 'custom'}],
        [{days: 'custom'}],
      );
      out.picture = runKeep(
        [{k: 'image', t: 'image'}, {k: 'points', t: 'points'}, {k: 'points', t: 'place'}],
        [{range: '7d'}],
      );
    """)
    assert out["trend"]["before"][0] == ["points", "points", 1]
    assert out["trend"]["after"][0] == ["points", "points", 1]
    assert out["trend"]["keptScroll"] == 60
    assert out["heat"]["before"][0] == ["point", "points", 1]
    assert out["heat"]["after"][0] == ["point", "points", 1]
    assert out["heat"]["keptScroll"] == 60
    assert any(x[0] == "from" for x in out["heat"]["after"])
    assert out["picture"]["before"][1][:2] == ["points", "points"] and out["picture"]["before"][2][:2] == ["points", "place"]
    assert out["picture"]["after"][1] == out["picture"]["before"][1]
    assert out["picture"]["after"][2][:2] == ["points", "place"]
    boards_src = (WEB / "boards.js").read_text(encoding="utf-8")
    assert "col.setAttribute('aria-label', pick.sideTitle)" in boards_src


def test_tree_error_fallback_and_widget_tips():
    """樹讀不到時 8 種小部件顯示「從清單選」仍然可以用（綜合圖維持「依類型」）；提示字依小部件種類不同。"""
    out = _boards_points_harness("""
      const checkTip = (type, fd) => {
        const d = {type, opts: fd.one ? {[fd.k]: ''} : {[fd.k]: []}};
        const f = pointsField(fd, d, () => {});
        f.dock(makeEl('aside'), true);
        const o = pickedTrees.at(-1)._opts;
        f.stop();
        return {fallback: o.fallback, tip: o.tip};
      };
      out.num = checkTip('number', {k: 'points', n: '點位', max: 12, limits: true});
      out.pic = checkTip('picture', {k: 'points', n: '點位', max: 30, limits: true});
      out.gauge = checkTip('gauge', {k: 'point', n: '點位', max: 1, one: true});
      out.pickSrc = (WEB_PICK_ERR_CHECK);
    """.replace("(WEB_PICK_ERR_CHECK)", json.dumps((WEB / "pick.js").read_text(encoding="utf-8"))))
    assert out["num"]["fallback"] == "從清單選" and "拖到預覽" in out["num"]["tip"][0]
    assert out["pic"]["fallback"] == "從清單選" and "拖到底圖" in out["pic"]["tip"][0]
    assert out["gauge"]["fallback"] == "從清單選" and "選用" in out["gauge"]["tip"][0]
    assert "fallback = '依類型'" in out["pickSrc"]
