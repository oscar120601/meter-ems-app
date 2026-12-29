'use strict';
// 用電分析的「空調效率」分頁
const C = {plant: '', days: 14};
async function coolTab(alive) {
  $('#out').innerHTML = '<p class="empty">計算中…</p>'; clearPlots();
  let d;
  try { d = await api(`chiller?plant=${encodeURIComponent(C.plant)}&days=${C.days}`); } catch (e) { if (alive()) showErr($('#out'), e); return; }
  if (!alive()) return;
  const r = d.report;
  if (!r) { $('#out').innerHTML = '<section class="card"><h2>還沒有設定冰水系統</h2><p>要有冰水主機的用電、水流量、出水溫度和回水溫度，才能算 kW/RT 和 COP。</p><p class="muted">在案場設定檔加上 chillers，寫法見 README 的「空調效率」。</p></section>'; return; }
  $('#form').innerHTML = `<section class="card"><form class="tools">${d.plants.length > 1 ? `<label>冰水系統<select name="plant">${d.plants.map((p) => `<option value="${esc(p.id)}" ${p.id === r.id ? 'selected' : ''}>${esc(p.name)}</option>`).join('')}</select></label>` : ''}<label>期間<select name="days">${[1, 7, 14, 30, 90, 365].map((n) => `<option value="${n}" ${n === C.days ? 'selected' : ''}>${n === 1 ? '今天' : `最近 ${n} 天`}</option>`).join('')}</select></label>${r.total ? `<a class="btn" style="margin-left:auto" href="api/report/chiller?plant=${encodeURIComponent(r.id)}&days=${C.days}">下載 Excel</a>` : ''}</form></section>`;
  $('#form form').onchange = (e) => { const f = e.currentTarget; if (f.plant) C.plant = f.plant.value; C.days = +f.days.value; go(); };
  $('#subtitle').textContent = `${r.name}，每 15 分鐘計算一次`;
  const m = r.total, notes = r.warnings.length ? `<section class="card"><h2>看結果前要注意</h2><ul style="margin:0;padding-left:20px">${r.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></section>` : '';
  if (!m) { $('#out').innerHTML = notes || '<section class="card"><p class="empty">這段期間主機沒有運轉</p></section>'; return; }
  const over = r.target && m.kw_rt > r.target, pct = r.target ? Math.abs(m.kw_rt / r.target - 1) * 100 : 0, lowShare = r.low_dt_h == null ? 0 : r.low_dt_h / (r.bins.reduce((s, b) => s + b.hours, 0) || 1);
  const worst = Math.max(...r.bins.map((b) => b.kw_rt));
  $('#out').innerHTML = `<div class="row"><section class="card hero"><span class="muted">主機效率，越低越省電</span><b class="${over ? 'warn-t' : ''}">${nf(m.kw_rt, 2)} <small>kW/RT</small></b><span class="muted">COP ${nf(m.cop, 1)}${r.target ? pct < 1 ? `，和目標 ${nf(r.target, 2)} 相同` : `，比目標 ${nf(r.target, 2)} ${over ? '差' : '好'} ${nf(pct)}%` : ''}${r.has_aux ? `，含水泵和水塔 ${nf(m.system_kw_rt, 2)} kW/RT` : ''}</span></section>
  <div class="card tile"><span class="muted">主機用電</span><b>${kwh(m.kwh)} <small>kWh</small></b><span class="muted">產生 ${kwh(m.rth)} RTh 的冷凍能力</span></div>
  <div class="card tile"><span class="muted">運轉時數</span><b>${nf(r.run_h, 0)} <small>小時</small></b><span class="muted">平均負載 ${nf(r.load * 100)}%${r.rated_rt ? '' : '（以期間最高值計算）'}</span></div>
  ${r.dt_c == null ? '' : `<div class="card tile"><span class="muted">平均冰水溫差</span><b class="${lowShare > .3 ? 'warn-t' : ''}">${nf(r.dt_c, 1)} <small>°C</small></b><span class="muted">低於 ${nf(r.low_dt_c, 1)}°C 有 ${nf(r.low_dt_h, 0)} 小時（${nf(lowShare * 100)}%）</span></div>`}
  ${r.saving_kwh == null ? '' : `<div class="card tile"><span class="muted">達到目標可省</span><b>${kwh(r.saving_kwh)} <small>kWh</small></b><span class="muted">${r.saving_kwh > 0 ? `約主機用電的 ${nf(r.saving_kwh / m.kwh * 100)}%` : '已經達到目標'}</span></div>`}</div>
  ${notes}
  <section class="card"><h2>主機效率變化（kW/RT）</h2><div id="c-eff"></div><h2>冷凍負載（RT）</h2><div id="c-rt"></div></section>
  <section class="card"><h2>不同負載下的效率</h2><p class="muted">負載低時每冷凍噸比較耗電是正常現象。低負載時數很多時，可以檢查是否開太多台、主機是否過大。</p><div class="scroll"><table><thead><tr><th scope="col">負載率</th><th scope="col" style="width:40%">kW/RT</th><th scope="col" class="num">運轉時數</th><th scope="col" class="num">用電 kWh</th><th scope="col" class="num">COP</th></tr></thead><tbody>${r.bins.map((b) => `<tr><th scope="row">${b.lo === 90 ? '90% 以上' : `${b.lo}–${b.lo + 10}%`}</th><td><div style="display:flex;align-items:center;gap:10px;min-width:160px"><i style="display:block;height:12px;border-radius:0 4px 4px 0;background:var(--c1);width:${b.kw_rt / worst * 75}%"></i><span>${nf(b.kw_rt, 2)}</span></div></td><td class="num">${nf(b.hours, 1)}</td><td class="num">${kwh(b.kwh)}</td><td class="num">${nf(b.cop, 1)}</td></tr>`).join('')}</tbody></table></div></section>
  ${lowShare > .3 ? '<section class="card"><h2>溫差偏低，建議先查</h2><p>溫差低表示送出去的冰水沒有充分用掉，水泵要多送水，主機也可能提早加開。常見原因是空調箱閥門開太大或關不緊、旁通閥漏水、盤管髒，或水泵流量設定過高。</p></section>' : ''}
  <p class="muted">冷凍能力由水流量和溫差計算。停機待機時段的 ${kwh(r.idle_kwh)} kWh 不列入效率。</p>`;
  const [t1, [eff]] = align([r.series.map((p) => [p[0], p[1]])], r.bucket), [t2, [rt]] = align([r.series.map((p) => [p[0], p[2]])], r.bucket), daily = r.bucket >= 86400;
  chart($('#c-eff'), () => ({times: t1, unit: 'kW/RT', digits: 2, height: 230, sync: 'cool', daily, refLine: r.target ? {value: r.target, label: `目標 ${nf(r.target, 2)}`} : null, series: [{name: '主機效率', values: eff, color: Theme.chart().c1}]}));
  chart($('#c-rt'), () => ({times: t2, unit: 'RT', digits: 1, height: 200, sync: 'cool', daily, refLine: r.rated_rt ? {value: r.rated_rt, label: `額定 ${nf(r.rated_rt)} RT`} : null, series: [{name: '冷凍負載', values: rt, color: Theme.chart().c2}]}));
}
