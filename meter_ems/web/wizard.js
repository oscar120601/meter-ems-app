'use strict';
// 設定精靈：案場 → 連線 → 電表與點位（可以先測試讀值）→ 檢查並開始收集
const WZ = {data: null, step: 0, code: '', results: {}, busy: false, bulk: null, msg: null, first: []};
const WZ_STEPS = ['案場', '連線', '電表與點位', '檢查並開始'];
const WZ_CATS = ['空調', '照明', '插座', '動力', '其他'];
const WZ_ROLES = [['branch', '分路'], ['main', '總表'], ['sub', '已含在其他迴路'], ['info', '不算用電']];
const wzPost = (path, body = {}) => post('wizard/' + path, {code: WZ.code, ...body});
const wzTpl = (d) => WZ.data.templates.find((t) => t.id === d.template) || {channels: 0, group: 0, power: true};
const wzMulti = (d) => wzTpl(d).channels > 0;
// 名稱、分類這些欄位寫在哪裡：只有一個迴路的設備，可能寫在設備上，也可能寫在 circuits 的第一項
const wzOne = (d) => !wzMulti(d) && d.circuits ? d.circuits[0] : d;
const wzOpt = (list, v) => list.map(([k, n]) => `<option value="${esc(k)}" ${String(k) === String(v ?? '') ? 'selected' : ''}>${esc(n)}</option>`).join('');
const wzSay = (text, cls = 'bad-t') => { WZ.msg = text ? {text, cls} : null; const m = $('#wz-msg'); if (m) { m.textContent = text || ''; m.className = cls; } };

function wzNewId(base) {
  const used = new Set([...WZ.data.lines, ...WZ.data.nodes, ...WZ.data.devices, ...WZ.data.devices.flatMap((d) => d.circuits || [])].map((x) => x.id).concat(WZ.first, SITE.circuits.map((c) => c.id), Object.keys(SITE.boards || {})));
  if (!used.has(base)) return base;
  let n = 2;
  while (used.has(`${base}-${n}`)) n++;
  return `${base}-${n}`;
}
function wzLine(protocol) {
  let n = 1;
  while (WZ.data.lines.some((l) => l.id === WS_ID[protocol] + n)) n++;
  const l = {id: WS_ID[protocol] + n, protocol, name: protocol === 'modbus-tcp' ? `閘道器 ${n}` : `${WS_KIND[protocol]} ${n}`, host: '', interval_s: 60, slow_interval_s: 300, ...(protocol === 'modbus-tcp' ? {port: 502, baud: 9600} : protocol === 'database' ? {type: 'sqlserver'} : protocol === 'snmp' ? {version: '2c'} : {})};
  WZ.data.lines.push(l);
  return l;
}
function wzChannels(d) {
  const t = wzTpl(d);
  if (!t.channels) { delete d.circuits; return; }
  if (d.circuits && d.circuits.every((c) => c.channel)) return;
  d.circuits = [];
  for (let ch = 1; ch <= t.channels; ch += t.group) d.circuits.push({id: `${d.id}-${ch}`, name: `迴路 ${d.circuits.length + 1}`, channel: ch, three_phase: true});
}
function wzDevice(line, unit, template, name) {
  const d = {id: wzNewId(`${line.id}-${unit}`), line: line.id, unit, template, name: name || `電表 ${unit}`};
  WZ.data.devices.push(d);
  wzChannels(d);
  return d;
}
const wzFreeUnit = (line) => { const used = new Set(WZ.data.devices.filter((d) => d.line === line.id).map((d) => +d.unit)); let n = 1; while (used.has(n)) n++; return n; };

