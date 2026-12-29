'use strict';
// 異常數值修正、設定變更紀錄
const FX = {cid: null, q: null, t0: null, t1: null, above: '', below: '', msg: null, plot: null, redraw: null};
const HOWS = {delete: ['刪除', '不列入計算，圖上會留空'], set: ['改成指定的數值', '選到的每一筆都改成這個數值'], interp: ['用前後值推算', '用前後正常的數值照時間補上']};
const num = (v) => v === '' || v == null ? null : +v;
async function fixPage(alive, first) {
  const log = await api('fixes');
  if (!alive()) return;
  if (!FX.cid) { const c = SITE.circuits[0]; Object.assign(FX, {cid: c.id, q: c.quantities.includes('power_kw') ? 'power_kw' : c.quantities[0], t1: nowS(), t0: nowS() - DAY}); }
  $('#subtitle').textContent = '原始值都會保留，隨時可以還原';
  const locked = !ME.user && !SITE.demo;
  $('#view').innerHTML = `${locked ? '<p class="banner" style="margin:0">要先到「帳號」頁建立管理者帳號，才能修正數值，因為每次修改都要記錄是誰做的。</p>' : ''}
  <section class="card"><div><h2>選出要修正的數值</h2><p class="muted">填條件再查詢，或直接在圖上拖出一個框。</p></div>
  <form class="tools" id="f-pick"><label>迴路<select name="cid">${realCircuits().filter((c) => c.quantities.length).map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('')}</select></label><label>量測項目<select name="q"></select></label>
  <label>從<input type="datetime-local" name="t0" required></label><label>到<input type="datetime-local" name="t1" required></label><label>高於<input type="number" step="any" name="above" placeholder="不限"></label><label>低於<input type="number" step="any" name="below" placeholder="不限"></label><button type="submit" class="main">查詢</button></form>
  <p class="muted">「高於」比「低於」小時，選介於兩者之間的；反過來就選超出範圍的。</p><div id="f-out"><p class="empty">按「查詢」看這段時間的數值</p></div></section>
  <section class="card"><h2>修正紀錄</h2>${FX.msg ? `<p role="status" class="${FX.msg[1]}">${esc(FX.msg[0])}</p>` : ''}${log.length ? `<div class="scroll"><table class="stack"><thead><tr><th scope="col">修改時間</th><th scope="col">點位</th><th scope="col">時段</th><th scope="col">修正</th><th scope="col">原本的數值</th><th scope="col">原因</th><th scope="col">修改的人</th><th scope="col">動作</th></tr></thead><tbody>${log.map((x) => `<tr><td>${when(x.made)}</td><th scope="row">${esc(x.name)}</th><td>${when(x.from)}${x.to > x.from ? ' 到 ' + when(x.to) : ''}</td><td>${esc(x.how_name)}${x.how === 'set' ? '為 ' + nf(x.value, x.digits) : ''}，${nf(x.count)} 筆</td><td>${nf(x.min, x.digits)}${x.max !== x.min ? ' 到 ' + nf(x.max, x.digits) : ''} ${esc(x.unit)}</td><td class="wrap">${esc(x.note)}</td><td>${esc(x.who)}</td><td>${x.undone ? `<span class="muted">${esc(x.undone_by || '')} 在 ${when(x.undone)} 還原</span>` : `<button type="button" data-u="${x.id}">還原</button>`}</td></tr>`).join('')}</tbody></table></div>` : '<p class="empty">還沒有修正過</p>'}</section>`;
  const f = $('#f-pick'), E = f.elements;
  const quantities = () => { const c = circuitOf(E.cid.value); E.q.innerHTML = c.quantities.map((k) => `<option value="${k}">${esc(SITE.quantities[k].name)}${SITE.quantities[k].unit ? `（${esc(SITE.quantities[k].unit)}）` : ''}</option>`).join(''); if (c.quantities.includes(FX.q)) E.q.value = FX.q; };
  E.cid.value = FX.cid; quantities(); E.cid.onchange = quantities;
  E.t0.value = toInput(FX.t0); E.t1.value = toInput(FX.t1); E.above.value = FX.above; E.below.value = FX.below;
  f.onsubmit = (e) => { e.preventDefault(); FX.msg = null; Object.assign(FX, {cid: E.cid.value, q: E.q.value, t0: fromInput(E.t0.value), t1: fromInput(E.t1.value), above: E.above.value, below: E.below.value}); pick(); };
  document.querySelectorAll('[data-u]').forEach((b) => b.onclick = async () => {
    if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = '確定還原？'; return; }
    try { await post('fixes/undo', {id: +b.dataset.u}); FX.msg = ['已還原成原本的數值，用電量已重新計算', 'good']; } catch (e) { FX.msg = [e.message, 'bad-t']; }
    await fixPage(alive); if (!first) pick();
  });
  if (!first) pick();
  clearPlots();
  plots.push(() => { FX.plot?.(); FX.redraw = null; });
  onTheme(() => { if (FX.redraw) FX.redraw(); });
}
async function pick() {
  const out = $('#f-out'), body = {pid: `${FX.cid}:${FX.q}`, t0: FX.t0, t1: FX.t1, above: num(FX.above), below: num(FX.below)}, Q = SITE.quantities[FX.q], my = FX.run = (FX.run || 0) + 1;
  let p, s;
  try { [p, s] = await Promise.all([post('fixes/preview', body), api(`series?from=${FX.t0}&to=${FX.t1}&key=${encodeURIComponent(body.pid)}`)]); }
  catch (e) { out.innerHTML = `<p class="bad-t">${esc(e.message)}</p>`; return; }
  if (my !== FX.run || !out.isConnected) return;
  const none = body.above == null && body.below == null;
  out.innerHTML = `<div id="f-plot"></div><p><b>選到 ${nf(p.count)} 筆</b>${p.count ? `，數值 ${nf(p.min, Q.digits)}${p.max !== p.min ? ` 到 ${nf(p.max, Q.digits)}` : ''} ${esc(Q.unit)}` : ''}${none && p.count ? '<span class="warn-t">　沒有填條件，這段時間的數值全部都會被選到</span>' : ''}</p>
  ${p.count > p.raw ? `<p class="muted">其中 ${nf(p.count - p.raw)} 筆是 15 分鐘彙總。這段時間已經沒有更細的原始值（只保留 ${SITE.raw_days} 天），只能修正彙總。</p>` : ''}
  ${p.count ? `<details><summary>看選到的數值</summary><div class="scroll" style="max-height:280px;overflow-y:auto"><table><thead><tr><th scope="col">時間</th><th scope="col" class="num">數值</th><th scope="col">資料</th></tr></thead><tbody>${p.rows.slice(0, 200).map(([t, v, g]) => `<tr><td>${stamp(t)}</td><td class="num">${nf(v, Q.digits)}</td><td>${g ? '15 分鐘彙總' : '原始值'}</td></tr>`).join('')}</tbody></table></div>${p.count > 200 ? '<p class="muted">只列前 200 筆</p>' : ''}</details>
  <form class="tools" id="f-do"><label>怎麼修正<select name="how">${Object.entries(HOWS).map(([k, v]) => `<option value="${k}">${v[0]}</option>`).join('')}</select></label><label id="f-v" hidden>改成<input type="number" step="any" name="value"></label><label style="flex:1 1 260px">原因（必填）<input name="note" maxlength="200" placeholder="例如：通訊雜訊" required></label><button type="submit" class="main" ${!ME.user && !SITE.demo ? 'disabled' : ''}>修正這 ${nf(p.count)} 筆</button><p class="muted" id="f-help" style="flex-basis:100%"></p><p role="status" style="flex-basis:100%"></p></form>` : ''}`;
  draw(s, p, Q);
  const f = $('#f-do');
  if (!f) return;
  f.elements.how.onchange = () => { const k = f.elements.how.value; $('#f-v').hidden = k !== 'set'; f.elements.value.required = k === 'set'; $('#f-help').textContent = HOWS[k][1]; };
  f.elements.how.onchange();
  onSubmit(f, async (d) => { const r = await post('fixes', {...body, how: d.how, value: d.how === 'set' ? num(d.value) : null, note: d.note, count: p.count}); FX.msg = [`已修正 ${nf(r.count)} 筆，用電量已重新計算`, 'good']; setTimeout(go, 0); });
}
function draw(s, p, Q) {
  const el = $('#f-plot'), line = s.series[0]?.points || [], hit = new Map(p.rows.map(([t, v]) => [t, v]));
  if (!el) return;
  if (!line.length && !hit.size) { FX.redraw = null; el.innerHTML = '<p class="empty">這段時間沒有資料</p>'; return; }
  // 每一格畫最高值，尖峰才不會被平均掉
  const th = Theme.chart();
  const top = new Map(line.map((x) => [x[0], Q.counter ? x[1] : Math.abs(x[3] ?? x[1]) >= Math.abs(x[2] ?? x[1]) ? x[3] ?? x[1] : x[2]]));
  const ts = [...new Set([...top.keys(), ...hit.keys()])].sort((a, b) => a - b), axis = {stroke: th.muted, grid: {stroke: th.line, width: 1}, ticks: {show: false}, font: '12px system-ui'};
  FX.plot?.();
  const u = new uPlot({width: Math.max(280, el.clientWidth), height: 280, tzDate: (t) => local(t), legend: {show: false}, cursor: {drag: {x: true, y: true, setScale: false}, points: {show: false}},
    scales: {x: {time: true, range: () => [FX.t0, Math.min(FX.t1, nowS())]}}, axes: [{...axis, space: 70, values: (_, v, __, ___, incr) => v.map((t) => incr >= DAY || hm(t) === '00:00' ? md(t) : hm(t))}, {...axis, size: 64, values: (_, v) => v.map((x) => x.toLocaleString('en-US', {maximumFractionDigits: 2}))}],
    series: [{}, {stroke: th.c1, width: 1.5, points: {show: false}, spanGaps: true}, {stroke: th.barWarn, width: 0, paths: () => null, points: {show: true, size: 7, fill: th.barWarn, stroke: th.card, width: 1}}],
    hooks: {setSelect: [(u) => { const b = u.select; if (b.width < 4 || b.height < 4) return;
      const y1 = u.posToVal(b.top, 'y'), y0 = u.posToVal(b.top + b.height, 'y'), d = Math.max(1, Q.digits);
      Object.assign(FX, {t0: Math.floor(u.posToVal(b.left, 'x')), t1: Math.ceil(u.posToVal(b.left + b.width, 'x')), above: y0.toFixed(d), below: y1.toFixed(d)});
      const E = $('#f-pick').elements; E.t0.value = toInput(FX.t0); E.t1.value = toInput(FX.t1); E.above.value = FX.above; E.below.value = FX.below; FX.msg = null; pick(); }]}},
  [ts, ts.map((t) => top.get(t) ?? null), ts.map((t) => hit.get(t) ?? null)], el);
  const ro = new ResizeObserver(() => u.setSize({width: Math.max(280, el.clientWidth), height: 280}));
  ro.observe(el); FX.plot = () => { ro.disconnect(); u.destroy(); FX.plot = null; };
  FX.redraw = () => draw(s, p, Q);
}
PAGES.fix = ['數值修正', fixPage, 0];

