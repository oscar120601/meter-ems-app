'use strict';
// 告警與備份
const howLong = (s) => s < 3600 ? `${Math.max(1, Math.round(s / 60))} 分鐘` : s < 172800 ? `${nf(s / 3600, 1)} 小時` : `${nf(s / 86400, 1)} 天`;
// 管理者直接連到設定的地方，其他人照舊寫看哪裡
const toSet = (text) => allowed('config') && !SITE.demo ? '請到<a href="#config/notice">系統設定</a>設定' : text;
async function alertsPage(alive) {
  const r = await api('alerts');
  if (!alive()) return;
  $('#subtitle').textContent = stamp(r.now) + ' 更新';
  const now = r.alerts.filter((a) => !a.to), past = r.alerts.filter((a) => a.to), d = r.demand, b = r.backup, R = r.rules, H = r.heartbeat;
  const row = (a) => `<tr><td><span class="tag ${a.level}">${LEVEL[a.level][1]} ${esc(a.title)}</span></td><td class="wrap">${esc(a.detail)}</td><td>${md(a.from)} ${hm(a.from)}</td><td>${a.to ? `${md(a.to)} ${hm(a.to)}` : '<span class="bad-t">還沒恢復</span>'}</td><td>${howLong((a.to || r.now) - a.from)}</td><td>${a.sent.length ? esc(a.sent.join('、')) : '<span class="muted">—</span>'}</td></tr>`;
  const table = (l) => `<div class="scroll"><table class="stack"><thead><tr><th scope="col">狀況</th><th scope="col">說明</th><th scope="col">開始</th><th scope="col">恢復</th><th scope="col">持續</th><th scope="col">已通知</th></tr></thead><tbody>${l.map(row).join('')}</tbody></table></div>`;
  const ratio = d ? d.predict_kw / d.limit_kw : null, last = b && b.files[0], size = (n) => n < 1e9 ? `${nf(n / 1e6, 1)} MB` : `${nf(n / 1e9, 1)} GB`;
  $('#view').innerHTML = `<div class="row"><div class="card tile"><span class="muted">發生中的告警</span><b class="${now.length ? 'bad-t' : 'good'}">${now.length} <small>則</small></b><span class="muted">最近 ${r.days} 天共 ${r.alerts.length} 則</span></div>
  <div class="card tile"><span class="muted">這 15 分鐘預估需量</span><b class="${ratio >= 1 ? 'bad-t' : ratio >= R.contract_ratio ? 'warn-t' : ''}">${d ? nf(d.predict_kw) : '—'} <small>kW</small></b><span class="muted">${d ? `契約容量 ${nf(d.limit_kw)} kW 的 ${nf(ratio * 100)}%` : R.contract_kw ? '還沒有功率資料' : '沒有設定契約容量'}</span></div>
  <div class="card tile"><span class="muted">最近一次備份</span><b>${last ? md(last.time) + ' ' + hm(last.time) : '—'}</b><span class="${b && b.error ? 'bad-t' : 'muted'}">${!b || !b.enabled ? (SITE.demo ? '試用模式不備份' : '沒有啟用自動備份') : b.error ? '備份失敗' : b.running ? '備份中…' : `每天 ${b.hour} 點，保留 ${b.keep} 份`}</span></div></div>
  <section class="card"><h2>發生中</h2>${now.length ? table(now) : '<p class="empty">目前沒有告警</p>'}</section>
  <section class="card"><h2>通知設定</h2>${r.channels.length ? `<ul class="list">${r.channels.map((c) => `<li><span class="${c.error ? 'bad-t' : 'good'}">${c.error ? '送不出去' : '已設定'}</span><div>${esc(c.name)}，${c.to} 個對象${c.error ? `<br><span class="bad-t">${esc(c.error)}，會自動重試</span>` : ''}</div><span class="muted">${c.last_ok ? '上次送出 ' + stamp(c.last_ok) : '啟動後還沒送過'}</span></li>`).join('')}</ul>` : '<p class="warn-t">還沒有設定 Email 或 LINE，告警只會顯示在這一頁。' + toSet('設定方法見 README 的「告警」') + '。</p>'}
  <p class="muted">會通知的狀況：設備或線路斷線超過 ${nf(R.offline_min)} 分鐘${R.contract_kw ? `、預估需量到契約容量的 ${nf(R.contract_ratio * 100)}%、已經超約` : ''}、硬碟剩不到 ${R.disk_free_gb} GB、備份失敗${R.custom ? `，以及 ${R.custom} 條自訂上下限` : ''}。${H ? '' : '這台主機關機或斷網時無法通知，要等恢復後才會補發；想當下就知道，' + toSet('見 README 的「停擺通知」') + '。'}</p>${H ? `<p class="${H.error ? 'bad-t' : 'muted'}">外部監看：${H.error ? esc(H.error) : `每 ${nf(H.every_min)} 分鐘報平安，${H.last_ok ? '上次 ' + stamp(H.last_ok) : '啟動後還沒成功過'}`}</p>` : ''}</section>
  ${b && b.enabled ? `<section class="card"><h2>備份</h2>${b.error ? `<p class="bad-t">${esc(b.error)}</p>` : ''}${b.same_disk ? '<p class="warn-t">備份和資料在同一顆硬碟，硬碟壞掉會一起不見。建議把 backup 的 dir 改到 NAS 或外接硬碟。</p>' : ''}<p class="muted">位置：${esc(b.folder)}。${b.raw ? '包含原始讀值。' : '包含所有 15 分鐘資料，不含更細的原始讀值。'}</p>${b.files.length ? `<div class="scroll"><table><thead><tr><th scope="col">日期</th><th scope="col">完成時間</th><th scope="col" class="num">大小</th></tr></thead><tbody>${b.files.slice(0, 14).map((f) => `<tr><th scope="row">${esc(f.name)}</th><td>${stamp(f.time)}</td><td class="num">${size(f.bytes)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="empty">還沒有備份</p>'}</section>` : ''}
  <section class="card"><h2>最近 ${r.days} 天已恢復的</h2>${past.length ? table(past) : '<p class="empty">沒有紀錄</p>'}</section>`;
}
PAGES.alerts = ['告警與備份', alertsPage, 15000];
