'use strict';
// 從樹選點位：儀表板設定視窗共用。樹和「用電階層」頁同一套組法，這裡只負責挑點位，不顯示用電數字
const Pick = (() => {
  const LIMIT = 100, VIRTUAL = '*virtual', SUMS = [['power_kw', '合計功率'], ['energy_kwh', '合計用電量']];
  let last = 'place';                       // 上次看哪一種，下次開視窗沿用
  const el = (html) => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstElementChild; };
  const used = (q) => SITE.circuits.some((c) => c.quantities.includes(q));
  const first = (qs) => [...TR_FIRST.filter((q) => qs.includes(q)), ...qs.filter((q) => !TR_FIRST.includes(q))];
  // 整個電表加入時代表它的那一個：可以選的裡面，功率 → 用電量 → 第一個
  const main = (c, can = null) => { const q = first(c.quantities).find((x) => !can || can(x, false)); return q ? `${c.id}:${q}` : ''; };
  const nameOf = (key) => ownName(key) || !circuitOf(key.slice(0, key.lastIndexOf(':'))) && SUMS.find(([q]) => q === qOf(key))?.[1] || SITE.quantities[qOf(key)].name;
  /** 這個節點自己的點位：[{key, name, sub, text, sum}] */
  function points(n, can = null) {
    const c = circuitOf(n.key);
    if (c) return first(c.quantities).filter((q) => !can || can(q, false)).map((q) => { const key = `${c.id}:${q}`, Q = SITE.quantities[q], tag = pointTag(key), own = ownName(key); return {key, name: own || Q.name, sub: [own ? Q.name : '', Q.unit, tag].filter(Boolean).join('・'), text: [own, Q.name, tag].join('\n').toLowerCase()}; });
    const group = n.key === 'total' || SITE.places.includes(n.key) || (SITE.equips || []).includes(n.key) || !!SITE.boards?.[n.key];
    return group ? SUMS.filter(([q]) => used(q) && (!can || can(q, true))).map(([q, name]) => ({key: `${n.key}:${q}`, name, sub: SITE.quantities[q].unit, text: name, sum: true})) : [];
  }
  /** 樹上有哪些點位因為累積量規則被拿掉（沒有就回傳空字串） */
  function omitted(roots, can) {
    if (!can) return '';
    let anyCounter = false, sumOnly = false;
    const walk = (n) => {
      for (const p of points(n)) {
        const q = qOf(p.key);
        if (!can(q, !!p.sum) && SITE.quantities[q]?.counter) {
          if (!p.sum || !can(q, false)) anyCounter = true;
          else sumOnly = true;
        }
      }
      n.kids.forEach(walk);
    };
    roots.forEach(walk);
    return anyCounter ? '累積量（例如度數）不能用在這裡，沒有列出' : sumOnly ? '合計用電量不能用在這裡，沒有列出' : '';
  }
  /** 最上層的節點。樹上沒有的（不算用電的電表、虛擬點位）也要找得到 */
  function build(r, view) {
    const N = trBuild(r, view), real = SITE.circuits.filter((c) => c.role !== 'virtual'), by = view === 'equip' ? 'equip' : 'spot', of = view === 'equip' ? 'eq.' : 'loc.';
    if (view !== 'feeder') real.filter((c) => c[by] && !N.has(c.id)).forEach((c) => { const p = N.get(of + c[by].join('/')); if (p) { const n = {key: c.id, name: c.name, parent: p.key, kind: 'circuit', check: '', kids: []}; N.set(c.id, n); p.kids.push(n); } });
    const roots = [...N.values()].filter((n) => !n.parent), virtual = SITE.circuits.filter((c) => c.role === 'virtual');
    if (virtual.length) roots.push({key: VIRTUAL, name: '虛擬點位', kind: 'group', check: '', kids: virtual.map((c) => ({key: c.id, name: c.name, kind: 'circuit', check: '', kids: []}))});
    return roots;
  }
  /** 要畫的列：{n, d, open, more} 是一層或一個電表，{p, n, d} 是點位。搜尋時符合的最多列 LIMIT 個，cut 是沒列出來的 */
  function rows(roots, {text = '', open = new Set(), can = null} = {}) {
    const f = text.trim().toLowerCase(), out = [], memo = new Map(), pts = new Map(), live = new Map();
    const pointsOf = (n) => { if (!pts.has(n)) pts.set(n, points(n, can)); return pts.get(n); };
    const alive = (n) => { if (!can) return true; if (!live.has(n)) live.set(n, pointsOf(n).length > 0 || n.kids.some(alive)); return live.get(n); };
    const self = (n) => (n.name + '\n' + (circuitOf(n.key) || SITE.boards?.[n.key] ? tagOf(n.key) : '')).toLowerCase().includes(f);
    const hit = (p) => p.sum ? f.startsWith('合計') && p.text.includes(f) : p.text.includes(f);
    const deep = (n) => { if (!memo.has(n)) memo.set(n, alive(n) && (self(n) || pointsOf(n).some(hit) || n.kids.some(deep))); return memo.get(n); };
    let shown = 0, cut = 0;
    const put = (row, counts, free) => { if (counts && shown >= LIMIT) { cut++; return false; } if (counts) shown++; if (free || counts || shown < LIMIT) { out.push(row); return true; } return false; };
    const walk = (n, d, all) => {                  // all：上面那層自己就符合，底下照平常的收合
      if (!alive(n) || (f && !all && !deep(n))) return;
      const kids = can ? n.kids.filter(alive) : n.kids;
      const mine = !!f && !all && self(n), some = !!f && !all && !mine, is = some || open.has(n.key), own = pointsOf(n);
      if (!put({n, d, open: is, more: own.length + kids.length > 0, fixed: some}, mine, all) && mine) return;
      if (!is) return;
      own.forEach((p) => { if (!some || hit(p)) put({p, n, d: d + 1}, some, all || mine); });
      kids.forEach((k) => walk(k, d + 1, all || mine));
    };
    roots.forEach((n) => walk(n, 0, false));
    return {rows: out, cut};
  }

  /** 滑鼠拖曳。放在 zones 裡才算數；Esc、放在外面、滑鼠離開視窗都取消。觸控不拖，才不會和捲動互搶 */
  function drag(e, {name, layer, zones, drop}) {
    if (e.pointerType !== 'mouse' || e.button !== 0) return null;
    const from = [e.clientX, e.clientY]; let ghost = null, lit = [];
    const over = (x, y) => { const t = document.elementFromPoint(x, y); return lit.find((z) => z.contains(t)) || null; };
    const stop = () => {
      removeEventListener('pointermove', move); removeEventListener('pointerup', up); removeEventListener('pointercancel', stop); removeEventListener('blur', stop); removeEventListener('keydown', key, true);
      lit.forEach((z) => z.classList.remove('pk-drop', 'pk-over')); lit = [];
      if (ghost) { ghost.remove(); ghost = null; }
    };
    const move = (m) => {
      if (m.buttons === 0) { stop(); return; }                      // 在視窗外面放開，回來時已經沒有按著
      if (!ghost) {
        if (Math.hypot(m.clientX - from[0], m.clientY - from[1]) < 5) return;
        ghost = el(`<div class="pk-ghost">${esc(name)}</div>`); layer.append(ghost); lit = zones(); lit.forEach((z) => z.classList.add('pk-drop'));
      }
      m.preventDefault(); ghost.style.transform = `translate(${m.clientX + 12}px,${m.clientY + 12}px)`;
      const at = over(m.clientX, m.clientY); lit.forEach((z) => z.classList.toggle('pk-over', z === at));
    };
    const up = (u) => {
      const on = !!ghost, at = on && over(u.clientX, u.clientY); stop();
      if (!on) return;
      const eat = (c) => { c.preventDefault(); c.stopPropagation(); }; addEventListener('click', eat, true); setTimeout(() => removeEventListener('click', eat, true), 0);        // 拖完那一下不算點選
      if (at) drop(at, u);
    };
    const key = (k) => { if (k.key === 'Escape' && ghost) { k.preventDefault(); k.stopPropagation(); stop(); } };         // 只取消拖曳，不關設定視窗
    addEventListener('pointermove', move); addEventListener('pointerup', up); addEventListener('pointercancel', stop); addEventListener('blur', stop); addEventListener('keydown', key, true);
    return stop;
  }

  /** 整塊樹。has(點位) 是不是已經在圖裡、full() 滿了沒、max、add(點位, 是不是整個電表, 放開區域, 指標事件)、zones() 可以放的地方 */
  function make({has, full, max, add, zones, can = null, one = false, fallback = '依類型', tip = null, head = null}) {
    const box = el(`<div class="pk"><div class="seg pk-tabs" role="group" aria-label="樹的排法">${Object.entries(TR_VIEWS).map(([k, [n]]) => `<button type="button" data-pv="${k}">${n}</button>`).join('')}</div>
      <input type="search" placeholder="名稱、點名或量測項目" aria-label="在樹上搜尋"><p class="pk-hint muted" role="status"></p><p class="pk-omit muted" hidden></p><div class="pk-list"></div></div>`);
    if (head) box.prepend(head);
    const at = (x) => box.querySelector(x), list = at('.pk-list'), find = at('input'), hint = at('.pk-hint'), omit = at('.pk-omit'), got = {}, open = {place: new Set(['total', VIRTUAL]), feeder: new Set(['total', VIRTUAL]), equip: new Set(['total', VIRTUAL])}, mouse = matchMedia('(any-pointer:fine)').matches;
    let view = last, stop = null;
    const button = (key, name, meter) => {
      const on = has(key), off = one ? on : on || full();
      const word = one ? (on ? '使用中' : '選用') : (on ? '已加入' : '加入');
      return `<button type="button" class="pk-add" data-add="${esc(key)}" ${meter ? 'data-meter' : ''} ${off ? 'aria-disabled="true"' : ''} aria-label="${word} ${esc(name)}">${word}</button>`;
    };
    const line = (x) => {
      const pad = `style="padding-left:${x.d * 14}px"`;
      if (x.p) return `<div class="pk-n pk-p" ${pad} data-drag="${esc(x.p.key)}" data-name="${esc(`${x.n.name} ${x.p.name}`)}"><span class="pk-t"></span><span class="pk-name">${esc(x.p.name)}<small class="muted">${esc(x.p.sub)}</small></span>${button(x.p.key, `${x.n.name} ${x.p.name}`)}</div>`;
      const c = circuitOf(x.n.key), lead = c && main(c, can);
      return `<div class="pk-n" ${pad} ${lead ? `data-drag="${esc(lead)}" data-meter` : ''}>${x.more ? `<button type="button" class="pk-t" data-t="${esc(x.n.key)}" aria-expanded="${x.open}" ${x.fixed ? 'aria-disabled="true"' : ''} aria-label="${x.open ? '收起' : '展開'}${esc(x.n.name)}"><i></i></button>` : '<span class="pk-t"></span>'}<span class="pk-name" data-open="${esc(x.n.key)}"><b>${esc(x.n.name)}</b> ${trTag(x.n)}</span>${lead && !x.open ? button(lead, `${x.n.name}（${nameOf(lead)}）`, true) : ''}</div>`;
    };
    const defaultTip = () => typeof tip === 'function' ? tip(mouse) : tip ? (mouse ? tip[0] : tip[1]) : (mouse ? '拖到圖上，或按「加入」' : '按「加入」放進圖裡');
    function draw() {
      box.querySelectorAll('[data-pv]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.pv === view));
      const isFull = !one && full();
      hint.className = 'pk-hint ' + (isFull ? 'warn-t' : 'muted');
      hint.textContent = isFull ? `已選滿 ${max} 個，移除一個才能再加` : view === 'feeder' ? '感測器不在配電樹上，請改用「依空間」' : view === 'equip' && !spotList('equip').length ? '還沒有填設備，請改用「依空間」' : defaultTip();
      const g = got[view], a = document.activeElement, keep = list.contains(a) ? {...a.dataset} : null, y = list.scrollTop;
      if (!g || g === 'wait') { omit.hidden = true; list.innerHTML = '<p class="muted">讀取中…</p>'; return; }
      if (g.error) { omit.hidden = true; list.innerHTML = `<p class="bad-t">讀不到樹：${esc(g.error)}。「${esc(fallback)}」仍然可以用。</p><button type="button" data-again>再試一次</button>`; return; }
      const om = omitted(g.roots, can); omit.textContent = om; omit.hidden = !om;
      const r = rows(g.roots, {text: find.value, open: open[view], can});
      list.innerHTML = r.rows.map(line).join('') + (r.cut ? `<p class="muted">還有 ${r.cut} 個符合的沒有列出，請多打幾個字</p>` : '') || '<p class="empty">找不到符合的項目</p>';
      list.scrollTop = y;
      if (keep) [...list.querySelectorAll('button')].find((b) => keep.add != null ? b.dataset.add === keep.add && 'meter' in b.dataset === 'meter' in keep : keep.t != null && b.dataset.t === keep.t)?.focus({preventScroll: true});
    }
    async function load() {
      const v = view; if (got[v] && !got[v].error) return draw();
      got[v] = 'wait'; draw();
      try { got[v] = {roots: build(await api(`tree?view=${v}&period=today`), v)}; } catch (e) { got[v] = {error: e.message || '連不到收集主機'}; }
      if (v === view) draw();
    }
    const flip = (k) => { const o = open[view]; o.has(k) ? o.delete(k) : o.add(k); draw(); };
    box.addEventListener('click', (e) => {
      const b = e.target.closest('button'), n = e.target.closest('[data-open]');
      if (b?.dataset.pv) { view = last = b.dataset.pv; list.scrollTop = 0; load(); }
      else if (b && 'again' in b.dataset) load();
      else if (b?.dataset.t) { if (b.getAttribute('aria-disabled') !== 'true') flip(b.dataset.t); }
      else if (b?.dataset.add) add(b.dataset.add, 'meter' in b.dataset, null, null);
      else if (n?.parentElement.querySelector('.pk-t[data-t]:not([aria-disabled])')) flip(n.dataset.open);
    });
    find.oninput = () => { list.scrollTop = 0; draw(); };
    list.addEventListener('pointerdown', (e) => {
      const row = e.target.closest('[data-drag]'); if (!row || e.target.closest('button')) return;
      const key = row.dataset.drag, meter = 'meter' in row.dataset, name = row.querySelector('b')?.textContent || row.dataset.name;
      stop = drag(e, {name, layer: box.closest('dialog') || document.body, zones, drop: (zone, ev) => add(key, meter, zone, ev)});
    });
    box.redraw = draw; box.load = load; box.stop = () => { if (stop) stop(); };
    return box;
  }
  return {LIMIT, main, nameOf, points, omitted, build, rows, drag, make};
})();
