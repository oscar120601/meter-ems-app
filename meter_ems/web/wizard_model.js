'use strict';
// 設定精靈：新增電表型號（wm）。貼上手冊的點位表 → 核對每一點 → 看著面板試讀 → 存成型號。看懂表格、檢查、讀取都由主機做
const WM_NEW = '+new';
const WM_OTHER = '+ip';
const wmBlank = (name = '') => ({name, style: 0, fn: 3, order: 'ABCD', shift: 0, gap: 0, checked: '', pts: []});
/** 型號選單：最後一項是新增 */
const wmOpt = (v, own = []) => wzOpt([...WZ.data.templates.map((x) => [x.id, x.name]), ...own, [WM_NEW, '＋ 新增選單裡沒有的型號']], v);
const wmDirty = () => !!(WZ.mod && WZ.mod.dirty);
const wmAt = (M) => M.shown ||= M.m.pts.map((p, i) => i).filter((i) => M.show === 'off' ? !M.m.pts[i].q : !!M.m.pts[i].q || M.m.pts[i].mine);
const wmCount = (M) => { const on = M.m.pts.filter((p) => p.q).length; return {on, off: M.m.pts.length - on}; };
const wmQ = (p) => wsQ(p.q)?.name || '';

// ---------------------------------------------------------------- 進出
/** back：存好以後要回到哪裡。{to: list}、{to: dev, id}、{to: bulk, line}、{to: grid, i}、{to: check, was} */
function wmEditNew(back, name = '') {
  WZ.mod = {m: wmBlank(name), id: '', rev: '', back, show: 'on', limit: WI_PAGE, unit: '', line: ''};
  const r = back.to === 'grid' && WZ.imp?.rows[back.i] || back.to === 'check' && WZ.imp?.rows.find((x) => x.s === 'meter' && x.v['型號'] === back.was), d = back.to === 'dev' && WZ.data.devices.find((x) => x.id === back.id);
  if (r) { WZ.mod.line = r.v['連線'] || ''; WZ.mod.unit = r.v['站號'] || ''; }
  if (d) { WZ.mod.line = wmLineName(wsLineOf(d)); WZ.mod.unit = d.unit ?? ''; }
  WZ.msg = null; wmDraw(); scrollTo(0, 0); $(name ? '#wm-text' : '#wm-name')?.focus();
}
/** 從型號選單選了「新增」：記住是哪一個選單 */
function wmFrom(el) {
  const dev = el.closest('.wz-m')?.dataset.dev, fix = el.closest('[data-fix]'), I = WZ.imp;
  if (el.dataset.g) return wmEditNew({to: 'grid', i: +el.dataset.i});
  if (I && el.closest('[data-i]')) { const was = I.rows[+el.closest('[data-i]').dataset.i].v['型號'] || ''; return wmEditNew({to: 'check', was, i: +el.closest('[data-i]').dataset.i}, fix ? was : ''); }
  if (dev) return wmEditNew({to: 'dev', id: dev});
  return wmEditNew({to: 'bulk', line: WZ.bulk});
}
function wmLeave() {
  const M = WZ.mod;
  if (M.dirty && !M.sure) { M.sure = true; return wzSay('剛填的還沒存成型號，離開就會不見。確定要放棄的話，再按一次', 'warn-t'); }
  const back = M.back; WZ.mod = null; WZ.msg = null;
  if (back?.to === 'list') return wmList();
  wzDraw(); wmReturn(back);
}
/** 回到原本填的地方 */
function wmReturn(back) {
  if (back?.to === 'grid') wgFocus(back.i, '型號');
  else if (back?.to === 'dev') [...document.querySelectorAll('.wz-m')].find((x) => x.dataset.dev === back.id)?.scrollIntoView({block: 'center'});
}
function wmTake(r) {
  WZ.data.templates = r.templates; WZ.data.models = r.models;
  if (WZ.imp?.res) WZ.imp.res.opts['型號'] = r.templates.map((t) => t.name);
}
/** 存好了：把剛才那個選單改成新的型號 */
async function wmDone(r) {
  const M = WZ.mod, back = M.back, I = WZ.imp, used = r.used.length ? `。正在使用的 ${r.used.length} 台，重新啟動後才會照新的內容讀` : '', text = `✓「${r.name}」存好了，型號選單裡有它了${used}`;
  wmTake(r); WZ.mod = null;
  if (back.to === 'list') { wmList(); return wzSay(text, 'good'); }
  if (back.to === 'dev') { const d = WZ.data.devices.find((x) => x.id === back.id); if (d) wzModel(d, r.id); }
  if (back.to === 'bulk') WZ.bulkModel = r.id;
  wzDraw();
  if (back.to === 'grid' && I) { wgSnap(I); wgSet(I, back.i, '型號', r.name); wgAfter(I, [back.i, '型號']); }
  if (back.to === 'check' && I) { await wiChange(I.rows.map((x, i) => x.s === 'meter' && (back.was ? x.v['型號'] === back.was : i === back.i) ? wiPut(x, {...x.v, '型號': r.name}) : x)); }
  wmReturn(back); wzSay(text, 'good');
}

