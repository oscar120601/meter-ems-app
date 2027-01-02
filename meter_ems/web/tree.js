'use strict';
// 用電階層：左邊是樹，右邊是選到的那一層。同一批電表和感測器只登記一次，可以依空間、配電或設備往下查
const TR = {view: 'place', period: 'today', from: null, to: null, open: new Set(['total', '?']), text: '', data: null, at: 0, of: '', all: '', jump: false};
const TR_PERIODS = [['today', '今天', '昨天同時段'], ['yesterday', '昨天', '前天'], ['7d', '最近 7 天', '前 7 天'], ['30d', '最近 30 天', '前 30 天'], ['month', '本月', '上月同期'], ['last_month', '上個月', '前一個月'], ['pick', '自選日期', '前一段同樣長的時間']];
const TR_VIEWS = {place: ['依空間', '電用在哪一層、哪一間。感測器也在這裡找。'], feeder: ['依配電', '電從哪個盤來。沒有電表的盤也看得到。'], equip: ['依設備', '一套設備的電表、溫度、流量放在一起。']};
const TR_REST = {place: '還沒分到空間', feeder: '沒有量到', equip: '不屬於任何設備'};
const TR_SHOW = 20, TR_FIRST = ['power_kw', 'energy_kwh'];                 // 點位先列幾個；功率和度數排前面

/** 伺服器的合計，加上只有感測器的空間，排成樹：Map(代號 → 節點) */
function trBuild(r, view = TR.view) {
  const N = new Map(), srv = new Map(r.nodes.map((n) => [n.key, n])), by = view === 'equip' ? 'equip' : 'spot', of = view === 'equip' ? 'eq.' : 'loc.';
  const none = {kwh: null, kw: null, kw_miss: 0, prev_kwh: null, have: 0, need: 0, rest_kwh: null, check: '', note: ''};
  const add = (key, o) => { const n = {...none, ...o, key, kids: [], text: [o.name, tagOf(key)].join('\n')}; N.set(key, n); return n; };
  const real = SITE.circuits.filter((c) => c.role !== 'virtual');
  if (view === 'feeder') r.nodes.forEach((n) => add(n.key, n));
  else {
    add('total', srv.get('total'));
    spotList(by).forEach(([p, name, d]) => add(of + p, {kind: 'place', ...srv.get(of + p), name, parent: d ? of + p.slice(0, p.lastIndexOf('/')) : 'total'}));
    const home = (n) => { let k = n.parent; while (k && !N.has(k)) k = k.includes('/') ? k.slice(0, k.lastIndexOf('/')) : 'total'; return k; };      // 伺服器在空間底下多分一層用途，樹上不列
    r.nodes.filter((n) => n.kind === 'circuit').forEach((n) => add(n.key, {...n, parent: home(n)}));
    real.filter((c) => c[by] && !N.has(c.id)).forEach((c) => {
      const meter = c.quantities.some((q) => q === 'power_kw' || q === 'energy_kwh'), p = of + c[by].join('/');
      if (!meter) add(c.id, {kind: 'sensor', name: c.name, parent: p});
      else if (c.loose) add(c.id, {kind: 'loose', name: c.name, parent: p, check: c.check || '待確認', note: c.note || ''});
    });
  }
  real.forEach((c) => { const n = N.get(c.id); if (n) n.text += '\n' + c.quantities.map((q) => `${ownName(c.id + ':' + q)}\n${pointTag(c.id + ':' + q)}\n${SITE.quantities[q].name}`).join('\n'); });
  N.forEach((n) => { n.text = n.text.toLowerCase(); const p = N.get(n.parent); if (p) p.kids.push(n); });
  const leaf = (n) => n.kind !== 'place' && view !== 'feeder';
  N.forEach((n) => n.kids.sort((a, b) => leaf(a) - leaf(b) || byFloor(a.name, b.name)));
  return N;
}
const trPath = (N, n) => { const a = []; for (; n; n = N.get(n.parent)) a.unshift(n); return a; };
const trLink = (n) => '#tree' + (n.key === 'total' ? '' : '/' + encodeURIComponent(n.key));
const trTag = (n) => (n.kind === 'board' ? '<span class="tag plain">沒有電表</span>' : '') + (n.kind === 'loose' && n.key === '?' ? '<span class="tag warn">要查</span>' : n.check === '待確認' ? '<span class="tag warn">上層待確認</span>' : n.check === '推定' ? '<span class="tag plain">上層是推定的</span>' : '');

