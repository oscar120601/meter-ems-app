'use strict';
// 設定精靈：Modbus 以外的來源。填連線 → 找點位 → 勾選、選量測項目 → 加入
const WS_KIND = {'modbus-tcp': 'Modbus 閘道器', 'bacnet-ip': 'BACnet/IP', mqtt: 'MQTT', 'opc-ua': 'OPC UA', rest: 'REST API', database: '資料庫', snmp: 'SNMP'};
const WS_PORT = {'bacnet-ip': 47808, mqtt: 1883, 'opc-ua': 4840, sqlserver: 1433, postgresql: 5432, mysql: 3306};
const WS_ID = {'modbus-tcp': 'GW', 'bacnet-ip': 'BAC', mqtt: 'MQ', 'opc-ua': 'OPC', rest: 'API', database: 'DB', snmp: 'SNMP'};
const WS_REDRAW = ['type', 'version', 'auth', 'priv'];
const wsIs = (l) => !!l && (l.protocol || 'modbus-tcp') !== 'modbus-tcp';
const wsLineOf = (d) => WZ.data.lines.find((l) => l.id === d.line);
const wsAddressed = (l) => l.protocol === 'bacnet-ip' || l.protocol === 'snmp';
const wsQ = (id) => WZ.data.quantities.find((q) => q.id === id);
const wsState = (l) => ((WZ.find ||= {})[l.id] ||= {ask: {seconds: 30}, points: [], text: ''});

