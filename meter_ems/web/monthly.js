'use strict';
// 用電月報：先在畫面上看重點、寫說明，再下載 PDF
const MR = {month: '', msg: null, mail: null, ask: false};
// 自動寄給業主的狀態，只有自己人看得到
function mailCard(m, r) {
  if (!m.enabled) return `<section class="card"><h2>自動寄給業主</h2><p class="muted" style="margin:0">還沒啟用。啟用後每個月會自動把上個月的月報寄出去。${toSet('在 site.yaml 加上 monthly_mail，寫法見使用說明的「用電月報」')}。</p></section>`;
  const n = m.next, before = m.log.filter((x) => x.month === r.month), to = m.to.map(esc).join('、');
  return `<section class="card" id="mr-mail"><div><h2>自動寄給業主</h2><p class="muted">每個月 ${m.day} 號 ${p2(m.hour)}:00 寄上個月的月報給 ${to}。資料完整率低於 ${nf(m.min_complete * 100)}% 會先不寄，改發告警請你確認。</p></div>
  ${m.problem ? `<p class="warn-t" style="margin:0">⚠ ${esc(m.problem)}</p>` : m.demo ? '' : `<p style="margin:0">下一次：${when(n.at)} 寄 ${ym(n.month)} 的月報</p>`}
  <div class="tools">${MR.ask ? `<button type="button" class="main" data-mail="all">確定寄出</button><button type="button" id="mr-no">取消</button><span>會把 ${ym(r.month)} 的月報寄給 ${to}${before.length ? '，這個月已經寄過' : ''}。</span>` : `<button type="button" data-mail="me">先寄給自己看</button><button type="button" id="mr-ask" ${r.done ? '' : 'disabled'}>寄給業主</button><span class="muted">${r.done ? `先寄給自己會寄到 ${m.me.map(esc).join('、')}` : '這個月還沒結束，只能先寄給自己看'}</span>`}</div>
  <p role="status" class="${MR.mail ? MR.mail[1] : ''}" id="mr-s">${MR.mail ? esc(MR.mail[0]) : ''}</p>
  ${m.log.length ? `<div class="scroll"><table class="stack"><thead><tr><th scope="col">月份</th><th scope="col">寄出時間</th><th scope="col">寄的人</th><th scope="col">收件人</th></tr></thead><tbody>${m.log.slice(0, 12).map((x) => `<tr><th scope="row">${ym(x.month)}</th><td>${toDate(x.made).slice(0, 4)}/${when(x.made)}</td><td>${esc(x.who)}</td><td class="wrap">${esc(x.to)}${x.note ? `<br><span class="warn-t">${esc(x.note)}</span>` : ''}</td></tr>`).join('')}</tbody></table></div>` : ''}</section>`;
}
async function monthlyPage(alive) {
  const r = await api('monthly' + (MR.month ? `?month=${MR.month}` : ''));
  const mail = canEdit() ? await api('monthly/mail') : null;
  if (!alive()) return;
  MR.month = r.month;
  const d = r.demand, c = r.cost, qa = r.quality, p = r.prev, eui = r.eui, edit = canEdit(), full = (v) => v == null ? '—' : v >= 1 ? '100%' : nf(Math.min(v, .999) * 100, 1) + '%', href = `api/report/monthly?month=${r.month}`;
  const tile = (n, v, u, s, warn) => `<div class="card tile"><span class="muted">${n}</span><b class="${warn ? 'warn-t' : ''}">${v} <small>${u}</small></b><span class="muted">${s}</span></div>`;
  const euiArea = (v) => nf(v, v % 1 ? 2 : 0);
  const euiSub = (e) => e.note === 'missing' ? `總用電有電表缺資料（${esc(e.missing.slice(0, 2).join('、'))}${e.missing.length > 2 ? ' 等' : ''}）`
    : `面積 ${euiArea(e.floor_m2)} m²${e.note === 'partial' ? '，到目前為止' : e.note === 'from_day' ? `，從 ${e.start_day} 日開始` : ''}`;
  const euiLine = (e) => e.rolling12 != null
    ? `<section class="card" id="mr-eui12"><p style="margin:0">最近 12 個月每平方公尺用電：<b>${nf(e.rolling12, 2)} kWh/m²</b><span class="muted">（${esc(e.from_ym)}–${esc(e.to_ym)}，面積 ${euiArea(e.floor_m2)} m²）</span></p></section>`
    : `<section class="card" id="mr-eui12"><p class="muted" style="margin:0">最近 12 個月每平方公尺用電：要連續 12 個月資料完整才能計算，目前有 ${e.complete_months} 個月</p></section>`;
  $('#subtitle').textContent = `${ym(r.month)}${r.done ? '' : '，這個月還沒結束'}`;
  $('#view').innerHTML = `<div class="tools"><label>月份<select id="mr-m">${r.months.map((m) => `<option value="${m.month}" ${m.month === r.month ? 'selected' : ''}>${ym(m.month)}${m.done ? m.whole ? '' : '（資料不滿一個月）' : '（還沒結束）'}</option>`).join('')}</select></label>
  <a class="btn" style="margin-left:auto" target="_blank" rel="noopener" href="${href}&inline=1">開啟 PDF</a><a class="btn main" href="${href}">下載 PDF</a></div>
  <div class="row"><section class="card hero"><span class="muted">用電量</span><b>${nf(r.kwh)} <small>kWh</small></b><span class="muted">平均每天 ${nf(r.per_day)} kWh${p ? `，比上個月${Math.abs(p.change) < .005 ? '持平' : (p.change > 0 ? '多 ' : '少 ') + nf(Math.abs(p.change) * 100, 1) + '%'}` : ''}</span></section>
  ${d ? tile('最高需量', nf(d.kw), 'kW', `${md(d.at)} ${hm(d.at)}${d.ratio ? `，契約容量的 ${nf(d.ratio * 100)}%` : ''}`, d.over_count) : ''}${c ? tile('電費試算', nf(c.total), '元', '以台電帳單為準') : ''}
  ${eui ? tile('每平方公尺用電', eui.month == null ? '—' : nf(eui.month, 2), eui.month == null ? '' : 'kWh/m²', euiSub(eui), eui.note === 'missing') : ''}
  ${tile('碳排放量', nf(r.co2_kg / 1000, 2), '公噸', `每度 ${r.carbon_factor} 公斤`)}${tile('資料完整率', full(qa.rate), '', `${qa.circuits} 個電表平均${qa.low.length ? `，${qa.low.length} 個低於 95%` : ''}`, qa.rate != null && qa.rate < .95)}</div>
  ${eui ? euiLine(eui) : ''}
  <section class="card"><h2>本月重點</h2><p class="muted">依數據自動產生，會印在 PDF 第一頁。</p><ul style="margin:0;padding-left:20px">${r.points.map((x) => `<li class="${x.warn ? 'warn-t' : ''}">${esc(x.text)}</li>`).join('')}</ul></section>
  ${edit ? `<section class="card"><form id="mr-f" class="form"><h2>說明與建議</h2><label class="field" for="mr-n"><span class="muted">給業主看的話，例如用電變化的原因、下個月的建議。會印在 PDF 第一頁，沒寫就不會出現這一段。</span></label><textarea id="mr-n" name="text" rows="5" maxlength="1000">${esc(r.note.text)}</textarea>
  <div class="tools"><button type="submit" class="main">儲存說明</button><span class="muted">${r.note.made ? `${esc(r.note.who)} ${stamp(r.note.made)} 儲存` : ''}</span></div><p role="status" class="${MR.msg ? MR.msg[1] : ''}">${MR.msg ? esc(MR.msg[0]) : ''}</p></form></section>` : r.note.text ? `<section class="card"><h2>說明與建議</h2><p style="white-space:pre-wrap;margin:0">${esc(r.note.text)}</p></section>` : ''}
  ${mail ? mailCard(mail, r) : ''}
  <section class="card"><h2>PDF 裡還有什麼</h2><p class="muted" style="margin:0">每天用電量、用電類別與位置、用電最多的迴路、每天最高需量${c ? '、電費明細' : ''}${r.chillers.length ? '、空調主機效率' : ''}${r.events.length ? '、這個月的事件' : ''}，以及各電表的資料完整率。${c ? '' : '設定電價種類和契約容量後，會多一節電費試算。'}</p></section>`;
  MR.msg = MR.mail = null;
  $('#mr-m').onchange = (e) => { MR.month = e.target.value; MR.ask = false; go(); };
  if ($('#mr-ask')) $('#mr-ask').onclick = () => { MR.ask = true; go(); };
  if ($('#mr-no')) $('#mr-no').onclick = () => { MR.ask = false; go(); };
  document.querySelectorAll('[data-mail]').forEach((b) => b.onclick = async () => {
    document.querySelectorAll('#mr-mail button').forEach((x) => { x.disabled = true; }); $('#mr-s').className = 'muted'; $('#mr-s').textContent = '正在產生 PDF 並寄出';
    try { const x = await post('monthly/mail', {month: r.month, only_me: b.dataset.mail === 'me'}); MR.mail = x.note ? [`已寄出，但${x.note}`, 'warn-t'] : [`已寄給 ${x.to.join('、')}`, 'good']; } catch (e) { MR.mail = [e.message, 'bad-t']; }
    MR.ask = false; go();
  });
  if (edit) onSubmit($('#mr-f'), async (x) => { await post('monthly/note', {month: r.month, text: x.text}); MR.msg = ['已儲存，重新下載 PDF 就會看到', 'good']; setTimeout(go, 0); });
}
PAGES.monthly = ['用電月報', monthlyPage, 0];