// ---------------------------------------------------------------- 各步驟的畫面
const wzField = (label, key, v, attr = '') => `<label>${label}<input data-k="${key}" value="${esc(v)}" ${attr}></label>`;
function wzWeather() {
  const w = WZ.data.weather, D = WZ.data, out = D.devices.flatMap((d) => (d.circuits || [d]).filter((c) => c.points ? c.points.temp_c : (D.templates.find((t) => t.id === d.template) || {}).temp).map((c) => [c.id, c.name || d.name || c.id]));
  return `<section class="card wz"><h2>用電預測要看天氣嗎？（可以先跳過）</h2><div class="tools" data-weather><label>室外溫度計<select data-k="point">${wzOpt([['', '沒有'], ...out], w.point)}</select></label><label>縣市<select data-k="place">${wzOpt([['', '不用氣象署預報'], ...D.places.map((p) => [p, p])], w.place)}</select></label>
  ${wzField('測站編號（沒有室外溫度計才填）', 'station', w.station, 'autocomplete="off" placeholder="466920"')}${wzField('氣象署授權碼', 'key', w.key, `type="password" autocomplete="new-password" placeholder="${w.saved ? '已設定，不改就空白' : ''}"`)}</div>
  <p class="muted">授權碼要自己到<a href="https://opendata.cwa.gov.tw/" target="_blank" rel="noopener">氣象資料開放平臺</a>免費申請。這台電腦要能上網，連不上時預測照常，只是不看天氣。${out.length ? '' : '室外溫度計要先在「電表與點位」加入，才會出現在選單。'}</p></section>`;
}
const WZ_TREND = [[5, '5 分鐘', 3], [15, '15 分鐘', 9], [30, '30 分鐘', 18], [60, '1 小時', 36]];
const wzTrendGB = m => (m || 15) === 15 ? '2.1' : '3.9';
function wzSite() {
  const s = WZ.data.site;
  return `${WZ.data.new && BR.ok ? '<section class="card wz"><h2>已經有舊版了？</h2><p>不用重新設定，可以<a class="link" href="#bring">從舊版帶入</a>設定和歷史資料。</p></section>' : ''}<section class="card wz"><h2>案場資料</h2><div class="tools" data-site>${wzField('系統名稱（顯示在左上角）', 'title', s.title, 'maxlength="30" placeholder="能源管理系統" style="width:240px"')}${wzField('案場名稱', 'name', s.name, 'maxlength="60" style="width:280px"')}${WZ.data.contract ? '' : wzField('契約容量（kW，不知道可以先空白）', 'contract_kw', s.contract_kw, 'type="number" min="0" step="any" style="width:200px"')}
  <label>趨勢多久記一筆<select data-k="trend_min">${wzOpt(WZ_TREND.map(([m, n, y]) => [m, `${n}，存 ${y} 年`]), s.trend_min || 15)}</select></label></div>
  ${WZ.data.contract ? `<p class="muted">契約容量現在是 ${WZ.data.contract.kw == null ? '沒有' : `${nf(WZ.data.contract.kw, Number.isInteger(WZ.data.contract.kw) ? 0 : 1)} kW`}，已經依月份設定，請到<a href="#config/price">系統設定</a>改。</p>` : ''}
  <p class="muted">每個點位最多存 315,360 筆，存滿才刪最舊的，所以間隔越長存得越久。每 100 個點位存滿約 <span id="wz-gb">${wzTrendGB(s.trend_min)}</span> GB。讀電表的速度不變，需量和電費照樣用 15 分鐘計算。</p></section>
  ${wzWeather()}${wiEntry()}`;
}
function wzLines() {
  return `${wiAfter()}${WZ.data.lines.map((l) => { if (wsIs(l)) return wsLineCard(l); const n = WZ.data.devices.filter((d) => d.line === l.id).length; return `<section class="card wz" data-line="${esc(l.id)}"><div class="head"><h2>${esc(l.name || l.id)}</h2><button type="button" class="text" data-a="del-line">刪除${n ? `（連同 ${n} 台電表）` : ''}</button></div>
  <div class="tools">${wzField('名稱', 'name', l.name, 'maxlength="60"')}${wzField('IP 位址', 'host', l.host, 'placeholder="192.168.1.21" inputmode="decimal" autocomplete="off"')}${wzField('連接埠', 'port', l.port ?? 502, 'type="number" min="1" max="65535"')}
  <label>接法<select data-k="baud">${wzOpt([[9600, 'RS-485，9600 bps'], [19200, 'RS-485，19200 bps'], [38400, 'RS-485，38400 bps'], [115200, 'RS-485，115200 bps'], [0, '電表直接接網路'], ...([9600, 19200, 38400, 115200, 0].includes(+(l.baud ?? 9600)) ? [] : [[l.baud, `RS-485，${l.baud} bps`]])], l.baud ?? 9600)}</select></label>
  ${wzField('功率每幾秒讀一次', 'interval_s', l.interval_s ?? 60, 'type="number" min="1"')}${wzField('度數、水量每幾秒讀一次', 'slow_interval_s', l.slow_interval_s ?? 300, 'type="number" min="1"')}</div></section>`; }).join('')}
  <section class="card wz"><h2>${WZ.data.lines.length ? '再加一條連線' : '資料從哪裡來？'}</h2><div class="seg ws-kinds">${Object.entries(WS_KIND).map(([k, n]) => `<button type="button" data-a="add-line" data-kind="${k}">＋ ${n}</button>`).join('')}</div>
  <p class="muted">一般電表選 Modbus 閘道器。閘道器有兩個 RS-485 埠時，請分成兩筆，IP 相同、連接埠不同。</p></section>`;
}
function wzResult(d) {
  const r = WZ.results[d.id];
  if (!r) return '<span class="muted">還沒測試</span>';
  if (r.wait) return '<span class="muted">讀取中…</span>';
  if (!r.ok) return `<span class="bad-t">✗ ${esc(r.error)}</span>`;
  const show = [['power_kw'], ['voltage_avg', 'voltage_a'], ['current_avg', 'current_a'], ['energy_kwh']];
  const text = (c) => { const got = c.values.filter((x) => x.v != null), main = show.map((ks) => got.find((x) => ks.includes(x.q))).filter(Boolean), v = main.length ? main : got.slice(0, 4); return v.length ? v.map((x) => `${esc(x.name)} ${nf(x.v, x.digits)} ${esc(x.unit)}`).join('、') : '沒有讀到'; };
  return `<span class="good">✓ 讀到了</span><br>${r.circuits.length > 1 ? `<details><summary>${r.circuits.length} 個迴路的讀值</summary>${r.circuits.map((c) => `<div>${esc(c.name)}：${text(c)}</div>`).join('')}</details>` : text(r.circuits[0])}`;
}
function wzMeter(d) {
  const t = wzTpl(d), c = wzOne(d), multi = wzMulti(d);
  const circuit = (x, attr) => `<label>分類<input data-k="category" list="wz-cats" value="${esc(x.category)}" style="width:90px"></label>${wpPlace(x, d)}${t.power ? `<label>角色<select data-k="role">${wzOpt(WZ_ROLES, x.role || x.role_now || 'branch')}</select></label>` : ''}`;
  return `<div class="wz-m" data-dev="${esc(d.id)}"><div class="tools" data-c="">${`<label>名稱<input data-k="name" value="${esc(multi ? d.name : c.name ?? d.name)}" maxlength="80" style="width:150px"></label>`}
  <label>型號<select data-k="template" style="width:180px">${wmOpt(d.template, WZ.data.templates.some((x) => x.id === d.template) ? [] : [[d.template, d.template]])}</select></label>
  <label>站號<input data-k="unit" type="number" min="1" max="247" value="${esc(d.unit)}"></label>${multi ? '' : circuit(c)}
  <button type="button" data-a="test" ${WZ.busy ? 'disabled' : ''}>測試讀取</button><button type="button" class="text" data-a="del-dev">刪除</button></div>${multi ? '' : `<div data-c="">${wpMore(c, c.id || d.id)}</div>`}<div class="wz-r">${wzResult(d)}</div>
  ${multi ? `<details ${WZ.open?.has(d.id) ? 'open' : ''}><summary>${d.circuits.length} 個迴路，按這裡修改名稱和 CT 輸入</summary>${d.circuits.map((x) => `<div class="tools wz-c" data-c="${esc(x.id)}"><label>迴路名稱<input data-k="name" value="${esc(x.name)}" maxlength="80" style="width:170px"></label>
  <label>第一個 CT 輸入<select data-k="channel">${wzOpt(Array.from({length: t.channels}, (_, i) => [i + 1, wzCt(i + 1, t.channels)]), x.channel)}</select></label><label>接線<select data-k="three_phase">${wzOpt([['1', '三相'], ['', '單相']], x.three_phase ? '1' : '')}</select></label>${circuit(x)}<button type="button" class="text" data-a="del-c">刪除</button>${wpMore(x, x.id)}</div>`).join('')}<div class="seg"><button type="button" data-a="add-c">＋ 新增迴路</button></div></details>` : ''}</div>`;
}
const wzCt = (n, total) => total === 24 ? (n <= 12 ? 'A' + n : 'B' + (n - 12)) : String(n);
function wzMeters() {
  if (!WZ.data.lines.length) return wiEntry() + '<p class="empty">還沒有連線。在網頁填、用 Excel 匯入，或到上一步新增連線</p>';
  const first = WZ.bulkModel || WZ.data.templates[0]?.id;
  return `<datalist id="wz-cats">${WZ_CATS.map((c) => `<option value="${c}">`).join('')}</datalist>${wpLists()}${wiAfter()}${wiEntry()}${WZ.data.lines.map((l) => { if (wsIs(l)) return wsCard(l); const ds = WZ.data.devices.filter((d) => d.line === l.id), b = WZ.bulk === l.id;
    return `<section class="card wz" data-line="${esc(l.id)}"><div class="head"><h2>${esc(l.name || l.id)} <span class="muted" style="font-weight:400">${esc(l.host || '還沒填 IP')}，${ds.length} 台</span></h2><div class="seg">${ds.length > 1 ? `<button type="button" data-a="test-all">${WZ.busy === l.id ? '停止測試' : '全部測試'}</button>` : ''}<button type="button" data-a="add-dev">＋ 新增一台</button><button type="button" data-a="bulk" aria-expanded="${b}">一次新增多台</button></div></div>
    ${b ? `<form class="tools wz-bulk"><label>型號<select name="template">${wmOpt(first)}</select></label><label>站號從<input name="a" type="number" min="1" max="247" value="${wzFreeUnit(l)}" required></label><label>到<input name="b" type="number" min="1" max="247" value="${Math.min(247, wzFreeUnit(l) + 9)}" required></label><button type="submit" class="main">新增</button><span class="muted">不確定站號時可以多加幾台，測試後再刪掉沒回應的</span></form>` : ''}
    ${ds.map((d) => d.template ? wzMeter(d) : wsDevice(l, d)).join('') || '<p class="muted">還沒有電表</p>'}${WZ.busy !== l.id && ds.some((d) => WZ.results[d.id] && !WZ.results[d.id].ok && !WZ.results[d.id].wait) ? '<div><button type="button" class="text" data-a="del-bad">刪除這條線路上沒讀到的電表</button></div>' : ''}</section>`; }).join('')}${WZ.data.devices.length || WZ.data.nodes.length ? wpBoards() : ''}`;
}
function wzCheck() {
  const D = WZ.data, untested = D.devices.filter((d) => !WZ.results[d.id]?.ok).length, gone = WZ.first.filter((id) => !D.devices.some((d) => d.id === id)), r = WZ.check;
  if (!r) return '<p class="empty">檢查中…</p>';
  if (r.error) return `<section class="card wz"><h2 class="bad-t">還不能開始收集</h2><p>${esc(r.error)}</p><p class="muted">回到前面的步驟修改後，再回來這裡。</p></section>`;
  return `<section class="card wz"><h2>${esc(D.site.name)}</h2><p>${r.devices} 台設備、${r.circuits} 個迴路、${r.points} 個點位。</p>
  <div class="scroll"><table><thead><tr><th scope="col">線路</th><th scope="col" class="num">設備</th><th scope="col" class="num">讀完一輪</th><th scope="col" class="num">線路負載</th><th scope="col">建議</th></tr></thead><tbody>${r.load.map((l) => `<tr><th scope="row">${esc(l.name)}</th><td class="num">${l.devices}</td><td class="num">${l.load == null ? '—' : nf(l.round_s, 1) + ' 秒'}</td><td class="num ${l.load > .6 ? 'warn-t' : ''}">${l.load == null ? '—' : nf(l.load * 100) + '%'}</td><td class="wrap">${l.load > .6 ? `<span class="warn-t">${l.suggest_s ? `偏高，功率改成每 ${l.suggest_s} 秒讀一次` : '偏高，請把電表分到其他閘道器'}</span>` : `<span class="good">${l.load == null ? '不經過 RS-485' : '正常'}</span>`}</td></tr>`).join('')}</tbody></table></div>
  ${untested ? `<p class="warn-t">有 ${untested} 台還沒有測試成功。可以先開始收集，之後在「點位與通訊」頁看狀態。</p>` : ''}
  ${gone.length ? `<p class="warn-t">${gone.length} 台電表會停止收集（${gone.slice(0, 5).map(esc).join('、')}${gone.length > 5 ? ' 等' : ''}）。以前的資料還在資料庫，但畫面上不會再顯示。</p>` : ''}
  <p class="muted">${D.new ? '按下後會存檔，離開試用模式，開始收集真的數值。' : '按下後會存檔並重新啟動，收集會停幾秒。設定檔裡自己寫的 # 說明文字會消失，舊版本留在「設定紀錄」頁。'}</p>
  <div><button type="button" class="main" data-a="save">${D.new ? '存檔並開始收集' : '存檔並重新啟動'}</button></div></section>`;
}