// ---------------------------------------------------------------- 自己加的型號
function wmList() { WZ.mod = {list: true, back: null}; wmDraw(); scrollTo(0, 0); }
function wmListView(M) {
  const l = WZ.data.models, mine = new Set(l.map((x) => x.id)), other = WZ.data.templates.filter((t) => !mine.has(t.id));
  const day = (t) => t.slice(5).split('-').map(Number).join('/');
  return `<div class="head"><h2>電表型號</h2><button type="button" class="text" data-a="wm-close">回到設定精靈</button></div>
  <p class="muted">手冊上有點位表、選單裡沒有的電表，在這裡加一次，之後就能一直選。</p>
  <p id="wz-msg" role="status" class="${WZ.msg?.cls || ''}">${esc(WZ.msg?.text)}</p>
  ${M.same ? `<div class="wm-ask" role="alert"><p><b>已經有「${esc(M.same.same)}」這個型號了</b>${M.same.used.length ? `，有 ${M.same.used.length} 台設備在用：${M.same.used.slice(0, 5).map(esc).join('、')}${M.same.used.length > 5 ? ' 等' : ''}` : ''}。要換成檔案裡的內容嗎？</p><div class="seg"><button type="button" class="main" data-a="wm-over">換成檔案裡的</button><button type="button" data-a="wm-skip">不要換</button></div></div>` : ''}
  <div class="seg"><button type="button" class="main" data-a="wm-new">＋ 新增型號</button><label class="wm-file"><input type="file" id="wm-file" accept=".yaml,.yml"><span>匯入型號檔</span></label></div>
  <h3>自己加的</h3>${l.length ? `<ul class="wd-list">${l.map((x) => `<li data-model="${esc(x.id)}"><span><b>${esc(x.name)}</b><br><span class="muted">${x.channels ? `${x.channels} 個迴路，每個迴路 ${x.n} 個點` : `${x.n} 個點`}。${x.used.length ? `${x.used.length} 台在用：${x.used.slice(0, 5).map(esc).join('、')}${x.used.length > 5 ? ' 等' : ''}` : '還沒有設備使用'}</span>${x.mine ? `<br><span class="${x.checked ? 'good' : 'warn-t'}">${x.checked ? `✓ ${day(x.checked)} 和面板核對過` : '！還沒和面板核對'}</span>` : ''}</span>
  ${x.easy ? '<button type="button" data-a="wm-open">修改</button>' : ''}<button type="button" data-a="wm-save-file">匯出</button><button type="button" class="text" data-a="wm-drop">刪除</button></li>`).join('')}</ul>` : '<p class="empty">還沒有</p>'}
  ${other.length ? `<h3>內建的</h3><p class="muted">${other.map((t) => esc(t.name)).join('、')}。內建的不能改。</p>` : ''}`;
}

