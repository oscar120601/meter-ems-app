'use strict';
// 共用時間範圍與圖表框選放大：範圍計算、歷程、外部範圍（供整頁時間接上）、工具列與 uPlot／ECharts 共用互動層
const Zoom = (() => {
  const MIN_SPAN = 300;
  const MAX_SPAN = 366 * 86400;
  const DRAG_PX = 8;
  const MAX_HIST = 30;

  const p2 = (n) => String(n).padStart(2, '0');
  const tzOff = () => (typeof SITE !== 'undefined' && SITE ? SITE.utc_offset_h * 3600 : 8 * 3600);
  const toLocal = (t, off = tzOff()) => new Date((t + off) * 1000);
  const fmtMD = (t, off = tzOff()) => { const d = toLocal(t, off); return `${d.getUTCMonth() + 1}/${d.getUTCDate()}`; };
  const fmtHM = (t, off = tzOff()) => { const d = toLocal(t, off); return `${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}`; };
  const fmtFull = (t, off = tzOff()) => `${fmtMD(t, off)} ${fmtHM(t, off)}`;
  const fmtInput = (t, off = tzOff()) => {
    const d = toLocal(t, off);
    return `${d.getUTCFullYear()}-${p2(d.getUTCMonth() + 1)}-${p2(d.getUTCDate())}T${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}`;
  };
  const parseInput = (s, off = tzOff()) => {
    if (!s) return NaN;
    const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(s.trim());
    if (!m) return NaN;
    return Math.floor(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0)) / 1000) - off;
  };
  const fmtRange = (f, t, daily = false, off = tzOff(), now = Math.floor(Date.now() / 1000)) => {
    if (daily) return fmtDays(f, t, now, off);
    const d1 = toLocal(f, off), d2 = toLocal(t, off), y = toLocal(now, off).getUTCFullYear();
    const far = d1.getUTCFullYear() !== y || d2.getUTCFullYear() !== y;
    const day = (d) => `${far ? d.getUTCFullYear() + '/' : ''}${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
    const a = day(d1), b = day(d2);
    return `${a} ${fmtHM(f, off)} – ${a === b ? fmtHM(t, off) : `${b} ${fmtHM(t, off)}`}`;
  };
  const fmtFileSpan = (f, t, off = tzOff()) => {
    const d1 = toLocal(f, off), d2 = toLocal(t, off);
    const ymd = (d) => `${d.getUTCFullYear()}${p2(d.getUTCMonth() + 1)}${p2(d.getUTCDate())}`;
    const hm = (d) => `${p2(d.getUTCHours())}${p2(d.getUTCMinutes())}`;
    const a = ymd(d1), b = ymd(d2);
    return a === b ? `${a}_${hm(d1)}-${hm(d2)}` : `${a}_${hm(d1)}-${b}_${hm(d2)}`;
  };
  const fmtBucket = (b, kind = '平均') => !b ? '' : b >= 86400 ? `每天${kind}` : b >= 3600 ? `每 ${b / 3600} 小時${kind}` : `每 ${b / 60} 分鐘${kind}`;

  // ---------------------------------------------------------------- 整頁時間：代號或「起日~迄日」換成實際起訖
  const D = 86400;
  const PAGE_NAMES = {today: '今天', yesterday: '昨天', '7d': '最近 7 天', '30d': '最近 30 天', month: '本月', last_month: '上個月'};
  const dayOf = (s, off = tzOff()) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
    if (!m) return NaN;
    const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
    return d.toISOString().slice(0, 10) === s ? d.getTime() / 1000 - off : NaN;
  };
  const isoDay = (t, off = tzOff()) => toLocal(t, off).toISOString().slice(0, 10);
  // 日期有問題時回傳白話說明，沒問題回傳空字串
  function checkDays(a, b, now = Math.floor(Date.now() / 1000), off = tzOff()) {
    const f = dayOf(a, off), t = dayOf(b, off), today = Math.floor((now + off) / D) * D - off;
    if (!Number.isFinite(f) || !Number.isFinite(t)) return '請選開始和結束日期';
    if (f > t) return '開始日期要在結束日期之前';
    if (t > today) return '結束日期最晚只能選今天';
    if (t + D - f > 366 * D) return '期間最長 366 天';
    return '';
  }
  // from、to 是現在有資料的範圍；end 是這個期間真正的結尾；fixed 表示已經過完，不會再變
  function pageRange(span, now = Math.floor(Date.now() / 1000), off = tzOff()) {
    if (!span) return null;
    const d0 = Math.floor((now + off) / D) * D - off;
    const m0 = (t) => { const d = toLocal(t, off); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1) / 1000 - off; };
    const month = m0(now), next = m0(month + 40 * D);
    let r = {today: [d0, d0 + D], yesterday: [d0 - D, d0], '7d': [d0 - 6 * D, d0 + D], '30d': [d0 - 29 * D, d0 + D], month: [month, next], last_month: [m0(month - 1), month]}[span];
    const custom = !r;
    if (custom) {
      const [a, b] = span.split('~');
      if (checkDays(a, b, now, off)) return null;
      r = [dayOf(a, off), dayOf(b, off) + D];
    }
    const [from, end] = r, to = Math.min(end, now);
    return {span, from, to, end, custom, fixed: custom && end <= now, label: fmtDays(from, to, now, off), name: custom ? fmtDays(from, to, now, off) : PAGE_NAMES[span]};
  }
  // 只寫日期；不是今年的加上年份
  function fmtDays(f, t, now = Math.floor(Date.now() / 1000), off = tzOff()) {
    const a = toLocal(f, off), b = toLocal(Math.max(f, t - 1), off), y = toLocal(now, off).getUTCFullYear(), far = a.getUTCFullYear() !== y || b.getUTCFullYear() !== y;
    const one = (d) => `${far ? d.getUTCFullYear() + '/' : ''}${d.getUTCMonth() + 1}/${d.getUTCDate()}`;
    return one(a) === one(b) ? one(a) : `${one(a)}–${one(b)}`;
  }

  // ---------------------------------------------------------------- 翻期間（P0：不碰畫面，只用案場時區）
  const month0 = (t, off = tzOff()) => { const d = toLocal(t, off); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1) / 1000 - off; };
  const addMonths = (m, dm, off = tzOff()) => { const d = toLocal(m, off); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + dm, 1) / 1000 - off; };
  function spanHint(span, now = Math.floor(Date.now() / 1000), off = tzOff()) {
    if (span === 'month' || span === 'last_month') return 'month';
    if (['today', 'yesterday', '7d', '30d'].includes(span)) return 'days';
    if (typeof span === 'string' && span.includes('~')) {
      const [s1, s2] = span.split('~'), a = dayOf(s1, off), t = dayOf(s2, off);
      if (Number.isFinite(a) && Number.isFinite(t) && t >= a) {
        const b = t + D, d0 = Math.floor((now + off) / D) * D - off, curM = month0(now, off);
        const mtd = a === curM && b === d0 + D && b - a > D;
        return isFullMonth(a, b, off) || mtd ? 'month' : 'days';
      }
    }
    return '';
  }
  const isFullMonth = (a, b, off = tzOff()) => a === month0(a, off) && b === addMonths(a, 1, off);
  const canFlipNext = (span, now = Math.floor(Date.now() / 1000), off = tzOff()) => {
    const r = pageRange(span, now, off);
    if (!r) return false;
    const d0 = Math.floor((now + off) / D) * D - off;
    return r.end < d0 + D;
  };
  // 整頁時間與日曆期間翻一期（dir = -1 往前、+1 往後）；前後緊接不重疊也不漏，停在最新一期等於預設選項或回到原選項時換回代號
  function flipSpan(span, dir, now = Math.floor(Date.now() / 1000), off = tzOff(), hint = '', base = '') {
    const r = pageRange(span, now, off);
    if (!r || (dir !== -1 && dir !== 1)) return null;
    const d0 = Math.floor((now + off) / D) * D - off, curM = month0(now, off);
    const a = r.from, b = r.end;
    const mtd = a === curM && b === d0 + D && b - a > D;
    const byMonth = hint === 'month' || (hint !== 'days' && (span === 'month' || span === 'last_month' || (r.custom && (isFullMonth(a, b, off) || mtd))));
    if (byMonth) {
      const nm = addMonths(month0(a, off), dir, off);
      if (nm >= curM) return 'month';
      const nmEnd = addMonths(nm, 1, off);
      if (base) { const rb = pageRange(base, now, off); if (rb && rb.from === nm && rb.end === nmEnd) return base; }
      return `${isoDay(nm, off)}~${isoDay(nmEnd - D, off)}`;
    }
    const days = Math.max(1, Math.round((b - a) / D));
    let na = a + dir * days * D, nb = b + dir * days * D;
    if (nb >= d0 + D) {
      nb = d0 + D; na = nb - days * D;
      if (days === 1) return 'today';
      if (days === 7) return '7d';
      if (days === 30) return '30d';
    }
    if (base) { const rb = pageRange(base, now, off); if (rb && rb.from === na && rb.end === nb) return base; }
    return `${isoDay(na, off)}~${isoDay(nb - D, off)}`;
  }
  // 趨勢圖、綜合圖、散佈圖、分布圖：精確到分鐘的固定長度翻期；回到最新或原開始時間回傳 null（恢復自動更新）
  function flipRange(cur, spanSec, dir, now = Math.floor(Date.now() / 1000), anchor = null) {
    if (!spanSec || (dir !== -1 && dir !== 1)) return cur || null;
    const mNow = Math.floor(now / 60) * 60;
    const [a, b] = cur || [mNow - spanSec, mNow];
    const na = a + dir * spanSec, nb = b + dir * spanSec;
    const cap = anchor != null ? Math.min(mNow, anchor) : mNow;
    if (dir > 0 && nb >= cap) return null;
    return [na, nb];
  }
  // 用電量「看 n 格」翻期：維持使用者設定的格子大小；每月超過 12 格不能翻（伺服器上限 366 天）
  function flipUsage(cur, bucket, n, dir, now = Math.floor(Date.now() / 1000), off = tzOff()) {
    const cnt = Math.min(60, Math.max(2, +n || 14));
    if (bucket === 'month' && cnt > 12) return {disabled: true, why: '超過 12 個月不能翻頁'};
    if (dir !== -1 && dir !== 1) return cur || null;
    if (bucket === 'month') {
      const curM = month0(now, off), end0 = addMonths(curM, 1, off), from0 = addMonths(curM, -(cnt - 1), off);
      const [a, b] = cur || [from0, end0];
      const na = addMonths(a, dir * cnt, off), nb = addMonths(b, dir * cnt, off);
      return dir > 0 && nb >= end0 ? null : [na, nb];
    }
    const unit = bucket === 'hour' ? 3600 : D;
    const cur0 = Math.floor((now + off) / unit) * unit - off, end0 = cur0 + unit, from0 = end0 - cnt * unit;
    const [a, b] = cur || [from0, end0];
    const na = a + dir * cnt * unit, nb = b + dir * cnt * unit;
    return dir > 0 && nb >= end0 ? null : [na, nb];
  }
  // 熱圖最近 n 天翻期；回到最新回傳 null
  function flipDays(cur, n, dir, now = Math.floor(Date.now() / 1000), off = tzOff()) {
    const days = Math.min(62, Math.max(1, +n || 14));
    if (dir !== -1 && dir !== 1) return cur || null;
    const d0 = Math.floor((now + off) / D) * D - off, end0 = d0 + D, from0 = end0 - days * D;
    let a = from0, b = end0;
    if (cur) {
      const [s1, s2] = cur.split('~'), f = dayOf(s1, off), t = dayOf(s2, off);
      if (Number.isFinite(f) && Number.isFinite(t)) { a = f; b = t + D; }
    }
    const na = a + dir * days * D, nb = b + dir * days * D;
    return dir > 0 && nb >= end0 ? null : `${isoDay(na, off)}~${isoDay(nb - D, off)}`;
  }

  // ---------------------------------------------------------------- 純函式：範圍計算與貼齊
  function clampRange(from, to, opts = {}) {
    let f = Number(from), t = Number(to);
    if (!Number.isFinite(f) || !Number.isFinite(t)) return null;
    if (f > t) [f, t] = [t, f];
    const now = opts.now ?? Math.floor(Date.now() / 1000);
    const snap = Math.max(0, Number(opts.snap) || 0);
    const off = opts.offsetSec ?? tzOff();
    const minSpan = Math.max(snap || 0, opts.minSpan ?? MIN_SPAN);
    const maxSpan = Math.max(minSpan, opts.maxSpan ?? MAX_SPAN);
    const maxTime = opts.maxTime !== undefined ? opts.maxTime : now;
    const minTime = opts.minTime !== undefined ? opts.minTime : null;

    if (snap > 0) {
      f = Math.floor((f + off) / snap) * snap - off;
      t = Math.ceil((t + off) / snap) * snap - off;
      if (t - f < minSpan) t = f + minSpan;
    }
    let span = t - f;
    if (span < minSpan) {
      const mid = (f + t) / 2;
      f = mid - minSpan / 2;
      t = mid + minSpan / 2;
      if (snap > 0) {
        f = Math.floor((f + off) / snap) * snap - off;
        t = f + Math.ceil(minSpan / snap) * snap;
      }
      span = t - f;
    }
    if (span > maxSpan) {
      const mid = (f + t) / 2;
      f = mid - maxSpan / 2;
      t = mid + maxSpan / 2;
      span = maxSpan;
    }
    if (maxTime != null && t > maxTime) {
      const cap = snap > 0 ? Math.ceil((maxTime + off) / snap) * snap - off : maxTime;
      if (t > cap) { t = cap; f = t - span; }
    }
    if (minTime != null && f < minTime) {
      const flr = snap > 0 ? Math.floor((minTime + off) / snap) * snap - off : minTime;
      if (f < flr) { f = flr; t = f + span; }
    }
    if (maxTime != null && t > maxTime && !snap) t = maxTime;
    if (minTime != null && f < minTime && !snap) f = minTime;
    if (t <= f) t = f + minSpan;
    return [Math.round(f), Math.round(t)];
  }

  function stepZoom(range, factor, opts = {}) {
    const [f, t] = range, mid = (f + t) / 2, half = (t - f) * factor / 2;
    return clampRange(mid - half, mid + half, opts);
  }

  function stepPan(range, fraction, opts = {}) {
    const [f, t] = range, d = (t - f) * fraction;
    return clampRange(f + d, t + d, opts);
  }

  class History {
    constructor(max = MAX_HIST) {
      this.max = max;
      this.current = null;
      this.stack = [];
    }
    push(range) {
      if (!range) return false;
      if (this.current && this.current[0] === range[0] && this.current[1] === range[1]) return false;
      this.stack.push(this.current ? [...this.current] : null);
      if (this.stack.length > this.max) this.stack.shift();
      this.current = [...range];
      return true;
    }
    back() {
      if (!this.stack.length) {
        if (!this.current) return false;
        this.current = null;
        return true;
      }
      this.current = this.stack.pop();
      return true;
    }
    clear() {
      if (this.current === null && !this.stack.length) return false;
      this.current = null;
      this.stack = [];
      return true;
    }
  }

  // ---------------------------------------------------------------- 共用 View（支援多圖聯動與外部範圍）
  const activeViews = new Set();

  class View {
    constructor(opts = {}) {
      this.span = opts.span ?? 86400;
      this.base = opts.base ?? null;           // 圖表自己的預設範圍（例如總覽的今天 00:00–24:00）
      this.outer = opts.outer ?? null;         // 外面給的範圍（任務單 F 整頁時間接這裡）：() => [f, t] 或 [f, t]
      this.fixed = !!opts.fixed;               // true 表示固定區間，沒有「即時」
      this.minSpan = opts.minSpan ?? MIN_SPAN;
      this.cells = 0;                          // 至少要看得到幾秒（兩格）；0 表示只看 minSpan
      this.cellHint = '';
      this.tip = '';
      this.tipFor = [];
      this.maxSpan = opts.maxSpan ?? MAX_SPAN;
      this.minTime = opts.minTime ?? null;
      this.maxTime = opts.maxTime ?? undefined;
      this.snap = opts.snap ?? 0;
      this.daily = !!opts.daily;
      this.group = opts.group ?? null;
      this.linked = opts.linked ?? null;       // () => boolean
      this.bucket = opts.bucket ?? 0;
      this.kind = opts.kind ?? '平均';
      this.note = opts.note ?? '';
      this.history = new History();
      this.listeners = new Set();
      this.bars = new Set();
      this.inputs = new Set();
      this.hosts = new Set();
      if (opts.onChange) this.listeners.add(opts.onChange);
      activeViews.add(this);
    }
    get zoomed() { return this.history.current !== null; }
    baseRange() {
      const out = typeof this.outer === 'function' ? this.outer() : this.outer;
      if (Array.isArray(out) && out.length === 2) return [Math.round(out[0]), Math.round(out[1])];
      const own = typeof this.base === 'function' ? this.base() : this.base;
      if (Array.isArray(own) && own.length === 2) return [Math.round(own[0]), Math.round(own[1])];
      const now = Math.floor(Date.now() / 1000);
      return [now - this.span, now];
    }
    get range() { return this.history.current || this.baseRange(); }
    bounds() {
      const now = Math.floor(Date.now() / 1000);
      const minT = typeof this.minTime === 'function' ? this.minTime() : this.minTime;
      const maxT = typeof this.maxTime === 'function' ? this.maxTime() : (this.maxTime === undefined ? now : this.maxTime);
      const cur = this.range[1] - this.range[0], minSpan = this.cells > this.minSpan ? Math.max(this.minSpan, Math.min(this.cells, cur)) : this.minSpan;
      return {now, minSpan, maxSpan: this.maxSpan, minTime: minT, maxTime: maxT, snap: this.snap, offsetSec: tzOff()};
    }
    peers() {
      if (!this.group || !(this.linked ? this.linked() : true)) return [this];
      return [...activeViews].filter((v) => v.group === this.group);
    }
    setOuter(outer, fixed = false) {
      this.outer = outer;
      this.fixed = !!fixed;
      this.history.clear();
      this.notify('outer');
    }
    setMeta(bucket, note = '', kind, cells = 0, hint = '') {
      this.cells = cells || 0;
      this.cellHint = hint || '';
      this.bucket = bucket || 0;
      this.note = note || '';
      if (kind !== undefined) this.kind = kind || '平均';
      this.syncUI();
    }
    // 提示只對當時那一段有效：換期間、換間隔、還原之後就不再顯示
    where() { return [this.history.current, this.span, this.cells, this.outer]; }
    get told() { const now = this.where(); return this.tip && this.tipFor.every((x, i) => x === now[i]) ? this.tip : ''; }
    // 放大到不滿兩格就停住，並說明原因
    stuck(span) {
      const short = this.cells > this.minSpan && span < this.cells - 1;
      this.tip = short ? this.cellHint : '';
      if (!short || this.range[1] - this.range[0] > this.cells) return false;
      this.tipFor = this.where();
      this.notify('limit');
      return true;
    }
    set(from, to, span = Math.abs(to - from)) {
      const r = clampRange(from, to, this.bounds());
      if (!r || this.stuck(span)) return;
      this.peers().forEach((v) => {
        const vr = v === this ? r : clampRange(r[0], r[1], v.bounds());
        if (!vr) return;
        const b = v.baseRange();
        const sameBase = Math.abs(vr[0] - b[0]) <= 1 && Math.abs(vr[1] - b[1]) <= 1;
        if (!v.zoomed && sameBase) return;
        if (v.fixed && v.zoomed && sameBase) { if (v.history.clear()) v.notify('clear'); return; }
        if (v.history.push(vr)) { if (v === this) v.tipFor = v.where(); v.notify('set'); }
      });
    }
    zoom(factor) {
      const r = stepZoom(this.range, factor, this.bounds());
      if (r) this.set(r[0], r[1], (this.range[1] - this.range[0]) * factor);
    }
    pan(fraction) {
      const r = stepPan(this.range, fraction, this.bounds());
      if (r) this.set(r[0], r[1], Infinity);
    }
    back() {
      this.peers().forEach((v) => { if (v.history.back()) v.notify('back'); });
    }
    clear() {
      this.peers().forEach((v) => { if (v.history.clear()) v.notify('clear'); });
    }
    on(fn) { this.listeners.add(fn); return () => this.listeners.delete(fn); }
    notify(reason) {
      this.syncUI();
      this.listeners.forEach((fn) => fn(this, reason));
    }
    syncUI() {
      this.bars.forEach((b) => this.renderBar(b));
      this.inputs.forEach((box) => this.syncInput(box));
    }
    attachBar(el, opts = {}) {
      if (opts.always) el.dataset.always = '1';
      if (opts.compact) el.dataset.compact = '1';
      this.bars.add(el);
      this.renderBar(el);
    }
    renderBar(el) {
      if (!el.isConnected) { this.bars.delete(el); return; }
      const z = this.zoomed, always = el.dataset.always === '1', compact = el.dataset.compact === '1';
      el.hidden = !z && !always && !this.told;
      if (el.hidden) return;
      const [f, t] = this.range, btxt = fmtBucket(this.bucket, this.kind);
      const focused = el.contains(document.activeElement) ? document.activeElement.dataset.z : '';
      const info = `${fmtRange(f, t, this.daily)}${btxt ? '，' + btxt : ''}${this.note ? '（' + this.note + '）' : ''}`;
      const btns = [['＋', 'in', '放大'], ['－', 'out', '縮小'], ['←', 'l', '往前看'], ['→', 'r', '往後看']]
        .map(([ch, a, l]) => `<button type="button" data-z="${a}" aria-label="${l}" title="${l}">${ch}</button>`).join('');
      const hasOuter = !!this.outer;
      const resetText = this.fixed || hasOuter ? '還原' : (compact ? '回到即時' : '還原，回到即時');
      const tail = z
        ? `${this.fixed || hasOuter ? '' : '<span class="z-pause">已暫停跟隨</span>'}<button type="button" data-z="b">上一步</button><button type="button" class="z-reset" data-z="c">${resetText}</button>`
        : `<span class="muted z-live">${this.fixed ? '固定區間' : hasOuter ? '跟著整頁時間' : '即時更新中'}</span>`;
      el.innerHTML = `<b title="${esc(info)}">${esc(info)}</b><span class="z-btns">${btns}${tail}</span>${this.told ? `<span class="warn-t z-tip" role="status">${esc(this.told)}</span>` : ''}`;
      if (focused) el.querySelector(`[data-z="${focused}"]`)?.focus();
      el.onclick = (e) => {
        const b = e.target.closest('[data-z]');
        if (!b) return;
        const a = b.dataset.z;
        if (a === 'in') this.zoom(0.5);
        else if (a === 'out') this.zoom(2);
        else if (a === 'l') this.pan(-0.5);
        else if (a === 'r') this.pan(0.5);
        else if (a === 'b') this.back();
        else if (a === 'c') this.clear();
      };
    }
    attachInput(el) {
      el.innerHTML = `<details class="z-input"><summary>直接輸入時間範圍</summary><form class="tools"><label>從<input type="datetime-local" name="from" required></label><label>到<input type="datetime-local" name="to" required></label><button type="submit" class="main">套用</button><span class="bad-t" role="status"></span></form></details>`;
      const form = el.querySelector('form'), msg = el.querySelector('[role=status]');
      form.onsubmit = (e) => {
        e.preventDefault();
        const f = parseInput(form.elements.from.value), t = parseInput(form.elements.to.value);
        if (!Number.isFinite(f) || !Number.isFinite(t) || t <= f) {
          msg.textContent = '「從」要比「到」早';
          return;
        }
        msg.textContent = '';
        this.set(f, t);
      };
      this.inputs.add(el);
      this.syncInput(el);
    }
    syncInput(el) {
      if (!el.isConnected) { this.inputs.delete(el); return; }
      const form = el.querySelector('form');
      if (!form || form.contains(document.activeElement)) return;
      const [f, t] = this.range;
      form.elements.from.value = fmtInput(f);
      form.elements.to.value = fmtInput(t);
    }
    close() {
      activeViews.delete(this);
      this.listeners.clear();
      this.bars.clear();
      this.inputs.clear();
      this.hosts.clear();
    }
  }

  // 全域 Esc：沒開對話框時，還原滑鼠或焦點所在的放大圖（或目前頁面上放大中的圖）
  addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || document.querySelector('dialog[open]')) return;
    const zoomed = [...activeViews].filter((v) => v.zoomed);
    if (!zoomed.length) return;
    const hit = zoomed.find((v) => [...v.hosts].some((h) => h === document.activeElement || h.contains(document.activeElement) || h.matches(':hover')));
    (hit || zoomed[0]).clear();
  });

  // ---------------------------------------------------------------- 共用互動層（滑鼠框選、Shift 平移、兩指縮放、鍵盤）
  function attachOverlay(el, {getBox, xToTime, view, onDblClick, disabled}) {
    if (disabled) return () => {};
    el.classList.add('z-host');
    if (el.tabIndex < 0) el.tabIndex = 0;
    const sel = document.createElement('div');
    sel.className = 'z-sel';
    sel.hidden = true;
    sel.innerHTML = '<span></span>';
    el.append(sel);
    view.hosts.add(el);

    const pts = new Map();
    let g = null;
    const relX = (e) => e.clientX - el.getBoundingClientRect().left;
    const relY = (e) => e.clientY - el.getBoundingClientRect().top;
    const clampX = (x, b) => Math.min(b.left + b.width, Math.max(b.left, x));
    const showSel = (a, b, box, label) => {
      sel.hidden = false;
      sel.style.left = a + 'px';
      sel.style.top = box.top + 'px';
      sel.style.width = Math.max(1, b - a) + 'px';
      sel.style.height = box.height + 'px';
      sel.firstChild.textContent = label;
    };
    const hideSel = () => { sel.hidden = true; g = null; };

    const onDown = (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      const box = getBox();
      if (!box || box.width < 20 || box.height < 20) return;
      const x = relX(e), y = relY(e);
      if (x < box.left - 4 || x > box.left + box.width + 4 || y < box.top - 4 || y > box.top + box.height + 4) return;
      pts.set(e.pointerId, x);
      if (e.pointerType === 'touch') {
        if (pts.size === 2) {
          const [a, b] = [...pts.values()].map((v) => clampX(v, box)).sort((m, n) => m - n);
          const ta = xToTime(a), tb = xToTime(b);
          if (Number.isFinite(ta) && Number.isFinite(tb)) {
            g = {k: 'pinch', box, ta, tb, out: null};
            for (const id of pts.keys()) try { el.setPointerCapture(id); } catch { /* ignore */ }
          }
        }
        return;
      }
      const cx = clampX(x, box);
      try { el.setPointerCapture(e.pointerId); } catch { /* ignore */ }
      g = e.shiftKey ? {k: 'pan', box, x: cx, to: cx} : {k: 'sel', box, x: cx, to: cx};
    };

    const onMove = (e) => {
      const x = relX(e);
      if (pts.has(e.pointerId)) pts.set(e.pointerId, x);
      if (!g) return;
      const box = g.box;
      if (g.k === 'sel') {
        g.to = clampX(x, box);
        const a = Math.min(g.x, g.to), b = Math.max(g.x, g.to);
        if (b - a < DRAG_PX) { sel.hidden = true; return; }
        const t1 = xToTime(a), t2 = xToTime(b);
        if (Number.isFinite(t1) && Number.isFinite(t2)) showSel(a, b, box, fmtRange(Math.min(t1, t2), Math.max(t1, t2), view.daily));
      } else if (g.k === 'pan') {
        g.to = clampX(x, box);
        const a = Math.min(g.x, g.to), b = Math.max(g.x, g.to);
        if (b - a >= DRAG_PX) showSel(a, b, box, g.to > g.x ? '← 往前移動' : '往後移動 →');
        else sel.hidden = true;
      } else if (g.k === 'pinch' && pts.size === 2) {
        const [a, b] = [...pts.values()].map((v) => clampX(v, box)).sort((m, n) => m - n);
        const scale = (g.tb - g.ta) / Math.max(24, b - a);
        const f = g.ta - (a - box.left) * scale;
        const t = f + box.width * scale;
        g.out = [f, t];
        showSel(a, b, box, fmtRange(Math.min(f, t), Math.max(f, t), view.daily));
      }
    };

    const onUp = (e) => {
      pts.delete(e.pointerId);
      if (!g) return;
      const cur = g;
      hideSel();
      if (cur.k === 'sel') {
        if (Math.abs(cur.to - cur.x) < DRAG_PX) return;
        const t1 = xToTime(Math.min(cur.x, cur.to)), t2 = xToTime(Math.max(cur.x, cur.to));
        if (Number.isFinite(t1) && Number.isFinite(t2) && t2 > t1) view.set(t1, t2);
      } else if (cur.k === 'pan') {
        if (Math.abs(cur.to - cur.x) < DRAG_PX) return;
        view.pan((cur.x - cur.to) / cur.box.width);
      } else if (cur.k === 'pinch' && cur.out) {
        view.set(cur.out[0], cur.out[1]);
      }
    };

    const onCancel = (e) => { pts.delete(e.pointerId); hideSel(); };

    const onDbl = (e) => {
      if (!onDblClick) return;
      const box = getBox();
      if (!box) return;
      const x = relX(e), y = relY(e);
      if (x < box.left || x > box.left + box.width || y < box.top || y > box.top + box.height) return;
      const t = xToTime(x);
      if (Number.isFinite(t)) onDblClick(t);
    };

    const onKey = (e) => {
      const fn = {'+': () => view.zoom(0.5), '=': () => view.zoom(0.5), '-': () => view.zoom(2), ArrowLeft: () => view.pan(-0.25), ArrowRight: () => view.pan(0.25)}[e.key];
      if (fn) { e.preventDefault(); fn(); }
    };

    el.addEventListener('pointerdown', onDown);
    el.addEventListener('pointermove', onMove);
    el.addEventListener('pointerup', onUp);
    el.addEventListener('pointercancel', onCancel);
    el.addEventListener('dblclick', onDbl);
    el.addEventListener('keydown', onKey);
    return () => {
      el.removeEventListener('pointerdown', onDown);
      el.removeEventListener('pointermove', onMove);
      el.removeEventListener('pointerup', onUp);
      el.removeEventListener('pointercancel', onCancel);
      el.removeEventListener('dblclick', onDbl);
      el.removeEventListener('keydown', onKey);
      view.hosts.delete(el);
      sel.remove();
    };
  }

  // uPlot 薄轉接層
  function attachUPlot(el, u, view, opts = {}) {
    const getBox = () => {
      const r = devicePixelRatio || 1;
      const off = u.over.getBoundingClientRect(), base = el.getBoundingClientRect();
      return {left: off.left - base.left, top: off.top - base.top, width: u.bbox.width / r, height: u.bbox.height / r};
    };
    const xToTime = (x) => {
      const box = getBox();
      return u.posToVal(x - box.left, 'x');
    };
    return attachOverlay(el, {getBox, xToTime, view, onDblClick: opts.onDblClick, disabled: opts.disabled});
  }

  // ECharts 薄轉接層（時間軸為案場時區 ms）
  function attachECharts(el, ec, view, opts = {}) {
    const getBox = () => {
      try {
        const opt = ec.getOption();
        const gs = opt && opt.grid;
        if (!gs || !gs.length) return null;
        const w = el.clientWidth, h = el.clientHeight;
        const num = (v, total) => typeof v === 'string' && v.endsWith('%') ? total * parseFloat(v) / 100 : (Number(v) || 0);
        const left = num(gs[0].left ?? 58, w), right = num(gs[0].right ?? 18, w);
        const top = num(gs[0].top ?? 26, h);
        const last = gs[gs.length - 1];
        const bottom = last.height != null ? num(last.top ?? 0, h) + num(last.height, h) : h - num(last.bottom ?? 26, h);
        return {left, top, width: Math.max(0, w - left - right), height: Math.max(0, bottom - top)};
      } catch {
        return null;
      }
    };
    const xToTime = (x) => {
      try {
        const pt = ec.convertFromPixel({xAxisIndex: 0}, x);
        const v = Array.isArray(pt) ? pt[0] : pt;
        if (!Number.isFinite(v)) return NaN;
        return Math.round(v / 1000 - tzOff());
      } catch {
        return NaN;
      }
    };
    return attachOverlay(el, {getBox, xToTime, view, onDblClick: opts.onDblClick, disabled: opts.disabled});
  }

  // 期間很短卻只有比較粗的資料時，說明原因
  function coarseNote(bucket, from, to, now, site) {
    const span = to - from, old = from < now - site.raw_days * 86400, name = bucket >= 3600 ? '1 小時' : `${bucket / 60} 分鐘`;
    if (!(bucket >= 900 && span <= 12 * 3600) && !(bucket === 300 && span <= 3 * 3600 && old && site.trend_min === 5)) return '';
    const what = bucket === 900 ? `${name}彙總` : `${name}一筆的記錄`;
    return old ? `超過 ${site.raw_days} 天前的資料只保留 ${what}` : `這段期間沒有每分鐘原始資料，改用 ${what}`;
  }

  return {
    MIN_SPAN, MAX_SPAN, DRAG_PX,
    clampRange, stepZoom, stepPan, History, View,
    attachOverlay, attachUPlot, attachECharts,
    PAGE_NAMES, dayOf, isoDay, checkDays, pageRange, fmtDays,
    month0, addMonths, isFullMonth, spanHint, canFlipNext, flipSpan, flipRange, flipUsage, flipDays,
    fmtRange, fmtFileSpan, fmtBucket, fmtInput, parseInput, coarseNote,
  };
})();
