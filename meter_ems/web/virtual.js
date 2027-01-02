'use strict';
// 虛擬點位：把迴路加加減減，或用公式算出新的點位
const VM = {form: null, msg: null, trash: false};
// 上下限用哪個量：電表加減看功率，點位計算看算出來的值
const alertUnit = (r) => SITE.quantities[r.kind === 'meter' ? 'power_kw' : r.quantity].unit;
const alertText = (r) => { const a = r.alert, u = esc(alertUnit(r)); return `告警：${[a.above == null ? '' : `高於 ${a.above} ${u}`, a.below == null ? '' : `低於 ${a.below} ${u}`].filter(Boolean).join('或')}，持續 ${a.for_min} 分鐘`; };
const realCircuits = () => SITE.circuits.filter((c) => c.role !== 'virtual');
async function virtualPage(alive) {
  if (VM.form && $('#vm-form')) return;
  const [list, live] = await Promise.all([api('virtual'), api('live')]);
  if (!alive()) return;
  const main = realCircuits().filter((c) => c.role === 'main'), F = VM.form;
  $('#subtitle').textContent = '用現有的點位算出新的數值，不用另外裝設備';
  const val = (r) => r.quantities.filter((q) => !SITE.quantities[q].counter).map((q) => { const v = live[r.id + ':' + q], Q = SITE.quantities[q]; return v ? `${esc(valText(q, v.v, Math.max(1, Q.digits)))}${v.stale ? '（舊值）' : ''}` : '—'; }).join('、');
  $('#view').innerHTML = `${F ? '<section class="card" id="vm-edit"></section>' : `<div class="tools"><button type="button" class="main" id="vm-add">新增虛擬點位</button>${main.length ? '<button type="button" id="vm-rest">新增「未計量用電」（總表減全部分路）</button>' : ''}<button type="button" id="vm-trash" style="margin-left:auto">${VM.trash ? '隱藏回收桶' : '回收桶'}</button></div>`}
  <section class="card"><div><h2>虛擬點位</h2><p class="muted">用現有的點位算出新的數值，不用另外裝設備。建立後可以看趨勢、放進儀表板、匯出和做節能比較；不會算進總用電，避免重複。</p></div>${VM.msg ? `<p role="status" class="${VM.msg[1]}">${esc(VM.msg[0])}</p>` : ''}
  ${list.length ? `<div class="scroll"><table class="stack"><thead><tr><th scope="col">名稱</th><th scope="col">公式</th><th scope="col">現在</th><th scope="col">備註</th><th scope="col">最後修改</th><th scope="col">動作</th></tr></thead><tbody>${list.map((r, i) => `<tr><th scope="row">${esc(r.name)}${r.alert ? `<br><span class="muted" style="font-weight:400">${alertText(r)}</span>` : ''}</th><td class="wrap">${r.error ? `<span class="bad-t">⛔ 停用：${esc(r.error)}</span>` : r.text.length > 90 ? `<details><summary>${r.terms.length + (r.den || []).length} 個來源</summary>${esc(r.text)}</details>` : esc(r.text)}</td><td>${r.error ? '—' : val(r)}</td><td class="wrap">${esc(r.note)}</td><td>${r.who ? esc(r.who) + '，' : ''}${when(r.made)}</td><td>${r.error ? '' : `<button type="button" class="text" data-see="${esc(r.id)}" data-q="${esc(r.quantities.find((q) => !SITE.quantities[q].counter) || '')}">看趨勢</button> `}<button type="button" data-e="${i}">修改</button> <button type="button" data-x="${i}">刪除</button></td></tr>`).join('')}</tbody></table></div>` : '<p class="empty">還沒有虛擬點位</p>'}
  <p class="muted">只要有一個來源缺資料，那一段就不計算。最大、最小在 15 分鐘以上的間隔，是取每 15 分鐘平均裡的最大、最小。</p></section>
  ${VM.trash ? '<section class="card" id="vm-tcard"><h2>虛擬點位回收桶</h2><p class="muted" id="vt-note">保留 90 天，最多 50 個，超過會自動刪除最舊的。</p><p role="status" id="vt-msg"></p><div id="vt-list" class="scroll"><p class="muted">載入中…</p></div></section>' : ''}`;
  const open = (f) => { VM.form = f; VM.msg = null; $('#view').innerHTML = ''; go(); };
  if ($('#vm-add')) $('#vm-add').onclick = () => open({name: '', kind: 'meter', terms: [{id: realCircuits()[0].id, k: 1}], den: [], quantity: 'temp_c', note: ''});
  if ($('#vm-rest')) $('#vm-rest').onclick = () => open({name: '未計量用電', kind: 'meter', terms: [...main.map((c) => ({id: c.id, k: 1})), ...realCircuits().filter((c) => c.role === 'branch').map((c) => ({id: c.id, k: -1}))], den: [], quantity: 'temp_c', note: '總表減全部分路'});
  if ($('#vm-trash')) $('#vm-trash').onclick = () => { VM.trash = !VM.trash; go(); };
  document.querySelectorAll('[data-e]').forEach((b) => b.onclick = () => open({den: [], quantity: 'temp_c', ...JSON.parse(JSON.stringify(list[+b.dataset.e]))}));
  document.querySelectorAll('[data-x]').forEach((b) => b.onclick = async () => {
    if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = '確定刪除？會移到回收桶，90 天內可以還原'; return; }
    try { await post('virtual/remove', {id: list[+b.dataset.x].id}); SITE = await api('site'); VM.msg = ['已移到回收桶，90 天內可從「回收桶」還原', 'good']; } catch (e) { VM.msg = [e.message, 'bad-t']; }
    go();
  });
  if (VM.trash) loadVirtualTrash(alive);
  wireTrend($('#view'));
  if (F) virtualForm($('#vm-edit'), F, open);
}
function virtualForm(el, F, open) {
  const cs = realCircuits(), power = cs.filter((c) => c.quantities.includes('power_kw') || c.quantities.includes('energy_kwh')), qs = (c) => c.quantities.filter((q) => !SITE.quantities[q].counter);
  const groups = {}; Object.entries(SITE.quantities).filter(([, v]) => !v.counter && !v.states.length).forEach(([q, v]) => (groups[v.group] ||= []).push(q));
  const unit = (q) => esc(SITE.quantities[q].name) + (SITE.quantities[q].unit ? `（${esc(SITE.quantities[q].unit)}）` : '');
  let timer2, run = 0;
  const row = (t, i, part) => { const list = F.kind === 'meter' ? power : cs.filter((c) => qs(c).length), c = list.find((x) => x.id === t.id) || list[0]; t.id = c.id; if (F.kind === 'value' && !qs(c).includes(t.quantity)) t.quantity = qs(c)[0];
    return `<div class="tools vm-row" data-part="${part}" data-i="${i}"><label>加或減<select data-k="sign"><option value="1" ${t.k > 0 ? 'selected' : ''}>＋ 加</option><option value="-1" ${t.k < 0 ? 'selected' : ''}>－ 減</option></select></label><label>${F.kind === 'meter' ? '迴路' : '點位'}<select data-k="id">${list.map((x) => `<option value="${esc(x.id)}" ${x.id === t.id ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select></label>${F.kind === 'value' ? `<label>量測項目<select data-k="quantity">${qs(c).map((q) => `<option value="${q}" ${q === t.quantity ? 'selected' : ''}>${unit(q)}</option>`).join('')}</select></label>` : ''}<label>倍數<input type="number" step="any" min="0" data-k="abs" value="${Math.abs(t.k)}"></label><button type="button" data-k="del" aria-label="移除這一項">移除</button></div>`; };
  const body = () => ({id: F.id || '', name: F.name, kind: F.kind, terms: F.terms, den: F.kind === 'value' ? F.den : [], quantity: F.quantity, note: F.note, alert: F.alert && (F.alert.above ?? F.alert.below) != null ? F.alert : null});
  const preview = () => { clearTimeout(timer2); timer2 = setTimeout(async () => { const my = ++run, p = $('#vm-prev'); if (!p) return;
    try { const r = await post('virtual/preview', body()); if (my === run && p.isConnected) p.innerHTML = `<b>${esc(r.text)}</b><br>${r.values.map((v) => `${esc(v.name)}：${v.value == null ? '現在算不出來，有來源沒有讀值' : nf(v.value, v.digits) + ' ' + esc(v.unit)}`).join('<br>')}`; }
    catch (e) { if (my === run && p.isConnected) p.innerHTML = `<span class="warn-t">${esc(e.message)}</span>`; } }, 300); };
  const draw = () => {
    el.innerHTML = `<h2>${F.id ? '修改' : '新增'}虛擬點位</h2><form id="vm-form" class="stack"><div class="tools"><label>名稱<input name="name" maxlength="60" required value="${esc(F.name)}"></label><label>種類<select name="kind"><option value="meter">電表加減（功率和用電量）</option><option value="value" ${F.kind === 'value' ? 'selected' : ''}>點位計算（溫差、比值等）</option></select></label>${F.kind === 'value' ? `<label>算出來是什麼<select name="quantity">${Object.entries(groups).map(([g, l]) => `<optgroup label="${esc(g)}">${l.map((q) => `<option value="${q}" ${q === F.quantity ? 'selected' : ''}>${unit(q)}</option>`).join('')}</optgroup>`).join('')}</select></label>` : ''}<label style="flex:1 1 200px">備註<input name="note" maxlength="200" value="${esc(F.note)}"></label></div>
    <fieldset><legend>${F.kind === 'value' && F.den.length ? '分子' : '來源'}</legend>${F.terms.map((t, i) => row(t, i, 'terms')).join('')}<div><button type="button" data-add="terms">加入一項</button></div></fieldset>
    ${F.kind === 'value' ? `<fieldset><legend>除以（可不填）</legend>${F.den.map((t, i) => row(t, i, 'den')).join('')}<div><button type="button" data-add="den">加入一項</button></div></fieldset>` : ''}
    <fieldset><legend>告警（可不填）</legend><div class="tools"><label>高於（${esc(alertUnit(F))}）<input type="number" step="any" name="above" value="${F.alert?.above ?? ''}"></label><label>低於（${esc(alertUnit(F))}）<input type="number" step="any" name="below" value="${F.alert?.below ?? ''}"></label><label>持續幾分鐘才通知<input type="number" min="1" max="1440" step="1" name="for_min" required value="${F.alert?.for_min ?? 10}"></label></div><p class="muted" style="margin:0">${F.kind === 'meter' ? '看相減或相加後的功率。' : '看算出來的值。'}各電表讀取的時間差幾秒，數值會跳動，持續時間建議 10 分鐘以上。通知方式和「告警與備份」相同。</p></fieldset>
    <p id="vm-prev" class="muted"></p><div class="tools"><button type="submit" class="main">儲存</button><button type="button" id="vm-no">取消</button><p role="status"></p></div></form>`;
    const f = $('#vm-form'), E = f.elements;
    E.name.oninput = () => { F.name = E.name.value; }; E.note.oninput = () => { F.note = E.note.value; };
    ['above', 'below', 'for_min'].forEach((k) => { E[k].oninput = () => { F.alert = {above: null, below: null, for_min: 10, ...F.alert, [k]: E[k].value === '' ? null : +E[k].value}; if (F.alert.for_min == null) F.alert.for_min = 10; }; });
    E.kind.onchange = () => { F.kind = E.kind.value; draw(); };
    if (E.quantity) E.quantity.onchange = () => { F.quantity = E.quantity.value; draw(); };
    el.querySelectorAll('.vm-row').forEach((r) => { const l = F[r.dataset.part], i = +r.dataset.i, t = l[i], at = (k) => r.querySelector(`[data-k=${k}]`);
      at('sign').onchange = at('abs').oninput = () => { t.k = +at('sign').value * +at('abs').value; preview(); };
      at('id').onchange = () => { t.id = at('id').value; F.kind === 'value' ? draw() : preview(); };
      if (at('quantity')) at('quantity').onchange = () => { t.quantity = at('quantity').value; preview(); };
      at('del').onclick = () => { l.splice(i, 1); draw(); }; });
    el.querySelectorAll('[data-add]').forEach((b) => b.onclick = () => { const l = F[b.dataset.add], no = (F.kind === 'meter' ? power : cs.filter((c) => qs(c).length)).find((c) => !l.some((t) => t.id === c.id)); l.push({id: (no || cs[0]).id, k: 1}); draw(); });
    $('#vm-no').onclick = () => open(null);
    onSubmit(f, async () => { await post('virtual', body()); SITE = await api('site'); VM.form = null; VM.msg = [`已儲存「${F.name}」`, 'good']; el.innerHTML = ''; setTimeout(go, 0); });
    preview();
  };
  draw();
}
PAGES.virtual = ['虛擬點位', virtualPage, 30000];
async function loadVirtualTrash(alive) {
  try {
    const r = await api('virtual/trash');
    if (!alive() || !$('#vt-list')) return;
    $('#vt-note').textContent = `保留 ${r.keep_days} 天，最多 ${r.keep_max} 個，超過會自動刪除最舊的。`;
    $('#vt-list').innerHTML = r.items.length ? `<table class="stack"><thead><tr><th scope="col">名稱</th><th scope="col">誰刪的</th><th scope="col">刪除時間</th><th scope="col">剩餘</th><th scope="col">動作</th></tr></thead><tbody>${r.items.map((x) => `<tr data-vt="${x.id}" data-vname="${esc(x.name)}"><th scope="row">${esc(x.name)}</th><td>${esc(x.who || '—')}</td><td>${toDate(x.deleted).slice(0, 4)}/${when(x.deleted)}</td><td>剩 ${x.days_left} 天</td><td><button type="button" data-vr="${x.id}">還原</button></td></tr>`).join('')}</tbody></table>` : '<p class="empty">回收桶是空的</p>';
    document.querySelectorAll('[data-vr]').forEach((btn) => btn.onclick = async () => {
      const id = +btn.dataset.vr, td = btn.closest('td'), oldName = btn.closest('tr').dataset.vname;
      const run = async (newName) => {
        try {
          const res = await post('virtual/restore', newName == null ? {id} : {id, name: newName});
          SITE = await api('site');
          VM.msg = [res.message || `已還原「${res.name}」`, 'good'];
          go();
        } catch (e) {
          if (e.message.includes('輸入新名稱')) {
            td.innerHTML = `<form class="seg"><input type="text" maxlength="60" required value="${esc(oldName + '（還原）')}" aria-label="新名稱"><button type="submit">用新名稱還原</button><button type="button">取消</button></form>`;
            td.querySelector('form').onsubmit = (ev) => { ev.preventDefault(); run(td.querySelector('input').value.trim()); };
            td.querySelector('[type=button]').onclick = () => loadVirtualTrash(alive);
            td.querySelector('input').focus();
          } else {
            $('#vt-msg').className = 'bad-t'; $('#vt-msg').textContent = e.message;
          }
        }
      };
      run(null);
    });
  } catch (e) { if ($('#vt-msg')) { $('#vt-msg').className = 'bad-t'; $('#vt-msg').textContent = e.message; } }
}
