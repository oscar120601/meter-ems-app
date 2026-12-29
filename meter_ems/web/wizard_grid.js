'use strict';
// 設定精靈：直接在網頁填（wg），和填到一半的草稿（wd）。對不對由主機檢查，和 Excel 匯入是同一套；草稿存在主機，不在瀏覽器
const WG_SH = [['site', '案場'], ['line', '1 連線'], ['meter', '2 電表'], ['point', '3 其他點位'], ['board', '配電盤']];
const WG_TIP = {site: '案場名稱和趨勢多久記一筆。', line: '先填閘道器或伺服器，有幾個 IP 就填幾列。軟體裡已經有的不用再填。', meter: '選單裡有的電表，選好型號就自動帶出全部點位。', point: '水表、感測器、冰水主機等，一列一個點位。先選連線，下面只會出現那種格式要填的欄位。', board: '沒有裝電表、但中間隔著的配電盤。沒有就不用填。'};
const WG_NONE = {'分類': '自動判斷', '用途': '分路', '資料型別': '不確定', '字組順序': '不確定', '功能碼': '3（最常見）', '接線': '單相', '趨勢多久記一筆': '15 分鐘'};
const WG_WIDE = {'通訊格式': 230, '型號': 230, 'IP 位址或網址': 180, '單位': 170, '資料型別': 200, '字組順序': 180, '位址寫法': 190, '點位位址': 180, '量測項目': 170, '站號': 76, '連接埠': 90, '第幾迴路': 84, '接線': 90, '倍率': 76, '讀取間隔（秒）': 110, '用途': 130, '分類': 110, '位置': 120};
// 加一列時沿用上一列的這些欄位。名稱和上層一定要自己填，不猜
const WG_SAME = {meter: ['連線', '型號', '接線', '位置'], point: ['連線', '站號或設備 IP', '設備名稱', '位址寫法', '功能碼', '資料型別', '字組順序', '分類', '位置', '設備'], line: [], board: [], site: []};
const WG_LABEL = {'點位位址': {'bacnet-ip': '物件', 'opc-ua': '節點', mqtt: '主題', snmp: 'OID', rest: '路徑', database: 'SELECT 查詢', 'modbus-tcp': '位址'}, '站號或設備 IP': {'modbus-tcp': '站號', 'bacnet-ip': '設備 IP', snmp: '設備 IP'}};
const WG_HINT = {'連線名稱': 'B1 閘道器', '迴路名稱': '冰水主機 1', '倍率': '1', '讀取間隔（秒）': '60', '設備名稱': 'B1 水表',
  '點位位址': {'modbus-tcp': '40001', 'bacnet-ip': 'analog-input:3', 'opc-ua': 'ns=2;s=…', mqtt: 'roof/tank', snmp: '1.3.6.1…', rest: 'inverters', database: 'select …'}, '內容裡的欄位': {mqtt: 'power.total', rest: 'power.total', database: 'value'}, '篩選條件': {database: 'tag=CH1'},
  'IP 位址或網址': {'modbus-tcp': '192.168.1.10', 'opc-ua': '192.168.1.20', mqtt: '192.168.1.30', rest: 'http://', database: '192.168.1.40', 'bacnet-ip': '不用填', snmp: '不用填'}, '連接埠': {'modbus-tcp': '502', 'bacnet-ip': '47808', 'opc-ua': '4840', mqtt: '1883', snmp: '161'}, '站號或設備 IP': {'modbus-tcp': '1', 'bacnet-ip': '192.168.1.50', snmp: '192.168.1.50'}};
