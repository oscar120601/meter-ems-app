'use strict';
// 異常迴路、用電分析、匯出資料
const DAY = 86400;
const LEVEL = {bad: ['異常', '⛔'], warn: ['要查看', '⚠'], info: ['提醒', 'ℹ']};
const dayStart = (t) => Math.floor((t + SITE.utc_offset_h * 3600) / DAY) * DAY - SITE.utc_offset_h * 3600;
const toDate = (t) => local(t).toISOString().slice(0, 10);
const fromDate = (s) => Date.parse(s + 'T00:00:00Z') / 1000 - SITE.utc_offset_h * 3600;
const nowS = () => Math.floor(Date.now() / 1000);
const circuitOf = (id) => SITE.circuits.find((c) => c.id === id);
const showErr = (el, e) => { el.innerHTML = `<section class="card"><p class="bad-t">${esc(e.message)}</p></section>`; };
const groupOptions = (sel, onlyPower = false) => sourceOptions(sel, onlyPower);
// 按「看趨勢」：帶著這個迴路跳到歷史趨勢
function seeTrend(id, quantities) {
  if (isGroup(id)) { T.picked = []; toggle(id + ':power_kw'); T.quantity = 'power_kw'; T.by = 'q'; T.filter = ''; location.hash = 'trend'; return; }
  T.picked = []; quantities.filter((q) => circuitOf(id).quantities.includes(q)).forEach((q) => toggle(id + ':' + q));
  if (!T.picked.length) toggle(id + ':' + circuitOf(id).quantities.find((q) => !SITE.quantities[q].counter));
  T.quantity = qOf(T.picked[0].key); T.by = 'q'; T.filter = label(T.picked[0].key); location.hash = 'trend';
}
const wireTrend = (root) => root.querySelectorAll('[data-see]').forEach((b) => b.onclick = () => seeTrend(b.dataset.see, (b.dataset.q || 'power_kw').split(',')));

// ---------------------------------------------------------------- 異常迴路
async function issues(alive) {
  const r = await api('issues');
  if (!alive()) return;
  $('#subtitle').textContent = `檢查 ${r.checked} 個迴路最近一天的讀值，${stamp(r.now)} 更新`;
  const n = (l) => r.issues.filter((x) => x.level === l).length;
  $('#view').innerHTML = `<div class="tools">${Object.entries(LEVEL).map(([k, v]) => `<span class="tag ${k}">${v[1]} ${v[0]} ${n(k)}</span>`).join('')}<a class="btn" style="margin-left:auto" href="api/report/issues">下載查修清單（Excel）</a></div>
  <section class="card">${r.issues.length ? `<div class="scroll"><table class="stack"><thead><tr><th scope="col">程度</th><th scope="col">迴路</th><th scope="col">狀況</th><th scope="col">建議先查</th><th scope="col"></th></tr></thead><tbody>${r.issues.map((x) => `<tr><td><span class="tag ${x.level}">${LEVEL[x.level][1]} ${LEVEL[x.level][0]}</span></td><th scope="row">${esc(x.name)}<br><span class="muted" style="font-weight:400">${esc([x.area, x.where].filter(Boolean).join('，'))}</span></th><td class="wrap"><b>${esc(x.title)}</b><br><span class="muted">${esc(x.detail)}</span></td><td class="wrap">${esc(x.hint)}</td><td>${x.circuit ? `<button type="button" class="text" data-see="${esc(x.circuit)}" data-q="${/相|功率|功因|卡住/.test(x.title) ? 'power_kw,power_a_kw,power_b_kw,power_c_kw,current_a,current_b,current_c' : 'power_kw'}">看趨勢</button>` : ''}</td></tr>`).join('')}</tbody></table></div>` : '<p class="empty">沒有發現異常</p>'}
  <p class="muted">只看最近有負載的 3 小時，線路改好後約 1 小時就會消失。低於 0.5 A 的迴路不判斷接線。這是依讀值推測，改線前請先在現場確認。</p></section>`;
  wireTrend($('#view'));
}

