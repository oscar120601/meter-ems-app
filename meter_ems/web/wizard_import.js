'use strict';
// 設定精靈：點位匯入。選檔 → 對欄位（認不得的表格才有）→ 核對 → 加入精靈。對不對都由主機檢查，這裡只負責顯示和修改
const WI_ST = {ok: ['✓', '可以加入', 'good'], warn: ['！', '要確認', 'warn-t'], err: ['×', '有錯', 'bad-t'], have: ['＝', '已經有了', 'muted']};
const WI_KINDS = [['', '通用（全部通訊格式）'], ['-modbus-tcp', '只有 Modbus'], ['-bacnet-ip', '只有 BACnet'], ['-opc-ua', '只有 OPC UA'], ['-mqtt', '只有 MQTT'], ['-snmp', '只有 SNMP'], ['-rest', '只有 REST API'], ['-database', '只有資料庫']];
const WI_PAGE = 100;
const WI_LOGIN = ['mqtt', 'opc-ua', 'rest', 'database', 'snmp'];
const wiNow = () => { const {site, lines, devices, nodes} = WZ.data; return {site, lines, devices, nodes, used: [...WZ.first, ...SITE.circuits.map((c) => c.id), ...Object.keys(SITE.boards || {})]}; };
/** 離開網頁要不要先問：草稿已經存好的不用問 */
const wiDirty = () => !!(WZ.data && (WZ.imp && wdLeft(WZ.imp) || WZ.undo || wmDirty()));