const WG_ICO = {more: '<circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/>', copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h8"/>', del: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5"/>'};
const WG_PASTE = 2000;

// ---------------------------------------------------------------- 草稿
const wdId = () => Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, '0')).join('');
const wdLeft = (I) => !!(I.rows && (I.dirty || I.bad || I.clash));
const wdWho = (d) => d.who ? d.who : '這台電腦的使用者';
/** 內容改了：等一下就存。連著改只存一次 */
function wdTouch(I) {
  I.did ??= wdId(); I.by ??= wdId(); I.rev ??= 0;
  I.dirty = (I.dirty || 0) + 1;
  clearTimeout(I.timer);
  if (!I.clash) I.timer = setTimeout(() => wdSave(I), 800);
  wdShow(I);
}
/** 回傳現在的內容是不是都存好了 */
async function wdSave(I) {
  clearTimeout(I.timer);
  if (I.saving) { await I.saving; return I.dirty && !I.bad ? wdSave(I) : !I.dirty; }
  if (!I.dirty || I.clash) return !I.dirty;
  const rows = wgReal(I), n = I.dirty;
  if (!rows.length && !I.rev) { I.dirty = 0; I.bad = ''; wdShow(I); return true; }
  I.saving = (async () => {
    try {
      const r = await wzPost('draft-save', {id: I.did, rev: I.rev, by: I.by, name: I.title || I.name || '', web: !!I.web, rows});
      if (r.clash) I.clash = r.clash;
      else { I.rev = r.rev; I.kept = r.t; if (I.dirty === n) I.dirty = 0; }
      I.bad = '';
    } catch (e) { I.bad = e.message; }
  })();
  await I.saving; I.saving = null;
  if (I.dirty && !I.clash) I.timer = setTimeout(() => { if (WZ.imp === I) wdSave(I); }, I.bad ? 10000 : 800);
  wdShow(I);
  return !I.dirty;
}
function wdText(I) {
  if (I.clash) return ['bad-t', '× 還沒暫存'];
  if (I.bad) return ['bad-t', `× 還沒暫存：${I.bad}。每 10 秒會再試一次`];
  if (I.dirty) return ['muted', '暫存中…'];
  return I.kept ? ['good', `✓ 已自動暫存 ${hm(I.kept)}`] : ['muted', '填了就會自動暫存'];
}
function wdClash(I) {
  const c = I.clash; if (!c) return '';
  return c.gone ? `<p><b>這份草稿已經被加入或丟掉了。</b>你剛改的還沒暫存。</p><div class="seg"><button type="button" class="main" data-a="wd-both">存成新的一份</button></div>`
    : `<p><b>${esc(wdWho(c))}在 ${md(c.t)} ${hm(c.t)} 也改了這份草稿（${c.n} 列）。</b>你剛改的還沒暫存，要留哪一份？</p><div class="seg"><button type="button" class="main" data-a="wd-both">兩份都留</button><button type="button" data-a="wd-mine">用我的蓋過去</button><button type="button" data-a="wd-theirs">改用對方的</button></div>`;
}
const wdState = (I) => { const [cls, text] = wdText(I); return `<div class="wd-top"><label>這份的名稱<input id="wd-name" value="${esc(I.title ?? I.name ?? '')}" maxlength="60" placeholder="例如 B1 機房" autocomplete="off"></label><span id="wd" class="${cls}">${esc(text)}</span></div><div id="wd-box" role="alert">${wdClash(I)}</div>`; };
function wdShow(I) {
  if (WZ.imp !== I) return;
  const el = $('#wd'), box = $('#wd-box'), [cls, text] = wdText(I);
  if (el) { el.className = cls; el.textContent = text; }
  if (box) box.innerHTML = wdClash(I);
}
/** 要離開目前這份：先存好。存不進去就先問，再按一次才放棄 */
async function wdLeave(then) {
  const I = WZ.imp;
  if (!I?.rows) return then(false);
  if (I.leaving) return;
  I.leaving = true;
  const ok = await wdSave(I); I.leaving = false;
  if (WZ.imp !== I) return;
  if (!ok && !I.sure) { I.sure = true; return wzSay('剛改的還沒暫存，離開就會不見。確定要放棄的話，再按一次', 'warn-t'); }
  clearTimeout(I.timer);
  then(ok && !!I.rev);
}
async function wdFetch() {
  let got;
  try { got = await wzPost('draft-list'); } catch { return; }            // 清單只是方便，拿不到就留原本的
  if (!WZ.data) return;
  WZ.data.drafts = got;
  const el = $('#wd-list'); if (el) el.innerHTML = wdItems();
}
const wdOpen = () => (WZ.data.drafts || []).filter((d) => !(WZ.used || []).some((u) => u.id === d.id));
const wdCount = () => { const n = wdOpen().length; return n ? `<p><button type="button" class="text" data-a="wi-open">有 ${n} 份填到一半的，按這裡繼續</button></p>` : ''; };
const wdItems = () => { const l = wdOpen(); return l.length ? `<h2>還沒填完的</h2><ul class="wd-list">${l.map((d) => `<li data-draft="${esc(d.id)}" data-rev="${d.rev}"><span><b>${esc(d.bad ? '讀不出來的草稿' : d.name)}</b><br><span class="muted">${d.bad ? '檔案壞了，只能丟掉' : `${d.n} 列，${esc(wdWho(d))} ${md(d.t)} ${hm(d.t)} 改的`}</span></span>${d.bad ? '' : '<button type="button" class="main" data-a="wd-go">繼續填</button>'}<button type="button" data-a="wd-drop">丟掉</button></li>`).join('')}</ul>` : ''; };
const wdList = () => `<div id="wd-list">${wdItems()}</div>`;
async function wdResume(id) {
  wzSay('打開草稿…', 'muted');
  try {
    const d = await wzPost('draft-load', {id});
    const I = WZ.imp = {limit: WI_PAGE, show: '', notes: [], back: [], did: id, by: wdId(), rev: d.rev, name: d.name, title: d.name, web: d.web, rows: d.rows, kept: d.t};
    if (d.web) return await wgOpen(I);
    await wiTest(I, d.rows, true);
  } catch (e) { if (!WZ.imp?.res) WZ.imp = {limit: WI_PAGE, show: '', notes: []}; wzDraw(); wdFetch(); wzSay(e.message); }
}

