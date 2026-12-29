'use strict';
// 設定精靈：迴路接在誰底下、屬於哪套設備，以及沒有電表的配電盤
const wpText = (...a) => a.find((x) => x != null && x !== '') ?? '';
/** 全部的迴路和盤：[{id, name, x（可以直接改的那一筆）, media, board}]。單迴路電表的欄位可能寫在設備上 */
function wpAll() {
  const D = WZ.data, line = new Map(D.lines.map((l) => [l.id, l]));
  return [...D.devices.flatMap((d) => {
    const t = wzTpl(d), one = !wsIs(line.get(d.line)) && !!d.template && !wzMulti(d);
    return (one ? [wzOne(d)] : d.circuits || []).map((c) => ({id: c.id || d.id, name: wpText(c.name, d.name, c.id, d.id), x: c, media: c.points && Object.keys(c.points).length ? [...new Set(Object.keys(c.points).flatMap((q) => wsQ(q)?.media || []))] : t.media || ['電']}));
  }), ...D.nodes.map((n) => ({id: n.id, name: wpText(n.name, n.id), x: n, media: ['電'], board: true}))];
}
/** 可以選的上層：量同一種能源，而且不是自己或自己底下的 */
function wpUps(id, all = wpAll()) {
  const by = new Map(all.map((o) => [o.id, o])), me = by.get(id);
  const under = (o) => { for (let n = 0; o && n <= all.length; n++) { if (o.id === id) return true; o = by.get(o.x.parent); } return false; };
  const ok = all.filter((o) => o.media.some((m) => me.media.includes(m)) && !under(o)), now = me.x.parent;
  return now && !ok.some((o) => o.id === now) ? [by.get(now) || {id: now, name: now}, ...ok] : ok;
}
function wpParent(id) {
  const all = wpAll(), ups = wpUps(id, all), same = new Set(ups.map((o) => o.name).filter((n, i, l) => l.indexOf(n) !== i)), me = all.find((o) => o.id === id);
  const opt = (o) => `<option value="${esc(o.id)}" ${o.id === me.x.parent ? 'selected' : ''}>${esc(o.name)}${same.has(o.name) ? `（${esc(o.id)}）` : ''}</option>`, group = (n, l) => l.length ? `<optgroup label="${n}">${l.map(opt).join('')}</optgroup>` : '';
  return `<label>上層（電從哪裡來）<select data-k="parent" style="width:220px"><option value="">沒有填</option>${group('沒有電表的配電盤', ups.filter((o) => o.board))}${group('電表', ups.filter((o) => !o.board))}</select></label>`;
}
const wpCheck = (x) => `<label>上層查到什麼程度<select data-k="check">${wzOpt([['', x.parent ? '已確認' : '沒有填'], ...WZ.data.checks.filter((c) => !x.parent || c !== '已確認' || x.check === c).map((c) => [c, c])], x.check)}</select></label>`;
const wpNote = (x) => `<label>備註<input data-k="note" value="${esc(x.note)}" maxlength="200" placeholder="例如：看線號" style="width:220px"></label>`;
const wpName = (id) => WZ.names?.get(id) || id;
const wpSummary = (x) => { const l = [x.parent && '接在 ' + wpName(x.parent), x.equip && '設備 ' + x.equip, x.parent && x.check && x.check !== '已確認' && '上層' + x.check].filter(Boolean); return l.length ? esc(l.join('，')) : '上層、設備、備註'; };
/** 每個迴路可以展開的一塊。案場可能有幾百個迴路，上層的選單等展開才產生 */
const wpMore = (x, id) => `<details class="wp" data-open="p:${esc(id)}" data-id="${esc(id)}" ${WZ.open?.has('p:' + id) ? 'open' : ''}><summary>${wpSummary(x)}</summary><div class="tools">${WZ.open?.has('p:' + id) ? wpBody(id) : ''}</div></details>`;
function wpBody(id) {
  const o = wpAll().find((a) => a.id === id); if (!o) return '';
  return `${o.media.length ? wpParent(id) + wpCheck(o.x) : ''}<label>屬於哪套設備<input data-k="equip" list="wp-equips" value="${esc(o.x.equip)}" maxlength="120" placeholder="冰水系統/1 號主機" style="width:220px"></label>${wpNote(o.x)}${o.media.includes('電') ? '<p class="muted">總表不用選上層。分路沒有填，就算在總表底下；「已含在其他迴路」沒有填，會列在「上層待確認」，不算進任何合計。</p>' : ''}`;
}
function wpOpen(el) { const box = el.querySelector('.tools'); if (el.open && box && !box.innerHTML) box.innerHTML = wpBody(el.dataset.id); }
// 位置：原本寫 path 的就改 path，其他寫 area，兩種都可以用 / 分層
const wpPlace = (x, d) => `<label>位置<input data-k="place" list="wp-places" value="${esc(x.path || x.area)}" maxlength="120" placeholder="${esc(x !== d && (d.path || d.area) || 'A 棟/1F/機房')}" style="width:150px"></label>`;
/** 改這裡管的欄位。回傳 true 表示已經處理 */
function wpEdit(x, k, v) {
  if (k === 'place') { if (x.path) { x.path = v; if (x.area) x.area = v; } else x.area = v; return true; }
  if (!['parent', 'equip', 'check', 'note'].includes(k)) return false;
  x[k] = v;
  if (k === 'parent' && !v && x.check !== '待確認') x.check = '';
  return true;
}
function wpAfter(el, x, k) {
  const box = el.closest('.wp'); if (!box) return;
  box.querySelector('summary').innerHTML = wpSummary(x);
  if (k === 'parent') { const c = box.querySelector('[data-k=check]'); if (c) c.closest('label').outerHTML = wpCheck(x); }
}
const wpList = (id, list) => `<datalist id="${id}">${[...new Set(list.filter(Boolean))].sort(byFloor).map((v) => `<option value="${esc(v)}">`).join('')}</datalist>`;
const wpLists = () => { const all = wpAll().map((o) => o.x), d = WZ.data.devices; return wpList('wp-places', [...all, ...d].map((x) => x.path || x.area)) + wpList('wp-equips', all.map((x) => x.equip)); };

