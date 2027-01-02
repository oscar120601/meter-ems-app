'use strict';
const PROTO = {'modbus-tcp': 'Modbus TCP', 'bacnet-ip': 'BACnet/IP', mqtt: 'MQTT', 'opc-ua': 'OPC UA', rest: 'REST API', database: '資料庫', snmp: 'SNMP'};
const RANGES = [['3h', '3 小時', 10800], ['24h', '24 小時', 86400], ['7d', '7 天', 604800], ['30d', '30 天', 2592000], ['1y', '1 年', 31536000]];
const STATE = {ok: ['正常', 'good'], wait: ['等待第一次讀取', 'muted'], unstable: ['偶爾沒回應', 'warn-t'], offline: ['沒回應，降頻重試', 'bad-t'], line_down: ['線路連不上', 'bad-t'], silent: ['太久沒送資料', 'bad-t']};
const $ = (s, r = document) => r.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => '&#' + c.charCodeAt(0) + ';');
let SITE, ME, timer, plots = [], themeHooks = [], pageClean = [], gen = 0;
const onTheme = (fn) => { themeHooks.push(fn); };
Theme.on(() => themeHooks.forEach((fn) => fn()));

const inflight = new Map();
const api = (path) => {
  const dedupe = path.startsWith('series?');
  if (dedupe && inflight.has(path)) return inflight.get(path);
  const p = (async () => {
    const r = await fetch('api/' + path);
    if (r.status === 401) { showLogin(); throw new Error('請先登入'); }
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '讀取失敗（' + r.status + '）');
    return r.json();
  })();
  if (dedupe) {
    inflight.set(path, p);
    const clear = () => { if (inflight.get(path) === p) inflight.delete(path); };
    p.then(clear, clear);
  }
  return p;
};
const kwh = (v) => nf(v, v != null && v < 100 ? 1 : 0);
const nf = (v, d = 0) => v == null ? '—' : Number(v).toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d});
// 一律用案場時區顯示，和看畫面的電腦時區無關
const local = (t) => new Date((t + SITE.utc_offset_h * 3600) * 1000);
const p2 = (n) => String(n).padStart(2, '0');
const hm = (t) => { const d = local(t); return p2(d.getUTCHours()) + ':' + p2(d.getUTCMinutes()); };
const md = (t) => { const d = local(t); return (d.getUTCMonth() + 1) + '/' + d.getUTCDate(); };
const stamp = (t) => t ? md(t) + ' ' + hm(t) + ':' + p2(local(t).getUTCSeconds()) : '—';