// ---------------------------------------------------------------- 連線
function wsFields(l) {
  const saved = (k) => (l.saved || []).includes(k), f = (label, k, attr = '') => wzField(label, k, l[k], 'autocomplete="off" ' + attr);
  const pw = (label, k) => wzField(label, k, l[k], `type="password" autocomplete="new-password" placeholder="${saved(k) ? '已設定，不改就空白' : ''}"`);
  const pick = (label, k, list, v = l[k]) => `<label>${label}<select data-k="${k}">${wzOpt(list, v === true ? '1' : v)}</select></label>`;
  const port = (n = WS_PORT[l.protocol]) => wzField('連接埠', 'port', l.port, `type="number" min="1" max="65535" placeholder="${n || ''}"`), user = () => f('帳號（沒有就空白）', 'username') + (l.username || saved('password') || l.password ? pw('密碼', 'password') : '');
  switch (l.protocol) {
    case 'bacnet-ip': return f('這台電腦的 IP（可以空白）', 'host', 'placeholder="192.168.1.5/24"') + port() + f('BBMD 位址（設備在別的網段才填）', 'foreign');
    case 'mqtt': return f('伺服器 IP', 'host', 'placeholder="192.168.1.30"') + port() + pick('連線', 'tls', [['', '沒有加密'], ['1', '加密（TLS）']]) + user();
    case 'opc-ua': return f('伺服器 IP 或 opc.tcp:// 位址', 'host', 'placeholder="192.168.1.20"') + port() + user();
    case 'rest': return wzField('伺服器網址', 'host', l.host, 'autocomplete="off" placeholder="http://192.168.1.45/api" class="wide-in"') + user() + pw('權杖（Bearer，沒有就空白）', 'token')
      + pick('HTTPS 憑證', 'verify_tls', [['', '要檢查'], ['no', '不檢查（設備用自簽憑證）']], l.verify_tls === false ? 'no' : '') + pick('上網方式', 'use_proxy', [['', '直接連'], ['1', '經過電腦設定的代理伺服器']]);
    case 'database': return pick('種類', 'type', [['sqlserver', 'SQL Server'], ['postgresql', 'PostgreSQL'], ['mysql', 'MySQL／MariaDB'], ['sqlite', 'SQLite 檔案']])
      + (l.type === 'sqlite' ? f('檔案路徑', 'database', 'class="wide-in"') : f('伺服器 IP', 'host', 'placeholder="192.168.1.60"') + port(WS_PORT[l.type]) + f('資料庫名稱', 'database') + user() + pick('資料時間', 'time_utc', [['', '當地時間'], ['1', 'UTC']]));
    case 'snmp': return pick('版本', 'version', [['1', 'v1'], ['2c', 'v2c'], ['3', 'v3（有帳號和加密）']], String(l.version ?? '2c')) + (String(l.version) === '3'
      ? f('使用者', 'username') + pick('驗證方式', 'auth', ['', 'MD5', 'SHA', 'SHA224', 'SHA256', 'SHA384', 'SHA512'].map((x) => [x, x || '沒有'])) + (l.auth ? pw('驗證密碼', 'auth_password') : '')
        + pick('加密方式', 'priv', ['', 'DES', 'AES', 'AES192', 'AES256'].map((x) => [x, x || '沒有'])) + (l.priv ? pw('加密密碼', 'priv_password') : '')
      : wzField('community（空白是 public）', 'community', l.community, `type="password" autocomplete="new-password" placeholder="${saved('community') ? '已設定，不改就空白' : 'public'}"`));
  }
  return '';
}
const WS_HINT = {
  'bacnet-ip': '同一台電腦開著其他 BACnet 軟體時，47808 埠會被占用，請先關掉。', mqtt: '設備主動送資料到伺服器，這裡填伺服器的位址。', 'opc-ua': '伺服器只收加密連線時，憑證要在 site.yaml 設定，見 README。',
  rest: '只會讀取（GET），回應要是 JSON。', database: '只會執行 SELECT。請用只有讀取權限的帳號。', snmp: 'UPS、機房 PDU、網路型溫濕度計常用。設備的 IP 在下一步填；這裡填的是一群設備共用的帳號。',
};
function wsLineCard(l) {
  const n = WZ.data.devices.filter((d) => d.line === l.id).length;
  return `<section class="card wz" data-line="${esc(l.id)}"><div class="head"><h2>${esc(l.name || l.id)} ${(l.name || '').includes(WS_KIND[l.protocol]) ? '' : `<span class="muted" style="font-weight:400">${WS_KIND[l.protocol]}</span>`}</h2><button type="button" class="text" data-a="del-line">刪除${n ? `（連同 ${n} 台設備）` : ''}</button></div>
  <div class="tools">${wzField('名稱', 'name', l.name, 'maxlength="60"')}${wsFields(l)}</div>
  <div class="tools">${wzField(l.protocol === 'mqtt' ? '每幾秒存一筆' : '功率每幾秒讀一次', 'interval_s', l.interval_s ?? 60, 'type="number" min="1"')}${l.protocol === 'mqtt' ? '' : wzField('度數、溫濕度每幾秒讀一次', 'slow_interval_s', l.slow_interval_s ?? 300, 'type="number" min="1"')}</div><p class="muted">${WS_HINT[l.protocol]}</p></section>`;
}
function wsLineEdit(l, k, v) {
  if (k === 'verify_tls') v = v === 'no' ? false : null;
  if (['tls', 'use_proxy', 'time_utc'].includes(k)) v = !!v;
  l[k] = v === '' ? null : v;
  if (WS_REDRAW.includes(k) || k === 'username') { if (k === 'type') l.port = null; wzDraw(); }
}