// ---------------------------------------------------------------- 列和欄位
const wgFill = (v) => JSON.stringify(Object.entries(v).filter(([, x]) => x));
/** 只有自動帶出的內容、人還沒動過的列，不檢查也不匯入 */
const wgBlank = (r) => r.def != null && wgFill(r.v) === r.def;
const wgReal = (I) => I.rows.filter((r) => !wgBlank(r)).map(({def, ...r}) => r);
const wgKind = (I, name) => WZ.data.intake.kinds[I.res?.kinds[name]] || null;
const wgKindOf = (I, r) => r.s === 'line' ? WZ.data.intake.kinds[r.v['通訊格式']] : r.s === 'point' ? wgKind(I, r.v['連線']) : null;
const wgPick = (x, k) => typeof x === 'string' ? x : x?.[k?.id] || '';
const wgName = (f, k) => WG_LABEL[f]?.[k?.id] || f;
const wgModel = (r) => WZ.data.templates.find((t) => t.name === r.v['型號']);
const wgIs = (I, s) => I.rows.some((r) => r.s === s && !wgBlank(r));
const wgLines = (I) => { const had = Object.keys(I.res?.kinds || {}), more = I.rows.filter((r) => r.s === 'point' && !wgBlank(r) && !had.includes(r.v['連線'] || '')).map((r) => r.v['連線'] || ''); return [...had, ...new Set(more)]; };
const wgRows = (I) => I.rows.map((r, i) => i).filter((i) => I.rows[i].s === I.sh && (I.sh !== 'point' || (I.rows[i].v['連線'] || '') === I.ln));
const wgFields = (I) => WZ.data.intake.fields[I.sh].map((f) => f[0]);
function wgMust(f, s, k) {
  if (k && (k.need.includes(f) || f === '站號或設備 IP' && !k.hide.includes(f))) return true;
  return !!WZ.data.intake.fields[s].find((x) => x[0] === f)?.[1];
}
function wgCols(I) {
  const has = (f) => wgRows(I).some((i) => I.rows[i].v[f]);
  if (I.sh === 'line') return ['連線名稱', '通訊格式', 'IP 位址或網址', '連接埠', ...(I.rows.some((r) => r.s === 'line' && (wgKindOf(I, r)?.id === 'database' || r.v['資料庫名稱'])) ? ['資料庫名稱'] : []), '讀取間隔（秒）'];
  if (I.sh === 'meter') return ['連線', '站號', '型號', '迴路名稱', ...(has('第幾迴路') || wgRows(I).some((i) => wgModel(I.rows[i])?.channels) ? ['第幾迴路', '接線'] : []), '分類', '位置', '用途'];
  if (I.sh !== 'point') return wgFields(I);
  const k = wgKind(I, I.ln);
  return [...(k ? [] : ['連線']), ...['站號或設備 IP', '設備名稱', '量測項目', '單位', '點位位址', '內容裡的欄位', '篩選條件', '位址寫法', '資料型別', '字組順序', '倍率'].filter((f) => !k || !k.hide.includes(f))];
}
/** 收在「更多欄位」的：這種格式用不到、但已經有內容的也列出來，不會藏起來 */
const wgMore = (I, r) => { const cols = wgCols(I), k = wgKindOf(I, r); return wgFields(I).filter((f) => !cols.includes(f) && (r.v[f] || !k?.hide.includes(f) && !(['第幾迴路', '接線'].includes(f) && wgModel(r)?.channels === 0))); };
const wgOpts = (I, r, f) => { const o = I.res.opts; return f === '連線' ? Object.keys(I.res.kinds).filter((n) => r.s !== 'meter' || wgKind(I, n)?.id === 'modbus-tcp') : f === '單位' ? o[f][r.v['量測項目']] || [] : f === '分類' ? null : o[f]; };
function wgInput(I, i, f, k) {
  const r = I.rows[i], v = r.v[f] || '', o = wgOpts(I, r, f), bad = I.got[i]?.issues.some((y) => y.f === f && y.lvl === 'err' && (v || I.asked)), at = `data-g="${esc(f)}" data-i="${i}" aria-label="${esc(wgName(f, k))}" aria-describedby="wg-m-${i}" ${bad ? 'aria-invalid="true"' : ''} style="width:${f === '站號或設備 IP' && k?.id === 'modbus-tcp' ? 76 : WG_WIDE[f] || 150}px"`;
  if (o) return `<select ${at}>${wzOpt([['', WG_NONE[f] || ''], ...(v && !o.includes(v) ? [[v, `${v}（不在選單裡）`]] : []), ...o.map((x) => [x, x]), ...(f === '型號' ? [[WM_NEW, '＋ 新增選單裡沒有的型號']] : [])], v)}</select>`;
  const hint = f === '第幾迴路' ? (wgModel(r)?.channels ? `1～${wgModel(r).channels}` : '不用填') : wgPick(WG_HINT[f], k);
  return `<input ${at} value="${esc(v)}" placeholder="${esc(f === '分類' ? '自動判斷' : hint)}" ${f === '分類' ? 'list="wz-cats"' : ''} ${['站號', '第幾迴路', '連接埠'].includes(f) ? 'inputmode="numeric"' : ''} autocomplete="off">`;
}
/** 一列的檢查結果。必填還空著的，列成「還差」，不用錯誤嚇人 */
function wgMsg(I, i) {
  const r = I.rows[i], x = I.got[i], k = wgKindOf(I, r);
  if (wgBlank(r)) return '';
  if (!x) return I.fail ? `<span class="bad-t">× 還沒檢查：${esc(I.fail)}</span>` : '<span class="muted">檢查中…</span>';
  const miss = [...new Set(x.issues.filter((y) => y.lvl === 'err' && !r.v[y.f]).map((y) => wgName(y.f, k)))], rest = x.issues.filter((y) => !(y.lvl === 'err' && !r.v[y.f]));
  const out = [miss.length ? `<span class="warn-t">還差：${miss.map(esc).join('、')}</span>` : '', ...rest.map((y) => `<span class="${y.lvl === 'err' ? 'bad-t' : y.lvl === 'warn' ? 'warn-t' : 'muted'}">${y.lvl === 'err' ? '× ' : y.lvl === 'warn' ? '！' : ''}${esc(y.msg)}</span>`)].filter(Boolean);
  if (x.st === 'have') out.push(`<span class="muted">＝ 軟體裡已經有了${x.diff.length && !x.upd ? '，內容不同，核對時再選要用哪一個' : ''}</span>`);
  else if (!out.length) out.push(`<span class="good">✓ ${x.note ? esc(x.note) : '可以加入'}</span>`);
  return out.join(' ');
}
const wgCount = (I, s) => I.rows.filter((r) => r.s === s && !wgBlank(r)).length;