// ---------------------------------------------------------------- 新增和修改
function wmDraw() {
  const M = WZ.mod;
  $('#view').innerHTML = `<section class="card wz wi wm">${M.list ? wmListView(M) : wmEditView(M)}</section>`;
}
function wmEditView(M) {
  const m = M.m, L = WZ.data.model, n = wmCount(M), at = wmAt(M), fn = m.pts.some((p) => p.fn), empty = !m.pts.length;
  const tab = (k, label, c) => `<button type="button" data-a="wm-show" data-k="${k}" aria-pressed="${M.show === k}">${label} <b data-wn="${k}">${c}</b></button>`;
  return `<div class="head"><h2>${M.id ? '修改電表型號' : '新增一種電表型號'}</h2><button type="button" class="text" data-a="wm-close">取消</button></div>
  ${empty ? '<p class="muted">手冊上有點位表、選單裡沒有的型號，在這裡加一次，之後就能一直選。</p>' : ''}
  <div class="tools"><label>型號名稱<input id="wm-name" data-w="name" value="${esc(m.name)}" maxlength="60" placeholder="例如：施耐德 PM5560" autocomplete="off" style="width:240px"></label>
  <label>手冊的位址怎麼寫<select data-w="style" style="width:220px">${wzOpt(L.styles.map((s, i) => [i, s]), m.style)}</select></label><label>功能碼<select data-w="fn" style="width:170px">${wzOpt(L.funcs, m.fn)}</select></label></div>
  <p class="muted">位址從 0 還是從 1 開始數，看不出來就先不管，試讀時會把前後差 1 的也讀出來。${m.shift ? `<b>現在每個位址都${m.shift > 0 ? '加' : '減'} 1 再讀。</b>` : ''}</p>
  ${empty || M.more ? `<div class="wm-paste"><label for="wm-text"><b>從 Excel 或手冊複製點位表，貼在這裡</b></label><p class="muted">至少要有名稱和位址兩欄，有資料型別、單位、倍率更好。連標題列一起複製，比較不會認錯。</p>
  <textarea id="wm-text" rows="${empty ? 9 : 5}" spellcheck="false" placeholder="名稱	位址	資料型別	單位&#10;Voltage L-L Avg	3026	FLOAT32	V">${esc(M.text)}</textarea>
  <div class="seg"><button type="button" class="main" data-a="wm-paste" ${M.busy ? 'disabled' : ''}>讀取這份點位表</button>${empty ? '<button type="button" data-a="wm-add">不貼，自己一個一個加</button>' : '<button type="button" data-a="wm-more">不貼了</button>'}</div></div>` : ''}
  ${empty ? '' : `${(M.notes || []).length ? `<ul class="warn-t">${M.notes.map((t) => `<li>${esc(t)}</li>`).join('')}</ul>` : ''}
  <div class="head"><div class="wi-tabs" role="group" aria-label="要看哪些點">${tab('on', '要收集', n.on)}${tab('off', '不收集', n.off)}</div><div class="seg"><button type="button" data-a="wm-add">加一個點</button>${M.more ? '' : '<button type="button" data-a="wm-more">再貼一段</button>'}</div></div>
  ${M.show === 'off' ? '<p class="muted">沒有對到量測項目的，不會收集。要收集的，請選一個量測項目。</p>' : ''}
  ${at.length ? `<div class="scroll wg-box"><table class="stack wg"><thead><tr><th scope="col">手冊上的名稱</th><th scope="col">量測項目</th><th scope="col">位址</th><th scope="col">單位</th><th scope="col">資料型別</th><th scope="col">倍率</th>${fn ? '<th scope="col">功能碼</th>' : ''}<th scope="col"><span class="sr">移除</span></th></tr></thead><tbody>${at.slice(0, M.limit).map((i) => wmRow(M, i, fn)).join('')}</tbody></table></div>` : `<p class="empty">${M.show === 'off' ? '沒有不收集的點' : '還沒有要收集的點。到「不收集」那邊選量測項目，或加一個點'}</p>`}
  ${at.length > M.limit ? `<div><button type="button" data-a="wm-page">再顯示 ${Math.min(WI_PAGE, at.length - M.limit)} 列（還有 ${at.length - M.limit} 列）</button></div>` : ''}
  <div id="wm-try">${wmTry(M)}</div>`}
  <div class="wi-foot"><p id="wz-msg" role="status" class="${WZ.msg?.cls || ''}">${esc(WZ.msg?.text)}</p>${empty ? '' : `<span id="wm-state" class="muted">${wmState(M)}</span><button type="button" class="main" data-a="wm-save" ${M.busy ? 'disabled' : ''}>存成型號</button>`}</div>`;
}
const wmState = (M) => { const n = wmCount(M).on, e = M.chk?.err || 0; return e ? `<span class="bad-t">× ${e} 個點還沒完成</span>` : !n ? '還沒有要收集的點' : M.m.checked ? '<span class="good">✓ 和面板核對過了</span>' : '還沒和面板核對。可以先存，之後再回來核對'; };
function wmRow(M, i, fn) {
  const p = M.m.pts[i], L = WZ.data.model, units = wsUnits(p.q), bad = (f) => M.chk?.rows[i]?.bad.some((b) => b[0] === f) ? 'aria-invalid="true"' : '';
  const at = (f, w) => `data-p="${f}" data-i="${i}" aria-describedby="wm-m-${i}" ${bad(f)} style="width:${w}px"`, g = {};
  WZ.data.quantities.forEach((q) => (g[q.group] ||= []).push(q));
  const bit = (p.fn || M.m.fn) < 3;
  return `<tr data-i="${i}"><td data-l="手冊上的名稱"><input ${at('n', 190)} value="${esc(p.n)}" aria-label="手冊上的名稱" maxlength="120" autocomplete="off"></td>
  <td data-l="量測項目"><select ${at('q', 170)} aria-label="量測項目"><option value="">不收集</option>${Object.entries(g).map(([name, l]) => `<optgroup label="${esc(name)}">${wzOpt(l.map((q) => [q.id, q.name]), p.q)}</optgroup>`).join('')}</select></td>
  <td data-l="位址"><input ${at('a', 90)} value="${esc(p.a)}" aria-label="位址" autocomplete="off"></td>
  <td data-l="單位">${units.length ? `<select ${at('u', 110)} aria-label="單位">${wzOpt([...(units.some((u) => u.id === p.u) ? [] : [['', '請選擇']]), ...units.map((u) => [u.id, u.name])], p.u)}</select>` : `<span class="muted">${p.q ? esc(wsQ(p.q)?.unit || '沒有單位') : '—'}</span>`}</td>
  <td data-l="資料型別">${bit ? '<span class="muted">開關（0 或 1）</span>' : `<select ${at('t', 200)} aria-label="資料型別">${wzOpt([...(p.t ? [] : [['', '請選擇']]), ...L.types], p.t)}</select>`}</td>
  <td data-l="倍率"><input ${at('s', 76)} value="${esc(p.s)}" aria-label="倍率" placeholder="1" inputmode="decimal" autocomplete="off"></td>
  ${fn ? `<td data-l="功能碼"><select ${at('fn', 90)} aria-label="功能碼">${wzOpt([[0, `${M.m.fn}`], ...[1, 2, 3, 4].filter((x) => x !== M.m.fn).map((x) => [x, x])], p.fn || 0)}</select></td>` : ''}
  <td class="wg-act"><div><button type="button" class="text" data-a="wm-del" aria-label="移除 ${esc(p.n || wmQ(p) || '這個點')}">移除</button></div></td></tr>
  <tr class="wg-ms"><td colspan="${fn ? 8 : 7}" id="wm-m-${i}" data-wm="${i}">${wmMsg(M, i)}</td></tr>`;
}
function wmMsg(M, i) {
  const p = M.m.pts[i], bad = M.chk?.rows[i]?.bad || [];
  return [...bad.map((b) => `<span class="bad-t">× ${esc(b[1])}</span>`), p.w ? `<span class="warn-t">！${esc(p.w)}</span>` : '', p.o ? `<span class="muted">這一點的順序是 ${p.o}</span>` : '', p.d != null ? `<span class="muted">這一點的位址${p.d ? (p.d > 0 ? '加' : '減') + ' 1 再讀' : '照手冊讀'}</span>` : ''].filter(Boolean).join(' ');
}

