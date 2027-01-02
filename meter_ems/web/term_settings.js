'use strict';
// 系統設定的「電價與契約容量」：從哪個月起改用新的值。影響哪些月份由伺服器比較新舊設定後回答，這裡不另外算
const TM = {edit: null, seen: null, sure: false, busy: false, msg: null};
const TM_NAME = {kw: '契約容量', tariff: '電價', cf: '碳排係數'};
const TM_MORE = {semi_kw: '半尖峰契約', sat_kw: '週六半尖峰契約', off_kw: '離峰契約'};
const tmYm = (m) => `${m.slice(0, 4)} 年 ${+m.slice(5)} 月`;
const tmNum = (v) => nf(v, Number.isInteger(v) ? 0 : Math.min(4, String(v).split('.')[1]?.length || 0));
function tmSay(k, v) {
  if (k === 'kw') return v == null ? '沒有' : `${tmNum(v)} kW`;
  if (k === 'cf') return `${v} kg/kWh`;
  if (!v) return '沒有設定';
  const more = [...(v.pf == null ? [] : [`功率因數 ${v.pf}`]), ...Object.entries(TM_MORE).filter(([f]) => v[f]).map(([f, n]) => `${n} ${tmNum(v[f])} kW`), ...(v.own ? ['自訂單價'] : [])];
  return CF.data.terms.plans[v.plan].name + (more.length ? `（${more.join('、')}）` : '');
}
const tmList = () => [...CF.now.terms.changes].sort((a, b) => a.from < b.from ? -1 : 1);
// 某個月以前（不含 skip 那一筆）最後寫到的值，和從哪個月起
function tmAt(k, month, skip = null) {
  const x = tmList().filter((c) => c !== skip && c.from <= month && k in c).at(-1);
  return x ? [x[k], x.from] : [CF.now.terms.first[k], ''];
}
const tmStep = (m, d) => { const n = +m.slice(0, 4) * 12 + +m.slice(5) - 1 + d; return `${Math.floor(n / 12)}-${p2(n % 12 + 1)}`; };

