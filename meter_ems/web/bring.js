'use strict';
// 從舊版帶入：自動找附近的舊版，或自己選資料夾 → 核對 → 複製。只有試用模式、在主機本人的瀏覽器才能用
const BR = {ok: false, why: '', step: 'pick', at: null, info: null, job: null, msg: '', busy: false, skip: new Set(), near: null, want: ''};
const BR_STEPS = [['pick', '選舊資料夾'], ['look', '核對'], ['run', '帶入']];
const brSize = (n) => n >= 1e9 ? nf(n / 1e9, 1) + ' GB' : n >= 1e6 ? nf(n / 1e6) + ' MB' : nf(Math.ceil(n / 1e3)) + ' KB';

// 一開始問一次能不能用，能用才把入口放到右上角和設定精靈
async function brEntry() {
  if (!SITE.demo || !allowed('bring')) return;
  try { Object.assign(BR, await post('bring/load', {})); } catch { BR.ok = false; }
  $('#bring-in').hidden = !BR.ok;
  if (BR.ok && shown === 'setup' && WZ.data && !WZ.step && !WZ.imp && !WZ.mod && !$('#view').contains(document.activeElement)) wzDraw();
  if (!BR.ok) return;
  try { BR.near = await post('bring/near', {}); } catch { BR.near = {items: [], more: true}; }
  brCard(); if ($('#br-near')) $('#br-near').innerHTML = brNear();
}
const brLast = (x) => x.last ? `資料到 ${esc(x.last)}` : x.db ? '有歷史資料' : '只有設定，沒有歷史資料';
// 總覽最上面的提示。只提示，不會自己帶入
function brCard() {
  const el = $('#ov-bring'); if (!el) return;
  let no = BR.no; try { no ||= !!sessionStorage.getItem('br-no'); } catch { /* 瀏覽器不給存，就只記到重新整理 */ }
  const l = BR.near?.items || [], x = l[0];
  el.hidden = !BR.ok || !x || no || BR.step === 'run';
  if (el.hidden) { el.innerHTML = ''; return; }
  el.innerHTML = `<h2>${x.why ? '找到舊版，但設定讀不出來' : '找到舊版的資料，要帶過來嗎？'}</h2><p>${x.why ? esc(x.why) : `<b>${esc(x.name)}</b>，${brLast(x)}`}<br><span class="muted">${esc(x.path)}</span></p>
  ${x.running ? '<p class="warn-t">舊版還在收集，請先關掉它。</p>' : ''}<div class="seg">${x.why ? '' : '<button type="button" class="main" data-a="take">核對並帶入</button>'}<button type="button" data-a="no">不用了</button>${x.why || l.length > 1 ? `<a class="link" href="#bring">${x.why ? '自己選舊資料夾' : `看全部 ${l.length} 個`}</a>` : ''}</div>`;
  el.onclick = (e) => {
    const a = e.target.closest('button')?.dataset.a;
    if (a === 'take') { BR.want = x.path; location.hash = '#bring'; }
    else if (a === 'no') { BR.no = true; try { sessionStorage.setItem('br-no', '1'); } catch { /* 同上 */ } brCard(); }
  };
}
function brNear() {
  const r = BR.near, l = r?.items || [];
  return `<section class="card"><h2>找到的舊版</h2>${!r ? '<p class="muted" role="status">正在附近找…</p>' : l.length ? `<ul class="br-list" aria-label="找到的舊版">${l.map((x) => { const t = `<span><b>${esc(x.name || '設定讀不出來')}</b>${x.why ? '' : '，' + brLast(x)}</span>${x.running ? '<span class="warn-t">還在收集，請先關掉</span>' : ''}<span class="muted br-at">${esc(x.path)}</span>`; return `<li>${x.why ? `<div>${t}<span class="warn-t">${esc(x.why)}</span></div>` : `<button type="button" data-use="${esc(x.path)}" ${BR.busy ? 'disabled' : ''}>${t}</button>`}</li>`; }).join('')}</ul>${r.more ? '<p class="muted">可能還有沒找到的，沒看到要的那一個，請從下面選。</p>' : ''}` : `<p class="muted">附近沒有找到舊版，請從下面選。${r.more ? '資料夾太多或讀得太慢，沒有全部找完。' : ''}</p>`}</section>`;
}