// ---------------------------------------------------------------- 用電分析
const U = {tab: 'idle', days: 14, h0: null, h1: null, heat: 'total', cmp: null, drawHeat: null};
const heatColor = (f) => Theme.heatColor(f);
async function usage(alive) {
  $('#subtitle').textContent = '';
  if (U.h0 == null) [U.h0, U.h1] = SITE.work_hours;
  $('#view').innerHTML = `<div class="seg" role="group" aria-label="分析項目"><button type="button" data-tab="idle">下班與假日用電</button><button type="button" data-tab="cost">電費與契約容量</button><button type="button" data-tab="cool">空調效率</button><button type="button" data-tab="cmp">節能前後比較</button></div><div id="form"></div><div id="out" class="stack"></div>`;
  document.querySelectorAll('[data-tab]').forEach((b) => { b.setAttribute('aria-pressed', b.dataset.tab === U.tab); b.onclick = () => { U.tab = b.dataset.tab; go(); }; });
  await ({idle, cost: costTab, cool: coolTab, cmp}[U.tab])(alive);
}
async function idle(alive) {
  $('#form').innerHTML = `<section class="card"><form class="tools"><label>期間<select name="days">${[7, 14, 30, 60].map((d) => `<option value="${d}" ${d === U.days ? 'selected' : ''}>最近 ${d} 天</option>`).join('')}</select></label><label>上班（點）<input type="number" name="h0" min="0" max="23.5" step="0.5" value="${U.h0}"></label><label>下班（點）<input type="number" name="h1" min="0.5" max="24" step="0.5" value="${U.h1}"></label><button class="main">重新計算</button></form></section>`;
  $('#form form').onsubmit = (e) => { e.preventDefault(); const f = e.target; U.days = +f.days.value; U.h0 = +f.h0.value; U.h1 = +f.h1.value; go(); };
  $('#out').innerHTML = '<p class="empty">計算中…</p>';
  const qs = `days=${U.days}&h0=${U.h0}&h1=${U.h1}`;
  let r;
  try { r = await api('idle?' + qs); } catch (e) { if (alive()) showErr($('#out'), e); return; }
  if (!alive()) return;
  const k = (v) => v == null ? '—' : nf(v, v < 10 ? 2 : 1), flags = r.rows.filter((x) => x.flag).length;
  $('#subtitle').textContent = `${md(r.from)} 到 ${md(r.to - 1)}，其中假日 ${r.holidays} 天`;
  $('#out').innerHTML = `<div class="row"><div class="card tile"><span class="muted">非上班時段用電</span><b>${kwh(r.off_kwh)} <small>kWh</small></b><span class="muted">占全部 ${r.kwh ? nf(r.off_kwh / r.kwh * 100) : '—'}%（平日下班後＋假日）</span></div>
  <div class="card tile"><span class="muted">下班後幾乎沒降的迴路</span><b>${flags} <small>個</small></b><span class="muted">非上班時段平均功率仍有上班時的七成以上</span></div></div>
  <section class="card"><div class="head"><h2>每天各小時的平均功率</h2><label class="field"><span class="muted">看哪一個</span><select id="heat-key">${groupOptions(U.heat)}</select></label></div><div id="heat"></div></section>
  <section class="card"><div class="head"><h2>各迴路排名（非上班時段用電多的在前）</h2><a class="btn" href="api/report/idle?${qs}">下載 Excel</a></div>${r.rows.length ? `<div class="scroll"><table><thead><tr><th scope="col">迴路</th><th scope="col" class="num">非上班用電<br>kWh</th><th scope="col" class="num">占比</th><th scope="col" class="num">上班平均<br>kW</th><th scope="col" class="num">平日下班後<br>kW</th><th scope="col" class="num">假日<br>kW</th><th scope="col" class="num">半夜 0–5 點<br>kW</th><th scope="col">提醒</th><th scope="col"></th></tr></thead><tbody>${r.rows.map((x) => `<tr><th scope="row">${esc(x.name)}<br><span class="muted" style="font-weight:400">${esc([x.area, x.category].filter(Boolean).join('・'))}</span></th><td class="num">${kwh(x.off_kwh)}</td><td class="num">${x.off_share == null ? '—' : nf(x.off_share * 100) + '%'}</td><td class="num">${k(x.work_kw)}</td><td class="num">${k(x.night_kw)}</td><td class="num">${k(x.holiday_kw)}</td><td class="num">${k(x.deep_kw)}</td><td>${x.flag ? '<span class="tag warn">⚠ 下班後幾乎沒降</span>' : ''}${x.coverage < .9 ? `<br><span class="muted">資料只有 ${nf(x.coverage * 100)}%</span>` : ''}</td><td><button type="button" class="text" data-see="${esc(x.circuit)}">看趨勢</button></td></tr>`).join('')}</tbody></table></div>` : '<p class="empty">這段期間沒有完整的一天可以分析</p>'}
  <p class="muted">假日是週六、週日，加上「系統設定」填的假日。冰箱、機房、消防這類本來就要整天運轉的設備不算浪費。</p></section>`;
  wireTrend($('#out'));
  clearPlots();
  plots.push(() => { U.drawHeat = null; });
  onTheme(() => { if (U.drawHeat) U.drawHeat(); });
  $('#heat-key').onchange = (e) => { U.heat = e.target.value; heat(alive); };
  await heat(alive);
}
async function heat(alive) {
  const key = U.heat, r = await api(`heat?key=${encodeURIComponent(key)}&days=${Math.min(U.days, 30)}`);
  if (!alive() || key !== U.heat || !$('#heat')) return;
  const all = r.days.flatMap((d) => d.kw).filter((v) => v != null), top = Math.max(...all, 0.001), g = top < 10 ? 2 : 0, wd = '日一二三四五六';
  U.drawHeat = () => {
    const el = $('#heat'); if (!el) return;
    el.innerHTML = all.length ? `<div class="scroll"><div class="heat" role="img" aria-label="每天 24 小時平均功率，最高 ${nf(top, g)} kW"><span></span>${[...Array(24).keys()].map((h) => `<span>${h % 3 ? '' : h}</span>`).join('')}${r.days.map((d) => `<span${d.holiday ? ' class="warn-t"' : ''}>${md(d.day)} ${wd[local(d.day).getUTCDay()]}</span>${d.kw.map((v, h) => `<i ${v == null ? 'class="none"' : `style="background:${heatColor(Math.max(0, v) / top)}"`} data-t="${md(d.day)} ${p2(h)}:00　${v == null ? '沒有完整資料' : nf(v, g) + ' kW'}"></i>`).join('')}`).join('')}</div></div><div class="legend" style="margin-top:10px"><span>0 <i class="scale" style="background:linear-gradient(90deg,${[0, .3, .6, .8, 1].map(heatColor).join(',')})"></i> ${nf(top, g)} kW</span><span class="warn-t">標色是假日</span><span>斜線是沒有完整資料</span><span id="heat-tip" style="color:var(--ink)"></span></div>` : '<p class="empty">還沒有資料</p>';
    const box = $('#heat .heat');
    if (box) box.onpointermove = box.onpointerdown = (e) => { if (e.target.dataset.t) $('#heat-tip').textContent = e.target.dataset.t; };
  };
  U.drawHeat();
}
async function cmp(alive) {
  const d0 = dayStart(nowS()), temps = SITE.circuits.filter((c) => c.quantities.includes('temp_c'));
  U.cmp ||= {key: 'total', temp: (temps.find((c) => /室外|戶外|外氣/.test(c.name)) || {id: ''}).id, b0: toDate(d0 - 38 * DAY), b1: toDate(d0 - 11 * DAY), a0: toDate(d0 - 10 * DAY), a1: toDate(d0 - DAY)};
  const C = U.cmp, date = (n, l) => `<label>${l}<input type="date" name="${n}" value="${C[n]}" max="${toDate(d0)}" required></label>`;
  $('#form').innerHTML = `<section class="card"><form class="tools"><label>比較對象<select name="key">${groupOptions(C.key)}</select></label>${date('b0', '改善前，從')}${date('b1', '到（含）')}${date('a0', '改善後，從')}${date('a1', '到（含）')}<label>扣除天氣影響<select name="temp"><option value="">不扣除</option>${temps.map((c) => `<option value="${esc(c.id)}" ${c.id === C.temp ? 'selected' : ''}>用「${esc(c.name)}」</option>`).join('')}</select></label><button class="main">開始比較</button></form><p id="c-ev"></p></section>`;
  pickEvent(alive, C, d0);
  $('#form form').onsubmit = (e) => { e.preventDefault(); ['key', 'temp', 'b0', 'b1', 'a0', 'a1'].forEach((k) => C[k] = e.target[k].value); C.run = true; go(); };
  if (!C.run) { $('#out').innerHTML = '<section class="card"><p class="empty">選好對象和施工前後的日期，再按「開始比較」。改善前建議至少 4 週；施工那幾天不要選進去。</p></section>'; return; }
  $('#out').innerHTML = '<p class="empty">計算中…</p>'; clearPlots();
  const qs = `key=${encodeURIComponent(C.key)}&b0=${fromDate(C.b0)}&b1=${fromDate(C.b1) + DAY}&a0=${fromDate(C.a0)}&a1=${fromDate(C.a1) + DAY}&temp=${encodeURIComponent(C.temp)}`;
  let r;
  try { r = await api('compare?' + qs); if (r.error) throw new Error(r.error); } catch (e) { if (alive()) showErr($('#out'), e); return; }
  if (!alive()) return;
  const sure = r.error_kwh < Math.abs(r.saved_kwh), up = r.saved_kwh < 0, name = label(C.key + ':x');
  $('#out').innerHTML = `<div class="row"><section class="card hero"><span class="muted">${esc(name)}，改善後 ${r.after_days} 天</span><b>${up ? '增加' : '節省'} ${nf(Math.abs(r.saved_ratio) * 100, 1)}<small>%</small></b><span class="${sure ? (up ? 'bad-t' : 'good') : 'warn-t'}">${kwh(Math.abs(r.saved_kwh))} kWh，誤差 ±${kwh(r.error_kwh)} kWh${sure ? '' : '，差異還不明確'}</span></section>
  <div class="card tile"><span class="muted">沒有改善的話</span><b>${kwh(r.baseline_kwh)} <small>kWh</small></b><span class="muted">依改善前 ${r.before_days} 天推算</span></div>
  <div class="card tile"><span class="muted">實際用電</span><b>${kwh(r.actual_kwh)} <small>kWh</small></b><span class="muted">平均每天${up ? '多' : '少'} ${nf(Math.abs(r.saved_per_day), 1)} kWh</span></div>
  <div class="card tile"><span class="muted">${up ? '增加' : '減少'}碳排</span><b>${nf(Math.abs(r.co2_kg), 0)} <small>kgCO₂e</small></b><span class="muted">${r.carbon_factor == null ? '依各月係數' : `係數 ${nf(r.carbon_factor, 3)}`}</span></div></div>
  ${r.warnings.length ? `<section class="card"><h2>看結果前要注意</h2><ul style="margin:0;padding-left:20px">${r.warnings.map((w) => `<li>${esc(w)}</li>`).join('')}</ul></section>` : ''}
  <section class="card"><div class="head"><h2>每天用電（kWh）</h2><div class="legend"><span><i class="key" style="background:var(--c1)"></i>實際</span><span><i class="key" style="background:var(--c3)"></i>依改善前推算</span></div></div><div id="cmp"></div><div id="cmp-ev"></div>
  <p class="muted">推算方式：${esc(r.model)}。改善前每天的推算誤差約 ${nf(r.cv * 100)}%。資料不完整的日子不採用。</p><div><a class="btn" href="api/report/compare?${qs}">下載 Excel（含每日明細）</a></div></section>`;
  const v = (k) => r.points.map((p) => [p.day, p[k]]), [ts, vals] = align([v('kwh'), v('base')], DAY), cut = fromDate(C.a0), evs = numbered(r.events);
  chart($('#cmp'), () => { const th = Theme.chart(); return {times: ts, unit: 'kWh', digits: 0, height: 300, markX: {t: cut, label: '改善後'}, series: [{name: '實際', values: vals[0], color: th.c1}, {name: '依改善前推算', values: vals[1], color: th.c3}], daily: true, events: evs}; });
  if (evs.length) $('#cmp-ev').innerHTML = `<h2>期間內的事件</h2>${eventTable(evs)}`;
}
// 從事件帶入：改善前取事件前 28 天，改善後從事件結束的隔天到昨天
async function pickEvent(alive, C, d0) {
  const l = await api(`events?from=${d0 - 700 * DAY}&to=${d0}`).catch(() => []), box = $('#c-ev');
  if (!alive() || !box) return;
  const use = l.filter((x) => x.id != null && dayStart(x.to || x.from) + 3 * DAY < d0);
  box.innerHTML = use.length ? `<label class="field" style="max-width:420px">從事件帶入日期<select><option value="">選一個事件</option>${use.map((x, i) => `<option value="${i}">${toDate(x.from)} ${esc(x.title)}（${esc(x.where)}）</option>`).join('')}</select></label>` : `<span class="muted">在「歷史趨勢」登記改善日期後，這裡可以直接帶入。改善後至少要滿 3 天。</span>`;
  const s = box.querySelector('select');
  if (s) s.onchange = () => { const x = use[+s.value]; if (!x || s.value === '') return; const a = dayStart(x.from), b = dayStart(x.to || x.from) + DAY; Object.assign(C, {b0: toDate(a - 28 * DAY), b1: toDate(a - DAY), a0: toDate(b), a1: toDate(d0 - DAY), key: x.key || C.key, run: true}); go(); };
}