// ---------------------------------------------------------------- 找點位
function wsAsk(l, S) {
  const f = (label, k, attr = '') => `<label>${label}<input data-ask="${k}" value="${esc(S.ask[k])}" autocomplete="off" ${attr}></label>`;
  switch (l.protocol) {
    case 'bacnet-ip': return f('設備 IP（空白會搜尋整個網段）', 'target', 'placeholder="192.168.1.50"');
    case 'snmp': return f('設備 IP（好幾台用逗號分開）', 'target', 'placeholder="192.168.1.60, 192.168.1.61" class="wide-in"') + f('從哪個 OID 開始（可以空白）', 'start');
    case 'opc-ua': return f('從哪個節點開始（可以空白）', 'start', 'placeholder="ns=2;s=Plant1"');
    case 'mqtt': return f('主題開頭（空白是全部）', 'filter', 'placeholder="building/#"') + `<label>聽多久<select data-ask="seconds">${wzOpt([[10, '10 秒'], [30, '30 秒'], [60, '1 分鐘'], [120, '2 分鐘']], S.ask.seconds)}</select></label>`;
    case 'rest': return f('伺服器網址後面的路徑', 'url', 'placeholder="inverters"');
    case 'database': return `<label style="flex:1 1 100%">查詢（SELECT）。不知道怎麼寫就先空白，按「列出資料表」<textarea data-ask="query" rows="3" spellcheck="false">${esc(S.ask.query)}</textarea></label>`;
  }
  return '';
}
const wsName = (p, l) => p.device || (/\[\w+=([^\]]+)\]/.exec(p.name) || [])[1] || (/^(.+)[./_\u3000][^./_\u3000]*$/.exec(p.name) || [])[1] || l.name || l.id;
const wsSource = (s) => s.address != null ? `位址 ${s.address}（從 0 開始數）` : s.oid || s.object || s.node || [s.topic, s.path].filter(Boolean).join('　') + (s.column ? [s.column, ...Object.values(s.where || {})].join('　') : '') || '整個內容';
// 單位：只列這個量測項目能用的，第一個是標準單位。標準單位不寫進設定檔
const wsUnits = (id) => WZ.data.units[wsQ(id)?.dim] || [], wsUnit = (id, u) => wsUnits(id).find((x) => x.id === u) || wsUnits(id)[0] || {id: '', name: wsQ(id)?.unit || '', k: 1, add: 0};
const wsFile = (id, u) => { const x = wsUnit(id, u).id; return x === wsUnits(id)[0]?.id ? '' : x; };
const wsUnitPick = (id, u, attr) => { const l = wsUnits(id); return l.length ? `<select ${attr} aria-label="設備的單位">${wzOpt(l.map((x) => [x.id, x.name]), wsUnit(id, u).id)}</select>` : `<span class="muted">${esc(wsQ(id)?.unit || '沒有單位')}</span>`; };
const wsShow1 = (v, q) => q.states?.length ? `${nf(v, 0)}（${q.states[v >= .5 ? 1 : 0]}）` : `${nf(v, Math.max(q.digits, Math.abs(v) < 1 && v ? 3 : 0))} ${q.unit}`;
const wsStored = (p) => {
  const q = wsQ(p.q); if (p.value == null || !q || !isFinite(p.scale)) return '—';
  const u = wsUnit(p.q, p.uid), v = p.value * p.scale, to = wsShow1(v * u.k + u.add, q);
  return u.k === 1 && !u.add ? to : `${(+v.toFixed(3)).toLocaleString('en-US', {maximumFractionDigits: 3})} ${u.name} → ${to}`;
};
const wsQPick = (id, attr) => { const g = {}; WZ.data.quantities.forEach((q) => (g[q.group] ||= []).push(q)); return `<select ${attr} aria-label="量測項目"><option value="">請選</option>${Object.entries(g).map(([n, l]) => `<optgroup label="${esc(n)}">${wzOpt(l.map((q) => [q.id, q.name + (q.unit ? `（${q.unit}）` : '')]), id)}</optgroup>`).join('')}</select>`; };
const wsRole = (c) => c.role || (c.points.power_kw ? 'branch' : c.role_now) || 'branch';
const wsUnitCell = (p) => wsUnitPick(p.q, p.uid, 'data-pt="uid"') + (p.ask ? `<br><span class="warn-t">${esc(p.ask)}</span>` : '');
function wsRow(p, i) {
  return `<tr data-p="${i}"><td><input type="checkbox" data-pt="on" ${p.on ? 'checked' : ''} aria-label="選 ${esc(p.name)}"></td><td class="wrap">${esc(p.name)}${p.old ? ' <span class="warn-t">保留訊息，可能是舊的</span>' : ''}${p.added ? ' <span class="good">已加入</span>' : ''}</td><td class="num">${p.value == null ? '—' : nf(p.value, Number.isInteger(p.value) ? 0 : 3)} ${esc(p.unit)}</td>
  ${p.on ? `<td>${wsQPick(p.q, 'data-pt="q"')}</td><td><input data-pt="scale" type="number" step="any" value="${esc(p.scale)}" list="ws-scales" aria-label="小數位倍率" style="width:84px"></td><td class="ws-u">${wsUnitCell(p)}</td><td class="ws-v">${esc(wsStored(p))}</td><td><input data-pt="title" value="${esc(p.title)}" maxlength="80" aria-label="迴路名稱"></td>`
    : `<td class="muted">${esc(wsQ(p.q)?.name || '')}</td><td></td><td></td><td></td><td></td>`}</tr>`;
}
const wsShown = (S) => { const t = S.text.trim().toLowerCase(); return S.points.map((p, i) => [p, i]).filter(([p]) => !t || p.on || (p.name + ' ' + (p.device || '')).toLowerCase().includes(t)); };
function wsFound(l, S) {
  if (S.running && !S.points.length) return '<p class="muted" role="status">正在找…</p>';
  const err = S.error ? `<p class="bad-t">${esc(S.error)}</p>` : '', note = S.note ? `<p class="warn-t">${esc(S.note)}</p>` : '';
  if (!S.points.length) return err + note + (S.done && !S.error ? '<p class="warn-t">沒有找到數值點位。</p>' : '');
  if (S.points[0].table) return err + note + wsTables(l, S);
  const list = wsShown(S), on = S.points.filter((p) => p.on).length, more = list.length - 200;
  return `${err}${note}<div class="tools"><label>找名稱<input data-ask="text" value="${esc(S.text)}"></label>${S.running ? '' : `<button type="button" data-a="wi-found">${on ? `把勾選的 ${on} 個` : '全部'}匯出成 Excel 範本</button>`}<span class="muted" role="status">${S.running ? '正在找，' : ''}找到 ${S.points.length} 個${S.text ? `，符合 ${list.length} 個` : ''}，已勾選 ${on} 個</span></div>
  <datalist id="ws-scales"><option value="0.1"></option><option value="0.01"></option><option value="0.001"></option><option value="10"></option></datalist>
  <div class="scroll ws-list"><table><thead><tr><th scope="col"><input type="checkbox" data-pt="all" aria-label="全選" ${list.length && list.every(([p]) => p.on) ? 'checked' : ''}></th><th scope="col">來源</th><th scope="col" class="num">現在的值</th><th scope="col">量測項目</th><th scope="col">乘上</th><th scope="col">設備的單位</th><th scope="col">存成</th><th scope="col">迴路名稱</th></tr></thead><tbody>${list.slice(0, 200).map(([p, i]) => wsRow(p, i)).join('')}</tbody></table></div>
  ${more > 0 ? `<p class="muted">還有 ${more} 個沒有列出，請用「找名稱」縮小範圍。</p>` : ''}
  ${on ? `<div class="tools"><label>勾選的都改成同一個迴路名稱<input data-ask="same" value="${esc(S.same)}" maxlength="80"></label><button type="button" data-a="ws-same">套用</button><button type="button" class="main" data-a="ws-add">加入 ${on} 個點位</button></div><p class="muted">名稱相同的會合成一個迴路，例如同一台設備的功率和度數。</p>` : '<p class="muted">勾選要收的點位，再核對量測項目、設備的單位和「存成」的數值。「乘上」只用來移小數點，單位由程式換算。</p>'}`;
}
function wsTables(l, S) {
  const T = S.sql ||= {t: '0', shape: 'wide'}, t = S.points[+T.t], cols = t.columns, names = cols.map((c) => [c.name, c.name]);
  const isTime = (c) => /date|time/.test(c.type) || /time|date|stamp|_at$|時間|日期/i.test(c.name), text = (c) => /char|text/.test(c.type);
  T.time ??= cols.find(isTime)?.name ?? ''; T.tag ??= cols.find((c) => text(c) && !isTime(c))?.name ?? names[0][0]; T.value ??= cols.find((c) => !text(c) && !isTime(c) && !/id$/i.test(c.name))?.name ?? names.at(-1)[0];
  const sel = (label, k, list) => `<label>${label}<select data-sql="${k}">${wzOpt(list, T[k])}</select></label>`;
  return `<p>找到 ${S.points.length} 個資料表。選好後按「寫成查詢」，再按「找點位」。</p><div class="tools">${sel('資料表', 't', S.points.map((x, i) => [i, (x.schema ? x.schema + '.' : '') + x.table]))}${sel('一列代表', 'shape', [['wide', '某個時間的全部數值'], ['long', '一個點位的一個數值']])}${sel('時間欄位', 'time', [['', '沒有'], ...names])}
  ${T.shape === 'long' ? sel('點位名稱欄位', 'tag', names) + sel('數值欄位', 'value', names) : ''}<button type="button" data-a="ws-sql">寫成查詢</button></div><p class="muted">這個表的欄位：${cols.map((c) => esc(c.name)).join('、')}</p>`;
}
function wsSql(l, S) {
  const T = S.sql, t = S.points[+T.t], ms = l.type === 'sqlserver', q = (x) => ms ? `[${x}]` : l.type === 'mysql' ? '`' + x + '`' : `"${x}"`, from = (t.schema ? q(t.schema) + '.' : '') + q(t.table);
  if (T.shape === 'wide') return ms ? `select top 1 * from ${from}${T.time ? ` order by ${q(T.time)} desc` : ''}` : `select * from ${from}${T.time ? ` order by ${q(T.time)} desc` : ''} limit 1`;
  if (!T.time) return `select ${q(T.tag)}, ${q(T.value)} from ${from}`;
  return `select a.${q(T.tag)}, a.${q(T.value)}, a.${q(T.time)}\nfrom ${from} a join (select ${q(T.tag)} as k, max(${q(T.time)}) as newest from ${from} group by ${q(T.tag)}) b\non a.${q(T.tag)} = b.k and a.${q(T.time)} = b.newest`;
}
async function wsFind(l) {
  const S = wsState(l);
  if (S.running) { try { await wzPost('find-stop', {id: S.id, seen: 0}); } catch { /* 已經結束 */ } return; }
  Object.assign(S, {points: [], note: '', error: '', done: false, running: true, sql: null}); wzDraw();
  try {
    S.id = (await wzPost('find', {line: l, ask: S.ask})).id;
    while (S.running) {
      const r = await wzPost('found', {id: S.id, seen: S.points.length});
      r.points.forEach((p) => { p.title = p.table ? '' : wsName(p, l); });
      S.points.push(...r.points); Object.assign(S, {running: r.running, note: r.note, error: r.error, done: !r.running});
      const box = wsBox(l), typing = box && box.contains(document.activeElement) && /INPUT|SELECT/.test(document.activeElement.tagName);
      if (!WZ.data) return;
      if (!r.running) wzDraw(); else { if (r.points.length && !typing) wsShow(l); await new Promise((ok) => setTimeout(ok, 700)); }
    }
  } catch (e) { Object.assign(S, {running: false, error: e.message}); wzDraw(); }
}
const wsBox = (l) => [...document.querySelectorAll('.ws-found')].find((x) => x.dataset.of === l.id);
function wsShow(l) { const el = wsBox(l), top = el?.querySelector('.ws-list')?.scrollTop; if (el) { el.innerHTML = wsFound(l, wsState(l)); if (top) el.querySelector('.ws-list').scrollTop = top; } }