// ---------------------------------------------------------------- 畫面
function wgGrid(I) {
  const cols = wgCols(I), at = wgRows(I), k = I.sh === 'point' ? wgKind(I, I.ln) : null, lines = wgLines(I), modbus = lines.some((n) => wgKind(I, n)?.id === 'modbus-tcp');
  const need = I.sh === 'meter' && !modbus && !at.length || I.sh === 'point' && !lines.length;
  const ico = (a, name, more = '') => `<button type="button" class="wg-ico" data-a="wg-${a}" title="${name}" aria-label="${name}" ${more}><svg viewBox="0 0 24 24" aria-hidden="true">${WG_ICO[a]}</svg></button>`;
  const row = (i) => { const r = I.rows[i], hid = wgMore(I, r), n = hid.filter((f) => r.v[f] && f !== '連線').length, open = I.edit === i;
    return `<tr data-i="${i}"><th scope="row" class="muted">${r.auto ? '自動' : r.n}</th>${cols.map((f) => `<td data-l="${esc(wgName(f, k))}">${wgInput(I, i, f, k || wgKindOf(I, r))}</td>`).join('')}<td class="wg-act"><div>${hid.length ? ico('more', `更多欄位${n ? `，已填 ${n} 個` : ''}`, `aria-expanded="${open}"`) + (n ? `<span class="wg-n" aria-hidden="true">${n}</span>` : '') : ''}${ico('copy', '複製這一列')}${ico('del', '刪除這一列')}</div></td></tr>
    ${open ? `<tr class="wg-more" data-i="${i}"><td colspan="${cols.length + 2}"><div class="tools">${hid.map((f) => `<label>${esc(wgName(f, k))}${wgInput(I, i, f, wgKindOf(I, r))}<span class="muted">${esc(WZ.data.intake.fields[I.sh].find((x) => x[0] === f)[2])}</span></label>`).join('')}</div></td></tr>` : ''}
    <tr class="wg-ms"><td colspan="${cols.length + 2}" id="wg-m-${i}" data-m="${i}">${wgMsg(I, i)}</td></tr>`; };
  return `<div class="wi-tabs" role="group" aria-label="要填哪一種">${WG_SH.filter(([s]) => s !== 'site' || wgIs(I, 'site')).map(([s, n]) => `<button type="button" data-a="wg-sh" data-k="${s}" aria-pressed="${I.sh === s}">${n} <b data-n="${s}">${wgCount(I, s)}</b></button>`).join('')}</div>
  <p class="muted">${WG_TIP[I.sh]}${I.sh === 'line' && WZ.data.lines.length ? `已經有：${WZ.data.lines.slice(0, 8).map((l) => esc(l.name || l.id)).join('、')}${WZ.data.lines.length > 8 ? ` 等 ${WZ.data.lines.length} 條` : ''}。` : ''}</p>
  <datalist id="wz-cats">${I.res.opts['分類'].map((c) => `<option value="${esc(c)}">`).join('')}</datalist>
  ${need ? `<p>先到「1 連線」填一條${I.sh === 'meter' ? ' Modbus ' : ''}連線，這裡才能填。</p><div><button type="button" class="main" data-a="wg-sh" data-k="line">去填連線</button></div>` : `
  ${I.sh === 'point' ? `<div class="wi-tabs" role="group" aria-label="哪一條連線">${lines.map((n) => `<button type="button" data-a="wg-ln" data-k="${esc(n)}" aria-pressed="${n === I.ln}">${esc(n || '（還沒選連線）')} <span class="muted">${esc(wgKind(I, n) ? I.res.kinds[n].split('（')[0] : '找不到')}</span> <b>${I.rows.filter((r) => r.s === 'point' && !wgBlank(r) && (r.v['連線'] || '') === n).length}</b></button>`).join('')}</div>` : ''}
  ${at.length ? `<div class="scroll wg-box"><table class="stack wg"><thead><tr><th scope="col"><span class="sr">第幾列</span></th>${cols.map((f) => `<th scope="col">${esc(wgName(f, k))}${wgMust(f, I.sh, k) ? '＊' : ''}</th>`).join('')}<th scope="col" class="wg-act"><span class="sr">動作</span></th></tr></thead><tbody>${at.slice(0, I.limit).map(row).join('')}</tbody></table></div>` : '<p class="empty">還沒有內容</p>'}
  ${at.length > I.limit ? `<div><button type="button" data-a="wg-page">再顯示 ${Math.min(WI_PAGE, at.length - I.limit)} 列（還有 ${at.length - I.limit} 列）</button></div>` : ''}
  <div class="seg"><button type="button" data-a="wg-add">加一列</button>${['line', 'site', 'board'].includes(I.sh) ? '' : '<button type="button" data-a="wg-add" data-x="5">加 5 列</button>'}${I.back.length ? '<button type="button" data-a="wg-undo">復原上一步</button>' : ''}</div>
  <p class="muted">有＊的一定要填。也可以在 Excel 複製好幾格，點一格再貼上，會往右、往下填。</p>`}
  <div class="wi-foot"><p id="wz-msg" role="status" class="${WZ.msg?.cls || ''}">${esc(WZ.msg?.text)}</p><button type="button" class="main" data-a="wg-check">下一步：核對</button></div>`;
}
/** 重畫，游標留在原本那一格。列沒有增減時（same），正在打、還沒收的字也留著 */
function wgDraw(at = null, same = false) {
  const el = document.activeElement, was = at || (el?.dataset?.g ? [el.dataset.i, el.dataset.g] : null), box = $('.wg-box'), x = box?.scrollLeft;
  const typed = same && !at && was && el.tagName === 'INPUT' ? [el.value, el.selectionStart, el.selectionEnd] : null;
  wzDraw();
  if (x) { const b = $('.wg-box'); if (b) b.scrollLeft = x; }
  if (was && wgFocus(...was) && typed) { const now = document.activeElement; now.value = typed[0]; now.setSelectionRange(typed[1], typed[2]); }
}
const wgFocus = (i, f) => { const el = [...document.querySelectorAll('[data-g]')].find((x) => +x.dataset.i === +i && (!f || x.dataset.g === f)); el?.focus(); return !!el; };
/** 只更新檢查結果，不動輸入格，打字才不會被打斷 */
function wgPatch(I) {
  document.querySelectorAll('[data-m]').forEach((el) => { const t = wgMsg(I, +el.dataset.m); if (el.innerHTML !== t) el.innerHTML = t; });
  document.querySelectorAll('[data-n]').forEach((el) => { el.textContent = wgCount(I, el.dataset.n); });
  document.querySelectorAll('[data-g]').forEach((el) => { const r = I.rows[+el.dataset.i], bad = I.got[+el.dataset.i]?.issues.some((y) => y.f === el.dataset.g && y.lvl === 'err' && r.v[y.f]); bad ? el.setAttribute('aria-invalid', 'true') : el.removeAttribute('aria-invalid'); });
}