// ---------------------------------------------------------------- 圖
function chart(el, spec) {
  const build = typeof spec === 'function' ? spec : () => spec;
  const init = build();
  let u = null, ro = null, tip = null, detachZoom = null, localView = null, localBar = null;
  if (!init.zoom && init.times && init.times.length >= 2) {
    const step = init.daily ? 86400 : 0, t0 = init.times[0], t1 = init.times.at(-1) + (step || 60);
    localView = new Zoom.View({
      base: [t0, t1], fixed: true, daily: !!init.daily, snap: step,
      minSpan: step || 300, maxSpan: Math.max(step || 300, t1 - t0), minTime: t0, maxTime: t1,
      onChange: () => { if (el.isConnected) mount(); },
    });
    localBar = document.createElement('div');
    localBar.className = 'zbar';
    localBar.hidden = true;
    el.parentNode.insertBefore(localBar, el);
    localView.attachBar(localBar);
  }
  const view = init.zoom || localView;
  const teardownPlot = () => {
    if (detachZoom) { detachZoom(); detachZoom = null; }
    if (ro) { ro.disconnect(); ro = null; }
    if (u) { u.destroy(); u = null; }
    if (tip) { tip.remove(); tip = null; }
  };
  const destroy = () => {
    teardownPlot();
    if (localView) { localView.close(); localView = null; }
    if (localBar) { localBar.remove(); localBar = null; }
  };
  function mount() {
    teardownPlot();
    const {times, series, unit, digits, height = 260, sync, refLine, range, markX, daily, gaps, marks, events = [], onpick, bands} = build();
    const th = Theme.chart();
    const activeRange = localView && localView.zoomed ? localView.range : range;
    const one = times.length === 1;
    const xRange = activeRange || (one ? [times[0] - (daily ? 86400 : 3600), times[0] + (daily ? 86400 : 3600)] : null);
    const inRange = (t) => !xRange || (t >= xRange[0] && t <= xRange[1]);
    const vis = [];
    series.forEach((s) => s.values.forEach((v, i) => { if (v != null && inRange(times[i])) vis.push(v); }));
    const max = Math.max(...(vis.length ? vis : series.flatMap((s) => s.values.filter((v) => v != null))), refLine ? refLine.value : -Infinity);
    const min = Math.min(...(vis.length ? vis : series.flatMap((s) => s.values.filter((v) => v != null))));
    tip = document.createElement('div');
    tip.className = 'tip'; tip.hidden = true;
    const axis = {stroke: th.muted, grid: {stroke: th.line, width: 1}, ticks: {show: false}, font: '12px system-ui'};
    u = new uPlot({
      width: Math.max(280, el.clientWidth), height, tzDate: (ts) => local(ts), legend: {show: false},
      cursor: {y: false, sync: sync ? {key: sync} : undefined, points: {size: 8}, drag: {x: false, y: false}},
      scales: {x: {time: true, range: xRange ? () => xRange : undefined}, y: {range: () => {
        if (!isFinite(min)) return [0, 1];
        if (min >= 0 && min < max * 0.6) return [0, (max || 1) * 1.08];
        const pad = Math.max((max - min) * .15, Math.abs(max) * .01, .1); return [min - pad, max + pad]; }}},
      axes: [{...axis, space: 70, size: 30, ...(one && daily && !activeRange ? {splits: () => [times[0] - 86400, times[0], times[0] + 86400]} : {}), values: (_, ts, __, ___, incr) => ts.map((t) => incr >= 86400 ? md(t) : hm(t) === '00:00' ? md(t) : hm(t))},
        {...axis, size: 60, values: (_, vs) => vs.map((v) => v.toLocaleString('en-US', {maximumFractionDigits: 2}))}],
      series: [{}, ...series.map((s) => ({stroke: s.color, width: s.thin ? 1 : 2, points: one ? {show: true, size: 8, fill: s.color} : {show: false}, spanGaps: false, fill: s.fill}))],
      bands,
      hooks: {
        drawSeries: marks && marks.length ? [(u, i) => {               // 修正過的時間在底部畫小三角形
          if (i !== 1) return;
          const c = u.ctx, b = u.bbox, r = devicePixelRatio, y = b.top + b.height; c.save(); c.fillStyle = th.ink;
          marks.forEach((t) => { const x = u.valToPos(t, 'x', true); if (x < b.left || x > b.left + b.width) return; c.beginPath(); c.moveTo(x, y - 9 * r); c.lineTo(x - 5 * r, y); c.lineTo(x + 5 * r, y); c.fill(); });
          c.restore();
        }] : [],
        drawClear: gaps && gaps.length ? [(u) => {                     // 缺資料的時段鋪灰底
          const c = u.ctx, b = u.bbox; c.save(); c.fillStyle = th.gapFill;
          gaps.forEach(([a, z]) => { const x = Math.max(b.left, u.valToPos(a, 'x', true)), y = Math.min(b.left + b.width, u.valToPos(z, 'x', true)); if (y > x) c.fillRect(x, b.top, Math.max(2, y - x), b.height); });
          c.restore();
        }] : [],
        draw: [...(one && series.length === 1 ? [(u) => {              // 只有一個時間點且單一條線時標出數值，不靠滑鼠也看得到
          const v = series[0].values[0]; if (v == null) return;
          const x = u.valToPos(times[0], 'x', true), c = u.ctx, r = devicePixelRatio;
          const y = Math.max(u.bbox.top + 16 * r, u.valToPos(v, 'y', true) - 8 * r);
          c.save(); c.fillStyle = th.ink; c.font = `600 ${12 * r}px system-ui`; c.textAlign = 'center'; c.textBaseline = 'bottom';
          c.fillText(`${nf(v, digits)}${unit ? ' ' + unit : ''}`, x, y);
          c.restore();
        }] : []), ...(events.length ? [(u) => drawEvents(u, events)] : []), ...(markX ? [(u) => {
          const x = u.valToPos(markX.t, 'x', true), c = u.ctx, r = devicePixelRatio;
          if (x < u.bbox.left || x > u.bbox.left + u.bbox.width) return;
          c.save(); c.strokeStyle = th.muted; c.setLineDash([6 * r, 4 * r]); c.lineWidth = 1.5 * r; c.beginPath(); c.moveTo(x, u.bbox.top); c.lineTo(x, u.bbox.top + u.bbox.height); c.stroke();
          c.fillStyle = th.ink; c.font = 12 * r + 'px system-ui'; c.textAlign = 'left'; c.fillText(markX.label + ' →', x + 6 * r, u.bbox.top + 14 * r); c.restore();
        }] : refLine ? [(u) => {
          const y = u.valToPos(refLine.value, 'y', true), c = u.ctx, r = devicePixelRatio;
          c.save(); c.strokeStyle = th.muted; c.setLineDash([6 * r, 4 * r]); c.lineWidth = 1.5 * r; c.beginPath(); c.moveTo(u.bbox.left, y); c.lineTo(u.bbox.left + u.bbox.width, y); c.stroke();
          c.fillStyle = th.ink; c.font = 12 * r + 'px system-ui'; c.textAlign = 'right'; c.fillText(refLine.label, u.bbox.left + u.bbox.width, y - 6 * r); c.restore();
        }] : [])],
        setCursor: [(u) => {
          const i = u.cursor.idx;
          if (i == null || u.cursor.left < 0) { tip.hidden = true; return; }
          tip.innerHTML = `<span class="muted">${md(times[i])}${daily ? '' : ' ' + hm(times[i])}</span>` + series.filter((s) => !bands || s.values[i] != null).map((s) => `<div><i class="key" style="background:${s.color}"></i>${esc(s.name)}　${nf(s.values[i], digits)} ${esc(unit)}</div>`).join('');
          tip.hidden = false;
          const x = u.cursor.left + u.over.offsetLeft, w = tip.offsetWidth;
          tip.style.left = (x + w + 16 > el.clientWidth ? Math.max(0, x - w - 12) : x + 12) + 'px'; tip.style.top = '8px';
        }],
      },
    }, [times, ...series.map((s) => s.values)], el);
    el.style.position = 'relative'; el.append(tip);
    if (view) detachZoom = Zoom.attachUPlot(el, u, view, {onDblClick: onpick});
    else if (onpick) u.over.ondblclick = () => { if (u.cursor.left >= 0) onpick(u.posToVal(u.cursor.left, 'x')); };
    ro = new ResizeObserver(() => u && u.setSize({width: Math.max(280, el.clientWidth), height}));
    ro.observe(el);
  }
  mount();
  plots.push(destroy);
  onTheme(() => { if (el.isConnected) mount(); });
}
// 事件：虛線加編號；有結束時間的鋪一層淡色。編號擠在一起時往下錯開
function drawEvents(u, events) {
  const th = Theme.chart(), c = u.ctx, b = u.bbox, r = devicePixelRatio, used = []; c.save(); c.font = `bold ${11 * r}px system-ui`; c.textAlign = 'center'; c.textBaseline = 'middle';
  events.forEach((e) => {
    const x = u.valToPos(e.from, 'x', true), z = e.to ? u.valToPos(e.to, 'x', true) : x, a = Math.max(b.left, x), k = Math.min(b.left + b.width, z);
    if (z < b.left || x > b.left + b.width) return;
    if (k > a) { c.fillStyle = th.evFill; c.fillRect(a, b.top, k - a, b.height); }
    c.strokeStyle = th.ev; c.lineWidth = 1.5 * r; c.setLineDash([3 * r, 3 * r]); c.beginPath(); c.moveTo(a, b.top); c.lineTo(a, b.top + b.height); c.stroke();
    let row = 0; while (used.some(([p, q]) => q === row && Math.abs(p - a) < 20 * r) && row < 6) row++;
    used.push([a, row]); const y = b.top + (9 + row * 19) * r, w = Math.max(18 * r, c.measureText(e.no).width + 10 * r);
    c.fillStyle = th.ev; c.fillRect(a - w / 2, y - 8 * r, w, 16 * r); c.fillStyle = th.evInk; c.fillText(e.no, a, y + r);
  });
  c.restore();
}
const clearPlots = () => { plots.forEach((f) => f()); plots = []; themeHooks = []; };
// 不同序列對齊到同一組時間；中間漏資料要留空，不能連成直線
function align(list, bucket) {
  const set = new Set(list.flatMap((s) => s.map((p) => p[0])));
  let ts = [...set].sort((a, b) => a - b);
  const extra = [];
  for (let i = 1; i < ts.length; i++) if (ts[i] - ts[i - 1] > bucket * 2.5) extra.push(ts[i - 1] + bucket);
  if (extra.length) ts = [...ts, ...extra].sort((a, b) => a - b);
  return [ts, list.map((s) => { const m = new Map(s.map((p) => [p[0], p[1]])); return ts.map((t) => m.get(t) ?? null); })];
}

