'use strict';
// 用電分析的「電費與契約容量」分頁
const M = {plan: '', contract: '', month: ''};
const PART = [['basic', '基本電費', 'var(--c1)'], ['energy', '流動電費', 'var(--c2)'], ['over_cost', '超約附加費', 'var(--c3)']];
const yuan = (v) => v == null ? '—' : nf(v, 0);
const ym = (s) => s.slice(0, 4) + '/' + +s.slice(5);
// 臨時試算才帶電價和契約容量，沒有改的項目各月照自己的設定
const costQs = () => `plan=${encodeURIComponent(M.plan)}` + (M.contract ? `&contract=${M.contract}` : '');
async function costTab(alive) {
  $('#out').innerHTML = '<p class="empty">計算中…</p>'; clearPlots();
  let r;
  try { r = await api('cost?' + costQs()); } catch (e) { if (alive()) showErr($('#out'), e); return; }
  if (!alive()) return;
  const a = r.advice, used = r.contract_kw || (a && a.best_kw);
  $('#form').innerHTML = `<section class="card"><form class="tools"><label>電價<select name="plan">${Object.entries(r.plans).map(([k, n]) => `<option value="${k}" ${k === r.plan ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label><label>經常契約容量（kW）<input type="number" name="contract" min="1" max="1000000" step="1" value="${used ? Math.round(used) : ''}" required></label><button class="main">試算</button></form>${M.plan || M.contract ? `<p class="warn-t">試算中：所有月份都用${[M.plan && r.plans[M.plan], M.contract && `契約容量 ${nf(M.contract)} kW`].filter(Boolean).join('、')}。 <button type="button" class="text" id="cost-own">回到原本的設定</button></p>` : ''}${allowed('config') && !SITE.demo ? '<p class="muted">這裡只是試算。真的改了契約或電價，請到<a href="#config/price">系統設定</a>寫明從哪個月起。</p>' : ''}</section>`;
  $('#form form').onsubmit = (e) => { e.preventDefault(); const p = e.target.plan.value, kw = +e.target.contract.value, own = r.now.contract_kw || (M.contract ? 0 : used);
    M.plan = p === r.now.plan ? '' : p; M.contract = own && kw === Math.round(own) ? '' : kw; go(); };
  if ($('#cost-own')) $('#cost-own').onclick = () => { M.plan = M.contract = ''; go(); };
  $('#subtitle').textContent = r.rates_from ? `單價用台電 ${r.rates_from}起的公告，含營業稅` : '單價依案場設定檔';
  if (!r.months.length) { $('#out').innerHTML = '<section class="card"><p class="empty">還沒有功率資料，收集滿 15 分鐘後就能試算</p></section>'; return; }
  const full = r.months.filter((m) => m.done && m.whole), last = full.at(-1) || r.months.at(-1);
  if (!r.months.some((m) => m.month === M.month)) M.month = last.month;
  const over = r.months.reduce((s, m) => s + m.over_cost, 0), overN = r.months.filter((m) => m.over_cost > 0).length, top = Math.max(...r.months.map((m) => m.basic + m.energy + m.over_cost), 1);
  const notes = [...(a ? a.notes : []), ...r.warnings], diff = a.now_cost == null ? null : a.saved;
  const cmpRow = r.compare.length > 1 ? `<p class="muted">同樣的用電改用其他電價（${a.used.length} 個月合計${r.mixed ? '，都用現在的單價和契約容量' : ''}）：${r.compare.map((c) => `${esc(c.name)} ${yuan(c.total)} 元`).join('、')}。</p>` : '';
  $('#out').innerHTML = `<div class="row"><section class="card hero"><span class="muted">${ym(last.month)} 電費試算${full.length ? '' : '（未滿一個月）'}</span><b>${yuan(last.total)} <small>元</small></b><span class="muted">${kwh(last.kwh)} kWh，平均每度 ${nf(last.per_kwh, 2)} 元</span></section>
  <div class="card tile"><span class="muted">${ym(last.month)} 最高需量</span><b>${nf(last.max_kw, 0)} <small>kW</small></b><span class="muted">${last.max_at ? `${md(last.max_at)} ${hm(last.max_at)}，${esc(r.periods[last.max_period])}` : '沒有完整資料'}</span></div>
  <div class="card tile"><span class="muted">超約附加費（${r.months.length} 個月合計）</span><b class="${over ? 'warn-t' : ''}">${yuan(over)} <small>元</small></b><span class="muted">${overN ? `${overN} 個月超約` : '沒有超約'}</span></div>
  <div class="card tile"><span class="muted">建議經常契約容量</span><b>${nf(a.best_kw)} <small>kW</small></b><span class="muted">${diff == null ? '' : diff < 1 ? '目前的設定已經最省' : `${a.used.length} 個月可省 ${yuan(diff)} 元`}${a.ready ? '' : '，資料還不夠，僅供參考'}</span></div></div>
  ${notes.length ? `<section class="card"><h2>看結果前要注意</h2><ul style="margin:0;padding-left:20px">${notes.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></section>` : ''}
  <section class="card"><div class="head"><h2>每月電費（元）</h2><div class="legend">${PART.map(([, n, c]) => `<span><i class="key" style="background:${c}"></i>${n}</span>`).join('')}</div></div><div class="scroll"><table><thead><tr><th scope="col">月份</th><th scope="col" style="width:34%">組成</th><th scope="col" class="num">合計</th><th scope="col" class="num">基本</th><th scope="col" class="num">流動</th><th scope="col" class="num">超約</th><th scope="col" class="num">功因調整</th><th scope="col" class="num">用電 kWh</th><th scope="col" class="num">最高需量 kW</th><th scope="col"></th></tr></thead><tbody>${r.months.map((m) => `<tr><th scope="row">${ym(m.month)}${m.done && m.whole ? '' : '<br><span class="muted" style="font-weight:400">未滿一個月</span>'}${m.change ? `<br><span class="muted" style="font-weight:400;display:inline-block;max-width:170px;white-space:normal">${m.change_vs ? `和 ${ym(m.change_vs)} 不同：` : '這個月起'}${esc(m.change)}</span>` : ''}${m.coverage < .95 && m.whole ? `<br><span class="warn-t" style="font-weight:400">資料 ${nf(m.coverage * 100)}%</span>` : ''}</th><td><div class="parts" style="min-width:160px">${PART.map(([k, n, c]) => m[k] > 0 ? `<i style="width:${m[k] / top * 100}%;background:${c}" title="${n} ${yuan(m[k])} 元"></i>` : '').join('')}</div></td><td class="num"><b>${yuan(m.total)}</b></td><td class="num">${yuan(m.basic)}</td><td class="num">${yuan(m.energy)}</td><td class="num">${m.over_cost ? `<span class="warn-t">${yuan(m.over_cost)}</span>` : '0'}</td><td class="num">${m.pf == null ? '—' : yuan(m.pf_adjust)}</td><td class="num">${kwh(m.kwh)}</td><td class="num">${nf(m.max_kw, 0)}</td><td><button type="button" class="text" data-month="${m.month}">看明細</button></td></tr>`).join('')}</tbody></table></div>${cmpRow}
  <p class="muted">由電表讀值試算，和台電帳單會有差異，實際金額以帳單為準。功因調整要有總表的無效功率，或在設定檔填平均功率因數才會計算。</p></section>
  <section class="card"><h2>契約容量訂多少最省</h2><p class="muted">用 ${a.used.map(ym).join('、')} 的需量，逐一試算不同契約容量的「基本電費＋超約附加費」。訂太低會被罰，訂太高白付基本電費。${r.mixed ? '每個月都用現在的電價計算，所以和上面各月的金額不同。' : ''}</p><div id="curve"></div><p class="muted">增減契約容量可能有手續、線路費用和期間限制，申請前先向台電區營業處確認。</p></section>
  <div id="month" class="stack"></div>`;
  curve($('#curve'), a, r.contract_kw);
  document.querySelectorAll('[data-month]').forEach((b) => b.onclick = async () => { M.month = b.dataset.month; clearPlots(); await monthDetail(alive, r); $('#month').scrollIntoView({behavior: 'smooth'}); });
  await monthDetail(alive, r);
}
function curve(el, a, now) {
  const W = 900, H = 260, L = 70, R = 34, T0 = 34, B = 34, xs = a.curve.map((p) => p[0]), ys = a.curve.map((p) => p[1]);
  // 縱軸只看最低點附近，否則兩端太高會把谷底壓平
  const lo = Math.min(...ys), hi = Math.min(Math.max(...ys), lo * 1.6), y0 = lo - (hi - lo) * .12, x0 = xs[0], x1 = xs.at(-1);
  const X = (v) => L + (v - x0) / Math.max(1, x1 - x0) * (W - L - R), Y = (v) => T0 + (hi - v) / Math.max(1, hi - y0) * (H - T0 - B);
  const pts = a.curve.filter((p) => p[1] <= hi), at = (kw) => a.curve.reduce((m, p) => Math.abs(p[0] - kw) < Math.abs(m[0] - kw) ? p : m);
  const same = now && Math.abs(now - a.best_kw) < 1, ticks = [...Array(6).keys()].map((i) => Math.round(x0 + (x1 - x0) * i / 5)), rows = [0, 1, 2, 3].map((i) => y0 + (hi - y0) * i / 3);
  const mark = (kw, cost, t, c, up) => cost > hi ? '' : `<circle cx="${X(kw)}" cy="${Y(cost)}" r="6" fill="${c}" stroke="var(--card)" stroke-width="2"/><text x="${X(kw)}" y="${Y(cost) + (up ? -14 : 24)}" text-anchor="${X(kw) > W - 150 ? 'end' : X(kw) < L + 100 ? 'start' : 'middle'}" fill="var(--ink)" font-size="13">${t}</text>`;
  el.innerHTML = `<div class="scroll"><svg viewBox="0 0 ${W} ${H}" style="width:100%;min-width:560px;display:block" role="img" aria-label="契約容量 ${nf(a.best_kw)} kW 時費用最低，${yuan(a.best_cost)} 元">${rows.map((v) => `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="${L - 8}" y="${Y(v) + 4}" text-anchor="end" fill="var(--muted)" font-size="12">${yuan(v)}</text>`).join('')}${ticks.map((v) => `<text x="${X(v)}" y="${H - 10}" text-anchor="middle" fill="var(--muted)" font-size="12">${nf(v)} kW</text>`).join('')}
  <polyline fill="none" stroke="var(--c1)" stroke-width="2" points="${pts.map((p) => X(p[0]).toFixed(1) + ',' + Y(p[1]).toFixed(1)).join(' ')}"/>${now && !same ? mark(now, a.now_cost, `目前 ${nf(now)} kW`, 'var(--muted)', true) : ''}${mark(a.best_kw, a.best_cost, `${same ? '目前就是最省' : '最省'} ${nf(a.best_kw)} kW`, 'var(--good)', false)}<line id="cv" y1="${T0}" y2="${H - B}" stroke="var(--muted)" visibility="hidden"/></svg></div><p id="cv-tip" class="muted" aria-live="polite">移到曲線上看各契約容量的費用</p>`;
  const svg = el.querySelector('svg'), line = el.querySelector('#cv');
  svg.onpointermove = svg.onpointerdown = (e) => { const b = svg.getBoundingClientRect(), p = at(x0 + ((e.clientX - b.left) / b.width * W - L) / (W - L - R) * (x1 - x0));
    line.setAttribute('x1', X(p[0])); line.setAttribute('x2', X(p[0])); line.setAttribute('visibility', 'visible'); $('#cv-tip').textContent = `契約 ${nf(p[0])} kW：${a.used.length} 個月共 ${yuan(p[1])} 元`; };
  svg.onpointerleave = () => line.setAttribute('visibility', 'hidden');
}
async function monthDetail(alive, r) {
  const name = M.month, box = $('#month');
  const m = await api(`cost/month?month=${name}&` + costQs());
  if (!alive() || name !== M.month) return;
  const cats = {}; m.rows.forEach((x) => cats[x.category] = (cats[x.category] || 0) + x.cost);
  const list = Object.entries(cats).sort((a, b) => b[1] - a[1]), top = Math.max(...list.map((x) => x[1]), 1), sum = list.reduce((s, x) => s + x[1], 0) || 1, wt = Math.max(...m.who.map((x) => x.kw), .001), ps = Object.entries(m.periods);
  box.innerHTML = `<section class="card"><div class="head"><h2>${ym(name)} 每天最高需量（kW）</h2><a class="btn" href="api/report/cost?month=${name}&${costQs()}">下載 Excel（含每月電費）</a></div><div id="days"></div>
  <p class="${m.over_count ? 'warn-t' : 'muted'}">${!m.contract_kw ? '沒有設定契約容量，無法判斷超約。' : m.over_count ? `有 ${m.over_days} 天、共 ${m.over_count} 個 15 分鐘超過契約容量。` : '這個月沒有超過契約容量。'}</p>
  ${m.over.length ? `<div class="scroll"><table><thead><tr><th scope="col">超約時間${m.over_count > m.over.length ? `（最多的 ${m.over.length} 個）` : ''}</th><th scope="col">時段</th><th scope="col" class="num">需量 kW</th><th scope="col" class="num">超出 kW</th></tr></thead><tbody>${m.over.slice(0, 10).map((x) => `<tr><td>${md(x.t)} ${hm(x.t)}</td><td>${esc(r.periods[x.period])}</td><td class="num">${nf(x.kw, 1)}</td><td class="num">${nf(x.kw - x.limit, 1)}</td></tr>`).join('')}</tbody></table></div>` : ''}</section>
  <div class="row"><section class="card half"><h2>最高需量那 15 分鐘，誰用最多</h2>${m.max_at ? `<p class="muted">${md(m.max_at)} ${hm(m.max_at)}，總共 ${nf(m.max_kw, 0)} kW</p>` : ''}${m.who.map((x) => `<div class="bar"><div><span>${esc(x.name)}</span><span>${nf(x.kw, 1)} kW</span></div><i style="width:${x.kw / wt * 100}%"></i></div>`).join('') || '<p class="empty">沒有分路資料</p>'}</section>
  <section class="card half"><h2>流動電費花在哪裡</h2>${list.map(([n, v]) => `<div class="bar"><div><span>${esc(n)}</span><span>${yuan(v)} 元 <span class="muted">${nf(v / sum * 100)}%</span></span></div><i style="width:${v / top * 100}%"></i></div>`).join('') || '<p class="empty">沒有分路資料</p>'}</section></div>
  <section class="card"><h2>${ym(name)} 各迴路流動電費</h2><div class="scroll"><table><thead><tr><th scope="col">迴路</th><th scope="col" class="num">流動電費 元</th><th scope="col" class="num">用電 kWh</th>${ps.map(([, n]) => `<th scope="col" class="num">${esc(n)} kWh</th>`).join('')}<th scope="col"></th></tr></thead><tbody>${m.rows.map((x) => `<tr><th scope="row">${esc(x.name)}<br><span class="muted" style="font-weight:400">${esc([x.area, x.category].filter(Boolean).join('・'))}</span></th><td class="num">${yuan(x.cost)}</td><td class="num">${kwh(x.kwh)}</td>${ps.map(([k]) => `<td class="num">${kwh(x.period_kwh[k])}</td>`).join('')}<td><button type="button" class="text" data-see="${esc(x.circuit)}">看趨勢</button></td></tr>`).join('')}</tbody></table></div><p class="muted">不含基本電費和超約附加費。</p></section>`;
  wireTrend(box);
  if (m.days.length) chart($('#days'), () => ({times: m.days.map((d) => d[0]), unit: 'kW', digits: 1, height: 240, daily: true, refLine: m.contract_kw ? {value: m.contract_kw, label: `契約容量 ${nf(m.contract_kw)} kW`} : null, series: [{name: '最高需量', values: m.days.map((d) => d[1]), color: Theme.chart().c1}]}));
}