// ---------------------------------------------------------------- 勾選的點位變成設備和迴路
function wsAdd(l) {
  const S = wsState(l), D = WZ.data, on = S.points.filter((p) => p.on), mine = () => D.devices.filter((d) => d.line === l.id);
  if (on.some((p) => !wsQ(p.q))) return wzSay(`「${on.find((p) => !wsQ(p.q)).name}」還沒有選量測項目`);
  if (on.some((p) => !p.title?.trim())) return wzSay(`「${on.find((p) => !p.title?.trim()).name}」還沒有填迴路名稱`);
  if (on.some((p) => !isFinite(p.scale) || p.scale === 0 || p.scale === null)) return wzSay('「乘上」要是數字，而且不能是 0');
  const home = (p) => wsAddressed(l) ? mine().find((d) => d.address === p.address) : mine().find((d) => (d.time_column || '') === (p.time_column || '') && d.circuits.some((c) => c.name === p.title));
  const seen = new Set();
  for (const p of on) {                         // 先全部檢查過再加，不要加到一半
    const k = [p.address, p.title, p.q].join('|'), c = home(p)?.circuits.find((x) => x.name === p.title);
    if (seen.has(k) || c?.points[p.q]) return wzSay(`「${p.title}」有兩個${wsQ(p.q).name}。同一個迴路每種量測只能有一個：請改選更明確的項目（例如送風溫度、回風溫度），或改用不同的迴路名稱`);
    seen.add(k);
  }
  for (const p of on) {
    let d = home(p);
    if (!d) { let n = 1; while (wzNewId(`${l.id}-${n}`) !== `${l.id}-${n}`) n++; d = {id: `${l.id}-${n}`, name: wsAddressed(l) ? p.device || p.address : p.title, line: l.id, ...(p.address ? {address: p.address} : {}), ...(p.time_column ? {time_column: p.time_column} : {}), circuits: []}; D.devices.push(d); }
    let c = d.circuits.find((x) => x.name === p.title);
    if (!c) { c = {id: d.circuits.length ? wzNewId(`${d.id}-${d.circuits.length + 1}`) : d.id, name: p.title, points: {}}; if (p.url != null) c.url = p.url; if (p.query) c.query = p.query; d.circuits.push(c); }
    const own = {};
    if (p.url != null && c.url !== p.url) own.url = p.url;
    if (p.query && c.query !== p.query) own.query = p.query;
    c.points[p.q] = {...p.spec, ...own, scale: p.scale, unit: wsFile(p.q, p.uid)};
    delete WZ.results[d.id]; p.on = false; p.added = true;
  }
  wzDraw(); wzSay(`已加入 ${on.length} 個點位。可以按「測試讀取」核對`, 'good');
}

