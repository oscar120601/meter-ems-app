'use strict';
// 用電預測：接下來每天的用電、最高需量，和整個月會用多少
const FC = {key: 'total'};
const FC_LEVEL = {low: ['參考就好', 'warn-t'], mid: ['大致可用', ''], good: ['可信度較高', 'good']};
const fcPct = (v) => nf(v * 100, v < .1 ? 1 : 0) + '%';
const fcDay = (t) => `${md(t)}（${'日一二三四五六'[local(t).getUTCDay()]}）`;
function fcWeather(w) {
  if (!w.on) return ME && ME.role !== 'admin' ? '' : '<p class="muted">想讓預測跟著天氣調整？到「設定精靈」的「案場」填室外溫度計和縣市。</p>';
  const text = w.days > 0 ? `接下來 ${w.days} 天已依氣溫預報調整。平均誤差估計 ${fcPct(w.error)}，不看氣溫是 ${fcPct(w.plain)}；兩者都是回頭驗證的結果，前者已加上氣溫預報本身的誤差。` : w.days < 0 ? '已依最近 3 天的氣溫調整。設定縣市和氣象署授權碼後，還能跟著一週預報調整。' : `目前沒有用氣溫調整：${w.why || '沒有明顯比較準'}。`;
  return `<section class="card"><h2>天氣的影響</h2><p style="margin:0">${esc(text)}</p>${w.text ? `<p class="muted" style="margin:0">${esc(w.text)}。</p>` : ''}${w.problem ? `<p class="warn-t" style="margin:0">${esc(w.problem)}</p>` : ''}${Object.keys(w.temps).length || w.days > 0 ? '<p class="muted" style="margin:0">氣溫預報來源：交通部中央氣象署開放資料。</p>' : ''}</section>`;
}
async function forecastPage(alive) {
  const r = await api('forecast?key=' + encodeURIComponent(FC.key));
  if (!alive()) return;
  clearPlots();
  $('#subtitle').textContent = '用過去同類型的日子推估，每 15 分鐘更新';
  const m = r.month_kwh, k = r.month_kw, c = r.cost, tile = (n, v, u, s, cls = '') => `<div class="card tile"><span class="muted">${n}</span><b class="${cls}">${v} <small>${u}</small></b><span class="muted">${s}</span></div>`;
  const head = `<div class="tools"><label>對象<select id="fc-k">${sourceOptions(FC.key)}</select></label>${r.ready ? `<a class="btn" style="margin-left:auto" href="api/report/forecast?key=${encodeURIComponent(FC.key)}">下載 Excel</a>` : ''}</div>`;
  const wire = () => { $('#fc-k').onchange = (e) => { FC.key = e.target.value; go(); }; };
  if (!r.ready) {
    $('#view').innerHTML = `${head}<section class="card"><h2>資料還不夠</h2><p>${esc(r.why)}。</p><p class="muted">資料愈多愈準，滿兩個月後比較看得出規律。</p></section>`;
    return wire();
  }
  const risk = r.days.filter((d) => d.risk), over = k && k.contract_kw && k.hi > k.contract_kw, [lv, lc] = FC_LEVEL[r.level];
  $('#view').innerHTML = `${head}<div class="row"><section class="card hero"><span class="muted">${ym(r.month)} 整月用電預估</span><b>${kwh(m.total)} <small>kWh</small></b><span class="muted">範圍 ${kwh(m.lo)} 到 ${kwh(m.hi)}，到現在已用 ${kwh(m.so_far)}${m.prev ? `，上個月 ${kwh(m.prev)}` : ''}</span></section>
  ${c ? tile('整月電費概估', yuan(c.total), '元', `範圍 ${yuan(c.lo)} 到 ${yuan(c.hi)}`) : ''}
  ${k ? tile('這個月最高需量', nf(k.likely), 'kW', `可能到 ${nf(k.hi)} kW${k.contract_kw ? `，契約容量 ${nf(k.contract_kw)} kW` : ''}`, over ? 'warn-t' : '') : ''}
  ${tile('預測準不準', lv, '', `過去 ${r.checked} 天回頭驗證，平均差 ${fcPct(r.error)}${r.error_kw == null ? '' : `，需量差 ${fcPct(r.error_kw)}`}`, lc)}</div>
  ${risk.length ? `<section class="card"><h2>可能超約的日子</h2><p class="warn-t" style="margin:0">⚠ ${risk.slice(0, 10).map((d) => `${fcDay(d.day)}${d.risk === 'bad' ? '很可能' : '有機會'}到 ${nf(d.risk === 'bad' ? d.kw : d.kw_hi)} kW`).join('、')}${risk.length > 10 ? `，還有 ${risk.length - 10} 天` : ''}。</p><p class="muted" style="margin:0">可以先安排錯開大型設備的啟動時間。</p></section>` : ''}
  ${r.warnings.length ? `<section class="card"><h2>看結果前要注意</h2><ul style="margin:0;padding-left:20px">${r.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></section>` : ''}
  ${fcWeather(r.weather)}
  <section class="card"><div class="head"><h2>每天用電量（kWh）</h2><div class="legend"><span><i class="key" style="background:var(--c1)"></i>實際</span><span><i class="key" style="background:var(--c3)"></i>預測</span><span><i class="key" style="background:var(--c3);opacity:.35"></i>可能範圍</span></div></div><div id="fc-e"></div><p class="muted">今天以前的預測線，是只用前一天為止的資料回頭算的，可以直接看出準不準。</p></section>
  ${k ? '<section class="card"><h2>接下來每天的最高需量（kW）</h2><div id="fc-p"></div></section>' : ''}
  <section class="card"><h2>每日明細</h2><div class="scroll"><table><thead><tr><th scope="col">日期</th><th scope="col">類型</th>${Object.keys(r.weather.temps).length ? '<th scope="col" class="num">平均氣溫</th>' : ''}<th scope="col" class="num">用電 kWh</th><th scope="col" class="num">可能範圍</th>${k ? '<th scope="col" class="num">最高需量 kW</th><th scope="col" class="num">可能到</th>' : ''}</tr></thead><tbody>${r.days.map((d, i) => `<tr><th scope="row">${fcDay(d.day)}${i ? '' : ' 今天'}</th><td>${d.holiday ? '假日' : '上班日'}</td>${Object.keys(r.weather.temps).length ? `<td class="num">${r.weather.temps[d.day] == null ? '—' : nf(r.weather.temps[d.day], 1) + ' °C'}</td>` : ''}<td class="num">${kwh(d.kwh)}</td><td class="num">${kwh(d.lo)}–${kwh(d.hi)}</td>${k ? `<td class="num">${nf(d.kw)}</td><td class="num ${d.risk ? 'warn-t' : ''}">${d.risk ? '⚠ ' : ''}${nf(d.kw_hi)}</td>` : ''}</tr>`).join('')}</tbody></table></div>
  <p class="muted">算法：${esc(r.method)}，從幾種算法裡選回頭驗證誤差最小的。可能範圍是過去的實際誤差，十次大約有八次落在裡面。${r.weather.days ? '' : '沒有考慮天氣，天氣突然變熱或變冷、'}增減設備、活動和臨時停班都會讓實際值不同。${c ? '電費用這個月到目前的平均單價估算，沒有算進之後可能的超約附加費。' : ''}</p></section>`;
  wire();
  const ts = [...r.history.map((d) => d.day), ...r.days.map((d) => d.day)], pad = r.history.map(() => null), none = r.days.map(() => null);
  const band = (th, a, b, hi, lo, pre) => ({series: [...a, {name: '最高可能', values: [...pre, ...r.days.map((d) => d[hi])], color: th.bandStroke, thin: true}, {name: '最低可能', values: [...pre, ...r.days.map((d) => d[lo])], color: th.bandStroke, thin: true}], bands: [{series: [b, b + 1], fill: th.bandFill}]});
  chart($('#fc-e'), () => { const th = Theme.chart(); return {times: ts, unit: 'kWh', digits: 0, daily: true, markX: {t: r.today, label: '今天'}, ...band(th, [{name: '實際', values: [...r.history.map((d) => d.kwh), ...none], color: th.c1}, {name: '預測', values: [...r.history.map((d) => d.guess ?? null), ...r.days.map((d) => d.kwh)], color: th.c3}], 3, 'hi', 'lo', pad)}; });
  if (k) chart($('#fc-p'), () => { const th = Theme.chart(); return {times: r.days.map((d) => d.day), unit: 'kW', digits: 0, daily: true, height: 220, refLine: k.contract_kw ? {value: k.contract_kw, label: `契約容量 ${nf(k.contract_kw)} kW`} : null, ...band(th, [{name: '預測', values: r.days.map((d) => d.kw), color: th.c3}], 2, 'kw_hi', 'kw_lo', [])}; });
}
PAGES.forecast = ['用電預測', forecastPage, 900000];
