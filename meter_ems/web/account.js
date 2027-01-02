'use strict';
// 登入、帳號與權限
const HIDE = {engineer: ['setup', 'bring', 'config'], viewer: ['setup', 'bring', 'config', 'forecast', 'issues', 'quality', 'fix', 'virtual', 'alerts', 'comm', 'handover', 'settings']};           // 只是不顯示；真正的權限在伺服器端檢查
const allowed = (id) => !!PAGES[id] && !(ME.user && (HIDE[ME.user.role] || []).includes(id));
async function post(path, body) {
  let r;
  try { r = await fetch('api/' + path, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-EMS': '1'}, body: JSON.stringify(body)}); } catch { throw new Error('連不到收集主機'); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : '沒有完成（' + r.status + '）');
  return d;
}
// 送出表單：成功執行 done，失敗把原因寫在表單下方
function onSubmit(form, fn) {
  form.onsubmit = async (e) => {
    e.preventDefault();
    const msg = form.querySelector('[role=status]'), b = form.querySelector('[type=submit]');
    b.disabled = true; msg.textContent = '';
    try { const t = await fn(Object.fromEntries(new FormData(form))); if (t) { msg.className = 'good'; msg.textContent = t; form.reset(); } }
    catch (x) { msg.className = 'bad-t'; msg.textContent = x.message; }
    b.disabled = false;
  };
}
const twice = (d) => { if (d.password !== d.again) throw new Error('兩次輸入的密碼不一樣'); };
const NEW_PW = () => `<label>密碼（至少 ${ME.min_password} 個字）<input type="password" name="password" autocomplete="new-password" minlength="${ME.min_password}" required></label><label>再輸入一次密碼<input type="password" name="again" autocomplete="new-password" required></label>`;

function showLogin() {
  clearTimeout(timer); gen++; shown = null; clearPlots();
  if ($('#login')) return;
  const st = ME?.title || '能源管理系統';
  $('nav').hidden = true; $('header').hidden = true; $('#error').hidden = true; document.title = '登入｜' + st;
  $('#view').innerHTML = `<section class="card login" id="login"><h1></h1><form><label>帳號<input name="name" autocomplete="username" autocapitalize="none" required autofocus></label><label>密碼<input type="password" name="password" autocomplete="current-password" required></label>
  <label class="check"><input type="checkbox" name="remember">在這台裝置保持登入 90 天</label><button type="submit" class="main">登入</button><p role="status"></p></form>
  <label class="look login-look"><span>外觀</span><select aria-label="外觀"><option value="auto">跟隨系統</option><option value="light">淺色</option><option value="dark">深色</option></select></label></section>`;
  $('#login h1').textContent = st;
  Theme.bind($('#login .login-look select'));
  $('#login input').focus();
  onSubmit($('#login form'), async (d) => { await post('login', {name: d.name, password: d.password, remember: !!d.remember}); location.reload(); });
}
function showWho() {
  document.querySelectorAll('nav a').forEach((a) => { a.hidden = !allowed(a.hash.slice(1)); });
  document.querySelectorAll('.menu').forEach((m) => { m.hidden = ![...m.querySelectorAll('a')].some((a) => !a.hidden); });
  if (ME.user) $('#demo a').hidden = !allowed('setup');
  $('#who').hidden = !ME.user;
  if (!ME.user) return;
  $('#who span').textContent = `${ME.user.name}（${ME.user.role_name}）`;
  $('#who button').onclick = async () => { try { await post('logout', {}); location.reload(); } catch (e) { $('#error').textContent = e.message; $('#error').hidden = false; } };
}
async function accountPage(alive) {
  $('#subtitle').textContent = ME.user ? `目前登入：${ME.user.name}（${ME.user.role_name}）` : '還沒有啟用登入';
  if (!ME.user) {
    $('#view').innerHTML = `<section class="card" style="max-width:560px"><h2>建立管理者帳號</h2><p>現在開啟這個網址的人都能看到全部畫面。建立管理者之後，所有人都要登入。</p>
    ${ME.can_setup ? `<form class="form tools" style="align-items:stretch"><label>帳號<input name="name" autocomplete="username" maxlength="40" required></label>${NEW_PW()}<button type="submit" class="main">建立並啟用登入</button><p role="status"></p></form>` : `<p>第一個帳號只能在執行這套系統的那台電腦上建立：在那台電腦開啟 <b>http://127.0.0.1:${location.port || 80}</b>，再到這一頁。容器版請用 README「登入與權限」的指令。</p>`}</section>`;
    const f = $('#view form');
    if (f) onSubmit(f, async (d) => { twice(d); await post('setup', {name: d.name, password: d.password}); location.reload(); });
    return;
  }
  const admin = ME.user.role === 'admin', list = admin ? await api('users') : [];
  if (!alive()) return;
  const roles = (v) => Object.entries(ME.roles).map(([k, n]) => `<option value="${k}" ${k === v ? 'selected' : ''}>${n}</option>`).join('');
  $('#view').innerHTML = `${admin ? `<section class="card"><h2>帳號</h2><div class="scroll"><table class="stack"><thead><tr><th scope="col">帳號</th><th scope="col">權限</th><th scope="col">狀態</th><th scope="col">到期日</th><th scope="col">建立時間</th><th scope="col">動作</th></tr></thead><tbody id="users"></tbody></table></div><p role="status" id="u-msg"></p>
  <ul class="muted" style="margin:0;padding-left:20px"><li>管理者：全部功能，也能管理帳號和還原設定。</li><li>工程人員：其他功能都能用，包含數值修正；不能用設定精靈和系統設定。</li><li>檢視者：總覽、歷史趨勢、用電分析、匯出。看不到用電預測、異常迴路、資料品質、數值修正、告警與備份、點位與通訊、點交總表、設定紀錄，適合給業主。</li></ul></section>` : ''}
  <div class="row">${admin ? `<section class="card half"><h2>新增帳號</h2><form class="form tools" id="u-new" style="align-items:stretch"><label>帳號<input name="name" autocomplete="off" maxlength="40" required></label><label>權限<select name="role">${roles('viewer')}</select></label><label>到期日（選填，用到那天結束）<input type="date" name="until"></label>${NEW_PW()}<button type="submit" class="main">新增</button><p role="status"></p></form></section>` : ''}
  <section class="card half"><h2>更換我的密碼</h2><form class="form tools" id="u-pw" style="align-items:stretch"><label>目前的密碼<input type="password" name="old" autocomplete="current-password" required></label>${NEW_PW()}<button type="submit" class="main">更換密碼</button><p role="status"></p></form></section></div>
  ${admin ? `<section class="card" id="u-log"><h2>登入和帳號紀錄</h2><p class="muted" id="ul-note">保留最近 400 天，最多 20,000 筆，超過會自動刪除最舊的。</p>
  <form class="tools" id="ul-f"><label>帳號<input name="target" id="ul-who" placeholder="篩選帳號" autocomplete="off"></label><label class="check"><input type="checkbox" id="ul-fail">只看失敗</label><button type="submit">篩選</button></form>
  <div class="scroll"><table class="stack"><thead><tr><th scope="col">時間</th><th scope="col">動作</th><th scope="col">帳號</th><th scope="col">誰做的</th><th scope="col">來源位址</th><th scope="col">說明</th></tr></thead><tbody id="ul-rows"></tbody></table></div>
  <div class="tools" id="ul-more" style="margin-top:8px"></div></section>` : ''}`;
  onSubmit($('#u-pw'), async (d) => { twice(d); await post('password', {old: d.old, new: d.password}); return '已更換，其他裝置要重新登入'; });
  if (!admin) return;
  const say = (t, c) => { $('#u-msg').textContent = t; $('#u-msg').className = c; };
  let logOffset = 0, logItems = [];
  const loadLog = async (reset = true) => {
    if (reset) { logOffset = 0; logItems = []; }
    const q = new URLSearchParams({target: $('#ul-who').value.trim(), only_fail: $('#ul-fail').checked ? 'true' : 'false', offset: String(logOffset), limit: '50'});
    const r = await api('users/log?' + q.toString());
    if (!alive()) return;
    $('#ul-note').textContent = `保留最近 ${r.keep_days} 天，最多 ${nf(r.keep_max)} 筆，超過會自動刪除最舊的。共 ${nf(r.total)} 筆符合。`;
    logItems = logItems.concat(r.items);
    logOffset = logItems.length;
    $('#ul-rows').innerHTML = logItems.length ? logItems.map((x) => {
      const fail = x.kind === 'login_fail' || x.kind === 'blocked';
      const note = (x.note || '') + (x.count > 1 ? `${x.note ? '，' : ''}5 分鐘內共 ${x.count} 次` : '');
      return `<tr><td data-label="時間">${toDate(x.ts).slice(0, 4)}/${when(x.ts)}</td><td data-label="動作" class="${fail ? 'warn-t' : ''}">${esc(x.kind_name)}</td><td data-label="帳號">${esc(x.target || '—')}</td><td data-label="誰做的">${esc(x.who || '—')}</td><td data-label="來源位址">${esc(x.ip || '—')}</td><td data-label="說明">${esc(note || '—')}</td></tr>`;
    }).join('') : '<tr><td colspan="6" class="muted">目前沒有紀錄</td></tr>';
    $('#ul-more').innerHTML = r.has_more ? '<button type="button" id="ul-next">顯示更多（再載入 50 筆）</button>' : '';
    if ($('#ul-next')) $('#ul-next').onclick = () => loadLog(false);
  };
  const draw = (l) => {
    $('#users').innerHTML = l.map((u) => {
      const me = u.name === ME.user.name, bad = u.status !== 'ok';
      return `<tr data-u="${esc(u.name)}" data-off="${u.off ? '1' : ''}" data-until="${esc(u.until || '')}"><th scope="row">${esc(u.name)}${me ? ' <span class="muted">（你）</span>' : ''}</th><td><select aria-label="${esc(u.name)} 的權限" ${me ? 'disabled' : ''}>${roles(u.role)}</select></td><td class="${bad ? 'warn-t' : ''}">${esc(u.status_name)}</td><td>${esc(u.until || '—')}</td><td>${esc(u.created)}</td><td>${me ? '' : `<div class="seg"><button type="button" data-a="toggle">${u.off || u.status === 'expired' ? '啟用' : '停用'}</button><button type="button" data-a="until">到期日</button><button type="button" data-a="pw">重設密碼</button><button type="button" data-a="del">刪除</button></div>`}</td></tr>`;
    }).join('');
    $('#users').querySelectorAll('tr').forEach((tr) => {
      const name = tr.dataset.u, act = async (path, body, ok) => { try { draw(await post(path, body)); say(ok, 'good'); loadLog(true); } catch (e) { draw(l); say(e.message, 'bad-t'); } };
      tr.querySelector('select').onchange = (e) => act('users/update', {name, role: e.target.value}, `已把「${name}」改為${ME.roles[e.target.value]}`);
      tr.querySelectorAll('button').forEach((b) => b.onclick = () => {
        const box = b.closest('td'), a = b.dataset.a;
        if (a === 'del') {
          box.innerHTML = `<div class="seg"><button type="button">確定刪除「${esc(name)}」</button><button type="button">取消</button></div>`;
          const [y, n] = box.querySelectorAll('button');
          y.onclick = () => act('users/remove', {name}, `已刪除「${name}」`); n.onclick = () => draw(l); n.focus();
        } else if (a === 'toggle') {
          const isOff = tr.dataset.off === '1' || b.textContent === '啟用';
          act('users/update', {name, off: !isOff}, isOff ? `已啟用「${name}」，請對方重新登入` : `已停用「${name}」，對方原本的登入已失效`);
        } else if (a === 'until') {
          box.innerHTML = `<form class="seg"><input type="date" aria-label="${esc(name)} 的到期日" value="${esc(tr.dataset.until)}"><button type="submit">儲存</button><button type="button" data-clear="1">清除</button><button type="button">取消</button></form>`;
          box.querySelector('form').onsubmit = (e) => { e.preventDefault(); const v = box.querySelector('input').value; act('users/update', {name, until: v || null}, v ? `已設定「${name}」用到 ${v} 為止` : `已清除「${name}」的到期日`); };
          box.querySelector('[data-clear]').onclick = () => act('users/update', {name, until: null}, `已清除「${name}」的到期日`);
          box.querySelectorAll('[type=button]')[1].onclick = () => draw(l);
          box.querySelector('input').focus();
        } else {
          box.innerHTML = `<form class="seg"><input type="password" aria-label="${esc(name)} 的新密碼" placeholder="新密碼" autocomplete="new-password" minlength="${ME.min_password}" required><button type="submit">儲存</button><button type="button">取消</button></form>`;
          box.querySelector('form').onsubmit = (e) => { e.preventDefault(); act('users/update', {name, password: box.querySelector('input').value}, `已重設「${name}」的密碼`); };
          box.querySelector('[type=button]').onclick = () => draw(l); box.querySelector('input').focus();
        }
      });
    });
  };
  draw(list);
  loadLog(true);
  $('#ul-f').onsubmit = (e) => { e.preventDefault(); loadLog(true); };
  $('#ul-fail').onchange = () => loadLog(true);
  onSubmit($('#u-new'), async (d) => { twice(d); draw(await post('users', {name: d.name, password: d.password, role: d.role, until: d.until || null})); loadLog(true); return `已新增「${d.name}」`; });
}
PAGES.account = ['帳號', accountPage, 0];