// 每條線自己的缺口：[起, 迄]。開頭還沒有資料的那一段不算
function holes(list, bucket, end) {
  const out = [];
  list.forEach((s) => { for (let i = 1; i < s.length; i++) if (s[i][0] - s[i - 1][0] > bucket * 2.5) out.push([s[i - 1][0] + bucket, s[i][0]]);
    if (s.length && end - s.at(-1)[0] > Math.max(bucket * 3.5, 900)) out.push([s.at(-1)[0] + bucket, end]); });
  return out;
}
const full = (r) => r == null ? '—' : r >= 1 ? '100%' : nf(Math.min(99.9, r * 100), 1) + '%';      // 沒滿就不寫 100%

// ---------------------------------------------------------------- 總覽
const OV = {view: null, req: 0, day0: 0, contract: null, err: ''};
async function loadOverviewDay() {
  if (shown !== 'overview' || !OV.view || !$('#day')) return;
  if (!OV.view.zoomed) { OV.req++; OV.err = ''; go(); return; }
  const req = ++OV.req, [f, t] = OV.view.range;
  try {
    const [d1, d2] = await Promise.all([
      api(`series?key=total:power_kw&from=${f}&to=${t}`),
      api(`series?key=total:power_kw&from=${f - 86400}&to=${t - 86400}`),
    ]);
    if (req !== OV.req || shown !== 'overview' || !$('#day')) return;
    OV.err = ''; $('#error').hidden = true;
    const p1 = d1.series[0]?.points || [], p2 = (d2.series[0]?.points || []).map((p) => [p[0] + 86400, p[1]]);
    const [ts, vals] = align([p1, p2], d1.bucket);
    const nowS = Math.floor(Date.now() / 1000);
    const oldNote = Zoom.coarseNote(d1.bucket, f, t, nowS, SITE);
    OV.view.setMeta(d1.bucket, oldNote);
    clearPlots();
    const el = $('#day');
    if (ts.length) chart(el, () => { const th = Theme.chart(); return {times: ts, unit: 'kW', digits: 0, range: [f, t], zoom: OV.view, gaps: holes([p1], d1.bucket, Math.min(t, Math.floor(Date.now() / 1000))), refLine: OV.contract ? {value: OV.contract, label: `契約容量 ${nf(OV.contract)} kW`} : null,
      series: [{name: '今天', values: vals[0], color: th.c1, fill: th.areaFill}, {name: '昨天', values: vals[1], color: th.prev}]}; });
    else el.innerHTML = '<p class="empty">這段時間沒有資料</p>';
  } catch (e) {
    if (req === OV.req && shown === 'overview') {
      OV.err = '畫面無法更新：' + (e instanceof TypeError ? '連不到收集主機' : e.message);
      $('#error').textContent = OV.err; $('#error').hidden = false;
    }
  }
}
async function overview(alive, first) {
  const o = await api('overview');
  if (!alive()) return;
  OV.day0 = o.day0; OV.contract = o.contract_kw;
  if (first || !OV.view || !$('#ov-top')) {
    OV.view?.close();
    OV.err = '';
    OV.view = new Zoom.View({
      span: 86400, base: () => [OV.day0, OV.day0 + 86400], minSpan: 300, maxSpan: 86400,
      minTime: () => OV.day0, maxTime: () => OV.day0 + 86400, bucket: 900,
      onChange: () => loadOverviewDay(),
    });
    pageClean.push(() => { OV.req++; OV.err = ''; OV.view?.close(); OV.view = null; });
    clearPlots();
    $('#view').innerHTML = `<section class="card" id="ov-bring" hidden></section><div class="stack" id="ov-top"></div>
    <section class="card" id="ov-curve"><div class="head"><h2>今天的功率變化（kW）</h2><div class="legend"><span><i class="key" style="background:var(--c1)"></i>今天</span><span><i class="key" style="background:var(--prev)"></i>昨天</span></div></div><div class="zbar" id="ov-zbar"></div><div id="day"></div><div id="ov-zinput"></div></section>
    <div class="row" id="ov-bot"></div>`;
    brCard();
    OV.view.attachBar($('#ov-zbar'), {always: true});
    OV.view.attachInput($('#ov-zinput'));
  }
  $('#subtitle').textContent = stamp(o.now) + ' 更新';
  const ratio = o.demand_ratio, cls = ratio >= 1 ? 'bad' : ratio >= .9 ? 'warn' : '';
  const diff = o.yesterday_kwh ? (o.today_kwh / o.yesterday_kwh - 1) * 100 : null;
  const tile = (n, v, u, s) => `<div class="card tile"><span class="muted">${n}</span><b>${v} <small>${u}</small></b><span class="muted">${s}</span></div>`;
  const top = Math.max(1, ...o.categories.map((c) => c.kwh)), sum = o.categories.reduce((a, c) => a + c.kwh, 0) || 1;
  const missing = o.power_need - o.power_have;
  $('#ov-top').innerHTML = `${o.alerts ? `<a class="banner" href="#alerts" style="margin:0;text-decoration:none">⛔ 有 ${o.alerts} 則告警還沒恢復，點這裡查看</a>` : ''}
  <div class="row"><section class="card hero"><span class="muted">目前總功率</span><b>${nf(o.power_kw)} <small>kW</small></b>
    ${ratio != null ? `<div class="meter ${cls}" role="img" aria-label="最高需量占契約容量 ${nf(ratio * 100)}%"><i style="width:${Math.min(100, ratio * 100)}%"></i></div>` : ''}
    <span class="muted">${o.demand_kw == null ? '今天還沒有需量資料' : `今日最高 15 分鐘需量 ${nf(o.demand_kw)} kW` + (ratio != null ? `，契約容量的 ${nf(ratio * 100)}%` : '')}</span>
    ${missing ? `<span class="warn-t">有 ${missing} 個迴路目前沒有讀值，總功率會偏低</span>` : ''}</section>
  ${tile('今日用電', kwh(o.today_kwh), 'kWh', diff == null ? '沒有昨天的資料可比' : `和昨天同時段比 ${diff >= 0 ? '+' : '−'}${nf(Math.abs(diff), 1)}%`)}
  ${tile('本月累計', kwh(o.month_kwh), 'kWh', '從 1 號到現在')}
  ${tile('本月碳排', nf(o.co2_t, 2), 'tCO₂e', `係數 ${o.carbon_factor} kg/kWh`)}
  ${tile('通訊正常', `${o.devices_ok} / ${o.devices_total}`, '台', o.devices_ok < o.devices_total ? `${o.devices_total - o.devices_ok} 台目前沒有讀值` : '全部正常')}</div>`;
  $('#ov-bot').innerHTML = `<section class="card half"><h2>今天用在哪裡</h2>${o.categories.map((c) => `<div class="bar"><div><span>${esc(c.name)}</span><span>${kwh(c.kwh)} kWh <span class="muted">${nf(c.kwh / sum * 100)}%</span></span></div><i style="width:${c.kwh / top * 100}%"></i></div>`).join('') || '<p class="empty">還沒有分路資料</p>'}</section>
  ${o.problems ? `<section class="card half"><h2>需要查看的設備</h2>${o.problems.length ? `<ul class="list">${o.problems.map((d) => `<li><span class="${STATE[d.state][1]}">${STATE[d.state][0]}</span><div>${esc(d.name)}<br><span class="muted">${esc(d.line)}，${esc(d.where)}</span></div><span class="muted">${d.last_ok ? '最後讀到 ' + stamp(d.last_ok) : '還沒讀到過'}</span></li>`).join('')}</ul>` : '<p class="empty">所有設備都有回應</p>'}</section>` : ''}`;
  if (!OV.view.zoomed) {
    OV.req++;
    OV.view.setMeta(900, '');
    clearPlots();
    const [ts, vals] = align([o.today_curve, o.yesterday_curve.map(([t, v]) => [t + 86400, v])], 900);
    if (ts.length) chart($('#day'), () => { const th = Theme.chart(); return {times: ts, unit: 'kW', digits: 0, range: [o.day0, o.day0 + 86400], zoom: OV.view, refLine: o.contract_kw ? {value: o.contract_kw, label: `契約容量 ${nf(o.contract_kw)} kW`} : null,
      series: [{name: '今天', values: vals[0], color: th.c1, fill: th.areaFill}, {name: '昨天', values: vals[1], color: th.prev}]}; });
    else $('#day').innerHTML = '<p class="empty">收集滿 15 分鐘後就會有曲線</p>';
  } else if (OV.err) {
    await loadOverviewDay();
  }
}