// ---------------------------------------------------------------- 畫面
function brPick() {
  const a = BR.at;
  if (!a) return `<section class="card"><p class="muted">${BR.msg ? '' : '讀取中…'}</p>${brMsg()}<div><button type="button" data-a="home">重新列出資料夾</button></div></section>`;
  return `<section class="card"><h2>自己選資料夾</h2><p>請選舊版 MeterEMS 執行檔所在的資料夾。只會複製，舊資料夾裡的東西不會改動。開始前請先關掉舊版。</p>
  <div class="seg">${a.places.map((p) => `<button type="button" data-open="${esc(p.path)}">${esc(p.name)}</button>`).join('')}</div>
  <form class="tools"><label>現在的位置（也可以貼上路徑）<input name="path" value="${esc(a.path)}" autocomplete="off" spellcheck="false" maxlength="2000"></label><button type="submit">打開</button></form>${brMsg()}
  ${a.old ? '<div class="seg" style="align-items:center"><span class="good">✓ 這裡有舊版的設定</span><button type="button" class="main" data-a="use">用這個資料夾</button></div>' : ''}
  <ul class="br-list" aria-label="資料夾">${a.up ? `<li><button type="button" data-open="${esc(a.up)}">↑ 上一層</button></li>` : ''}${a.dirs.map((d) => `<li><button type="button" data-${d.old ? 'use' : 'open'}="${esc(d.path)}"><span>${esc(d.name)}</span>${d.old ? '<span class="good">✓ 找到舊的設定，按這裡選它</span>' : ''}</button></li>`).join('') || '<li><p class="muted" style="padding:12px 14px">裡面沒有別的資料夾</p></li>'}</ul>
  ${a.more ? `<p class="muted">還有 ${a.more} 個沒有列出來，請直接貼上路徑。</p>` : ''}</section>`;
}
const brMsg = () => `<p role="status" class="bad-t" id="br-msg">${esc(BR.msg)}</p>`;
function brLook() {
  const i = BR.info, wait = i.bad.some((b) => !BR.skip.has(b.id));
  const rows = [['舊資料夾', i.path], ['案場', i.name], ['設備', `${nf(i.devices)} 台，${nf(i.circuits)} 個迴路，${nf(i.points)} 個點位`],
    ['歷史資料', !i.db ? '沒有，只有設定' : i.last ? `${i.first} 到 ${i.last}` : '有，帶入時會再檢查'], ['帳號', i.users ? `${i.users} 個` : '沒有'], ['自己做的儀表板', i.boards == null ? '讀不出來' : i.boards ? `${i.boards} 個` : '沒有'], ['要複製', brSize(i.bytes)]];
  return `<section class="card"><h2>是這一份嗎？</h2><dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')}</dl>
  ${i.tail ? '<p class="muted">舊版上次沒有正常關閉，最後一段資料這裡還看不到，帶入時會一起接上。</p>' : ''}
  ${i.bad.length ? `<div><h2 class="warn-t">這些檔案壞了，讀不出來</h2><p>要帶入的話，請勾選不帶。其他內容不受影響。</p>${i.bad.map((b) => `<label class="check"><input type="checkbox" data-skip="${esc(b.id)}" ${BR.skip.has(b.id) ? 'checked' : ''}>不帶${esc(b.name)}</label>`).join('')}</div>` : ''}
  ${brNotes(i.notes)}<p>按下後會複製、檢查，再自動重新啟動並開始收集。${i.users ? '之後要用舊版的帳號和密碼登入。' : ''}</p>${brMsg()}
  <div class="seg"><button type="button" data-a="again" ${BR.busy ? 'disabled' : ''}>選別的資料夾</button><button type="button" class="main" data-a="start" ${wait || BR.busy ? 'disabled' : ''}>帶入並開始收集</button></div></section>`;
}
const brNotes = (l) => l?.length ? `<div><h2>要注意</h2><ul class="br-notes">${l.map((n) => `<li>${esc(n)}</li>`).join('')}</ul></div>` : '';
function brRun() {
  const j = BR.job, notes = [...(j.notes || []), ...(BR.info?.notes || [])];
  if (j.state === 'done') return `<section class="card"><h2 class="good">✓ 已經帶入</h2><p role="status" id="br-wait">${BR.up ? '已經重新啟動，開始收集了。' : '正在重新啟動，通常不到一分鐘…'}</p>${brNotes(notes)}<p class="muted">舊資料夾沒有改動。先確認資料都對，再決定要不要刪掉它。</p><div><button type="button" class="main" data-a="enter" ${BR.up ? '' : 'disabled'}>打開總覽</button></div></section>`;
  if (j.state === 'run') return `<section class="card"><h2>正在帶入…</h2><p role="status">${esc(j.phase)}${j.phase === '複製' ? `：${brSize(j.done)}／${brSize(j.total)}` : '中'}</p><progress max="${j.total || 1}" value="${j.done}" aria-label="複製進度"></progress><p class="muted">請不要關掉這套系統。中途停下也不影響舊資料夾，可以重來。</p><div><button type="button" data-a="cancel" ${BR.busy ? 'disabled' : ''}>取消</button></div></section>`;
  return `<section class="card"><h2 class="${j.state === 'failed' ? 'bad-t' : ''}">${j.state === 'failed' ? '沒有帶入' : '已經取消'}</h2><p role="status">${esc(j.error || '沒有帶入任何東西，舊資料夾也沒有改動。')}</p><div><button type="button" class="main" data-a="again">回去選資料夾</button></div></section>`;
}
function brDraw(move) {
  if (shown !== 'bring') return;
  if (BR.up) $('#demo').hidden = true;                    // 已經換成正式收集
  const n = BR_STEPS.findIndex(([k]) => k === BR.step);
  $('#view').innerHTML = `<div class="br"><ol class="wi-steps">${BR_STEPS.map(([, t], i) => `<li ${i === n ? 'class="on" aria-current="step"' : 'class="muted"'}>${i + 1}. ${t}</li>`).join('')}</ol>${BR.step === 'pick' ? `<div id="br-near">${brNear()}</div>` : ''}${{pick: brPick, look: brLook, run: brRun}[BR.step]()}</div>`;
  if (move) { const h = $('.br h2'); if (h) { h.tabIndex = -1; h.focus({preventScroll: true}); } scrollTo(0, 0); }
}