// ---------------------------------------------------------------- 匯出資料
const X = {from: null, to: null, bucket: 900, agg: 'avg', q: new Set(['power_kw', 'energy_kwh']), c: null, filter: ''};
async function exportPage() {
  const d0 = dayStart(nowS());
  X.from ||= toDate(d0 - 6 * DAY); X.to ||= toDate(d0); X.c ||= new Set(realCircuits().map((c) => c.id));
  $('#subtitle').textContent = `15 分鐘的資料每個點位最多存 9 年，每分鐘的保留 ${SITE.raw_days} 天`;
  const used = new Set(SITE.circuits.flatMap((c) => c.quantities));
  $('#view').innerHTML = `<section class="card"><div class="tools"><label>從<input type="date" id="x-from" value="${X.from}" required></label><label>到（含）<input type="date" id="x-to" value="${X.to}" required></label><label>間隔<select id="x-b">${[[86400, '每天'], [3600, '每小時'], [900, '每 15 分鐘'], [300, '每 5 分鐘'], [60, '每 1 分鐘'], [0, '每筆原始讀值']].map(([v, n]) => `<option value="${v}" ${v === X.bucket ? 'selected' : ''}>${n}</option>`).join('')}</select></label><label>取值方式<select id="x-a">${[['avg', '平均'], ['max', '最大'], ['min', '最小'], ['demand', '最大 15 分鐘平均（功率）'], ['last', '最後一筆'], ['band', '平均、最小和最大']].map(([v, n]) => `<option value="${v}" ${v === X.agg ? 'selected' : ''}>${n}</option>`).join('')}</select></label><button type="button" class="main" data-f="xlsx">下載 Excel</button><button type="button" data-f="csv">下載 CSV</button></div><p class="muted">電度固定用期末減期初，不受取值方式影響。檔案會註明用哪一種。</p><p id="x-msg" class="muted" role="status"></p></section>
  <div class="row"><section class="card half"><div class="head"><h2>迴路</h2><span class="muted" id="x-n"></span></div><input type="search" id="x-f" placeholder="搜尋迴路、樓層、分類" aria-label="搜尋" value="${esc(X.filter)}"><div class="seg"><button type="button" data-all="1">勾選列出的</button><button type="button" data-all="0">取消列出的</button></div><div class="checks" id="x-c"></div></section>
  <section class="card half"><h2>量測項目</h2><div class="checks">${Object.entries(SITE.quantities).filter(([k]) => used.has(k)).map(([k, v]) => `<label><input type="checkbox" data-q="${k}" ${X.q.has(k) ? 'checked' : ''}><span>${esc(v.name)}${v.unit ? '（' + esc(v.unit) + '）' : ''}${v.counter ? ' <span class="muted">讀數和用電量</span>' : ''}</span></label>`).join('')}</div></section></div>`;
  const listed = () => { const f = X.filter.trim().toLowerCase(); return SITE.circuits.filter((c) => !f || (c.name + c.area + c.category + c.id + tagOf(c.id)).toLowerCase().includes(f)); };
  const draw = () => {
    $('#x-c').innerHTML = listed().map((c) => `<label><input type="checkbox" value="${esc(c.id)}" ${X.c.has(c.id) ? 'checked' : ''}><span>${esc(c.name)} <span class="muted">${esc([c.area, c.category].filter(Boolean).join('・'))}</span></span></label>`).join('') || '<p class="empty">找不到符合的迴路</p>';
    $('#x-c').querySelectorAll('input').forEach((i) => i.onchange = () => { i.checked ? X.c.add(i.value) : X.c.delete(i.value); count(); });
    count();
  };
  const count = () => { $('#x-n').textContent = `已選 ${X.c.size} / ${SITE.circuits.length}`; };
  $('#x-f').oninput = (e) => { X.filter = e.target.value; draw(); };
  document.querySelectorAll('[data-all]').forEach((b) => b.onclick = () => { listed().forEach((c) => b.dataset.all === '1' ? X.c.add(c.id) : X.c.delete(c.id)); draw(); });
  document.querySelectorAll('[data-q]').forEach((i) => i.onchange = () => { i.checked ? X.q.add(i.dataset.q) : X.q.delete(i.dataset.q); });
  $('#x-from').onchange = (e) => { X.from = e.target.value; }; $('#x-to').onchange = (e) => { X.to = e.target.value; }; $('#x-b').onchange = (e) => { X.bucket = +e.target.value; $('#x-a').disabled = !X.bucket; }; $('#x-a').onchange = (e) => { X.agg = e.target.value; }; $('#x-a').disabled = !X.bucket;
  document.querySelectorAll('[data-f]').forEach((b) => b.onclick = () => download(b.dataset.f));
  draw();
}
async function download(format) {
  const msg = $('#x-msg'), say = (t, c = 'muted') => { msg.textContent = t; msg.className = c; };
  if (!X.from || !X.to || X.from > X.to) return say('請選對的日期，結束日不能早於開始日', 'bad-t');
  if (!X.c.size || !X.q.size) return say('請至少勾選一個迴路和一個量測項目', 'bad-t');
  const p = new URLSearchParams({from: fromDate(X.from), to: fromDate(X.to) + DAY, bucket: X.bucket, agg: X.agg, format});
  X.c.forEach((c) => p.append('circuit', c)); X.q.forEach((q) => p.append('quantity', q));
  const buttons = document.querySelectorAll('[data-f]');
  buttons.forEach((b) => b.disabled = true); say('產生檔案中…');
  try {
    const r = await fetch('api/export?' + p);
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '匯出失敗（' + r.status + '）');
    const name = decodeURIComponent((r.headers.get('Content-Disposition') || '').split("''")[1] || 'export.' + format), a = document.createElement('a');
    a.href = URL.createObjectURL(await r.blob()); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    say(`已下載 ${name}`, 'good');
  } catch (e) { say(e instanceof TypeError ? '連不到收集主機' : e.message, 'bad-t'); }
  buttons.forEach((b) => b.disabled = false);
}
Object.assign(PAGES, {issues: ['異常迴路', issues, 60000], usage: ['用電分析', usage, 0], export: ['匯出資料', exportPage, 0]});