// ---------------------------------------------------------------- 下載
async function wiSave(kind, body = {}) {
  wzSay('產生檔案中…', 'muted');
  try {
    let r;
    try { r = await fetch('api/wizard/import-file', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-EMS': '1'}, body: JSON.stringify({code: WZ.code, kind, ...body})}); } catch { throw new Error('連不到收集主機'); }
    if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(typeof d.detail === 'string' ? d.detail : '沒有完成（' + r.status + '）'); }
    const name = decodeURIComponent((r.headers.get('Content-Disposition') || '').split("''")[1] || '點位.xlsx'), a = document.createElement('a');
    a.href = URL.createObjectURL(await r.blob()); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    const tell = decodeURIComponent(r.headers.get('X-Tell') || '');
    wzSay(`已下載 ${name}${tell ? '。' + tell : ''}`, tell ? 'warn-t' : 'good');
  } catch (e) { wzSay(e.message); }
}
/** 找到的點位 → 範本的列。沒有選量測項目的也列出來，在 Excel 裡再填 */
function wiFound(l) {
  const S = wsState(l), on = S.points.filter((p) => p.on);
  const rows = (on.length ? on : S.points).filter((p) => !p.table).map((p) => {
    const s = p.spec || {}, u = p.q && wsUnits(p.q).length ? wsUnit(p.q, p.uid).name : '';
    return {s: 'point', v: {'連線': l.name || l.id, '站號或設備 IP': p.address, '設備名稱': p.device || p.title || p.address, '迴路名稱': p.on ? p.title : p.name, '量測項目': wsQ(p.q)?.name, '單位': u || p.unit,
      '點位位址': s.object || s.node || s.oid || s.topic || p.query || p.url, '內容裡的欄位': s.path || s.column, '篩選條件': Object.entries(s.where || {}).map(([k, v]) => `${k}=${v}`).join('、'), '倍率': p.scale === 1 ? '' : p.scale}};
  });
  wiSave('found', {rows, now: {site: {}, lines: [l], devices: [], nodes: []}});
}

// ---------------------------------------------------------------- 入口
const wiButtons = () => `<div class="seg wi-in"><button type="button" class="main" data-a="wg-web">直接在網頁填</button><button type="button" data-a="wi-open">匯入 Excel／CSV</button><button type="button" data-a="wi-template">下載 Excel 範本</button><button type="button" data-a="wi-now">匯出目前點位</button></div>`;
const wiEntry = () => `<section class="card wz"><div class="head"><h2>一次填好很多點位</h2>${wiButtons()}</div><p class="muted">網頁和 Excel 填的內容相同，都有下拉選單。電表、水表、BACnet、MQTT 等可以一起填。以前的電表通訊規劃對照表也可以直接匯入。</p>${wdCount()}<p><button type="button" class="text" data-a="wm-list">${WZ.data.models.length ? `自己加的電表型號（${WZ.data.models.length} 種）` : '選單裡沒有的電表型號，在這裡新增'}</button></p></section>`;
/** 剛匯入：提醒還沒存檔、哪些連線可能要帳號，可以復原 */
function wiAfter() {
  const U = WZ.undo; if (!U) return '';
  const ask = WZ.data.lines.filter((l) => U.lines.includes(l.id) && WI_LOGIN.includes(l.protocol)), ip = WZ.data.lines.filter((l) => !l.host && !['bacnet-ip', 'snmp'].includes(l.protocol) && !(l.protocol === 'database' && l.type === 'sqlite'));
  return `<section class="card wz wi-after"><div class="head"><h2 class="good">✓ ${esc(U.text)}</h2><button type="button" data-a="wi-undo">復原這次匯入</button></div>
  ${ip.length ? `<p class="warn-t">還要補 IP：${ip.map((l) => esc(l.name || l.id)).join('、')}</p>` : ''}${ask.length ? `<p class="warn-t">可能要填帳號密碼：${ask.map((l) => esc(l.name || l.id)).join('、')}。設備沒有設密碼就不用填。</p>` : ''}
  ${(ip.length || ask.length) && WZ.step !== 1 ? '<div><button type="button" data-step="1">到「連線」填寫</button></div>' : ''}
  <p class="muted">還沒有存檔。接著按「測試讀取」核對讀值，再到「檢查並開始」存檔。復原會回到匯入以前，匯入之後改的也會不見。</p></section>`;
}

// ---------------------------------------------------------------- 各步驟
function wiDraw() {
  const I = WZ.imp, st = I.web ? ['填寫', '核對'] : ['選檔案', '對欄位', '核對'], n = I.web ? +!I.grid : I.rows ? 2 : I.map ? 1 : 0;
  $('#view').innerHTML = `<section class="card wz wi"><div class="head"><ol class="wi-steps">${st.map((s, i) => `<li class="${i === n ? 'on' : i < n ? 'good' : 'muted'}" ${i === n ? 'aria-current="step"' : ''}>${i < n ? '✓ ' : ''}${i + 1} ${s}</li>`).join('')}</ol><button type="button" class="text" data-a="wi-close">${I.rows ? '先存著，之後再填' : '離開匯入'}</button></div>
  ${I.rows ? wdState(I) : ''}${I.grid ? wgGrid(I) : `<p id="wz-msg" role="status" class="${WZ.msg?.cls || ''}">${esc(WZ.msg?.text)}</p>${(I.rows ? wiCheck : I.map ? wiMap : wiPick)(I)}`}</section>`;
}
function wiPick() {
  return `${wdList()}<div class="wg-start"><div><h2>直接在網頁填</h2><p class="muted">有下拉選單，也可以從 Excel 複製好幾格貼上。填到一半會自動暫存，換一台電腦也能繼續。</p></div><button type="button" class="main" data-a="wg-web">開始填</button></div>
  <h2>匯入 Excel 或 CSV</h2><label class="wi-drop" id="wi-drop"><input type="file" id="wi-file" accept=".xlsx,.csv,.xls,.numbers" aria-label="要匯入的檔案"><b>把 Excel 或 CSV 拖到這裡</b><span class="muted">或按這裡選檔。最多 5 MB、10,000 列</span></label>
  <div class="tools wi-kinds"><label>Excel 範本<select id="wi-kind">${wzOpt(WI_KINDS, '')}</select></label><button type="button" data-a="wi-kind">下載這份範本</button></div>
  <p class="muted">不確定就用通用範本。只接一種設備，或要分給不同廠商各填各的，再選單一格式的範本，欄位比較少。好幾份可以一份接一份匯入。</p>
  <div class="tools"><button type="button" data-a="wi-csv-meter">CSV 範本：電表</button><button type="button" data-a="wi-csv-point">CSV 範本：其他點位</button></div>
  <p class="muted">CSV 沒有下拉選單，每一格要自己打，建議用 Excel。</p>
  <ul class="muted"><li>自己的電表清單也可以，下一步再對欄位。</li><li>bacnet-scan、opcua-scan、snmp-scan 產生的檔案可以直接匯入。</li><li>匯入後先核對，按「加入」才會放進設定精靈，不會影響正在收集的資料。</li></ul>`;
}
function wiMap(I) {
  const M = I.map, used = M.cols.map((c) => c.field).filter(Boolean), miss = M.must[M.s].filter((f) => !used.includes(f) && !(M.s === 'point' && ['設備名稱', '位址寫法'].includes(f)) && !(f === '連線' && used.includes('IP 位址或網址')));
  return `<h2>這份表格的欄位名稱和範本不同，請對一下</h2><div class="tools" data-map>${M.sheets.length > 1 ? `<label>工作表<select data-wm="sheet">${wzOpt(M.sheets.map((s, i) => [i, s]), M.sheet)}</select></label>` : ''}<label>標題在第幾列<input data-wm="row" type="number" min="1" max="1000" value="${M.row}" style="width:90px"></label>
  <label>這張表是<select data-wm="s">${wzOpt([['meter', '電表（一列一台或一個迴路）'], ['point', '其他點位（一列一個點）'], ['line', '連線（一列一個 IP）']], M.s)}</select></label></div>
  <div class="scroll"><table class="stack wi-map"><thead><tr><th scope="col">你的欄位</th><th scope="col">前 3 列的內容</th><th scope="col">放到</th></tr></thead><tbody>${M.cols.map((c) => `<tr><th scope="row">${esc(c.name || `第 ${c.i + 1} 欄（沒有標題）`)}</th><td class="wrap muted">${c.sample.map((x) => esc(x) || '（空白）').join('<br>')}</td><td><select data-wm="col" data-i="${c.i}" aria-label="${esc(c.name)} 放到哪個欄位">${wzOpt([['', '不匯入'], ...M.fields[M.s].map((f) => [f, f + (M.must[M.s].includes(f) ? '＊' : '')])], c.field)}</select></td></tr>`).join('')}</tbody></table></div>
  ${miss.length ? `<p class="warn-t">還沒有對到：${miss.map(esc).join('、')}。可以先繼續，下一步再一次補上。</p>` : ''}
  <div class="wi-foot"><button type="button" data-a="wi-again">重新選檔</button><span class="muted">共 ${M.count} 列</span><button type="button" class="main" data-a="wi-mapped" ${I.busy ? 'disabled' : ''}>下一步：核對</button></div>`;
}
const wiShown = (I) => I.rows.map((r, i) => i).filter((i) => !I.show || I.res.rows[i].st === I.show);
function wiTitle(r, x) {
  const v = r.v, no = (...a) => a.filter(Boolean).map(esc).join('，');
  switch (r.s) {
    case 'site': return [v['案場名稱'], v['趨勢多久記一筆'] && '每 ' + v['趨勢多久記一筆'] + '記一筆', v['契約容量（kW）'] && `契約容量 ${v['契約容量（kW）']} kW`];
    case 'line': return [v['連線名稱'], v['通訊格式'], no(v['IP 位址或網址'], v['連接埠'] && '連接埠 ' + v['連接埠'], v['資料庫名稱'])];
    case 'board': return [v['名稱'], '沒有電表的配電盤', no(v['上層'] && '接在 ' + v['上層'])];
    case 'meter': return [v['迴路名稱'], v['型號'], no(v['連線'], v['站號'] && '站號 ' + v['站號'], v['第幾迴路'] && `第 ${v['第幾迴路']} 迴路`, v['位置'], v['上層'] && '接在 ' + v['上層'])];
  }
  return [[v['設備名稱'], v['迴路名稱'] !== v['設備名稱'] && v['迴路名稱']].filter(Boolean).join(' '), `${v['量測項目'] || ''}${x.note ? `：${x.note}` : v['單位'] ? `（${v['單位']}）` : ''}`, no(v['連線'], /^\d+$/.test(v['站號或設備 IP']) ? '站號 ' + v['站號或設備 IP'] : v['站號或設備 IP'], v['點位位址'])];
}
/** 一格的輸入：有選單的用選單，原本的內容不在選單裡也留著 */
function wiInput(I, i, f, v, attr) {
  const x = I.res.rows[i], list = f === '單位' ? I.res.opts['單位'][x.q] || [...new Set(Object.values(I.res.opts['單位']).flat())] : I.res.opts[f], free = f === '分類';
  if (!list || free) return `<input ${attr} value="${esc(v)}" ${free ? 'list="wz-cats"' : ''} ${['站號', '第幾迴路', '連接埠'].includes(f) ? 'inputmode="numeric"' : ''} autocomplete="off">`;
  return `<select ${attr}>${wzOpt([['', '請選擇'], ...(v && !list.includes(v) ? [[v, `${v}（不在選單裡）`]] : []), ...list.map((o) => [o, o]), ...(f === '型號' ? [[WM_NEW, '＋ 新增選單裡沒有的型號']] : [])], v)}</select>`;
}
const wiSame = (I, key) => key ? I.res.rows.reduce((n, x) => n + x.issues.some((y) => y.key === key && (y.lvl === 'err' || y.need)), 0) : 1;
function wiIssue(I, i, y, k) {
  const r = I.rows[i], n = wiSame(I, y.key), text = `<p class="${y.lvl === 'err' ? 'bad-t' : y.lvl === 'warn' ? 'warn-t' : 'muted'}">${y.lvl === 'err' ? '× ' : y.lvl === 'warn' ? '！' : ''}${esc(y.msg)}</p>`;
  if (y.lvl === 'info' || y.lvl === 'warn' && !y.need || I.edit === i) return text;
  const menu = I.res.opts[y.f] || y.f === '單位', now = y.guess ?? (y.need || menu ? '' : r.v[y.f] || '');
  return `${text}<div class="wi-fix" data-fix="${k}">${wiInput(I, i, y.f, now, `data-new aria-label="${esc(y.f)}" placeholder="填${esc(y.f)}"`)}<button type="button" data-a="wi-fix">${n > 1 ? `這 ${n} 列都改` : y.need ? '確認' : '改好了'}</button>${y.f === '型號' && r.v['型號'] ? '<button type="button" data-a="wm-for">新增這個型號</button>' : ''}</div>`;
}
const wiDiff = (I, i, x) => `<table class="wi-diff"><tbody>${x.diff.map(([f, a, b]) => `<tr><th scope="row">${esc(f)}</th><td class="muted">${esc(a)}</td><td>→ ${esc(b)}</td></tr>`).join('')}</tbody></table>
  <div class="seg"><button type="button" data-a="wi-keep" aria-pressed="${!x.upd}">維持原樣</button><button type="button" data-a="wi-use" aria-pressed="${!!x.upd}">用新的</button></div>`;
function wiRow(I, i) {
  const r = I.rows[i], x = I.res.rows[i], [icon, name, cls] = WI_ST[x.st], [a, b, c] = wiTitle(r, x);
  return `<tr data-i="${i}"><td class="${cls}"><b>${icon} ${name}</b></td><td class="muted">${I.res.sheets[r.s]}<br>${r.auto ? '從檔案整理的' : `第 ${r.n} 列`}</td><td class="wrap"><b>${esc(a || '（沒有名稱）')}</b><br>${esc(b)}${c ? `<br><span class="muted">${c}</span>` : ''}</td>
  <td class="wrap">${x.issues.map((y, k) => wiIssue(I, i, y, k)).join('')}${x.diff.length ? wiDiff(I, i, x) : x.st === 'have' ? '<span class="muted">和現在的設定相同</span>' : ''}</td><td>${I.edit === i ? '' : '<button type="button" data-a="wi-edit">編輯</button>'}</td></tr>
  ${I.edit === i ? `<tr class="wi-edit" data-i="${i}"><td colspan="5"><div class="tools">${I.res.fields[r.s].map((f) => `<label>${esc(f)}${wiInput(I, i, f, r.v[f], `data-f="${esc(f)}"`)}</label>`).join('')}</div><div class="seg"><button type="button" class="main" data-a="wi-done">改好了</button><button type="button" data-a="wi-cancel">取消</button><button type="button" class="text" data-a="wi-drop-row">不要匯入這一列</button></div></td></tr>` : ''}`;
}
function wiCheck(I) {
  const {count: n, problem} = I.res, list = wiShown(I), cut = list.slice(0, I.limit), go = n.ok + n.warn, upd = I.res.rows.filter((x) => x.st === 'have' && x.diff.length).length;
  const tab = (k, label) => `<button type="button" data-a="wi-show" data-st="${k}" aria-pressed="${I.show === k}">${label}</button>`;
  const head = {'': `全部 ${n.all} 列`, ok: `${n.ok} 列可以加入`, warn: `${n.warn} 列要確認`, err: `${n.err} 列要修正`, have: `${n.have} 列已經有了`}[I.show];
  return `<div class="wi-tabs">${tab('', `共 ${n.all} 列`)}${Object.entries(WI_ST).map(([k, [icon, name, cls]]) => tab(k, `<span class="${cls}">${icon} ${name}</span> <b>${n[k]}</b>`)).join('')}</div>
  <datalist id="wz-cats">${I.res.opts['分類'].map((c) => `<option value="${esc(c)}">`).join('')}</datalist>
  ${I.notes.length ? `<details ${I.notes.length < 4 ? 'open' : ''}><summary>檔案裡的 ${I.notes.length} 件事</summary><ul class="muted">${I.notes.map((t) => `<li>${esc(t)}</li>`).join('')}</ul></details>` : ''}
  <div class="head"><h2>${head}</h2><div class="seg">${I.show === 'have' && upd ? `<button type="button" data-a="wi-use-all">${upd} 列都用新的</button>` : ''}${I.back?.length ? '<button type="button" data-a="wi-back">復原上一步</button>' : ''}${I.web ? '' : '<button type="button" data-a="wg-grid">用表格修改</button>'}${n.err + n.warn ? '<button type="button" data-a="wi-issues">下載問題清單</button>' : ''}</div></div>
  ${I.show === 'warn' && n.warn ? '<p class="muted">不確認也會先照畫面上的內容加入。</p>' : ''}
  ${list.length ? `<div class="scroll"><table class="stack wi-rows"><thead><tr><th scope="col">狀態</th><th scope="col">${I.web ? '在表格' : '在檔案'}的位置</th><th scope="col">內容</th><th scope="col">要做什麼</th><th scope="col"><span class="sr">編輯</span></th></tr></thead><tbody>${cut.map((i) => wiRow(I, i)).join('')}</tbody></table></div>${list.length > cut.length ? `<button type="button" data-a="wi-more">再顯示 ${Math.min(WI_PAGE, list.length - cut.length)} 列（還有 ${list.length - cut.length} 列）</button>` : ''}` : '<p class="empty">沒有這一類</p>'}
  ${problem && go ? `<p class="bad-t">加進去以後設定會讀不懂：${esc(problem)}</p>` : ''}
  <div class="wi-foot">${I.web ? '<button type="button" data-a="wg-grid">上一步，修改</button>' : '<button type="button" data-a="wi-again">重新選檔</button>'}<span class="muted">${[n.err && `有錯的 ${n.err} 列不會加入`, n.have && `已經有的 ${n.have} 列維持原樣`].filter(Boolean).join('。') || '全部都可以加入'}。</span><button type="button" class="main" data-a="wi-add" ${go && !problem && !I.busy ? '' : 'disabled'}>加入 ${go} 列</button></div>`;
}

// ---------------------------------------------------------------- 動作
async function wiFile(f) {
  const I = WZ.imp;
  if (f.size > 5e6) return wzSay('檔案超過 5 MB，請把要匯入的工作表另存成新的檔案');
  wzSay('讀取中…', 'muted');
  try {
    const url = await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => no(new Error('檔案讀不到')); r.readAsDataURL(f); });
    Object.assign(I, {name: f.name, data: url.slice(url.indexOf(',') + 1)});
    await wiRead();
  } catch (e) { if (WZ.imp === I) { const el = $('#wi-file'); if (el) el.value = ''; wzSay(e.message); } }
}
async function wiRead(ask = null) {
  const I = WZ.imp, r = await wzPost('import-read', {name: I.name, data: I.data, ask, now: wiNow()});
  if (WZ.imp !== I) return;
  I.notes = r.notes || [];
  if (r.map) { I.map = r.map; I.ask = null; WZ.msg = null; return wzDraw(); }
  I.back = []; I.edit = null; I.limit = WI_PAGE;
  await wiTest(I, r.rows, true);
}
/** 換成新的內容並重新檢查。檢查失敗就留著原本的，不會只改一半 */
async function wiTest(I, rows, first) {
  const res = await wzPost('import-check', {rows, now: wiNow()});
  if (WZ.imp !== I) return;
  if (!first) I.back = [...I.back.slice(-19), I.rows];
  I.rows = rows; I.res = res; I.edit = null; WZ.msg = null;
  if (!first || !I.did) wdTouch(I);
  res.rows.forEach((x, i) => { if (x.upd) I.rows[i] = {...I.rows[i], upd: true}; });
  if (first) I.show = res.count.err ? 'err' : res.count.warn ? 'warn' : '';
  else if (I.show && !res.count[I.show]) I.show = res.count.err ? 'err' : res.count.warn ? 'warn' : '';
  wzDraw(); if (first) scrollTo(0, 0);
}
async function wiChange(rows, say) {
  const I = WZ.imp; if (I.busy) return;
  I.busy = true; wzSay('檢查中…', 'muted');
  try { await wiTest(I, rows); if (say) wzSay(say, 'good'); } catch (e) { wzSay(e.message); }
  I.busy = false; if (WZ.imp === I) $('[data-a=wi-add]')?.toggleAttribute('disabled', !(I.res.count.ok + I.res.count.warn) || !!I.res.problem);
}
async function wiAdd() {
  const I = WZ.imp; if (I.busy) return;
  I.busy = true; wzSay('加入中…', 'muted');
  try {
    const was = JSON.parse(JSON.stringify({site: WZ.data.site, lines: WZ.data.lines, devices: WZ.data.devices, nodes: WZ.data.nodes})), had = new Map(was.devices.map((d) => [d.id, JSON.stringify(d)]));
    const kept = await wdSave(I), left = I.rows.map((_, i) => i).filter((i) => I.res.rows[i].st === 'err');
    const r = await wzPost('import-apply', {rows: I.rows, now: wiNow()});
    if (WZ.imp !== I) return;
    if (kept && I.rev) WZ.used = [...(WZ.used || []).filter((u) => u.id !== I.did), {id: I.did, rev: I.rev, left}];
    const n = r.added, part = [n.line && `${n.line} 條連線`, n.meter && `${n.meter} 個電表迴路`, n.point && `${n.point} 個點位`, n.board && `${n.board} 個配電盤`, n.site && '案場資料'].filter(Boolean).join('、');
    Object.assign(WZ.data, {site: {...WZ.data.site, ...r.site}, lines: r.lines, devices: r.devices, nodes: r.nodes});
    r.devices.forEach((d) => { if (had.get(d.id) !== JSON.stringify(d)) delete WZ.results[d.id]; });
    WZ.undo = {was, draft: I.did, lines: r.new_lines, text: [part && `已加入 ${part}`, n.upd && `更新 ${n.upd} 列`].filter(Boolean).join('，') + (I.res.count.err ? `。有錯的 ${I.res.count.err} 列沒有加入${kept && I.rev ? '，留在草稿裡' : ''}` : '')};
    WZ.imp = null; await wzStep(2);
  } catch (e) { I.busy = false; wzSay(e.message); }
}
function wiClick(a, b) {
  const I = WZ.imp, i = +b.closest('[data-i]')?.dataset.i;
  if (a === 'wi-open') return wdLeave(() => { WZ.imp = {limit: WI_PAGE, show: '', notes: []}; WZ.msg = null; wzDraw(); scrollTo(0, 0); wdFetch(); });
  if (a === 'wi-template' || a === 'wi-kind') return wiSave('template' + (a === 'wi-kind' ? $('#wi-kind').value : ''));
  if (a === 'wi-csv-meter' || a === 'wi-csv-point') return wiSave(a.slice(3));
  if (a === 'wi-now') return wiSave('now', {now: wiNow()});
  if (a === 'wi-found') return wiFound(WZ.data.lines.find((l) => l.id === b.closest('[data-line]').dataset.line));
  if (a === 'wi-undo') { WZ.used = (WZ.used || []).filter((u) => u.id !== WZ.undo.draft); Object.assign(WZ.data, WZ.undo.was); WZ.undo = null; WZ.up = null; WZ.results = {}; wzDraw(); return wzSay('已復原，回到匯入以前', 'good'); }
  if (a === 'wi-close' || a === 'wi-again') {
    return wdLeave((ok) => { WZ.imp = a === 'wi-close' ? null : {limit: WI_PAGE, show: '', notes: []}; WZ.msg = null; wzDraw(); wdFetch(); if (ok) wzSay('已暫存。要繼續時，按「匯入 Excel／CSV」，在最上面按「繼續填」', 'good'); });
  }
  if (a === 'wi-mapped') { I.busy = true; return wiRead({sheet: I.map.sheet, row: I.map.row, s: I.map.s, cols: Object.fromEntries(I.map.cols.filter((c) => c.field).map((c) => [c.i, c.field]))}).catch((e) => wzSay(e.message)).finally(() => { I.busy = false; if (WZ.imp === I && WZ.msg?.cls !== 'bad-t') wzDraw(); }); }
  if (a === 'wi-show') { I.show = b.dataset.st; I.limit = WI_PAGE; I.edit = null; return wzDraw(); }
  if (a === 'wi-more') { I.limit += WI_PAGE; return wzDraw(); }
  if (a === 'wi-edit') { I.edit = i; wzDraw(); return document.querySelector('.wi-edit [data-f]')?.focus(); }
  if (a === 'wi-cancel') { I.edit = null; return wzDraw(); }
  if (a === 'wi-back') { const rows = I.back.pop(), left = I.back; return wiChange(rows, '已復原上一步').then(() => { I.back = left; wzDraw(); }); }
  if (a === 'wi-issues') return wiSave('issues', {rows: I.rows, now: wiNow()});
  if (a === 'wi-add') return wiAdd();
  if (a === 'wi-done') { const v = {}; document.querySelectorAll('.wi-edit [data-f]').forEach((el) => { if (el.value.trim()) v[el.dataset.f] = el.value.trim(); }); return wiChange(wiRename(I.rows, i, v).map((r, k) => k === i ? wiPut(r, v) : r)); }
  if (a === 'wi-drop-row') return wiChange(I.rows.filter((_, k) => k !== i), '已拿掉 1 列。按「復原上一步」可以拿回來');
  if (a === 'wi-use' || a === 'wi-keep') return wiChange(I.rows.map((r, k) => k === i ? {...r, upd: a === 'wi-use'} : r));
  if (a === 'wi-use-all') return wiChange(I.rows.map((r, k) => I.res.rows[k].st === 'have' && I.res.rows[k].diff.length ? {...r, upd: true} : r));
  if (a === 'wi-fix') {
    const y = I.res.rows[i].issues[+b.closest('[data-fix]').dataset.fix], v = b.closest('[data-fix]').querySelector('[data-new]').value.trim();
    if (!v) return wzSay(`請先${I.res.opts[y.f] || y.f === '單位' ? '選' : '填'}「${y.f}」`);
    const all = I.rows.map((r, k) => (y.key ? I.res.rows[k].issues.some((z) => z.key === y.key && (z.lvl === 'err' || z.need)) : k === i) ? wiPut(r, {...r.v, [y.f]: v}) : r);
    return wiChange(all, wiSame(I, y.key) > 1 ? `${wiSame(I, y.key)} 列都改了` : '');
  }
}
/** 改連線名稱時，用到它的電表和點位一起改 */
function wiRename(rows, i, v) {
  const was = rows[i].v['連線名稱'], now = v['連線名稱'];
  return rows[i].s === 'line' && was && now && was !== now ? rows.map((r) => r.v['連線'] === was ? {...r, v: {...r.v, '連線': now}} : r) : rows;
}
/** 舊對照表的代號只有站號、連線沒改時才沿用 */
const wiPut = (r, v) => ({...r, v, ...(r.keep && r.v['站號'] === v['站號'] && r.v['連線'] === v['連線'] && r.v['第幾迴路'] === v['第幾迴路'] ? {} : {keep: undefined})});
function wiEdit(el) {
  const I = WZ.imp, M = I.map, k = el.dataset.wm;
  if (I.grid || el.id === 'wd-name') return wgEdit(el);
  if (!k) return;
  if (k === 'col') { const c = M.cols.find((x) => x.i === +el.dataset.i), v = el.value; if (v) M.cols.forEach((x) => { if (x.field === v) x.field = ''; }); c.field = v; return wzDraw(); }
  wiRead({sheet: k === 'sheet' ? +el.value : M.sheet, ...(k === 'sheet' ? {} : {row: k === 'row' ? Math.max(1, +el.value || 1) : M.row}), s: k === 's' ? el.value : M.s}).catch((e) => wzSay(e.message));
}
function wiListen(v) {
  const drop = (e) => e.target.closest?.('#wi-drop');
  v.ondragover = (e) => { if (!WZ.imp || WZ.imp.rows || WZ.imp.map) return; e.preventDefault(); drop(e)?.classList.add('over'); };
  v.ondragleave = (e) => drop(e)?.classList.remove('over');
  v.ondrop = (e) => { if (!WZ.imp || WZ.imp.rows || WZ.imp.map) return; e.preventDefault(); drop(e)?.classList.remove('over'); if (e.dataTransfer.files[0]) wiFile(e.dataTransfer.files[0]); };
}
addEventListener('beforeunload', (e) => { if (wiDirty()) e.preventDefault(); });