// ---------------------------------------------------------------- 動作
async function brDo(fn) {
  if (BR.busy) return;
  BR.busy = true; BR.msg = ''; document.querySelectorAll('.br button').forEach((b) => { b.disabled = true; });
  const was = BR.step; let ok = true;
  try { await fn(); } catch (e) { BR.msg = e.message; ok = false; }
  BR.busy = false; brDraw(ok || BR.step !== was);
  if (!ok) $('#br-msg')?.scrollIntoView({block: 'nearest'});
}
const brOpen = (path) => brDo(async () => { BR.at = await post('bring/list', {path}); });
const brUse = (path) => brDo(async () => { BR.info = await post('bring/check', {path}); BR.skip.clear(); BR.step = 'look'; });
async function brWatch() {
  clearTimeout(BR.timer);
  try { const j = await post('bring/status', {}); if (j.state === 'idle') throw new Error(); BR.job = j; } catch {
    // 連不到，或換成舊版的帳號要先登入：可能是帶好而重新啟動了
    const h = await fetch('api/health').then((r) => r.json()).catch(() => ({}));
    if (h.boot && h.boot !== BR.boot) { BR.job = {...BR.job, state: 'done'}; BR.up = true; }
  }
  if (BR.job.state === 'done' && !BR.up) { const h = await fetch('api/health').then((r) => r.json()).catch(() => ({})); BR.up = !!h.boot && h.boot !== BR.boot; }
  const sig = JSON.stringify([BR.job, BR.up]);
  if (sig !== BR.sig) { const s = BR.sig && JSON.parse(BR.sig)[0].state; BR.sig = sig; brDraw(s !== BR.job.state || BR.up); }
  if (BR.job.state === 'run' || BR.job.state === 'done' && !BR.up) BR.timer = setTimeout(brWatch, 700);
}
async function brBegin() {
  BR.boot = (await api('health')).boot;
  BR.job = await post('bring/start', {path: BR.info.path, skip: [...BR.skip]});
  BR.step = 'run'; BR.up = false; BR.sig = ''; BR.timer = setTimeout(brWatch, 300);
}
async function bringPage(alive) {
  const v = $('#view'); $('#subtitle').textContent = '更新版本時，把舊資料夾的設定和歷史資料複製過來';
  if (BR.step === 'run' && BR.job?.state === 'done') return brDraw();
  const r = await post('bring/load', {}); if (!alive()) return;
  Object.assign(BR, {ok: r.ok, why: r.why || ''});
  if (!r.ok) { v.innerHTML = `<p class="empty">${esc(r.why)}</p>`; return; }
  if (['run', 'done'].includes(r.job.state)) {             // 重新整理過，或在另一個分頁開始的
    if (BR.step !== 'run') { BR.boot = (await api('health')).boot; BR.up = false; BR.sig = ''; }
    BR.job = r.job; BR.step = 'run'; brWatch();
  } else if (!BR.at) {
    try { BR.at = await post('bring/list', {path: ''}); } catch (e) { BR.msg = e.message; }
  }
  if (!alive()) return;
  brDraw();
  v.onclick = (e) => {
    const b = e.target.closest('button'); if (!b || shown !== 'bring' || b.type === 'submit') return;
    const d = b.dataset;
    if (d.open != null) brOpen(d.open);
    else if (d.use != null) brUse(d.use);
    else if (d.a === 'use') brUse(BR.at.path);
    else if (d.a === 'home') brOpen('');
    else if (d.a === 'again') { BR.step = 'pick'; BR.msg = ''; brDraw(true); }
    else if (d.a === 'start') brDo(brBegin);
    else if (d.a === 'cancel') { b.disabled = true; post('bring/cancel', {}).catch(() => { b.disabled = false; }); }
    else if (d.a === 'enter') { location.hash = '#overview'; location.reload(); }
  };
  v.onchange = (e) => { const k = e.target.dataset.skip; if (k == null || shown !== 'bring') return; BR.skip[e.target.checked ? 'add' : 'delete'](k); $('[data-a=start]').disabled = BR.info.bad.some((b) => !BR.skip.has(b.id)); };
  v.onsubmit = (e) => { if (shown !== 'bring') return; e.preventDefault(); brOpen(e.target.path.value); };
  pageClean.push(() => { clearTimeout(BR.timer); v.onclick = v.onchange = v.onsubmit = null; });
  if (BR.want && BR.step !== 'run') { const w = BR.want; BR.want = ''; BR.step = 'pick'; brUse(w); }
}
PAGES.bring = ['從舊版帶入', bringPage, 0];