function trTree(N, here) {
  const f = TR.text.trim().toLowerCase(), box = $('#tr-tree'), keep = document.activeElement?.closest?.('#tr-tree') && document.activeElement.dataset, top = box.scrollTop;
  const seen = new Map(), deep = (n) => { if (!seen.has(n.key)) seen.set(n.key, n.text.includes(f) || n.kids.map(deep).some(Boolean)); return seen.get(n.key); };
  const row = (n, d, all) => {                      // all：上面那層自己就符合，底下全部留著
    if (f && !all && !deep(n)) return '';
    const mine = f && n.text.includes(f), open = f && !all && !mine ? true : TR.open.has(n.key) || f && n.kids.some(deep) && !mine;
    return `<div class="tr-n ${n === here ? 'on' : ''}" style="padding-left:${d * 16}px">${n.kids.length ? `<button type="button" class="tr-t" data-t="${esc(n.key)}" aria-expanded="${!!open}" aria-label="${open ? '收起' : '展開'}${esc(n.name)}"><i></i></button>` : '<span class="tr-t"></span>'}<button type="button" class="tr-s" data-k="${esc(n.key)}" ${n === here ? 'aria-current="true"' : ''}><span>${esc(n.name)} ${trTag(n)}</span><span class="num muted">${n.kwh == null ? '' : kwh(n.kwh)}</span></button></div>${open ? n.kids.map((k) => row(k, d + 1, all || mine)).join('') : ''}`;
  };
  box.innerHTML = [...N.values()].filter((n) => !n.parent).map((n) => row(n, 0, false)).join('') || '<p class="empty">找不到符合的項目</p>';
  box.scrollTop = top;
  if (keep) [...box.querySelectorAll('button')].find((b) => keep.t != null && b.dataset.t === keep.t || keep.k != null && b.dataset.k === keep.k)?.focus({preventScroll: true});
}