// ---------------------------------------------------------------- 檢查
/** 送去主機檢查。回來以前又改過的，這次的結果就不用了 */
async function wgTest(I) {
  clearTimeout(I.testT);
  const seq = I.seq = (I.seq || 0) + 1, at = I.rows.map((_, i) => i).filter((i) => !wgBlank(I.rows[i]));
  let res;
  try { res = await wzPost('import-check', {rows: wgReal(I), now: wiNow()}); } catch (e) {
    if (WZ.imp === I && I.seq === seq) { I.fail = e.message; wgPatch(I); if (I.grid) I.testT = setTimeout(() => wgTest(I), 10000); }
    return false;
  }
  if (WZ.imp !== I || I.seq !== seq) return false;
  I.res = res; I.got = []; I.fail = '';
  let swap = false;
  at.forEach((i, j) => { const x = I.got[i] = res.rows[j]; if (x.menu) { swap = true; I.rows[i] = {...I.rows[i], v: {...I.rows[i].v, ...x.menu}}; } });
  if (I.grid) swap && !WZ.ime ? wgDraw(null, true) : wgPatch(I);         // 正在選字時重畫會打斷輸入法
  return true;
}
const wgSoon = (I) => { clearTimeout(I.testT); I.testT = setTimeout(() => wgTest(I), 300); };
function wgSnap(I, key = '') { if (key && key === I.snap) return; I.snap = key; I.back = [...I.back.slice(-19), I.rows]; }
/** 網頁填的沒有檔案，列號就是畫面上的第幾列；從檔案來的保留檔案的列號，新加的往後編 */
function wgNum(I) {
  const n = {};
  if (I.web) I.rows = I.rows.map((r) => ({...r, n: n[r.s] = (n[r.s] || 0) + 1}));
  else { I.rows.forEach((r) => { n[r.s] = Math.max(n[r.s] || 1, r.n); }); I.rows = I.rows.map((r) => r.n ? r : {...r, n: ++n[r.s]}); }
}
/** 改一格，連帶要改的一起改：改連線名稱時用到它的列、換量測項目時的單位 */
function wgSet(I, i, f, v) {
  const r = I.rows[i], was = r.v[f] || '', nv = {...r.v, [f]: v};
  if (was === v) return false;
  if (f === '量測項目' && v) { const o = I.res.opts['單位'][v]; if (o && !o.includes(nv['單位'])) nv['單位'] = o.length === 1 ? o[0] : ''; }
  if (r.s === 'line' && f === '連線名稱' && was && v) { I.rows = wiRename(I.rows, i, nv); if (I.ln === was) I.ln = v; if (I.res.kinds[was] && !WZ.data.lines.some((l) => (l.name || l.id) === was)) { I.res.kinds[v] = I.res.kinds[was]; delete I.res.kinds[was]; } }
  I.rows = I.rows.map((x, k) => k === i ? wiPut(x, nv) : x);
  return true;
}
function wgNew(I, last = I.rows[wgRows(I).at(-1)]) {
  const v = {}, m = last && wgModel(last);
  if (I.sh === 'point') v['連線'] = I.ln;
  if (I.sh === 'meter') v['連線'] = wgOpts(I, {s: 'meter', v: {}}, '連線')[0] || '';
  if (last) {
    WG_SAME[I.sh].forEach((f) => { if (last.v[f]) v[f] = last.v[f]; });
    if (wgKind(I, I.ln)?.id === 'database' && I.sh === 'point' && last.v['點位位址']) v['點位位址'] = last.v['點位位址'];
    if (I.sh === 'meter' && +last.v['站號']) {
      const ch = +last.v['第幾迴路'], next = ch + (last.v['接線'] === '三相' ? m?.group || 3 : 1);
      if (m?.channels && ch && next <= m.channels) { v['站號'] = last.v['站號']; v['第幾迴路'] = String(next); }
      else { if (+last.v['站號'] < 247) v['站號'] = String(+last.v['站號'] + 1); if (m?.channels) v['第幾迴路'] = '1'; }
    }
  }
  return {s: I.sh, n: 0, v, def: wgFill(v)};
}
function wgAdd(I, n = 1) { for (let i = 0; i < n; i++) I.rows = [...I.rows, wgNew(I)]; wgNum(I); }
/** 第一次打開某一張：先放空白列，不用先按「加一列」 */
function wgStartRows(I) {
  if (I.sh === 'point' && !wgLines(I).includes(I.ln)) I.ln = wgLines(I)[0] ?? '';
  if (wgRows(I).length || I.sh === 'site' || I.sh === 'point' && !wgLines(I).length || I.sh === 'meter' && !wgOpts(I, {s: 'meter', v: {}}, '連線').length) return;
  wgAdd(I, ['line', 'board'].includes(I.sh) || innerWidth <= 700 ? 1 : 3);
}
async function wgOpen(I, sh = '', ln = '') {
  Object.assign(I, {got: [], back: I.back || [], limit: WI_PAGE, edit: null, seq: I.seq || 0});
  I.rows = I.rows.map((r) => r);
  if (!await wgTest(I)) { if (WZ.imp === I) throw new Error(I.fail || '沒有完成，請再試一次'); return; }
  const bad = I.rows.findIndex((_, i) => I.got[i]?.st === 'err'), at = I.rows[bad] || I.rows.find((r) => r.s !== 'site') || I.rows[0];
  I.sh = sh || at?.s || (WZ.data.lines.length ? 'meter' : 'line'); I.ln = ln || (at?.s === 'point' ? at.v['連線'] || '' : '');
  I.grid = true; I.back = []; WZ.msg = null;
  if (I.sh === 'meter' && !wgOpts(I, {s: 'meter', v: {}}, '連線').length && !wgRows(I).length) I.sh = 'line';
  wgStartRows(I); wzDraw(); scrollTo(0, 0);
}