// ---------------------------------------------------------------- 表單
const tmBlank = (v) => v == null ? '' : v;
function tmFill(e, k, v) {
  if (k === 'kw') { e.kw = tmBlank(v); e.none = v == null; }
  if (k === 'cf') e.cf = tmBlank(v);
  if (k === 'tariff') Object.assign(e, {plan: v?.plan || '', pf: tmBlank(v?.pf), own: !!v?.own, ...Object.fromEntries(Object.keys(TM_MORE).map((f) => [f, v?.[f] || '']))});
}
function tmOpen(row) {                             // row：null 是新增，'first' 是一開始的值，其他是要改的那一筆
  const T = CF.now.terms, e = TM.edit = {row, from: row?.from || tmStep(CF.data.terms.now, 1), on: {}};
  for (const k of Object.keys(TM_NAME)) {
    e.on[k] = row === 'first' || !!(row && k in row);
    tmFill(e, k, row === 'first' ? T.first[k] : e.on[k] ? row[k] : tmAt(k, e.from, row)[0]);
  }
  e.more = Object.keys(TM_MORE).some((f) => e[f]);
  TM.msg = null;
}
// 表單的內容。填錯的數字原樣送出，由伺服器說明是哪一項
function tmValue() {
  const e = TM.edit, num = (v) => v === '' ? null : +v, out = {};
  if (e.on.kw) out.kw = e.none ? null : e.kw === '' ? 0 : +e.kw;
  if (e.on.tariff) out.tariff = e.plan ? {plan: e.plan, pf: num(e.pf), own: e.own, ...Object.fromEntries(Object.keys(TM_MORE).map((f) => [f, CF.data.terms.plans[e.plan].semi || f !== 'semi_kw' ? num(e[f]) || 0 : 0]))} : null;
  if (e.on.cf) out.cf = num(e.cf);
  return out;
}
// 原本的自訂單價能不能沿用：種類要相同
const tmOwn = () => { const e = TM.edit, v = e.row === 'first' ? CF.now.terms.first.tariff : e.row && 'tariff' in e.row ? e.row.tariff : tmAt('tariff', e.from, e.row)[0]; return !!v?.own && v.plan === e.plan; };
function tmForm() {
  const e = TM.edit, D = CF.data.terms, first = e.row === 'first', y0 = +D.min.slice(0, 4), y1 = +D.max.slice(0, 4), year = +e.from.slice(0, 4), years = [];
  for (let y = Math.min(y0, year); y <= Math.max(y1, year); y++) years.push(y);
  const pick = (k) => first ? `<h3>${TM_NAME[k]}</h3>` : `<label class="check"><input type="checkbox" data-t="on" data-k="${k}" ${e.on[k] ? 'checked' : ''}>改${TM_NAME[k]}</label>`;
  const num = (f, label, more = '') => `<label>${label}<input type="number" inputmode="decimal" step="any" min="0" data-t="${f}" value="${esc(e[f])}" ${more}></label>`;
  return `<form class="tm-form" data-tm="1"><h3 tabindex="-1" id="tm-h">${first ? '修改一開始的值' : e.row ? `修改 ${tmYm(e.row.from)}起的值` : '從某個月起改用新的值'}</h3>
  ${first ? '<p class="muted">第一筆變更以前的月份都用這些值。最近才改的，請取消，改按「從某個月起改用新的值」。</p>' : `<div class="tools"><label>從哪一年<select data-t="year">${years.map((y) => `<option ${y === year ? 'selected' : ''}>${y}</option>`).join('')}</select></label><label>哪一個月起<select data-t="month">${[...Array(12).keys()].map((i) => `<option value="${i + 1}" ${i + 1 === +e.from.slice(5) ? 'selected' : ''}>${i + 1} 月</option>`).join('')}</select></label></div>`}
  <div class="tm-part">${pick('kw')}${e.on.kw ? `<div class="tools">${num('kw', '經常契約容量（kW）', e.none ? 'disabled' : '')}<label class="check"><input type="checkbox" data-t="none" ${e.none ? 'checked' : ''}>沒有契約容量</label></div>` : ''}</div>
  <div class="tm-part">${pick('tariff')}${e.on.tariff ? `<div class="tools"><label>電價種類<select data-t="plan">${first || !e.plan ? `<option value="">${first ? '沒有設定' : '請選擇'}</option>` : ''}${Object.entries(D.plans).map(([k, p]) => `<option value="${k}" ${k === e.plan ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select></label>${e.plan ? num('pf', '平均功率因數（電表有量就不用填）', 'max="1" placeholder="0.95"') : ''}</div>
    ${e.plan && tmOwn() ? `<label class="check"><input type="checkbox" data-t="own" ${e.own ? 'checked' : ''}>沿用設定檔裡的自訂單價</label>` : ''}
    ${!e.plan ? '' : e.more ? `<div class="tools">${Object.entries(TM_MORE).filter(([f]) => f !== 'semi_kw' || D.plans[e.plan].semi).map(([f, n]) => num(f, `${n}（kW）`)).join('')}</div><p class="muted">沒有另外訂就空白。</p>` : '<button type="button" class="text" data-a="tm-more">另外訂了半尖峰、週六或離峰契約</button>'}` : ''}</div>
  <div class="tm-part">${pick('cf')}${e.on.cf ? `<div class="tools">${num('cf', '碳排係數（kg/kWh）', 'max="2"')}</div><p class="muted">請依申報年度的公告值填。</p>` : ''}</div>
  ${tmMsg()}<div class="seg"><button class="main" ${TM.busy ? 'disabled' : ''}>${TM.busy ? '檢查中…' : '好'}</button><button type="button" data-a="tm-no" ${TM.busy ? 'disabled' : ''}>取消</button></div><p class="muted">按「好」還不會存檔，全部改完再按最下面的存檔。</p></form>`;
}
const tmMsg = () => `<p role="status" class="${TM.msg?.[1] || ''}" id="tm-msg">${esc(TM.msg?.[0])}</p>`;

// ---------------------------------------------------------------- 畫面
function tmHtml() {
  const D = CF.data.terms;
  if (D.error) return `<section class="card cf"><h2>電價與契約容量</h2><p class="bad-t">${esc(D.error)}</p></section>`;
  const rows = tmList().reverse(), cur = rows.find((c) => c.from <= D.now), off = TM.busy || TM.edit ? 'disabled' : '', first = CF.now.terms.first;
  const now = Object.entries(TM_NAME).map(([k, n]) => { const [v, from] = tmAt(k, D.now); return `<div><dt>${n}</dt><dd>${esc(tmSay(k, v))}<span class="muted">${from ? `${tmYm(from)}起` : '一開始的值'}</span></dd></div>`; }).join('');
  const item = (c) => Object.entries(TM_NAME).filter(([k]) => k in c).map(([k, n]) => `<li>${n}：${esc(tmSay(k, tmAt(k, tmStep(c.from, -1), c)[0]))} → <b>${esc(tmSay(k, c[k]))}</b></li>`).join('');
  return `<section class="card cf"><h2>現在用的值</h2><dl class="tm-now">${now}</dl><p class="muted">電費、用電月報、告警和用電預測都用這些值。以前的月份用當時的值。</p></section>
  <section class="card cf"><h2>什麼時候改過</h2>${TM.edit && !TM.edit.row ? tmForm() : `<div class="seg"><button type="button" class="main" data-a="tm-add" ${off || (rows.length >= D.max_rows ? 'disabled' : '')}>從某個月起改用新的值</button></div>`}${TM.edit ? '' : tmMsg()}
  <ul class="tm-list">${rows.map((c) => `<li>${TM.edit?.row === c ? tmForm() : `<div class="tm-head"><h3>${tmYm(c.from)}起</h3>${c === cur ? '<span class="tag info">現在</span>' : c.from > D.now ? '<span class="tag">還沒開始</span>' : ''}<span class="tm-do"><button type="button" data-a="tm-edit" data-m="${c.from}" aria-label="修改 ${tmYm(c.from)}起的值" ${off}>修改</button><button type="button" data-a="tm-del" data-m="${c.from}" aria-label="刪除 ${tmYm(c.from)}起的值" ${off}>刪除</button></span></div><ul>${item(c)}</ul>`}</li>`).join('')}
  <li>${TM.edit?.row === 'first' ? tmForm() : `<div class="tm-head"><h3>一開始的值</h3>${cur ? '' : '<span class="tag info">現在</span>'}<span class="tm-do"><button type="button" data-a="tm-edit" data-m="first" aria-label="修改一開始的值" ${off}>修改</button></span></div><ul>${Object.entries(TM_NAME).map(([k, n]) => `<li>${n}：${esc(tmSay(k, first[k]))}</li>`).join('')}</ul>`}</li></ul>
  <p class="muted">自訂單價（rates）和補充的離峰日（offdays）還是寫在設定檔，這裡不會動到。月中才改的和帳單的起算日還不支援。</p></section>`;
}
const tmDiff = () => TM.seen?.lines || [];
const tmWrong = () => TM.edit ? cfDiff().length ? '「電價與契約容量」有一筆還沒按「好」，請先按「好」或「取消」' : '' : tmDiff().length && TM.seen.lost.length && !TM.sure ? '請先勾選「我知道會刪掉」' : '';
function tmFoot() {
  if (!tmDiff().length) return '';
  return TM.seen.notes.map((n) => `<p class="${n.warn ? 'warn-t' : ''}">${esc(n.text)}</p>`).join('')
    + (TM.seen.lost.length ? `<div class="cf-take"><p class="warn-t">${esc(TM.seen.lost.join('、'))}會一起刪掉，只能從「設定紀錄」還原。</p><label class="check"><input type="checkbox" data-t="sure" ${TM.sure ? 'checked' : ''}>我知道會刪掉</label></div>` : '');
}

// ---------------------------------------------------------------- 動作
const tmFocus = (s) => $(s)?.focus({preventScroll: true});
// 先讓伺服器檢查整份清單，通過才換成新的
async function tmTry(next, done) {
  const data = CF.data;
  TM.busy = true; TM.msg = null; CF.ok = ''; cfDraw();
  let r, bad;
  try { r = await cfPost('terms', {rev: data.rev, terms: next}); } catch (e) { bad = e.message; }
  TM.busy = false;
  if (CF.data !== data) return;                    // 已經換頁或重新整理
  if (bad) TM.msg = [bad, 'bad-t'];
  else { CF.now.terms = next; TM.seen = r; TM.sure = false; TM.edit = null; TM.msg = [r.lines.length ? '已改好，還沒有存檔' : '和原本的設定相同', r.lines.length ? 'good' : 'muted']; }
  if (shown !== 'config') return;
  cfDraw(); tmFocus(bad ? '.tm-form button.main, [data-a=tm-add]' : done);
}
function tmSubmit(f) {
  if (!f.dataset.tm) return false;
  const e = TM.edit, T = CF.now.terms, v = tmValue();
  if (e.row === 'first') tmTry({...T, first: {...T.first, ...v}}, '[data-a=tm-edit][data-m=first]');
  else {
    const row = {from: e.from, ...(e.row?.was && {was: e.row.was}), ...v};
    tmTry({...T, changes: e.row ? T.changes.map((c) => c === e.row ? row : c) : [...T.changes, row]}, `[data-a=tm-edit][data-m="${e.from}"]`);
  }
  return true;
}
function tmInput(el) {
  const f = el.dataset.t, e = TM.edit;
  if (!f) return false;
  if (el.type === 'number' && e) e[f] = el.value;
  return true;
}
function tmChange(el) {
  const f = el.dataset.t, e = TM.edit;
  if (!f) return false;
  if (f === 'sure') { TM.sure = el.checked; cfFootDraw(); tmFocus('[data-t=sure]'); return true; }
  if (!e || el.type === 'number') return true;
  TM.msg = null;
  if (f === 'on') { e.on[el.dataset.k] = el.checked; if (el.checked) { tmFill(e, el.dataset.k, tmAt(el.dataset.k, e.from, e.row)[0]); e.none &&= el.dataset.k !== 'kw'; } }
  else if (f === 'year' || f === 'month') {
    e.from = f === 'year' ? `${el.value}-${e.from.slice(5)}` : `${e.from.slice(0, 4)}-${p2(+el.value)}`;
    const same = !e.row && CF.now.terms.changes.find((c) => c.from === e.from);
    if (same) { tmOpen(same); TM.msg = [`${tmYm(same.from)}已經有一筆，改成修改那一筆`, 'muted']; }
  } else e[f] = el.type === 'checkbox' ? el.checked : el.value;
  if (f === 'plan') { e.own = tmOwn(); }
  cfDraw(); tmFocus(f === 'on' ? `[data-t=on][data-k=${el.dataset.k}]` : `[data-t=${f}]`);
  return true;
}
function tmClick(b) {
  const {a, m} = b.dataset, T = CF.now.terms;
  if (a === 'undo') { tmReset(); return false; }
  if (!a?.startsWith('tm-')) return false;
  const row = m === 'first' ? 'first' : T?.changes.find((c) => c.from === m) || null;
  CF.ok = '';
  if (a === 'tm-add' || a === 'tm-edit') {
    tmOpen(row);
    const same = !row && T.changes.find((c) => c.from === TM.edit.from);
    if (same) { tmOpen(same); TM.msg = [`${tmYm(same.from)}已經有一筆，改成修改那一筆。要改別的月份，請先取消再新增`, 'muted']; }
    cfDraw(); $('#tm-h')?.focus();
  }
  if (a === 'tm-more') { TM.edit.more = true; cfDraw(); tmFocus(`[data-t=${CF.data.terms.plans[TM.edit.plan].semi ? 'semi_kw' : 'sat_kw'}]`); }
  if (a === 'tm-no') { const r = TM.edit.row; TM.edit = TM.msg = null; cfDraw(); tmFocus(r ? `[data-a=tm-edit][data-m="${r.from || r}"]` : '[data-a=tm-add]'); }
  if (a === 'tm-del') tmTry({...T, changes: T.changes.filter((c) => c !== row)}, '[data-a=tm-add]');
  return true;
}
const tmReset = () => { Object.assign(TM, {edit: null, seen: null, sure: false, busy: false, msg: null}); };
CF.more.price = {key: 'terms', name: '電價與契約容量', diff: tmDiff, wrong: tmWrong, html: tmHtml, foot: tmFoot, body: () => tmDiff().length ? {...CF.now.terms, sure: TM.sure} : undefined, input: tmInput, change: tmChange, click: tmClick, submit: tmSubmit, reset: tmReset};