function trDetail(N, here, r, live, days) {
  const P = TR_PERIODS.find((p) => p[0] === TR.period), by = TR.view === 'equip' ? 'equip' : 'spot', root = here.key === 'total', spot = here.kind === 'place', path = spot ? here.key.slice(here.key.indexOf('.') + 1).split('/') : [];
  const real = SITE.circuits.filter((c) => c.role !== 'virtual'), own = circuitOf(here.key), at = spot ? real.filter((c) => inside(c, by, path)) : own ? [own] : [];
  const diff = here.prev_kwh ? (here.kwh / here.prev_kwh - 1) * 100 : null, share = (v) => here.kwh > 0 && v != null ? nf(v / here.kwh * 100, 1) + '%' : '—';
  const use = here.kids.filter((n) => n.kwh != null).sort((a, b) => b.kwh - a.kwh), top = Math.max(1e-9, ...use.map((n) => n.kwh), here.rest_kwh || 0), low = here.rest_kwh < -.02 * here.kwh;
  const bar = (name, v, x) => `<li><span class="u-n">${name}</span><span class="u-b"><i class="${x ? 'rest' : ''}" style="width:${Math.max(0, v || 0) / top * 100}%"></i></span><span class="num">${kwh(v)} kWh</span><span class="num muted">${share(v)}</span></li>`;
  const meter = (c) => c.quantities.some((q) => q === 'power_kw' || q === 'energy_kwh'), away = spot ? at.filter((c) => meter(c) && c.role !== 'info' && !c.loose && !N.has(c.id)) : [], info = spot ? at.filter((c) => meter(c) && c.role === 'info') : [], loose = spot ? at.filter((c) => c.loose) : [];
  const pts = at.flatMap((c) => [...c.quantities].sort((a, b) => TR_FIRST.includes(b) - TR_FIRST.includes(a)).map((q) => `${c.id}:${q}`)), show = TR.all === here.key ? pts : pts.slice(0, TR_SHOW), names = (l) => l.slice(0, 6).map((c) => esc(c.name)).join('、') + (l.length > 6 ? ` 等 ${l.length} 個` : '');
  const known = here.kwh != null || here.kw != null, unknown = here.key === '?', tag = spot || root || unknown ? '' : tagOf(here.key), power = root || spot ? here.need > 0 : here.kind === 'board' ? here.need > 0 : own?.quantities.includes('power_kw');
  $('#tr-det').innerHTML = `<div class="crumbs" role="navigation" aria-label="目前位置">${trPath(N, here).slice(0, -1).map((n) => `<a class="link" href="${trLink(n)}">${esc(n.name)}</a><span class="muted">›</span>`).join('')}</div>
  <div class="head"><h2 class="tr-h">${esc(here.name)} ${trTag(here)}${tag ? `<small class="muted">${esc(tag)}</small>` : ''}</h2><div class="seg tr-act">${power ? `<button type="button" class="text" data-see="${esc(here.key)}">看趨勢</button>` : ''}${root || unknown || spot && path[0] === '未標示位置' ? '' : renameBtn(here.key, here.name)}</div></div>
  ${known || !at.length && !unknown ? `<div class="tr-big"><div><span class="muted">${P[1]}用電</span><b>${kwh(here.kwh)} <small>kWh</small></b><span class="muted">${here.prev_kwh == null ? '前一期的資料不完整，不比較' : `比${P[2]}${diff >= 0 ? '多' : '少'} ${nf(Math.abs(diff), 1)}%`}</span></div>
  <div><span class="muted">目前功率</span><b>${nf(here.kw, 1)} <small>kW</small></b><span class="${here.kw_miss ? 'warn-t' : 'muted'}">${here.need} 個電表${here.kw_miss ? `，${here.kw_miss} 個目前沒有讀值` : ''}</span></div></div>` : ''}
  ${here.have < here.need && !unknown ? `<p class="tr-note">${here.need} 個電表中有 ${here.need - here.have} 個沒有資料，合計會偏低。</p>` : ''}
  ${here.kind === 'board' ? '<p class="muted">這個盤沒有裝電表，數字是下面電表加起來的。</p>' : ''}
  ${unknown ? '<p class="tr-note">還不知道這些電表接在哪個盤底下。讀值照樣看得到，確認之前不算進任何合計。查到之後，到設定精靈選上層。</p>' : ''}
  ${here.kind === 'loose' && !unknown ? '<p class="tr-note">這個電表的上層還沒確認，不算進任何合計。</p>' : ''}
  ${loose.length ? `<p class="tr-note">${names(loose)}的上層還沒確認，沒有算進這裡的合計。</p>` : ''}
  ${away.length ? `<p class="muted">${names(away)}裝在這裡，但電${TR.view === 'equip' ? '不只給這套設備用' : '用在別的地方'}，所以不算${TR.view === 'equip' ? '這套設備' : '這裡'}的用電。</p>` : ''}
  ${info.length ? `<p class="muted">${names(info)}的角色是「不算用電」，沒有算進合計。</p>` : ''}
  ${here.note ? `<p class="muted">備註：${esc(here.note)}</p>` : ''}
  ${use.length || here.rest_kwh != null ? `<section><h3>${unknown ? '有哪些電表' : '用在哪裡'}</h3><ul class="tr-use">${use.map((n) => bar(`<a class="link" href="${trLink(n)}">${esc(n.name)}</a>${n.have < n.need ? ` <span class="warn-t">缺 ${n.need - n.have} 個電表</span>` : ''}`, n.kwh)).join('')}${here.rest_kwh == null ? '' : bar(`<span class="muted">${TR_REST[TR.view]}</span>`, here.rest_kwh, true)}</ul>${low ? '<p class="warn-t">下層加起來比這一層多，請查 CT 比或重複計算。</p>' : here.rest_kwh > 0 && root && TR.view === 'place' ? '<p class="muted">「還沒分到空間」是總表減掉所有空間：沒裝電表的迴路、線損，還有還沒查到用在哪裡的電。</p>' : ''}</section>` : ''}
  ${root && TR.view !== 'place' && !here.kids.length ? `<p class="empty">${TR.view === 'equip' ? '還沒有填設備。到設定精靈替電表和感測器填「設備」，例如「冰水系統/1 號主機」。' : '還沒有設定上下層。到設定精靈替每個迴路選「上層」。'}</p>` : ''}
  ${days ? '<section><h3>最近 14 天用電（kWh）</h3><div id="tr-day"></div><p class="muted">最後一天還沒結束。</p></section>' : ''}
  ${pts.length ? `<section><h3>這裡的點位（${pts.length}）</h3><ul class="tr-pts">${show.map((k) => pointRow(k, live)).join('')}</ul>${pts.length > show.length ? `<button type="button" class="text" data-all>全部列出（另有 ${pts.length - show.length} 個）</button>` : ''}</section>` : ''}`;
  const p = days?.series[0].points || [];
  clearPlots();
  if (p.length) chart($('#tr-day'), () => { const th = Theme.chart(); return {times: p.map((x) => x[0]), unit: 'kWh', digits: 0, height: 200, daily: true, series: [{name: here.name, values: p.map((x) => x[1]), color: th.c1, fill: th.areaFill}]}; });
  else if (days) $('#tr-day').innerHTML = '<p class="empty">還沒有資料</p>';
  wireTrend($('#tr-det'));
  const more = $('#tr-det [data-all]'); if (more) more.onclick = () => { TR.all = here.key; trDetail(N, here, r, live, days); };
}