// ---------------------------------------------------------------- 動作
const WG_REDRAW = ['通訊格式', '量測項目', '型號', '連線'];
function wgEdit(el) {
  const I = WZ.imp, f = el.dataset.g, i = +el.dataset.i;
  if (el.id === 'wd-name') { if ((I.title ?? I.name ?? '') !== el.value.trim()) { I.title = el.value.trim(); wdTouch(I); } return; }
  if (!f || !I.rows[i]) return;
  const v = el.value.trim();
  if ((I.rows[i].v[f] || '') === v) return;
  wgSnap(I, `${i}|${f}`);
  wgSet(I, i, f, v);
  delete I.got[i];
  if (WG_REDRAW.includes(f)) { if (f === '連線' && I.sh === 'point') I.ln = v; wgDraw(null, true); } else wgPatch(I);
  if (!$('[data-a=wg-undo]')) { const s = $('[data-a=wg-add]')?.parentElement; s?.insertAdjacentHTML('beforeend', '<button type="button" data-a="wg-undo">復原上一步</button>'); }
  wdTouch(I); wgSoon(I);
}
/** 結構變了（加、刪、貼上、復原）：重畫、暫存、重新檢查 */
function wgAfter(I, focus) { I.snap = ''; wgDraw(focus); wdTouch(I); return wgTest(I); }
function wgClick(a, b) {
  const I = WZ.imp, i = +b.closest('[data-i]')?.dataset.i, id = b.closest('[data-draft]')?.dataset.draft;
  if (a === 'wd-go') return wdResume(id);
  if (a === 'wd-drop') {
    if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = '確定丟掉？'; return; }
    return wzPost('draft-drop', {id, rev: +b.closest('[data-draft]').dataset.rev}).then((l) => { WZ.data.drafts = l; wzSay('已丟掉', 'good'); }).catch((e) => { wzSay(e.message); return wdFetch(); }).finally(() => { const el = $('#wd-list'); if (el) el.innerHTML = wdItems(); });
  }
  if (a === 'wd-both') { if (!I.clash.gone) I.title = `${I.title || I.name || '未命名'}（我改的）`.slice(0, 60); Object.assign(I, {did: wdId(), rev: 0, clash: null, kept: 0}); const el = $('#wd-name'); if (el) el.value = I.title ?? I.name ?? ''; wdTouch(I); return wdSave(I); }
  if (a === 'wd-mine') { I.rev = I.clash.rev; I.clash = null; wdTouch(I); return wdSave(I); }
  if (a === 'wd-theirs') return wdResume(I.did);
  if (a === 'wg-web') return wdLeave(async () => { WZ.imp = {limit: WI_PAGE, show: '', notes: [], back: [], rows: [], web: true}; wzSay('準備表格…', 'muted'); try { await wgOpen(WZ.imp); wgFocus(0); } catch (e) { WZ.imp = null; wzDraw(); wzSay(e.message); } });
  if (a === 'wg-grid') { const e = I.show ? I.rows[wiShown(I)[0]] : null; return wgOpen(I, e?.s, e?.v['連線']).catch((x) => wzSay(x.message)); }
  if (a === 'wg-sh') return wgTest(I).then(() => { if (WZ.imp !== I) return; const keep = I.rows.filter((r) => !wgBlank(r)); I.rows = keep; I.got = []; I.sh = b.dataset.k; I.limit = WI_PAGE; I.edit = null; WZ.msg = null; wgStartRows(I); wgNum(I); wzDraw(); return wgTest(I); });
  if (a === 'wg-ln') { I.rows = I.rows.filter((r) => !wgBlank(r)); I.got = []; I.ln = b.dataset.k; I.limit = WI_PAGE; I.edit = null; wgStartRows(I); wgNum(I); wzDraw(); return wgTest(I); }
  if (a === 'wg-page') { I.limit += WI_PAGE; return wzDraw(); }
  if (a === 'wg-more') { I.edit = I.edit === i ? null : i; wzDraw(); return document.querySelector('.wg-more [data-g]')?.focus(); }
  if (a === 'wg-add') { const at = I.rows.length; wgSnap(I); wgAdd(I, +b.dataset.x || 1); I.limit = Math.max(I.limit, wgRows(I).length); wgDraw(); const cols = wgCols(I); return void wgFocus(at, cols.find((f) => !I.rows[at].v[f])); }
  if (a === 'wg-undo') { I.rows = I.back.pop(); I.got = []; I.edit = null; if (I.sh === 'point' && !wgRows(I).length) I.ln = I.rows.find((r) => r.s === 'point')?.v['連線'] || I.ln; wzSay('已復原上一步', 'good'); return wgAfter(I); }
  if (a === 'wg-copy') { const {def, keep, upd, auto, ...r} = I.rows[i]; wgSnap(I); I.rows = I.rows.toSpliced(i + 1, 0, {...r, n: 0, v: {...r.v}}); I.got = []; I.edit = null; wgNum(I); wzSay('已複製，請改掉不一樣的地方', 'good'); return wgAfter(I, [i + 1, wgCols(I)[0]]); }
  if (a === 'wg-del') { wgSnap(I); I.rows = I.rows.toSpliced(i, 1); I.got = []; I.edit = null; wgNum(I); wzSay('已刪除 1 列。按「復原上一步」可以拿回來', 'good'); return wgAfter(I); }
  if (a === 'wg-check') return wgNext(I);
}
async function wgNext(I) {
  const rows = wgReal(I);
  if (!rows.length) return wzSay('還沒有填任何內容');
  if (I.moving) return;
  I.moving = true; wzSay('檢查中…', 'muted'); clearTimeout(I.testT); I.seq++;
  const was = I.rows;
  I.rows = rows; if (I.web) wgNum(I);
  I.grid = false; I.back = [];
  try { await wiTest(I, I.rows, true); } catch (e) { if (WZ.imp === I) { I.grid = true; I.rows = was; wzSay(e.message); } }
  I.moving = false;
}
/** Excel 複製出來的內容。格子裡有換行或 Tab 時，Excel 會用雙引號包起來 */
function wgTsv(text) {
  const rows = [[]]; let s = '', q = false;
  const t = text.replace(/\r\n?/g, '\n').replace(/\n+$/, '');
  for (let i = 0; i < t.length; i++) {
    const c = t[i];
    if (q) { if (c === '"' && t[i + 1] === '"') { s += '"'; i++; } else if (c === '"') q = false; else s += c === '\n' ? ' ' : c; }
    else if (c === '"' && !s) q = true;
    else if (c === '\t') { rows.at(-1).push(s.trim()); s = ''; }
    else if (c === '\n') { rows.at(-1).push(s.trim()); s = ''; rows.push([]); }
    else s += c;
  }
  rows.at(-1).push(s.trim());
  return rows;
}
function wgPaste(I, i, f, text) {
  const all = wgTsv(text), cols = wgCols(I), k = I.sh === 'point' ? wgKind(I, I.ln) : null, c0 = cols.indexOf(f), said = [];
  if (c0 < 0) return false;
  const head = all[0].filter(Boolean);
  if (all.length > 1 && head.length && head.every((x) => WZ.data.intake.fields[I.sh].some(([n]) => [n, n + '＊', wgName(n, k)].includes(x)))) { all.shift(); said.push('標題列沒有放進去'); }
  const g = all.slice(0, WG_PASTE), over = Math.max(...g.map((l) => l.length)) - (cols.length - c0);
  if (all.length > g.length) said.push(`一次最多貼 ${WG_PASTE} 列，後面 ${all.length - g.length} 列沒有放進去`);
  if (over > 0) said.push(`右邊多出來的 ${over} 欄沒有放進去`);
  wgSnap(I);
  let at = wgRows(I), p = at.indexOf(i);
  for (const line of g) {
    if (p >= at.length) { I.rows = [...I.rows, wgNew(I)]; at.push(I.rows.length - 1); }
    line.forEach((v, j) => { if (cols[c0 + j]) wgSet(I, at[p], cols[c0 + j], v); });
    p++;
  }
  I.got = []; I.limit = Math.max(I.limit, Math.min(p, WI_PAGE * 3)); I.edit = null; wgNum(I);
  wzSay([`貼上了 ${g.length} 列`, ...said].join('。'), said.length ? 'warn-t' : 'good');
  wgAfter(I, [i, f]);
  return true;
}
addEventListener('compositionstart', () => { WZ.ime = true; });
addEventListener('compositionend', () => { WZ.ime = false; });
function wgListen(v) {
  v.onpaste = (e) => {
    const I = WZ.imp, el = e.target.closest?.('[data-g]'); if (!I?.grid || !el) return;
    const t = e.clipboardData.getData('text/plain'), many = /[\t\n]/.test(t.replace(/[\r\n]+$/, ''));
    if (many || el.tagName === 'SELECT') { e.preventDefault(); wgPaste(I, +el.dataset.i, el.dataset.g, t); }
  };
  // 按 Enter 往下一列，和 Excel 一樣。選字中的 Enter 是在選字，不算
  v.onkeydown = (e) => {
    const I = WZ.imp, el = e.target; if (!I?.grid || e.key !== 'Enter' || e.isComposing || e.keyCode === 229 || el.tagName !== 'INPUT' || !el.dataset?.g) return;
    e.preventDefault(); wgEdit(el);
    const at = wgRows(I), next = at[at.indexOf(+el.dataset.i) + 1];
    if (next != null && wgFocus(next, el.dataset.g)) return;
    if (next == null && !wgBlank(I.rows[+el.dataset.i])) { wgSnap(I); wgAdd(I); I.limit = Math.max(I.limit, wgRows(I).length); wgDraw([I.rows.length - 1, el.dataset.g]); }
  };
  // 打字停一下就先收，不用離開那一格也會檢查和暫存。連線名稱要等打完，不然會改到別條連線
  v.oninput = (e) => { const I = WZ.imp, el = e.target; if (!I?.rows || !(I.grid && el.dataset?.g && el.dataset.g !== '連線名稱' || el.id === 'wd-name') || el.tagName !== 'INPUT') return; clearTimeout(I.typeT); I.typeT = setTimeout(() => { if (WZ.imp === I && el.isConnected && !e.isComposing) wgEdit(el); }, 900); };
}