async function settingsPage(alive) {
  const r = await api('settings');
  if (!alive()) return;
  const admin = !ME.user || ME.user.role === 'admin';
  $('#subtitle').textContent = '每次啟動時比對設定檔，改過就留一版';
  const row = (c) => `<li><div><b>${esc(c.where)}</b><br>${c.old == null ? `新增 ${esc(c.new)}` : c.new == null ? `移除 ${esc(c.old)}` : c.old === '（不顯示）' ? '已變更（內容不顯示）' : `<span class="muted">${esc(c.old)}</span> → ${esc(c.new)}`}</div></li>`;
  $('#view').innerHTML = `${!r.file ? '<section class="card"><p>試用模式沒有設定檔，正式收集後才會開始記錄。</p></section>' : ''}${r.pending ? '<p class="banner" style="margin:0">設定檔改過了，重新啟動這套系統才會生效並留下紀錄。</p>' : ''}<p role="status" id="s-msg"></p>
  ${r.versions.map((v, i) => `<section class="card"><div class="head"><div><h2>${local(v.made).getUTCFullYear()}/${when(v.made)}${i ? '' : ' <span class="tag info">目前</span>'}</h2><p class="muted">${[v.why, v.who ? '操作的人：' + v.who : '直接修改設定檔，不知道是誰改的'].filter((x) => x && !(v.why && !v.who && x !== v.why)).map(esc).join('，')}</p></div>${i && admin ? `<button type="button" data-v="${v.id}">還原成這一版</button>` : ''}</div>${v.changes.length ? `<ul class="list">${v.changes.slice(0, 30).map(row).join('')}</ul>${v.changes.length > 30 ? `<p class="muted">還有 ${v.changes.length - 30} 項</p>` : ''}` : ''}</section>`).join('')}
  <p class="muted">記錄的是這套系統的設定檔和自訂範本，例如契約容量、倍率、站號。電表面板裡設定的 CT 比不在這裡。</p>`;
  document.querySelectorAll('[data-v]').forEach((b) => b.onclick = async () => {
    if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = '確定還原？'; return; }
    let m; try { await post('settings/restore', {id: +b.dataset.v}); m = ['設定檔已還原，請重新啟動這套系統才會生效', 'good']; } catch (e) { m = [e.message, 'bad-t']; }
    await settingsPage(alive); $('#s-msg').textContent = m[0]; $('#s-msg').className = m[1];
  });
}
PAGES.settings = ['設定紀錄', settingsPage, 0];