// ---------------------------------------------------------------- 試讀
const wmLineName = (l) => l ? l.name || l.id : '';
/** 可以拿來試讀的連線：精靈裡的，加上正在匯入的 */
function wmLines() {
  const out = WZ.data.lines.filter((l) => !wsIs(l)).map((l) => ({name: wmLineName(l), line: l})), kinds = WZ.data.intake.kinds;
  (WZ.imp?.rows || []).forEach((r) => { const n = r.v['連線名稱']; if (r.s === 'line' && n && kinds[r.v['通訊格式']]?.id === 'modbus-tcp' && !out.some((x) => x.name === n)) out.push({name: n, line: {id: 'new', protocol: 'modbus-tcp', name: n, host: r.v['IP 位址或網址'], port: +r.v['連接埠'] || 502}}); });
  return out;
}
const wmNum = (v) => v == null ? '不是數字' : v && (Math.abs(v) >= 1e9 || Math.abs(v) < 1e-3) ? v.toExponential(2) : (+v.toFixed(3)).toLocaleString('en-US', {maximumFractionDigits: 3});
/** 設備上的單位和本軟體存的不同時，兩個都寫 */
const wmVal = (p, x) => { const u = wsUnit(p.q, p.u), q = wsQ(p.q); return `<b class="wm-big">${wmNum(x[0])}</b> ${esc(u.name || q.unit)}${x[0] != null && x[1] && (u.k !== 1 || u.add) ? ` <span class="muted">＝ ${wmNum(x[0] * u.k + u.add)} ${esc(q.unit)}</span>` : ''}`; };
function wmTry(M) {
  const m = M.m, lines = wmLines(), R = M.res, on = m.pts.map((p, i) => i).filter((i) => m.pts[i].q);
  if (!on.length) return '';
  if (M.line !== WM_OTHER && !lines.some((l) => l.name === M.line)) M.line = lines[0]?.name || WM_OTHER;
  const ask = `<div class="tools"><label>哪一條連線<select data-t="line">${wzOpt([...lines.map((l) => [l.name, l.name]), [WM_OTHER, '直接填 IP']], M.line)}</select></label>${M.line === WM_OTHER ? `<label>IP 位址<input data-t="host" value="${esc(M.host)}" placeholder="192.168.1.10" autocomplete="off"></label><label>連接埠<input data-t="port" type="number" min="1" max="65535" value="${esc(M.port ?? 502)}" style="width:104px"></label>` : ''}
  <label>站號<input data-t="unit" type="number" min="1" max="247" value="${esc(M.unit)}" style="width:80px"></label><button type="button" class="${R ? '' : 'main'}" data-a="wm-read" ${M.busy ? 'disabled' : ''}>${R ? '再讀一次' : '試讀'}</button></div>`;
  const head = '<h3>看著電表面板，選一樣的數字</h3><p class="muted">只會讀，不會寫入設備。這條線路正在收集時，會排在後面讀，不會互搶。</p>';
  const body = wmRes(M, on);
  return `<div class="wm-try">${head}${ask}<div id="wm-res" style="display:contents" ${body ? '' : 'hidden'}>${body}</div></div>`;
}
function wmRes(M, on) {
  const m = M.m, R = M.res;
  if (!R) return '';
  if (!R.ok) return `<p class="bad-t">× ${esc(R.error)}</p>`;
  const p = m.pts[R.at], cell = (k, o, x) => { const d = +k, now = m.checked && !d && (Object.keys(R.near[k]).length < 2 || o === (p.o || m.order)); return `<button type="button" data-a="wm-pick" data-d="${d}" data-o="${o}" aria-pressed="${!!now}"><span class="${x[1] ? '' : 'muted'}">${wmVal(p, x)}</span><span class="muted">${Object.keys(R.near[k]).length > 1 ? `順序 ${o}` : ''}${d ? `${Object.keys(R.near[k]).length > 1 ? '，' : ''}位址${d > 0 ? '加' : '減'} 1` : Object.keys(R.near[k]).length > 1 ? '' : '位址照上面寫的'}${x[1] ? '' : '，數字不合理'}</span><span class="wm-yes">${now ? '✓ 選了這個' : '這個才對'}</span></button>`; };
  const cells = (ks) => ks.filter((k) => R.near[k]).map((k) => Object.entries(R.near[k]).map(([o, x]) => cell(k, o, x)).join('')).join('');
  const main = Object.values(R.near['0'] || {}).some((x) => x[1]), side = cells(['-1', '1']);
  return `${R.error ? `<p class="warn-t">！${esc(R.error)}。下面只有讀到的部分。</p>` : ''}
  <div class="tools"><label>拿哪一個數字來核對<select data-t="at">${wzOpt(on.map((i) => [i, wmQ(m.pts[i])]), R.at)}</select></label></div>
  <p>${M.own ? '<b>只改這一點：</b>' : ''}面板上的「${esc(wmQ(p))}」現在是多少？選一樣的那一個。每家電表的數字排法不同，這裡把可能的都列出來。</p>
  ${R.near['0'] ? `<div class="wm-pick">${cells(['0'])}</div>` : '<p class="warn-t">！設備說沒有這個位址。看看下面差 1 的，或核對手冊的位址。</p>'}
  ${side ? `<details ${main ? '' : 'open'}><summary>都不一樣？看前後差 1 的位址</summary><div class="wm-pick">${side}</div></details>` : ''}
  ${!main && !side ? '<p class="warn-t">！都不合理的話，請核對資料型別、倍率和功能碼。</p>' : ''}
  ${m.checked ? `<h3>其他的點也看一下</h3>${wmOthers(M)}` : ''}`;
}
function wmOthers(M) {
  const m = M.m, R = M.res;
  return `<ul class="wm-vals">${R.pts.map((x) => { const p = m.pts[x.i], v = x.v && (x.v[p.o || m.order] || x.v.ABCD), ok = v && v[1];
    return `<li><span class="${ok ? 'good' : 'warn-t'}" aria-hidden="true">${ok ? '✓' : '！'}</span><span>${esc(wmQ(p))}<br>${v ? wmVal(p, v) : `<span class="muted">${esc(x.why || '沒有讀到')}</span>`}${v && !v[1] ? '<br><span class="warn-t">不合理</span>' : ''}</span><button type="button" class="text" data-a="wm-one" data-i="${x.i}" aria-label="${esc(wmQ(p))} 不對，單獨選">不對，單獨選</button></li>`; }).join('')}</ul>`;
}
const wmConnKey = (M) => {
  const live = (k, v) => { const x = document.querySelector(`#wm-try [data-t=${k}]`); return x ? x.value.trim() : String(v ?? '').trim(); };
  return JSON.stringify([M.line, live('host', M.host), +(live('port', M.port ?? 502) || 502), live('unit', M.unit)]);
};
const wmPtsKey = (M) => JSON.stringify([M.m.style, M.m.fn, M.m.order, M.m.shift, M.m.pts.map(({q, a, u, t, s, fn, o, d}) => [q, a, u, t, s, fn, o, d])]);
async function wmRead(at = null, own = false) {
  const M = WZ.mod; if (M.busy) return;
  const l = M.line === WM_OTHER ? {id: 'new', protocol: 'modbus-tcp', host: (M.host || '').trim(), port: +M.port || 502} : wmLines().find((x) => x.name === M.line)?.line;
  if (!l?.host) return wzSay(M.line === WM_OTHER ? '請先填 IP 位址' : `「${M.line}」還沒有填 IP，請先到「連線」填，或選「直接填 IP」`);
  if (!(+M.unit >= 1 && +M.unit <= 247)) { wzSay('請先填站號，1 到 247'); return $('[data-t=unit]')?.focus(); }
  const conn = wmConnKey(M), pts = wmPtsKey(M), hadBtn = document.activeElement?.dataset?.a === 'wm-read';
  M.busy = true; wzSay('讀取中…', 'muted'); wmBusy(M);
  const changed = () => wmConnKey(M) !== conn ? '連線或站號改了，請再按一次試讀' : wmPtsKey(M) !== pts ? '點位表改了，請再按一次試讀' : '';
  try {
    const r = await wzPost('model-read', {line: l, unit: +M.unit, model: M.m, at});
    if (WZ.mod !== M) return;
    const stale = changed();
    if (stale) { M.res = null; wzSay(stale, 'warn-t'); }
    else { M.res = r; M.own = own; wzSay(''); if (r.ok) M.m.gap = r.gap; }
  } catch (e) {
    if (WZ.mod !== M) return;
    const stale = changed(); M.res = null;
    wzSay(stale || e.message, stale ? 'warn-t' : 'bad-t');
  }
  M.busy = false; wmPatch(M);
  if (hadBtn && (!document.activeElement || document.activeElement === document.body)) document.querySelector('#wm-try [data-a=wm-read]')?.focus();
}
/** 忙的時候按鈕不能按 */
const wmBusy = (M) => document.querySelectorAll('[data-a=wm-read],[data-a=wm-save],[data-a=wm-paste],[data-a=wm-pick],[data-a=wm-one]').forEach((b) => { b.disabled = !!M.busy; });
/** 選了一個：平常是整個型號都照這樣讀；「單獨選」的只改那一點 */
async function wmPick(d, o) {
  const M = WZ.mod, m = M.m, p = m.pts[M.res.at], many = Object.keys(M.res.near[d]).length > 1, to = (p.d ?? m.shift) + d;
  if (Math.abs(to) > 1) return wzSay('和手冊差了 2 以上，請回去核對位址');
  if (M.own) { p.d = to === m.shift ? null : to; if (many) p.o = o === m.order ? '' : o; }
  else { m.shift = to; p.d = null; if (many) { m.order = o; p.o = ''; } }
  m.checked = wmToday(); M.dirty = true; M.sure = false; WZ.msg = null;
  if (!d) { wzSay(''); return wmPatch(M); }
  await wmCheck(M); if (WZ.mod !== M) return;               // 位址變了，其他的點也要重新讀
  wmDraw(); return wmRead(M.res.at, M.own);
}
const wmToday = () => { const d = local(Date.now() / 1000); return `${d.getUTCFullYear()}-${p2(d.getUTCMonth() + 1)}-${p2(d.getUTCDate())}`; };

