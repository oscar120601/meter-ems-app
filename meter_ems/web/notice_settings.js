'use strict';
// 系統設定的「通知與月報寄送」。密碼、token 和監看網址伺服器不會送來，欄位留空就是沿用原本的
const NS = {ask: '', busy: '', said: {}, tested: {}};
const NS_NAME = {email: 'Email', line: 'LINE', heartbeat: '停擺通知', limits: '告警門檻', monthly: '月報寄送'};
const NS_KEY = {email: 'password', line: 'token', heartbeat: 'url'};
const NS_KEY_NAME = {email: '密碼', line: 'token', heartbeat: '網址'};
const NS_SEC = {starttls: 'STARTTLS（587）', ssl: 'SSL（465）', none: '不加密'};
const NS_FIELD = {host: '郵件伺服器', port: '埠號', security: '加密方式', username: '帳號', from: '寄件人', to: '收件人', every_min: '幾分鐘報一次平安', offline_min: '設備斷線幾分鐘才通知', contract_pct: '預估需量到契約容量的幾 % 通知', disk_free_gb: '硬碟剩多少 GB 通知', day: '每月幾號', hour: '幾點'};
const NS_LIMIT = {offline_min: [1, 1440], contract_pct: [50, 100], disk_free_gb: [0, 1000]};
const nsWas = (k) => CF.data.notice[k], nsNow = (k) => CF.now.notice[k], nsFresh = (k) => nsNow(k)[NS_KEY[k]] || '';
const nsTo = (l) => { const m = new Map(); for (const x of l.map((s) => s.trim()).filter(Boolean)) if (!m.has(x.toLowerCase())) m.set(x.toLowerCase(), x); return [...m.values()]; };
// 送給伺服器的內容
function nsValue(k) {
  const {has, env, min_complete, ...v} = nsNow(k);
  return 'to' in v ? {...v, to: nsTo(v.to)} : v;
}
function nsChanged(k) {
  const a = nsWas(k), b = nsNow(k);
  if ('use' in a && a.use !== b.use) return true;
  if (b.use === false) return false;
  return !!(NS_KEY[k] && nsFresh(k)) || Object.keys(a).some((f) => f === 'to' ? nsTo(a.to).join() !== nsTo(b.to).join() : a[f] !== b[f]);
}
const nsParts = () => CF.data?.notice ? Object.keys(NS_NAME).filter(nsChanged) : [];
// 換了伺服器就不能沿用原本的密碼，不然密碼會被送到新的地方
const nsMoved = () => { const a = nsWas('email'), b = nsNow('email'); return a.host.toLowerCase() !== b.host.trim().toLowerCase() || ['port', 'security'].some((f) => a[f] !== b[f]) || a.username !== b.username.trim(); };
function nsDiff() {
  const out = [], show = (f, v) => f === 'to' ? nsTo(v).join('、') || '沒有' : f === 'security' ? NS_SEC[v] || v : f === 'hour' ? cfHour(+v || 0) : v === '' || v == null ? '沒有' : v;
  for (const k of nsParts()) {
    const a = nsWas(k), b = nsNow(k), n = NS_NAME[k];
    if (a.use !== b.use) {
      out.push(b.use ? `開始使用${/^[A-Z]/.test(n) ? ' ' : ''}${n}${'to' in b ? `，寄給 ${show('to', b.to)}` : ''}` : `停用${/^[A-Z]/.test(n) ? ' ' : ''}${n}${NS_KEY[k] && a.has ? `，設定檔裡的${NS_KEY_NAME[k]}會刪掉` : ''}${k === 'monthly' && a.min_complete !== .95 ? `，自己設的資料完整率 ${nf(a.min_complete * 100)}% 也會刪掉` : ''}`);
      continue;
    }
    for (const f of Object.keys(a)) if (NS_FIELD[f] && show(f, a[f]) !== show(f, b[f])) out.push(`${k === 'limits' ? '' : n + (/[a-z]$/i.test(n) ? ' 的' : '的')}${NS_FIELD[f]}：從 ${show(f, a[f])} 改成 ${show(f, b[f])}`);
    if (NS_KEY[k] && nsFresh(k)) out.push(`${n}${/[a-z]$/i.test(n) ? ' 的' : '的'}${NS_KEY_NAME[k]}換成新的`);
  }
  return out;
}
// 只檢查有改的部分。伺服器會再檢查一次，這裡是為了早一點告訴使用者
function nsBad(k) {
  const v = nsNow(k), n = NS_NAME[k], num = (x, a, b, whole) => typeof x === 'number' && isFinite(x) && x >= a && x <= b && (!whole || Number.isInteger(x));
  if (v.use === false) return '';
  if (k === 'email') {
    if (!v.host.trim()) return '請填郵件伺服器';
    if (!num(v.port, 1, 65535, true)) return 'Email 的埠號要是 1 到 65535 之間的整數';
    if (!v.from.includes('@')) return '寄件人要是完整的電子郵件地址';
    if (v.password && !v.username.trim()) return '有填 Email 的密碼，但沒有填帳號';
    if (v.username.trim() && !v.password) { if (!v.has) return '請輸入 Email 的密碼'; if (nsMoved()) return '郵件伺服器、埠號、加密方式或帳號改了，請重新輸入密碼'; }
  }
  if (NS_KEY[k] && k !== 'email' && !v.has && !nsFresh(k).trim()) return `請輸入${n === 'LINE' ? ' LINE 的 ' : n + '的'}${NS_KEY_NAME[k]}`;
  if (k === 'heartbeat' && !num(v.every_min, 1, 1440)) return '停擺通知要在 1 到 1440 分鐘之間';
  if (k === 'limits') for (const [f, [a, b]] of Object.entries(NS_LIMIT)) if (!num(v[f], a, b)) return `${NS_FIELD[f]}：要在 ${a} 到 ${b} 之間`;
  if (k === 'monthly' && !num(v.day, 1, 28, true)) return '月報寄送日要是 1 到 28 之間的整數';
  if ('to' in v) {
    const who = k === 'monthly' ? '業主收件人' : k === 'line' ? 'LINE 收件人' : '告警收件人', l = nsTo(v.to), bad = l.find((x) => !(k === 'line' ? /^[UCR][0-9a-f]{32}$/i : /^[^\s@]+@[^\s@]+$/).test(x));
    if (!l.length) return `請填${who}`;
    if (l.length > 20) return `${who}最多 20 個，現在有 ${l.length} 個`;
    if (bad) return `${who}裡的「${bad.slice(0, 60)}」不對，${k === 'line' ? '要填 U 或 C 開頭共 33 個字的 ID' : '要是完整的電子郵件地址，一行一個'}`;
  }
  return '';
}
const nsWrong = () => {
  const l = nsParts();
  if (l.length && nsNow('monthly').use && !nsNow('email').use) return '月報要用 Email 寄。請先設定 Email，或把月報寄送關掉';
  return l.map(nsBad).find(Boolean) || '';
};
// 存檔以後下一次什麼時候寄：改了寄送日、時間或剛打開的，這個月已經過了寄送時間就等下個月
function nsNext() {
  const m = CF.data.mail, v = nsNow('monthly'), a = nsWas('monthly');
  if (!m || !v.use || nsBad('monthly')) return '';
  const fresh = !a.use || a.day !== v.day || a.hour !== v.hour, d = local(nowS()), y = d.getUTCFullYear(), mo = d.getUTCMonth(), name = (s) => `${s.slice(0, 4)} 年 ${+s.slice(5)} 月`;
  const say = (t, month) => { const x = new Date(t); return `下一次：${x.getUTCFullYear()}/${x.getUTCMonth() + 1}/${x.getUTCDate()} ${cfHour(x.getUTCHours())} 寄 ${name(month)}的月報給 ${nsTo(v.to).join('、')}。`; };
  if (!fresh && m.next) return say(local(m.next.at).getTime(), m.next.month);
  const due = Date.UTC(y, mo, v.day, v.hour), past = due <= d.getTime();
  if (!past && !m.sent) return say(due, m.last);
  return say(Date.UTC(y, mo + 1, v.day, v.hour), `${y}-${p2(mo + 1)}`) + (past && !m.sent ? `${name(m.last)}的月報不會自動補寄，要寄請到「用電月報」頁自己按。` : '');
}

