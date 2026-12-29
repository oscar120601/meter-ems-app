'use strict';
// 資料品質：完整率、缺漏時段、換表與歸零登記、主機狀態
const QL = {days: 7, all: false, form: null, open: new Set(), msg: null};
const toInput = (t) => local(t).toISOString().slice(0, 16);
const fromInput = (s) => Date.parse(s + ':00Z') / 1000 - SITE.utc_offset_h * 3600;
const when = (t) => `${md(t)} ${hm(t)}`;
async function qualityPage(alive) {
  if ($('#q-form') && document.activeElement?.closest('#q-form')) return;       // 正在填表就先不更新
  const r = await api('quality?days=' + QL.days);
  if (!alive()) return;
  $('#subtitle').textContent = stamp(r.now) + ' 更新';
  const miss = r.circuits.filter((c) => c.rate != null && c.rate < 1), none = r.circuits.filter((c) => c.rate == null), list = QL.all ? r.circuits : [...miss, ...none].slice(0, 20), k = r.clock;
  const down = r.outages.reduce((a, o) => a + o.to - o.from, 0), Q = (s) => SITE.quantities[s];
  const kind = (s) => s.kind === 'drop' ? '<span class="tag warn">⚠ 突然變小</span>' : '<span class="tag warn">⚠ 突然暴增</span>';
  const F = QL.form, digits = (v) => v == null ? '—' : nf(v, 2);
  const clockTile = !k ? ['—', '試用模式不核對'] : !k.enabled ? ['—', '沒有啟用時間核對'] : k.offset_s == null ? ['—', k.error || '啟動後會自動核對'] :
    [`${k.offset_s >= 0 ? '快' : '慢'} ${nf(Math.abs(k.offset_s), Math.abs(k.offset_s) < 10 ? 1 : 0)} <small>秒</small>`, k.error ? k.error + '，這是上次的結果' : `和 ${esc(k.server)} 比對，${when(k.checked)}`];
  $('#view').innerHTML = `<div class="seg" role="group" aria-label="期間">${[1, 7, 30, 90].map((d) => `<button type="button" data-d="${d}" aria-pressed="${d === QL.days}">${d === 1 ? '今天' : `最近 ${d} 天`}</button>`).join('')}</div>
  <div class="row"><div class="card tile"><span class="muted">資料完整率</span><b class="${r.rate < .95 ? 'warn-t' : ''}">${full(r.rate)}</b><span class="muted">${miss.length ? `${miss.length} 個迴路有缺漏` : '沒有缺漏'}${none.length ? `，${none.length} 個還沒有資料` : ''}</span></div>
  <div class="card tile"><span class="muted">還沒登記的讀數異常</span><b class="${r.steps.length ? 'warn-t' : 'good'}">${r.steps.length} <small>處</small></b><span class="muted">換表或歸零登記後就會消失</span></div>
  <div class="card tile"><span class="muted">EMS 停止收集</span><b class="${r.outages.length ? 'warn-t' : 'good'}">${r.outages.length} <small>次</small></b><span class="muted">${r.outages.length ? `共 ${howLong(down)}` : '這段期間都有執行'}</span></div>
  <div class="card tile"><span class="muted">主機時間</span><b class="${k && k.bad ? 'bad-t' : ''}">${clockTile[0]}</b><span class="${k && k.bad ? 'bad-t' : 'muted'}">${k && k.bad ? '請開啟主機的自動校時' : clockTile[1]}</span></div></div>
  <section class="card"><div class="head"><div><h2>換表與讀數歸零</h2><p class="muted">電表、水表、氣表都在這裡登記。登記之後，換表前後的用量會自動接起來，電費和報表跟著更新。</p></div><button type="button" id="q-add">自己登記一筆</button></div>
  ${QL.msg ? `<p role="status" class="${QL.msg[1]}">${esc(QL.msg[0])}</p>` : ''}
  ${F ? `<form id="q-form" class="tools"><label>迴路<select name="pid">${r.counters.map((c) => `<option value="${esc(c.pid)}" ${c.pid === F.pid ? 'selected' : ''}>${esc(c.name)}</option>`).join('')}</select></label><label>發生什麼事<select name="kind">${Object.entries(r.kinds).map(([a, b]) => `<option value="${a}" ${a === F.kind ? 'selected' : ''}>${b}</option>`).join('')}</select></label>
  <label>時間<input type="datetime-local" name="ts" value="${toInput(F.ts)}" required></label><label data-k="change reset">舊表最後讀數<span data-u></span><input type="number" step="any" min="0" name="old" value="${F.old ?? ''}"></label><label data-k="change">新表起始讀數<span data-u></span><input type="number" step="any" min="0" name="new" value="${F.new ?? ''}"></label>
  <label>備註<input name="note" maxlength="200" placeholder="例如：原表故障更換"></label><button type="submit" class="main">登記</button><button type="button" id="q-cancel">取消</button><p class="muted" id="q-help" style="flex-basis:100%"></p><p role="status" style="flex-basis:100%"></p></form>` : ''}
  ${r.steps.length ? `<div class="scroll"><table class="stack"><thead><tr><th scope="col">狀況</th><th scope="col">迴路</th><th scope="col">時間</th><th scope="col">之前的讀數</th><th scope="col">之後的讀數</th><th scope="col">登記為</th></tr></thead><tbody>${r.steps.map((s, i) => `<tr><td>${kind(s)}</td><th scope="row">${esc(s.name)}${s.quantity === 'energy_kwh' ? '' : `（${esc(Q(s.quantity).name)}）`}</th><td>${when(s.ts)}</td><td>${digits(s.old)} ${esc(Q(s.quantity).unit)}</td><td>${digits(s.new)} ${esc(Q(s.quantity).unit)}</td><td><div class="seg">${Object.entries(r.kinds).filter(([a]) => a !== 'reset' || s.kind === 'drop').map(([a, b]) => `<button type="button" data-s="${i}" data-kind="${a}">${b}</button>`).join('')}</div></td></tr>`).join('')}</tbody></table></div>` : '<p class="empty">這段期間沒有看到讀數倒退或暴增</p>'}
  ${r.events.length ? `<h2>已登記</h2><div class="scroll"><table class="stack"><thead><tr><th scope="col">時間</th><th scope="col">迴路</th><th scope="col">內容</th><th scope="col">讀數</th><th scope="col">備註</th><th scope="col">登記的人</th><th scope="col">動作</th></tr></thead><tbody>${r.events.map((e) => `<tr><td>${local(e.ts).getUTCFullYear()}/${when(e.ts)}</td><th scope="row">${esc(e.name)}${e.quantity === 'energy_kwh' || !Q(e.quantity) ? '' : `（${esc(Q(e.quantity).name)}）`}</th><td>${esc(e.kind_name)}</td><td>${e.kind === 'exclude' ? '—' : `舊 ${digits(e.old)}，新 ${digits(e.new)}`}</td><td class="wrap">${esc(e.note)}</td><td>${esc(e.who || '—')}</td><td><button type="button" data-x="${e.id}">移除</button></td></tr>`).join('')}</tbody></table></div>` : ''}</section>
  <section class="card"><div class="head"><div><h2>各迴路的缺漏</h2><p class="muted">有讀到資料的 15 分鐘格數，除以應有的格數。缺的時段不會當成 0；斷線期間的用電量會算在恢復後的第一格。</p></div>${r.circuits.length > (QL.all ? 0 : list.length) ? `<button type="button" id="q-all">${QL.all ? '只看有缺漏的' : `看全部 ${r.circuits.length} 個迴路`}</button>` : ''}</div>
  ${list.length ? `<div class="scroll"><table class="stack"><thead><tr><th scope="col">迴路</th><th scope="col">設備</th><th scope="col" class="num">完整率</th><th scope="col" class="num">共缺</th><th scope="col">缺漏時段</th></tr></thead><tbody>${list.map((c) => `<tr><th scope="row">${esc(c.name)}${c.area && !c.name.includes(c.area) ? ` <span class="muted">${esc(c.area)}</span>` : ''}</th><td>${esc(c.device)}</td><td class="num ${c.rate != null && c.rate < .95 ? 'warn-t' : ''}">${full(c.rate)}</td><td class="num">${c.rate == null ? '還沒有資料' : c.missing_s ? '缺 ' + howLong(c.missing_s) : '—'}</td><td class="wrap">${c.count ? `<details data-c="${esc(c.id)}" ${QL.open.has(c.id) ? 'open' : ''}><summary>${c.count} 段，最近 ${when(c.gaps[0].from)} 起</summary>${c.gaps.map((g) => `<div>${when(g.from)} 到 ${when(g.to)}，${howLong(g.to - g.from)}　<span class="muted">${g.why === 'host' ? 'EMS 沒有執行' : '讀不到設備'}</span></div>`).join('')}${c.count > c.gaps.length ? '<div class="muted">只列最近 20 段</div>' : ''}</details>` : '—'}</td></tr>`).join('')}</tbody></table></div>` : '<p class="empty">這段期間所有迴路的資料都完整</p>'}</section>
  ${r.outages.length ? `<section class="card"><h2>EMS 停止收集的時段</h2><div class="scroll"><table class="stack"><thead><tr><th scope="col">停止</th><th scope="col">恢復</th><th scope="col">多久</th><th scope="col">原因</th></tr></thead><tbody>${r.outages.slice(0, 30).map((o) => `<tr><td>${when(o.from)}</td><td>${when(o.to)}</td><td>${howLong(o.to - o.from)}</td><td>${o.clean ? '正常關閉' : '停電、當機或視窗被關掉'}</td></tr>`).join('')}</tbody></table></div></section>` : ''}`;
  document.querySelectorAll('[data-d]').forEach((b) => b.onclick = () => { QL.days = +b.dataset.d; go(); });
  document.querySelectorAll('[data-c]').forEach((d) => d.ontoggle = () => d.open ? QL.open.add(d.dataset.c) : QL.open.delete(d.dataset.c));
  if ($('#q-all')) $('#q-all').onclick = () => { QL.all = !QL.all; go(); };
  const show = (f) => { QL.form = f; QL.msg = null; go().then(() => { const x = $('#q-form'); if (x) { x.scrollIntoView({block: 'center'}); x.querySelector('select').focus(); } }); };
  $('#q-add').onclick = () => show({pid: r.counters[0]?.pid, kind: 'change', ts: nowS()});
  document.querySelectorAll('[data-s]').forEach((b) => b.onclick = () => { const s = r.steps[+b.dataset.s]; show({pid: s.pid, kind: b.dataset.kind, ts: s.ts, exact: s.ts, old: s.old, new: s.new}); });
  document.querySelectorAll('[data-x]').forEach((b) => b.onclick = async () => {
    if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = '確定移除？'; return; }
    try { await post('meter-events/remove', {id: +b.dataset.x}); QL.msg = ['已移除，用量已重新計算', 'good']; } catch (e) { QL.msg = [e.message, 'bad-t']; }
    go();
  });
  const f = $('#q-form');
  if (!f) return;
  const HELP = {change: '填拆下來的舊表最後讀數，和新表裝上時的讀數（新表通常是 0）。預設帶入前後收到的讀數，有抄表紀錄請改成實際的數字。', reset: '表沒換，但讀數從 0 重新開始。最後讀數不填就用歸零前收到的那一筆。', exclude: '這一次的變化不算進用量，例如讀到錯誤的數值，或不知道實際讀數。'};
  const kindUi = () => { const v = f.elements.kind.value; f.querySelectorAll('[data-k]').forEach((l) => { l.hidden = !l.dataset.k.split(' ').includes(v); }); $('#q-help').textContent = HELP[v]; };
  const unitUi = () => { const u = r.counters.find((c) => c.pid === f.elements.pid.value)?.unit; f.querySelectorAll('[data-u]').forEach((x) => { x.textContent = u ? `（${u}）` : ''; }); };
  f.elements.kind.onchange = kindUi; kindUi(); f.elements.pid.onchange = unitUi; unitUi();
  $('#q-cancel').onclick = () => { QL.form = null; document.activeElement.blur(); go(); };
  onSubmit(f, async (d) => {
    const n = (v) => v === '' || v == null ? null : +v, t = fromInput(d.ts);
    await post('meter-events', {pid: d.pid, kind: d.kind, note: d.note, ts: F.exact && d.pid === F.pid && toInput(F.exact) === d.ts ? F.exact : t, old: d.kind === 'exclude' ? null : n(d.old), new: d.kind === 'change' ? n(d.new) : null});
    QL.form = null; QL.msg = ['已登記，用量已重新計算', 'good']; document.activeElement.blur(); setTimeout(go, 0);
  });
}
PAGES.quality = ['資料品質', qualityPage, 60000];