// ---------------------------------------------------------------- 動作
/** 只更新檢查結果和試讀，不動表格；不換掉「試讀」按鈕和輸入欄，按第一下就會有反應 */
function wmPatch(M) {
  if (WZ.mod !== M) return;
  const t = $('#wm-try'), s = $('#wm-state'), on = M.m.pts.map((p, i) => i).filter((i) => M.m.pts[i].q);
  if (t) {
    const res = t.querySelector?.('#wm-res'), same = on.length && res && !!t.querySelector('[data-t=host]') === (M.line === WM_OTHER);
    const box = same ? res : t, el = document.activeElement, k = box.contains?.(el) ? el.dataset.t || el.dataset.a : '', x = k && [el.dataset.d, el.dataset.o, el.dataset.i];
    if (same) {
      const body = wmRes(M, on); res.innerHTML = body; res.hidden = !body;
      const rb = t.querySelector('[data-a=wm-read]');
      if (rb) { rb.className = M.res ? '' : 'main'; rb.textContent = M.res ? '再讀一次' : '試讀'; }
    } else t.innerHTML = wmTry(M);
    if (k) [...box.querySelectorAll('[data-t],[data-a]')].find((b) => (b.dataset.t || b.dataset.a) === k && (k !== 'wm-pick' && k !== 'wm-one' || [b.dataset.d, b.dataset.o, b.dataset.i].join() === x.join()))?.focus();
  }
  if (s) s.innerHTML = wmState(M);
  const n = wmCount(M); document.querySelectorAll('[data-wn]').forEach((b) => { b.textContent = n[b.dataset.wn]; });
  wmShowMsg(M); wmBusy(M);
}
function wmShowMsg(M) {
  document.querySelectorAll('[data-wm]').forEach((el) => { const h = wmMsg(M, +el.dataset.wm); if (el.innerHTML !== h) el.innerHTML = h; });
  document.querySelectorAll('[data-p]').forEach((el) => { M.chk?.rows[+el.dataset.i]?.bad.some((b) => b[0] === el.dataset.p) ? el.setAttribute('aria-invalid', 'true') : el.removeAttribute('aria-invalid'); });
}
async function wmCheck(M) {
  clearTimeout(M.timer); const seq = M.seq = (M.seq || 0) + 1;
  try { const r = await wzPost('model-check', {model: M.m}); if (WZ.mod !== M || M.seq !== seq) return; M.chk = r; } catch (e) { if (WZ.mod === M && M.seq === seq) wzSay(e.message); return false; }
  wmPatch(M);
}
/** 會影響讀值的東西改了：之前的試讀和核對就不算了 */
function wmTouch(M, read = true) { M.dirty = true; M.sure = false; if (read) { M.m.checked = ''; M.res = null; M.own = false; } clearTimeout(M.timer); M.timer = setTimeout(() => wmCheck(M), 300); }
function wmEdit(el) {
  const M = WZ.mod, v = el.value.trim(), {w, p, t} = el.dataset;
  if (el.id === 'wm-file') { const f = el.files[0]; el.value = ''; return f && wmFile(f); }
  if (el.id === 'wm-text') { M.text = el.value; if (v) M.dirty = true; return; }
  if (w) { if (w === 'name') { M.m.name = v; return wmTouch(M, false); } M.m[w] = +v; wmTouch(M); wmDraw(); return $(`[data-w=${w}]`)?.focus(); }
  if (t) {
    if (t === 'at') return wmRead(+v, false);
    M[t] = v; M.res = null; wmPatch(M);
    return;
  }
  if (!p) return;
  const x = M.m.pts[+el.dataset.i];
  if (p === 'fn') x.fn = +v; else x[p] = v;
  if (p !== 'n') x.w = '';
  if (p === 'q') { const l = wsUnits(v); if (!l.some((u) => u.id === x.u)) x.u = l.length === 1 ? l[0].id : ''; if (!l.length) x.u = ''; }
  if (p === 'a' || p === 't') { x.o = ''; x.d = null; }
  wmTouch(M, p !== 'n');
  if (p === 'q' || p === 'fn') { wmDraw(); document.querySelector(`[data-p=${p}][data-i="${el.dataset.i}"]`)?.focus(); }
}
async function wmFile(f) {
  if (f.size > 3e5) return wzSay('檔案太大，不像是型號檔');
  const M = WZ.mod;
  try { M.file = await f.text(); await wmSend(false); } catch (e) { wzSay(e.message); }
}
async function wmSend(over) {
  const M = WZ.mod, r = await wzPost('model-take', {text: M.file, over});
  if (WZ.mod !== M) return;
  M.same = r.same ? r : null;
  if (r.same) { WZ.msg = null; return wmDraw(); }
  wmTake(r); WZ.msg = {text: `✓ 已匯入「${r.name}」${r.used.length ? `。正在使用的 ${r.used.length} 台，重新啟動後才會照新的內容讀` : ''}`, cls: 'good'}; wmDraw();
}
async function wmClick(a, b) {
  const M = WZ.mod, id = b.closest('[data-model]')?.dataset.model, x = id && WZ.data.models.find((y) => y.id === id);
  if (a === 'wm-list') { WZ.msg = null; return wmList(); }
  if (a === 'wm-for') { const i = +b.closest('[data-i]').dataset.i, was = WZ.imp.rows[i].v['型號']; return wmEditNew({to: 'check', was, i}, was); }
  if (a === 'wm-close') { if (M.list) { WZ.mod = null; WZ.msg = null; return wzDraw(); } return wmLeave(); }
  if (a === 'wm-new') return wmEditNew({to: 'list'});
  if (a === 'wm-skip') { M.same = null; return wmDraw(); }
  if (a === 'wm-over') return wmSend(true).catch((e) => wzSay(e.message));
  if (a === 'wm-open') { try { const r = await wzPost('model-open', {id}); WZ.mod = {...r, back: {to: 'list'}, show: 'on', limit: WI_PAGE, unit: '', line: ''}; WZ.msg = null; wmDraw(); scrollTo(0, 0); } catch (e) { wzSay(e.message); } return; }
  if (a === 'wm-save-file') { try { const r = await wzPost('model-file', {id}), l = document.createElement('a'); l.href = URL.createObjectURL(new Blob([r.text], {type: 'text/yaml'})); l.download = r.name; l.click(); setTimeout(() => URL.revokeObjectURL(l.href), 60000); wzSay(`已下載 ${r.name}`, 'good'); } catch (e) { wzSay(e.message); } return; }
  if (a === 'wm-drop') {
    const mine = WZ.data.devices.filter((d) => d.template === id).map((d) => d.name || d.id), all = [...new Set([...x.used, ...mine])];
    if (all.length) return wzSay(`有 ${all.length} 台設備正在用「${x.name}」：${all.slice(0, 10).join('、')}${all.length > 10 ? ' 等' : ''}。刪掉就讀不到它們了，請先把這些設備換成別的型號，或刪除設備，存檔後再來刪`);
    if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = '確定刪除？'; return; }
    try { const r = await wzPost('model-drop', {id, rev: x.rev}); wmTake(r); wmDraw(); wzSay(`已刪除「${r.name}」。到「設定紀錄」可以還原`, 'good'); } catch (e) { wmDraw(); wzSay(e.message); }
    return;
  }
  if (a === 'wm-show') { M.show = b.dataset.k; M.shown = null; M.limit = WI_PAGE; return wmDraw(); }
  if (a === 'wm-page') { M.limit += WI_PAGE; return wmDraw(); }
  if (a === 'wm-more') { M.more = !M.more; wmDraw(); return $('#wm-text')?.focus(); }
  if (a === 'wm-paste') return wmPaste(M);
  if (a === 'wm-add') {
    M.m.pts.push({n: '', q: '', a: '', u: '', t: M.m.pts.at(-1)?.t || 'f32', s: '', mine: true}); M.show = 'on'; M.shown = null; M.limit = Math.max(M.limit, wmAt(M).length);
    M.dirty = true; wmDraw(); wmCheck(M); return document.querySelector(`[data-p=n][data-i="${M.m.pts.length - 1}"]`)?.focus();
  }
  if (a === 'wm-del') { M.m.pts.splice(+b.closest('[data-i]').dataset.i, 1); M.shown = null; M.chk = null; wmTouch(M); wmDraw(); return wmCheck(M); }
  if (a === 'wm-read') return wmRead(M.res?.at ?? null, M.own);
  if (a === 'wm-one') return wmRead(+b.dataset.i, true).then(() => $('[data-t=at]')?.scrollIntoView({block: 'center'}));
  if (a === 'wm-pick') return wmPick(+b.dataset.d, b.dataset.o);
  if (a === 'wm-save') return wmSave(M);
}
async function wmPaste(M) {
  if (M.busy) return;
  const text = $('#wm-text').value; if (!text.trim()) return wzSay('請先貼上點位表');
  M.busy = true; wmBusy(M); wzSay('讀取中…', 'muted');
  try {
    const r = await wzPost('model-paste', {text, have: M.m.pts.map((p) => p.q).filter(Boolean)}), first = !M.m.pts.length;
    if (WZ.mod !== M) return;
    if (M.m.pts.length + r.pts.length > 500) throw new Error('一個型號最多 500 個點，請只貼要收集的部分');
    M.m.pts.push(...r.pts); M.notes = r.notes; if (first) { M.m.style = r.style; M.m.fn = r.fn; }
    Object.assign(M, {text: '', more: false, shown: null, show: wmCount(M).on ? 'on' : 'off', busy: false});
    wmTouch(M); WZ.msg = {text: `讀到 ${r.pts.length} 個點，${r.pts.filter((p) => p.q).length} 個對到量測項目`, cls: 'good'}; wmDraw(); wmCheck(M);
  } catch (e) { if (WZ.mod === M) wzSay(e.message); }
  M.busy = false; wmBusy(M);
}
async function wmSave(M) {
  if (M.busy) return;
  if (!M.m.name) { wzSay('請填型號名稱'); return $('#wm-name')?.focus(); }
  M.busy = true; wmBusy(M); wzSay('存檔中…', 'muted'); const ok = await wmCheck(M);
  if (WZ.mod !== M) return;
  if (ok === false) { M.busy = false; return wmBusy(M); }          // 連不到主機：剛才的檢查結果不能拿來用
  if (M.chk?.err) { M.busy = false; const i = M.chk.rows.findIndex((r) => r.bad.length); if (M.show !== 'on') { M.show = 'on'; M.shown = null; } M.limit = Math.max(M.limit, wmAt(M).indexOf(i) + 1); wmDraw(); wzSay(`還有 ${M.chk.err} 個點沒完成：${M.chk.rows[i].bad[0][1]}`); return document.querySelector(`[data-p="${M.chk.rows[i].bad[0][0]}"][data-i="${i}"]`)?.focus(); }
  try { const r = await wzPost('model-save', {id: M.id, rev: M.rev, model: M.m}); if (WZ.mod === M) await wmDone(r); } catch (e) { M.busy = false; if (WZ.mod === M) { wmBusy(M); wzSay(e.message); } }
}