// ---------------------------------------------------------------- 畫面
const nsIn = (k, f, label, more = '', cls = '') => `<label class="${cls}">${label}<input data-n="${k}" data-f="${f}" value="${esc(nsNow(k)[f])}" autocomplete="off" spellcheck="false" ${more}></label>`;
const nsNum = (k, f, label, a, b, step = 1) => nsIn(k, f, label, `type="number" inputmode="decimal" min="${a}" max="${b}" step="${step}"`);
const nsPeople = (k, label) => `<label class="ns-to">${label}<textarea data-n="${k}" data-f="to" rows="${Math.min(8, Math.max(2, nsNow(k).to.length))}" autocomplete="off" spellcheck="false">${esc(nsNow(k).to.join('\n'))}</textarea></label>`;
const nsSecret = (k, label, type) => `<label class="ns-wide">${label}<input data-n="${k}" data-f="${NS_KEY[k]}" type="${type}" value="${esc(nsFresh(k))}" autocomplete="new-password" spellcheck="false" placeholder="${nsNow(k).has ? '已經設定，留空就沿用' : ''}"></label>`;
const nsUse = (k, label) => `<label class="check"><input type="checkbox" data-n="${k}" data-f="use" ${nsNow(k).use ? 'checked' : ''} ${k === 'monthly' && !nsNow(k).use && !nsNow('email').use ? 'disabled' : ''}>${label}</label>`;
const nsEnv = (k) => nsNow(k).env ? `<p class="muted">${NS_KEY_NAME[k]}現在由環境變數 ${esc(nsNow(k).env)} 提供。在這裡重新輸入，就會改存在設定檔。</p>` : '';
// 會跟著輸入變的提醒和測試按鈕，和輸入框分開，打字時才不會跳掉
function nsTail(k) {
  const v = nsNow(k), bad = nsBad(k), said = NS.said[k];
  let s = '';
  if (k === 'email' && v.has && !v.password && v.username.trim() && nsMoved()) s += '<p class="warn-t">郵件伺服器、埠號、加密方式或帳號改了，要重新輸入密碼，免得原本的密碼被送到別的地方。</p>';
  if (k === 'email' && v.security === 'none' && v.username.trim()) s += '<p class="warn-t">選了不加密，帳號和密碼會在網路上明碼傳送，同一個網路的人看得到。</p>';
  if (k === 'monthly') return nsNext() ? `<p>${esc(nsNext())}</p>` : '';
  const who = k === 'heartbeat' ? '會連一次這個監看網址' : `會送一則測試通知給 ${nsTo(v.to).join('、')}`;
  s += NS.busy === k ? '<p role="status" class="muted">正在送，最多等 20 秒…</p>'
    : NS.ask === k && !bad ? `<div class="cf-take"><p>${esc(who)}${k === 'email' ? '。不會寄給業主' : ''}。</p><div class="seg"><button type="button" class="main" data-a="ns-go" data-k="${k}">確定送出</button><button type="button" data-a="ns-no" data-k="${k}">取消</button></div></div>`
      : `<div class="seg"><button type="button" data-a="ns-ask" data-k="${k}" ${bad || NS.busy ? 'disabled' : ''}>送一則測試</button>${bad ? `<span class="muted ns-why">${esc(bad)}</span>` : ''}</div>`;
  return s + `<p role="status" class="${said?.[1] || ''}">${esc(said?.[0])}</p>`;
}
const nsBox = (k) => `<div class="ns-tail" data-tail="${k}">${nsTail(k)}</div>`;
function nsHtml() {
  const N = CF.now.notice, e = N.email, sec = Object.entries(NS_SEC).map(([k, n]) => `<option value="${k}" ${k === e.security ? 'selected' : ''}>${n}</option>`).join('');
  return `<section class="card cf"><h2>通知管道</h2><p class="muted">設備斷線、快超約等告警會送到這裡。輸入的密碼和 token 會存在設定檔，備份資料夾裡也有一份。停用某一種會從設定檔刪掉它的密碼，但舊的備份和設定紀錄裡還有。</p>
  ${['email', 'line', 'heartbeat'].some((k) => N[k].use) ? '' : '<p class="warn-t">三種都沒有使用，告警只會顯示在網頁上。</p>'}
  <fieldset class="ns"><legend>Email</legend>${nsUse('email', '用 Email 通知')}${e.use ? `<div class="seg"><button type="button" data-a="ns-gmail">填入 Gmail 的伺服器</button><span class="muted ns-why">Gmail 要用「應用程式密碼」，不是登入密碼。</span></div>
    <div class="tools">${nsIn('email', 'host', '郵件伺服器', 'placeholder="smtp.example.com"', 'ns-wide')}${nsNum('email', 'port', '埠號', 1, 65535)}<label>加密方式<select data-n="email" data-f="security">${sec}</select></label></div>
    <div class="tools">${nsIn('email', 'username', '帳號（不用登入的伺服器可以不填）', '', 'ns-wide')}${nsSecret('email', '密碼', 'password')}</div>${nsEnv('email')}
    <div class="tools">${nsIn('email', 'from', '寄件人', 'inputmode="email" placeholder="ems@example.com"', 'ns-wide')}${nsPeople('email', '告警收件人，一行一個')}</div>${nsBox('email')}` : ''}</fieldset>
  <fieldset class="ns"><legend>LINE</legend>${nsUse('line', '用 LINE 官方帳號通知')}${N.line.use ? `<p class="muted">要先有 LINE 官方帳號並啟用 Messaging API，收的人要加它好友。LINE Notify 已經停止服務。</p>
    <div class="tools">${nsSecret('line', 'channel access token', 'password')}${nsPeople('line', '收件人 ID，一行一個（U 或 C 開頭共 33 個字）')}</div>${nsEnv('line')}${nsBox('line')}` : ''}</fieldset>
  <fieldset class="ns"><legend>停擺通知</legend>${nsUse('heartbeat', '定時向外部的監看服務報平安')}${N.heartbeat.use ? `<p class="muted">主機停電或斷網時自己發不出通知，要靠外面的服務發現很久沒報平安。請在 healthchecks.io、Uptime Kuma 這類服務建立檢查，把網址貼過來。</p>
    <div class="tools">${nsSecret('heartbeat', '監看服務給的網址', 'text')}${nsNum('heartbeat', 'every_min', '幾分鐘報一次', 1, 1440)}</div>${nsEnv('heartbeat')}${nsBox('heartbeat')}` : ''}</fieldset></section>
  <section class="card cf"><h2>告警門檻</h2><div class="tools ns-lim">${nsNum('limits', 'offline_min', '設備斷線幾分鐘才通知', 1, 1440)}${nsNum('limits', 'contract_pct', '預估需量到契約容量的幾 % 通知', 50, 100)}${nsNum('limits', 'disk_free_gb', '硬碟剩多少 GB 通知', 0, 1000)}</div><p class="muted">單一點位的上下限還是寫在設定檔的 rules，這裡不會動到。</p></section>
  <section class="card cf"><h2>月報寄送</h2><p class="muted">每個月自動把上個月的用電月報寄給業主。資料完整率低於 ${esc(typeof N.monthly.min_complete === 'number' ? nf(N.monthly.min_complete * 100) : N.monthly.min_complete)}% 會先不寄，改發告警請你確認。</p>${nsUse('monthly', '自動寄月報給業主')}
  ${N.monthly.use || e.use ? '' : '<p class="muted">月報用上面的 Email 寄，要先設定 Email 才能打開。</p>'}${N.monthly.use && !e.use ? '<p class="warn-t">月報要用 Email 寄。請先設定 Email，或把月報寄送關掉。</p>' : ''}
  ${N.monthly.use ? `<div class="tools">${nsPeople('monthly', '業主收件人，一行一個（彼此看得到地址）')}${nsNum('monthly', 'day', '每月幾號', 1, 28)}<label>幾點<select data-n="monthly" data-f="hour">${[...Array(24).keys()].map((h) => `<option value="${h}" ${h === N.monthly.hour ? 'selected' : ''}>${cfHour(h)}</option>`).join('')}</select></label></div>${nsBox('monthly')}` : ''}</section>`;
}
function nsFoot() {
  const l = nsParts(), miss = l.filter((k) => NS_KEY[k] && nsNow(k).use && !nsBad(k) && NS.tested[k] !== JSON.stringify(nsValue(k))), next = l.includes('monthly') ? nsNext() : '';
  return (next ? `<p>${esc(next)}</p>` : '') + (miss.length ? `<p class="warn-t">${miss.map((k) => NS_NAME[k]).join('、')} 改過以後還沒有測試成功，建議先送一則測試再存檔。</p>` : '');
}
const nsTails = () => document.querySelectorAll('[data-tail]').forEach((el) => { el.innerHTML = nsTail(el.dataset.tail); });

