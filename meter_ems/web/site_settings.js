'use strict';
// 系統設定：假日、補班日、上班時間、月報製作單位。全部改完再按一次存檔，和設定精靈用同一套存檔和重新啟動
// 另外兩頁「電價與契約容量」「通知與月報寄送」在 term_settings.js、notice_settings.js，用 CF.more 接進來
const CF = {data: null, now: null, msg: {}, take: null, tab: 'days', more: {}};
const cfParts = () => Object.values(CF.more).filter((m) => CF.data?.[m.key]);      // 另外兩頁，伺服器有送資料的才算
const CF_WEEK = '日一二三四五六';
const CF_LIST = {holidays: '假日', workdays: '補班日'};
const CF_PING = 3.305785;
function cfFloor(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return {ok: true, value: null};
  if (!/^[+-]?(\d+\.?\d*|\.\d+)$/.test(s)) return {ok: false, msg: '全館樓地板面積要是大於 0、最多 10,000,000 的數字'};
  const n = Number(s);
  if (!Number.isFinite(n) || n <= 0 || n > 10000000) return {ok: false, msg: '全館樓地板面積要是大於 0、最多 10,000,000 的數字'};
  return {ok: true, value: n};
}
const cfPing = () => { const f = cfFloor(CF.now.floor_m2); return f.ok && f.value != null ? `約 ${nf(f.value / CF_PING, 1)} 坪` : ''; };
const cfPost = (path, body = {}) => post('config/' + path, {code: WZ.code, ...body});
// '2027-02-04' → {y, m, d, w}；不存在的日期回傳 null。只看日期，和時區無關
function cfDay(s) {
  const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(s), t = m && new Date(s + 'T00:00:00Z');
  return m && !isNaN(t) && t.toISOString().slice(0, 10) === s ? {y: +m[1], m: +m[2], d: +m[3], w: t.getUTCDay()} : null;
}
const cfName = (s, year) => { const x = cfDay(s); return x ? `${year ? x.y + '/' : ''}${x.m}/${x.d}（${CF_WEEK[x.w]}）` : s; };
const cfWeekend = (s) => [0, 6].includes(cfDay(s)?.w);
const cfHour = (v) => { const n = Math.round(v * 60); return p2(Math.floor(n / 60)) + ':' + p2(n % 60); };
// 從 a 到 b 的每一天，含頭尾
function cfSpan(a, b) {
  const out = [], end = Date.parse(b + 'T00:00:00Z');
  for (let t = Date.parse(a + 'T00:00:00Z'); t <= end && out.length <= 400; t += 86400000) out.push(new Date(t).toISOString().slice(0, 10));
  return out;
}
function cfDiff() {
  const a = CF.data, b = CF.now, out = [], few = (l) => l.slice(0, 10).map((s) => cfName(s, true)).join('、') + (l.length > 10 ? ` 等 ${l.length} 天` : '');
  for (const [k, n] of Object.entries(CF_LIST)) {
    const add = b[k].filter((s) => !a[k].includes(s)), del = a[k].filter((s) => !b[k].includes(s));
    if (add.length) out.push(`${n}增加 ${few(add)}`);
    if (del.length) out.push(`${n}刪除 ${few(del)}`);
  }
  if (a.work_hours.join() !== b.work_hours.join()) out.push(`上班時間從 ${a.work_hours.map(cfHour).join('～')} 改成 ${b.work_hours.map(cfHour).join('～')}`);
  if (a.report_by !== b.report_by.trim()) out.push(b.report_by.trim() ? `月報製作單位改成「${b.report_by.trim()}」` : '月報製作單位清空');
  const f = cfFloor(b.floor_m2);
  if (!f.ok) out.push('全館樓地板面積有修改（請填入正確的數字）');
  else if (f.value !== (a.floor_m2 ?? null)) out.push(f.value == null ? '全館樓地板面積清空' : `全館樓地板面積改成 ${nf(f.value, f.value % 1 ? 2 : 0)} 平方公尺`);
  return out.concat(cfParts().flatMap((m) => m.diff()));
}
const cfDirty = () => !!CF.data && cfDiff().length > 0;
// 現在不能存的原因，沒有就是空字串
function cfWrong() {
  const v = CF.now, bad = Object.keys(CF_LIST).flatMap((k) => v[k].filter((s) => !cfDay(s))), both = v.holidays.filter((s) => v.workdays.includes(s));
  if (bad.length) return `${bad.slice(0, 5).join('、')} 不是存在的日期，請先刪掉`;
  if (both.length) return `${both.slice(0, 5).map((s) => cfName(s, true)).join('、')} 同時是假日和補班日，請刪掉其中一個`;
  for (const [k, n] of Object.entries(CF_LIST)) if (v[k].length > CF.data.max_days) return `${n}最多 ${CF.data.max_days} 天，現在有 ${v[k].length} 天`;
  if (v.work_hours[0] >= v.work_hours[1]) return '上班的結束時間要晚於開始時間。目前不支援跨夜';
  if ([...v.report_by.trim()].length > CF.data.max_by) return `月報製作單位最多 ${CF.data.max_by} 個字，現在有 ${[...v.report_by.trim()].length} 個字`;
  const f = cfFloor(v.floor_m2);
  if (!f.ok) return f.msg;
  return cfParts().map((m) => m.wrong()).find(Boolean) || '';
}

