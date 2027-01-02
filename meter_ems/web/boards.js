'use strict';
// 模組化儀表板：看、排版、並排縮放、直接改抬頭、放大下載、全螢幕輪播
PAGES.boards = (() => {
  const W = Widgets, L = BoardLayout, {TYPES, PALETTES, STYLES, AGGS, HEX} = W, {ICONS} = L;
  const B = {
    boards: [], can: false, id: null, cat: '', draft: null, fresh: false, cur: null,
    views: new Map(), openViews: new Set(), zooms: new Map(), link: false,
    undo: new L.UndoStack(), grid: null, tick: 0, turn: 0, seen: 0, kiosk: false, pages: false,
    dragCleanup: null, tmp: null, tmpPlace: null, flip: null, flipTimer: 0, // tmp：臨時整頁時間 {id, span}；tmpPlace：臨時整頁位置 {id, place}；flip：整頁翻期 {id, base, hint}，離開就不留
  };
  const NARROW = 700, CELL = 60;
  const el = (html) => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstElementChild; };
  const newId = () => 'w' + Array.from(crypto.getRandomValues(new Uint8Array(6)), (x) => x.toString(16).padStart(2, '0')).join('');
  const copy = (x) => JSON.parse(JSON.stringify(x));
  const say = (t, c = 'muted') => { const m = $('#b-msg'); if (m) { m.textContent = t; m.className = c; } };
  const syncUndoBtn = () => { const b = $('#b-undo'); if (b) b.disabled = !B.undo.canUndo; };

  // 圖表和拖曳元件比較大，第一次進儀表板才載入
  const loaded = {};
  const load = (tag, attrs) => loaded[attrs.src || attrs.href] ||= new Promise((ok, no) => {
    const x = Object.assign(document.createElement(tag), attrs);
    x.onload = ok; x.onerror = () => { delete loaded[attrs.src || attrs.href]; x.remove(); no(new Error('圖表元件載入失敗')); };
    document.head.append(x);
  });
  const vendors = () => Promise.all([load('link', {rel: 'stylesheet', href: 'vendor/gridstack.min.css'}), load('script', {src: 'vendor/gridstack-all.js'}), load('script', {src: 'vendor/echarts.min.js'})]);

  // ---------------------------------------------------------------- 整頁時間
  const pageSpan = () => B.draft ? B.draft.span || '' : B.tmp && B.cur && B.tmp.id === B.cur.id ? B.tmp.span : B.cur?.span || '';
  const curPage = () => Zoom.pageRange(pageSpan());
  const outerOf = (w, getFlip = null, getActual = null) => {
    const p = curPage();
    if (p && W.follows(w)) return () => { const q = curPage(); return q ? [q.from, q.to] : null; };
    const fl = getFlip?.();
    if (fl) return () => { const wn = W.windowOf(w, null, getFlip(), null, nowS(), getActual?.() || null); return wn.from != null ? [wn.from, wn.to] : null; };
    return null;
  };
  function pageInfo() {
    const p = curPage(); if (!p) return '各小部件用自己的時間';
    const y = (t) => toDate(t).replaceAll('-', '/'), last = y(p.end - 1), open = p.end > nowS();
    return `${y(p.from)}${open ? ' 到現在' : y(p.from) === last ? ' 整天' : ` 到 ${last}`}，${p.custom ? '固定不動' : '會跟著時間往前走'}`;
  }
  const pageBar = () => {
    const now = pageSpan(), custom = now.includes('~'), def = B.draft ? null : B.cur?.span || '', mark = (k) => def === k && now !== k ? '（預設）' : '';
    const opts = [['', '各小部件自己的時間'], ...Object.entries(Zoom.PAGE_NAMES)].map(([k, n]) => `<option value="${k}" ${k === now ? 'selected' : ''}>${n}${mark(k)}</option>`).join('');
    const back = def && def.includes('~') && now !== def ? `<option value="${esc(def)}">${esc(Zoom.pageRange(def)?.name || '自訂日期')}（預設）</option>` : '';
    const [a, b] = custom ? now.split('~') : ['', ''], today = toDate(nowS());
    const showFlip = !B.draft && !B.kiosk && !!now;
    const canNext = showFlip && Zoom.canFlipNext(now);
    const flipped = showFlip && B.flip && B.flip.id === B.cur?.id && B.flip.base !== now;
    const backLabel = flipped ? `回到${Zoom.PAGE_NAMES[B.flip.base] || '原本的日期'}` : '';
    return `<div class="b-time">${showFlip ? '<button type="button" class="b-step" id="b-prev" aria-label="往前一期" title="往前一期">‹</button>' : ''}<label>整頁時間<select id="b-span">${opts}${back}<option value="custom" ${custom ? 'selected' : ''}>自訂日期</option></select></label>${showFlip ? `<button type="button" class="b-step" id="b-next" aria-label="往後一期" title="往後一期" ${canNext ? '' : 'disabled'}>›</button>` : ''}
      <span class="b-days" ${custom ? '' : 'hidden'}><label>從<input type="date" id="b-from" value="${esc(a)}" max="${today}"></label><label>到<input type="date" id="b-to" value="${esc(b)}" max="${today}"></label></span>${flipped ? `<button type="button" class="b-back text" id="b-back">${esc(backLabel)}</button>` : ''}<span class="muted" id="b-tinfo" role="status">${esc(pageInfo())}</span></div>`;
  };
  function fitHead(head) {
    if (!head || B.draft || B.kiosk) return;
    const xs = [...head.querySelectorAll('.w-act > .w-x')].filter((b) => !b.hidden);
    const dl = head.querySelector('.w-dl'), sum = dl?.querySelector('summary');
    if (!xs.length) {
      head.classList?.remove('compact');
      if (sum) { sum.innerHTML = ICONS.download; sum.setAttribute('aria-label', '下載'); sum.title = '下載'; }
      return;
    }
    const coarse = typeof matchMedia === 'function' && matchMedia('(pointer:coarse),(max-width:900px)').matches;
    const btnW = coarse ? 44 : 30, gap = coarse ? 0 : 4;
    const pad = parseFloat(getComputedStyle(head).paddingLeft || '14') + parseFloat(getComputedStyle(head).paddingRight || '14');
    const avail = (head.clientWidth || 0) - pad;
    const totalBtns = xs.length + 2; // 加上下載／更多與放大兩顆
    const need = totalBtns * btnW + (totalBtns - 1) * gap + 8;
    const fold = avail > 0 && avail - need < 120;
    head.classList?.toggle('compact', fold);
    if (sum) {
      sum.innerHTML = fold ? ICONS.more : ICONS.download;
      sum.setAttribute('aria-label', fold ? '更多' : '下載');
      sum.title = fold ? '更多' : '下載';
    }
  }
  function syncCardHead(node, w) {
    const head = node?.querySelector('.w-head'), v = B.views.get(w.id);
    if (!head || B.draft || !v) return;
    const p = curPage(), fi = W.flipInfo(w, p, v.flip);
    const pl = head.querySelector('.w-place'), at = W.placeText(w);
    if (pl) { if (pl.textContent !== at) { pl.textContent = at; pl.title = at; } pl.hidden = !at; }
    const sp = head.querySelector('.w-span'), bk = head.querySelector('[data-a=back]');
    const txt = p || fi.flipped ? W.timeText(w, p, v.flip, null, v.actual) : '';
    if (sp) { if (sp.textContent !== txt) { sp.textContent = txt; sp.title = txt && p && W.follows(w) ? `${txt}（整頁時間）` : txt; } sp.hidden = !txt; }
    if (bk) { bk.textContent = fi.backText; bk.hidden = !fi.flipped; }
    head.querySelectorAll('[data-a=prev]').forEach((b) => { b.hidden = !fi.show; b.disabled = !fi.canPrev; b.title = fi.why || '往前一期'; b.setAttribute('aria-label', fi.why || '往前一期'); });
    head.querySelectorAll('[data-a=next]').forEach((b) => { b.hidden = !fi.show; b.disabled = !fi.canNext; b.title = fi.why || '往後一期'; b.setAttribute('aria-label', fi.why || '往後一期'); });
    const tLabel = v.asTable ? '看圖' : '看表格';
    head.querySelectorAll('[data-a=tbl]').forEach((b) => {
      b.title = tLabel; b.setAttribute('aria-label', tLabel); b.setAttribute('aria-pressed', String(!!v.asTable));
      if (b.classList.contains('w-ico')) b.innerHTML = v.asTable ? ICONS.chart : ICONS.table;
      else b.textContent = tLabel;
    });
    fitHead(head);
  }
  function syncTimes() {
    const i = $('#b-tinfo'); if (i && !i.classList.contains('bad-t') && i.textContent !== pageInfo()) i.textContent = pageInfo();
    document.querySelectorAll('#b-grid .grid-stack-item[gs-id]').forEach((n) => {
      const w = B.cur?.widgets.find((y) => y.id === n.getAttribute('gs-id'));
      if (w) syncCardHead(n, w);
    });
  }
  function reloadFollowing() {
    const p = curPage();
    B.cur?.widgets.forEach((w) => {
      const v = B.views.get(w.id), z = B.zooms.get(w.id); if (!v) return;
      const follow = TYPES[w.type]?.page && W.follows(w);
      if (p && follow && v.flip) { v.flip = null; v.actual = null; }
      if (z) { z.history.clear(); z.outer = outerOf(w, () => v.flip, () => v.actual); z.fixed = !W.LINES.has(w.type) || !!v.window().fixed; z.syncUI(); }
      if (follow || z) { v.el.classList.add('loading'); v.renew(); }
    });
    syncTimes();
  }
  function refreshPageBar() {
    const box = document.querySelector('.b-time'), had = document.activeElement?.id;
    if (box) { box.replaceWith(el(pageBar())); wireSpan(); if (had) document.getElementById(had)?.focus(); }
    syncTimes();
  }
  function setSpan(span, opts = {}) {
    clearTimeout(B.flipTimer); B.flipTimer = 0;
    if (!opts.keepFlip) B.flip = null;
    if (B.draft) B.draft.span = span; else B.tmp = span === (B.cur.span || '') ? null : {id: B.cur.id, span};
    refreshPageBar();
    if (opts.debounce) {
      B.cur?.widgets.forEach((w) => { const v = B.views.get(w.id); if (v && TYPES[w.type]?.page && W.follows(w)) v.el.classList.add('loading'); });
      B.flipTimer = setTimeout(() => { B.flipTimer = 0; reloadFollowing(); }, 300);
    } else reloadFollowing();
  }
  function flipPage(dir) {
    const cur = pageSpan();
    if (!cur || !B.cur || B.draft || B.kiosk) return;
    const now = nowS(), off = SITE.utc_offset_h * 3600;
    if (!B.flip || B.flip.id !== B.cur.id) B.flip = {id: B.cur.id, base: cur, hint: Zoom.spanHint(cur, now, off)};
    const next = Zoom.flipSpan(cur, dir, now, off, B.flip.hint, B.flip.base);
    if (!next || next === cur) return;
    const back = next === B.flip.base;
    if (back) B.flip = null;
    setSpan(next, {keepFlip: !back, debounce: true});
  }
  function wireSpan() {
    const s = $('#b-span'); if (!s) return;
    const f = $('#b-from'), t = $('#b-to'), info = $('#b-tinfo');
    s.onchange = () => {
      if (s.value !== 'custom') return setSpan(s.value);
      const p = curPage(), last = p ? Math.min(p.end - 1, nowS()) : nowS();              // 先帶入目前的期間，再讓人改
      setSpan(`${toDate(p ? p.from : last - 6 * DAY)}~${toDate(last)}`);
    };
    f.onchange = t.onchange = () => {
      const bad = Zoom.checkDays(f.value, t.value);
      info.className = bad ? 'bad-t' : 'muted'; info.textContent = bad ? bad + '，圖還是原本的期間' : pageInfo();
      if (!bad) setSpan(`${f.value}~${t.value}`);
    };
    const prev = $('#b-prev'), next = $('#b-next'), back = $('#b-back');
    if (prev) prev.onclick = () => flipPage(-1);
    if (next) next.onclick = () => flipPage(1);
    if (back) back.onclick = () => { if (B.flip) setSpan(B.flip.base); };
  }

  // ---------------------------------------------------------------- 整頁位置
  const pagePlace = () => B.draft ? B.draft.place || '' : B.tmpPlace && B.cur && B.tmpPlace.id === B.cur.id ? B.tmpPlace.place : B.cur?.place || '';
  W.setWhere(pagePlace);
  const spotKeys = () => [...SITE.places, ...(SITE.equips || [])];
  const placeBar = () => {
    const now = pagePlace(), def = B.draft ? '' : B.cur?.place || '';
    if (!spotKeys().length && !now && !def) return '';                      // 整個案場都沒有填位置
    const gone = now && !isSpot(now), name = W.placeName(now);
    return `<div class="b-place"><button type="button" id="b-place" aria-haspopup="dialog" title="${esc(name)}"><span>整頁位置：</span><b>${esc(name)}</b></button>${now !== def ? `<button type="button" class="b-back text" id="b-home">回到${esc(W.placeName(def))}</button>` : ''}${gone ? '<span class="bad-t" role="status">找不到這個位置，請重新選</span>' : ''}</div>`;
  };
  const refreshPlaceBar = () => { const box = document.querySelector('.b-place'); if (!box) return; const bar = placeBar(); if (bar) { box.replaceWith(el(bar)); wirePlace(); } else box.remove(); };
  function setPlace(p) {
    if (B.draft) B.draft.place = p; else B.tmpPlace = p === (B.cur.place || '') ? null : {id: B.cur.id, place: p};
    refreshPlaceBar();
    B.cur?.widgets.forEach((w) => { const v = B.views.get(w.id); if (v && !w.opts?.own_place && W.movable(w)) { v.el.classList.add('loading'); v.renew(); } });
    syncTimes();
    $('#b-place')?.focus();
  }
  function wirePlace() {
    const a = $('#b-place'), b = $('#b-home');
    if (a) a.onclick = pickPlace;
    if (b) b.onclick = () => setPlace(B.draft ? '' : B.cur?.place || '');
  }
  /** 位置的樹排成一列一列：[代號, 名稱, 第幾層, 有沒有下層, 上層代號]。樓層由上往下 */
  function spotRows(keys, pre) {
    const kids = new Map(), out = [];
    keys.forEach((k) => { const xs = k.slice(pre.length).split('/'), up = xs.length > 1 ? pre + xs.slice(0, -1).join('/') : ''; if (!kids.has(up)) kids.set(up, []); kids.get(up).push([k, xs.at(-1)]); });
    const walk = (up, n) => (kids.get(up) || []).sort((a, b) => byFloor(a[1], b[1])).forEach(([k, name]) => { out.push([k, name, n, kids.has(k), up]); walk(k, n + 1); });
    walk('', 0);
    return out;
  }
  function pickPlace() {
    const now = pagePlace(), groups = [['空間', spotRows(SITE.places, 'loc.')], ['設備', spotRows(SITE.equips || [], 'eq.')]].filter((x) => x[1].length);
    const rows = groups.flatMap((x) => x[1]), up = new Map(rows.map((r) => [r[0], r[4]])), open = new Set(rows.length <= 30 ? rows.map((r) => r[0]) : []);
    for (let k = up.get(now); k; k = up.get(k)) open.add(k);
    const d = dialog('place', `<div class="head"><h2>整頁位置</h2><button type="button" class="w-ico b-close" data-close aria-label="關閉" title="關閉">${ICONS.close}</button></div>
      <p class="muted">${B.draft ? '會存成這個儀表板的預設。' : '只改現在的畫面，不會存起來，別人也看不到。'}</p><input type="search" placeholder="搜尋位置或設備" aria-label="搜尋位置或設備"><div class="pl-list"></div>`, null, {backdropClose: true});
    const box = d.querySelector('.pl-list'), find = d.querySelector('input');
    const btn = (k, name, sub = '') => `<button type="button" class="pl-go" data-go="${esc(k)}" aria-pressed="${k === now}">${esc(name)}${sub ? `<small class="muted">${esc(sub)}</small>` : ''}</button>`;
    const draw = () => {
      const q = find.value.trim().toLowerCase(), y = box.scrollTop, seen = (r) => { for (let k = r[4]; k; k = up.get(k)) if (!open.has(k)) return false; return true; };
      let left = 400, more = 0;
      const html = groups.map(([n, l]) => {
        const hit = l.filter((r) => q ? W.placeName(r[0]).toLowerCase().includes(q) : seen(r)), cut = hit.slice(0, left);
        left -= cut.length; more += hit.length - cut.length;
        return cut.length ? `<h3 class="muted">${n}</h3><ul>${cut.map(([k, name, lv, has, parent]) => q ? `<li>${btn(k, name, parent ? W.placeName(parent) : '')}</li>` : `<li style="padding-left:${Math.min(lv, 8) * 18}px">${has ? `<button type="button" class="pl-tog" data-tog="${esc(k)}" aria-expanded="${open.has(k)}" aria-label="${open.has(k) ? '收合' : '展開'} ${esc(name)}">${open.has(k) ? '▾' : '▸'}</button>` : '<i class="pl-tog"></i>'}${btn(k, name)}</li>`).join('')}</ul>` : '';
      }).join('');
      box.innerHTML = (q ? '' : `<ul><li>${btn('', '全館')}</li></ul>`) + (html || (q ? '<p class="empty">找不到符合的</p>' : '')) + (more ? `<p class="muted">還有 ${more} 個沒有列出，請用搜尋縮小範圍</p>` : '');
      box.scrollTop = y;
    };
    box.onclick = (e) => {
      const go = e.target.closest('[data-go]'), tog = e.target.closest('[data-tog]');
      if (go) { d.close(); setPlace(go.dataset.go); }
      else if (tog) { const k = tog.dataset.tog; if (!open.delete(k)) open.add(k); draw(); [...box.querySelectorAll('[data-tog]')].find((x) => x.dataset.tog === k)?.focus(); }
    };
    find.oninput = draw; draw();
    box.querySelector('[aria-pressed=true]')?.scrollIntoView({block: 'center'});
  }
  // 別人剛改過空間的名字：手上的清單是舊的，重新抓一次才認得
  async function freshSite(boards) { if (boards.some((b) => b.place && !isSpot(b.place))) SITE = await api('site'); }

  // ---------------------------------------------------------------- 顏色
  function paletteOf(cfg, board) {
    const own = cfg.opts.palette, id = own || board.palette, list = own ? cfg.opts.colors : board.colors;
    if (id === 'custom') { const l = (list || []).filter((c) => HEX.test(c)); if (l.length) return l; }
    return Theme.palette(id);
  }
  // 總用電和各分類在整個儀表板固定用同一格顏色，其他點位依序補上空的顏色
  const lookOf = (board) => {
    const fn = (ids, cfg) => {
      const pal = paletteOf(cfg, board), used = new Map(), n = pal.length, at = (i) => i < n ? pal[i] : Theme.mix(pal[i % n]);
      const fixed = (id) => {
        if (id === 'total') return 0;
        if (id.startsWith('cat.')) { const k = SITE.categories.indexOf(id.slice(4)); return k >= 0 ? k + 1 : -1; }
        return -1;
      };
      ids.forEach((id) => { const k = fixed(id); if (k >= 0 && !used.has(id) && ![...used.values()].includes(k)) used.set(id, k); });
      ids.forEach((id) => { if (used.has(id)) return; let i = 0; while ([...used.values()].includes(i)) i++; used.set(id, i); });
      return ids.map((id) => at(used.get(id)));
    };
    fn.eight = (cfg) => Theme.extend(paletteOf(cfg, board));             // 綜合圖：8 個儀表兩兩不同色
    fn.isSafe = (cfg) => (cfg.opts.palette || board.palette) === 'safe';
    return fn;
  };
  const paletteField = (value, colors, follow) =>
    `<div class="pal-wrap"><span class="muted pal-lbl">配色（只換圖表顏色，底色與按鈕只看淺色／深色）</span><select data-pal aria-label="配色">${follow ? `<option value="">跟著儀表板</option>` : ''}${Object.entries(PALETTES).map(([k, [n]]) => `<option value="${k}">${n}</option>`).join('')}<option value="custom">自訂</option></select><div class="pal-grid" role="group" aria-label="配色預覽"></div><div class="swatches"></div><p class="warn-t c-warn" data-pdiff hidden></p><p class="warn-t c-warn" data-cwarn hidden></p></div>`.replace(`value="${value || ''}"`, `value="${value || ''}" selected`);
  function wirePalette(root, get, set, base, follow = false, boardWidgets = null) {
    const sel = root.querySelector('[data-pal]'), grid = root.querySelector('.pal-grid'), box = root.querySelector('.swatches');
    const warn = root.querySelector('[data-cwarn]'), diff = root.querySelector('[data-pdiff]');
    const checkWarn = (list, custom, palId) => {
      const low = custom && list.some((c) => Theme.lowContrast(c));
      warn.hidden = !low;
      warn.textContent = low ? '⚠ 有顏色在目前外觀下和底色太接近，圖表上可能看不清楚' : '';
      const hasDiff = follow && !!palId;
      diff.hidden = !hasDiff;
      diff.textContent = hasDiff ? '⚠ 這個小部件改用獨立配色，同一類別的顏色會和儀表板其他圖不同' : '';
    };
    const pick = (id) => {
      const now = get();
      set(id, id === 'custom' && !(now.colors || []).length ? [...Theme.palette(now.palette || base)] : now.colors || []);
      sel.value = id;
      draw();
    };
    const draw = () => {
      const {palette, colors} = get(), cur = palette || (follow ? '' : (base || 'delta')), list = cur === 'custom' ? (colors || []).filter((c) => HEX.test(c)) : Theme.palette(cur || base);
      sel.value = cur;
      const cards = [];
      if (follow) {
        const baseList = base === 'custom' ? (B.draft?.colors || Theme.palette('delta')) : Theme.palette(base);
        cards.push(`<button type="button" class="pal-card" data-pk="" aria-pressed="${cur === ''}">${L.previewSvg(baseList, base === 'safe', boardWidgets)}<span>跟著儀表板</span></button>`);
      }
      Object.entries(PALETTES).forEach(([k, [n]]) => {
        cards.push(`<button type="button" class="pal-card" data-pk="${k}" aria-pressed="${cur === k}">${L.previewSvg(Theme.palette(k), k === 'safe', boardWidgets)}<span>${esc(n)}</span></button>`);
      });
      cards.push(`<button type="button" class="pal-card" data-pk="custom" aria-pressed="${cur === 'custom'}">${L.previewSvg(cur === 'custom' ? list : Theme.palette(base), false, boardWidgets)}<span>自訂</span></button>`);
      grid.innerHTML = cards.join('');
      grid.querySelectorAll('[data-pk]').forEach((b) => b.onclick = () => pick(b.dataset.pk));
      box.innerHTML = cur === 'custom' ? list.map((c, i) => `<input type="color" value="${c}" aria-label="第 ${i + 1} 個顏色">`).join('') : '';
      box.querySelectorAll('input').forEach((x, i) => x.oninput = () => { const l = [...list]; l[i] = x.value; set('custom', l); draw(); });
      checkWarn(list, cur === 'custom', cur);
    };
    sel.onchange = () => pick(sel.value);
    draw();
    return Theme.on(draw);
  }

  // ---------------------------------------------------------------- 對話框
  function dialog(cls, html, onClose, opts = {}) {
    const d = el(`<dialog class="b-dlg ${cls}">${html}</dialog>`);
    (B.kiosk && document.fullscreenElement || document.body).append(d);
    d.addEventListener('close', () => { d.remove(); if (onClose) onClose(); });
    d.addEventListener('click', (e) => { if (e.target.closest('[data-close]')) d.close(); });
    if (opts.backdropClose) {
      let downOut = false;
      const outside = (e) => {
        const r = d.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      d.addEventListener('pointerdown', (e) => { downOut = outside(e); });
      d.addEventListener('click', (e) => { if (downOut && outside(e)) d.close(); downOut = false; });
    }
    d.showModal();
    return d;
  }
  async function saveAs(kind, cfg, model, look, tell, range = null, page = null, flip = null, actual = null, asTable = null) {
    try {
      tell('產生檔案中…');
      if (kind === 'png') await W.png(cfg, look, range, page, flip, asTable);
      else {
        if (!model || !model.table) throw new Error('這個部件沒有可以下載的數據');
        await W[kind](cfg, model, range, page, flip, actual);
      }
      tell('已下載', 'good');
    } catch (e) { tell(e instanceof TypeError ? '連不到收集主機' : e.message, 'bad-t'); }
  }
  function makeZoom(w, opts = {}) {
    if (B.kiosk || !W.ZOOMABLE.has(w.type)) return null;
    const isTrend = W.LINES.has(w.type);
    const span = W.SEC[(w.opts && w.opts.range) || '24h'] || 86400;
    const outer = outerOf(w, opts.getFlip, opts.getActual);
    const wn = W.windowOf(w, curPage(), opts.getFlip?.() || null);
    return new Zoom.View({
      span, outer, daily: !isTrend, fixed: !isTrend || !!wn.fixed, snap: isTrend ? 0 : 86400, minSpan: isTrend ? 300 : 86400,
      group: opts.group ?? (isTrend ? 'board-trend' : null),
      linked: opts.group === null ? null : () => B.link,
    });
  }
  function applyWidgetFlip(v, z, w, nextFlip, sync) {
    v.flip = nextFlip;
    v.actual = null;
    if (z) {
      z.history.clear();
      z.outer = outerOf(w, () => v.flip, () => v.actual);
      z.fixed = !W.LINES.has(w.type) || !!v.window().fixed;
      z.syncUI();
    }
    sync();
    v.el.classList.add('loading');
    v.renew();
  }
  function enlarge(w) {
    const mainV = B.views.get(w.id);
    let flip = mainV?.flip ? copy(mainV.flip) : null;
    const initTable = mainV ? !!mainV.asTable : W.defaultTable(w), hasTbl = W.TABULAR.has(w.type);
    let v, z = makeZoom(w, {group: null, getFlip: () => flip, getActual: () => v?.actual || null});
    const curZ = B.zooms.get(w.id);
    if (z && curZ && curZ.zoomed) z.history.push(curZ.range);
    const board = B.draft || B.cur, fullTitle = W.title(w), p0 = curPage(), fi0 = W.flipInfo(w, p0, flip);
    const sp0 = W.timeText(w, p0, flip, null, mainV?.actual || null), tLab0 = initTable ? '看圖' : '看表格';
    const d = dialog('big', `<div class="head b-big-head"><div class="b-big-title"><h2 title="${esc(fullTitle)}">${esc(fullTitle)}</h2>${W.placeText(w) ? `<span class="w-place" title="${esc(W.placeText(w))}">${esc(W.placeText(w))}</span>` : ''}<span class="muted b-span"${sp0 ? '' : ' hidden'}>${esc(sp0)}</span><button type="button" class="w-back text" data-big="back"${fi0.flipped ? '' : ' hidden'}>${esc(fi0.backText)}</button></div><div class="seg"><span role="status"></span>${fi0.show ? `<button type="button" class="w-ico" data-big="prev" aria-label="${esc(fi0.why || '往前一期')}" title="${esc(fi0.why || '往前一期')}"${fi0.canPrev ? '' : ' disabled'}>‹</button><button type="button" class="w-ico" data-big="next" aria-label="${esc(fi0.why || '往後一期')}" title="${esc(fi0.why || '往後一期')}"${fi0.canNext ? '' : ' disabled'}>›</button>` : ''}${hasTbl ? `<button type="button" class="w-ico" data-big="tbl" aria-label="${tLab0}" title="${tLab0}" aria-pressed="${initTable}">${initTable ? ICONS.chart : ICONS.table}</button>` : ''}<details class="b-dl-menu"><summary aria-label="下載">${ICONS.download}<span>下載</span></summary><div><button type="button" data-k="xlsx">Excel</button><button type="button" data-k="csv">CSV</button><button type="button" data-k="png">圖片</button></div></details><button type="button" class="w-ico b-close" data-close aria-label="關閉" title="關閉">${ICONS.close}</button></div></div><div class="w-body"></div>`, () => { B.openViews.delete(v); v.close(); z?.close(); clearInterval(t); }, {backdropClose: true});
    const syncBig = () => {
      const pg = curPage(), fi = W.flipInfo(w, pg, flip), sp = W.timeText(w, pg, flip, null, v?.actual || null);
      const spEl = d.querySelector('.b-span'), bk = d.querySelector('[data-big=back]');
      if (spEl) { spEl.textContent = sp; spEl.hidden = !sp; }
      if (bk) { bk.textContent = fi.backText; bk.hidden = !fi.flipped; }
      const pv = d.querySelector('[data-big=prev]'), nx = d.querySelector('[data-big=next]'), tb = d.querySelector('[data-big=tbl]');
      if (pv) { pv.disabled = !fi.canPrev; pv.title = fi.why || '往前一期'; }
      if (nx) { nx.disabled = !fi.canNext; nx.title = fi.why || '往後一期'; }
      if (tb && v) { const tl = v.asTable ? '看圖' : '看表格'; tb.innerHTML = v.asTable ? ICONS.chart : ICONS.table; tb.title = tl; tb.setAttribute('aria-label', tl); tb.setAttribute('aria-pressed', String(!!v.asTable)); }
    };
    v = new W.View(d.querySelector('.w-body'), w, lookOf(board), true, z, curPage, flip, initTable);
    if (mainV?.actual) v.actual = [...mainV.actual];
    v.after = syncBig;
    if (z) z.on((_, reason) => { if (reason !== 'limit') v.load(!W.LINES.has(w.type)); });
    B.openViews.add(v); v.load();
    const t = setInterval(() => refresh(v, w), 5000), tell = (x, c = 'muted') => { const s = d.querySelector('[role=status]'); s.textContent = x; s.className = c; };
    d.querySelectorAll('[data-big]').forEach((b) => b.onclick = () => {
      const a = b.dataset.big;
      if (a === 'tbl') { v.toggleTable(); syncBig(); return; }
      flip = a === 'back' ? null : W.stepFlip(w, flip, a === 'prev' ? -1 : 1);
      applyWidgetFlip(v, z, w, flip, syncBig);
    });
    d.querySelectorAll('[data-k]').forEach((b) => b.onclick = () => { const m = b.closest('details'); if (m) m.open = false; const k = b.dataset.k, ld = k === 'png' ? null : v.loaded; saveAs(k, w, v.model, lookOf(board), tell, ld ? ld.range : (z && z.zoomed ? z.range : null), ld ? ld.page : curPage(), ld ? ld.flip : flip, ld ? ld.actual : v.actual, v.asTable); });
  }

  // ---------------------------------------------------------------- 設定欄位
  const srcList = (q) => sources([q]);
  function checkList(list, picked, max, onpick, single) {
    const box = el('<div class="f-pick"><input type="search" placeholder="搜尋名稱、點名、樓層、分類" aria-label="搜尋"><div class="checks"></div></div>'), s = box.querySelector('input'), c = box.querySelector('.checks');
    const draw = () => {
      const y = c.scrollTop, f = s.value.trim().toLowerCase(), n = picked().length;
      const found = list().filter((x) => !f || (x[1] + x[2] + x[0]).toLowerCase().includes(f)), more = found.length - 400;
      c.innerHTML = found.slice(0, 400).map(([id, name, sub]) => { const on = picked().includes(id), off = !on && !single && max > 0 && n >= max; return `<label class="${off ? 'off' : ''}"><input type="checkbox" value="${esc(id)}" ${on ? 'checked' : off ? 'disabled' : ''}><span>${esc(name)}${sub ? ` <span class="muted">${esc(sub)}</span>` : ''}</span></label>`; }).join('') + (more > 0 ? `<p class="muted">還有 ${more} 個沒有列出，請用搜尋縮小範圍</p>` : '') || '<p class="empty">找不到符合的</p>';
      c.querySelectorAll('input').forEach((i) => i.onchange = () => { onpick(i.value, i.checked); draw(); });
      c.scrollTop = y;
    };
    s.oninput = draw; draw(); box.redraw = draw;
    return box;
  }
  const canPick = (fd) => (q, sum) => { const v = SITE.quantities[q]; return !!v && (!v.counter || fd.counter || fd.limits) && !(sum && fd.limits && v.counter); };
  const treeTipOf = (type, one) => type === 'picture' ? ['拖到底圖上放好位置，或按「加入」', '按「加入」放到底圖上']
    : type === 'scatter' ? ['拖到預覽或點位欄，或按「選用」', '按「選用」換成這個點位']
      : type === 'number' || type === 'table' ? ['拖到預覽或點位欄，或按「加入」', '按「加入」選進來']
        : one ? ['拖到圖上，或按「選用」', '按「選用」換成這個點位'] : ['拖到圖上，或按「加入」', '按「加入」放進圖裡'];
  // 選點位：每個點位可以取名、換顏色、選呈現和取值方式；不合理的選項不列出來。和綜合圖共用同一棵 Pick 樹
  function pointsField(fd, d, changed) {
    const box = el(`<fieldset class="f-points"><legend>${esc(fd.n)}${fd.one ? '' : ' <span class="muted" data-n></span>'}</legend><p class="m-said" data-said role="status"></p><div class="pts"></div><details><summary>${fd.one ? '選點位' : '加入或移除點位'}</summary><div class="seg m-how" role="group" aria-label="怎麼選" hidden><button type="button" data-how="list" aria-pressed="true">從清單選</button><button type="button" data-how="tree" aria-pressed="false">從樹選</button></div><div data-pane="tree" hidden></div><div class="m-by" data-pane="list"><div class="tools"><label>怎麼找<select data-by>${Object.entries(FIND).map(([k, n]) => `<option value="${k}">${n}</option>`).join('')}</select></label><label data-of="q">量測項目<select data-q></select></label><label data-of="at" hidden>空間或設備<select data-at></select></label></div><p class="warn-t" data-lim role="status" hidden></p></div></details></fieldset>`);
    const at = (x) => box.querySelector(x);
    let list = fd.one ? (d.opts[fd.k] ? [{key: d.opts[fd.k]}] : []) : (d.opts[fd.k] ||= []);
    let tree = null, wide = false, way = 'list', quiet;
    const max = fd.one ? 1 : fd.max || 8, sel = at('[data-q]'), by = at('select[data-by]'), place = at('[data-at]'), groups = {};
    const used = new Set(SITE.circuits.flatMap((c) => c.quantities)), can = canPick(fd);
    const say = (t) => { const s = at('[data-said]'); if (!s) return; s.textContent = t; clearTimeout(quiet); quiet = setTimeout(() => { s.textContent = ''; }, 9000); };
    Object.entries(SITE.quantities).filter(([k]) => used.has(k) && can(k, false)).forEach(([k, v]) => (groups[v.group] ||= []).push([k, v]));
    sel.innerHTML = Object.entries(groups).map(([g, l]) => `<optgroup label="${esc(g)}">${l.map(([k, v]) => `<option value="${k}">${esc(v.name)}${v.unit ? `（${esc(v.unit)}）` : ''}</option>`).join('')}</optgroup>`).join('');
    sel.value = list[0] ? qOf(list[0].key) : 'power_kw'; if (!sel.value) sel.selectedIndex = 0;
    const put = () => { if (fd.one) d.opts[fd.k] = list[0] ? list[0].key : ''; draw(); picks.redraw(); tree?.redraw(); box.onSync?.(); changed(); };
    const options = () => by.value === 'q' ? srcList(sel.value).filter(([id]) => can(sel.value, W.group(id))).map(([id, n, s]) => [`${id}:${sel.value}`, n, s]) : place.value ? pointsAt(by.value, place.value, can) : [];
    const picks = checkList(options, () => list.map((p) => p.key), max, (key, on) => {
      if (fd.one) list = on ? [{key}] : []; else if (on) { if (list.length < max) list.push({key}); } else list.splice(list.findIndex((p) => p.key === key), 1);
      put();
    }, !!fd.one);
    at('[data-pane=list]').append(picks); sel.onchange = place.onchange = picks.redraw;
    by.onchange = () => { const q = by.value === 'q'; at('[data-of=q]').hidden = !q; at('[data-of=at]').hidden = q; if (!q) place.innerHTML = spotOptions(by.value) || '<option value="">還沒有填設備</option>'; picks.redraw(); };
    if (!list.length) at('details').open = true;
    const labelKey = (key) => `「${W.srcName(W.srcOf(key))}」的${Pick.nameOf(key)}`;
    const moreHint = (key, meter) => { const c = circuitOf(W.srcOf(key)); return meter && c && c.quantities.filter((q) => can(q, false)).length > 1 ? '。要這個電表的其他點位，請展開後再加' : ''; };
    function picPos(zone, ev) {
      if (d.type !== 'picture' || !d.opts.image || !ev || !zone) return null;
      const prev = box.closest('dialog')?.querySelector('.b-prev');
      if (zone !== prev) return null;
      const pic = prev.querySelector('.b-pic > div');
      if (!pic) return null;
      const r = pic.getBoundingClientRect();
      if (!r.width || !r.height) return null;
      const clamp = (x) => Math.round(Math.min(100, Math.max(0, x)) * 10) / 10;
      return {x: clamp((ev.clientX - r.left) / r.width * 100), y: clamp((ev.clientY - r.top) / r.height * 100)};
    }
    function addKey(key, meter, zone, ev) {
      const n = labelKey(key), tail = moreHint(key, meter);
      if (fd.one) {
        if (list[0]?.key === key) { say(`${n}已經在使用中`); return false; }
        list = [{key}];
        put();
        const pre = d.type === 'scatter' ? (fd.k === 'x' ? '橫軸' : '縱軸') : '';
        say(`${pre}改成${n}${tail}`);
        return true;
      }
      if (list.some((p) => p.key === key)) { say(`${n}已經在這裡`); return false; }
      if (list.length >= max) { say(`已選滿 ${max} 個，移除一個才能再加`); return false; }
      const pos = picPos(zone, ev);
      list.push(pos ? {key, x: pos.x, y: pos.y} : {key});
      put();
      say(`已加入${n}${tail}`);
      return true;
    }
    function placeTree() {
      const byTree = !wide && way === 'tree';
      at('.m-how').hidden = wide; at('[data-pane=list]').hidden = byTree; at('[data-pane=tree]').hidden = !byTree;
      box.querySelectorAll('[data-how]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.how === way));
      if (!box.col && !byTree) { tree?.remove(); return; }
      if (wide && !box.col) { tree?.remove(); return; }
      tree ||= Pick.make({
        max, one: !!fd.one, can, fallback: '從清單選', tip: treeTipOf(d.type, !!fd.one),
        has: (k) => list.some((p) => p.key === k),
        full: () => !fd.one && list.length >= max,
        add: addKey,
        zones: () => [box.closest('dialog')?.querySelector('.b-prev'), d.type === 'picture' || wide ? box : at('.pts')].filter(Boolean),
      });
      (wide ? box.col : at('[data-pane=tree]')).append(tree);
      tree.load();
    }
    at('.m-how').onclick = (e) => { const b = e.target.closest('[data-how]'); if (b) { way = b.dataset.how; placeTree(); } };
    box.can = can; box.fdKey = fd.k; box.sideTitle = fd.one ? '從樹選點位' : '從樹加入';
    box.addKey = addKey;
    box.dock = (col, on) => { box.col = col; wide = on; tree?.stop(); placeTree(); };
    box.stop = () => { clearTimeout(quiet); tree?.stop(); };
    function draw() {
      if (!fd.one) {
        const cnt = at('[data-n]'), lim = at('[data-lim]'), full = list.length >= max;
        if (cnt) cnt.textContent = `已選 ${list.length} / ${max}`;
        if (lim) { lim.hidden = !full; lim.textContent = full ? `已選滿 ${max} 個，移除一個才能再加` : ''; }
      }
      const host = at('.pts');
      host.innerHTML = list.map((p, i) => {
        const q = W.Q(p.key), add = W.stackable(p.key), name = W.srcName(W.srcOf(p.key));
        if (fd.one) return `<div class="pt"><b>${esc(W.pointName({key: p.key}))} <span class="muted">${esc(pointTag(p.key))}</span></b></div>`;
        const styles = Object.entries(STYLES).filter(([k]) => k !== 'stack' || add), st = p.style || (q.counter ? 'bar' : 'line');
        const aggs = Object.entries(AGGS).filter(([k]) => k === 'avg' || st !== 'stack' && (k !== 'demand' || qOf(p.key) === 'power_kw'));
        return `<div class="pt" data-i="${i}"><div class="pt-h"><b>${esc(ownName(p.key) || name)} <span class="muted">${esc([ownName(p.key) ? '' : q.name, pointTag(p.key)].filter(Boolean).join('・'))}</span></b><button type="button" class="text" data-rm aria-label="移除 ${esc(name)}">移除</button></div><div class="tools">
          <label>顯示名稱<input data-o="name" maxlength="40" value="${esc(p.name || '')}" placeholder="${esc(ownName(p.key) || name)}"></label>
          ${fd.styles ? `<label>呈現<select data-o="style">${styles.map(([k, n]) => `<option value="${k}" ${k === st ? 'selected' : ''}>${n}</option>`).join('')}</select></label>` : ''}
          ${fd.agg ? q.counter ? '<label>取值<select disabled><option>期末減期初</option></select></label>' : `<label>取值<select data-o="agg">${aggs.map(([k, n]) => `<option value="${k}" ${k === (p.agg || 'avg') ? 'selected' : ''}>${n}</option>`).join('')}</select></label>` : ''}
          ${fd.limits ? [['warn', '超過變黃'], ['bad', '超過變紅'], ['low', '低於變紅']].map(([k, n]) => `<label>${n}<input type="number" step="any" data-o="${k}" value="${esc(p[k] ?? '')}"></label>`).join('') : ''}
          <label>顏色<span class="pt-c"><input type="color" data-o="color" value="${HEX.test(p.color) ? p.color : Theme.chart().muted}">${p.color ? '<button type="button" class="text" data-auto>改回自動</button>' : '<span class="muted">自動</span>'}</span></label></div>${p.color && Theme.lowContrast(p.color) ? '<p class="warn-t c-warn">⚠ 這個顏色在目前外觀下和底色太接近，圖表上可能看不清楚</p>' : ''}</div>`;
      }).join('') || `<p class="muted">還沒有選點位</p>`;
      if (fd.styles && list.some((p) => p.style === 'curve')) host.append(el(CURVE_NOTE));
      host.querySelectorAll('.pt[data-i]').forEach((r) => {
        const p = list[+r.dataset.i];
        r.querySelector('[data-rm]').onclick = () => { list.splice(+r.dataset.i, 1); put(); };
        const auto = r.querySelector('[data-auto]'); if (auto) auto.onclick = () => { delete p.color; put(); };
        r.querySelectorAll('[data-o]').forEach((x) => x.onchange = () => {
          const k = x.dataset.o, v = x.type === 'number' ? (x.value === '' ? null : +x.value) : x.value.trim();
          if (v === '' || v == null) delete p[k]; else p[k] = v;
          if (k === 'color' || k === 'style') put(); else changed();
        });
      });
    }
    draw();
    return box;
  }
  // 散佈圖寬螢幕共用左欄一棵樹，上方切換「放到：橫軸／縱軸」，窄螢幕各自在欄位裡切換
  function scatterDock(pts, d, g) {
    const byKey = Object.fromEntries(pts.map((p) => [p.fdKey, p]));
    let axis = !d.opts.x && d.opts.y ? 'x' : d.opts.x && !d.opts.y ? 'y' : 'x';
    const head = el('<div class="pk-axis"><span class="muted">放到</span><div class="seg" role="group" aria-label="放到哪一軸"><button type="button" data-axis="x">橫軸</button><button type="button" data-axis="y">縱軸</button></div></div>');
    const syncAxis = () => { head.querySelectorAll('[data-axis]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.axis === axis)); tree.redraw(); };
    head.onclick = (e) => { const b = e.target.closest('[data-axis]'); if (b) { axis = b.dataset.axis; syncAxis(); } };
    const tree = Pick.make({
      max: 1, one: true, can: byKey.x.can, fallback: '從清單選', head,
      tip: ['拖到橫軸、縱軸欄或預覽，或按「選用」', '先選橫軸或縱軸，再按「選用」'],
      has: (k) => d.opts[axis] === k,
      full: () => false,
      zones: () => [g.querySelector('.b-prev'), byKey.x, byKey.y].filter(Boolean),
      add: (key, meter, zone) => {
        const target = zone === byKey.x ? 'x' : zone === byKey.y ? 'y' : axis;
        byKey[target].addKey(key, meter, null, null);
      },
    });
    pts.forEach((p) => {
      p.onSync = () => {
        if (d.opts[p.fdKey]) { const other = p.fdKey === 'x' ? 'y' : 'x'; if (!d.opts[other]) axis = other; }
        syncAxis();
      };
    });
    return {
      sideTitle: '從樹選點位',
      dock(col, on) {
        pts.forEach((p) => p.dock(null, on));
        tree.stop();
        if (on) { col.append(tree); syncAxis(); tree.load(); }
        else tree.remove();
      },
      stop() { tree.stop(); pts.forEach((p) => p.stop()); },
    };
  }
  const CURVE_NOTE = '<p class="muted">平滑曲線只是兩點之間的畫法，數值沒有改。</p>';
  function pruneRecheck(d) {
    if (!d.recheck) return;
    const list = d.opts.points || [], side = W.mixSides(list);
    ['L', 'R'].forEach((k) => { const s = d.recheck[k]; if (s) [...s].forEach((kind) => { if (!list.some((p, i) => side[i] === k && W.kindOf(p.key) === kind)) s.delete(kind); }); });
  }
  // 綜合圖選儀表：先選類型再勾，換類型時已勾的還在。每個儀表各自選畫法、取值、左右和顏色
  function metersField(fd, d, changed, again) {
    const list = d.opts[fd.k] ||= [], max = fd.max, SQ = SITE.quantities, used = new Set(SITE.circuits.flatMap((c) => c.quantities)), have = Object.entries(SQ).filter(([k]) => used.has(k));
    const box = el(`<fieldset class="f-meters"><legend>${esc(fd.n)}</legend><button type="button" class="m-open" aria-expanded="false"><span>加入儀表</span><span class="muted" data-n></span></button>
      <p class="m-said" data-said role="status"></p><div class="m-panel" hidden><div class="seg m-how" role="group" aria-label="怎麼選"><button type="button" data-how="type" aria-pressed="true">依類型</button><button type="button" data-how="tree" aria-pressed="false">從樹選</button></div><div data-by="tree" hidden></div><div class="m-by" data-by="type"><div class="m-two"><label>類型<select data-ty><option value="">全部類型</option>${[...new Set(have.map(([, v]) => v.group))].map((g) => `<option>${esc(g)}</option>`).join('')}</select></label><label>量測項目<select data-q></select></label></div><label>搜尋<input type="search" placeholder="名稱、點名、樓層、分類"></label><p data-lim role="status"></p><div class="m-list"></div></div><button type="button" class="main" data-done>完成</button></div><div class="m-rows"></div><p class="muted">圖例名稱和單位只影響這張圖，存的資料不變。要整個系統一起改名字，請到「用電階層」按「改名字」。</p></fieldset>`);
    const at = (x) => box.querySelector(x), panel = at('.m-panel'), open = at('.m-open'), ty = at('[data-ty]'), qs = at('[data-q]'), find = at('input[type=search]'), rowsAt = at('.m-rows');
    const slots = W.mixSlots(list); list.forEach((p, i) => { p.slot = slots[i]; });
    const sideOf = () => W.mixSides(list), nameOf = (p) => ownName(p.key) || W.srcName(W.srcOf(p.key)), say = (t) => { at('[data-said]').textContent = t; clearTimeout(quiet); quiet = setTimeout(() => { at('[data-said]').textContent = ''; }, 9000); };
    let tree = null, wide = false, way = 'type', quiet;
    const memo = new Map(), of = (q) => { if (!memo.has(q)) memo.set(q, srcList(q).map(([id, name, sub]) => [`${id}:${q}`, name, sub, SQ[q]])); return memo.get(q); };
    const quantities = () => { qs.innerHTML = '<option value="">全部</option>' + have.filter(([, v]) => !ty.value || v.group === ty.value).map(([k, v]) => `<option value="${k}">${esc(v.name)}${v.unit ? `（${esc(v.unit)}）` : ''}</option>`).join(''); };
    function toggle(key, on) {
      if (!on) { const i = list.findIndex((p) => p.key === key); if (i >= 0) list.splice(i, 1); return; }
      if (list.length >= max || list.some((p) => p.key === key)) return;
      const side = sideOf(); list.forEach((p, i) => { p.side = side[i]; });
      list.push({key, style: W.mixStyle(key), side: Plot.nextSide(histOf(qOf(key)).unit, list.map((p) => ({unit: histOf(qOf(p.key)).unit, side: p.side}))), slot: W.mixSlot(key, list.map((p) => p.slot))});
      W.mixFollow(list, [list.length - 1]);
    }
    function drawList() {
      const full = list.length >= max, f = find.value.trim().toLowerCase(), l = have.filter(([k, v]) => (!ty.value || v.group === ty.value) && (!qs.value || k === qs.value)).flatMap(([k]) => of(k)).filter((x) => !f || (x[1] + x[2] + x[0] + x[3].name + x[3].unit).toLowerCase().includes(f));
      at('[data-n]').textContent = `已選 ${list.length} / ${max}`;
      const lim = at('[data-lim]'); lim.className = full ? 'warn-t' : 'muted'; lim.textContent = full ? `已選滿 ${max} 個，取消一個才能再加` : `已選 ${list.length} / ${max} 個，換類型時已勾的會保留`;
      if (panel.hidden) return;
      const m = at('.m-list'), y = m.scrollTop, hot = m.contains(document.activeElement) ? document.activeElement.value : '';
      m.innerHTML = l.slice(0, 300).map(([key, name, sub, v]) => { const on = list.some((p) => p.key === key); return `<label class="${!on && full ? 'off' : ''}"><input type="checkbox" value="${esc(key)}" ${on ? 'checked' : full ? 'disabled' : ''}><span>${esc(name)}<small class="muted">${esc(v.name + (v.unit ? `（${v.unit}）` : '') + (sub ? '，' + sub : ''))}</small></span></label>`; }).join('') + (l.length > 300 ? `<p class="muted">還有 ${l.length - 300} 個沒有列出，請選量測項目或用搜尋縮小範圍</p>` : '') || '<p class="empty">找不到符合的</p>';
      m.scrollTop = y; if (hot) [...m.querySelectorAll('input')].find((i) => i.value === hot)?.focus({preventScroll: true});
    }
    function drawRows() {
      const side = sideOf(), units = W.mixUnits(list), eight = d.look().eight(d);
      rowsAt.innerHTML = list.map((p, i) => {
        const q = W.Q(p.key), H = histOf(qOf(p.key)), n = nameOf(p), can = q.units || [], st = STYLES[p.style] && p.style !== 'stack' ? p.style : W.mixStyle(p.key), col = HEX.test(p.color) ? p.color : eight[p.slot], id = (x) => `m${i}-${x}`;
        const aggs = Object.entries(AGGS).filter(([k]) => k !== 'demand' || qOf(p.key) === 'power_kw');
        return `<div class="m-row" data-i="${i}"><div class="m-h"><i class="m-k ${st}" style="--c:${col}"></i><b>${esc(n)} <span class="muted">${esc([units[i].name, ownName(p.key) ? '' : H.name, pointTag(p.key)].filter(Boolean).join('・'))}</span></b><input type="color" id="${id('c')}" data-o="color" value="${col}" aria-label="${esc(n)} 的顏色">${p.color ? `<button type="button" class="text" data-auto>改回自動</button>` : ''}<button type="button" data-rm aria-label="移除 ${esc(n)}">移除</button></div>
          <div class="m-n"><label>圖例名稱<input id="${id('n')}" data-name maxlength="40" value="${esc(p.name || '')}" placeholder="${esc(n)}"></label>${can.length ? `<label>單位<select id="${id('u')}" data-unit>${can.map(([k, t], j) => `<option value="${j ? k : ''}" ${units[i].id === (j ? k : '') ? 'selected' : ''}>${esc(t)}${j ? '' : '（預設）'}</option>`).join('')}</select></label>` : ''}</div>
          <div class="m-c"><select id="${id('s')}" data-o="style" aria-label="${esc(n)} 的呈現方式">${Object.entries(STYLES).filter(([k]) => k !== 'stack').map(([k, t]) => `<option value="${k}" ${k === st ? 'selected' : ''}>${k === 'bar' ? '柱狀' : t}</option>`).join('')}</select>${q.counter ? `<select disabled aria-label="${esc(n)} 的取值"><option>期末減期初</option></select>` : `<select id="${id('a')}" data-o="agg" aria-label="${esc(n)} 的取值">${aggs.map(([k, t]) => `<option value="${k}" ${k === (p.agg || 'avg') ? 'selected' : ''}>取${t}</option>`).join('')}</select>`}
          <div class="m-side" role="group" aria-label="${esc(n)} 用哪一邊的 Y 軸">${[['L', '主軸（左）'], ['R', '副軸（右）']].map(([k, t]) => `<button type="button" id="${id(k)}" data-side="${k}" aria-pressed="${side[i] === k}">${t}</button>`).join('')}</div></div>${p.color && Theme.lowContrast(p.color) ? '<p class="warn-t c-warn">⚠ 這個顏色在目前外觀下和底色太接近，圖表上可能看不清楚</p>' : ''}</div>`;
      }).join('') + (list.some((p) => p.style === 'curve') ? CURVE_NOTE : '');
    }
    const put = (id) => { if (d.recheck) pruneRecheck(d); drawRows(); drawList(); tree?.redraw(); changed(); again(); if (id) box.querySelector('#' + id)?.focus(); };
    const show = (on) => { panel.hidden = !on; open.setAttribute('aria-expanded', on); if (on) { drawList(); (wide ? ty : at('.m-how [aria-pressed=true]')).focus(); } else open.focus(); };
    // 從樹加入：寬螢幕固定在視窗左邊，窄的放在這個面板裡
    function addKey(key, meter) {
      const n = `「${W.srcName(W.srcOf(key))}」的${Pick.nameOf(key)}`, c = circuitOf(W.srcOf(key));
      if (list.some((p) => p.key === key)) return say(`${n}已經在圖裡`);
      if (list.length >= max) return say(`已選滿 ${max} 個，移除一個才能再加`);
      toggle(key, true); put();
      say(`已加入${n}，用${sideOf().at(-1) === 'L' ? '主軸（左）' : '副軸（右）'}${meter && c?.quantities.length > 1 ? '。要這個電表的其他點位，請展開後再加' : ''}`);
    }
    function place() {
      const by = !wide && way === 'tree';
      at('.m-how').hidden = wide; at('[data-by=type]').hidden = by; at('[data-by=tree]').hidden = !by;
      box.querySelectorAll('[data-how]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.how === way));
      if (!wide && !by) return;
      tree ||= Pick.make({max, has: (k) => list.some((p) => p.key === k), full: () => list.length >= max, add: addKey, zones: () => [box.closest('dialog').querySelector('.b-prev'), wide ? box : rowsAt]});
      (wide ? box.col : at('[data-by=tree]')).append(tree); tree.load();
    }
    at('.m-how').onclick = (e) => { const b = e.target.closest('[data-how]'); if (b) { way = b.dataset.how; place(); } };
    box.dock = (col, on) => { box.col = col; wide = on; tree?.stop(); place(); };
    box.stop = () => { clearTimeout(quiet); tree?.stop(); };
    open.onclick = () => show(panel.hidden); at('[data-done]').onclick = () => show(false);
    panel.onkeydown = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); show(false); } };
    ty.onchange = () => { quantities(); drawList(); }; qs.onchange = find.oninput = drawList;
    at('.m-list').onchange = (e) => { toggle(e.target.value, e.target.checked); put(); };
    rowsAt.onclick = (e) => {
      const b = e.target.closest('button'), p = b && list[+b.closest('.m-row').dataset.i]; if (!p) return;
      if (b.dataset.side) { const side = sideOf(); list.forEach((x, i) => { x.side = side[i]; }); p.side = b.dataset.side; W.mixFollow(list, [list.indexOf(p)]); put(b.id); }
      else if ('rm' in b.dataset) { list.splice(list.indexOf(p), 1); put(); open.focus(); }
      else if ('auto' in b.dataset) { delete p.color; put(b.closest('.m-row').querySelector('[data-o=color]').id); }
    };
    // 名稱邊打邊看；整列不重畫，游標才不會跑掉
    rowsAt.oninput = (e) => { if (!('name' in e.target.dataset)) return; const p = list[+e.target.closest('.m-row').dataset.i], v = e.target.value.trim(); if (v) p.name = v; else delete p.name; changed(); };
    rowsAt.onchange = (e) => {
      if ('unit' in e.target.dataset) {
        const side = sideOf(); list.forEach((x, i) => { x.side = side[i]; });
        const i = +e.target.closest('.m-row').dataset.i, r = W.mixSetUnit(list, i, e.target.value, d.opts.ax), ax = Plot.NAMES[r.side];
        const tail = r.range === 'moved' ? `，${ax}的範圍也換算了` : r.range === 'auto' ? `，${ax}的範圍換算後太小，改回自動` : '';
        say(`${r.others ? `${ax}同一種量的 ${r.others + 1} 個儀表都改成 ${r.unit}` : `「${nameOf(list[i])}」改成 ${r.unit}`}${tail}。`);
        if (r.range === 'check') d.recheck?.[r.side].add(W.kindOf(list[i].key));
        if (r.range === 'auto') d.recheck?.[r.side].clear();
        put(e.target.id); box.closest('form')?.querySelector('.f-axes')?.sync(); return;
      }
      const k = e.target.dataset.o; if (!k) return; const p = list[+e.target.closest('.m-row').dataset.i]; if (k === 'agg' && e.target.value === 'avg') delete p.agg; else p[k] = e.target.value; put(e.target.id);
    };
    box.redraw = drawRows;
    quantities(); drawRows(); drawList(); if (!list.length) { panel.hidden = false; open.setAttribute('aria-expanded', true); drawList(); }
    return box;
  }
  // 主軸、副軸的標題和範圍。範圍不對時寫原因，而且不能套用
  function axesField(fd, d, changed) {
    const ax = d.opts[fd.k] = {L: {}, R: {}, ...d.opts[fd.k]};
    const box = el(`<fieldset class="f-axes"><legend>${esc(fd.n)}</legend>${['L', 'R'].map((k) => `<div class="m-ax" data-ax="${k}"><b>${Plot.NAMES[k]}（${k === 'L' ? '左' : '右'}）<span class="muted" data-use></span></b><div class="m-three"><label>標題<input data-k="name" maxlength="20" value="${esc(ax[k].name || '')}"></label><label>最小值<input type="number" step="any" data-k="lo" placeholder="自動" value="${esc(ax[k].lo ?? '')}"></label><label>最大值<input type="number" step="any" data-k="hi" placeholder="自動" value="${esc(ax[k].hi ?? '')}"></label></div><p class="bad-t" data-err role="alert"></p></div>`).join('')}<div class="m-notes" role="status"></div></fieldset>`);
    const errs = () => box.querySelectorAll('[data-ax]').forEach((x) => { const t = Plot.axErr(ax[x.dataset.ax]); x.querySelector('[data-err]').textContent = t ? t + '，改好才能套用' : ''; });
    box.oninput = (e) => {
      const k = e.target.dataset.k, a = ax[e.target.closest('[data-ax]')?.dataset.ax]; if (!a || !k) return;
      const v = k === 'name' ? e.target.value.trim() : Plot.val(e.target.value);
      if (v === '' || v == null) delete a[k]; else a[k] = v;
      if (k !== 'name') d.recheck?.[e.target.closest('[data-ax]').dataset.ax].clear();
      errs(); box.closest('dialog').querySelector('[data-stop]').textContent = ''; changed();
    };
    // 預覽畫好以後：標題的提示字、哪一邊沒有人用、提醒和一鍵調整
    box.model = (m) => {
      pruneRecheck(d);
      const list = d.opts.points || [], side = W.mixSides(list), units = W.mixUnits(list).map((u) => u.name);
      box.querySelectorAll('[data-ax]').forEach((x) => { const k = x.dataset.ax, on = side.includes(k); x.querySelector('[data-use]').textContent = on ? '' : '目前沒有儀表使用'; x.querySelector('[data-k=name]').placeholder = on ? [...new Set(units.filter((u, i) => u && side[i] === k))].join('／') : ''; });
      const w = [...['L', 'R'].filter((k) => d.recheck?.[k]?.size).map((k) => ({side: k, kind: 'unit', text: `${Plot.NAMES[k]}的單位換了，手動填的範圍沒有跟著換算，請確認`})), ...(m?.meta?.warns || [])], notes = box.querySelector('.m-notes');
      notes.innerHTML = w.map((x, i) => `<div class="m-note"><span>⚠ ${esc(x.text)}</span>${x.kind === 'flat' ? `<button type="button" data-w="${i}">把 ${esc(x.unit)} 換到另一邊</button>` : `<button type="button" data-w="${i}">回到自動範圍</button>`}</div>`).join('');
      notes.onclick = (e) => {
        const x = w[e.target.dataset?.w]; if (!x) return;
        if (x.kind === 'flat') { const cur = W.mixSides(list), now = W.mixUnits(list), go = []; list.forEach((p, i) => { p.side = cur[i]; if (now[i].name === x.unit && cur[i] === x.side) go.push(i); }); go.forEach((i) => { list[i].side = x.side === 'L' ? 'R' : 'L'; }); W.mixFollow(list, go); pruneRecheck(d); }
        else { delete ax[x.side].lo; delete ax[x.side].hi; d.recheck?.[x.side].clear(); box.querySelectorAll(`[data-ax=${x.side}] input[type=number]`).forEach((i) => { i.value = ''; }); }
        errs(); box.closest('form').querySelector('.f-meters')?.redraw(); changed();
      };
    };
    box.sync = () => { box.querySelectorAll('[data-ax]').forEach((x) => x.querySelectorAll('input[type=number]').forEach((i) => { i.value = ax[x.dataset.ax][i.dataset.k] ?? ''; })); errs(); };
    errs(); box.model();
    return box;
  }
  // 多久一筆：期間放不下的不能選，並寫原因
  function intervalField(fd, d, changed) {
    const p = d.opts.own_time ? null : curPage(), span = p ? p.to - p.from : W.SEC[d.opts.range] || 86400, now = +d.opts[fd.k] || 0;
    const x = el(`<label>${esc(fd.n)}<select>${Plot.ivOptions(span).map(([v, t, ok]) => `<option value="${v}" ${v === now ? 'selected' : ''} ${ok ? '' : 'disabled'}>${t}</option>`).join('')}</select></label>`), s = x.querySelector('select');
    s.onchange = () => { d.opts[fd.k] = +s.value; changed(); };
    x.model = (m) => { s.options[0].textContent = Plot.ivOptions(span, m?.meta?.auto)[0][1]; };
    return x;
  }
  function field(fd, d, changed, again) {
    const v = d.opts[fd.k], set = (x) => { d.opts[fd.k] = x; changed(); };
    if (fd.t === 'points') return pointsField(fd, d, changed);
    if (fd.t === 'meters') return metersField(fd, d, changed, again);
    if (fd.t === 'axes') return axesField(fd, d, changed);
    if (fd.t === 'interval') return intervalField(fd, d, changed);
    if (fd.t === 'select') {
      const o = typeof fd.o === 'function' ? fd.o() : fd.o, x = el(`<label>${esc(fd.n)}<select>${o.map(([k, n]) => `<option value="${esc(k)}" ${String(k) === String(v ?? o[0][0]) ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>`);
      x.querySelector('select').onchange = (e) => { set(o[e.target.selectedIndex][0]); again(); };
      return x;
    }
    if (fd.t === 'source') { const x = el(`<label>${esc(fd.n)}<select>${groupOptions(v || 'total', !!fd.power)}</select></label>`); x.querySelector('select').onchange = (e) => set(e.target.value); return x; }
    if (fd.t === 'sources' || fd.t === 'circuits') {
      const x = el(`<fieldset><legend>${esc(fd.n)}</legend></fieldset>`), cur = () => d.opts[fd.k] || [];
      const other = fd.t === 'sources' && d.opts.quantity && d.opts.quantity !== 'energy_kwh' && SITE.quantities[d.opts.quantity] ? d.opts.quantity : '';        // 用水量這類：只列有那個點位的迴路
      x.append(checkList(() => { if (other) return srcList(other); const l = new Map([...srcList('power_kw'), ...(fd.t === 'sources' ? srcList('energy_kwh') : [])].map((s) => [s[0], s])); return [...l.values()].filter(([id]) => fd.t === 'sources' || !W.group(id)); }, cur, fd.max, (id, on) => set(on ? [...cur(), id] : cur().filter((k) => k !== id))));
      return x;
    }
    if (fd.t === 'multi') {
      const x = el(`<fieldset><legend>${esc(fd.n)}</legend><div class="checks">${fd.o.map(([k, n]) => `<label><input type="checkbox" value="${esc(k)}" ${(v || []).includes(k) ? 'checked' : ''}>${esc(n)}</label>`).join('')}</div></fieldset>`);
      x.onchange = () => set([...x.querySelectorAll('input:checked')].map((i) => i.value));
      return x;
    }
    if (fd.t === 'check') { const x = el(`<label class="check"><input type="checkbox" ${v ? 'checked' : ''}>${esc(fd.n)}</label>`), b = x.querySelector('input'); x.onchange = () => { set(b.checked); again(); }; if (!fd.note) return x; const w = el(`<div class="f-check"><p class="muted">${esc(fd.note)}</p></div>`); w.prepend(x); return w; }
    if (fd.t === 'area') { const x = el(`<label>${esc(fd.n)}<textarea rows="6" maxlength="${fd.max}"></textarea></label>`), a = x.querySelector('textarea'); a.value = v || ''; a.oninput = () => set(a.value); return x; }
    if (fd.t === 'place') return el(`<p class="muted">${esc(fd.n)}：在預覽圖上直接拖曳。</p>`);
    if (fd.t === 'image') {
      const x = el(`<label>${esc(fd.n)}<input type="file" accept="image/png,image/jpeg,image/webp"><span class="muted" role="status">${v ? '已上傳，選新的檔案可以更換' : 'PNG、JPG 或 WebP，5 MB 以內'}</span></label>`), s = x.querySelector('[role=status]');
      x.querySelector('input').onchange = async (e) => {
        const file = e.target.files[0]; if (!file) return;
        s.textContent = '上傳中…'; s.className = 'muted';
        try {
          if (file.size > 5e6) throw new Error('底圖不能超過 5 MB');
          const r = await fetch('api/dashboards/image', {method: 'POST', headers: {'Content-Type': 'application/octet-stream', 'X-EMS': '1'}, body: file}), j = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(j.detail || '上傳失敗（' + r.status + '）');
          set(j.name); s.textContent = '已上傳'; s.className = 'good';
        } catch (err) { s.textContent = err instanceof TypeError ? '連不到收集主機' : err.message; s.className = 'bad-t'; }
      };
      return x;
    }
    if (fd.t === 'reminders') {
      const x = el(`<fieldset><legend>${esc(fd.n)}</legend><div></div><button type="button">新增事項</button></fieldset>`), list = d.opts[fd.k] ||= [];
      const draw = () => {
        x.children[1].innerHTML = list.map((r, i) => `<div class="tools pt" data-i="${i}"><label>事項<input data-o="text" maxlength="100" value="${esc(r.text)}"></label><label>日期<input type="date" data-o="date" value="${esc(r.date)}"></label><label>重複<select data-o="repeat">${[['', '不重複'], ['month', '每月'], ['year', '每年']].map(([k, n]) => `<option value="${k}" ${k === (r.repeat || '') ? 'selected' : ''}>${n}</option>`).join('')}</select></label><button type="button" class="text" data-rm>移除</button></div>`).join('');
        x.querySelectorAll('[data-i]').forEach((r) => { const p = list[+r.dataset.i]; r.querySelector('[data-rm]').onclick = () => { list.splice(+r.dataset.i, 1); draw(); changed(); }; r.querySelectorAll('[data-o]').forEach((i) => i.onchange = () => { p[i.dataset.o] = i.value; changed(); }); });
      };
      x.lastElementChild.onclick = () => { if (list.length >= 50) return; list.push({text: '', date: toDate(nowS()), repeat: ''}); draw(); };
      draw(); return x;
    }
    const type = {number: 'number', date: 'date'}[fd.t] || 'text', x = el(`<label>${esc(fd.n)}<input type="${type}" ${type === 'number' ? `step="${fd.step || 'any'}" ${fd.min != null ? `min="${fd.min}"` : ''} ${fd.max != null ? `max="${fd.max}"` : ''}` : `maxlength="${fd.max || 100}"`}></label>`), i = x.querySelector('input');
    i.value = v ?? ''; i.oninput = () => set(type === 'number' ? (i.value === '' ? null : +i.value) : i.value);
    return x;
  }
  function settings(w, done) {
    const t = TYPES[w.type], d = copy(w), board = B.draft; d.opts = {...copy(t.opts), ...d.opts};
    if (d.type === 'heat' && !('point' in d.opts)) { d.opts.point = W.heatPoint(d.opts); delete d.opts.key; }
    Object.defineProperty(d, 'look', {value: () => lookOf(board)});
    Object.defineProperty(d, 'recheck', {value: {L: new Set(), R: new Set()}});                 // 換過單位、手動範圍還沒確認的：每一邊一組量
    let v, wait, offPal, offTree;
    const g = dialog('set', `<div class="head"><h2>${esc(t.name)}</h2><button type="button" class="w-ico b-close" data-close aria-label="關閉" title="關閉">${ICONS.close}</button></div><div class="b-set"><aside class="b-side" aria-label="從樹加入" hidden><h3>從樹加入</h3></aside><form class="form"><label>標題<input name="title" maxlength="80" placeholder="${esc(t.name)}"></label><div class="form" data-f></div><div class="form" data-c>${paletteField(d.opts.palette, d.opts.colors, true)}</div></form>
      <div class="b-prev"><span class="muted">預覽</span><div class="w-body"></div></div></div><div class="b-foot"><span class="bad-t" data-stop role="alert"></span><button type="button" data-close>取消</button><button type="button" class="main" data-ok>套用</button></div>`, () => { clearTimeout(wait); if (offPal) offPal(); if (offTree) offTree(); B.openViews.delete(v); v.close(); });
    const body = g.querySelector('.w-body'), changed = () => { clearTimeout(wait); wait = setTimeout(() => { v.sig = ''; v.load(); }, 250); };
    v = new W.View(body, d, lookOf(board), false, null, curPage); B.openViews.add(v); v.load();
    const title = g.querySelector('[name=title]'); title.value = d.title; title.oninput = () => { d.title = title.value.trim().slice(0, 80); };
    g.querySelector('form').onsubmit = (e) => e.preventDefault();
    const host = g.querySelector('[data-f]'), shownFields = () => [...t.fields, ...(t.page ? [{k: 'own_time', t: 'check', n: '不跟著整頁時間，用自己的期間'}] : []), ...(['data', 'keys'].includes(t.place) && spotKeys().length ? [{k: 'own_place', t: 'check', n: '不跟著整頁位置，固定看全館'}] : [])].filter((x) => !x.when || x.when({...t.opts, ...d.opts}));
    const fieldId = (x) => `${x.k}\0${x.t}`;
    let sig = '';
    const draw = () => { const l = shownFields(), s = l.map(fieldId).join() + (d.opts.range || '') + !!d.opts.own_time; if (s === sig) return; sig = s;
      const had = document.activeElement, kept = new Map([...host.children].map((x) => [x.fd, x]));
      const scrolls = [...host.querySelectorAll('.checks,.pk-list,.m-list')].map((x) => [x, x.scrollTop]);
      host.replaceChildren(...l.map((x) => { const id = fieldId(x), k = kept.get(id); if (k && ['points', 'meters', 'axes', 'select', 'check'].includes(x.t)) return k;        // 正在操作的欄位留著，焦點、樹和展開狀態才不會跑掉
         const n = field(x, d, changed, draw); n.fd = id; return n; }));
      scrolls.forEach(([x, y]) => { if (x.isConnected) x.scrollTop = y; });
      if (had && host.contains(had)) had.focus({preventScroll: true});
      if (v.model) tell(v.model);
    };
    const tell = (m) => [...host.children].forEach((x) => x.model?.(m));
    v.after = tell;
    draw();
    const pts = [...host.querySelectorAll('.f-points')], pick = host.querySelector('.f-meters') || (pts.length === 1 ? pts[0] : pts.length > 1 ? scatterDock(pts, d, g) : null);
    if (pick) {
      const mq = matchMedia('(min-width:1100px)'), col = g.querySelector('.b-side'), dock = () => { g.classList.toggle('tree', mq.matches); col.hidden = !mq.matches; pick.dock(col, mq.matches); };
      if (pick.sideTitle) { col.querySelector('h3').textContent = pick.sideTitle; col.setAttribute('aria-label', pick.sideTitle); }
      mq.addEventListener('change', dock); dock(); offTree = () => { mq.removeEventListener('change', dock); pick.stop(); };
    }
    const pg = curPage();
    if (t.page && pg) host.before(el(`<p class="muted">整頁時間是「${esc(pg.name)}」，這個小部件會跟著變。要用下面自己的期間，請勾「不跟著整頁時間」。</p>`));
    const pl = pagePlace();
    if (pl && ['data', 'keys'].includes(t.place)) host.before(el(`<p class="muted">整頁位置是「${esc(W.placeName(pl))}」，${d.type === 'kpi' ? '除了需量和通訊，' : d.type === 'lamps' ? '沒有自選迴路時，' : '總用電和分類合計'}會跟著換。要固定看全館，請勾「不跟著整頁位置」。</p>`));
    if (d.type === 'progress' && spotKeys().length) host.before(el('<p class="warn-t">目標是照下面選的對象填的。換了整頁位置，目標不會跟著變，要比全館的目標請勾「不跟著整頁位置」。</p>'));
    offPal = wirePalette(g.querySelector('[data-c]'), () => ({palette: d.opts.palette, colors: d.opts.colors}), (p, c) => { if (p) { d.opts.palette = p; d.opts.colors = c; } else { delete d.opts.palette; delete d.opts.colors; } host.querySelector('.f-meters')?.redraw(); changed(); }, board.palette, true, [d]);
    // 底圖：在預覽上拖曳數值的位置
    body.addEventListener('pointerdown', (e) => {
      const pin = e.target.closest('.pin'), p = pin && d.opts.points[+pin.dataset.i]; if (!p) return;
      const r = pin.parentElement.getBoundingClientRect(), hold = v.load; e.preventDefault(); clearTimeout(wait); v.run++; v.load = async () => {};
      const at = (x) => Math.round(Math.min(100, Math.max(0, x)) * 10) / 10;
      const move = (m) => { p.x = at((m.clientX - r.left) / r.width * 100); p.y = at((m.clientY - r.top) / r.height * 100); pin.style.left = p.x + '%'; pin.style.top = p.y + '%'; };
      const up = () => { removeEventListener('pointermove', move); removeEventListener('pointerup', up); removeEventListener('pointercancel', up); v.load = hold; changed(); };
      addEventListener('pointermove', move); addEventListener('pointerup', up); addEventListener('pointercancel', up);
    });
    g.querySelector('[data-ok]').onclick = () => {
      const bad = d.opts.ax && ['L', 'R'].find((k) => Plot.axErr(d.opts.ax[k]));
      if (bad) { g.querySelector('[data-stop]').textContent = `${Plot.NAMES[bad]}的最小值要比最大值小，改好才能套用`; g.querySelector(`[data-ax=${bad}] [data-k=lo]`).focus(); return; }
      pushUndo(); w.title = d.title; w.opts = d.opts; g.close(); done();
    };
  }

  // ---------------------------------------------------------------- 版面與互動
  const refresh = (v, w) => { const t = TYPES[w.type]; if (!t || document.hidden || v.zoom?.zoomed || (v.at && v.window().fixed)) return; if (!v.at || nowS() - v.at >= t.every - 1) v.load(); };
  const pushUndo = (snap) => { if (!B.draft) return; B.undo.push(snap || B.draft.widgets); syncUndoBtn(); };
  function close() {
    clearInterval(B.tick); clearTimeout(B.turn); clearTimeout(B.flipTimer); B.flipTimer = 0;
    if (B.dragCleanup) { B.dragCleanup(); B.dragCleanup = null; }
    B.views.forEach((v) => v.close()); B.views.clear();
    B.zooms.forEach((z) => z.close()); B.zooms.clear();
    if (B.grid) { B.grid.destroy(false); B.grid = null; }
  }
  function widthSelectHtml(w) {
    const cur = w.w || 6, has = L.WIDTH_PRESETS.some(([n]) => n === cur);
    const opts = [
      ...(has ? [] : [[cur, `${cur}/12`]]),
      ...L.WIDTH_PRESETS,
    ];
    return `<select class="w-width" aria-label="寬度" title="快速調整寬度">${opts.map(([n, lb]) => `<option value="${n}" ${n === cur ? 'selected' : ''}>${lb}</option>`).join('')}</select>`;
  }
  function wireInlineTitle(head, w, node) {
    const tbox = head.querySelector('.w-tbox');
    if (!tbox) return;
    const defName = (TYPES[w.type] || {name: '部件'}).name;
    const drawTitle = () => {
      const full = W.title(w);
      tbox.innerHTML = `<h3 class="w-title editable" title="${esc(full)}"></h3><button type="button" class="w-edit-title" aria-label="修改抬頭" title="修改抬頭">${ICONS.pencil}</button>`;
      const h3 = tbox.querySelector('h3'), pen = tbox.querySelector('.w-edit-title');
      h3.textContent = full;
      let downAt = null;
      h3.addEventListener('pointerdown', (e) => { if (e.button === 0) downAt = [e.clientX, e.clientY]; });
      h3.addEventListener('pointerup', (e) => {
        if (!downAt) return;
        const d = Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]);
        downAt = null;
        if (d < 5) startEdit();
      });
      h3.addEventListener('pointercancel', () => { downAt = null; });
      pen.addEventListener('pointerdown', (e) => e.stopPropagation());
      pen.addEventListener('mousedown', (e) => e.stopPropagation());
      pen.onclick = (e) => { e.stopPropagation(); startEdit(); };
    };
    const startEdit = () => {
      if (!B.draft || tbox.querySelector('.w-title-in')) return;
      const inp = document.createElement('input');
      inp.type = 'text';
      inp.className = 'w-title-in';
      inp.maxLength = 80;
      inp.placeholder = defName;
      inp.value = w.title || '';
      inp.setAttribute('aria-label', '修改抬頭');
      tbox.replaceChildren(inp);
      node.classList.add('editing-title');
      inp.focus();
      inp.select();
      let composing = false, finished = false;
      const stop = (e) => e.stopPropagation();
      inp.addEventListener('pointerdown', stop);
      inp.addEventListener('mousedown', stop);
      inp.addEventListener('touchstart', stop);
      inp.addEventListener('compositionstart', () => { composing = true; });
      inp.addEventListener('compositionend', () => { composing = false; });
      const finish = (save) => {
        if (finished) return;
        finished = true;
        node.classList.remove('editing-title');
        if (save) {
          const val = inp.value.trim().slice(0, 80);
          if (val !== (w.title || '')) {
            pushUndo();
            w.title = val;
          }
        }
        drawTitle();
      };
      inp.addEventListener('keydown', (e) => {
        e.stopPropagation();
        if (e.key === 'Enter') {
          if (composing || e.isComposing || e.keyCode === 229) return;
          e.preventDefault();
          finish(true);
        } else if (e.key === 'Escape') {
          e.preventDefault();
          finish(false);
        }
      });
      inp.addEventListener('blur', () => finish(true));
    };
    drawTitle();
  }
  function updateWidthSelect(node, w) {
    const sel = node.querySelector('.w-width');
    if (!sel) return;
    const tmp = el(widthSelectHtml(w));
    sel.replaceWith(tmp);
    wireWidthSelect(tmp, node, w);
  }
  function wireWidthSelect(sel, node, w) {
    const stop = (e) => e.stopPropagation();
    sel.addEventListener('pointerdown', stop);
    sel.addEventListener('mousedown', stop);
    sel.onchange = () => {
      let nw = +sel.value;
      const [minW] = L.minSizeOf(w);
      if (nw < minW) { nw = minW; say(`這個小部件最小寬度是 ${minW} 欄`, 'warn-t'); }
      if (nw === w.w) { updateWidthSelect(node, w); return; }
      pushUndo();
      const nx = Math.min(w.x, L.COLS - nw);
      B.grid.update(node, {x: nx, w: nw});
      sync();
      updateWidthSelect(node, w);
      say(`寬度已調成 ${nw}／12`);
    };
  }
  function fill(node, w) {
    const edit = !!B.draft, box = node.querySelector('.grid-stack-item-content');
    const fullTitle = W.title(w), hasFlip = !!TYPES[w.type]?.page, hasTbl = W.TABULAR.has(w.type);
    box.innerHTML = `<div class="w-head">${edit ? '<div class="w-tbox"></div>' : `<div class="w-tw"><h3 class="w-title" title="${esc(fullTitle)}"></h3><span class="w-place" hidden></span><span class="w-span muted" hidden></span><button type="button" class="w-back text" data-a="back" hidden></button></div>`}<div class="w-act">${edit
      ? `${widthSelectHtml(w)}<button type="button" class="w-ico" data-a="set" aria-label="設定" title="設定">${ICONS.settings}</button><button type="button" class="w-ico" data-a="dup" aria-label="複製" title="複製">${ICONS.copy}</button><button type="button" class="w-ico" data-a="rm" aria-label="移除" title="移除">${ICONS.trash}</button>`
      : `${hasFlip ? '<button type="button" class="w-ico w-x" data-a="prev" aria-label="往前一期" title="往前一期" hidden>‹</button><button type="button" class="w-ico w-x" data-a="next" aria-label="往後一期" title="往後一期" hidden>›</button>' : ''}${hasTbl ? `<button type="button" class="w-ico w-x" data-a="tbl" aria-label="看表格" title="看表格" aria-pressed="false">${ICONS.table}</button>` : ''}<details class="w-dl"><summary class="w-ico" aria-label="下載" title="下載">${ICONS.download}</summary><div>${hasFlip ? '<button type="button" class="w-m" data-a="prev" hidden>往前一期</button><button type="button" class="w-m" data-a="next" hidden>往後一期</button>' : ''}${hasTbl ? '<button type="button" class="w-m" data-a="tbl">看表格</button>' : ''}<button type="button" data-a="xlsx">Excel</button><button type="button" data-a="csv">CSV</button><button type="button" data-a="png">圖片</button></div></details><button type="button" class="w-ico" data-a="big" aria-label="放大" title="放大">${ICONS.expand}</button>`
    }</div></div><div class="w-body"></div>`;
    if (edit) {
      wireInlineTitle(box.querySelector('.w-head'), w, node);
      wireWidthSelect(box.querySelector('.w-width'), node, w);
      node.tabIndex = 0;
      node.onkeydown = (e) => {
        if (e.target !== node || !B.draft || !B.grid) return;
        const dirs = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[e.key];
        if (!dirs) return;
        e.preventDefault();
        sync();
        const before = copy(B.draft.widgets);
        const [dx, dy] = dirs, [minW, minH] = L.minSizeOf(w);
        if (e.shiftKey) {
          const nw = Math.max(minW, Math.min(L.COLS, w.w + dx)), nh = Math.max(minH, Math.min(40, w.h + dy));
          if (nw === w.w && nh === w.h) return;
          B.grid.update(node, {x: Math.min(w.x, L.COLS - nw), w: nw, h: nh});
          sync();
          if (JSON.stringify(before) !== JSON.stringify(B.draft.widgets)) {
            pushUndo(before);
            updateWidthSelect(node, w);
            say(`寬 ${w.w}／12，高 ${w.h}`);
          }
          node.focus();
          return;
        }
        if (dy !== 0) {
          const next = L.moveVertical(before, w.id, dy);
          if (!next || JSON.stringify(before) === JSON.stringify(next)) return;
          pushUndo(before);
          applyWidgets(next);
          document.querySelector(`#b-grid .grid-stack-item[gs-id="${w.id}"]`)?.focus();
          return;
        }
        const nx = Math.max(0, Math.min(L.COLS - w.w, w.x + dx));
        if (nx === w.x) return;
        B.grid.update(node, {x: nx, y: w.y});
        sync();
        if (JSON.stringify(before) !== JSON.stringify(B.draft.widgets)) pushUndo(before);
        node.focus();
      };
    } else {
      box.querySelector('h3').textContent = fullTitle;
      node.removeAttribute('tabindex');
      node.onkeydown = null;
    }
    const old = B.views.get(w.id); if (old) old.close();
    const oldZ = B.zooms.get(w.id); if (oldZ) { oldZ.close(); B.zooms.delete(w.id); }
    let v;
    const z = makeZoom(w, {getFlip: () => v?.flip || null, getActual: () => v?.actual || null});
    v = new W.View(box.querySelector('.w-body'), w, lookOf(B.draft || B.cur), false, z, curPage);
    if (!edit) {
      v.after = () => syncCardHead(node, w);
      v.onResize = () => fitHead(box.querySelector('.w-head'));
    }
    if (z) { B.zooms.set(w.id, z); z.on((_, reason) => { if (reason !== 'limit') v.load(!W.LINES.has(w.type)); }); }
    B.views.set(w.id, v); if (!edit) syncCardHead(node, w); v.load();
    const head = box.querySelector('.w-head');
    head.querySelector('.w-act').addEventListener('pointerdown', (e) => { if (e.target.closest('button,summary,select')) e.stopPropagation(); });
    head.onclick = (e) => {
      const btn = e.target.closest('[data-a]'); if (!btn || btn.disabled) return;
      const a = btn.dataset.a;
      const menu = btn.closest('details'); if (menu) menu.open = false;
      if (a === 'big') enlarge(w);
      else if (a === 'tbl') { v.toggleTable(); syncCardHead(node, w); }
      else if (a === 'prev' || a === 'next' || a === 'back') {
        const next = a === 'back' ? null : W.stepFlip(w, v.flip, a === 'prev' ? -1 : 1);
        applyWidgetFlip(v, z, w, next, () => syncCardHead(node, w));
      }
      else if (a === 'set') settings(w, () => fill(node, w));
      else if (a === 'dup') { pushUndo(); add({...copy(w), id: newId(), x: undefined, y: undefined}); }
      else if (a === 'rm') {
        pushUndo();
        const nm = W.title(w);
        v.close(); B.views.delete(w.id); z?.close(); B.zooms.delete(w.id);
        B.grid.removeWidget(node);
        B.draft.widgets = B.draft.widgets.filter((x) => x !== w);
        sync();
        say(`已移除「${nm}」，按「復原」可以拿回來`);
      } else { const ld = a === 'png' ? null : v.loaded; saveAs(a, w, v.model, lookOf(B.cur), say, ld ? ld.range : (z && z.zoomed ? z.range : null), ld ? ld.page : curPage(), ld ? ld.flip : v.flip, ld ? ld.actual : v.actual, v.asTable); }
    };
  }
  const place = (w, at = {}) => {
    const [minW, minH] = L.minSizeOf(w);
    const n = B.grid.addWidget({id: w.id, x: w.x, y: w.y, w: w.w, h: w.h, minW, minH, ...(w.x == null ? {autoPosition: true} : {}), ...at});
    fill(n, w);
    return n;
  };
  const sync = () => { if (!B.draft || !B.grid) return; B.grid.engine.nodes.forEach((n) => { const w = B.draft.widgets.find((x) => x.id === n.id); if (w) Object.assign(w, {x: n.x, y: n.y, w: n.w, h: n.h}); }); };
  function applyWidgets(nextWidgets) {
    if (!B.draft) return;
    B.draft.widgets = copy(nextWidgets);
    const y = scrollY;
    render();
    scrollTo(0, y);
  }
  function add(w) {
    if (B.draft.widgets.length >= 40) return say('一個儀表板最多 40 個小部件', 'bad-t');
    B.draft.widgets.push(w); const n = place(w); sync(); n.scrollIntoView({block: 'nearest'}); $('#b-none').hidden = true;
    return n;
  }
  function addType(type, at = {}) {
    pushUndo();
    const t = TYPES[type], w = {id: newId(), type, title: '', w: t.size[0], h: t.size[1], ...at, opts: copy(t.opts)}, n = add(w);
    if (n && t.fields.length) settings(w, () => fill(n, w));
  }
  function showBadge(node, w) {
    let b = node.querySelector('.b-size-badge');
    if (!b) { b = el('<span class="b-size-badge"></span>'); node.append(b); }
    b.textContent = `寬 ${w}／12`;
  }
  function hideBadge(node) { node.querySelector('.b-size-badge')?.remove(); }
  function mount(b) {
    const edit = !!B.draft, host = $('#b-grid'), narrow = innerWidth < NARROW, one = narrow && !edit; B.one = one;
    let cell = CELL;
    if (B.kiosk) { const rows = Math.max(1, ...b.widgets.map((w) => w.y + w.h)); cell = Math.max(one ? CELL : 44, Math.floor((innerHeight - $('#b-kiosk').offsetHeight - 16) / rows)); }
    B.grid = GridStack.init({
      column: one ? 1 : 12, cellHeight: cell, margin: 7, float: false, staticGrid: !edit,
      handle: '.w-head', acceptWidgets: edit ? '.pal' : false,
      alwaysShowResizeHandle: edit,
      resizable: {handles: 'n, ne, e, se, s, sw, w, nw'},
    }, host);
    let row = 0;                                                           // 窄畫面照版面由上到下、由左到右排成一欄
    B.grid.batchUpdate(); [...b.widgets].sort((x, y) => x.y - y.y || x.x - y.x).forEach((w) => { place(w, one ? {x: 0, y: row, w: 1} : {}); row += w.h; }); B.grid.batchUpdate(false);
    if (edit) {
      B.grid.on('change', sync);
      GridStack.setupDragIn('#b-pal .pal', {appendTo: 'body', helper: 'clone'});
      B.grid.on('dropped', (e, _, n) => { const type = n.el.dataset.type, at = {x: n.x, y: n.y}; B.grid.removeWidget(n.el); sync(); addType(type, at); });

      // 拖曳並排偵測 + 落點提示 + 即時寬度標籤（鎖定起拖時的原位置，避免 GridStack 推開目標造成閃爍或觸控失效）
      let preDrag = null, preRects = [], beside = null, hintEl = null, lastPtr = null;
      const clearHint = () => { hintEl?.remove(); hintEl = null; beside = null; };
      const updateBeside = (dragId, cx, cy) => {
        lastPtr = [cx, cy];
        const gr = host.getBoundingClientRect();
        let hit = null;
        for (const item of preRects) {
          if (item.id === dragId) continue;
          const r = item.rect;
          if (cy >= r.top && cy <= r.bottom && cx >= r.left && cx <= r.right) {
            const rel = (cx - r.left) / Math.max(1, r.width);
            if (rel <= 0.36) hit = {id: item.id, side: 'left', rect: r};
            else if (rel >= 0.64) hit = {id: item.id, side: 'right', rect: r};
            break;
          }
        }
        if (!hit || !preDrag) { clearHint(); return; }
        const res = L.placeBeside(preDrag, dragId, hit.id, hit.side);
        beside = {targetId: hit.id, side: hit.side, res};
        if (!hintEl) { hintEl = el('<div class="b-drop-hint"><span></span></div>'); host.append(hintEl); }
        const half = Math.max(48, hit.rect.width * 0.48);
        hintEl.style.left = (hit.side === 'left' ? hit.rect.left - gr.left : hit.rect.right - gr.left - half) + 'px';
        hintEl.style.top = (hit.rect.top - gr.top) + 'px';
        hintEl.style.width = half + 'px';
        hintEl.style.height = hit.rect.height + 'px';
        hintEl.classList.toggle('bad', !res.ok);
        hintEl.firstChild.textContent = res.ok
          ? `${hit.side === 'left' ? '放在左邊' : '放在右邊'}，寬 ${res.placed.w}／12`
          : '這列放不下，放開會換到下一列';
      };

      let onMove = null, onTouch = null;
      const stopTracking = () => {
        if (onMove) { removeEventListener('pointermove', onMove, true); removeEventListener('mousemove', onMove, true); onMove = null; }
        if (onTouch) { removeEventListener('touchmove', onTouch, true); onTouch = null; }
      };
      B.grid.on('dragstart', (e, elNode) => {
        lastPtr = null;
        sync();
        preDrag = copy(B.draft.widgets);
        preRects = [...host.querySelectorAll('.grid-stack-item[gs-id]')].map((item) => ({
          id: item.gridstackNode?.id || item.getAttribute('gs-id'),
          rect: item.getBoundingClientRect(),
        }));
        const id = elNode.gridstackNode?.id;
        showBadge(elNode, elNode.gridstackNode?.w || 6);
        onMove = (ev) => updateBeside(id, ev.clientX, ev.clientY);
        onTouch = (ev) => { const pt = ev.touches && ev.touches[0]; if (pt) updateBeside(id, pt.clientX, pt.clientY); };
        addEventListener('pointermove', onMove, true);
        addEventListener('mousemove', onMove, true);
        addEventListener('touchmove', onTouch, {capture: true, passive: true});
        B.dragCleanup = () => { stopTracking(); clearHint(); hideBadge(elNode); preRects = []; };
      });
      B.grid.on('dragstop', (e, elNode) => {
        stopTracking();
        B.dragCleanup = null;
        hideBadge(elNode);
        const dragId = elNode.gridstackNode?.id;
        const pick = beside;
        clearHint();
        preRects = [];
        if (pick && preDrag) {
          if (pick.res.ok) {
            const next = pick.res.widgets, placedW = pick.res.placed.w;
            pushUndo(preDrag);
            preDrag = null;
            setTimeout(() => { applyWidgets(next); say(`已並排（寬 ${placedW}／12）`); }, 0);
            return;
          }
          // 真的放不下時，那一列不動，被拖的放到那一列下方
          const next = L.placeBelowRow(preDrag, dragId, pick.targetId) || copy(preDrag);
          const reason = pick.res.reason;
          if (JSON.stringify(preDrag) !== JSON.stringify(next)) pushUndo(preDrag);
          preDrag = null;
          setTimeout(() => { applyWidgets(next); say(reason, 'warn-t'); }, 0);
          return;
        }
        // 若拖到有空位但差幾欄的區域，自動縮成空位寬度
        if (preDrag && lastPtr && dragId) {
          const gr = host.getBoundingClientRect(), colW = gr.width / L.COLS;
          const dropX = (lastPtr[0] - gr.left) / Math.max(1, colW), dropY = Math.max(0, Math.floor((lastPtr[1] - gr.top) / CELL));
          const gap = L.fitIntoGap(preDrag, dragId, dropX, dropY);
          if (gap) {
            pushUndo(preDrag);
            const next = preDrag.map((w) => w.id === dragId ? {...w, x: gap.x, y: gap.y, w: gap.w} : w);
            preDrag = null;
            setTimeout(() => { applyWidgets(next); say(`已自動縮成空位寬度（寬 ${gap.w}／12）`); }, 0);
            return;
          }
        }
        sync();
        if (preDrag && JSON.stringify(preDrag) !== JSON.stringify(B.draft.widgets)) pushUndo(preDrag);
        preDrag = null;
      });

      let preResize = null;
      B.grid.on('resizestart', (e, elNode) => {
        sync();
        preResize = copy(B.draft.widgets);
        showBadge(elNode, elNode.gridstackNode?.w || 6);
      });
      B.grid.on('resize', (e, elNode) => {
        if (elNode.gridstackNode) showBadge(elNode, elNode.gridstackNode.w);
      });
      B.grid.on('resizestop', (e, elNode) => {
        hideBadge(elNode);
        sync();
        const id = elNode.gridstackNode?.id, w = B.draft.widgets.find((x) => x.id === id);
        if (w) updateWidthSelect(elNode, w);
        if (preResize && JSON.stringify(preResize) !== JSON.stringify(B.draft.widgets)) pushUndo(preResize);
        preResize = null;
      });
    }
    B.tick = setInterval(() => { b.widgets.forEach((w) => { const v = B.views.get(w.id); if (v) refresh(v, w); }); if (!edit) follow(); syncTimes(); if (B.kiosk) $('#b-now').textContent = `${toDate(nowS())} ${hm(nowS())}`; }, 5000);
    if (B.kiosk && b.rotate_s) B.turn = setTimeout(() => { const l = listed().filter((x) => x.widgets.length); if (l.length > 1) show(l[(l.findIndex((x) => x.id === b.id) + 1) % l.length].id); }, b.rotate_s * 1000);
  }
  // 別人改了版面，看的人（尤其是大螢幕）一分鐘內跟著更新
  async function follow() {
    if (document.hidden || nowS() - B.seen < 60) return;
    B.seen = nowS();
    try { const d = await api('dashboards'), n = d.boards.find((x) => x.id === B.id); if (n && B.cur && n.rev !== B.cur.rev) await freshSite(d.boards); if (shown !== 'boards' || B.draft || document.querySelector('dialog[open]')) return; const same = n && B.cur && n.rev === B.cur.rev && d.boards.map((x) => x.id).join() === B.boards.map((x) => x.id).join(); B.boards = d.boards; if (!same) render(); } catch { /* 下一輪再試 */ }
  }
  const listed = () => B.boards.filter((b) => !B.cat || b.category === B.cat);
  const show = (id) => { B.id = id; history.replaceState(null, '', '#boards/' + encodeURIComponent(id)); render(); };

  // ---------------------------------------------------------------- 儀表板設定
  function boardDialog(b, isNew, done) {
    const d = copy(b), cats = [...new Set(B.boards.map((x) => x.category).filter(Boolean))];
    let offPal;
    const g = dialog('cfg', `<form class="form"><div class="head"><h2>${isNew ? '新增儀表板' : '儀表板設定'}</h2><button type="button" class="w-ico b-close" data-close aria-label="關閉" title="關閉">${ICONS.close}</button></div><label>名稱<input name="name" maxlength="40" required></label><label>分類<input name="category" maxlength="20" list="b-cats" placeholder="選現有的，或輸入新的分類"><datalist id="b-cats">${cats.map((c) => `<option value="${esc(c)}">`).join('')}</datalist></label>
      <label class="check"><input type="checkbox" name="viewer" ${d.viewer ? 'checked' : ''}>檢視者也看得到</label><label>全螢幕時，幾秒換下一個（0 是不換）<input type="number" name="rotate_s" min="0" max="3600" value="${d.rotate_s}"></label><div class="form" data-c>${paletteField(d.palette, d.colors, false)}</div>
      <div class="seg"><button type="submit" class="main">${isNew ? '建立並開始排版' : '套用'}</button><button type="button" data-close>取消</button></div></form>`, () => { if (offPal) offPal(); });
    const f = g.querySelector('form'), E = f.elements; E.name.value = d.name; E.category.value = d.category;
    offPal = wirePalette(g.querySelector('[data-c]'), () => d, (p, c) => { d.palette = p; d.colors = c; }, 'delta', false, b.widgets);
    f.onsubmit = (e) => { e.preventDefault(); if (!E.name.value.trim()) return; Object.assign(b, {name: E.name.value.trim(), category: E.category.value.trim(), viewer: E.viewer.checked, rotate_s: Math.min(3600, Math.max(0, Math.round(+E.rotate_s.value || 0))), palette: d.palette, colors: d.palette === 'custom' ? d.colors : []}); g.close(); done(); };
  }
  const blank = () => ({id: 'b' + newId().slice(1), name: '', category: B.cat, viewer: false, rotate_s: 0, palette: 'delta', colors: [], span: '', place: '', rev: 0, widgets: []});
  const begin = (b, fresh) => { B.draft = b; B.fresh = fresh; B.undo.clear(); render(); };
  async function store() {
    sync();
    const btn = $('#b-save'); btn.disabled = true; say('儲存中…');
    try { const b = await post('dashboards/save', B.draft); B.draft = null; B.undo.clear(); await reload(); B.cat = B.cat && b.category !== B.cat ? '' : B.cat; show(b.id); say('已儲存', 'good'); }
    catch (e) { btn.disabled = false; say(e.message, 'bad-t'); $('#b-as').hidden = B.fresh; }
  }
  const reload = async () => { const d = await api('dashboards'); await freshSite(d.boards); B.boards = d.boards; B.can = d.can_edit; };
  async function manage(what, b) {
    try {
      if (what === 'del') { await post('dashboards/remove', {id: b.id, rev: b.rev}); B.id = null; }
      else { const l = B.boards.map((x) => x.id), v = listed(), i = v.findIndex((x) => x.id === b.id), o = v[i + (what === 'left' ? -1 : 1)]; if (!o) return; const p = l.indexOf(b.id), q = l.indexOf(o.id); [l[p], l[q]] = [l[q], l[p]]; await post('dashboards/order', {ids: l}); }
      await reload(); render(); if (what === 'del') say(`已刪除「${b.name}」，90 天內可從「更多 › 回收桶」還原`, 'good');
    } catch (e) { say(e.message, 'bad-t'); }
  }
  async function openBoardTrash() {
    const g = dialog('', `<div class="head"><h2>儀表板回收桶</h2><button type="button" data-close>關閉</button></div><p class="muted" id="bt-note">保留 90 天，最多 50 個，超過會自動刪除最舊的。</p><p role="status" id="bt-msg"></p><div id="bt-list" class="scroll"><p class="muted">載入中…</p></div>`);
    try {
      const r = await api('dashboards/trash');
      g.querySelector('#bt-note').textContent = `保留 ${r.keep_days} 天，最多 ${r.keep_max} 個，超過會自動刪除最舊的。`;
      g.querySelector('#bt-list').innerHTML = r.items.length ? `<table class="stack"><thead><tr><th scope="col">名稱</th><th scope="col">誰刪的</th><th scope="col">刪除時間</th><th scope="col">剩餘</th><th scope="col">動作</th></tr></thead><tbody>${r.items.map((x) => `<tr><th scope="row">${esc(x.name)}</th><td>${esc(x.who || '—')}</td><td>${toDate(x.deleted).slice(0, 4)}/${when(x.deleted)}</td><td>剩 ${x.days_left} 天</td><td><button type="button" data-rt="${x.id}">還原</button></td></tr>`).join('')}</tbody></table>` : '<p class="empty">回收桶是空的</p>';
      g.querySelectorAll('[data-rt]').forEach((btn) => btn.onclick = async () => {
        btn.disabled = true;
        try {
          const b = await post('dashboards/restore', {id: +btn.dataset.rt});
          await reload(); B.cat = ''; g.close(); show(b.id); say(`已還原「${b.name}」`, 'good');
        } catch (e) {
          btn.disabled = false;
          const m = g.querySelector('#bt-msg'); m.className = 'bad-t'; m.textContent = e.message;
        }
      });
    } catch (e) { const m = g.querySelector('#bt-msg'); m.className = 'bad-t'; m.textContent = e.message; }
  }

  // ---------------------------------------------------------------- 全螢幕
  function kiosk(on) {
    B.kiosk = on; B.tmp = B.tmpPlace = null; B.flip = null; document.body.classList.toggle('kiosk', on);
    if (on) { const r = document.documentElement.requestFullscreen; if (r) r.call(document.documentElement).catch(() => {}); } else if (document.fullscreenElement) document.exitFullscreen();
    render();
  }
  document.addEventListener('fullscreenchange', () => { if (!document.fullscreenElement && B.kiosk) kiosk(false); else if (B.kiosk) render(); });
  addEventListener('resize', () => { if (shown === 'boards' && B.cur && !B.draft && (B.kiosk || B.one !== innerWidth < NARROW)) { clearTimeout(B.rs); B.rs = setTimeout(() => { if (shown === 'boards') render(); }, 300); } });
  addEventListener('beforeunload', (e) => { if (B.draft) e.preventDefault(); });
  addEventListener('keydown', (e) => {
    if (shown !== 'boards' || !B.draft || document.querySelector('dialog[open]')) return;
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) {
      const prev = B.undo.undo();
      if (prev) { e.preventDefault(); applyWidgets(prev); say('已復原上一步'); }
    }
  });

  function render() {
    close();
    const cats = [...new Set(B.boards.map((b) => b.category).filter(Boolean))];
    if (B.cat && !cats.includes(B.cat)) B.cat = '';
    const edit = !!B.draft, b = B.draft || B.boards.find((x) => x.id === B.id) || listed()[0], view = $('#view');
    B.cur = b || null; if (b && !edit) B.id = b.id;
    if (edit || B.tmp && B.tmp.id !== b?.id) B.tmp = null;
    if (edit || B.tmpPlace && B.tmpPlace.id !== b?.id) B.tmpPlace = null;
    if (edit || B.flip && B.flip.id !== b?.id) B.flip = null;
    $('#subtitle').textContent = edit
      ? '拖曳標題移動或並排（觸控請長按標題），拉四邊與四角調整大小，點抬頭直接改名'
      : b ? [b.category, B.can && !b.viewer ? '檢視者看不到' : '', B.can && !B.kiosk ? '按「編輯」可並排、縮放與改抬頭' : ''].filter(Boolean).join('・') : '';
    if (!b) { view.innerHTML = `<section class="card"><p class="empty">${B.can ? '還沒有儀表板' : '目前沒有開放給你的儀表板'}</p>${B.can ? '<div class="seg"><button type="button" class="main" id="b-new">新增儀表板</button><button type="button" id="b-trash">回收桶</button></div>' : ''}</section>`; const n = $('#b-new'); if (n) n.onclick = create; const tr = $('#b-trash'); if (tr) tr.onclick = openBoardTrash; return; }
    const linkChk = `<label class="b-link"><input type="checkbox" id="b-link" ${B.link ? 'checked' : ''}>框選放大時，其他趨勢圖一起放大</label>`;
    const tabs = B.kiosk ? `<div id="b-kiosk"><h2>${esc(b.name)}</h2>${pagePlace() ? `<span class="w-place">${esc(W.placeName(pagePlace()))}</span>` : ''}${curPage() ? `<span class="muted">${esc(curPage().name)}</span>` : ''}<span class="muted" id="b-now">${toDate(nowS())} ${hm(nowS())}</span><button type="button" id="b-exit">離開全螢幕</button></div>`
      : edit ? `<div class="b-bar"><h2>${esc(b.name)}</h2><div class="seg">${linkChk}<button type="button" id="b-undo" title="復原上一步小部件版面或抬頭修改（不含儀表板設定）" ${B.undo.canUndo ? '' : 'disabled'}>${ICONS.undo}<span>復原</span></button><button type="button" id="b-tidy">${ICONS.tidy}<span>自動排整齊</span></button><button type="button" id="b-cfg">儀表板設定</button><button type="button" id="b-drop">放棄修改</button><button type="button" id="b-as" hidden>另存成新的</button><button type="button" class="main" id="b-save">儲存</button></div></div>`
        : `${cats.length > 1 ? `<div class="seg" role="group" aria-label="分類">${['', ...cats].map((c) => `<button type="button" data-cat="${esc(c)}" aria-pressed="${c === B.cat}">${esc(c || '全部')}</button>`).join('')}</div>` : ''}
        <div class="b-bar"><div class="b-tabs" role="group" aria-label="儀表板">${listed().map((x) => `<button type="button" data-b="${esc(x.id)}" aria-pressed="${x.id === b.id}">${esc(x.name)}</button>`).join('')}</div>
        <div class="seg">${linkChk}<button type="button" id="b-full">全螢幕</button>${B.can ? `<button type="button" id="b-edit" class="wide">編輯</button><details class="b-more wide"><summary>更多</summary><div><button type="button" id="b-new">新增儀表板</button><button type="button" id="b-dup">複製這個</button><button type="button" id="b-left">往前移</button><button type="button" id="b-right">往後移</button><button type="button" id="b-trash">回收桶</button><button type="button" id="b-del">刪除這個</button></div></details>` : ''}</div></div>`;
    view.innerHTML = `${tabs}${B.kiosk ? '' : `<div class="b-page">${pageBar()}${placeBar()}</div>`}<p id="b-msg" role="status" class="muted"></p><div class="b-main ${edit ? 'edit' : ''}"><div class="b-area"><p class="empty" id="b-none" ${b.widgets.length ? 'hidden' : ''}>${edit ? '從清單拖小部件到這裡，或直接點一下加入' : '這個儀表板還沒有小部件'}</p><div class="grid-stack" id="b-grid"></div></div>
      ${edit ? `<aside class="card" id="b-pal"><h2>小部件</h2>${W.CATS.map((c) => `<div><h3 class="muted">${c}</h3>${Object.entries(TYPES).filter(([, t]) => t.cat === c && (!t.need || t.need())).map(([k, t]) => `<div class="pal grid-stack-item" data-type="${k}" gs-w="${t.size[0]}" gs-h="${t.size[1]}" tabindex="0" role="button"><div class="grid-stack-item-content">${t.name}${t.eng ? ' <small class="muted">檢視者看不到內容</small>' : ''}</div></div>`).join('')}</div>`).join('')}</aside>` : ''}</div>`;
    mount(b); syncTimes(); wireSpan(); wirePlace();
    const on = (id, fn) => { const x = $(id); if (x) x.onclick = fn; };
    const lk = $('#b-link'); if (lk) lk.onchange = (e) => { B.link = e.target.checked; };
    if (B.kiosk) return on('#b-exit', () => kiosk(false));
    if (edit) {
      on('#b-undo', () => { const prev = B.undo.undo(); if (prev) { applyWidgets(prev); say('已復原上一步'); } syncUndoBtn(); });
      on('#b-tidy', () => { sync(); pushUndo(); applyWidgets(L.tidyLayout(B.draft.widgets)); say('已自動排整齊，不喜歡可按「復原」'); });
      on('#b-cfg', () => boardDialog(B.draft, false, () => { sync(); render(); }));
      on('#b-save', store);
      on('#b-as', () => { Object.assign(B.draft, {id: blank().id, rev: 0, name: (B.draft.name + '（副本）').slice(0, 40)}); B.fresh = true; store(); });
      on('#b-drop', (e) => { const x = e.target; if (!x.dataset.sure) { x.dataset.sure = 1; x.textContent = '確定放棄？'; return; } B.draft = null; B.undo.clear(); render(); });
      document.querySelectorAll('.pal').forEach((p) => { p.onclick = () => addType(p.dataset.type); p.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); addType(p.dataset.type); } }; });
      return;
    }
    document.querySelectorAll('[data-cat]').forEach((x) => x.onclick = () => { B.cat = x.dataset.cat; const l = listed(); show(l.some((y) => y.id === B.id) ? B.id : l[0].id); });
    document.querySelectorAll('[data-b]').forEach((x) => x.onclick = () => show(x.dataset.b));
    on('#b-full', () => kiosk(true)); on('#b-edit', () => begin(copy(b), false)); on('#b-new', create);
    on('#b-dup', () => begin({...copy(b), id: blank().id, rev: 0, name: (b.name + '（副本）').slice(0, 40)}, true));
    on('#b-left', () => manage('left', b)); on('#b-right', () => manage('right', b)); on('#b-trash', openBoardTrash);
    on('#b-del', (e) => { const x = e.target; if (!x.dataset.sure) { x.dataset.sure = 1; x.textContent = '確定刪除？會移到回收桶，90 天內可以還原'; return; } manage('del', b); });
  }
  const create = () => { const b = blank(); boardDialog(b, true, () => begin(b, true)); };

  async function page(alive) {
    await vendors(); await reload();
    if (!alive()) return;
    B.seen = nowS(); B.tmp = B.tmpPlace = null; B.flip = null; clearPlots();
    if (!B.draft) { const want = decodeURIComponent(location.hash.split('/')[1] || ''); if (B.boards.some((b) => b.id === want)) { B.id = want; if (!listed().some((b) => b.id === want)) B.cat = ''; } }
    render();
    onTheme(() => { B.views.forEach((v) => v.load(true)); B.openViews.forEach((v) => v.load(true)); });
    plots.push(() => { close(); if (B.kiosk) { B.kiosk = false; document.body.classList.remove('kiosk'); if (document.fullscreenElement) document.exitFullscreen(); } document.querySelectorAll('dialog.b-dlg').forEach((d) => d.close()); });
  }
  return ['儀表板', page, 0];
})();