// ---------------------------------------------------------------- 動作
function nsPut(el) {
  const {n: k, f} = el.dataset, v = nsNow(k);
  v[f] = f === 'use' ? el.checked : f === 'to' ? el.value.split(/[\n,;，；]/) : f === 'hour' ? +el.value : el.type === 'number' ? (el.value === '' ? null : +el.value) : el.value;
  CF.ok = ''; CF.msg = {}; NS.ask = ''; delete NS.said[k];
  return [k, f];
}
function nsInput(el) {
  if (!el.dataset.n) return false;
  if (el.type === 'checkbox' || el.tagName === 'SELECT') return true;             // 等 change 再處理
  const [, f] = nsPut(el), e = nsNow('email'), auto = f === 'port' ? {465: 'ssl', 587: 'starttls'}[e.port] : '';
  if (auto && auto !== e.security) { e.security = auto; $('[data-n=email][data-f=security]').value = auto; }
  nsTails(); cfFootDraw();
  return true;
}
function nsChange(el) {
  if (!el.dataset.n) return false;
  if (el.type !== 'checkbox' && el.tagName !== 'SELECT') return true;             // 打字時已經處理；這時重畫會讓正要按的按鈕不見
  const [k, f] = nsPut(el);
  if (f === 'use') {
    cfDraw(); $(`[data-n=${k}][data-f=use]`).focus({preventScroll: true});
    return true;
  }
  nsTails(); cfFootDraw();
  return true;
}
async function nsTest(k) {
  const value = nsValue(k), mark = JSON.stringify(value), data = CF.data;
  NS.ask = ''; NS.busy = k; delete NS.said[k]; nsTails();
  let said;
  try {
    const r = await cfPost('test', {rev: data.rev, kind: k, value});
    said = r.note ? [`已送出，但${r.note}`, 'warn-t'] : [k === 'heartbeat' ? '已連上監看服務，請到那邊確認有收到' : `已送給 ${r.to.join('、')}，請確認都有收到`, 'good'];
    if (!r.note) NS.tested[k] = mark;
  } catch (e) { said = [e.message, 'bad-t']; }
  NS.busy = '';
  if (CF.data !== data) return;                    // 已經換頁或重新整理
  if (JSON.stringify(nsValue(k)) === mark) NS.said[k] = said;
  if (shown === 'config' && $('#cf-foot')) { nsTails(); cfFootDraw(); }
}
function nsClick(b) {
  const {a, k} = b.dataset, to = (s) => $(s)?.focus({preventScroll: true});
  if (a === 'ns-gmail') { Object.assign(nsNow('email'), {host: 'smtp.gmail.com', port: 587, security: 'starttls'}); NS.ask = ''; delete NS.said.email; cfDraw(); to('[data-n=email][data-f=username]'); return true; }
  if (a === 'ns-ask') { NS.ask = k; delete NS.said[k]; nsTails(); to('[data-a=ns-go]'); return true; }
  if (a === 'ns-no') { NS.ask = ''; nsTails(); to(`[data-a=ns-ask][data-k=${k}]`); return true; }
  if (a === 'ns-go') { nsTest(k); return true; }
  if (a === 'undo') nsReset();
  return false;
}
const nsReset = () => { NS.ask = ''; NS.said = {}; NS.tested = {}; };
const nsBody = () => { const l = nsParts(); return l.length ? Object.fromEntries(l.map((k) => [k, nsValue(k)])) : undefined; };
CF.more.notice = {key: 'notice', name: '通知與月報寄送', diff: nsDiff, wrong: nsWrong, html: nsHtml, foot: nsFoot, body: nsBody, input: nsInput, change: nsChange, click: nsClick, reset: nsReset};