// ---------------------------------------------------------------- 設備清單
// Modbus 逐點填的設備：位址、型別、字組順序在這裡改，試讀不對時才改得到
const WS_REG = ['reg', 'type', 'word_order'];
const WS_TYPES = [['f32', '浮點數 32 位元'], ['u16', '整數 16 位元（不含負數）'], ['i16', '整數 16 位元（含負數）'], ['u32', '整數 32 位元（不含負數）'], ['i32', '整數 32 位元（含負數）'], ['f64', '浮點數 64 位元'], ['u64', '整數 64 位元（不含負數）'], ['i64', '整數 64 位元（含負數）'], ['bcd16', 'BCD 16 位元'], ['bcd32', 'BCD 32 位元']];
function wsReg(s, k, v) { if (k === 'reg') s.address = v === '' ? s.address : Math.max(0, Math.min(65535, +v)); else s[k] = v; }
const wsRegCell = (s) => s.address == null ? esc(wsSource(s)) : `<span class="ws-reg"><label class="muted">位址（從 0 數） <input data-k="reg" type="number" min="0" max="65535" value="${esc(s.address)}" style="width:92px"></label>${s.type === 'bit' ? '<span class="muted">開關</span>' : `<select data-k="type" aria-label="資料型別">${wzOpt(WS_TYPES, s.type)}</select>${/16$/.test(s.type) ? '' : `<select data-k="word_order" aria-label="字組順序">${wzOpt(['ABCD', 'CDAB', 'BADC', 'DCBA'].map((x) => [x, x]), s.word_order || 'ABCD')}</select>`}`}</span>`;
function wsDevice(l, d) {
  const many = wsAddressed(l) || !wsIs(l);
  const power = (c) => c.points.power_kw || c.points.energy_kwh || c.role;
  return `<div class="wz-m" data-dev="${esc(d.id)}">${many ? `<div class="tools" data-c=""><label>設備名稱<input data-k="name" value="${esc(d.name)}" maxlength="80"></label>${wsIs(l) ? `<label>設備位址<input data-k="address" value="${esc(d.address)}"></label>` : `<label>站號<input data-k="unit" type="number" min="1" max="247" value="${esc(d.unit)}"></label>`}</div>` : ''}
  ${d.circuits.map((c) => `<div class="tools ${many ? 'wz-c' : ''}" data-c="${esc(c.id)}"><label>${many ? '迴路名稱' : '名稱'}<input data-k="name" value="${esc(c.name ?? c.id)}" maxlength="80" style="width:190px"></label><label>分類<input data-k="category" list="wz-cats" value="${esc(c.category)}" style="width:90px"></label>${wpPlace(c, d)}${power(c) ? `<label>角色<select data-k="role">${wzOpt(WZ_ROLES, wsRole(c))}</select></label>` : ''}
    ${wpMore(c, c.id)}<details style="flex:1 1 100%;min-width:0;max-width:100%" ${WZ.open?.has(c.id) ? 'open' : ''} data-open="${esc(c.id)}"><summary>${Object.keys(c.points).length ? `${Object.keys(c.points).length} 個點位：${Object.keys(c.points).map((q) => esc(wsQ(q)?.name || q)).join('、')}` : '點位來自範本 ' + esc(d.template)}</summary><div class="scroll"><table><tbody>${Object.entries(c.points).map(([q, s]) => `<tr data-q="${esc(q)}"><th scope="row">${esc(wsQ(q)?.name || q)}</th><td class="wrap">${wsRegCell(s)}</td><td><label class="muted">乘上 <input data-k="scale" type="number" step="any" value="${esc(s.scale ?? 1)}" style="width:96px"></label></td><td>${s.unit && !wsUnits(q).some((x) => x.id === s.unit) ? `<span class="muted">單位 ${esc(s.unit)}</span>` : s.add && !s.unit ? `<span class="muted">再加 ${nf(s.add, 2)}</span>` : `<label class="muted">單位 ${wsUnitPick(q, s.unit, 'data-k="unit"')}</label>`}</td><td><button type="button" class="text" data-a="ws-del-p">刪除</button></td></tr>`).join('')}</tbody></table></div></details></div>`).join('')}
  <div class="tools"><button type="button" data-a="test" ${WZ.busy ? 'disabled' : ''}>測試讀取</button><button type="button" class="text" data-a="del-dev">刪除這台</button></div><div class="wz-r">${wzResult(d)}</div></div>`;
}
function wsCard(l) {
  const ds = WZ.data.devices.filter((d) => d.line === l.id), S = wsState(l), open = S.open ?? !ds.length;
  return `<section class="card wz" data-line="${esc(l.id)}"><div class="head"><h2>${esc(l.name || l.id)} <span class="muted" style="font-weight:400">${(l.name || '').includes(WS_KIND[l.protocol]) ? '' : WS_KIND[l.protocol] + '，'}${ds.length} 台設備</span></h2><div class="seg">${ds.length > 1 ? `<button type="button" data-a="test-all">${WZ.busy === l.id ? '停止測試' : '全部測試'}</button>` : ''}<button type="button" data-a="ws-open" aria-expanded="${open}">＋ 找點位加入</button></div></div>
  ${open ? `<div class="ws-find"><div class="tools">${wsAsk(l, S)}<button type="button" class="${S.running ? '' : 'main'}" data-a="ws-find">${S.running ? '停止' : l.protocol === 'database' && !S.ask.query?.trim() ? '列出資料表' : '找點位'}</button></div>${l.protocol === 'bacnet-ip' && ds.length ? '<p class="muted">找的時候，這條線路會暫停收集。</p>' : ''}<div class="ws-found" data-of="${esc(l.id)}">${wsFound(l, S)}</div></div>` : ''}
  ${ds.map((d) => wsDevice(l, d)).join('')}</section>`;
}
/** 回傳 true 表示已經處理。 */
function wsEdit(el) {
  const l = WZ.data.lines.find((x) => x.id === el.closest('[data-line]')?.dataset.line), own = el.closest('.wz-m'), S = l && (wsIs(l) || own && !WZ.data.devices.find((x) => x.id === own.dataset.dev)?.template) && wsState(l);
  if (!S) return false;
  if (el.dataset.ask) {
    const k = el.dataset.ask;
    if (k === 'text' || k === 'same') { S[k] = el.value; if (k === 'text') wsShow(l); } else { S.ask[k] = k === 'seconds' ? +el.value : el.value; if (k === 'query') wzDraw(); }
    return true;
  }
  if (el.dataset.sql) { S.sql[el.dataset.sql] = el.value; if (el.dataset.sql === 't') S.sql = {t: el.value, shape: S.sql.shape}; wsShow(l); return true; }
  if (el.dataset.pt) {
    const k = el.dataset.pt, tr = el.closest('tr'), p = S.points[tr.dataset.p];
    if (k === 'all') { wsShown(S).slice(0, 200).forEach(([x]) => { x.on = el.checked; }); wsShow(l); }
    else if (k === 'on') { p.on = el.checked; wsShow(l); wsBox(l).querySelector(`tr[data-p="${tr.dataset.p}"] input`)?.focus(); }
    else { p[k] = k === 'scale' ? (el.value === '' ? null : +el.value) : k === 'title' ? el.value.trim() : el.value; 
      if (k === 'uid') p.ask = '';
      if (k === 'q') {                                         // 換了量測項目：設備寫的單位還能用就用，不能用就當成標準單位，並請人核對
        p.uid0 ??= p.uid || ''; const ok = !p.uid0 || wsUnits(p.q).some((x) => x.id === p.uid0);
        p.uid = ok ? p.uid0 : ''; p.ask = ok || !p.q ? '' : `設備的單位看起來不是${wsQ(p.q).name}用的，請核對`;
      }
      if (k === 'q' || k === 'uid') tr.querySelector('.ws-u').innerHTML = wsUnitCell(p);
      if (k !== 'title') tr.querySelector('.ws-v').textContent = wsStored(p); }
    return true;
  }
  const m = el.closest('.wz-m'), k = el.dataset.k;
  if (!m || !k) return false;
  const d = WZ.data.devices.find((x) => x.id === m.dataset.dev), c = d.circuits.find((x) => x.id === el.closest('[data-c]').dataset.c), q = el.closest('[data-q]')?.dataset.q;
  if (q) { if (k === 'unit') c.points[q].unit = wsFile(q, el.value); else if (WS_REG.includes(k)) wsReg(c.points[q], k, el.value); else c.points[q].scale = el.value === '' ? 1 : +el.value; delete WZ.results[d.id]; wzShow(d); }
  else if (c && wpEdit(c, k, el.value.trim())) wpAfter(el, c, k);
  else if (c) { c[k] = el.value.trim(); if (k === 'name' && wsIs(l) && !wsAddressed(l)) d.name = c.name; }
  else { d[k] = k === 'unit' ? +el.value || null : el.value.trim(); if (k === 'address' || k === 'unit') { delete WZ.results[d.id]; wzShow(d); } }
  return true;
}
function wsClick(a, b, line, d) {
  const S = wsState(line);
  if (a === 'ws-open') { S.open = !(S.open ?? !WZ.data.devices.some((x) => x.line === line.id)); return wzDraw(); }
  S.open = true;
  if (a === 'ws-find') return wsFind(line);
  if (a === 'ws-sql') { S.ask.query = wsSql(line, S); return wzDraw(); }
  if (a === 'ws-add') return wsAdd(line);
  if (a === 'ws-same') { if (!S.same?.trim()) return wzSay('請先填迴路名稱'); S.points.forEach((p) => { if (p.on) p.title = S.same.trim(); }); return wsShow(line); }
  if (a === 'ws-del-p') {
    const c = d.circuits.find((x) => x.id === b.closest('[data-c]').dataset.c);
    delete c.points[b.closest('[data-q]').dataset.q]; delete WZ.results[d.id];
    if (!Object.keys(c.points).length && !d.template) d.circuits = d.circuits.filter((x) => x !== c);
    if (!d.circuits.length) WZ.data.devices = WZ.data.devices.filter((x) => x !== d);
    wzDraw();
  }
}
