'use strict';
// 小部件：每一種說明要什麼設定、怎麼取數據、畫成哪些區塊。畫面、放大、PNG、Excel 都由區塊產生，不必每種各寫一次。
// 開關量：現在值顯示「運轉／停止」，歷史的平均就是「運轉」占的時間，用百分比顯示
const isState = (q) => !!SITE.quantities[q]?.states?.length;
const valText = (q, v, d) => { const Q = SITE.quantities[q]; return v == null ? '—' : isState(q) ? Q.states[v >= .5 ? 1 : 0] : nf(v, d ?? Q.digits) + (Q.unit ? ' ' + Q.unit : ''); };
const histOf = (q) => { const Q = SITE.quantities[q]; return isState(q) ? {...Q, name: Q.states[1] + '時間比例', unit: '%', k: 100} : {...Q, k: 1}; };
const Widgets = (() => {
  const PALETTES = Theme.PALETTES;
  const HEX = Theme.HEX;
  const LVT = {bad: 'bad-t', warn: 'warn-t', good: 'good'};
  const SAFE_DASH = ['solid', 'dashed', 'dotted', [8, 3, 2, 3], [12, 4], [4, 2]];
  const SAFE_SYM = ['circle', 'rect', 'triangle', 'diamond', 'emptyCircle', 'roundRect'];
  const WEEK_SYM = ['circle', 'rect', 'triangle', 'diamond', 'emptyCircle', 'roundRect', 'pin'];
  const th = () => { const t = Theme.chart(); return {...t, LV: {bad: t.barBad, warn: t.barWarn, good: t.good}}; };
  const FONT = '"Noto Sans TC","PingFang TC","Microsoft JhengHei",system-ui,sans-serif';
  const NOTE = 28;                                                          // 圖下那行說明佔的高度
  const STYLES = {line: '折線', curve: '平滑曲線', step: '階梯線', area: '面積', bar: '直方', stack: '堆疊直方'};
  // 各迴路的最大值不在同一刻發生，疊起來沒有意義，所以堆疊固定取平均
  const AGGS = {avg: '平均', max: '最大', min: '最小', demand: '最大 15 分鐘平均', last: '最後一筆', band: '平均加範圍'};
  const aggOf = (p) => AGGS[p.agg] && p.style !== 'stack' && (p.agg !== 'demand' || qOf(p.key) === 'power_kw') ? p.agg : 'avg';
  const every = Plot.every;
  const PERIODS = [['today', '今天'], ['yesterday', '昨天'], ['7d', '最近 7 天'], ['30d', '最近 30 天'], ['month', '本月'], ['last_month', '上個月']];
  const SPANS = [['3h', '3 小時'], ['24h', '24 小時'], ['7d', '7 天'], ['30d', '30 天'], ['1y', '1 年']];
  const DURATION_SPANS = SPANS.slice(1);
  const SEC = {'3h': 10800, '24h': 86400, '7d': 604800, '30d': 2592000, '1y': 31536000};
  const fmtH = (h) => Number.isInteger(h) ? nf(h, 0) : nf(h, Math.abs(h * 2 - Math.round(h * 2)) < 1e-9 ? 1 : 2);
  const niceTop = (v) => { const e = 10 ** Math.floor(Math.log10(v)); return +([1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((n) => n * e >= v * (1 - 1e-9)) * e).toPrecision(6); };
  const nameOf = (l, v) => (l.find((x) => x[0] === v) || l[0])[1];

  // ---------------------------------------------------------------- 點位
  const srcOf = (key) => key.slice(0, key.lastIndexOf(':'));
  const group = isGroup;
  const Q = (key) => SITE.quantities[qOf(key)] || {name: '？', unit: '', digits: 1};
  const ELEC = ['energy_kwh', 'energy_rev_kwh'], additive = (key) => qOf(key) === 'power_kw' || ELEC.includes(qOf(key));
  const stackable = (key) => additive(key) || !!Q(key).counter;             // 可以疊起來看合計的；水量、氣量各疊各的
  const useName = (q) => (SITE.quantities[q] || {}).use || '用電量';
  // 熱圖舊設定只有 key（沒寫 point）：合計或有功率的看有效功率，只有度數的迴路看用電量；不寫在預設值裡，免得蓋掉舊的 key
  function heatPoint(o) {
    if (o && 'point' in o) return o.point || '';
    if (o?.key) {
      const c = !group(o.key) && circuitOf(o.key);
      const q = c && !c.quantities.includes('power_kw') && c.quantities.includes('energy_kwh') ? 'energy_kwh' : 'power_kw';
      return `${o.key}:${q}`;
    }
    return 'total:power_kw';
  }
  // 圖例、表格裡的位置：標題旁已經寫全名，太長的只寫最後一層，數字才不會被擠掉
  const nick = (p) => { const t = placeName(p); return t.length <= 14 ? t : shorten(p.slice(p.lastIndexOf('/') + 1).replace(/^(loc|eq)\./, ''), 14); };
  const nickOf = (src) => { const p = where(); return !p ? '' : src === p ? nick(p) : src.startsWith('cat.') && src.endsWith('@' + p) ? `${nick(p)} ${src.slice(4, -p.length - 1)}` : ''; };
  const srcName = (src) => nickOf(src) || (src === 'total' ? '總用電' : isGroup(src) ? groupName(src) : (circuitOf(src) || {name: src + '（已不存在）'}).name);
  const soleName = (p) => p.name || ownName(p.key) || srcName(srcOf(p.key));             // 不接量測項目的短名稱
  const pointName = (p, all = []) => p.name || ownName(p.key) || srcName(srcOf(p.key)) + (all.length && all.every((x) => qOf(x.key) === qOf(all[0].key)) ? '' : ' ' + Q(p.key).name);
  // ---------------------------------------------------------------- 整頁位置
  // 儀表板上方選的位置，空白是全館。由 boards.js 接上；設定視窗的預覽、放大和下載都看同一個
  let where = () => '';
  const setWhere = (fn) => { where = fn; };
  const NOWHERE = '這個位置沒有資料', GONE = '找不到這個位置，請重新選';
  const placeName = (p) => p ? groupName(p) : '全館';
  const whole = (src) => src === 'total' || src.startsWith('cat.') && SITE.categories.includes(src.slice(4));
  const optsOf = (cfg) => ({...(TYPES[cfg.type]?.opts || {}), ...(cfg.opts || {})});
  // 把設定裡每個對象的代號換一遍，不動原本的設定
  function remap(type, o, fn) {
    const n = {...o}, pt = (k) => k ? `${fn(srcOf(k))}:${qOf(k)}` : k;
    if (type === 'heat') { n.point = pt(heatPoint(o)); delete n.key; return n; }
    if ('key' in n) n.key = fn(n.key || 'total');
    for (const k of ['point', 'x', 'y']) if (n[k]) n[k] = pt(n[k]);
    if (n.points) n.points = n.points.map((p) => ({...p, key: pt(p.key)}));
    return n;
  }
  const FULL_KPI = ['demand', 'comm'];                                       // 沒有拆到各位置的，選了位置也是全館
  // 換位置時，這個小部件的內容會不會變
  function movable(cfg) {
    const o = optsOf(cfg), kind = TYPES[cfg.type]?.place;
    if (kind === 'keys') { let hit = false; remap(cfg.type, o, (src) => { hit ||= whole(src); return src; }); return hit; }
    if (kind !== 'data') return false;
    if (cfg.type === 'usage') return (o.quantity || 'energy_kwh') === 'energy_kwh' && (o.by !== 'pick' || (o.keys || []).some(whole));
    if (cfg.type === 'lamps') return !o.circuits?.length;
    if (cfg.type === 'kpi') return (o.items || []).some((k) => !FULL_KPI.includes(k));
    return true;
  }
  const placeOf = (cfg) => !cfg.opts?.own_place && movable(cfg) ? where() : '';
  // 標題旁、檔案和圖片寫的位置。整頁沒有選位置就不寫；只看特定迴路的也不寫，免得以為有跟著換
  function placeText(cfg) {
    if (!where()) return '';
    if (TYPES[cfg.type]?.place === 'all' || cfg.type === 'kpi' && !movable(cfg)) return '全館';
    return movable(cfg) ? placeName(placeOf(cfg)) : '';
  }
  const shorten = (t, n) => t.length > n ? `${t.slice(0, Math.floor(n / 2))}…${t.slice(-(Math.ceil(n / 2) - 1))}` : t;
  const extra = new Map();                                                  // 整頁位置 → 伺服器給的「分類@位置」加減方式，和在這裡有用電的分類
  const sumsOf = (src) => { const p = where(); return SITE.sums?.[src] || p && src.endsWith('@' + p) && extra.get(p)?.sums[src] || []; };
  const emptyHere = (src) => { const p = where(); return !!p && (src === p || src.endsWith('@' + p)) && !sumsOf(src).length; };
  /** 取一個小部件的資料。跟著整頁位置的，先把總用電和分類換成那個位置的 */
  async function collect(cfg, g, c) {
    const t = TYPES[cfg.type], o = optsOf(cfg), p = placeOf(cfg);
    if (!p) return t.data(o, g, c);
    if (!isSpot(p)) return noData(GONE);
    let used = null, lost = [], to = o;
    const need = async () => { if (used) return; const r = await get('overview?place=' + encodeURIComponent(p), 6e4); if (!extra.has(p) && extra.size > 50) extra.clear(); extra.set(p, r); used = r.used; };
    if (t.place === 'keys') {
      const cats = [];
      to = remap(cfg.type, o, (src) => { if (!whole(src)) return src; if (src === 'total') return p; cats.push(src); return `${src}@${p}`; });
      if (cats.length) await need();
      lost = [...new Set(cats.filter((k) => !used.includes(k)))];
      const gone = (src) => lost.some((k) => src === `${k}@${p}`);
      if (cfg.type === 'trend' || cfg.type === 'mixed') {
        const slots = cfg.type === 'mixed' ? mixSlots(o.points || []) : null, seen = new Set();          // 綜合圖的顏色照換之前的排，換位置不變色
        to.points = to.points.map((x, i) => slots ? {...x, slot: slots[i]} : x).filter((x) => { const k = `${x.key} ${x.agg || ''}`; if (gone(srcOf(x.key)) || seen.has(k)) return false; seen.add(k); return true; });
        if (!to.points.length) return noData(NOWHERE);
      } else if (!to.points && lost.length) return noData(NOWHERE);
    } else if (cfg.type === 'usage' || cfg.type === 'rank') await need();
    const back = (id) => id === p ? 'total' : id.startsWith('cat.') && id.endsWith('@' + p) ? id.slice(0, -p.length - 1) : id;
    const m = await t.data(to, g, {...c, place: p, used, colors: (ids) => c.colors(ids.map(back))});
    if (lost.length && !to.points.some((x) => lost.some((k) => srcOf(x.key) === `${k}@${p}`))) m.blocks = [...m.blocks, {type: 'text', small: true, text: `${lost.map((k) => k.slice(4)).join('、')}：${NOWHERE}`}];
    return m;
  }
  const atPlace = (c, first = '&') => c.place ? `${first}place=${encodeURIComponent(c.place)}` : '';

  // 現在的值：合計照伺服器給的加減方式算（[加這顆, [減這幾顆]]），只要缺一顆就標示不完整
  function now(live, key) {
    const src = srcOf(key), q = qOf(key);
    if (!group(src)) { const x = live[key]; return {v: x ? x.v : null, t: x && x.t, stale: !x || x.stale, miss: 0}; }
    const at = (id) => { const x = live[`${id}:${q}`]; return x && !x.stale ? x : null; }, gone = new Set(), ts = [];
    let v = null;
    if (emptyHere(src)) return {v: null, t: null, stale: false, miss: 0, none: true};
    for (const [plus, minus] of sumsOf(src)) {
      const ids = [plus, ...minus], bad = ids.filter((i) => !at(i));
      if (bad.length) { bad.forEach((i) => gone.add(i)); continue; }
      v = minus.reduce((a, i) => a - at(i).v, (v || 0) + at(plus).v);
      ts.push(...ids.map((i) => at(i).t));
    }
    return {v, t: Math.max(0, ...ts), stale: v == null, miss: gone.size};
  }
  // 同一個來源在每張圖用同一格顏色；三相這類同迴路多量測的，再用量測項目分開
  const identity = (key) => additive(key) ? srcOf(key) : key;
  const level = (v, o) => v == null ? '' : (o.bad != null && v >= o.bad) || (o.low != null && v <= o.low) ? 'bad' : o.warn != null && v >= o.warn ? 'warn' : '';
  const lvl = (x, p) => x.stale ? 'warn' : qOf(p.key) === 'fault_state' && x.v >= .5 ? 'bad' : level(x.v, p);
  const textOf = (key, v) => valText(qOf(key), v, v == null || isState(qOf(key)) ? 0 : digits(key, v));
  const digits = (key, v) => Math.abs(v) < 10 ? Math.max(Q(key).digits, 1) : Q(key).digits;
  // 固定值經資料庫平均後可能差在小數第 15 位；最大減最小不到數值本身十億分之一就當成一樣（0.001～0.002 這類有變化的小數不受影響）
  const isFlat = (lo, hi) => hi - lo <= Math.max(Math.abs(lo), Math.abs(hi)) * 1e-9;
  // 迴歸線係數：3 位有效數字，很小或很大的數也要看得懂，不把小斜率顯示成 0
  function sig3(v) {
    if (!Number.isFinite(v) || v === 0) return '0';
    const neg = v < 0, a = Math.abs(v);
    if (a >= 1e-4 && a < 1e9) {
      const r = Number(a.toPrecision(3));
      if (r < 1e9) {
        const p = Math.floor(Math.log10(r)), dec = Math.max(0, 2 - p);
        const s = dec > 0 ? r.toFixed(dec).replace(/\.?0+$/, '') : r.toLocaleString('en-US', {maximumFractionDigits: 0});
        return (neg ? '−' : '') + s;
      }
    }
    const [m, e] = a.toExponential(2).split('e');
    const exp = String(parseInt(e, 10)).replace('-', '−').replace(/[0-9]/g, (d) => '⁰¹²³⁴⁵⁶⁷⁸⁹'[+d]).replace('−', '⁻');
    return `${neg ? '−' : ''}${m.replace(/\.?0+$/, '')}×10${exp}`;
  }

  // ---------------------------------------------------------------- 圖表共用
  const ms = (t) => (t + SITE.utc_offset_h * 3600) * 1000;                 // 圖上一律是案場時區
  const axis = (t = th()) => ({axisLine: {lineStyle: {color: t.line}}, axisTick: {show: false}, axisLabel: {color: t.muted, hideOverlap: true}, splitLine: {lineStyle: {color: t.line}}, nameTextStyle: {color: t.muted}});
  const timeAxis = (o, t = th()) => { const ax = axis(t); return {type: 'time', boundaryGap: false, containShape: false, ...ax, splitLine: {show: false}, ...o, axisLabel: {...ax.axisLabel, formatter: {year: '{yyyy}', month: '{M}月', day: '{M}/{d}', hour: '{HH}:{mm}', minute: '{HH}:{mm}'}}}; };
  const chartBase = (o, t = th()) => ({useUTC: true, animation: false, backgroundColor: 'transparent', textStyle: {fontFamily: FONT, color: t.ink}, aria: {enabled: true},
    tooltip: {trigger: 'axis', confine: true, backgroundColor: t.field, borderColor: t.strong, textStyle: {color: t.ink, fontSize: 13}, ...o.tooltip}, ...Object.fromEntries(Object.entries(o).filter(([k]) => k !== 'tooltip'))});
  const legend = (o = {}, t = th()) => ({type: 'scroll', top: 0, icon: 'roundRect', itemWidth: 14, itemHeight: 4, textStyle: {color: t.muted}, pageTextStyle: {color: t.muted}, pageIconColor: t.muted, ...o});
  const num = (d, u = '') => (v) => v == null || v === '-' ? '—' : nf(Array.isArray(v) ? v[1] : v, d) + (u ? ' ' + u : '');
  const limitLine = (v, text, t = th()) => v == null || v === '' ? undefined : {silent: true, symbol: 'none', lineStyle: {color: t.muted, type: 'dashed', width: 1.5}, label: {formatter: text, color: t.ink, position: 'insideEndTop'}, data: [{yAxis: +v}]};
  // 事件和警戒線畫在同一條 markLine 裡
  const marks = (limit, evs, from, t = th()) => !evs.length ? limit : {silent: true, symbol: 'none', data: [...(limit ? limit.data.map((d) => ({...d, lineStyle: limit.lineStyle, label: limit.label})) : []),
    ...evs.map((e) => ({xAxis: ms(Math.max(e.from, from)), lineStyle: {color: t.ev, type: 'dashed', width: 1.5}, label: {formatter: String(e.no), position: 'end', distance: 2, color: t.evInk, backgroundColor: t.ev, padding: [2, 5], fontWeight: 700}}))]};
  const fmtT = (t, bucket) => bucket >= DAY ? toDate(t) : `${toDate(t)} ${hm(t)}`;

  // ---------------------------------------------------------------- 設定欄位
  const f = {
    points: (o) => ({k: 'points', t: 'points', n: '點位', max: 8, ...o}), point: {k: 'point', t: 'points', n: '點位', max: 1, one: true},
    key: {k: 'key', t: 'source', n: '看哪一個'}, powerKey: {k: 'key', t: 'source', n: '看哪一個', power: true}, period: {k: 'period', t: 'select', n: '期間', o: PERIODS}, range: {k: 'range', t: 'select', n: '期間', o: SPANS},
    num: (k, n, more) => ({k, t: 'number', n, ...more}), sel: (k, n, o) => ({k, t: 'select', n, o}), check: (k, n) => ({k, t: 'check', n}),
  };
  const LIMITS = [f.num('warn', '超過多少變黃'), f.num('bad', '超過多少變紅'), f.num('low', '低於多少變紅')];
  const KPI = {
    power: ['目前總功率', (o) => [nf(o.power_kw, o.power_kw < 100 ? 1 : 0), 'kW', o.power_need > o.power_have ? `有 ${o.power_need - o.power_have} 個迴路沒有讀值` : '']],
    today_kwh: ['今日用電', (o) => [kwh(o.today_kwh), 'kWh', o.yesterday_kwh ? `比昨天同時段 ${o.today_kwh >= o.yesterday_kwh ? '+' : '−'}${nf(Math.abs(o.today_kwh / o.yesterday_kwh - 1) * 100, 1)}%` : '']],
    month_kwh: ['本月用電', (o) => [kwh(o.month_kwh), 'kWh', '從 1 號到現在']],
    co2: ['本月碳排', (o) => [nf(o.co2_t, 2), 'tCO₂e', `係數 ${o.carbon_factor}`]],
    demand: ['今日最高需量', (o) => [nf(o.demand_kw), 'kW', o.demand_ratio == null ? '' : `契約容量的 ${nf(o.demand_ratio * 100)}%`, o.demand_ratio >= 1 ? 'bad' : o.demand_ratio >= .9 ? 'warn' : '']],
    comm: ['通訊正常', (o) => [`${o.devices_ok} / ${o.devices_total}`, '台', o.devices_ok < o.devices_total ? `${o.devices_total - o.devices_ok} 台沒有讀值` : '全部正常', o.devices_ok < o.devices_total ? 'warn' : '']],
  };
  const noData = (t = '這段期間沒有資料') => ({blocks: [{type: 'text', text: t, center: true}]});
  const offSec = () => SITE.utc_offset_h * 3600;
  const todayEndOf = (now = nowS()) => Math.floor((now + offSec()) / DAY) * DAY - offSec() + DAY;
  // 正在看哪段時間，統一由 windowOf 決定：圖、標題、表格、檔名、圖片和自動更新全部共用
  function fmtMonths(f, t, now = nowS(), off = offSec()) {
    const a = local(f), b = local(Math.max(f, t - 1)), y = local(now).getUTCFullYear();
    const far = a.getUTCFullYear() !== y || b.getUTCFullYear() !== y;
    const one = (d) => far ? `${d.getUTCFullYear()}/${d.getUTCMonth() + 1}月` : `${d.getUTCMonth() + 1}月`;
    return one(a) === one(b) ? one(a) : `${one(a)}–${one(b)}`;
  }
  function windowOf(cfg, page = null, flip = null, range = null, now = nowS(), actual = null) {
    const off = offSec(), o = {...(TYPES[cfg.type]?.opts || {}), ...(cfg.opts || {})};
    if (range) {
      const f = Math.round(range[0]), t = Math.round(range[1]), daily = !LINES.has(cfg.type);
      const label = Zoom.fmtRange(f, t, daily, off, now), fp = !!(page && follows(cfg)), fl = !fp && !!flip;
      return {kind: 'zoom', fromPage: fp, flipped: fl, fixed: true, daily, from: f, to: t, end: t, span: '', label, file: Zoom.fmtFileSpan(f, t, off), png: label};
    }
    if (cfg.type === 'week') {
      const todayEnd = todayEndOf(now);
      if (page && follows(cfg)) {
        const end = Math.min(page.end, todayEnd), from = end - 7 * DAY, lbl = Zoom.fmtDays(from, end, now, off);
        return {kind: 'page', fromPage: true, flipped: false, fixed: end <= now, daily: true, from, to: Math.min(end, now), end, span: page.span, custom: !!page.custom, label: lbl, file: pageFile({from, to: end}), png: lbl};
      }
      if (flip?.span) {
        const r = Zoom.pageRange(flip.span, now, off);
        if (r) {
          const end = Math.min(r.end, todayEnd), from = end - 7 * DAY, lbl = Zoom.fmtDays(from, end, now, off);
          return {kind: 'flip', fromPage: false, flipped: true, fixed: end <= now, daily: true, from, to: Math.min(end, now), end, span: flip.span, custom: true, label: lbl, file: pageFile({from, to: end}), png: lbl};
        }
      }
      const from = todayEnd - 7 * DAY, lbl = Zoom.fmtDays(from, todayEnd, now, off);
      return {kind: 'own', fromPage: false, flipped: false, fixed: false, daily: true, from, to: now, end: todayEnd, span: '', custom: false, label: spanText(cfg), file: pageFile({from, to: todayEnd}), png: lbl};
    }
    if (page && follows(cfg)) {
      return {kind: 'page', fromPage: true, flipped: false, fixed: !!page.fixed, daily: true, from: page.from, to: page.to, end: page.end, span: page.span, custom: !!page.custom, label: page.label, file: pageFile(page), png: page.name + (page.custom ? '' : `（${page.label}）`)};
    }
    if (flip) {
      if (flip.span) {
        const r = Zoom.pageRange(flip.span, now, off);
        if (r) return {kind: 'flip', fromPage: false, flipped: true, fixed: r.end <= now, daily: true, from: r.from, to: r.to, end: r.end, span: flip.span, custom: !!r.custom, label: r.label, file: pageFile(r), png: r.name + (r.custom ? '' : `（${r.label}）`)};
      }
      if (Array.isArray(flip.range) && flip.range.length === 2) {
        const [a, b] = actual || flip.range;
        if (cfg.type === 'usage') {
          const bk = o.bucket || 'day', daily = bk !== 'hour';
          const lbl = bk === 'month' ? fmtMonths(a, b, now, off) : bk === 'hour' ? Zoom.fmtRange(a, b, false, off, now) : Zoom.fmtDays(a, b, now, off);
          const file = daily ? pageFile({from: a, to: b}) : Zoom.fmtFileSpan(a, b, off);
          return {kind: 'flip', fromPage: false, flipped: true, fixed: b <= now, daily, from: a, to: Math.min(b, now), end: b, span: '', custom: true, label: lbl, file, png: lbl};
        }
        const lbl = Zoom.fmtRange(a, b, false, off, now);
        return {kind: 'flip', fromPage: false, flipped: true, fixed: true, daily: false, from: a, to: b, end: b, span: '', custom: true, label: lbl, file: Zoom.fmtFileSpan(a, b, off), png: lbl};
      }
    }
    return {kind: 'own', fromPage: false, flipped: false, fixed: false, daily: !LINES.has(cfg.type), from: null, to: null, end: null, span: '', custom: false, label: spanText(cfg), file: toDate(now).replace(/-/g, ''), png: `${toDate(now)} ${hm(now)}`};
  }
  function flipInfo(cfg, page = null, flip = null, now = nowS()) {
    const t = TYPES[cfg.type];
    if (!t?.page || (page && follows(cfg))) return {show: false, canPrev: false, canNext: false, why: '', flipped: false, backText: ''};
    const o = {...(t.opts || {}), ...(cfg.opts || {})}, off = offSec();
    if (cfg.type === 'usage') {
      const n = Math.min(60, Math.max(2, +o.n || 14));
      if ((o.bucket || 'day') === 'month' && n > 12) return {show: true, canPrev: false, canNext: false, why: '超過 12 個月不能翻頁', flipped: false, backText: ''};
      return {show: true, canPrev: true, canNext: !!flip, why: '', flipped: !!flip, backText: '回到現在'};
    }
    if (cfg.type === 'heat' && o.days === 'custom') {
      if (Zoom.checkDays(o.from, o.to, now, off)) return {show: true, canPrev: false, canNext: false, why: '', flipped: false, backText: ''};
      const base = `${o.from}~${o.to}`, cur = flip?.span || base;
      return {show: true, canPrev: true, canNext: Zoom.canFlipNext(cur, now, off), why: '', flipped: !!flip && cur !== base, backText: '回到原本的日期'};
    }
    if (['pie', 'rank', 'flow'].includes(cfg.type)) {
      const base = o.period || 'today', cur = flip?.span || base;
      return {show: true, canPrev: true, canNext: Zoom.canFlipNext(cur, now, off), why: '', flipped: !!flip && cur !== base, backText: '回到現在'};
    }
    return {show: true, canPrev: true, canNext: !!flip, why: '', flipped: !!flip, backText: '回到現在'};
  }
  function stepFlip(cfg, flip, dir, now = nowS()) {
    const t = TYPES[cfg.type];
    if (!t?.page || (dir !== -1 && dir !== 1)) return flip || null;
    const o = {...(t.opts || {}), ...(cfg.opts || {})}, off = offSec();
    if (cfg.type === 'usage') {
      const r = Zoom.flipUsage(flip?.range || null, o.bucket || 'day', o.n || 14, dir, now, off);
      return r?.disabled ? (flip || null) : r ? {range: r} : null;
    }
    if (cfg.type === 'heat') {
      if (o.days === 'custom') {
        if (Zoom.checkDays(o.from, o.to, now, off)) return flip || null;
        const base = `${o.from}~${o.to}`, hint = flip?.hint || Zoom.spanHint(base, now, off);
        const s = Zoom.flipSpan(flip?.span || base, dir, now, off, hint, base);
        return !s || s === base ? null : {span: s, hint};
      }
      const s = Zoom.flipDays(flip?.span || null, o.days || 14, dir, now, off);
      return s ? {span: s} : null;
    }
    if (cfg.type === 'week') {
      const s = Zoom.flipDays(flip?.span || null, 7, dir, now, off);
      return s ? {span: s} : null;
    }
    if (['pie', 'rank', 'flow'].includes(cfg.type)) {
      const base = o.period || 'today', hint = flip?.hint || Zoom.spanHint(base, now, off);
      const s = Zoom.flipSpan(flip?.span || base, dir, now, off, hint, base);
      return !s || s === base ? null : {span: s, hint};
    }
    const anchor = flip?.anchor ?? Math.floor(now / 60) * 60;
    const r = Zoom.flipRange(flip?.range || null, SEC[o.range] || 86400, dir, now, anchor);
    return r ? {range: r, anchor} : null;
  }
  // 有整頁時間或單張圖翻期時用統一的 windowOf，沒有才用小部件自己的預設查詢
  const winOf = (c) => c.win || (c.page ? {kind: 'page', fromPage: true, flipped: false, from: c.page.from, to: c.page.to, end: c.page.end, span: c.page.span, custom: !!c.page.custom, label: c.page.label, name: c.page.name} : {kind: 'own', fromPage: false, flipped: false});
  const periodQ = (c, own) => {
    const w = winOf(c);
    if (w.fromPage) return c.page.custom ? `from=${c.page.from}&to=${c.page.end}` : `period=${c.page.span}`;
    if (w.flipped) return w.span && !w.span.includes('~') ? `period=${w.span}` : `from=${w.from}&to=${Math.min(w.end, todayEndOf())}`;
    return own;
  };
  const periodName = (o, c) => { const w = winOf(c); return w.fromPage ? c.page.name : w.flipped ? w.label : nameOf(PERIODS, o.period); };
  const pageGap = (first, c, missing = 0) => {
    const w = winOf(c), from = w.fromPage || w.flipped ? w.from : null;
    return from == null ? '' : [first != null && first - from > 3600 ? `這段期間的資料從 ${toDate(first)} ${hm(first)} 才開始` : '', missing ? `有 ${missing} 個迴路沒有資料` : ''].filter(Boolean).join('；');
  };
  const gapBlock = (r, c) => { const t = pageGap(r.first, c, r.missing); return t ? [{type: 'text', small: true, level: 'warn', text: t}] : []; };
  const spanOf = (o, c) => { const w = winOf(c); return w.fromPage || w.flipped ? [w.from, w.to] : [nowS() - SEC[o.range], nowS()]; };
  const share = async (o, g, c) => { const r = await g('share?' + periodQ(c, `period=${o.period}`) + atPlace(c)); return {...r, rows: r.rows.filter((x) => x.kwh > 0)}; };
  // 期間內的每一格，沒有資料的也要留位置
  function slots(from, to, bucket) {
    const out = [], off = SITE.utc_offset_h * 3600, s = bucket === 'hour' ? 3600 : DAY;
    if (bucket !== 'month') { for (let t = Math.floor((from + off) / s) * s - off; t < to; t += s) out.push(t); return out; }
    const d = local(from);
    for (let k = 0; ; k++) { const t = Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + k, 1) / 1000 - off; if (t >= to) return out; out.push(t); }
  }
  const rowTable = (head, rows, more) => ({type: 'table', head, rows, ...more});

  const ZOOMABLE = new Set(['trend', 'mixed', 'saving', 'forecast']), LINES = new Set(['trend', 'mixed']);        // LINES：可以放大到幾分鐘的
  const TABULAR = new Set(['trend', 'mixed', 'usage', 'pie', 'rank', 'heat', 'week', 'flow', 'scatter', 'hist', 'duration', 'cost', 'contract', 'forecast', 'chiller', 'saving']);
  const TIME_DESC = new Set(['trend', 'mixed', 'usage', 'heat', 'scatter', 'cost', 'contract', 'chiller', 'saving']);
  const MONEY_COL = new Set(['基本電費', '流動電費', '功率因數調整', '超約附加費']);
  const defaultTable = (cfg) => (cfg.type === 'trend' || cfg.type === 'mixed') && cfg.opts?.view === 'table';
  // 共用表格轉換（T1、T2）：數字靠右加千分位、同欄同小數位數、缺值「—」、依類型決定新到舊或原序、限制列數並提示
  function colDecimals(head, rows, col, fixed) {
    if (fixed != null) return fixed;
    const h = String(head || '');
    if (/（元）|元$/.test(h) || MONEY_COL.has(h)) return 0;
    let maxAbs = 0, allInt = true;
    for (const r of rows) {
      const v = r[col];
      if (typeof v !== 'number' || !Number.isFinite(v)) continue;
      if (!Number.isInteger(v)) allInt = false;
      const a = Math.abs(v);
      if (a > maxAbs) maxAbs = a;
    }
    if (allInt) return 0;
    if (maxAbs >= 1000) return 1;
    if (maxAbs >= 1) return 2;
    return 4;
  }
  function formatTableBlock(cfg, table, opts = {}) {
    const {big = false, colDigits = null, forPng = false} = opts;
    const head = table.head || [], raw = table.rows || [], total = raw.length;
    const desc = TIME_DESC.has(cfg.type);
    const ordered = desc ? [...raw].reverse() : raw;
    const limit = big ? 2000 : 200;
    const shown = ordered.slice(0, limit);
    const right = [], digs = head.map((h, j) => {
      const hasNum = raw.some((r) => typeof r[j] === 'number' && Number.isFinite(r[j]));
      if (!hasNum) return null;
      right.push(j);
      return colDecimals(h, raw, j, colDigits ? colDigits[j] : null);
    });
    const rows = shown.map((r) => r.map((v, j) => {
      if (v == null || (typeof v === 'number' && !Number.isFinite(v))) return '—';
      if (digs[j] != null && typeof v === 'number') return nf(v, digs[j]);
      return v;
    }));
    const tbl = rowTable(head, rows, {right, stickyFirst: true, totalRows: total});
    const note = !forPng && total > limit
      ? {type: 'text', small: true, trunc: true, text: `只列${desc ? '最新' : '前'} ${nf(limit)} 列，共 ${nf(total)} 列。完整內容請下載 Excel`}
      : null;
    return note ? [note, tbl] : [tbl];
  }
  function toTableBlocks(cfg, m, opts = {}) {
    if (!m?.table?.rows?.length) return m?.blocks || [];
    const tblBlocks = formatTableBlock(cfg, m.table, {big: !!opts.big, colDigits: m.meta?.colDigits || null, forPng: !!opts.forPng});
    let put = false, fullPut = false;
    const out = [], fullTexts = m.meta?.allTexts;
    for (const b of m.blocks) {
      if (b.type === 'chart' || b.type === 'bars' || b.type === 'table') {
        if (!put) { out.push(...tblBlocks); put = true; }
      } else if (b.type === 'text') {
        if (fullTexts) { if (!fullPut) { out.push(...fullTexts); fullPut = true; } continue; }
        if (opts.forPng && b.trunc) continue;
        out.push(b.tableText != null ? {...b, text: b.tableText} : b);
      } else out.push(b);
    }
    if (!put) out.push(...tblBlocks);
    return out;
  }
  // 趨勢圖：不同單位預設上下分格、共用時間軸；也可以改成左右雙軸
  // mix：綜合圖。查詢、缺口、表格和說明都一樣，只有名稱、顏色和怎麼畫不同
  async function trend(o, g, c, mix = false) {
    const pts = o.points || [], span = SEC[o.range] || 86400, now = nowS(), en = pts.filter((p) => Q(p.key).counter), rest = pts.filter((p) => !Q(p.key).counter);
    if (!pts.length) return noData(mix ? '還沒有選儀表，從設定的「加入儀表」開始' : '還沒有選點位');
    const w = winOf(c), hasWin = w.fromPage || w.flipped;
    let [from, to] = c.range ? [Math.round(c.range[0]), Math.round(c.range[1])] : hasWin ? [w.from, w.to] : [now - span, now];
    const zspan = Math.max(300, to - from);
    let bucket = +o.bucket || 0;
    const pickEb = mix ? +o.ebucket || 0 : bucket;
    let eb = Plot.usageCell(pickEb, zspan);
    const out = [], uses = [...new Set(en.map((p) => qOf(p.key)))], useWord = uses.every((q) => ELEC.includes(q)) ? '用電量' : uses.length === 1 ? useName(uses[0]) : '用量';
    let enFrom = from, enTo = to, enNote = '';
    if (en.length) {
      const wantEb = eb, lookback = hasWin ? zspan : Math.max(0, now - from); // 整頁時間或翻頁直接給起訖，不必從現在往回數
      // /api/usage 從現在往回數最多 400 格：15 分鐘約 4 天內、1 小時約 16 天內，更早的自動改用較粗的格子
      if (eb < 3600 && Math.ceil(lookback / 900) + 2 > 400) eb = 3600;
      if (eb < DAY && Math.ceil(lookback / 3600) + 2 > 400) eb = DAY;
      if (eb > wantEb) enNote = hasWin ? `期間較長，${useWord}改以${eb >= DAY ? '每天' : '每小時'}一格顯示` : `超過 ${wantEb < 3600 ? '4' : '16'} 天前的${useWord}改以${eb >= DAY ? '每天' : '每小時'}一格顯示`;
      const snapped = Zoom.clampRange(from, to, {now, snap: eb, minSpan: eb, maxSpan: 366 * DAY, maxTime: now});
      [enFrom, enTo] = snapped;
      if (!hasWin && Math.ceil(Math.max(0, now - enFrom) / eb) + 1 > 400) enNote = `超過 400 天前的${useWord}不在此範圍內`;
      if (!enNote && pickEb && pickEb < 900) enNote = `${useWord}最細是每 15 分鐘一格`;
      if (!rest.length) { from = enFrom; to = enTo; }
    }
    const kinds = [...new Set(rest.map(aggOf))];                              // 取值方式不同的點位分開問
    const capTo = Math.min(enTo, todayEndOf(now));
    const [a, b] = await Promise.all([
      Promise.all(kinds.map((k) => g(`series?from=${from}&to=${to}&bucket=${bucket}&agg=${k}&` + rest.filter((p) => aggOf(p) === k).map((p) => 'key=' + encodeURIComponent(p.key)).join('&')))),
      Promise.all(uses.map((q) => { const l = en.filter((p) => qOf(p.key) === q); return g(`usage?bucket=${eb >= DAY ? 'day' : eb >= 3600 ? 'hour' : '15min'}&${hasWin ? `from=${enFrom}&to=${capTo}` : `n=${Math.min(400, Math.max(1, Math.ceil((now - enFrom) / eb) + 1))}`}&quantity=${q}&` + l.map((p) => 'key=' + encodeURIComponent(srcOf(p.key))).join('&')); })),
    ]);
    const colors = mix ? mixColors(pts, c.eight()) : c.colors(pts.map((p) => identity(p.key)));
    pts.forEach((p, i) => {
      const q = qOf(p.key), counter = Q(p.key).counter, agg = counter ? '' : aggOf(p), res = counter ? b[uses.indexOf(q)] : a[kinds.indexOf(agg)], src = res.series.find((s) => s.key === (counter ? srcOf(p.key) : p.key));
      const bk = counter ? eb : res.bucket;
      let style = STYLES[p.style] ? p.style : mix ? mixStyle(p.key) : counter ? 'bar' : 'line';
      if (style === 'stack' && (mix || !stackable(p.key))) style = 'bar';
      const H = histOf(q), up = (v) => v == null ? v : v * H.k;               // 開關量的平均換成百分比
      let data = src ? src.points.map((x) => [x[0], up(x[1]), up(x[2]), up(x[3])]) : [];
      if (counter) data = data.filter((x) => x[0] >= enFrom && x[0] < enTo);
      if (!/bar|stack/.test(style)) data = data.flatMap((x, j) => j && x[0] - data[j - 1][0] > bk * 2.5 ? [[data[j - 1][0] + bk, null], x] : [x]);        // 中間沒資料要斷開
      const why = counter || res.why == null ? '' : Plot.ivWhy(res.why, bucket, bk), step = src && src.step && ['max', 'min', 'last', 'band'].includes(agg) ? Plot.stepNote(src.step, bk) : '';
      out.push({p, style, why, step, data, bucket: bk, agg, unit: H.unit || '', digits: H.digits, name: (p.name || !isState(q) && (!counter || ELEC.includes(q)) ? pointName(p, pts) : `${srcName(srcOf(p.key))} ${counter ? useName(q) : H.name}`) + (['max', 'min', 'last', 'demand'].includes(agg) ? `（${AGGS[agg]}）` : ''), fixed: src && src.fixed ? src.fixed.reduce((n, x) => n + x[1], 0) : 0, full: src ? src.complete : null, color: HEX.test(p.color) ? p.color : colors[i]});
    });
    if (mix) {
      const U = mixUnits(pts);
      out.forEach((s, i) => { const u = s.u = U[i]; if (!u.id) return; s.data = s.data.map(([t, ...v]) => [t, ...v.map((x) => Plot.toUnit(x, u))]); s.unit = u.name; s.digits = Plot.unitDigits(s.digits, u); });
      mixNames(out);
    }
    const minBk = Math.min(...out.map((s) => s.bucket));
    const oldNote = !o.bucket && rest.length && !rest.some((p) => aggOf(p) === 'demand') ? Zoom.coarseNote(minBk, from, to, now, SITE) : '';
    const notes = [oldNote, ...new Set(out.map((s) => s.why)), enNote, ...new Set(out.map((s) => s.step))].filter(Boolean).join('；');
    // 人選了間隔，放大時至少要看得到兩格；自動的用量最細是 15 分鐘
    const cellR = bucket && rest.length ? Math.max(...out.filter((s) => s.agg).map((s) => s.bucket)) : 0, cellE = en.length ? pickEb ? eb : 900 : 0, cell = Math.max(cellR, cellE);
    const hint = !cell ? '' : cell === cellR || pickEb ? `${every(cell)}一格，至少要看兩格，不能再放大。要看更細，請把間隔改短` : `${useWord}最細是每 15 分鐘一格，至少要看兩格，不能再放大`;
    const kinds2 = [...new Set(out.filter((s) => s.agg).map((s) => s.agg))];
    const autoBk = rest.length && !bucket ? Math.min(...out.filter((s) => s.agg).map((s) => s.bucket)) : 0;
    const meta = {bucket: minBk, note: notes, kind: en.length ? rest.length ? '一格' : useWord : kinds2.length === 1 ? {band: '平均', demand: '最大'}[kinds2[0]] || AGGS[kinds2[0]] : '一格', snap: en.length && !rest.length ? eb : 0, cells: cell * 2, hint, auto: autoBk, actual: !rest.length && en.length ? [from, to] : null};
    if (!out.some((s) => s.data.length)) return {...noData(), meta};
    const T = new Set(out.flatMap((s) => s.data.filter((x) => x[1] != null).map((x) => x[0]))), cols = out.flatMap((s) => { const m = new Map(s.data.map((x) => [x[0], x])), u = s.unit ? `（${s.unit}）` : '', z = s.u ? Plot.zeros(s.u) : 0; return [[s.name + u, m, 1, z], ...(s.agg === 'band' ? [[s.name + ' 最小' + u, m, 2, z], [s.name + ' 最大' + u, m, 3, z]] : [])]; });
    const table = {head: ['時間', ...cols.map((x) => x[0])], rows: [...T].sort((x, y) => x - y).map((t) => [fmtT(t, minBk), ...cols.map(([, m, i, z]) => { const x = m.get(t); return !x || x[i] == null ? null : +x[i].toFixed(3 + z); })])};
    // 圖下說明每一格怎麼取值，有修正過或缺資料也要寫出來
    const by = {}; out.forEach((s) => (by[s.agg === '' ? `${every(s.bucket)}的${useWord}` : `${every(s.bucket)}一格，取`] ||= new Set()).add(AGGS[s.agg] || ''));
    const how = Object.entries(by).map(([k, v]) => k + [...v].join('、')), fixed = out.reduce((n, s) => n + s.fixed, 0), bad = out.filter((s) => s.full != null && s.full < .95);
    const note = {type: 'text', small: true, level: bad.length ? 'warn' : '', text: how.join('；') + (notes ? `（${notes}）` : '') + (fixed ? `。含已修正的數值 ${nf(fixed)} 筆` : '') + (bad.length ? `。資料不完整：${bad.slice(0, 3).map((s) => `${s.name} ${full(s.full)}`).join('、')}` : '')};
    const late = c.range ? '' : pageGap(Math.min(...T), c);
    if (late) note.text += `。${late}`;
    const evs = o.events === 'off' ? [] : numbered([...new Map(a.flatMap((r) => r.events || []).map((e) => [`${e.id}${e.from}${e.key}`, e])).values()]);
    if (evs.length) note.text += `。事件：${evs.slice(-3).map((e) => `[${e.no}] ${md(e.from)} ${e.title}`).join('、')}${evs.length > 3 ? ` 等 ${evs.length} 件` : ''}`;
    const colDigits = [null, ...cols.map((x) => 2 + x[3])];
    const wantTable = c.asTable != null ? !!c.asTable : o.view === 'table';
    if (wantTable) {
      const tb = formatTableBlock({type: mix ? 'mixed' : 'trend'}, table, {big: c.big, colDigits, forPng: !!c.forPng});
      return {blocks: c.asTable != null ? [...tb, note] : [note, ...tb], table, meta: {...meta, colDigits, noChart: true}};
    }
    if (mix) {
      const m = mixChart(o, c, out, evs, from, to);
      const baseText = note.text;
      if (m.tight.length) { note.tableText = baseText; note.text += `。${m.tight.length < out.filter((s) => drawAs(s.style) !== 'bar').length ? m.tight.join('、') + '的' : ''}資料點太密，沒有畫出來，放大時間或選較粗的間隔就會出現`; }
      if (m.warns.length) { note.level = 'warn'; const w = '。' + m.warns.map((x) => x.text).join('；'); note.text += w; if (note.tableText != null) note.tableText += w; }
      return {blocks: [{type: 'chart', option: m.option}, note], table, meta: {...meta, colDigits, warns: m.warns, axes: m.axes}};
    }
    const units = [...new Set(out.map((s) => s.unit))], dual = o.axes === 'dual' && units.length === 2, n = dual ? 1 : units.length;
    const showLeg = out.length > 1 && (c.big || c.h >= 185);
    const padL = c.w < 280 ? 44 : 58, padR = dual ? padL : 18;
    const top = showLeg ? 48 : 26, bottom = c.big ? 64 : 28, H = Math.max(80, c.h - NOTE - top - bottom), gap = 26, gh = (H - gap * (n - 1)) / n;
    const grid = n === 1 ? [{left: padL, right: padR, top, bottom}] : [...Array(n).keys()].map((i) => ({left: padL, right: padR, top: top + i * (gh + gap), height: gh}));
    const t = th(), ax = axis(t), pw = Math.max(40, c.w - padL - padR);
    const opt = chartBase({
      legend: showLeg ? legend({}, t) : undefined, grid, axisPointer: {link: [{xAxisIndex: 'all'}]},
      xAxis: grid.map((_, i) => timeAxis({gridIndex: i, min: ms(from), max: ms(to), axisLabel: undefined, show: true}, t)),
      yAxis: units.map((u, i) => ({type: 'value', gridIndex: dual ? 0 : i, name: u, nameGap: 8, position: dual && i ? 'right' : 'left', scale: !out.some((s) => s.unit === u && /bar|stack|area/.test(s.style)), ...ax, splitLine: {show: !(dual && i), lineStyle: {color: t.line}}})),
      tooltip: {axisPointer: {type: 'line', lineStyle: {color: t.muted}}}, dataZoom: c.big ? [{type: 'slider', xAxisIndex: grid.map((_, i) => i), bottom: 8, height: 24, borderColor: t.line, textStyle: {color: t.muted}, filterMode: 'none'}] : undefined,
      series: out.flatMap((s, idx) => {
        const u = units.indexOf(s.unit), bar = /bar|stack/.test(s.style), first = out.find((x) => x.unit === s.unit) === s;
        const band = s.agg === 'band' && !bar ? [2, 3].map((k) => ({name: s.name, type: 'line', silent: true, symbol: 'none', xAxisIndex: dual ? 0 : u, yAxisIndex: u, stack: 'band' + s.p.key, stackStrategy: 'all', step: s.style === 'step' ? 'end' : undefined, smooth: s.style === 'curve', color: s.color, lineStyle: {opacity: 0}, areaStyle: k === 3 ? {opacity: .22} : undefined, tooltip: {show: false}, data: s.data.map((x) => [ms(x[0]), x[2] == null || x[3] == null ? null : k === 2 ? x[2] : x[3] - x[2]])})) : [];
        const safeLine = c.safe && !bar, stackBorder = s.style === 'stack' && pw / Math.max(1, (to - from) / s.bucket) >= 10 ? 1 : 0;
        return [...band, {name: s.name, type: bar ? 'bar' : 'line', xAxisIndex: dual ? 0 : u, yAxisIndex: u, stack: s.style === 'stack' ? 's' + u + (additive(s.p.key) ? '' : qOf(s.p.key)) : undefined, step: s.style === 'step' ? 'end' : undefined, smooth: s.style === 'curve', showSymbol: safeLine ? s.data.length < 40 : s.data.length < 3, symbol: safeLine ? SAFE_SYM[idx % SAFE_SYM.length] : 'emptyCircle', symbolSize: 6, connectNulls: false,
          color: s.color, lineStyle: {width: 2, ...(safeLine ? {type: SAFE_DASH[idx % SAFE_DASH.length]} : {})}, areaStyle: s.style === 'area' ? {opacity: .18} : undefined, barMaxWidth: 26, itemStyle: bar ? {borderRadius: s.style === 'stack' ? 0 : [3, 3, 0, 0], borderColor: t.card, borderWidth: stackBorder} : undefined,
          data: s.data.map((x) => [ms(x[0] + (bar ? s.bucket / 2 : 0)), x[1]]), tooltip: {valueFormatter: num(s.digits || 1, s.unit)}, markLine: first ? marks(u === 0 ? limitLine(o.limit, o.limit_name || '警戒線', t) : undefined, evs, from, t) : undefined}];
      }),
    }, t);
    opt.xAxis.forEach((x, i) => { x.axisLabel = i === n - 1 ? timeAxis({}, t).axisLabel : {show: false}; });
    return {blocks: [{type: 'chart', option: opt}, note], table, meta: {...meta, colDigits}};
  }

  // ---------------------------------------------------------------- 綜合圖
  const mixStyle = (key) => Q(key).counter ? 'bar' : Q(key).group === '環境' && /^(°C|%)$/.test(Q(key).unit) ? 'area' : 'line';
  // 顏色跟著儀表走：移除中間一個，其他的不變色。總用電和分類盡量用儀表板固定的那一格
  function mixSlot(key, used) {
    const src = srcOf(key), k = src === 'total' ? 0 : src.startsWith('cat.') ? SITE.categories.indexOf(src.slice(4)) + 1 : -1;
    return k >= 0 && k < 8 && (k > 0 || src === 'total') && !used.includes(k) ? k : [0, 1, 2, 3, 4, 5, 6, 7].find((i) => !used.includes(i)) ?? 0;
  }
  function mixSlots(pts) {
    const out = pts.map((p, i) => Number.isInteger(p.slot) && p.slot >= 0 && p.slot < 8 && pts.findIndex((x) => x.slot === p.slot) === i ? p.slot : null);
    pts.forEach((p, i) => { if (out[i] == null) out[i] = mixSlot(p.key, out.filter((x) => x != null)); });
    return out;
  }
  // 換單位：只換這張圖的顯示。同一邊、同一種量一定同一個單位
  const kindOf = (key) => Q(key).dim || qOf(key);
  const mixSides = (pts) => Plot.sides(pts.map((p) => ({unit: histOf(qOf(p.key)).unit, side: p.side})));
  function mixUnits(pts) {
    const side = mixSides(pts), ids = Plot.sameUnits(pts.map((p, i) => ({side: side[i], kind: kindOf(p.key), unit: p.unit})));
    return pts.map((p, i) => isState(qOf(p.key)) ? {id: '', name: '%', k: 1, add: 0} : Plot.unitOf(Q(p.key), ids[i]));
  }
  const putUnit = (p, id) => { if (id) p.unit = id; else delete p.unit; };
  // 改第 i 個的單位。回傳：一起改了幾個、哪一邊、那一邊的手動範圍怎麼了（moved 跟著換算，auto 換算後太小改回自動，check 要人確認）
  function mixSetUnit(pts, i, id, ax = {}) {
    const side = mixSides(pts), was = mixUnits(pts)[i], kind = kindOf(pts[i].key), mine = side.map((s) => s === side[i]), same = pts.filter((p, j) => mine[j] && kindOf(p.key) === kind);
    same.forEach((p) => putUnit(p, id));
    const now = mixUnits(pts)[i], a = ax[side[i]] || {}, set = ['lo', 'hi'].filter((k) => Plot.val(a[k]) != null);
    let range = '';
    if (set.length && was.id !== now.id) {
      range = same.length === mine.filter(Boolean).length ? 'moved' : 'check';
      if (range === 'moved') {
        const next = Object.fromEntries(set.map((k) => [k, Plot.reUnit(+a[k], was, now)]));
        const zeroed = set.some((k) => next[k] === 0 && +a[k] !== 0 && (was.add === now.add || Math.abs((+a[k] * was.k + was.add - now.add) / now.k) > 1e-12));
        if (zeroed || set.length === 2 && next.lo >= next.hi) { delete a.lo; delete a.hi; range = 'auto'; }
        else set.forEach((k) => { a[k] = next[k]; });
      }
    }
    return {others: same.length - 1, side: side[i], unit: now.name, range};
  }
  // 加進來或換邊的儀表，跟著那一邊原本同一種量的單位
  function mixFollow(pts, moved) {
    const side = mixSides(pts);
    moved.forEach((i) => { const m = pts.find((p, j) => !moved.includes(j) && side[j] === side[i] && kindOf(p.key) === kindOf(pts[i].key)); if (m) putUnit(pts[i], m.unit); });
  }
  const mixColors = (pts, eight) => mixSlots(pts).map((i) => eight[i]);
  // 圖例寫單位和左右；同一個來源有兩個同單位的（三相電壓）才加量測項目
  function mixNames(out) {
    const side = mixSides(out.map((s) => s.p)), base = out.map((s) => soleName(s.p) + ' ' + s.unit);
    out.forEach((s, i) => {
      s.side = side[i];
      const own = ownName(s.p.key), dup = base.filter((x) => x === base[i]).length > 1, addQ = !s.p.name && (dup || !own && !s.unit);
      const full = soleName(s.p) + (addQ ? ' ' + histOf(qOf(s.p.key)).name : ''), agg = ['max', 'min', 'last', 'demand'].includes(s.agg) ? AGGS[s.agg] : '';
      s.name = full + (agg ? `（${agg}）` : '');
      s.legend = [full, s.unit, agg].filter(Boolean).join(' ') + (s.side === 'R' ? '（右）' : '（左）');
    });
    const tipOf = (lg) => lg.replace(/（[左右]）(?=( \d+)?$)/, ''), headOf = (nm, u) => nm + (u ? `（${u}）` : '');
    const usedL = new Set(), usedH = new Set(), usedT = new Set();
    const wantL = new Set(out.map((s) => s.legend)), wantH = new Set(out.map((s) => headOf(s.name, s.unit))), wantT = new Set(out.map((s) => tipOf(s.legend)));
    out.forEach((s) => {
      let lg = s.legend, nm = s.name, hd = headOf(nm, s.unit), tp = tipOf(lg), n = 1;
      if (usedL.has(lg) || usedH.has(hd) || usedT.has(tp)) {
        do { n++; lg = `${s.legend} ${n}`; nm = `${s.name} ${n}`; hd = headOf(nm, s.unit); tp = tipOf(lg); }
        while (usedL.has(lg) || usedH.has(hd) || usedT.has(tp) || wantL.has(lg) || wantH.has(hd) || wantT.has(tp));
        s.legend = lg; s.name = nm;
      }
      usedL.add(lg); usedH.add(hd); usedT.add(tp);
    });        // 同名的分開，圖例、表格、下載檔和提示都不能重複（不分左右軸）
  }
  // 三種圖例圖示，不只靠顏色分辨
  const ICON = {line: 'path://M0,0h14v3h-14z', area: 'rect', bar: 'path://M0,3h4v7h-4zM5,0h4v10h-4zM10,5h4v5h-4z'};
  const drawAs = (st) => st === 'bar' || st === 'area' ? st : 'line';
  function mixChart(o, c, out, evs, from, to) {
    const t = th(), ax = axis(t), set = o.ax || {}, rows = {}, axes = {}, warns = [], tight = [];
    for (const k of ['L', 'R']) {
      rows[k] = out.filter((s) => s.side === k).map((s) => ({unit: s.unit, temp: Q(s.p.key).dim ? Q(s.p.key).dim === 'temperature' : undefined, k: s.u?.k, style: drawAs(s.style), values: s.data.filter((x) => x[0] + s.bucket > from && x[0] <= to).flatMap((x) => s.agg === 'band' ? [x[1], x[2], x[3]] : [x[1]])}));
      axes[k] = Plot.axisRange(rows[k], set[k]);
      warns.push(...Plot.warnings(k, rows[k], axes[k]));
    }
    const dpOf = (a) => a.step >= 1 && Number.isInteger(a.step) && Number.isInteger(a.min) ? 0 : a.step >= .1 ? 1 : a.step >= .01 ? 2 : a.step >= .001 ? 3 : Math.min(9, Math.ceil(-Math.log10(a.step)) + 1);
    // 換成小單位時數字很長，軸要讓寬一點才不會被切掉
    const pad = (k) => { const a = axes[k], w = c.w < 280 ? 44 : 58; return !a ? 18 : out.some((s) => s.side === k && s.u?.id) ? Math.max(w, 12 + 6.8 * Math.max(...[a.min, a.max].map((v) => nf(v, dpOf(a)).length))) : w; };
    const left = pad('L'), right = pad('R'), pw = Math.max(40, c.w - left - right), leg = c.big || c.h >= 150, top = leg ? 52 : 28, bottom = c.big ? 64 : 28, plotH = c.h - NOTE - top - bottom;
    const title = (k) => set[k]?.name || axes[k].units.join('／');
    const yAxis = ['L', 'R'].map((k) => {
      const a = axes[k], r = k === 'R';
      if (!a) return {type: 'value', show: false, position: r ? 'right' : 'left', min: 0, max: 1};
      const dp = dpOf(a);
      return {type: 'value', position: r ? 'right' : 'left', name: title(k), nameGap: 10, min: a.min, max: a.max, interval: a.step, ...ax, axisLabel: {...ax.axisLabel, hideOverlap: plotH < 110, formatter: (v) => nf(Math.abs(v) < 1e-9 ? 0 : v, dp)},
        nameTextStyle: {color: t.ink, fontWeight: 600, align: r ? 'right' : 'left', padding: r ? [0, 6 - right, 0, 0] : [0, 0, 0, 6 - left]}, nameTruncate: {maxWidth: pw / 2 + 40}, splitLine: {show: !r || !axes.L, lineStyle: {color: t.line}}};
    });
    // 每條線的格子長短不同，滑鼠指到的那一刻落在哪一格就列哪一格
    const tip = (ps) => {
      const at = ps[0]?.axisValue / 1000 - SITE.utc_offset_h * 3600; if (!Number.isFinite(at)) return '';
      return `<b>${md(at)} ${hm(at)}</b>` + out.map((s) => { const x = s.data.find((d) => at >= d[0] && at < d[0] + s.bucket), v = x && x[1] != null, dg = s.digits ?? 1; return `<div><i style="display:inline-block;width:10px;height:10px;margin-right:6px;background:${s.color}"></i>${esc(s.legend.replace(/（[左右]）(?=( \d+)?$)/, ''))}　<b>${v ? esc(nf(x[1], dg)) : '缺資料'}</b>${v && s.agg === 'band' && x[2] != null ? `（${esc(nf(x[2], dg))} 到 ${esc(nf(x[3], dg))}）` : ''}</div>`; }).join('');
    };
    const option = chartBase({
      legend: leg ? legend({itemHeight: 10, data: out.map((s) => ({name: s.legend, icon: ICON[drawAs(s.style)]}))}, t) : undefined,
      grid: [{left, right, top, bottom: c.big ? 64 : 28, outerBoundsMode: 'none'}],
      xAxis: [(() => { const x = timeAxis({min: ms(from), max: ms(to)}, t); return {...x, axisLine: {...x.axisLine, onZero: false}}; })()], yAxis,
      tooltip: {axisPointer: {type: 'line', snap: false, lineStyle: {color: t.muted}}, formatter: tip},
      dataZoom: c.big ? [{type: 'slider', xAxisIndex: [0], bottom: 8, height: 24, borderColor: t.line, textStyle: {color: t.muted}, filterMode: 'none'}] : undefined,
      series: out.flatMap((s, idx) => {
        const kind = drawAs(s.style), bar = kind === 'bar', y = s.side === 'R' ? 1 : 0, z = {area: 2, bar: 3, line: 4}[kind], mid = bar || !s.agg ? s.bucket / 2 : 0, safe = c.safe && !bar;       // 面積在下、柱狀在中、線條在上；用量畫在格子正中間
        const band = s.agg === 'band' && !bar ? [2, 3].map((k) => ({name: s.legend, type: 'line', silent: true, symbol: 'none', yAxisIndex: y, z: 2, stack: 'band' + idx, stackStrategy: 'all', step: s.style === 'step' ? 'end' : undefined, smooth: s.style === 'curve', color: s.color, lineStyle: {opacity: 0}, areaStyle: k === 3 ? {opacity: .22} : undefined, data: s.data.map((x) => [ms(x[0]), x[2] == null || x[3] == null ? null : k === 2 ? x[2] : x[3] - x[2]])})) : [];
        const every = safe ? s.data.length < 40 : s.data.length < 3, dot = o.dots && !bar ? Plot.dotSize(pw * s.bucket / (to - from)) : 0, sym = safe ? SAFE_SYM[idx % SAFE_SYM.length] : 'emptyCircle';
        if (o.dots && !bar && !dot && !every) tight.push(s.name);
        const lonePts = bar || every || dot ? [] : Plot.alone(s.data);
        const lone = lonePts.length ? [{name: s.legend, type: 'scatter', silent: true, yAxisIndex: y, z: 5, color: s.color, symbol: sym, symbolSize: 7, tooltip: {show: false}, data: lonePts.map((x) => [ms(x[0] + mid), x[1]])}] : [];
        return [...band, ...lone, {name: s.legend, type: bar ? 'bar' : 'line', yAxisIndex: y, z, color: s.color, connectNulls: false, step: s.style === 'step' ? 'end' : undefined, smooth: s.style === 'curve', showSymbol: every || !!dot, symbol: sym, symbolSize: every ? 6 : dot || 6,
          lineStyle: bar ? undefined : {width: kind === 'area' ? 1.6 : 2.4, ...(safe ? {type: SAFE_DASH[idx % SAFE_DASH.length]} : {})}, areaStyle: kind === 'area' ? {opacity: .2} : undefined, barMaxWidth: 46, itemStyle: bar ? {opacity: .8, borderRadius: [2, 2, 0, 0]} : undefined,
          data: s.data.map((x) => [ms(x[0] + mid), x[1]]), markLine: idx === 0 ? marks(undefined, evs, from, t) : undefined}];
      }),
    }, t);
    return {option, warns, axes, tight};
  }

  // 三相向量圖：電壓朝外畫滿，電流用最大相當基準；角度由功因推算
  function phasor(ctx, w, h, d) {
    const t = th(), pad = Math.max(22, Math.min(36, Math.min(w, h) * 0.1)), r = Math.max(28, Math.min(w, h) / 2 - pad), x0 = w / 2, y0 = h / 2, amps = Math.max(...d.map((p) => p.i || 0), .001);
    const fs = Math.max(12, Math.min(18, Math.round(r * 0.14))), vw = Math.max(1.5, Math.min(3, r * 0.02)), iw = Math.max(3, Math.min(6, r * 0.045));
    ctx.strokeStyle = t.line; ctx.lineWidth = 1;
    [1, .5].forEach((k) => { ctx.beginPath(); ctx.arc(x0, y0, r * k, 0, 7); ctx.stroke(); });
    const arrow = (deg, len, color, width, text) => {
      const a = deg * Math.PI / 180, x = x0 + Math.cos(a) * len, y = y0 - Math.sin(a) * len, s = 5 + width;
      ctx.strokeStyle = ctx.fillStyle = color; ctx.lineWidth = width; ctx.lineCap = 'round'; ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x, y); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x - s * Math.cos(a - .4), y + s * Math.sin(a - .4)); ctx.lineTo(x - s * Math.cos(a + .4), y + s * Math.sin(a + .4)); ctx.fill();
      if (text) { ctx.fillStyle = t.ink; ctx.font = `${fs}px ${FONT}`; ctx.textAlign = 'center'; ctx.fillText(text, x0 + Math.cos(a) * (len + fs + 3), y0 - Math.sin(a) * (len + fs + 3) + fs * 0.35); }
    };
    d.forEach((p) => { arrow(p.base, r, t.prev, vw, 'V' + p.n); if (p.i > 0 && p.deg != null) arrow(p.base - p.deg, r * .82 * p.i / amps, p.color, iw, r >= 56 ? 'I' + p.n : ''); });
  }

  // ---------------------------------------------------------------- 各種小部件
  // size：預設寬高（12 欄格線）；every：幾秒更新一次；eng：只給工程人員
  // place：選了整頁位置以後怎麼辦，每一種都要寫。data 向伺服器要那個位置的；keys 把設定裡的總用電和分類換掉；all 仍看全館，標題旁會寫；none 和位置無關
  const TYPES = {
    kpi: {name: '重點數字', cat: '數值', place: 'data', size: [6, 4], every: 15, opts: {items: ['power', 'today_kwh', 'month_kwh', 'demand']}, fields: [{k: 'items', t: 'multi', n: '要看哪些', o: Object.entries(KPI).map(([k, v]) => [k, v[0]])}],
      async data(o, g, c) {
        const r = await g('overview' + atPlace(c, '?')), it = (o.items || []).filter((k) => KPI[k]).map((k) => { const [v, u, s, l] = KPI[k][1](r); return {label: KPI[k][0] + (c.place && FULL_KPI.includes(k) ? '（全館）' : ''), value: v, unit: u, sub: s, level: l}; });
        return {blocks: [{type: 'cards', items: it}], table: {head: ['項目', '數值', '單位', '說明'], rows: it.map((x) => [x.label, x.value, x.unit, x.sub])}};
      }},
    number: {name: '即時數字', cat: '數值', place: 'keys', size: [3, 3], every: 5, opts: {points: []}, fields: [f.points({max: 12, limits: true})],
      async data(o, g) {
        const L = await g('live'), it = (o.points || []).map((p) => { const x = now(L, p.key), u = Q(p.key); return {label: pointName(p, o.points), value: x.v == null ? '—' : isState(qOf(p.key)) ? textOf(p.key, x.v) : nf(x.v, digits(p.key, x.v)), unit: u.unit, sub: x.none ? NOWHERE : x.stale ? '太久沒更新' : x.miss ? `缺 ${x.miss} 個迴路` : '', level: lvl(x, p), raw: x.v, color: HEX.test(p.color) ? p.color : ''}; });
        return it.length ? {blocks: [{type: 'cards', items: it}], table: {head: ['點位', '數值', '單位', '備註'], rows: it.map((x) => [x.label, x.raw, x.unit, x.sub])}} : noData('還沒有選點位');
      }},
    gauge: {name: '儀表指針', cat: '數值', place: 'keys', size: [3, 4], every: 5, opts: {point: 'total:power_kw'}, fields: [f.point, f.num('min', '最小刻度'), f.num('max', '最大刻度（空白自動）'), ...LIMITS.slice(0, 2)],
      async data(o, g, c) {
        if (!o.point) return noData('還沒有選點位');
        const [L, ov] = await Promise.all([g('live'), g('overview')]), x = now(L, o.point), u = Q(o.point), lo = o.min ?? 0, pct = u.unit === '%', auto = o.point === 'total:power_kw' && ov.contract_kw ? ov.contract_kw * 1.2 : pct ? 100 : null;
        if (x.none) return noData(NOWHERE);
        const nice = (v) => { const p = 10 ** Math.floor(Math.log10(Math.max(v, 1e-6))); return [1, 2, 3, 5, 10].map((k) => k * p).find((k) => k >= v * 1.2) || 10 * p; };
        const hi = Math.max(o.max ?? auto ?? nice(Math.abs(x.v || 1)), lo + 1e-6), warn = o.warn ?? (auto && !pct ? ov.contract_kw * .9 : null), bad = o.bad ?? (auto && !pct ? ov.contract_kw : null), at = (v) => Math.min(1, Math.max(0, (v - lo) / (hi - lo)));
        const t = th(), col = c.colors([identity(o.point)])[0], bands = [[warn != null ? at(warn) : bad != null ? at(bad) : 1, col], ...(warn != null ? [[bad != null ? at(bad) : 1, t.LV.warn]] : []), ...(bad != null ? [[1, t.LV.bad]] : [])];
        const R = Math.min(c.w / 2, (c.h - NOTE) * .58) - 6, lv = level(x.v, {warn, bad});
        return {blocks: [{type: 'chart', option: chartBase({tooltip: {show: false}, series: [{type: 'gauge', min: lo, max: hi, center: ['50%', '60%'], radius: Math.max(40, R), startAngle: 205, endAngle: -25, axisLine: {lineStyle: {width: Math.max(8, R * .12), color: bands}}, pointer: {itemStyle: {color: t.ink}, width: 4, length: '62%'},
          axisTick: {show: false}, splitLine: {length: Math.max(8, R * .12), distance: -Math.max(8, R * .12), lineStyle: {color: t.card, width: 2}}, axisLabel: {show: R >= 62, color: t.muted, distance: Math.max(14, R * .16), fontSize: 11, formatter: (v) => nf(v, hi - lo < 10 ? 1 : 0)}, splitNumber: 4,
          detail: {valueAnimation: false, offsetCenter: [0, '46%'], color: lv ? t.LV[lv] : t.ink, fontSize: Math.max(18, R * .24), fontWeight: 700, formatter: () => x.v == null ? '沒有讀值' : textOf(o.point, x.v)}, data: [{value: x.v ?? lo}]}]}, t)},
          {type: 'text', small: true, center: true, text: pointName({key: o.point}) + (lv ? `，已超過 ${nf(lv === 'bad' ? bad : warn)} ${u.unit}` : '')}], table: {head: ['點位', '數值', '單位'], rows: [[pointName({key: o.point}), x.v, u.unit]]}};
      }},
    compare: {name: '和前一期比較', cat: '數值', place: 'keys', size: [3, 4], every: 60, opts: {key: 'total', period: 'today'}, fields: [f.key, f.sel('period', '比較', [['today', '今天和昨天'], ['week', '本週和上週'], ['month', '本月和上月']])],
      async data(o, g, c) {
        const t = th(), r = await g(`period?key=${encodeURIComponent(o.key)}&period=${o.period}`), [a, b] = {today: ['今天', '昨天'], week: ['本週', '上週'], month: ['本月', '上月']}[o.period] || ['今天', '昨天'], d = r.prev_kwh ? (r.now_kwh / r.prev_kwh - 1) * 100 : null, top = Math.max(r.now_kwh || 0, r.prev_kwh || 0) || 1, col = c.colors([o.key])[0];
        return {blocks: [{type: 'cards', items: [{label: `${srcName(o.key)}，${a}到現在`, value: kwh(r.now_kwh), unit: 'kWh', sub: d == null ? `${b}的資料不完整，不比較` : `比${b}同時段 ${d >= 0 ? '▲ 多' : '▼ 少'} ${nf(Math.abs(d), 1)}%`}]},
          {type: 'bars', items: [{label: a, text: kwh(r.now_kwh) + ' kWh', ratio: (r.now_kwh || 0) / top, color: col}, ...(r.prev_kwh == null ? [] : [{label: b + '同時段', text: kwh(r.prev_kwh) + ' kWh', ratio: r.prev_kwh / top, color: t.prev}])]}],
          table: {head: ['期間', '用電量（kWh）'], rows: [[a + '到現在', r.now_kwh], [b + '同時段', r.prev_kwh], [b + '全部', r.prev_full_kwh]]}};
      }},
    progress: {name: '目標進度', cat: '數值', place: 'keys', size: [4, 4], every: 60, opts: {key: 'total', period: 'month', target: null}, fields: [f.key, f.sel('period', '期間', [['today', '今天'], ['week', '本週'], ['month', '本月']]), f.num('target', '用電目標（kWh）', {min: 0})],
      async data(o, g, c) {
        if (!o.target) return noData('請在設定填寫用電目標');
        const t = th(), r = await g(`period?key=${encodeURIComponent(o.key)}&period=${o.period}`);
        if (c.place && r.now_kwh == null) return noData();
        const v = r.now_kwh || 0, d = local(nowS()), len = o.period === 'today' ? DAY : o.period === 'week' ? 7 * DAY : new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)).getUTCDate() * DAY, past = Math.min(1, (nowS() - r.from) / len), use = v / o.target, lv = use > 1 ? 'bad' : use > past + .02 ? 'warn' : '';
        return {blocks: [{type: 'cards', items: [{label: srcName(o.key) + '，' + {today: '今天', week: '本週', month: '本月'}[o.period], value: nf(use * 100), unit: '%', sub: use > 1 ? `已超過目標 ${kwh(v - o.target)} kWh` : lv ? '用得比時間進度快' : '在進度內', level: lv}]},
          {type: 'bars', items: [{label: '已用', text: `${kwh(v)} / ${kwh(o.target)} kWh`, ratio: Math.min(1, use), color: lv ? t.LV[lv] : c.colors([o.key])[0]}, {label: '時間進度', text: nf(past * 100) + '%', ratio: past, color: t.prev}]}],
          table: {head: ['項目', '數值'], rows: [['已用（kWh）', v], ['目標（kWh）', o.target], ['用量進度（%）', use * 100], ['時間進度（%）', past * 100]]}};
      }},
    table: {name: '多點位表格', cat: '數值', place: 'keys', size: [6, 5], every: 5, opts: {points: []}, fields: [f.points({max: 40, limits: true})],
      async data(o, g) {
        const L = await g('live'), xs = (o.points || []).map((p) => ({p, x: now(L, p.key)}));
        if (!xs.length) return noData('還沒有選點位');
        const lv = xs.map(({p, x}) => lvl(x, p));
        return {blocks: [rowTable(['點位', '量測項目', '數值', '更新'], xs.map(({p, x}, i) => [soleName(p), Q(p.key).name, (lv[i] ? '⚠ ' : '') + textOf(p.key, x.v), x.t ? hm(x.t) : '—']), {level: (r) => lv[r], right: [2]})],
          table: {head: ['點位', '量測項目', '數值', '單位', '更新時間', '狀態'], rows: xs.map(({p, x}, i) => [soleName(p), Q(p.key).name, x.v, Q(p.key).unit, x.t ? fmtT(x.t, 60) : '', x.none ? NOWHERE : x.stale ? '太久沒更新' : lv[i] ? '超出範圍' : ''])}};
      }},

    trend: {name: '趨勢圖', cat: '圖表', place: 'keys', size: [6, 5], page: true, every: 60, opts: {points: [{key: 'total:power_kw', style: 'line'}], range: '24h', bucket: 0, view: 'chart', axes: 'split'},
      fields: [f.points({styles: true, counter: true, agg: true}), f.range, {k: 'bucket', t: 'interval', n: '多久一筆'}, f.sel('view', '呈現', [['chart', '圖'], ['table', '表格']]), f.sel('axes', '單位不同時', [['split', '上下分格，共用時間'], ['dual', '左右雙軸（兩種單位）']]), f.num('limit', '警戒線（第一個單位）'), {k: 'limit_name', t: 'text', n: '警戒線名稱', max: 20}, f.sel('events', '事件註記', [['on', '標在圖上'], ['off', '不顯示']])], data: trend},
    mixed: {name: '綜合圖', cat: '圖表', place: 'keys', size: [6, 6], page: true, every: 60, opts: {points: [{key: 'total:power_kw', style: 'line', side: 'L', slot: 0}], range: '24h', bucket: 0, ebucket: 0, view: 'chart', ax: {}},
      fields: [{k: 'points', t: 'meters', n: '儀表', max: 8}, {k: 'ax', t: 'axes', n: 'Y 軸'}, f.range, {k: 'bucket', t: 'interval', n: '多久一筆'}, {...f.sel('ebucket', '用量每格', [[0, '自動'], [900, '每 15 分鐘'], [3600, '每 1 小時'], [86400, '每天']]), when: (o) => (o.points || []).some((p) => Q(p.key).counter)}, {...f.check('dots', '顯示資料點'), note: '一個點是圖上的一格，例如 15 分鐘的平均，不是電表的原始讀值。柱狀不加點。'}, f.sel('view', '呈現', [['chart', '圖'], ['table', '表格']]), f.sel('events', '事件註記', [['on', '標在圖上'], ['off', '不顯示']])], data: (o, g, c) => trend(o, g, c, true)},
    usage: {name: '用電量', cat: '圖表', place: 'data', size: [6, 5], page: true, every: 120, opts: {quantity: 'energy_kwh', by: 'category', bucket: 'day', n: 14, keys: ['total']}, fields: [f.sel('quantity', '量測項目', () => [['energy_kwh', '用電量（kWh）'], ...Object.entries(SITE.quantities).filter(([k, q]) => q.counter && k !== 'energy_kwh' && SITE.circuits.some((c) => c.quantities.includes(k))).map(([k, q]) => [k, `${q.use}（${q.unit}）`])]),
      {...f.sel('by', '分組', [['category', '各分類堆疊'], ['total', '總用電'], ['pick', '自選']]), when: (o) => (o.quantity || 'energy_kwh') === 'energy_kwh'}, {k: 'keys', t: 'sources', n: '自選迴路', max: 6, when: (o) => o.by === 'pick' || (o.quantity || 'energy_kwh') !== 'energy_kwh'}, f.sel('style', '呈現', [['stack', '堆疊直方'], ['bar', '並排直方'], ['line', '折線']]), f.sel('bucket', '每格', [['hour', '1 小時'], ['day', '1 天'], ['month', '1 個月']]), f.num('n', '看幾格', {min: 2, max: 60})],
      async data(o, g, c) {
        const qk = SITE.quantities[o.quantity]?.counter ? o.quantity : 'energy_kwh', elec = qk === 'energy_kwh', unit = SITE.quantities[qk].unit;        // 水、氣沒有總用電和分類合計，只能自選迴路
        const all = !elec ? (o.keys || []).filter((k) => circuitOf(k)?.quantities.includes(qk)) : o.by === 'category' && SITE.categories.length ? SITE.categories.slice(0, 12).map((x) => 'cat.' + x) : o.by === 'pick' ? (o.keys || []) : ['total'], keys = c.place ? all.filter((k) => !whole(k) || k === 'total' || c.used.includes(k)) : all;
        if (all.length && !keys.length) return noData(NOWHERE);
        if (!keys.length) return noData('還沒有選迴路');
        const w = winOf(c), n = Math.min(60, Math.max(2, o.n || 14)), days = w.fromPage && (w.end - w.from) / DAY, bucket = !w.fromPage ? o.bucket : days <= 2 ? 'hour' : days <= 92 ? 'day' : 'month';       // 整頁時間才自動換格；單張圖翻頁維持使用者設定的格子大小
        const qPart = w.fromPage ? periodQ(c, '') : w.flipped ? `from=${w.from}&to=${Math.min(w.end, todayEndOf())}` : `n=${bucket === 'month' ? Math.min(36, n) : n}`;
        const r = await g(`usage?quantity=${qk}&bucket=${bucket}&${qPart}${atPlace(c)}&` + keys.map((k) => 'key=' + encodeURIComponent(k)).join('&')), got = [...new Set(r.series.flatMap((s) => s.points.map((p) => p[0])))].sort((a, b) => a - b), ts = (w.fromPage || w.flipped) && got.length ? slots(r.from, r.to, bucket) : got, col = c.colors(keys), st = o.style || 'stack', nm = (k) => c.place && k === 'total' ? nick(c.place) : srcName(k);
        if (!ts.length) return noData();
        const have = new Set(got), lost = ts.filter((x) => !have.has(x)).length;
        const off = offSec(), partialMonth = bucket === 'month' && w.fromPage && (w.from > ts[0] || (c.page.custom && (w.from !== Zoom.month0(w.from, off) || w.end !== Zoom.month0(w.end, off))));
        const usageNote = [ts.at(-1) === r.open ? '最後一格還沒結束' : '', lost ? `有 ${lost} 格沒有資料，留空` : '', partialMonth ? '頭尾兩個月只算選到的日期' : ''].filter(Boolean);
        const t = th(), ax = axis(t), showLeg = keys.length > 1 && (c.big || c.h >= 185), padL = c.w < 280 ? 44 : 58, pw = Math.max(40, c.w - padL - 16), stackBorder = st === 'stack' && keys.length > 1 && pw / Math.max(1, ts.length) >= 10 ? 1 : 0, lab = (t) => bucket === 'hour' ? `${md(t)} ${hm(t)}` : bucket === 'day' ? md(t) : toDate(t).slice(0, 7), m = r.series.map((s) => new Map(s.points));
        return {blocks: [{type: 'chart', option: chartBase({legend: showLeg ? legend({}, t) : undefined, grid: {left: padL, right: 16, top: showLeg ? 40 : 26, bottom: 26}, xAxis: {type: 'category', data: ts.map(lab), ...ax}, yAxis: {type: 'value', name: unit, nameGap: 8, ...ax}, tooltip: {axisPointer: {type: 'shadow'}, valueFormatter: num(1, unit)},
          series: r.series.map((s, i) => ({name: nm(s.key), type: st === 'line' ? 'line' : 'bar', stack: st === 'stack' ? 'a' : undefined, color: col[i], barMaxWidth: 32, ...(c.safe && st === 'line' ? {symbol: SAFE_SYM[i % SAFE_SYM.length], lineStyle: {type: SAFE_DASH[i % SAFE_DASH.length]}} : {}), itemStyle: st === 'line' ? undefined : {borderColor: t.card, borderWidth: stackBorder}, data: ts.map((t) => m[i].get(t) ?? null)}))}, t)},
          ...(usageNote.length ? [{type: 'text', small: true, text: usageNote.join('；')}] : [])], table: {head: ['時間', ...r.series.map((s) => nm(s.key) + `（${unit}）`)], rows: ts.map((t) => [bucket === 'month' ? toDate(t).slice(0, 7) : fmtT(t, bucket === 'day' ? DAY : 3600), ...m.map((x) => x.get(t) ?? null)])}};
      }},
    pie: {name: '圓餅圖', cat: '圖表', place: 'data', size: [4, 5], page: true, every: 120, opts: {by: 'category', period: 'today'}, fields: [f.sel('by', '怎麼分', [['category', '用電分類'], ['area', '樓層或區域'], ['circuit', '迴路']]), f.period, f.sel('style', '呈現', [['ring', '環圈'], ['pie', '圓餅'], ['bar', '橫條']])],
      async data(o, g, c) {
        const t = th(), r = await share(o, g, c), sum = {};
        r.rows.forEach((x) => { const k = o.by === 'circuit' ? x.id : (o.by === 'area' ? x.area : x.category) || '未分類'; sum[k] = (sum[k] || 0) + x.kwh; });
        let l = Object.entries(sum).sort((a, b) => b[1] - a[1]); const total = l.reduce((a, x) => a + x[1], 0), nm = (k) => o.by === 'circuit' ? srcName(k) : k, all = l;
        if (!total) return noData();
        if (l.length > 7) l = [...l.slice(0, 6), ['其他', l.slice(6).reduce((a, x) => a + x[1], 0)]];
        const col = c.colors(l.map(([k]) => o.by === 'category' ? 'cat.' + k : k)), color = (k, i) => k === '其他' ? t.prev : col[i], table = {head: ['項目', '用電量（kWh）', '占比（%）'], rows: all.map(([k, v]) => [nm(k), v, v / total * 100])};
        if (o.style === 'bar') return {blocks: [{type: 'bars', items: l.map(([k, v], i) => ({label: nm(k), text: `${kwh(v)} kWh，${nf(v / total * 100)}%`, ratio: v / l[0][1], color: color(k, i)}))}, ...gapBlock(r, c)], table};
        const wide = c.w > 380, showLeg = wide || c.big || c.h >= 195;
        return {blocks: [{type: 'chart', option: chartBase({tooltip: {trigger: 'item', valueFormatter: num(1, 'kWh')}, legend: showLeg ? legend(wide ? {orient: 'vertical', top: 'middle', left: '58%', itemWidth: 10, itemHeight: 10, formatter: (n) => { const x = l.find(([k]) => nm(k) === n); return `${n.length > 10 ? n.slice(0, 9) + '…' : n}　${x ? nf(x[1] / total * 100) : ''}%`; }} : {bottom: 0, top: undefined, itemWidth: 10, itemHeight: 10}, t) : undefined,
          series: [{type: 'pie', radius: o.style === 'pie' ? '76%' : ['48%', '76%'], center: wide ? ['30%', '50%'] : showLeg ? ['50%', '44%'] : ['50%', '50%'], itemStyle: {borderColor: t.card, borderWidth: 2}, label: wide ? {show: false} : {show: true, position: 'inside', formatter: ({percent}) => percent >= 8 ? `${Math.round(percent)}%` : ''}, data: l.map(([k, v], i) => { const bg = color(k, i); return {name: nm(k), value: v, itemStyle: {color: bg}, label: wide ? undefined : {color: Theme.inkOn(bg)}}; })}]}, t)}, {type: 'text', small: true, center: true, text: `${periodName(o, c)}合計 ${kwh(total)} kWh`}, ...gapBlock(r, c)], table};
      }},
    rank: {name: '耗電排名', cat: '圖表', place: 'data', size: [4, 6], page: true, every: 120, opts: {period: 'today', top: 10}, fields: [f.period, f.num('top', '列幾名', {min: 3, max: 50}), {k: 'cat', t: 'select', n: '只看分類', o: () => [['', '全部'], ...SITE.categories.map((x) => [x, x])]}],
      async data(o, g, c) {
        if (c.place && o.cat && !c.used.includes('cat.' + o.cat)) return noData(NOWHERE);
        const r = await share(o, g, c), l = r.rows.filter((x) => !o.cat || x.category === o.cat), top = l.slice(0, o.top || 10), sum = l.reduce((a, x) => a + x.kwh, 0), col = c.colors(['rank'])[0];
        return top.length ? {blocks: [{type: 'bars', items: top.map((x, i) => ({label: `${i + 1}. ${x.name}`, text: `${kwh(x.kwh)} kWh，${nf(x.kwh / sum * 100)}%`, ratio: x.kwh / top[0].kwh, color: col}))}, ...gapBlock(r, c)], table: {head: ['名次', '迴路', '樓層', '分類', '用電量（kWh）', '占比（%）'], rows: l.map((x, i) => [i + 1, x.name, x.area, x.category, x.kwh, x.kwh / sum * 100])}} : noData();
      }},
    heat: {name: '熱圖', cat: '圖表', place: 'keys', size: [6, 6], page: true, every: 300, opts: {days: 14},
      fields: [{...f.point, counter: true}, f.sel('days', '期間', [[7, '最近 7 天'], [14, '最近 14 天'], [30, '最近 30 天'], [60, '最近 60 天'], ['custom', '自訂日期']]),
        {k: 'from', t: 'date', n: '開始日期', when: (o) => o.days === 'custom'}, {k: 'to', t: 'date', n: '結束日期（含當天）', when: (o) => o.days === 'custom'}],
      async data(o, g, c) {
        const pt = heatPoint(o);
        if (!pt) return noData('還沒有選點位');
        const src = srcOf(pt), qk = qOf(pt), H = histOf(qk), unit = H.unit || '', uSuf = unit ? ' ' + unit : '', baseDg = H.digits ?? 1;
        let q = `heat?key=${encodeURIComponent(src)}&quantity=${encodeURIComponent(qk)}`, fromT = null;
        const w = winOf(c);
        if (w.fromPage || w.flipped) {
          fromT = w.from;
          q += `&from=${fromT}&to=${Math.min(w.end, todayEndOf())}`;
        } else if (o.days === 'custom') {
          const bad = Zoom.checkDays(o.from, o.to);
          if (bad) return noData(bad);
          fromT = Zoom.dayOf(o.from);
          q += `&from=${fromT}&to=${Zoom.dayOf(o.to) + DAY}`;
        } else {
          q += `&days=${Math.min(62, Math.max(1, +o.days || 14))}`;
        }
        const t = th(), ax = axis(t), r = await g(q), wide = r.days.length > 62, wd = '日一二三四五六';
        const rows = r.days.map((x) => x.kw.map((v) => v == null ? null : v * H.k));
        const d = rows.flatMap((vs, i) => vs.map((v, h) => wide ? [i, h, v] : [h, i, v])).filter((x) => x[2] != null);
        if (!d.length) return noData();
        const vals = d.map((x) => x[2]), vmin = Math.min(...vals), vmax = Math.max(...vals);
        let lo, hi;
        if (isState(qk)) { lo = 0; hi = 100; }
        else if (qk === 'power_kw' || Q(pt).counter) { lo = vmin < 0 ? vmin : 0; hi = Math.max(vmax, 0); }
        else { lo = vmin; hi = vmax; }
        const same = isFlat(lo, hi), mid = (lo + hi) / 2, vmMin = same ? (mid === 0 ? 0 : mid - 1) : lo, vmMax = same ? mid + 1 : hi;
        const dg = (qk === 'power_kw' || Q(pt).counter) && Math.max(Math.abs(lo), Math.abs(hi)) < 10 ? Math.max(baseDg, 2) : baseDg;
        const hours = [...Array(24).keys()].map((h) => h + ' 點');
        const dayLab = r.days.map((x) => wide ? md(x.day) : `${md(x.day)} ${wd[local(x.day).getUTCDay()]}${x.holiday ? ' 假' : ''}`);
        const dayTip = r.days.map((x) => `${toDate(x.day)} 星期${wd[local(x.day).getUTCDay()]}${x.holiday ? ' 假' : ''}`);
        const name = ownName(pt) || `${srcName(src)} ${isState(qk) ? H.name : Q(pt).counter ? useName(qk) : Q(pt).name}`;
        let first = null;
        for (let i = 0; i < r.days.length && first == null; i++) {
          const h = rows[i].findIndex((v) => v != null);
          if (h >= 0) first = r.days[i].day + h * 3600;
        }
        const gap = gapBlock({first}, w.fromPage || w.flipped ? c : fromT != null ? {win: {fromPage: false, flipped: true, from: fromT}} : c);
        return {blocks: [{type: 'chart', option: chartBase({
          grid: {left: wide ? 48 : 76, right: 14, top: 10, bottom: 58},
          tooltip: {trigger: 'item', formatter: (p) => {
            const [a, b, v] = p.value, i = wide ? a : b, h = wide ? b : a;
            return `${esc(dayTip[i])}　${h} 點<br>${p.marker}${esc(name)}：<b>${esc(nf(v, dg) + uSuf)}</b>`;
          }},
          xAxis: {type: 'category', data: wide ? dayLab : hours, ...ax, axisLabel: {...ax.axisLabel, interval: wide ? 'auto' : 2}},
          yAxis: {type: 'category', inverse: true, data: wide ? hours : dayLab, ...ax, axisLabel: {...ax.axisLabel, interval: wide ? 2 : 'auto'}},
          visualMap: {min: vmMin, max: vmMax, calculable: false, orient: 'horizontal', left: 'center', bottom: 0, itemHeight: 140, itemWidth: 10, textStyle: {color: t.muted}, text: [nf(hi, dg) + uSuf, nf(lo, dg)], inRange: {color: [0, .3, .6, .8, 1].map(Theme.heatColor)}},
          series: [{type: 'heatmap', name, data: d, itemStyle: wide ? {borderWidth: 0} : {borderColor: t.card, borderWidth: 1}}]}, t)}, ...gap],
          table: {head: ['日期', '假日', ...[...Array(24).keys()].map((h) => `${h} 點${unit ? `（${unit}）` : ''}`)], rows: r.days.map((x, i) => [toDate(x.day), x.holiday ? '是' : '', ...rows[i]])}};
      }},
    week: {name: '一週疊圖', cat: '圖表', place: 'keys', size: [6, 5], page: true, every: 300, opts: {point: 'total:power_kw'},
      fields: [{...f.point, counter: true}],
      async data(o, g, c) {
        const pt = o.point || '';
        if (!pt) return noData('還沒有選點位');
        const src = srcOf(pt), qk = qOf(pt), H = histOf(qk), isCnt = !!Q(pt).counter;
        const unit = H.unit || '', uSuf = unit ? ' ' + unit : '', baseDg = H.digits ?? 1;
        const w = c.win?.from != null && c.win?.end != null ? c.win : windowOf({type: 'week', opts: o}, c.page || null);
        let q = `heat?key=${encodeURIComponent(src)}&quantity=${encodeURIComponent(qk)}`;
        q += w.fromPage || w.flipped ? `&from=${w.from}&to=${Math.min(w.end, todayEndOf())}` : '&days=7';
        const r = await g(q);
        if (!r?.days?.length) return noData();
        const now = nowS(), off = offSec(), today0 = Math.floor((now + off) / DAY) * DAY - off;
        const curHour = Math.floor((now + off) / 3600) * 3600 - off;
        const wd = '日一二三四五六', eight = c.eight(), full = !!(c.big || c.forPng);
        const tight = !full && (c.h < 205 || c.w < 420), legW = c.forPng ? 1136 : c.w;
        const legMode = legW >= 620 ? 'full' : legW >= 380 ? 'mid' : 'short';
        const days = r.days.map((d) => {
          const vals = d.kw.map((v) => v == null ? null : v * H.k);
          const have = vals.filter((v) => v != null);
          const dow = local(d.day).getUTCDay(), wi = (dow + 6) % 7;
          const sum = have.length ? have.reduce((a, b) => a + b, 0) : null;
          const avg = have.length ? sum / have.length : null;
          const hi = have.length ? Math.max(...have) : null;
          const lo = have.length ? Math.min(...have) : null;
          const mdStr = md(d.day), wChar = wd[dow];
          const legName = legMode === 'full' ? `週${wChar} ${mdStr}` : legMode === 'mid' ? `週${wChar}` : wChar;
          return {
            day: d.day, holiday: !!d.holiday, isToday: d.day === today0, dow, wi, col: eight[wi],
            vals, have, sum, avg, hi, lo, full24: have.length === 24 && d.day !== today0,
            legName, tabLab: `週${wChar} ${mdStr}`, tipLab: `${mdStr} 週${wChar}`,
          };
        });
        const allVals = days.flatMap((d) => d.have);
        if (!allVals.length) return noData();
        const vmin = Math.min(...allVals), vmax = Math.max(...allVals);
        const dg = (qk === 'power_kw' || isCnt) && Math.max(Math.abs(vmin), Math.abs(vmax)) < 10 ? Math.max(baseDg, 2) : baseDg;
        const who = ownName(pt) || (qk === 'power_kw' ? srcName(src) : `${srcName(src)} ${isState(qk) ? H.name : isCnt ? useName(qk) : Q(pt).name}`);
        const t = th(), ax = axis(t), hours = [...Array(24).keys()].map((h) => h + ' 點');
        const series = [];
        for (const d of days) {
          const sym = c.safe ? WEEK_SYM[d.wi] : 'circle';
          const sz = d.isToday ? 7 : 5, z = d.isToday ? 5 : 3;
          series.push({
            name: d.legName, type: 'line', color: d.col, connectNulls: false, z,
            showSymbol: !!c.safe, symbol: sym, symbolSize: sz,
            lineStyle: {width: d.isToday ? 3.2 : 1.7, type: d.holiday ? 'dashed' : 'solid'},
            data: d.vals,
          });
          if (!c.safe) {
            const lonePts = d.vals.map((v, h) => v != null && (h === 0 || d.vals[h - 1] == null) && (h === 23 || d.vals[h + 1] == null) ? [h, v] : null).filter(Boolean);
            if (lonePts.length) {
              series.push({
                name: d.legName, type: 'scatter', silent: true, tooltip: {show: false},
                color: d.col, symbol: 'circle', symbolSize: d.isToday ? 8 : 6, z: z + 1, data: lonePts,
              });
            }
          }
        }
        const tip = (ps) => {
          const h = ps?.[0]?.dataIndex;
          if (h == null || h < 0 || h > 23) return '';
          const shown = new Set(ps.map((p) => p.seriesName));
          return `<b>${h} 點</b>` + days.filter((d) => shown.has(d.legName)).map((d) => {
            const v = d.vals[h], tag = (d.holiday ? ' 假' : '') + (d.isToday ? '（今天）' : '');
            const mark = `<i style="display:inline-block;width:12px;height:0;border-top:${d.isToday ? 3 : 2}px ${d.holiday ? 'dashed' : 'solid'} ${d.col};vertical-align:middle;margin-right:6px"></i>`;
            return `<div>${mark}${esc(d.tipLab + tag)}　<b>${v == null ? '—' : esc(nf(v, dg) + uSuf)}</b></div>`;
          }).join('');
        };
        const yAxis = isState(qk)
          ? {type: 'value', min: 0, max: 100, name: '%', nameGap: tight ? 4 : 6, ...ax}
          : qk === 'power_kw' || isCnt
            ? {type: 'value', ...(vmin < 0 ? {scale: true} : {min: 0}), name: unit, nameGap: tight ? 4 : 6, ...ax}
            : {type: 'value', scale: true, name: unit, nameGap: tight ? 4 : 6, ...ax};
        const legOpt = {
          type: 'plain', top: 0, left: 'center',
          itemWidth: legMode === 'full' ? 20 : legMode === 'mid' ? 14 : legW < 260 ? 8 : 11,
          itemHeight: legW < 260 ? 8 : 10,
          itemGap: legMode === 'full' ? (full ? 10 : 6) : legMode === 'mid' ? 8 : legW < 260 ? 3 : 5,
          padding: [2, 0],
          textStyle: {color: t.muted, fontSize: legMode === 'mid' || full ? 12 : legW < 260 ? 10.5 : 11},
          data: days.map((d) => d.legName),
        };
        const option = chartBase({
          legend: legOpt,
          grid: full ? {left: 52, right: 16, top: 48, bottom: 26} : tight ? {left: 40, right: 8, top: 36, bottom: 18} : {left: 48, right: 12, top: 40, bottom: 22},
          tooltip: {trigger: 'axis', formatter: tip},
          xAxis: {type: 'category', boundaryGap: true, data: hours, ...ax, axisLabel: {...ax.axisLabel, margin: tight ? 4 : 8, interval: full ? 1 : tight ? 5 : 3}},
          yAxis,
          series,
        }, t);

        const mainLines = [], extraLines = [];
        const fullDays = days.filter((d) => d.full24);
        if (fullDays.length >= 2) {
          let best = fullDays[0], worst = fullDays[0];
          const metric = (d) => isCnt ? d.sum : d.avg;
          for (let i = 1; i < fullDays.length; i++) {
            const m = metric(fullDays[i]);
            if (m > metric(best)) best = fullDays[i];
            if (m < metric(worst)) worst = fullDays[i];
          }
          const bVal = nf(metric(best), dg) + uSuf, wVal = nf(metric(worst), dg) + uSuf;
          mainLines.push({level: '', label: '比較', text: bVal === wVal
            ? `${who}・每天${isCnt ? '合計' : '平均'}都差不多（${bVal}）`
            : isCnt
              ? `${who}・合計最多 ${best.tabLab}（${bVal}），最少 ${worst.tabLab}（${wVal}）`
              : `${who}・平均最高 ${best.tabLab}（${bVal}），最低 ${worst.tabLab}（${wVal}）`});
        } else {
          mainLines.push({level: '', label: '對象', text: `${who}・${isCnt ? '每小時用量' : '每小時平均'}`});
        }
        const infoParts = [];
        const todayRow = days.find((d) => d.isToday);
        if (todayRow) {
          let lastH = -1;
          for (let h = 23; h >= 0; h--) if (todayRow.vals[h] != null) { lastH = h; break; }
          infoParts.push(lastH >= 0 ? `粗線是今天，資料到 ${lastH + 1} 點` : '粗線是今天，還沒有資料');
        }
        if (days.some((d) => d.holiday)) infoParts.push('虛線是假日');
        if (infoParts.length) extraLines.push({level: '', label: '線條說明', text: infoParts.join('；')});

        let firstTs = null;
        for (const d of days) {
          const h = d.vals.findIndex((v) => v != null);
          if (h >= 0) { firstTs = d.day + h * 3600; break; }
        }
        const warnParts = [];
        if (firstTs != null && firstTs > days[0].day) warnParts.push(`資料從 ${toDate(firstTs)} ${hm(firstTs)} 才開始`);
        const missDays = [];
        for (const d of days) {
          let miss = 0;
          for (let h = 0; h < 24; h++) {
            const ts = d.day + h * 3600;
            if (ts >= firstTs && ts < curHour && d.vals[h] == null) miss++;
          }
          if (miss > 0) missDays.push(`${md(d.day)} 缺 ${miss} 小時`);
        }
        if (missDays.length) warnParts.push(`${missDays.join('、')}的資料，${isCnt ? '合計' : '平均'}只算有資料的時數`);
        if (warnParts.length) extraLines.push({level: 'warn', label: '資料完整度', text: warnParts.join('；')});

        const pack = (ls) => {
          const out = [];
          for (const ln of ls) {
            const last = out.at(-1);
            if (last && last.level === ln.level) last.text += '\n' + ln.text;
            else out.push({type: 'text', small: true, level: ln.level, text: ln.text});
          }
          return out;
        };
        const allLines = [...mainLines, ...extraLines];
        const fullTexts = pack(allLines);
        let cardLines = allLines;
        if (!full && extraLines.length) {
          const canOne = extraLines.length === 1 && !tight && c.w >= 460 && extraLines[0].text.length <= 32;
          if (!canOne) {
            const hasWarn = extraLines.some((x) => x.level === 'warn');
            cardLines = [...mainLines, {level: hasWarn ? 'warn' : '', text: `${hasWarn ? '⚠ ' : ''}另有 ${extraLines.length} 項說明，放大後可看`}];
          }
        }
        const tableRows = [
          ...[...Array(24).keys()].map((h) => [`${h} 點`, ...days.map((d) => d.vals[h])]),
          [isCnt ? '合計' : '平均', ...days.map((d) => isCnt ? d.sum : d.avg)],
          ['最高', ...days.map((d) => d.hi)],
          ['最低', ...days.map((d) => d.lo)],
        ];
        const notes = [
          ['對象', who],
          ...(unit ? [['單位', unit]] : []),
          ['期間', `${toDate(days[0].day)} 到 ${toDate(days.at(-1).day)}`],
          ...allLines.map((ln) => [ln.label, ln.text]),
        ];
        return {
          blocks: [{type: 'chart', option}, ...(full ? fullTexts : pack(cardLines))],
          table: {head: [unit ? `時間（${unit}）` : '時間', ...days.map((d) => `${d.tabLab}${d.holiday ? ' 假' : ''}`)], rows: tableRows, notes},
          meta: {colDigits: [null, ...days.map(() => dg)], allTexts: fullTexts, tight: !full && c.h < 205},
        };
      }},
    flow: {name: '能流圖', cat: '圖表', place: 'data', size: [6, 7], page: true, every: 120, opts: {period: 'today', to: 'area'}, fields: [f.period, f.sel('to', '最後一層', [['area', '樓層或區域'], ['circuit', '用電最多的迴路']])],
      async data(o, g, c) {
        const t = th(), r = await share(o, g, c), sum = r.rows.reduce((a, x) => a + x.kwh, 0), total = Math.max(sum, r.total_kwh || 0);
        if (!sum) return noData();
        const root = c.place ? nick(c.place) : '總用電';
        const cats = [...new Set(r.rows.map((x) => x.category))], col = c.colors(cats.map((x) => 'cat.' + x)), nodes = [{name: root, itemStyle: {color: t.muted}}], links = [], end = {}, big = new Set(r.rows.slice(0, 10).map((x) => x.id));
        cats.forEach((k, i) => { nodes.push({name: k + '\u200b', itemStyle: {color: col[i]}}); links.push({source: root, target: k + '\u200b', value: r.rows.filter((x) => x.category === k).reduce((a, x) => a + x.kwh, 0), lineStyle: {color: col[i]}}); });
        r.rows.forEach((x) => { const to = o.to === 'circuit' ? (big.has(x.id) ? x.name : '其他迴路') : x.area || '未分區', k = x.category + '\u0000' + to; end[k] = (end[k] || 0) + x.kwh; });
        Object.entries(end).forEach(([k, v]) => { const [a, to] = k.split('\u0000'); if (!nodes.some((n) => n.name === to + '\u200c')) nodes.push({name: to + '\u200c', itemStyle: {color: t.prev}}); links.push({source: a + '\u200b', target: to + '\u200c', value: v, lineStyle: {color: col[cats.indexOf(a)]}}); });
        if (r.total_kwh > sum * 1.005) { nodes.push({name: '沒裝表或損失', itemStyle: {color: t.lampOff}}); links.push({source: root, target: '沒裝表或損失', value: r.total_kwh - sum, lineStyle: {color: t.lampOff}}); }
        const v = Object.fromEntries(nodes.map((n) => [n.name, n.name === root ? total : links.filter((l) => l.target === n.name).reduce((a, l) => a + l.value, 0)]));
        return {blocks: [{type: 'chart', option: chartBase({tooltip: {trigger: 'item', valueFormatter: num(1, 'kWh')}, series: [{type: 'sankey', left: 6, right: c.w > 420 ? 130 : 96, top: 10, bottom: 10, nodeGap: 9, nodeWidth: 14, draggable: false, emphasis: {focus: 'adjacency'}, data: nodes, links, lineStyle: {opacity: .35, curveness: .5}, label: {color: t.ink, fontSize: 12, formatter: (p) => `${p.name.replace(/[\u200b\u200c]/g, '')}　${nf(v[p.name] / total * 100)}%`}}]}, t)},
          {type: 'text', small: true, text: `${periodName(o, c)} ${kwh(total)} kWh${r.total_kwh && r.total_kwh < sum * .995 ? '，分路加總比總表多，請查 CT 比或分路是否重複計算' : ''}`}, ...gapBlock(r, c)], table: {head: ['從', '到', '用電量（kWh）'], rows: links.map((l) => [l.source, l.target, l.value].map((x) => typeof x === 'string' ? x.replace(/[\u200b\u200c]/g, '') : x))}};
      }},
    scatter: {name: '散佈圖', cat: '圖表', place: 'keys', size: [5, 5], page: true, every: 300, opts: {range: '7d', x: '', y: 'total:power_kw', fit: true},
      fields: [{k: 'x', t: 'points', n: '橫軸點位', max: 1, one: true}, {k: 'y', t: 'points', n: '縱軸點位', max: 1, one: true}, f.range, f.check('fit', '畫迴歸線')],
      async data(o, g, c) {
        if (!o.x || !o.y) return noData('請在設定選橫軸和縱軸的點位');
        const t = th(), ax = axis(t), [beg, end] = spanOf(o, c), r = await g(`series?from=${beg}&to=${end}&bucket=900&key=${encodeURIComponent(o.x)}&key=${encodeURIComponent(o.y)}`), pick = (k) => new Map((r.series.find((s) => s.key === k) || {points: []}).points.map((p) => [p[0], p[1]])), X = pick(o.x), Y = pick(o.y), d = [...X].filter(([ts]) => Y.has(ts)).map(([ts, v]) => [v, Y.get(ts), ts]), n = d.length;
        if (n < 2) return noData();
        const xs = d.map((p) => p[0]), ys = d.map((p) => p[1]), minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
        const sameX = isFlat(minX, maxX), sameY = isFlat(minY, maxY);
        const mx = sameX ? (minX + maxX) / 2 : xs.reduce((a, v) => a + v, 0) / n, my = sameY ? (minY + maxY) / 2 : ys.reduce((a, v) => a + v, 0) / n;
        const sxy = sameX || sameY ? 0 : d.reduce((a, p) => a + (p[0] - mx) * (p[1] - my), 0);
        const sx = sameX ? 0 : d.reduce((a, p) => a + (p[0] - mx) ** 2, 0), sy = sameY ? 0 : d.reduce((a, p) => a + (p[1] - my) ** 2, 0);
        const cor = sx && sy ? sxy / Math.sqrt(sx * sy) : 0, nm = (k) => `${pointName({key: k})}${Q(k).unit ? `（${Q(k).unit}）` : ''}`;
        const series = [{type: 'scatter', symbolSize: 8, color: c.colors([identity(o.y)])[0], itemStyle: {opacity: .6}, data: d.map((p) => [p[0], p[1]])}];
        let fitLine = '';
        if (o.fit !== false) {
          if (n < 10) fitLine = '資料不到 10 個時段，不畫迴歸線';
          else if (!sx) fitLine = '橫軸的值都一樣，算不出迴歸線';
          else {
            const slope = sxy / sx, b0 = my - slope * mx, b = Math.abs(b0) <= Math.max(1e-12, Math.abs(my) * 1e-12) ? 0 : b0;
            series.push({type: 'line', symbol: 'none', silent: true, tooltip: {show: false}, lineStyle: {color: t.ink, width: 1.8}, data: [[minX, slope * minX + b0], [maxX, slope * maxX + b0]]});
            const eq = !sy || slope === 0 ? `y = ${sig3(my)}` : `y = ${sig3(slope)}x${b > 0 ? ` + ${sig3(b)}` : b < 0 ? ` − ${sig3(-b)}` : ''}`;
            const r2 = sy ? nf(Math.max(0, Math.min(1, sxy * sxy / (sx * sy))), 2) : '—';
            fitLine = `${eq}，R² ${r2}`;
          }
        }
        const corLine = `相關係數 ${nf(cor, 2)}，${Math.abs(cor) >= .7 ? '關係明顯' : Math.abs(cor) >= .4 ? '有一些關係' : '看不出直線關係'}（${n} 個時段，${every(r.bucket)}平均）`;
        return {blocks: [{type: 'chart', option: chartBase({tooltip: {trigger: 'item', valueFormatter: (v) => Array.isArray(v) ? `${nf(v[0], 1)}，${nf(v[1], 1)}` : nf(v, 1)}, grid: {left: 62, right: 18, top: 30, bottom: 44}, xAxis: {type: 'value', scale: true, name: nm(o.x), nameLocation: 'middle', nameGap: 26, ...ax}, yAxis: {type: 'value', scale: true, name: nm(o.y), nameGap: 10, ...ax, nameTextStyle: {color: t.muted, align: 'left'}},
          series}, t)}, {type: 'text', small: true, text: fitLine ? `${fitLine}\n${corLine}` : corLine}, ...gapBlock({first: Math.min(...d.map((p) => p[2]))}, c)], table: {head: ['時間', nm(o.x), nm(o.y)], rows: d.map((p) => [fmtT(p[2], 900), p[0], p[1]])}};
      }},
    hist: {name: '分布圖', cat: '圖表', place: 'keys', size: [5, 5], page: true, every: 300, opts: {point: 'total:power_kw', range: '7d'}, fields: [f.point, f.range],
      async data(o, g, c) {
        if (!o.point) return noData('還沒有選點位');
        const t = th(), ax = axis(t), [beg, end] = spanOf(o, c), r = await g(`series?from=${beg}&to=${end}&bucket=900&key=${encodeURIComponent(o.point)}`), v = r.series[0] ? r.series[0].points.map((p) => p[1]).sort((a, b) => a - b) : [], u = Q(o.point);
        if (v.length < 5) return noData();
        const span = v.at(-1) - v[0] || 1, raw = span / 14, p10 = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map((k) => k * p10).find((k) => k >= raw), lo = Math.floor(v[0] / step) * step, n = Math.floor((v.at(-1) - lo) / step) + 1, bins = Array(n).fill(0), h = r.bucket / 3600, dg = step < 1 ? Math.ceil(-Math.log10(step)) : 0;
        v.forEach((x) => bins[Math.min(n - 1, Math.floor((x - lo) / step))]++);
        const at = (k) => v[Math.min(v.length - 1, Math.floor(v.length * k))], lab = bins.map((_, i) => `${nf(lo + i * step, dg)}–${nf(lo + (i + 1) * step, dg)}`);
        return {blocks: [{type: 'chart', option: chartBase({grid: {left: 52, right: 14, top: 30, bottom: 44}, tooltip: {axisPointer: {type: 'shadow'}, valueFormatter: num(1, '小時')}, xAxis: {type: 'category', data: lab, name: `${pointName({key: o.point})}${u.unit ? `（${u.unit}）` : ''}`, nameLocation: 'middle', nameGap: 26, ...ax}, yAxis: {type: 'value', name: '小時', nameGap: 8, ...ax}, series: [{type: 'bar', name: '時數', color: c.colors([identity(o.point)])[0], barCategoryGap: '6%', data: bins.map((x) => x * h)}]}, t)},
          {type: 'text', small: true, text: `一半的時間在 ${nf(at(.25), dg + 1)} 到 ${nf(at(.75), dg + 1)} ${u.unit} 之間，中位數 ${nf(at(.5), dg + 1)}（用${every(r.bucket)}平均計算）`}, ...gapBlock({first: r.series[0].points[0][0]}, c)], table: {head: [`範圍（${u.unit}）`, '時數'], rows: lab.map((x, i) => [x, bins[i] * h])}};
      }},
    duration: {name: '負荷持續曲線', cat: '圖表', place: 'keys', size: [6, 5], page: true, every: 300, opts: {key: 'total', range: '30d'}, fields: [f.powerKey, f.sel('range', '期間', DURATION_SPANS)],
      async data(o, g, c) {
        const key = o.key || 'total', [beg, end] = spanOf(o, c);
        if (end <= beg) return noData();
        const r = await g(`duration?key=${encodeURIComponent(key)}&from=${Math.round(beg)}&to=${Math.round(end)}`);
        if (!r || r.cells < 5) return noData();
        const t = th(), ax = axis(t), ck = r.contract ? r.contract.regular_kw : null, who = c.place ? srcName(key) : r.name || srcName(key);
        const ckTxt = ck != null ? `契約容量 ${nf(ck, Number.isInteger(ck) ? 0 : 1)} kW` : '';
        const col = c.colors([key])[0], full = !!(c.big || c.forPng), tight = !full && (c.h < 205 || c.w < 420);
        const tip = (ps) => {
          const p = Array.isArray(ps) ? ps[0] : ps;
          if (!p || !Array.isArray(p.value)) return '';
          const [pct, kw] = p.value, hrs = Math.round(r.have_h * pct / 100 * 4) / 4, kwTxt = nf(kw, kw < 10 ? 1 : 0);
          if (pct === 0) return `${who}・最高 ${kwTxt} kW${r.max_at != null ? `（${fmtT(r.max_at, 900)}）` : ''}`;
          const pTxt = pct < 0.01 ? '不到 0.01' : pct < 1 ? nf(pct, 2) : Number.isInteger(pct) ? nf(pct, 0) : nf(pct, 1);
          return `${pTxt}% 的時間（${fmtH(hrs)} 小時）達到 ${kwTxt} kW 以上`;
        };
        const option = chartBase({
          grid: full ? {left: 56, right: 16, top: 32, bottom: 42} : tight ? {left: 42, right: 10, top: 18, bottom: 18} : {left: 50, right: 14, top: 24, bottom: 34},
          tooltip: {trigger: 'axis', formatter: tip},
          xAxis: {type: 'value', min: 0, max: 100, ...(tight ? {} : {name: '占時間', nameLocation: 'middle', nameGap: full ? 24 : 20}), ...ax, axisLabel: {...ax.axisLabel, margin: tight ? 4 : 8, formatter: '{value}%'}},
          yAxis: {type: 'value', min: 0, name: 'kW', nameGap: tight ? 4 : 8, max: (v) => { const top = Math.max(v.max || 0, ck || 0); return top > 0 ? niceTop(top * 1.18) : 1; }, ...ax},
          series: [{type: 'line', name: who, color: col, showSymbol: false, symbol: 'circle', symbolSize: 5, lineStyle: {width: 2}, areaStyle: {opacity: .12}, data: r.curve, markLine: limitLine(ck, ckTxt, t)}],
        }, t);
        const mainLines = [], extraLines = [];
        mainLines.push({level: '', label: '最高需量', text: `${who}・最高 ${nf(r.max_kw, r.max_kw < 10 ? 1 : 0)} kW（${fmtT(r.max_at, 900)}）`});
        if (r.contract) {
          const rp = Math.round(r.contract.ratio * 100);
          if (r.contract.over_h > 0) {
            const pct = r.have_h > 0 ? r.contract.over_h / r.have_h * 100 : 0;
            const pctTxt = pct < 0.1 ? '占不到 0.1%' : `占 ${nf(pct, 1)}%`;
            mainLines.push({level: 'bad', label: '契約容量', text: `超過契約容量 ${fmtH(r.contract.over_h)} 小時（${pctTxt}），達到 ${rp}% 以上 ${fmtH(r.contract.near_h)} 小時`});
          } else {
            mainLines.push({level: '', label: '契約容量', text: r.contract.near_h > 0 ? `沒有超過契約容量，達到 ${rp}% 以上 ${fmtH(r.contract.near_h)} 小時` : '沒有超過契約容量'});
          }
        } else if (key === 'total') {
          mainLines.push({level: '', label: '契約容量', text: '沒有設定契約容量，圖上不標'});
        }
        if (r.contract && r.contract.has_extra) {
          extraLines.push({level: '', label: '契約說明', text: '圖上的線是經常契約；超過的時數照各時段可用的契約容量計算'});
        }
        if (r.contract && r.contract.steps) {
          extraLines.push({level: '', label: '契約說明', text: `這段期間契約容量改過：${r.contract.steps.map(([m, kw]) => `${m} 起${kw ? ` ${nf(kw, Number.isInteger(kw) ? 0 : 1)} kW` : '沒有契約容量'}`).join('、')}。超過的時數照各月計算，圖上的線是最後一個月的`});
        }
        const gap = [];
        if (r.first != null && r.first > r.from_cell) gap.push(`資料從 ${fmtT(r.first, 900)} 才開始`);
        if (r.missing_h > 0) gap.push(`缺 ${fmtH(r.missing_h)} 小時的資料，沒有算進去`);
        if (gap.length) extraLines.push({level: r.coverage < .95 ? 'warn' : '', label: '資料完整度', text: gap.join('；')});
        if (r.warnings && r.warnings.length) extraLines.push({level: 'warn', label: '提醒', text: r.warnings.join('；')});
        const pack = (ls) => {
          const out = [];
          for (const ln of ls) {
            const last = out.at(-1);
            if (last && last.level === ln.level) last.text += '\n' + ln.text;
            else out.push({type: 'text', small: true, level: ln.level, text: ln.text});
          }
          return out;
        };
        const allLines = [...mainLines, ...extraLines];
        const fullTexts = pack(allLines);
        let cardLines = allLines;
        if (!full && extraLines.length) {
          const canOne = extraLines.length === 1 && !tight && c.w >= 460 && extraLines[0].text.length <= 32;
          if (!canOne) {
            const hasWarn = extraLines.some((x) => x.level === 'warn');
            cardLines = [...mainLines, {level: hasWarn ? 'warn' : '', text: `${hasWarn ? '⚠ ' : ''}另有 ${extraLines.length} 項說明，放大後可看`}];
          }
        }
        const notes = [['對象', who], ['期間', `${fmtT(r.from, 900)} 到 ${fmtT(r.to, 900)}`], ...allLines.map((ln) => [ln.label, ln.text])];
        return {
          blocks: [{type: 'chart', option}, ...(full ? fullTexts : pack(cardLines))],
          table: {head: ['占時間（%）', '時數', '達到多少以上（kW）'], rows: r.table, notes},
          meta: {colDigits: [1, null, 1], allTexts: fullTexts, tight: !full && c.h < 205},
        };
      }},
    phase: {name: '三相平衡與向量圖', cat: '圖表', place: 'none', size: [5, 5], every: 5, opts: {circuit: ''}, fields: [{k: 'circuit', t: 'select', n: '迴路', o: () => [['', '請選擇'], ...SITE.circuits.filter((x) => x.quantities.includes('current_b')).map((x) => [x.id, x.name])]}],
      async data(o, g, c) {
        const x = circuitOf(o.circuit);
        if (!x) return noData('請在設定選一個三相迴路');
        const L = await g('live'), v = (q) => { const p = L[`${o.circuit}:${q}`]; return p && !p.stale ? p.v : null; }, col = c.colors(['pa', 'pb', 'pc']), q = v('reactive_kvar');
        const d = ['a', 'b', 'c'].map((k, i) => { const V = v('voltage_' + k), I = v('current_' + k), P = v(`power_${k}_kw`), pf = V && I && P != null ? P * 1000 / (V * I) : null, deg = pf == null || Math.abs(pf) > 1.1 ? null : Math.acos(Math.max(-1, Math.min(1, pf))) * 180 / Math.PI * (q < 0 ? -1 : 1); return {n: 'RST'[i], v: V, i: I, p: P, pf, deg, base: 90 - 120 * i, color: col[i]}; });
        const A = d.map((p) => p.i).filter((p) => p != null), avg = A.reduce((a, b) => a + b, 0) / (A.length || 1), un = A.length === 3 && avg > 0 ? Math.max(...A.map((a) => Math.abs(a - avg))) / avg * 100 : null;
        const compact = !c.big && c.w < 460, head = compact ? ['相', '電壓 V', '電流 A'] : ['相', '電壓 V', '電流 A', '功率 kW', '功因'];
        const rows = d.map((p) => compact ? [p.n, num(1)(p.v), num(1)(p.i)] : [p.n, num(1)(p.v), num(1)(p.i), num(2)(p.p), num(2)(p.pf)]);
        const paintBlk = {type: 'paint', paint: (ctx, w, h) => phasor(ctx, w, h, d)};
        const tblBlk = rowTable(head, rows, {right: compact ? [1, 2] : [1, 2, 3, 4], level: (r) => d[r].p < 0 ? 'bad' : '', swatches: d.map((p) => p.color)});
        const noteBlk = {type: 'text', small: true, level: un > 20 && avg > 1 ? 'warn' : '', text: (un == null ? '沒有三相電流讀值' : `電流不平衡 ${nf(un)}%`) + (d.some((p) => p.p < 0) ? '，有一相功率是負的，請查 CT 方向' : '')};
        const mainBlocks = c.big || c.w >= 360 || (c.w >= 220 && c.h < 300) ? [{type: 'split', left: paintBlk, right: tblBlk}] : [paintBlk, tblBlk];
        return {blocks: [...mainBlocks, noteBlk], table: {head: ['相', '電壓（V）', '電流（A）', '功率（kW）', '功因'], rows: d.map((p) => [p.n, p.v, p.i, p.p, p.pf])}};
      }},
    picture: {name: '底圖加即時數值', cat: '圖表', place: 'keys', size: [8, 7], every: 5, opts: {image: '', points: []}, fields: [{k: 'image', t: 'image', n: '底圖（平面圖、單線圖、照片）'}, f.points({max: 30, limits: true}), {k: 'points', t: 'place', n: '把數值拖到圖上的位置'}],
      async data(o, g) {
        if (!o.image) return noData('請在設定上傳底圖');
        const L = await g('live'), it = (o.points || []).map((p, i) => { const x = now(L, p.key); return {x: p.x ?? 12 + (i % 5) * 18, y: p.y ?? 12 + Math.floor(i / 5) * 14, label: soleName(p), text: textOf(p.key, x.v), level: lvl(x, p), color: HEX.test(p.color) ? p.color : '', raw: x.v}; });
        return {blocks: [{type: 'picture', src: 'api/dashboards/image/' + encodeURIComponent(o.image), items: it}], table: {head: ['點位', '數值', '單位'], rows: it.map((x, i) => [x.label, x.raw, Q(o.points[i].key).unit])}};
      }},

    alerts: {name: '告警清單', cat: '告警與提醒', place: 'all', eng: true, size: [6, 5], every: 15, opts: {show: 'open'}, fields: [f.sel('show', '顯示', [['open', '只看還沒恢復的'], ['all', '最近 30 天']])],
      async data(o, g) {
        const r = await g('alerts'), l = r.alerts.filter((a) => o.show === 'all' || !a.to);
        return l.length ? {blocks: [rowTable(['狀況', '說明', '開始', '恢復'], l.map((a) => [`${LEVEL[a.level][1]} ${a.title}`, a.detail, `${md(a.from)} ${hm(a.from)}`, a.to ? `${md(a.to)} ${hm(a.to)}` : '還沒']), {level: (i) => l[i].to ? '' : a11y(l[i].level), wrap: [1]})], table: {head: ['程度', '狀況', '說明', '開始', '恢復'], rows: l.map((a) => [LEVEL[a.level][0], a.title, a.detail, fmtT(a.from, 60), a.to ? fmtT(a.to, 60) : ''])}} : {blocks: [{type: 'text', center: true, level: 'good', text: '✓ 目前沒有告警'}]};
      }},
    demand: {name: '超約預警', cat: '告警與提醒', place: 'all', size: [4, 4], every: 15, opts: {}, fields: [],
      async data(o, g) {
        const {demand: d, near} = await g('demand');
        if (!d) return noData('沒有設定契約容量，或還沒有功率資料');
        const t = th(), k = d.predict_kw / d.limit_kw, lv = k >= 1 ? 'bad' : k >= near ? 'warn' : '', left = Math.max(0, 900 - d.elapsed);
        return {blocks: [{type: 'cards', items: [{label: '這 15 分鐘預估需量', value: nf(d.predict_kw), unit: 'kW', level: lv, sub: lv === 'bad' ? '⛔ 照這樣會超約，請先降載' : lv ? '⚠ 接近契約容量' : '在契約容量內'}]}, {type: 'bars', items: [{label: `契約容量 ${nf(d.limit_kw)} kW（${d.period}）`, text: nf(k * 100) + '%', ratio: Math.min(1, k), color: lv ? t.LV[lv] : t.prev}]}, {type: 'text', small: true, text: `目前 ${nf(d.now_kw)} kW，這一段還剩 ${Math.ceil(left / 60)} 分鐘`}],
          table: {head: ['項目', '數值'], rows: [['預估需量（kW）', d.predict_kw], ['契約容量（kW）', d.limit_kw], ['目前功率（kW）', d.now_kw], ['時段', d.period]]}};
      }},
    offline: {name: '斷線設備', cat: '告警與提醒', place: 'all', eng: true, size: [4, 5], every: 15, opts: {}, fields: [],
      async data(o, g) {
        const r = await g('comm'), bad = r.devices.filter((d) => !['ok', 'wait'].includes(d.state)), ok = r.devices.filter((d) => d.state === 'ok').length;
        return {blocks: [{type: 'cards', items: [{label: '通訊正常', value: `${ok} / ${r.devices.length}`, unit: '台', sub: bad.length ? `${bad.length} 台要查看` : '全部正常', level: bad.length ? 'warn' : ''}]}, ...(bad.length ? [rowTable(['設備', '線路', '狀況', '最後讀到'], bad.map((d) => [d.name, d.line, STATE[d.state][0], d.last_ok ? `${md(d.last_ok)} ${hm(d.last_ok)}` : '沒讀到過']), {level: (i) => STATE[bad[i].state][1].startsWith('bad') ? 'bad' : 'warn'})] : [])],
          table: {head: ['設備', '線路', '位址', '狀況', '最後讀到'], rows: r.devices.map((d) => [d.name, d.line, d.where, STATE[d.state][0], d.last_ok ? fmtT(d.last_ok, 60) : ''])}};
      }},
    issues: {name: '異常迴路', cat: '告警與提醒', place: 'all', eng: true, size: [6, 5], every: 300, opts: {}, fields: [],
      async data(o, g) {
        const r = await g('issues'), l = r.issues;
        return l.length ? {blocks: [rowTable(['程度', '迴路', '狀況', '建議先查'], l.map((x) => [`${LEVEL[x.level][1]} ${LEVEL[x.level][0]}`, x.name, x.title, x.hint]), {level: (i) => a11y(l[i].level), wrap: [2, 3]})], table: {head: ['程度', '迴路', '樓層', '狀況', '依據', '建議先查'], rows: l.map((x) => [LEVEL[x.level][0], x.name, x.area, x.title, x.detail, x.hint])}} : {blocks: [{type: 'text', center: true, level: 'good', text: `✓ 檢查 ${r.checked} 個迴路，沒有發現異常`}]};
      }},
    lamps: {name: '狀態燈', cat: '告警與提醒', place: 'data', size: [5, 4], every: 5, opts: {circuits: [], on_kw: .1}, fields: [{k: 'circuits', t: 'circuits', n: '迴路（不選就列全部分路）', max: 60}, f.num('on_kw', '功率高於多少算運轉（kW）', {min: 0, step: .01})],
      async data(o, g, c) {
        const at = c.place ? [c.place.startsWith('loc.') ? 'spot' : 'equip', c.place.slice(c.place.indexOf('.') + 1).split('/')] : null;
        const L = await g('live'), cs = (o.circuits && o.circuits.length ? o.circuits.map(circuitOf).filter(Boolean) : SITE.circuits.filter((x) => x.role === 'branch' && (!at || at[1].every((y, i) => x[at[0]]?.[i] === y)))).filter((x) => x.quantities.includes('power_kw')).slice(0, 60);
        const it = cs.map((x) => { const p = L[x.id + ':power_kw'], on = p && Math.abs(p.v) > (o.on_kw ?? .1); return {name: x.name, state: !p || p.stale ? 'none' : on ? 'on' : 'off', text: !p || p.stale ? '沒有讀值' : on ? nf(p.v, 1) + ' kW' : '停止', raw: p ? p.v : null}; });
        return it.length ? {blocks: [{type: 'lamps', items: it}], table: {head: ['迴路', '狀態', '功率（kW）'], rows: it.map((x) => [x.name, {on: '運轉', off: '停止', none: '沒有讀值'}[x.state], x.raw])}} : noData(c.place ? NOWHERE : '沒有可以顯示的迴路');
      }},
    remind: {name: '提醒事項', cat: '告警與提醒', place: 'none', size: [4, 4], every: 600, opts: {items: []}, fields: [{k: 'items', t: 'reminders', n: '事項'}],
      async data(o) {
        const today = toDate(nowS()), d0 = Date.parse(today), it = (o.items || []).filter((x) => x.date && x.text).map((x) => {
          let d = x.date, n = 0; const [y, m, day] = x.date.split('-').map(Number), last = (Y, M) => new Date(Date.UTC(Y, M + 1, 0)).getUTCDate(), at = (k) => { const s = x.repeat === 'year' ? 12 * k : k, Y = y + Math.floor((m - 1 + s) / 12), M = (m - 1 + s) % 12; return `${Y}-${p2(M + 1)}-${p2(Math.min(day, last(Y, M)))}`; };
          if (x.repeat) while (Date.parse(d) < d0 && n < 2400) d = at(++n);
          return {text: x.text, date: d, days: Math.round((Date.parse(d) - d0) / 864e5), repeat: x.repeat};
        }).sort((a, b) => a.days - b.days), when = (x) => x.days < 0 ? `⛔ 過期 ${-x.days} 天` : x.days === 0 ? '⚠ 今天' : x.days <= 3 ? `⚠ ${x.days} 天後` : `${x.days} 天後`;
        return it.length ? {blocks: [rowTable(['事項', '日期', '還有'], it.map((x) => [x.text + (x.repeat ? `（${x.repeat === 'year' ? '每年' : '每月'}）` : ''), x.date, when(x)]), {level: (i) => it[i].days < 0 ? 'bad' : it[i].days <= 3 ? 'warn' : '', wrap: [0]})], table: {head: ['事項', '日期', '天數'], rows: it.map((x) => [x.text, x.date, x.days])}} : noData('還沒有提醒事項');
      }},

    cost: {name: '電費試算', cat: '分析', place: 'all', size: [6, 5], every: 600, opts: {}, fields: [],
      async data(o, g, c) {
        const t = th(), ax = axis(t), r = await g('cost?'), l = [...r.months].sort((a, b) => a.month < b.month ? -1 : 1), col = c.colors(['basic', 'energy']), L = l.at(-1), stackBorder = Math.max(40, c.w - 64 - 14) / Math.max(1, l.length) >= 10 ? 1 : 0;
        if (!l.length) return noData();
        return {blocks: [{type: 'cards', items: [{label: `${L.month} 到現在（試算）`, value: nf(L.total), unit: '元', sub: `平均每度 ${nf(L.per_kwh, 2)} 元`}]}, {type: 'chart', option: chartBase({legend: legend({}, t), grid: {left: 64, right: 14, top: 40, bottom: 26}, tooltip: {axisPointer: {type: 'shadow'}, valueFormatter: num(0, '元')}, xAxis: {type: 'category', data: l.map((m) => m.month), ...ax}, yAxis: {type: 'value', name: '元', nameGap: 8, ...ax},
          series: [['基本電費', (m) => m.basic, col[0]], ['流動電費', (m) => m.energy, col[1]], ['超約附加費', (m) => m.over_cost || 0, t.LV.bad]].map(([n, fn, k]) => ({name: n, type: 'bar', stack: 'a', color: k, barMaxWidth: 36, itemStyle: {borderColor: t.card, borderWidth: stackBorder}, data: l.map(fn)}))}, t)}, {type: 'text', small: true, text: '由電表讀值試算，實際金額以台電帳單為準'}],
          table: {head: ['月份', '總度數', '基本電費', '流動電費', '功率因數調整', '超約附加費', '合計（元）'], rows: l.map((m) => [m.month, m.kwh, m.basic, m.energy, m.pf_adjust, m.over_cost, m.total])}};
      }},
    contract: {name: '需量與契約容量', cat: '分析', place: 'all', size: [6, 5], every: 600, opts: {}, fields: [],
      async data(o, g, c) {
        const t = th(), ax = axis(t), r = await g('cost?'), l = [...r.months].sort((a, b) => a.month < b.month ? -1 : 1), k = r.contract_kw, steps = l.some((m) => m.contract_kw !== k), top = Math.max(k || 0, ...l.map((m) => m.contract_kw || 0));
        if (!l.length) return noData();
        return {blocks: [{type: 'chart', option: chartBase({grid: {left: 58, right: 16, top: 30, bottom: 26}, tooltip: {axisPointer: {type: 'shadow'}, valueFormatter: num(0, 'kW')}, xAxis: {type: 'category', data: l.map((m) => m.month), ...ax}, yAxis: {type: 'value', name: 'kW', nameGap: 8, max: (v) => Math.ceil(Math.max(v.max, top) * 1.1), ...ax}, series: [{type: 'bar', name: '最高需量', color: c.colors(['total'])[0], barMaxWidth: 36, data: l.map((m) => ({value: m.max_kw, itemStyle: m.contract_kw && m.max_kw > m.contract_kw ? {color: t.LV.bad} : undefined})), markLine: steps ? undefined : limitLine(k, k ? `契約容量 ${nf(k)} kW` : '', t)},
          ...(steps ? [{type: 'line', name: '契約容量', step: 'middle', showSymbol: l.length < 3, symbol: 'circle', color: t.muted, lineStyle: {color: t.muted, type: 'dashed', width: 1.5}, data: l.map((m) => m.contract_kw)}] : [])]}, t)},
          {type: 'text', small: true, text: !k ? (steps ? '現在沒有契約容量，線照各月的設定' : '沒有設定契約容量') : r.advice ? `${steps ? '現在的' : ''}契約容量 ${nf(k)} kW，依過去需量試算建議 ${nf(r.advice.best_kw)} kW` : `契約容量 ${nf(k)} kW`}], table: {head: ['月份', '最高需量（kW）', '契約容量（kW）', '超約附加費（元）'], rows: l.map((m) => [m.month, m.max_kw, m.contract_kw, m.over_cost])}};
      }},
    forecast: {name: '用電預測', cat: '分析', place: 'keys', eng: true, size: [6, 5], every: 900, opts: {key: 'total'}, fields: [f.key],
      async data(o, g, c) {
        const t = th(), ax = axis(t), r = await g('forecast?key=' + encodeURIComponent(o.key || 'total'));
        if (!r.ready) return noData(r.why);
        const m = r.month_kwh, cl = c.colors(['now', 'base']), hist = r.history.slice(-14), side = {type: 'line', color: cl[1], silent: true, symbol: 'none', stack: 'range', stackStrategy: 'all', lineStyle: {opacity: 0}, tooltip: {show: false}};
        const allDays = [...hist.map((d) => d.day), ...r.days.map((d) => d.day)], lim = c.range ? {min: ms(c.range[0]), max: ms(c.range[1])} : {};
        const rows = r.days.filter((d) => !c.range || (d.day >= c.range[0] && d.day <= c.range[1]));
        return {blocks: [{type: 'cards', items: [{label: `${r.month} 整月預估`, value: kwh(m.total), unit: 'kWh', sub: `範圍 ${kwh(m.lo)} 到 ${kwh(m.hi)}`}, ...(r.month_kw ? [{label: '最高需量可能到', value: nf(r.month_kw.hi), unit: 'kW', level: r.month_kw.contract_kw && r.month_kw.hi > r.month_kw.contract_kw ? 'warn' : '', sub: r.month_kw.contract_kw ? `契約容量 ${nf(r.month_kw.contract_kw)} kW` : ''}] : [])]},
          {type: 'chart', option: chartBase({legend: legend({data: ['實際', '預測']}, t), grid: {left: 58, right: 16, top: 40, bottom: 26}, tooltip: {valueFormatter: num(0, 'kWh')}, xAxis: timeAxis(lim, t), yAxis: {type: 'value', name: 'kWh', nameGap: 8, ...ax}, series: [
            {...side, name: '最低可能', data: r.days.map((d) => [ms(d.day), d.lo])}, {...side, name: '最高可能', areaStyle: {opacity: .2}, data: r.days.map((d) => [ms(d.day), d.hi - d.lo])},
            {name: '實際', type: 'line', color: cl[0], showSymbol: false, data: hist.map((d) => [ms(d.day), d.kwh])}, {name: '預測', type: 'line', color: cl[1], showSymbol: false, data: r.days.map((d) => [ms(d.day), d.kwh])}]}, t)},
          {type: 'text', small: true, text: `過去回頭驗證平均差 ${nf(r.error * 100, 1)}%，${r.weather.days ? '已依氣溫調整' : '沒有考慮天氣'}`}],
          table: {head: ['日期', '預測用電（kWh）', '最低可能', '最高可能', '最高需量（kW）', '需量可能到'], rows: rows.map((d) => [toDate(d.day), d.kwh, d.lo, d.hi, d.kw ?? null, d.kw_hi ?? null])},
          meta: {bucket: DAY, kind: '用電量', bounds: allDays.length ? [allDays[0], allDays.at(-1) + DAY] : null}};
      }},
    chiller: {name: '空調效率', cat: '分析', place: 'all', size: [6, 5], every: 300, opts: {plant: '', days: 14}, fields: [{k: 'plant', t: 'text', n: '冰水系統代號（空白是第一套）', max: 40}, f.sel('days', '期間', [[7, '7 天'], [14, '14 天'], [30, '30 天'], [60, '60 天']])],
      async data(o, g, c) {
        const t = th(), ax = axis(t), r = (await g(`chiller?plant=${encodeURIComponent(o.plant || '')}&days=${o.days || 14}`)).report;
        if (!r) return noData('這個案場還沒有設定冰水系統');
        if (!r.total) return noData(r.warnings[0] || '這段期間沒有運轉資料');
        const m = r.total, lv = r.target && m.kw_rt > r.target * 1.05 ? 'warn' : '';
        return {blocks: [{type: 'cards', items: [{label: r.name + '，越低越省電', value: nf(m.kw_rt, 2), unit: 'kW/RT', level: lv, sub: r.target ? `目標 ${nf(r.target, 2)}` : ''}, {label: 'COP', value: nf(m.cop, 1), unit: ''}, {label: '平均溫差', value: nf(r.dt_c, 1), unit: '°C'}]},
          {type: 'chart', option: chartBase({grid: {left: 50, right: 16, top: 28, bottom: 26}, tooltip: {valueFormatter: num(3, 'kW/RT')}, xAxis: {type: 'category', data: r.days.map((d) => md(d.day)), ...ax}, yAxis: {type: 'value', scale: true, name: 'kW/RT', nameGap: 8, ...ax}, series: [{type: 'line', name: '主機效率', color: c.colors(['chiller'])[0], symbolSize: 7, data: r.days.map((d) => d.kw_rt), markLine: limitLine(r.target, `目標 ${r.target}`, t)}]}, t)}],
          table: {head: ['日期', '運轉時數', '主機用電（kWh）', '冷凍噸時（RTh）', 'kW/RT', 'COP'], rows: r.days.map((d) => [toDate(d.day), d.hours, d.kwh, d.rth, d.kw_rt, d.cop])}};
      }},
    saving: {name: '節能前後比較', cat: '分析', place: 'keys', size: [6, 5], every: 3600, opts: {key: 'total', temp: '', b0: '', b1: '', a0: '', a1: ''}, fields: [f.key, ...[['b0', '改善前，從'], ['b1', '改善前，到'], ['a0', '改善後，從'], ['a1', '改善後，到']].map(([k, n]) => ({k, t: 'date', n})), {k: 'temp', t: 'select', n: '扣除天氣影響', o: () => [['', '不扣除'], ...SITE.circuits.filter((x) => x.quantities.includes('temp_c')).map((x) => [x.id, x.name])]}],
      async data(o, g, c) {
        if (!o.b0 || !o.b1 || !o.a0 || !o.a1) return noData('請在設定選改善前後的日期');
        const t = th(), ax = axis(t), r = await g(`compare?key=${encodeURIComponent(o.key)}&temp=${encodeURIComponent(o.temp || '')}&b0=${fromDate(o.b0)}&b1=${fromDate(o.b1) + DAY}&a0=${fromDate(o.a0)}&a1=${fromDate(o.a1) + DAY}`);
        if (r.error) return noData(r.error);
        const up = r.saved_kwh < 0, sure = Math.abs(r.saved_kwh) > r.error_kwh, cl = c.colors(['now', 'base']);
        const lim = c.range ? {min: ms(c.range[0]), max: ms(c.range[1])} : {}, pts = r.points.filter((p) => !c.range || (p.day >= c.range[0] && p.day <= c.range[1]));
        return {blocks: [{type: 'cards', items: [{label: sure ? (up ? '用電增加' : '節省用電') : '看不出差異', value: kwh(Math.abs(r.saved_kwh)), unit: 'kWh', sub: `${nf(Math.abs(r.saved_ratio) * 100, 1)}%，誤差 ±${kwh(r.error_kwh)} kWh`, level: sure ? (up ? 'warn' : 'good') : ''}]},
          {type: 'chart', option: chartBase({legend: legend({}, t), grid: {left: 58, right: 16, top: 40, bottom: 26}, tooltip: {valueFormatter: num(0, 'kWh')}, xAxis: timeAxis(lim, t), yAxis: {type: 'value', name: 'kWh', nameGap: 8, scale: true, ...ax}, series: [['實際', 'kwh', cl[0]], ['依改善前推算', 'base', cl[1]]].map(([n, k, col]) => ({name: n, type: 'line', color: col, showSymbol: false, data: r.points.map((p) => [ms(p.day), p[k]])}))}, t)}],
          table: {head: ['日期', '期間', '實際（kWh）', '推算基準（kWh）'], rows: pts.map((p) => [toDate(p.day), p.after ? '改善後' : '改善前', p.kwh, p.base])},
          meta: {bucket: DAY, kind: '用電量', bounds: r.points.length ? [r.points[0].day, r.points.at(-1).day + DAY] : null}};
      }},

    note: {name: '文字備註', cat: '其他', place: 'none', size: [4, 3], every: 3600, opts: {text: ''}, fields: [{k: 'text', t: 'area', n: '內容', max: 4000}, f.sel('size', '字的大小', [['', '一般'], ['big', '大']])], async data(o) { return {blocks: [{type: 'text', text: o.text || '在設定裡輸入文字', big: o.size === 'big'}]}; }},
    clock: {name: '時鐘', cat: '其他', place: 'none', size: [3, 3], every: 5, opts: {}, fields: [], async data() { const t = nowS(), d = local(t); return {blocks: [{type: 'cards', items: [{label: `${toDate(t)} 星期${'日一二三四五六'[d.getUTCDay()]}`, value: hm(t), unit: '', sub: SITE.name}]}]}; }},
  };
  const a11y = (l) => l === 'info' ? '' : l;
  const CATS = [...new Set(Object.values(TYPES).map((t) => t.cat))];

  // ---------------------------------------------------------------- 區塊 → 畫面
  function html(b) {
    if (b.type === 'split') return `<div class="b-split">${html(b.left)}${html(b.right)}</div>`;
    if (b.type === 'cards') return `<div class="b-cards">${b.items.map((x) => `<div><span class="muted c-lbl">${esc(x.label)}</span><b class="${LVT[x.level] || ''}" ${!x.level && HEX.test(x.color) ? `style="color:${x.color}"` : ''}>${esc(x.value)} <small>${esc(x.unit)}</small></b>${x.sub ? `<span class="c-sub ${x.level && x.level !== 'good' ? LVT[x.level] : 'muted'}">${esc(x.sub)}</span>` : ''}</div>`).join('')}</div>`;
    if (b.type === 'bars') return `<div class="b-bars">${b.items.map((x) => `<div class="bar"><div><span>${esc(x.label)}</span><span>${esc(x.text)}</span></div><i style="width:${Math.max(0, Math.min(1, x.ratio)) * 100}%;background:${x.color}"></i></div>`).join('')}</div>`;
    if (b.type === 'table') return `<div class="b-table${b.stickyFirst ? ' sticky-first' : ''}"><table><thead><tr>${b.head.map((h, i) => `<th scope="col" class="${(b.right || []).includes(i) ? 'num' : ''}">${esc(h)}</th>`).join('')}</tr></thead><tbody>${b.rows.map((r, i) => `<tr class="${LVT[b.level && b.level(i)] || ''}">${r.map((v, j) => `<td class="${(b.right || []).includes(j) ? 'num' : ''} ${(b.wrap || []).includes(j) ? 'wrap' : ''}">${j === 0 && b.swatches && b.swatches[i] ? `<i class="b-dot" style="background:${b.swatches[i]}"></i>` : ''}${esc(v ?? '—')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
    if (b.type === 'lamps') return `<div class="b-lamps">${b.items.map((x) => `<div class="${x.state}"><i></i><span>${esc(x.name)}</span><small>${esc(x.text)}</small></div>`).join('')}</div>`;
    if (b.type === 'picture') return `<div class="b-pic"><div><img src="${esc(b.src)}" alt="底圖">${b.items.map((x, i) => `<span data-i="${i}" class="pin ${LVT[x.level] || ''}" style="left:${+x.x}%;top:${+x.y}%;${!x.level && HEX.test(x.color) ? `border-color:${x.color}` : ''}"><small>${esc(x.label)}</small>${x.level && x.level !== 'good' ? '⚠ ' : ''}${esc(x.text)}</span>`).join('')}</div></div>`;
    if (b.type === 'text') return `<p class="b-text ${b.small ? 'small' : ''} ${b.big ? 'big' : ''} ${b.center ? 'center' : ''} ${LVT[b.level] || ''}">${esc(b.text)}</p>`;
    return `<div class="b-fill">${b.type === 'paint' ? '<canvas></canvas>' : ''}</div>`;
  }
  const paint = (el, b) => { const cv = el.querySelector('canvas'), r = devicePixelRatio || 1, w = el.clientWidth, h = el.clientHeight; if (!w || !h) return; cv.width = w * r; cv.height = h * r; const x = cv.getContext('2d'); x.scale(r, r); b.paint(x, w, h); };
  // 一個畫好的小部件。同一種區塊組合就沿用原本的圖，更新時不閃
  class View {
    constructor(el, cfg, look, big = false, zoom = null, page = null, flip = null, asTable = null) { this.el = el; this.cfg = cfg; this.page = page; this.flip = flip; this.asTable = asTable != null ? !!asTable : defaultTable(cfg); this.actual = null; this.loaded = null; this.look = look; this.big = big; this.zoom = zoom; this.sig = ''; this.charts = []; this.detaches = []; this.run = 0; this.zbar = null; this.zin = null; this.onResize = null;
      this.ro = new ResizeObserver(() => { clearTimeout(this.rs); this.rs = setTimeout(() => { this.charts.forEach((c) => c && c.resize()); this.onResize?.(); if (this.model && (this.w !== el.clientWidth || this.h !== el.clientHeight)) this.load(true); }, 120); }); this.ro.observe(el); }
    window() { return windowOf(this.cfg, this.pageNow(), this.flip, this.zoom && this.zoom.zoomed ? this.zoom.range : null, nowS(), this.actual); }
    toggleTable() {
      if (!TABULAR.has(this.cfg.type)) return;
      this.asTable = !this.asTable;
      if (!this.model) return;
      if (!this.asTable && this.model.meta?.noChart) { this.sig = ''; this.load(true); return; }
      this.sig = '';
      this.draw(this.model);
    }
    async load(cached = false) {
      const t = TYPES[this.cfg.type], my = ++this.run, el = this.el;
      if (!t) { el.innerHTML = '<p class="b-text center">這個版本沒有這種部件</p>'; return; }
      if (t.eng && ME.user && ME.user.role === 'viewer') { el.innerHTML = '<p class="b-text center muted">這個部件只給工程人員看</p>'; return; }
      this.w = el.clientWidth; this.h = el.clientHeight;
      const range = this.zoom && this.zoom.zoomed ? this.zoom.range : null, pg = this.pageNow();
      const win = windowOf(this.cfg, pg, this.flip, range);
      const barH = (this.zoom && (this.big || this.zoom.zoomed) ? (this.zbar?.offsetHeight || 46) + 8 : 0) + (this.zoom && this.big ? (this.zin?.offsetHeight || 28) + 8 : 0);
      try {
        const m = await collect(this.cfg, (p) => get(p, cached ? 1e9 : 4000), {page: pg, win, asTable: this.asTable, w: Math.max(80, (this.w || 428) - 28), h: Math.max(80, (this.h || 256) - 16 - barH), big: this.big, range, colors: (ids) => this.look(ids, this.cfg), safe: !!this.look.isSafe?.(this.cfg), eight: () => this.look.eight?.(this.cfg) || Theme.extend(Theme.palette())});
        if (my !== this.run || !el.isConnected) return;
        if (!range) this.actual = m.meta?.actual || null;
        if (this.zoom && m.meta) {
          if (m.meta.bounds) { this.zoom.base = m.meta.bounds; this.zoom.minTime = m.meta.bounds[0]; this.zoom.maxTime = m.meta.bounds[1]; }
          if (m.meta.snap != null) this.zoom.snap = m.meta.snap;
          this.zoom.setMeta(m.meta.bucket, m.meta.note || '', m.meta.kind, m.meta.cells, m.meta.hint);
        }
        this.model = m; this.loaded = {page: pg, flip: this.flip ? {...this.flip} : null, range: range ? [...range] : null, actual: this.actual}; this.draw(m); this.err(''); this.el.classList.remove('loading'); this.at = nowS(); this.after?.(m);
      } catch (e) { if (my === this.run && el.isConnected) { this.el.classList.remove('loading'); if (!this.model) el.innerHTML = ''; this.err(e instanceof TypeError ? '連不到收集主機' : e.message); } }
    }
    pageNow() { return this.page && follows(this.cfg) ? this.page() : null; }
    // 換了期間：舊的圖不能留在新的期間底下
    renew() { this.run++; this.model = null; this.loaded = null; this.sig = ''; this.at = 0; return this.load(); }
    err(t) { let p = this.el.querySelector(':scope>.b-err'); if (!t) { if (p) p.remove(); return; } if (!p) { p = document.createElement('p'); p.className = 'b-err bad-t'; this.el.append(p); } p.textContent = '沒有更新：' + t; }
    draw(m) {
      const blocks = this.asTable && TABULAR.has(this.cfg.type) && !m.meta?.noChart ? toTableBlocks(this.cfg, m, {big: this.big}) : m.blocks;
      const sig = blocks.map((b) => b.type).join(), hasBar = !!this.zoom;
      if (sig !== this.sig || !blocks.some((b) => b.type === 'chart')) {
        const keep = [...this.el.querySelectorAll('.b-table,.b-lamps,.b-bars')].map((x) => [x.scrollTop, x.scrollLeft]);
        this.drop();
        this.el.innerHTML = (hasBar ? '<div class="zbar" hidden></div>' : '') + blocks.map(html).join('') + (hasBar && this.big ? '<div class="z-in"></div>' : '');
        this.sig = sig;
        if (hasBar) {
          this.zbar = this.el.firstElementChild;
          this.zoom.attachBar(this.zbar, {always: this.big, compact: !this.big});
          if (this.big) { this.zin = this.el.lastElementChild; this.zoom.attachInput(this.zin); }
        }
        [...this.el.querySelectorAll('.b-table,.b-lamps,.b-bars')].forEach((x, i) => { x.scrollTop = keep[i]?.[0] || 0; x.scrollLeft = keep[i]?.[1] || 0; });
      } else blocks.forEach((b, i) => { if (b.type !== 'chart') this.el.children[i + (hasBar ? 1 : 0)].outerHTML = html(b); });
      const off = hasBar ? 1 : 0;
      blocks.forEach((b, i) => {
        const x = this.el.children[i + off];
        if (b.type === 'chart') {
          const fresh = !this.charts[i];
          this.charts[i] ||= echarts.init(x, null, {renderer: 'canvas'});
          this.charts[i].resize();
          this.charts[i].setOption(b.option, true);
          if (this.zoom && fresh) {
            const ec = this.charts[i];
            this.detaches.push(Zoom.attachECharts(x, ec, this.zoom));
            if (this.big) {
              let dzT;
              const onDz = () => {
                clearTimeout(dzT);
                dzT = setTimeout(() => {
                  const dz = ec.getOption()?.dataZoom?.[0];
                  if (!dz || dz.startValue == null || dz.endValue == null) return;
                  const f = Math.round(dz.startValue / 1000 - SITE.utc_offset_h * 3600), t = Math.round(dz.endValue / 1000 - SITE.utc_offset_h * 3600);
                  const cur = this.zoom.range;
                  if (t > f && (Math.abs(f - cur[0]) > 5 || Math.abs(t - cur[1]) > 5)) this.zoom.set(f, t);
                }, 250);
              };
              ec.on('datazoom', onDz);
              this.detaches.push(() => { clearTimeout(dzT); ec.off('datazoom', onDz); });
            }
          }
        }
        if (b.type === 'paint') paint(x, b);
        if (b.type === 'split' && b.left && b.left.type === 'paint') paint(x.firstElementChild, b.left);
        if (b.type === 'cards' && x) {
          const n = Math.max(1, b.items.length), solo = blocks.length === 1;
          const hasSub = b.items.some((it) => it.sub);
          const availW = Math.max(100, (this.w || 300) - 28), availH = Math.max(60, (this.h || 180) - 16);
          const minCardW = solo ? (n > 2 ? 120 : 140) : 90;
          const cols = Math.min(n, Math.max(1, Math.floor((availW + 12) / (minCardW + 12)))), rows = Math.ceil(n / cols);
          const cw = availW / cols, ch = solo ? availH / rows : Math.min(availH * 0.42, 76) / rows;
          const maxLen = Math.max(4, ...b.items.map((it) => String(it.value ?? '').length + (it.unit ? Math.min(4, it.unit.length) * 0.55 : 0)));
          const overhead = hasSub ? 38 : 20;
          let sz = Math.round(Math.max(solo ? 18 : 16, Math.min(solo ? (this.big ? 76 : 48) : 26, Math.min(cw / (maxLen * 0.68 + 1.4), (ch - overhead) * 0.85))));
          x.classList.toggle('solo', solo);
          x.classList.remove('tight', 'no-sub');
          x.style.setProperty('--val-sz', sz + 'px');
          // 內容超出時先縮字級，還是放不下再收緊間距、收起次要說明
          const tall = () => x.scrollHeight > x.clientHeight + 1 || this.el.scrollHeight > this.el.clientHeight + 1;
          const wide = () => x.scrollWidth > x.clientWidth + 1;
          while (sz > 15 && (tall() || wide())) {
            sz -= 2;
            x.style.setProperty('--val-sz', sz + 'px');
          }
          if (tall()) x.classList.add('tight');
          if (tall()) x.classList.add('no-sub');
        }
      });
      // 若還有其他區塊（例如 chart + text + bars）撐出捲動，或小部件主動要求緊湊排版，套用緊湊模式
      this.el.classList.toggle('w-tight', !!m.meta?.tight || this.el.scrollHeight > this.el.clientHeight + 1);
      if (this.el.classList.contains('w-tight')) this.charts.forEach((c) => c && c.resize());
    }
    drop() { this.detaches.forEach((f) => f()); this.detaches = []; this.charts.forEach((c) => c && c.dispose()); this.charts = []; }
    close() { this.run++; this.ro.disconnect(); this.drop(); }
  }
  // 同一個網址幾秒內只問一次，部件再多也不會重複查
  const cache = new Map();
  function get(path, ttl) {
    const hit = cache.get(path), t = Date.now();
    if (hit && t - hit.t < ttl) return hit.p;
    const p = api(path); cache.set(path, {t, p}); p.catch(() => { if (cache.get(path)?.p === p) cache.delete(path); });
    if (cache.size > 200) for (const [k, v] of cache) if (t - v.t > 6e5) cache.delete(k);
    return p;
  }

  // ---------------------------------------------------------------- 下載
  function save(blob, name) { const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name.replace(/[\\/:*?"<>|]/g, '_'); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 60000); }
  const pageFile = (p) => { const d = (t) => toDate(t).replace(/-/g, ''), a = d(p.from), b = d(Math.max(p.from, p.to - 1)); return a === b ? a : `${a}-${b}`; };
  const fileName = (cfg, ext, range, page, flip = null, actual = null) => `${SITE.name}_${title(cfg)}_${placeText(cfg) ? shorten(placeText(cfg), 40) + '_' : ''}${windowOf(cfg, page, flip, range, nowS(), actual).file}.${ext}`;
  const title = (cfg) => cfg.title || (cfg.type === 'usage' && cfg.opts?.quantity ? useName(cfg.opts.quantity) : cfg.type === 'heat' && additive(heatPoint(cfg.opts)) ? '用電熱圖' : '') || (TYPES[cfg.type] || {name: '部件'}).name;
  const follows = (cfg) => !!TYPES[cfg.type]?.page && !cfg.opts?.own_time;
  // 小部件正在看的時間；全部經由 windowOf 統一決定
  const timeText = (cfg, page = null, flip = null, range = null, actual = null) => windowOf(cfg, page, flip, range, nowS(), actual).label;
  function spanText(cfg) {
    const o = {...(TYPES[cfg.type]?.opts || {}), ...(cfg.opts || {})};
    if (o.range) return '最近 ' + nameOf(SPANS, o.range);
    if (o.days === 'custom') return o.from && o.to ? (!Zoom.checkDays(o.from, o.to) ? Zoom.fmtDays(Zoom.dayOf(o.from), Zoom.dayOf(o.to) + DAY) : `${o.from} – ${o.to}`) : '自訂日期';
    if (o.days) return `最近 ${o.days} 天`;
    if (cfg.type === 'week') return '最近 7 天';
    if (cfg.type === 'usage') return `最近 ${o.n || 14} ${{hour: '小時', day: '天', month: '個月'}[o.bucket] || '天'}`;
    if (cfg.type === 'saving' && o.b0 && o.a1) return `${o.b0} – ${o.a1}`;
    if (cfg.type === 'compare') return {today: '今天和昨天', week: '本週和上週', month: '本月和上月'}[o.period];
    if (cfg.type === 'progress') return {today: '今天', week: '本週', month: '本月'}[o.period];
    if (o.period) return nameOf(PERIODS, o.period);
    if (cfg.type === 'alerts') return o.show === 'all' ? '最近 30 天' : '現在';
    if (['cost', 'contract'].includes(cfg.type)) return '各月份';
    if (cfg.type === 'forecast') return '本月和未來';
    if (cfg.type === 'issues') return '最近 24 小時';
    if (cfg.type === 'kpi') return '到現在';
    if (['number', 'gauge', 'table', 'phase', 'picture', 'demand', 'offline', 'lamps', 'clock'].includes(cfg.type)) return '現在';
    return '';
  }
  // 下載檔的說明多一列「位置」，離開畫面也知道是哪裡的數字
  const withPlace = (cfg, t) => { const p = placeText(cfg); return p ? {...t, notes: [['位置', p], ...(t.notes || [])]} : t; };
  function csv(cfg, m, range, page, flip = null, actual = null) {
    const cell = (v) => { if (v == null) return ''; if (typeof v === 'number') return String(v); const s = /^[=+\-@\t\r]/.test(v) ? "'" + v : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
    const T = withPlace(cfg, m.table), rows = [T.head, ...T.rows, ...(T.notes?.length ? [[], ...T.notes] : [])];
    save(new Blob(['\ufeff' + rows.map((r) => r.map(cell).join(',')).join('\r\n')], {type: 'text/csv'}), fileName(cfg, 'csv', range, page, flip, actual));
  }
  async function xlsx(cfg, m, range, page, flip = null, actual = null) {
    const r = await fetch('api/table.xlsx', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-EMS': '1'}, body: JSON.stringify({name: title(cfg), ...withPlace(cfg, m.table)})});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '下載失敗（' + r.status + '）');
    save(await r.blob(), fileName(cfg, 'xlsx', range, page, flip, actual));
  }
  const image = (src) => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => no(new Error('圖片讀不出來')); i.src = src; });
  // 重新畫一張固定大小的圖，不受畫面上部件大小影響；看表格時下載的也是表格
  async function png(cfg, look, range, page, flip = null, asTable = null) {
    const tk = th(), W = 1200, P = 32, w = W - P * 2, chartH = 520, pg = page && follows(cfg) ? page : null;
    const tblMode = asTable != null ? !!asTable : defaultTable(cfg);
    const win0 = windowOf(cfg, pg, flip, range);
    const m = await collect(cfg, (p) => get(p, 6e4), {page: pg, win: win0, asTable: tblMode, forPng: true, w, h: chartH, big: false, range, colors: (ids) => look(ids, cfg), safe: !!look.isSafe?.(cfg), eight: () => look.eight?.(cfg) || Theme.extend(Theme.palette())});
    const actual = m.meta?.actual || null, win = windowOf(cfg, pg, flip, range, nowS(), actual);
    const probe = document.createElement('canvas').getContext('2d'), font = (s, b) => `${b ? '700 ' : ''}${s}px ${FONT}`;
    const wrap = (s, max, ft) => { probe.font = ft; const out = []; for (const line of String(s ?? '—').split('\n')) { let cur = ''; for (const ch of line) { if (probe.measureText(cur + ch).width > max && cur) { out.push(cur); cur = ch; } else cur += ch; } out.push(cur); } return out; };
    const parts = [];
    const shownBlocks = tblMode && TABULAR.has(cfg.type) ? toTableBlocks(cfg, m, {big: false, forPng: true}) : m.blocks;
    const drawBlocks = shownBlocks.flatMap((b) => b.type === 'split' ? [b.left, b.right] : [b]);
    for (const b of drawBlocks) {
      if (b.type === 'chart') {
        const box = document.createElement('div'); box.style.cssText = `position:fixed;left:-9999px;width:${w}px;height:${chartH}px`; document.body.append(box);
        const c = echarts.init(box, null, {renderer: 'canvas', devicePixelRatio: 2}); c.setOption(b.option); const img = await image(c.getDataURL({type: 'png', pixelRatio: 2})); c.dispose(); box.remove();
        parts.push([chartH, (x, y) => x.drawImage(img, P, y, w, chartH)]);
      } else if (b.type === 'paint') parts.push([460, (x, y) => { x.save(); x.translate(P, y); b.paint(x, w, 460); x.restore(); }]);
      else if (b.type === 'picture') {
        const img = await image(b.src), h = Math.min(900, w * img.height / img.width), iw = h * img.width / img.height, x0 = P + (w - iw) / 2;
        parts.push([h, (x, y) => { x.drawImage(img, x0, y, iw, h); b.items.forEach((k) => { x.font = font(17, 1); const text = `${k.label} ${k.text}`, tw = x.measureText(text).width + 18, cx = x0 + iw * k.x / 100, cy = y + h * k.y / 100; x.fillStyle = tk.pinBg; x.fillRect(cx - tw / 2, cy - 15, tw, 30); x.strokeStyle = tk.LV[k.level] || (HEX.test(k.color) ? k.color : tk.c1); x.strokeRect(cx - tw / 2, cy - 15, tw, 30); x.fillStyle = tk.LV[k.level] || tk.ink; x.textAlign = 'center'; x.fillText(text, cx, cy + 6); }); }]);
      } else if (b.type === 'cards') {
        const n = Math.min(4, b.items.length) || 1, cw = w / n;
        parts.push([Math.ceil(b.items.length / n) * 118, (x, y) => b.items.forEach((k, i) => { const cx = P + (i % n) * cw, cy = y + Math.floor(i / n) * 118; x.textAlign = 'left'; x.fillStyle = tk.muted; x.font = font(17); x.fillText(k.label, cx, cy + 18, cw - 12); x.fillStyle = tk.LV[k.level] || (HEX.test(k.color) ? k.color : tk.ink); x.font = font(42, 1); x.fillText(k.value, cx, cy + 62); const vw = x.measureText(k.value).width; x.fillStyle = tk.muted; x.font = font(19); x.fillText(k.unit, cx + vw + 8, cy + 62); x.font = font(16); x.fillText(k.sub || '', cx, cy + 90, cw - 12); })]);
      } else if (b.type === 'bars') parts.push([b.items.length * 48, (x, y) => b.items.forEach((k, i) => { const cy = y + i * 48; x.font = font(17); x.fillStyle = tk.ink; x.textAlign = 'left'; x.fillText(k.label, P, cy + 18, w * .6); x.textAlign = 'right'; x.fillText(k.text, P + w, cy + 18); x.fillStyle = k.color; x.fillRect(P, cy + 26, Math.max(2, w * k.ratio), 12); })]);
      else if (b.type === 'lamps') parts.push([Math.ceil(b.items.length / 4) * 34, (x, y) => b.items.forEach((k, i) => { const cx = P + (i % 4) * w / 4, cy = y + Math.floor(i / 4) * 34; x.beginPath(); x.arc(cx + 7, cy + 12, 6, 0, 7); x.fillStyle = {on: tk.lampOn, off: tk.lampOff, none: tk.LV.warn}[k.state]; x.fill(); x.fillStyle = tk.ink; x.font = font(16); x.textAlign = 'left'; x.fillText(`${k.name}　${k.text}`, cx + 20, cy + 18, w / 4 - 26); })]);
      else if (b.type === 'table') {
        const total = b.totalRows ?? b.rows.length;
        const rows = b.rows.slice(0, 40), ft = font(16), len = b.head.map((h, j) => { probe.font = ft; return Math.min(360, Math.max(60, ...[h, ...rows.map((r) => r[j])].map((v) => probe.measureText(String(v ?? '—')).width + 22))); }), k = w / len.reduce((a, v) => a + v, 0), ws = len.map((v) => v * k), all = [b.head, ...rows].map((r) => r.map((v, j) => wrap(v, ws[j] - 16, ft))), hs = all.map((r) => Math.max(...r.map((c) => c.length)) * 22 + 12);
        parts.push([hs.reduce((a, v) => a + v, 0) + (total > 40 ? 28 : 0), (x, y) => { let cy = y; all.forEach((r, i) => { let cx = P; r.forEach((ls, j) => { const rt = (b.right || []).includes(j); x.textAlign = rt ? 'right' : 'left'; x.font = ft; x.fillStyle = i ? tk.LV[b.level && b.level(i - 1)] || tk.ink : tk.muted; ls.forEach((s, n) => x.fillText(s, rt ? cx + ws[j] - 10 : cx, cy + 22 + n * 22)); cx += ws[j]; }); cy += hs[i]; x.fillStyle = tk.line; x.fillRect(P, cy - 1, w, 1); }); if (total > 40) { x.fillStyle = tk.muted; x.textAlign = 'left'; x.fillText(`另有 ${nf(total - 40)} 列，請下載 Excel`, P, cy + 20); } }]);
      } else if (b.type === 'text') { const s = b.small ? 16 : b.big ? 32 : 20, ls = wrap(b.text, w, font(s)); parts.push([ls.length * s * 1.5 + 6, (x, y) => { x.font = font(s); x.fillStyle = tk.LV[b.level] || (b.small ? tk.muted : tk.ink); x.textAlign = 'left'; ls.forEach((l, i) => x.fillText(l, P, y + s * 1.2 + i * s * 1.5)); }]); }
    }
    const H = 92 + parts.reduce((a, p) => a + p[0] + 14, 0) + 16, cv = document.createElement('canvas'), x = cv.getContext('2d'), r = H > 4000 ? 1 : 2;
    cv.width = W * r; cv.height = H * r; x.scale(r, r); x.fillStyle = tk.card; x.fillRect(0, 0, W, H);
    x.fillStyle = tk.ink; x.font = font(26, 1); x.fillText(title(cfg), P, 44, w); x.fillStyle = tk.muted; x.font = font(15); x.fillText(`${SITE.name}　${placeText(cfg) ? shorten(placeText(cfg), 60) + '　' : ''}${win.png}${SITE.demo ? '　試用模式，模擬資料' : ''}`, P, 70, w);
    let y = 92; parts.forEach(([h, fn]) => { x.save(); fn(x, y); x.restore(); y += h + 14; });
    save(await new Promise((ok) => cv.toBlob(ok, 'image/png')), fileName(cfg, 'png', range, page, flip, actual));
  }
  return {TYPES, CATS, PALETTES, STYLES, AGGS, HEX, SEC, ZOOMABLE, LINES, TABULAR, TIME_DESC, defaultTable, formatTableBlock, toTableBlocks, View, title, spanText, timeText, follows, setWhere, remap, movable, placeOf, placeText, placeName, collect, windowOf, flipInfo, stepFlip, slots, csv, xlsx, png, get, srcOf, srcName, group, additive, stackable, identity, Q, pointName, soleName, heatPoint, mixStyle, mixSlot, mixSlots, mixColors, mixSides, mixUnits, mixSetUnit, mixFollow, kindOf};
})();