function trShell() {
  $('#view').innerHTML = `<div class="tools"><label>期間<select id="tr-p">${TR_PERIODS.map(([k, n]) => `<option value="${k}" ${k === TR.period ? 'selected' : ''}>${n}</option>`).join('')}</select></label><span id="tr-dates" class="tools" ${TR.period === 'pick' ? '' : 'hidden'}><label>從<input type="date" id="tr-a" value="${TR.from}"></label><label>到（含）<input type="date" id="tr-b" value="${TR.to}"></label></span>
  <a class="btn" id="tr-x" style="margin-left:auto">下載 Excel</a></div>
  <div class="tr"><section class="card tr-left" aria-label="監控點樹"><div class="seg tr-tabs" role="group" aria-label="怎麼看">${Object.entries(TR_VIEWS).map(([k, [n]]) => `<button type="button" data-v="${k}">${n}</button>`).join('')}</div><p class="muted" id="tr-hint"></p>
  <input id="tr-q" type="search" placeholder="找樓層、設備、電表、點位或點名" aria-label="搜尋" value="${esc(TR.text)}"><div id="tr-tree"></div></section><section class="card" id="tr-det" aria-live="polite"></section></div>`;
  $('#tr-p').onchange = (e) => { TR.period = e.target.value; $('#tr-dates').hidden = TR.period !== 'pick'; go(); };
  for (const [i, k] of [['#tr-a', 'from'], ['#tr-b', 'to']]) $(i).onchange = (e) => { if (e.target.value) { TR[k] = e.target.value; if (TR.from <= TR.to) go(); } };
  $('#tr-q').oninput = (e) => { TR.text = e.target.value; if (TR.now) trTree(...TR.now); };
  document.querySelectorAll('[data-v]').forEach((b) => b.onclick = () => { TR.view = b.dataset.v; TR.text = $('#tr-q').value = ''; if (location.hash === '#tree') go(); else location.hash = 'tree'; });
  $('#tr-tree').onclick = (e) => {
    const t = e.target.closest('[data-t]'), k = e.target.closest('[data-k]');
    if (t) { const x = t.dataset.t; TR.open.has(x) ? TR.open.delete(x) : TR.open.add(x); trTree(...TR.now); }
    else if (k) { TR.jump = innerWidth <= 900; const to = trLink({key: k.dataset.k}); TR.open.add(k.dataset.k); if (location.hash === to) go(); else location.hash = to; }
  };
}
async function treePage(alive, first) {
  if (!TR.from) { TR.to = toDate(nowS()); TR.from = toDate(nowS() - 6 * DAY); }
  if (first || !$('#tr-tree')) trShell();
  const at = decodeURIComponent(location.hash.split('/').slice(1).join('/')) || 'total';
  if (/^(loc|eq)\./.test(at)) TR.view = at[0] === 'l' ? 'place' : 'equip';          // 從別頁帶著空間或設備過來
  const load = async () => {
    const range = TR.period === 'pick' ? `from=${fromDate(TR.from)}&to=${fromDate(TR.to) + DAY}` : `period=${TR.period}`, q = `view=${TR.view}&${range}`;
    if (!TR.data || TR.of !== q || Date.now() - TR.at > 50000) { const d = await api('tree?' + q); if (!alive()) return null; Object.assign(TR, {data: d, of: q, at: Date.now()}); }
    $('#tr-x').href = 'api/report/tree?' + q;
    return trBuild(TR.data);
  };
  let N = await load(); if (!N) return;
  if (!N.has(at) && TR.view !== 'feeder' && (circuitOf(at) || SITE.boards?.[at])) { TR.view = 'feeder'; N = await load(); if (!N) return; }      // 總盤這類只在配電樹上
  let key = at; while (!N.has(key) && key.includes('/')) key = key.slice(0, key.lastIndexOf('/'));
  const here = N.get(key) || N.get('total'), r = TR.data;
  trPath(N, here).slice(0, -1).forEach((n) => TR.open.add(n.key));
  const usage = here.key === 'total' || here.need > 0 && here.key !== '?';
  const [live, days] = await Promise.all([api('live'), usage ? api(`usage?bucket=day&n=14&key=${encodeURIComponent(here.key)}`) : null]);
  if (!alive()) return;
  TR.now = [N, here];
  $('#subtitle').textContent = `${when(r.from)} 到 ${when(r.to)}`;
  $('#tr-hint').textContent = TR_VIEWS[TR.view][1];
  document.querySelectorAll('[data-v]').forEach((b) => b.setAttribute('aria-pressed', b.dataset.v === TR.view));
  trTree(N, here); trDetail(N, here, r, live, days);
  if (TR.jump) { TR.jump = false; $('#tr-det').scrollIntoView({behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth'}); }
}
PAGES.tree = ['用電階層', treePage, 60000];