// ---------------------------------------------------------------- 歷史趨勢
const T = {range: '24h', iv: 0, quantity: 'power_kw', by: 'q', spot: '', equip: '', picked: null, filter: '', view: null, req: 0, err: ''};
const MAX_PER_CHART = 6, MAX_TOTAL_LINES = 12;
const trendColor = (idx) => Theme.palette('delta')[idx % 6];
const isGroup = (id) => id === 'total' || /^(cat|loc|eq)\./.test(id) || !!SITE.boards?.[id];
// 整頁位置能選的：空間和設備的每一層
const isSpot = (id) => SITE.places.includes(id) || (SITE.equips || []).includes(id);
// 「cat.空調@loc.A 棟」是位置和分類都符合的合計。拆成 [分類, 位置]，不是這種代號就回傳 null
function crossOf(id) {
  if (!id.startsWith('cat.') || SITE.categories.includes(id.slice(4))) return null;
  for (const m of id.matchAll(/@(?=(?:loc|eq)\.)/g)) { const cat = id.slice(0, m.index), at = id.slice(m.index + 1); if (SITE.categories.includes(cat.slice(4)) && isSpot(at)) return [cat, at]; }
  return null;
}
// 合計的名字：代號第一個點後面就是名稱；沒有電表的盤用盤名
const groupName = (id) => { const x = id.includes('@') && crossOf(id); return x ? `${groupName(x[1])} ${x[0].slice(4)}` : id === 'total' ? '總用電' : SITE.boards?.[id] || id.slice(id.indexOf('.') + 1).replaceAll('/', ' '); };
const label = (k) => { const i = k.lastIndexOf(':'), id = k.slice(0, i); return id === 'total' ? '總用電' : isGroup(id) ? groupName(id) + '（合計）' : ownName(k) || (SITE.circuits.find((c) => c.id === id) || {}).name || id; };
// 可以選的對象：合計、位置、虛擬點位、迴路。每一項是 [代號, 名稱, 說明, 組別]
function sources(want) {
  const has = (c) => want.some((q) => c.quantities.includes(q)), sum = want.some((q) => ['power_kw', 'energy_kwh'].includes(q)), one = want.length === 1 ? ':' + want[0] : '';
  const row = (c, g) => [c.id, one ? label(c.id + one) : c.name, [c.role === 'virtual' ? '' : one ? pointTag(c.id + one) : tagOf(c.id), c.area, c.category].filter(Boolean).join('・'), g];
  return [...(sum ? [['total', '總用電', '', ''], ...SITE.categories.map((c) => ['cat.' + c, c + '（合計）', '', '分類合計']), ...SITE.places.map((p) => [p, label(p + ':x'), '位置', '位置合計']), ...(SITE.equips || []).map((p) => [p, label(p + ':x'), '設備', '設備合計']), ...Object.keys(SITE.boards || {}).map((p) => [p, label(p + ':x'), '配電盤', '配電盤合計'])] : []),
    ...SITE.circuits.filter((c) => c.role === 'virtual' && has(c)).map((c) => row(c, '虛擬點位')), ...SITE.circuits.filter((c) => c.role !== 'virtual' && has(c)).map((c) => row(c, '單一迴路'))];
}
const sourceOptions = (sel, onlyPower = false) => {
  const hasP = (id) => !onlyPower || (isGroup(id)
    ? (SITE.sums ? (SITE.sums[id] || []).some(([p]) => (SITE.circuits.find((c) => c.id === p)?.quantities || []).includes('power_kw')) : true)
    : (SITE.circuits.find((c) => c.id === id)?.quantities || []).includes('power_kw'));
  const g = new Map();
  sources(['power_kw', 'energy_kwh']).filter(([id]) => hasP(id)).forEach((x) => g.set(x[3], [...(g.get(x[3]) || []), x]));
  return [...g].map(([n, l]) => { const o = l.map(([id, name]) => `<option value="${esc(id)}" ${id === sel ? 'selected' : ''}>${esc(name)}</option>`).join(''); return n ? `<optgroup label="${n}">${o}</optgroup>` : o; }).join('');
};
const qOf = (k) => k.slice(k.lastIndexOf(':') + 1);
// 顏色跟著點位走：加減其他點位時，原本的顏色不變（同一張圖最多 6 條、全部最多 12 條）
function toggle(key) {
  const q = qOf(key), same = T.picked.filter((p) => qOf(p.key) === q), hit = T.picked.findIndex((p) => p.key === key);
  if (hit >= 0) T.picked.splice(hit, 1);
  else { if (same.length >= MAX_PER_CHART || T.picked.length >= MAX_TOTAL_LINES) return; T.picked.push({key, idx: [0, 1, 2, 3, 4, 5].find((i) => !same.some((p) => p.idx === i))}); }
}
function trendShell() {
  if (!T.picked) { T.picked = []; ['total', ...SITE.categories.slice(0, 3).map((c) => 'cat.' + c)].forEach((g) => toggle(g + ':power_kw')); }
  const used = new Set(SITE.circuits.flatMap((c) => c.quantities)), groups = {};
  Object.entries(SITE.quantities).filter(([k, v]) => used.has(k) && !v.counter).forEach(([k, v]) => (groups[v.group] ||= []).push([k, v]));
  const span = (RANGES.find((r) => r[0] === T.range) || RANGES[1])[2];
  T.view?.close();
  T.err = '';
  T.view = new Zoom.View({
    span, minSpan: 300, maxSpan: 366 * 86400,
    onChange: (_, reason) => { if (reason !== 'limit') trendFetch(); },
  });
  pageClean.push(() => { T.req++; T.err = ''; T.view?.close(); T.view = null; });
  $('#view').innerHTML = `<div class="seg" role="group" aria-label="期間">${RANGES.map(([k, n]) => `<button type="button" data-r="${k}">${n}</button>`).join('')}<label class="t-iv">多久一筆<select id="iv"></select></label></div>
  <div class="trend"><section class="card picker"><h2>選擇要看的點位</h2><div class="seg find-by" role="group" aria-label="怎麼找">${Object.entries(FIND).map(([k, n]) => `<button type="button" data-by="${k}">${n}</button>`).join('')}</div><select id="at" aria-label="空間或設備"></select><select id="q" aria-label="量測項目">${Object.entries(groups).map(([g, l]) => `<optgroup label="${esc(g)}">${l.map(([k, v]) => `<option value="${k}">${esc(v.name)}${v.unit ? '（' + esc(v.unit) + '）' : ''}</option>`).join('')}</optgroup>`).join('')}</select>
  <input type="search" id="f" placeholder="搜尋名稱、點名、樓層、分類" aria-label="搜尋"><span class="muted picker-note" id="limit"></span><div class="items"></div></section><div class="stack"><div class="zbar" id="t-zbar"></div><div id="t-zinput"></div><div class="stack" id="panels"></div><p class="muted" style="font-size:13px">在圖上左右拖曳可框選放大，按住 Shift 拖曳可左右移動，按兩下可新增事件。</p><div id="ev"></div></div></div>`;
  T.view.attachBar($('#t-zbar'), {always: true});
  T.view.attachInput($('#t-zinput'));
  ivSelect();
  $('#iv').onchange = (e) => { T.iv = +e.target.value; trendFetch(); };
  $('#q').value = T.quantity; $('#f').value = T.filter;
  $('#q').onchange = (e) => { T.quantity = e.target.value; items(); };
  $('#at').onchange = (e) => { T[T.by] = e.target.value; items(); };
  document.querySelectorAll('[data-by]').forEach((b) => b.onclick = () => { T.by = b.dataset.by; T.filter = $('#f').value = ''; items(); });
  $('#f').oninput = (e) => { T.filter = e.target.value; items(); };
  document.querySelectorAll('[data-r]').forEach((b) => b.onclick = () => {
    T.range = b.dataset.r;
    T.view.span = RANGES.find((r) => r[0] === T.range)[2];
    if (!T.view.history.clear()) trendFetch(); else T.view.notify('clear');
  });
  items();
}
function items() {
  const q = T.quantity, f = T.filter.trim().toLowerCase(), at = T.by !== 'q', used = (k) => T.picked.filter((p) => qOf(p.key) === k).length;
  document.querySelectorAll('[data-by]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.by === T.by));
  $('#q').hidden = at; $('#at').hidden = !at;
  if (at) { const l = spotList(T.by); if (!l.some((x) => x[0] === T[T.by])) T[T.by] = l[0]?.[0] || ''; $('#at').innerHTML = spotOptions(T.by, T[T.by]) || '<option value="">還沒有填設備</option>'; }
  const found = (at ? T[T.by] ? pointsAt(T.by, T[T.by], (k) => !SITE.quantities[k].counter) : [] : sources([q]).map((x) => [`${x[0]}:${q}`, x[1], x[2]])).filter((x) => !f || (x[1] + x[2] + x[0]).toLowerCase().includes(f)), list = found.slice(0, 400);
  const n = used(q), total = T.picked.length;
  $('.picker .items').innerHTML = list.map(([id, name, sub]) => { const on = T.picked.some((p) => p.key === id), full = total >= MAX_TOTAL_LINES || used(qOf(id)) >= MAX_PER_CHART; return `<label><input type="checkbox" value="${esc(id)}" ${on ? 'checked' : full ? 'disabled' : ''}><span>${esc(name)}${sub ? `<br><span class="muted">${esc(sub)}</span>` : ''}</span></label>`; }).join('') + (found.length > list.length ? `<p class="muted">還有 ${found.length - list.length} 個沒有列出，請選下一層或用搜尋縮小範圍</p>` : '') || `<p class="empty">${T.by === 'equip' && !T.equip ? '還沒有填設備，到設定精靈填寫後就能從這裡找' : '找不到符合的點位'}</p>`;
  const lim = $('#limit');
  if (at && total < MAX_TOTAL_LINES) { lim.className = 'muted picker-note'; lim.textContent = `已選 ${total} / ${MAX_TOTAL_LINES} 條，每個量測項目一張圖，一張最多 ${MAX_PER_CHART} 條`; }
  else if (n >= MAX_PER_CHART && !at) { lim.className = 'warn-t picker-note'; lim.textContent = `這張圖已選滿 ${MAX_PER_CHART} 條，取消一條才能再加`; }
  else if (total >= MAX_TOTAL_LINES) { lim.className = 'warn-t picker-note'; lim.textContent = `全部已選滿 ${MAX_TOTAL_LINES} 條（跨項目上限），取消其他項目的點位才能再加`; }
  else { lim.className = 'muted picker-note'; lim.textContent = `這張圖已選 ${n} / ${MAX_PER_CHART} 條` + (total > n ? `（全部 ${total} / ${MAX_TOTAL_LINES} 條）` : '；換量測項目可多開一張圖'); }
  document.querySelectorAll('.picker .items input').forEach((i) => i.onchange = () => { toggle(i.value); items(); trendFetch(); });
}
// 多久一筆：目前的期間放不下的不能選。人選的一直照用，自動的才會跟著放大變細
function ivSelect(auto = 0) {
  const [f, t] = T.view.range, s = $('#iv'), html = Plot.ivOptions(t - f, auto).map(([v, n, ok]) => `<option value="${v}" ${ok ? '' : 'disabled'}>${n}</option>`).join('');
  if (s.dataset.h !== html) { s.innerHTML = html; s.dataset.h = html; }
  s.value = T.iv;
}
// 歷史趨勢每條線的取值。「平均加範圍」要兩條邊線，只在儀表板提供
const T_AGG = {avg: '平均', max: '最大', min: '最小', demand: '最大 15 分鐘平均', last: '最後一筆'};
const aggFor = (p) => T_AGG[p.agg] && (p.agg !== 'demand' || qOf(p.key) === 'power_kw') ? p.agg : 'avg';
async function trendFetch({fromGo = false} = {}) {
  if (shown !== 'trend' || !T.view) return;
  const req = ++T.req;
  document.querySelectorAll('[data-r]').forEach((b) => b.setAttribute('aria-pressed', !T.view.zoomed && b.dataset.r === T.range));
  const picked = [...T.picked];
  if (!picked.length) { T.err = ''; $('#error').hidden = true; clearPlots(); $('#panels').innerHTML = '<section class="card"><p class="empty">從左邊勾選至少一個點位</p></section>'; $('#ev').innerHTML = ''; T.view.setMeta(0, ''); return; }
  const now = Math.floor(Date.now() / 1000);
  const [from, to] = T.view.zoomed ? T.view.range : [now - RANGES.find((r) => r[0] === T.range)[2], now];
  let d;
  const lines = new Map();                       // 圖上畫的線；表格的平均、最高、最低一律用平均那一份算
  try {
    const ask = (l, bucket, agg) => api(`series?from=${from}&to=${to}&bucket=${bucket}&agg=${agg}&` + l.map((p) => 'key=' + encodeURIComponent(p.key)).join('&')), kinds = [...new Set(picked.map(aggFor))].filter((k) => k !== 'avg');
    d = await ask(picked, T.iv, 'avg');
    if (kinds.includes('demand') && d.bucket < 900) d = {...await ask(picked, 900, 'avg'), want: T.iv, why: T.iv ? 'demand' : ''};       // 同一頁的線用一樣的間隔，才對得齊
    const more = await Promise.all(kinds.map((k) => ask(picked.filter((p) => aggFor(p) === k), d.bucket, k)));
    d.series.forEach((s) => lines.set(s.key, s));
    more.forEach((r) => r.series.forEach((s) => lines.set(s.key, {...s, points: s.points.map((x) => [...x])})));
  } catch (e) {
    if (req === T.req && shown === 'trend') {
      T.err = '畫面無法更新：' + (e instanceof TypeError ? '連不到收集主機' : e.message);
      $('#error').textContent = T.err + (fromGo ? '。會自動再試。' : '');
      $('#error').hidden = false;
      if (fromGo) throw e;
    }
    return;
  }
  if (req !== T.req || shown !== 'trend' || !T.view) return;
  T.err = ''; $('#error').hidden = true;
  const kind = new Set(picked.map(aggFor)).size > 1 ? '一格' : T_AGG[aggFor(picked[0])].replace('最大 15 分鐘平均', '最大');
  const bn = Zoom.fmtBucket(d.bucket, kind);
  const oldNote = T.iv ? Plot.ivWhy(d.why, T.iv, d.bucket) : Zoom.coarseNote(d.bucket, from, to, now, SITE);
  T.view.setMeta(d.bucket, oldNote, kind, T.iv ? d.bucket * 2 : 0, T.iv ? `${Plot.every(d.bucket)}一格，至少要看兩格，不能再放大。要看更細，請把間隔改短` : '');
  ivSelect(T.iv ? 0 : d.bucket);
  $('#subtitle').textContent = bn + '，移到圖上可以跨圖對照同一時間';
  const qs = [...new Set(picked.map((p) => qOf(p.key)))], ev = numbered(d.events);
  eventBox($('#ev'), ev);
  clearPlots();
  const pal = Theme.palette('delta');
  new Set([...d.series, ...lines.values()]).forEach((s) => { const k = histOf(qOf(s.key)).k; if (k !== 1) s.points = s.points.map(([t, ...v]) => [t, ...v.map((x) => x == null ? x : x * k)]); });
  const said = (ps) => { const l = [...new Set(ps.map((p) => Plot.stepNote(lines.get(p.key)?.step, d.bucket)).filter(Boolean))]; return `${Plot.every(d.bucket)}一格，取${[...new Set(ps.map((p) => T_AGG[aggFor(p)]))].join('、')}${oldNote ? `（${oldNote}）` : ''}${l.length ? '。' + l.join('；') : ''}`; };
  const pick = (p) => `<select data-agg="${esc(p.key)}" aria-label="${esc(label(p.key))} 圖上取什麼值">${Object.entries(T_AGG).filter(([k]) => k !== 'demand' || qOf(p.key) === 'power_kw').map(([k, n]) => `<option value="${k}" ${k === aggFor(p) ? 'selected' : ''}>${n}</option>`).join('')}</select>`, hadAgg = document.activeElement?.dataset?.agg;
  $('#panels').innerHTML = qs.map((q, i) => { const Q = histOf(q), ps = picked.filter((p) => qOf(p.key) === q), ss = ps.map((p) => d.series.find((s) => s.key === p.key));
    const rows = ps.map((p, j) => { const v = (ss[j]?.points || []), col = pal[p.idx % 6]; if (!v.length) return `<tr><th scope="row"><i class="key t-sw" data-idx="${p.idx}" style="background:${col}"></i> ${esc(label(p.key))}</th><td>${pick(p)}</td><td colspan="6" class="muted">這段期間沒有資料</td></tr>`;
      const hi = v.reduce((a, b) => (b[3] ?? b[1]) > (a[3] ?? a[1]) ? b : a), lo = v.reduce((a, b) => (b[2] ?? b[1]) < (a[2] ?? a[1]) ? b : a), g = Q.digits;
      return `<tr><th scope="row"><i class="key t-sw" data-idx="${p.idx}" style="background:${col}"></i> ${esc(label(p.key))}${ss[j].fixed?.length ? ` <span class="muted">已修正 ${nf(ss[j].fixed.reduce((a, x) => a + x[1], 0))} 筆</span>` : ''}${ss[j].partial ? ' <span class="warn-t">部分時間有迴路缺資料</span>' : ''}</th><td>${pick(p)}</td><td class="num">${nf(v.at(-1)[1], g)}</td><td class="num">${nf(v.reduce((a, b) => a + b[1], 0) / v.length, g)}</td><td class="num">${nf(hi[3] ?? hi[1], g)}</td><td>${md(hi[0])} ${hm(hi[0])}</td><td class="num">${nf(lo[2] ?? lo[1], g)}</td><td class="num ${ss[j].complete < .95 ? 'warn-t' : ''}">${full(ss[j].complete)}</td></tr>`; }).join('');
    return `<section class="card"><div class="head"><h2>${esc(Q.name)}${Q.unit ? '（' + esc(Q.unit) + '）' : ''}</h2>${holes(ss.map((s) => s?.points || []), d.bucket, Math.min(to, now)).length ? '<div class="legend"><span><i class="key" style="background:var(--prev);height:12px"></i>有點位缺資料</span></div>' : ''}${ss.some((s) => s?.fixed?.length) ? '<span class="muted">▲ 已修正的數值</span>' : ''}</div><div class="plot" data-i="${i}"></div><p class="muted t-how">${esc(said(ps))}</p><div class="scroll"><table><thead><tr><th scope="col">點位</th><th scope="col">圖上取</th><th scope="col" class="num">範圍內最後一筆</th><th scope="col" class="num">平均</th><th scope="col" class="num">最高</th><th scope="col">最高發生在</th><th scope="col" class="num">最低</th><th scope="col" class="num">資料完整率</th></tr></thead><tbody>${rows}</tbody></table></div></section>`; }).join('');
  onTheme(() => { const p = Theme.palette('delta'); document.querySelectorAll('.t-sw[data-idx]').forEach((el) => { el.style.background = p[+el.dataset.idx % 6]; }); });
  document.querySelectorAll('[data-agg]').forEach((s) => { s.onchange = () => { const p = T.picked.find((x) => x.key === s.dataset.agg); if (p) { p.agg = s.value; trendFetch(); } }; if (s.dataset.agg === hadAgg) s.focus({preventScroll: true}); });
  qs.forEach((q, i) => { const Q = histOf(q), ps = picked.filter((p) => qOf(p.key) === q);
    const [ts, vals] = align(ps.map((p) => lines.get(p.key)?.points || []), d.bucket), el = $(`.plot[data-i="${i}"]`);
    if (!ts.length) { el.innerHTML = '<p class="empty">這段期間沒有資料</p>'; return; }
    chart(el, () => ({times: ts, unit: Q.unit, digits: Q.digits, sync: 'trend', zoom: T.view, events: ev, onpick: addEvent, height: i ? 200 : 300, range: [from, to], gaps: holes(ps.map((p) => d.series.find((s) => s.key === p.key)?.points || []), d.bucket, Math.min(to, now)), marks: ps.flatMap((p) => (d.series.find((s) => s.key === p.key)?.fixed || []).map((x) => x[0])), series: ps.map((p, j) => ({name: label(p.key) + (aggFor(p) === 'avg' ? '' : `（${T_AGG[aggFor(p)]}）`), values: vals[j], color: trendColor(p.idx)}))})); });
}
async function trend(alive, first) {
  if (first) trendShell();
  else if (T.view && T.view.zoomed && !T.err) return;
  await trendFetch({fromGo: true});
}

// ---------------------------------------------------------------- 點位與通訊
const CM = new Set();             // 展開了哪幾台設備
async function comm(alive) {
  const [c, live] = await Promise.all([api('comm'), api('live')]);
  if (!alive()) return;
  $('#subtitle').textContent = stamp(c.now) + ' 更新';
  const focus = document.activeElement?.dataset?.cm;
  const points = (cs) => `<tr><td colspan="7" class="pt-open"><div>${cs.map((x) => `<section><div class="head"><b>${esc(x.name)} <span class="muted">${esc(tagOf(x.id))}</span></b>${renameBtn(x.id, x.name)}</div><ul class="tr-pts">${x.quantities.map((q) => pointRow(`${x.id}:${q}`, live)).join('')}</ul></section>`).join('')}</div></td></tr>`;
  const pct = (v) => nf(v * 100) + '%';
  const what = (l) => l.down ? `<span class="bad-t">${esc(l.down)}，自動重試中</span>` : l.warn ? `<span class="warn-t">估計負載偏高，${l.suggest_s ? '建議短週期改 ' + l.suggest_s + ' 秒' : '請把設備分到其他線路'}</span>` : l.skipped ? `<span class="warn-t">來不及讀，跳過 ${nf(l.skipped)} 次</span>` : '<span class="good">正常</span>';
  $('#view').innerHTML = `${allowed('setup') ? '<div class="seg"><button type="button" data-want="wg-web">直接在網頁填</button><button type="button" data-want="wi-open">匯入 Excel／CSV</button><button type="button" data-want="wi-template">下載 Excel 範本</button><button type="button" data-want="wi-now">匯出目前點位</button></div>' : ''}<section class="card"><div><h2>通訊線路</h2><p class="muted">同一條線路一次只問一台。超過 60% 就提醒，沒回應的設備改成每 5 分鐘試一次（OPC UA、REST API、資料庫每 1 分鐘）。MQTT 是設備主動送資料，不佔用輪詢時間。</p></div><div class="scroll"><table><thead><tr><th scope="col">線路</th><th scope="col">格式</th><th scope="col">位址</th><th scope="col" class="num">設備</th><th scope="col" class="num">讀完一輪</th><th scope="col">短週期／長週期</th><th scope="col">實際負載</th><th scope="col" class="num">估計負載</th><th scope="col" class="num">逾時</th><th scope="col">狀態</th></tr></thead><tbody>${c.lines.map((l) => `<tr><th scope="row">${esc(l.name)}</th><td>${PROTO[l.protocol]}</td><td>${esc(l.address)}</td><td class="num">${l.devices}</td><td class="num">${l.round_s == null ? '—' : nf(l.round_s, 1) + ' 秒'}</td><td>${l.slow_interval_s ? `${l.interval_s}／${l.slow_interval_s} 秒` : `每 ${l.interval_s} 秒存一筆`}</td><td>${l.load_actual == null ? `每分鐘收到 ${nf(l.messages_per_min)} 則` : `<div style="display:flex;align-items:center;gap:10px"><div class="meter ${l.load_actual > .6 ? 'warn' : ''}" style="width:110px"><i style="width:${l.load_actual * 100}%"></i></div>${pct(l.load_actual)}</div>`}</td><td class="num">${l.load_estimate == null ? '—' : pct(l.load_estimate)}</td><td class="num">${nf(l.timeouts)}</td><td>${what(l)}</td></tr>`).join('')}</tbody></table></div></section>
  <section class="card"><h2>設備與最近讀值</h2><div class="scroll"><table><thead><tr><th scope="col">設備</th><th scope="col">線路</th><th scope="col">設備位址</th><th scope="col">範本</th><th scope="col">狀態</th><th scope="col">最後讀到</th><th scope="col">讀值</th></tr></thead><tbody>${c.devices.map((d) => { const cs = SITE.circuits.filter((x) => x.device === d.id), s = STATE[d.state];
    return `<tr><th scope="row">${esc(d.name)}</th><td>${esc(d.line)}</td><td>${esc(d.where)}</td><td>${esc(d.template)}</td><td><span class="${s[1]}">${s[0]}</span>${d.retry_at ? `<br><span class="muted">${hm(d.retry_at)} 再試</span>` : ''}${d.unsupported ? `<br><span class="muted">${d.unsupported} 個點位讀不到</span>` : ''}</td><td>${stamp(d.last_ok)}</td><td><button type="button" class="text" data-cm="${esc(d.id)}" aria-expanded="${CM.has(d.id)}">${CM.has(d.id) ? '收起' : cs.length > 1 ? `看 ${cs.length} 個迴路` : '看點位'}</button></td></tr>${CM.has(d.id) ? points(cs) : ''}`; }).join('')}</tbody></table></div></section>`;
  wireTrend($('#view'));
  document.querySelectorAll('[data-want]').forEach((b) => { b.onclick = () => { WZ.want = b.dataset.want; location.hash = '#setup'; }; });
  document.querySelectorAll('[data-cm]').forEach((b) => { b.onclick = () => { const id = b.dataset.cm; CM.has(id) ? CM.delete(id) : CM.add(id); go(); }; if (b.dataset.cm === focus) b.focus({preventScroll: true}); });
}

// ---------------------------------------------------------------- 換頁與更新
const PAGES = {overview: ['總覽', overview, 15000], trend: ['歷史趨勢', trend, 60000], comm: ['點位與通訊', comm, 10000]};       // analysis.js 會再加入分析與匯出頁
let shown = null;
const sysTitle = () => SITE?.title || ME?.title || '能源管理系統';
function showBrand() {
  const t = sysTitle(), s = SITE?.name || '';
  const elT = $('#sys-title'), elS = $('#site-name');
  if (elT) { elT.textContent = t; elT.title = t; }
  if (elS) { elS.textContent = s; elS.title = s; elS.hidden = !s || s === t; }
}
async function go() {
  clearTimeout(timer);
  const my = ++gen, alive = () => my === gen, base = location.hash.slice(1).split('/')[0], id = allowed(base) ? base : 'overview', [title, fn, ms] = PAGES[id];
  const first = shown !== id;
  if (first) { pageClean.forEach((f) => f()); pageClean = []; clearPlots(); $('#view').innerHTML = '<p class="empty">讀取中…</p>'; $('#subtitle').textContent = ''; }
  shown = id; $('#title').textContent = title; document.title = title + '｜' + sysTitle();
  document.querySelectorAll('nav a').forEach((a) => a.hash === '#' + id ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  Menu.at(id, title, first);
  if (first && innerWidth > 900) document.querySelector('nav a[aria-current]')?.scrollIntoView({block: 'nearest'});
  const keepError = () => (shown === 'trend' && T.err) || (shown === 'overview' && OV.err);
  try { await fn(alive, first); if (alive() && !keepError()) $('#error').hidden = true; }
  catch (e) { if (alive()) { $('#error').textContent = '畫面無法更新：' + (e instanceof TypeError ? '連不到收集主機' : e.message) + '。會自動再試。'; $('#error').hidden = false; if (first) shown = null; if (!ms) timer = setTimeout(go, 15000); } }
  if (alive() && ms) timer = setTimeout(go, ms);
}
async function start() {
  try { ME = await api('me'); if (ME.login && !ME.user) return showLogin(); SITE = await api('site'); } catch { $('#error').textContent = '連不到收集主機，5 秒後再試。'; $('#error').hidden = false; setTimeout(start, 5000); return; }
  $('#error').hidden = true; showBrand(); $('#demo').hidden = !SITE.demo; brEntry();
  showWho(); addEventListener('hashchange', go); go();
}
addEventListener('DOMContentLoaded', start);