// ---------------------------------------------------------------- 畫面與動作
function wzDraw() {
  if (shown !== 'setup' || !WZ.data) return;
  if (WZ.mod) return $('.wm') ? undefined : wmDraw();          // 正在填型號時，背後的檢查和暫存不能重畫這一頁
  if (WZ.imp) return wiDraw();
  wpSweep();
  const n = WZ.step;
  $('#view').innerHTML = `<ol class="wz-steps">${WZ_STEPS.map((s, i) => `<li><button type="button" data-step="${i}" ${i === n ? 'aria-current="step"' : ''}>${i + 1}. ${s}</button></li>`).join('')}</ol>
  <p id="wz-msg" role="status" class="${WZ.msg?.cls || ''}">${esc(WZ.msg?.text)}</p>${[wzSite, wzLines, wzMeters, wzCheck][n]()}
  <div class="seg">${n ? '<button type="button" data-a="back">上一步</button>' : ''}${n < 3 ? '<button type="button" class="main" data-a="next">下一步</button>' : ''}</div>`;
}
async function wzStep(n) {
  WZ.step = n; WZ.msg = null; WZ.bulk = null; WZ.check = null;
  wzDraw(); scrollTo(0, 0);
  if (n === 3) {
    try { WZ.check = await wzPost('save', wzBody(true)); } catch (e) { WZ.check = {error: e.message}; }
    if (WZ.step === 3) wzDraw();
  }
}
const wzBody = (dry) => ({rev: WZ.data.rev, site: WZ.data.site, weather: WZ.data.weather, lines: WZ.data.lines, devices: WZ.data.devices, nodes: WZ.data.nodes, drafts: WZ.used || [], dry});
async function wzTest(d) {
  const line = WZ.data.lines.find((l) => l.id === d.line);
  WZ.results[d.id] = {wait: true}; wzShow(d);
  try { WZ.results[d.id] = await wzPost('test', {line, device: d}); } catch (e) { WZ.results[d.id] = {ok: false, error: e.message}; }
  wzShow(d);
  return WZ.results[d.id];
}
function wzShow(d) { const el = [...document.querySelectorAll('.wz-m')].find((x) => x.dataset.dev === d.id); if (el) el.querySelector('.wz-r').innerHTML = wzResult(d); }
async function wzTestAll(id) {
  if (WZ.busy) { WZ.busy = false; return; }
  WZ.busy = id; wzDraw();
  for (const d of WZ.data.devices.filter((x) => x.line === id)) {
    if (WZ.busy !== id) break;
    if ((await wzTest(d)).down) { wzSay('連不到這條連線，先停止測試。請核對 IP、連接埠和帳號，以及這台電腦是否在同一個網段。'); break; }
  }
  WZ.busy = false; wzDraw();
}
async function wzSave(b) {
  b.disabled = true;
  let r, boot;
  try { boot = (await api('health').catch(() => ({}))).boot; r = await wzPost('save', wzBody(false)); } catch (e) { b.disabled = false; return wzSay(e.message); }
  WZ.data = null; WZ.results = {}; WZ.find = {}; WZ.undo = null; WZ.used = [];
  wzRestart(r.restart, boot, '#overview', '總覽');
}
// 存檔之後：等系統重新啟動好，再打開 hash 那一頁。不能自動重新啟動的，請使用者自己重開
function wzRestart(auto, boot, hash, name) {
  if (!auto) { $('#view').innerHTML = '<section class="card wz"><h2 class="good">已存檔</h2><p>請關掉這套系統再重新開啟，新的設定才會生效。</p></section>'; return; }
  $('#view').innerHTML = `<section class="card wz"><h2>已存檔，正在重新啟動…</h2><p class="muted" role="status">通常不到一分鐘，完成後會自動打開${name}。</p></section>`;
  clearTimeout(timer); const end = Date.now() + 120000;
  const wait = async () => {
    try { const h = await (await fetch('api/health')).json(); if (h.boot && h.boot !== boot) { location.hash = hash; location.reload(); return; } } catch { /* 還在重新啟動 */ }
    if (Date.now() < end) setTimeout(wait, 1500);
    else if ($('#view [role=status]')) { $('#view [role=status]').className = 'bad-t'; $('#view [role=status]').textContent = '兩分鐘了還沒有啟動。設定已經存好，請看主機上這套系統視窗的訊息，或關掉再重新開啟。'; }
  };
  setTimeout(wait, 1500);
}
function wzModel(d, v) {
  d.template = v; const t = wzTpl(d);
  [d, ...(d.circuits || [])].forEach((x) => { if (x.role_now) x.role_now = t.role || 'branch'; });
  wzChannels(d); delete WZ.results[d.id];
}
function wzEdit(el) {
  const k = el.dataset.k, D = WZ.data, v = el.type === 'number' || k === 'baud' || k === 'channel' ? (el.value === '' ? null : +el.value) : k === 'three_phase' ? !!el.value : el.value.trim();
  if (el.closest('[data-site]')) { D.site[k] = k === 'trend_min' ? +v : v; if (k === 'trend_min') $('#wz-gb').textContent = wzTrendGB(+v); return; }
  if (el.closest('[data-node]')) { const n = D.nodes.find((x) => x.id === el.closest('[data-node]').dataset.node); if (!wpEdit(n, k, v)) n[k] = v; wzDraw(); return; }
  if (WZ.step === 2 && wsEdit(el)) return;
  if (el.closest('[data-weather]')) { D.weather[k] = v || null; return; }
  const m = el.closest('.wz-m');
  if (!m) { const l = D.lines.find((x) => x.id === el.closest('[data-line]').dataset.line); D.devices.filter((d) => d.line === l.id).forEach((d) => { if (k !== 'name') delete WZ.results[d.id]; }); if (wsIs(l)) wsLineEdit(l, k, v); else l[k] = v; return; }
  const d = D.devices.find((x) => x.id === m.dataset.dev), cid = el.closest('[data-c]').dataset.c;
  const own = cid ? d.circuits.find((c) => c.id === cid) : wzOne(d);
  if (wpEdit(own, k, v)) wpAfter(el, own, k);
  else if (cid) own[k] = v;
  else if (k === 'template') { wzModel(d, v); wzDraw(); return; }
  else if (k === 'unit') d.unit = v;
  else { const c = wzOne(d); c[k] = v; if (k === 'name') d.name = v; }
  if (['unit', 'channel', 'three_phase'].includes(k)) { delete WZ.results[d.id]; wzShow(d); }
}
function wzClick(b) {
  const D = WZ.data, a = b.dataset.a, lid = b.closest('[data-line]')?.dataset.line, line = D.lines.find((l) => l.id === lid), d = D.devices.find((x) => x.id === b.closest('.wz-m')?.dataset.dev);
  if (b.dataset.step) return wzStep(+b.dataset.step);
  if (a === 'next' || a === 'back') return wzStep(WZ.step + (a === 'next' ? 1 : -1));
  if (a === 'save') return wzSave(b);
  if (a === 'test') return wzTest(d);
  if (a === 'test-all') return wzTestAll(lid);
  if (/^w[gd]-/.test(a || '')) return wgClick(a, b);
  if (a?.startsWith('wm-')) return wmClick(a, b);
  if (a?.startsWith('wi-')) return wiClick(a, b);
  if (a?.startsWith('ws-')) return wsClick(a, b, line, d);
  if (a === 'add-node' || a === 'del-node') wpClick(a, b);
  if (a === 'add-line') wzLine(b.dataset.kind);
  if (a === 'del-line') { D.lines = D.lines.filter((l) => l !== line); D.devices = D.devices.filter((x) => x.line !== lid); }
  if (a === 'add-dev') wzDevice(line, wzFreeUnit(line), D.devices.filter((x) => x.line === lid).at(-1)?.template || D.templates[0].id);
  if (a === 'bulk') WZ.bulk = WZ.bulk === lid ? null : lid;
  if (a === 'del-dev') D.devices = D.devices.filter((x) => x !== d);
  if (a === 'del-bad') D.devices = D.devices.filter((x) => x.line !== lid || !WZ.results[x.id] || WZ.results[x.id].ok);
  if (a === 'del-c') { if (d.circuits.length === 1) return wzSay('至少要留一個迴路；不要這台電表的話，請刪除整台'); d.circuits = d.circuits.filter((c) => c.id !== b.closest('[data-c]').dataset.c); }
  if (a === 'add-c') { const used = new Set(d.circuits.map((c) => c.channel)); let ch = 1; while (used.has(ch) && ch < wzTpl(d).channels) ch++; d.circuits.push({id: wzNewId(`${d.id}-${ch}`), name: `迴路 ${d.circuits.length + 1}`, channel: ch, three_phase: false}); }
  if (a) wzDraw();
}
// 現在不能設定：說明原因；不是在主機上操作時，先輸入設定碼。load 是用設定碼再試一次
function wzAsk(e, load) {
  if (e.message !== '請輸入設定碼') { $('#view').innerHTML = `<section class="card wz"><h2>現在不能設定</h2><p>${esc(e.message)}</p></section>`; return; }
  $('#view').innerHTML = `<section class="card wz" style="max-width:560px"><h2>輸入設定碼</h2><p>你不是在執行這套系統的那台電腦上操作。設定碼顯示在那台電腦的視窗裡；容器版請執行 <b>docker compose logs meter-ems</b>。</p><form class="form tools" style="align-items:stretch"><label>設定碼<input name="code" autocomplete="off" required></label><button type="submit" class="main">繼續</button><p role="status"></p></form></section>`;
  onSubmit($('#view form'), async (f) => { WZ.code = f.code.trim(); try { await load(); } catch (x) { throw new Error(x.message === '請輸入設定碼' ? '設定碼不對' : x.message); } go(); });
}
async function wizardPage(alive) {
  $('#subtitle').textContent = '填好連線和設備就能開始收集，不必改設定檔';
  if (!WZ.data) {
    try { const d = await wzPost('load'); if (!alive()) return; d.site.name ??= ''; WZ.data = d; WZ.up = null; WZ.first = d.devices.map((x) => x.id); WZ.step = 0; WZ.results = {}; WZ.find = {}; WZ.imp = WZ.undo = WZ.mod = null; WZ.used = []; }
    catch (e) {
      if (!alive()) return;
      wzAsk(e, () => wzPost('load'));
      return;
    }
  }
  const want = WZ.want; WZ.want = null;
  wzDraw();
  const v = $('#view');
  wiListen(v); wgListen(v);
  if (want) (want.startsWith('wg-') ? wgClick : wiClick)(want, v);
  v.onclick = (e) => { const b = e.target.closest('button'); if (b && WZ.data && b.type !== 'submit' && shown === 'setup') wzClick(b); };
  v.onchange = (e) => { if (!WZ.data || shown !== 'setup') return; if (WZ.mod) return void wmEdit(e.target); if (e.target.value === WM_NEW) return wmFrom(e.target); if (e.target.id === 'wi-file') { if (e.target.files[0]) wiFile(e.target.files[0]); } else if (WZ.imp) wiEdit(e.target); else if (e.target.closest('[data-k],[data-ask],[data-pt],[data-sql]')) wzEdit(e.target); };
  v.onsubmit = (e) => {
    if (!e.target.classList.contains('wz-bulk') || shown !== 'setup') return;
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target)), line = WZ.data.lines.find((l) => l.id === WZ.bulk), have = new Set(WZ.data.devices.filter((d) => d.line === line.id).map((d) => +d.unit));
    if (+f.a > +f.b) return wzSay('「從」要比「到」小');
    for (let u = +f.a; u <= +f.b; u++) if (!have.has(u)) wzDevice(line, u, f.template);
    WZ.bulk = null; wzDraw();
  };
  if (!WZ.open) v.addEventListener('toggle', (e) => { const id = e.target.dataset?.open || (e.target.parentElement?.classList.contains('wz-m') ? e.target.parentElement.dataset.dev : ''); if (id) { e.target.open ? WZ.open.add(id) : WZ.open.delete(id); if (e.target.classList.contains('wp')) wpOpen(e.target); } }, true);
  WZ.open ??= new Set();
}
PAGES.setup = ['設定精靈', wizardPage, 0];