function wpBoards() {
  const kids = (id) => wpAll().filter((o) => o.x.parent === id).length;
  return `<section class="card wz"><div class="head"><h2>沒有電表的配電盤 <span class="muted" style="font-weight:400">${WZ.data.nodes.length} 個</span></h2><div class="seg"><button type="button" data-a="add-node">＋ 新增一個盤</button></div></div>
  <p class="muted">中間隔著沒有裝電表的盤時才需要加。加了之後，底下的電表把「上層」選成這個盤，用電階層就會接起來。</p>
  ${WZ.data.nodes.map((n) => `<div class="wz-m wp-node" data-node="${esc(n.id)}"><div class="tools"><label>名稱<input data-k="name" value="${esc(wpText(n.name, n.id))}" maxlength="80" style="width:170px"></label>${wpParent(n.id)}${wpCheck(n)}${wpNote(n)}<button type="button" class="text" data-a="del-node">刪除</button></div><p class="muted">${kids(n.id) ? `下面接了 ${kids(n.id)} 個` : '下面還沒有接任何電表'}</p></div>`).join('')}</section>`;
}
/** 刪掉的迴路或盤還被當成上層時，改接到它的再上一層 */
function wpSweep() {
  if (!WZ.data?.nodes) return;
  const all = wpAll(), have = new Set(all.map((o) => o.id)), was = WZ.up || new Map(); let n = 0;
  all.forEach((o) => { if (!o.x.parent || have.has(o.x.parent) || !was.has(o.x.parent)) return; const seen = new Set(); let p = o.x.parent; while (p && !have.has(p) && !seen.has(p)) { seen.add(p); p = was.get(p) || ''; } if (p === o.id || seen.has(p)) p = ''; o.x.parent = p; if (!p && o.x.check !== '待確認') o.x.check = ''; n++; });
  WZ.up = new Map([...was, ...all.map((o) => [o.id, o.x.parent])]); WZ.names = new Map(all.map((o) => [o.id, o.name]));
  if (n) WZ.msg = {text: `有 ${n} 個迴路或盤的上層被刪掉了，已改接到再上一層，請核對`, cls: 'warn-t'};
}
function wpClick(a, b) {
  const D = WZ.data;
  if (a === 'add-node') { const used = new Set(D.nodes.map((n) => n.name)); let i = 1; while (used.has(`配電盤 ${i}`)) i++; D.nodes.push({id: wzNewId('board-' + i), name: `配電盤 ${i}`, parent: '', check: '', note: ''}); }
  if (a === 'del-node') D.nodes = D.nodes.filter((n) => n.id !== b.closest('[data-node]').dataset.node);
}