// ---------------------------------------------------------------- 畫面
const cfSay = (k) => `<p role="status" data-msg="${k}" class="${CF.msg[k]?.[1] || ''}">${esc(CF.msg[k]?.[0])}</p>`;
function cfDays(k) {
  const list = CF.now[k], by = new Map();
  for (const s of list) { const y = cfDay(s)?.y ?? '格式不對'; by.set(y, [...(by.get(y) || []), s]); }
  if (!list.length) return `<p class="muted">還沒有填${CF_LIST[k]}</p>`;
  return [...by].map(([y, l]) => {
    const odd = l.filter((s) => cfDay(s) && cfWeekend(s) === (k === 'holidays'));
    return `<h3>${esc(y)}${typeof y === 'number' ? ` 年，${l.length} 天` : ''}</h3><ul class="cf-days">${l.map((s) => `<li class="${cfDay(s) ? '' : 'bad'}"><span>${esc(cfName(s))}${cfDay(s) ? '' : '，沒有這一天'}</span><button type="button" data-del="${k}" data-day="${esc(s)}" aria-label="刪除${CF_LIST[k]} ${esc(cfName(s, true))}">✕</button></li>`).join('')}</ul>${odd.length ? `<p class="muted">${odd.map((s) => cfName(s)).join('、')} ${k === 'holidays' ? '本來就是假日，可以不填' : '本來就是上班日，可以不填'}。</p>` : ''}`;
  }).join('');
}
const cfAdd = (k) => `<form class="tools" data-add="${k}"><label>從<input type="date" name="a" required></label><label>到（只有一天可以不填）<input type="date" name="b"></label><button type="submit">加入${CF_LIST[k]}</button></form>${cfSay(k)}`;
function cfTake() {
  const years = Object.keys(CF.data.offdays), t = CF.take;
  if (!t) return `<div class="tools"><label>年份<select id="cf-year">${years.map((y) => `<option ${+y === cfYear() ? 'selected' : ''}>${y}</option>`).join('')}</select></label><button type="button" data-a="take">帶入台電離峰日</button></div>
  <p class="muted">台電離峰日是算電費用的，不是放假日：遇到週末的補假不在裡面，要自己加。</p>`;
  return `<div class="cf-take"><p>${t.add.length ? `會加入 ${t.year} 年的 ${t.add.length} 天：${t.add.map((s) => cfName(s)).join('、')}` : `${t.year} 年的台電離峰日都已經有了，不用再加`}</p>${t.skip.length ? `<p class="warn-t">${t.skip.map((s) => cfName(s)).join('、')} 已經是補班日，不會加入</p>` : ''}
  <div class="seg">${t.add.length ? `<button type="button" class="main" data-a="take-ok">加入這 ${t.add.length} 天</button>` : ''}<button type="button" data-a="take-no">${t.add.length ? '取消' : '關閉'}</button></div></div>`;
}
const cfYear = () => local(nowS()).getUTCFullYear();
function cfHours() {
  const opt = (v, from, to) => { const all = []; for (let h = from; h <= to; h += .5) all.push(h); if (!all.includes(v)) all.push(v); return all.sort((a, b) => a - b).map((h) => `<option value="${h}" ${h === v ? 'selected' : ''}>${cfHour(h)}</option>`).join(''); };
  return `<div class="tools"><label>上班<select data-h="0">${opt(CF.now.work_hours[0], 0, 23.5)}</select></label><label>下班<select data-h="1">${opt(CF.now.work_hours[1], .5, 24)}</select></label></div>`;
}
function cfFoot() {
  const d = cfDiff(), wrong = cfWrong();
  return `<h2>${d.length ? '這次改了什麼' : '還沒有改任何東西'}</h2>${d.length ? `<ul class="cf-diff">${d.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>
  <p class="muted">${CF.data.restart ? '按下後會存檔並重新啟動，收集會停幾秒。' : '存檔後要自己關掉這套系統再重新開啟，新的設定才會生效。'}設定檔裡自己寫的 # 說明文字會消失，舊版本留在「設定紀錄」頁。</p>${d.some((x) => /^(假日|補班日|上班時間)/.test(x)) ? '<p class="warn-t">以前月份的用電分析和月報，也會用新的假日和上班時間重算。</p>' : ''}${d.some((x) => x.startsWith('全館樓地板面積')) ? '<p class="warn-t">改了以後，以前月份也會用新的面積計算。</p>' : ''}` : ''}
  ${d.length ? cfParts().map((m) => m.foot()).join('') : ''}<p role="status" class="bad-t">${esc(wrong || CF.msg.save?.[0])}</p>
  <div class="seg"><button type="button" class="main" data-a="save" ${d.length && !wrong && !CF.busy ? '' : 'disabled'}>${CF.data.restart ? '存檔並重新啟動' : '存檔'}</button>${d.length ? `<button type="button" data-a="undo" ${CF.busy ? 'disabled' : ''}>全部改回來</button>` : ''}</div>`;
}
const cfCount = () => `${[...CF.now.report_by.trim()].length}／${CF.data.max_by} 個字`;
function cfDraw() {
  if (shown !== 'config' || !CF.data) return;
  const tabs = cfParts().length ? `<div class="seg" role="group" aria-label="設定項目">${[['days', '假日與上班時間'], ...Object.entries(CF.more).filter(([, m]) => CF.data[m.key]).map(([k, m]) => [k, m.name])].map(([k, n]) => `<button type="button" data-tab="${k}" aria-pressed="${CF.tab === k}">${n}</button>`).join('')}</div>` : '', ok = CF.ok ? `<p class="good" role="status">${esc(CF.ok)}</p>` : '', end = `<section class="card cf" id="cf-foot">${cfFoot()}</section>`;
  if (CF.data[CF.more[CF.tab]?.key]) { $('#view').innerHTML = tabs + ok + CF.more[CF.tab].html() + end; return; }
  const y = cfYear(), none = [y, y + 1].filter((n) => !CF.now.holidays.some((s) => cfDay(s)?.y === n));
  $('#view').innerHTML = `${tabs}${ok}
  <section class="card cf"><h2>假日</h2><p class="muted">週六、週日會自動當成假日，這裡填國定假日和公司自己放假的日子。用電分析、熱圖、用電月報和用電預測都會用到。</p>
  ${none.length ? `<p class="warn-t">${none.join('、')} 年還沒有填假日，國定假日在用電分析、熱圖和月報會被當成上班日。</p>` : ''}${cfDays('holidays')}${cfAdd('holidays')}${cfTake()}</section>
  <section class="card cf"><h2>補班日</h2><p class="muted">週六、週日要上班的日子。</p>${cfDays('workdays')}${cfAdd('workdays')}</section>
  <section class="card cf"><h2>上班時間</h2><p class="muted">用電分析和月報用它算下班後的用電。不支援跨夜，例如 22 點到隔天 6 點。</p>${cfHours()}</section>
  <section class="card cf"><h2>月報製作單位</h2><p class="muted">顯示在月報 PDF 每一頁左下角和作者欄，寄月報的信也會署名。</p><div class="tools"><label class="cf-by">公司或單位名稱<input id="cf-by" value="${esc(CF.now.report_by)}" autocomplete="off"></label><span class="muted" id="cf-n">${cfCount()}</span></div></section>
  <section class="card cf"><h2>全館樓地板面積（平方公尺）</h2><p class="muted">請填電表涵蓋範圍的總樓地板面積。填了以後，用電月報會列出每平方公尺用電；清空就不顯示。改了以後，以前月份也會用新的面積計算。</p><div class="tools"><label>面積（平方公尺）<input id="cf-area" type="text" inputmode="decimal" value="${esc(CF.now.floor_m2)}" placeholder="例如 12000" autocomplete="off"></label><span class="muted" id="cf-ping">${esc(cfPing())}</span></div></section>
  ${end}`;
}
const cfFootDraw = () => { $('#cf-foot').innerHTML = cfFoot(); };

// ---------------------------------------------------------------- 動作
function cfPut(k, days) {
  const other = k === 'holidays' ? 'workdays' : 'holidays', clash = days.filter((s) => CF.now[other].includes(s));
  if (clash.length) return [`${clash.slice(0, 5).map((s) => cfName(s, true)).join('、')} 已經是${CF_LIST[other]}，請先從${CF_LIST[other]}刪掉`, 'bad-t'];
  const add = days.filter((s) => !CF.now[k].includes(s));
  if (!add.length) return ['這幾天已經有了', 'muted'];
  CF.now[k] = [...CF.now[k], ...add].sort();
  return [`已加入 ${add.length} 天，還沒有存檔`, 'good'];
}
function cfSubmit(f) {
  const k = f.dataset.add, a = f.elements.a.value, b = f.elements.b.value || a;
  CF.ok = ''; CF.msg = {};
  if (!cfDay(a) || !cfDay(b)) CF.msg[k] = ['請選日期', 'bad-t'];
  else if (b < a) CF.msg[k] = ['結束的日期要在開始之後', 'bad-t'];
  else if (cfSpan(a, b).length > CF.data.max_days) CF.msg[k] = [`一次最多加 ${CF.data.max_days} 天，請檢查年份`, 'bad-t'];
  else CF.msg[k] = cfPut(k, cfSpan(a, b));
  const bad = CF.msg[k][1] === 'bad-t';
  cfDraw();
  const e = $(`[data-add=${k}]`).elements;
  if (bad) { e.a.value = a; e.b.value = f.elements.b.value; }
  e.a.focus();
}
async function cfSave() {
  CF.busy = true; CF.msg = {}; cfFootDraw();
  let r, boot;
  try {
    boot = (await api('health').catch(() => ({}))).boot;
    r = await cfPost('save', {rev: CF.data.rev, ...CF.now, floor_m2: cfFloor(CF.now.floor_m2).value, ...Object.fromEntries(cfParts().map((m) => [m.key, m.body()]))});
  } catch (e) { CF.busy = false; CF.msg.save = [e.message]; if ($('#cf-foot')) cfFootDraw(); return; }
  CF.busy = false; CF.data = CF.now = null;
  if (r.restart) try { sessionStorage.setItem('cf-ok', '1'); } catch { /* 只是少一句提示 */ }
  const hash = CF.more[CF.tab] ? '#config/' + CF.tab : '#config';
  history.replaceState(null, '', hash);            // 先換好網址，重新啟動後才不會多載入一次，把「已經生效」的提示用掉
  wzRestart(r.restart, boot, hash, '這一頁');
}
function cfClick(b) {
  const a = b.dataset.a, k = b.dataset.del;
  if (a === 'save') return cfSave();
  if (b.dataset.tab) { CF.tab = b.dataset.tab; cfDraw(); return $(`[data-tab=${CF.tab}]`).focus({preventScroll: true}); }
  if (cfParts().some((m) => m.click(b))) return;
  CF.ok = ''; CF.msg = {};
  if (k) {
    const at = CF.now[k].indexOf(b.dataset.day);
    CF.now[k] = CF.now[k].filter((s) => s !== b.dataset.day);
    cfDraw();
    return (document.querySelectorAll(`[data-del=${k}]`)[Math.min(at, CF.now[k].length - 1)] || $(`[data-add=${k}]`).elements.a).focus({preventScroll: true});
  }
  if (a === 'take') { const year = $('#cf-year').value, l = CF.data.offdays[year].filter((s) => !CF.now.holidays.includes(s)); CF.take = {year, add: l.filter((s) => !CF.now.workdays.includes(s)), skip: l.filter((s) => CF.now.workdays.includes(s))}; }
  if (a === 'take-ok') { CF.msg.holidays = cfPut('holidays', CF.take.add); CF.take = null; }
  if (a === 'take-no') CF.take = null;
  if (a === 'undo') { CF.now = cfCopy(CF.data); CF.take = null; }
  cfDraw();
  if (a === 'undo' && CF.more[CF.tab]) return $(`[data-tab=${CF.tab}]`).focus({preventScroll: true});
  $(a === 'take' ? '.cf-take button' : a === 'undo' ? '[data-add=holidays] input' : '[data-a=take]')?.focus({preventScroll: true});
}
const cfCopy = (d) => ({holidays: [...d.holidays], workdays: [...d.workdays], work_hours: [...d.work_hours], report_by: d.report_by, floor_m2: d.floor_m2 == null ? '' : String(d.floor_m2), ...Object.fromEntries(['notice', 'terms'].filter((k) => d[k]).map((k) => [k, JSON.parse(JSON.stringify(d[k]))]))});
async function configPage(alive, first) {
  $('#subtitle').textContent = '假日、上班時間、電價、契約容量、通知和月報寄送，不必改設定檔';
  if (first || !CF.data) {
    const t = location.hash.split('/')[1]; CF.data = null; CF.tab = CF.more[t] ? t : 'days'; Object.values(CF.more).forEach((m) => m.reset());
    try { const d = await cfPost('load'); if (!alive()) return; CF.data = d; CF.now = cfCopy(d); CF.msg = {}; CF.take = null; CF.busy = false; }
    catch (e) { if (alive()) wzAsk(e, () => cfPost('load')); return; }
    CF.ok = '';
    try { if (sessionStorage.getItem('cf-ok')) CF.ok = '已存檔，新的設定已經生效'; sessionStorage.removeItem('cf-ok'); } catch { /* 同上 */ }
  }
  cfDraw();
  const v = $('#view'), on = (fn) => (e) => { if (shown === 'config' && CF.data && !CF.busy) fn(e); };
  v.onclick = on((e) => { const b = e.target.closest('button'); if (b && b.type !== 'submit') cfClick(b); });
  v.onsubmit = on((e) => { e.preventDefault(); if (e.target.dataset.add) cfSubmit(e.target); else cfParts().some((m) => m.submit?.(e.target)); });
  v.oninput = on((e) => { if (cfParts().some((m) => m.input(e.target))) return; if (e.target.id === 'cf-by') { CF.now.report_by = e.target.value; $('#cf-n').textContent = cfCount(); CF.msg = {}; cfFootDraw(); } else if (e.target.id === 'cf-area') { CF.now.floor_m2 = e.target.value; $('#cf-ping').textContent = cfPing(); CF.msg = {}; cfFootDraw(); } });
  v.onchange = on((e) => { if (cfParts().some((m) => m.change(e.target))) return; if (e.target.dataset.h) { CF.now.work_hours[+e.target.dataset.h] = +e.target.value; CF.msg = {}; cfFootDraw(); } });
  pageClean.push(() => { v.onclick = v.onsubmit = v.oninput = v.onchange = null; });
}
PAGES.config = ['系統設定', configPage, 0];
// 改了還沒存就離開：換頁先問，關掉分頁由瀏覽器問。這個檔案比 app.js 的 go 先收到換頁
addEventListener('hashchange', (e) => {
  if (shown !== 'config' || location.hash.split('/')[0] === '#config' || !cfDirty()) return;
  if (confirm('系統設定改了還沒有存檔，離開就不會保留。要離開嗎？')) { CF.data = null; return; }
  e.stopImmediatePropagation(); history.replaceState(null, '', '#config');
});
addEventListener('beforeunload', (e) => { if (cfDirty()) e.preventDefault(); });
