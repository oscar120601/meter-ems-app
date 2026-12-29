'use strict';
// 事件註記：標在趨勢圖上，節能前後比較可以直接帶入日期
const EV = {form: null, msg: null};
const canEdit = () => !ME.user || ME.user.role !== 'viewer';
// 圖上用編號標示，下面的清單寫內容；編號依時間排
const numbered = (l) => [...(l || [])].sort((a, b) => a.from - b.from).map((x, i) => ({...x, no: i + 1}));
const evWhen = (x) => `${toDate(x.from).slice(0, 4)}/${when(x.from)}` + (x.to ? `<br>到 ${dayStart(x.to) === dayStart(x.from) ? hm(x.to) : when(x.to)}` : '');
function eventTable(list, edit) {
  return `<div class="scroll"><table class="stack"><thead><tr><th scope="col">編號</th><th scope="col">時間</th><th scope="col">事件</th><th scope="col">備註</th>${edit ? '<th scope="col">動作</th>' : ''}</tr></thead><tbody>${list.map((x) => `<tr><td><span class="ev-no">${x.no}</span></td><td>${evWhen(x)}</td><th scope="row">${esc(x.title)} <span class="tag info">${esc(x.kind_name)}</span><br><span class="muted" style="font-weight:400">${esc(x.where)}</span></th><td class="wrap">${esc(x.note)}${x.who ? `${x.note ? '<br>' : ''}<span class="muted">${esc(x.who)} 登記</span>` : ''}</td>${edit ? `<td>${x.id == null ? '<a class="link" href="#quality">到資料品質修改</a>' : `<button type="button" data-ee="${x.id}">修改</button> <button type="button" data-ex="${x.id}">刪除</button>`}</td>` : ''}</tr>`).join('')}</tbody></table></div>`;
}
function eventBox(el, list) {
  if (el.querySelector('#ev-form') && EV.form && EV.form.open) return;                    // 正在填就先不更新
  const F = EV.form, edit = canEdit();
  el.innerHTML = `<section class="card"><div class="head"><div><h2>事件註記</h2><p class="muted">${edit ? '在圖上按兩下，可以從那個時間新增。' : ''}節能前後比較可以直接帶入事件的日期。</p></div>${edit && !F ? '<button type="button" id="ev-add">新增事件</button>' : ''}</div>
  ${EV.msg ? `<p role="status" class="${EV.msg[1]}">${esc(EV.msg[0])}</p>` : ''}
  ${F ? `<form id="ev-form" class="tools"><label>事件名稱<input name="title" maxlength="60" required placeholder="例如：冰水泵加裝變頻器"></label><label>類型<select name="kind">${Object.entries(SITE.event_kinds).map(([k, n]) => `<option value="${k}">${n}</option>`).join('')}</select></label><label>開始<input type="datetime-local" name="t0" required></label><label>結束（可不填）<input type="datetime-local" name="t1"></label>
  <label>對象<select name="key"><option value="">全案場</option>${sourceOptions()}</select></label><label style="flex:1 1 220px">備註<input name="note" maxlength="500"></label><button type="submit" class="main">${F.id ? '儲存修改' : '新增'}</button><button type="button" id="ev-no">取消</button><p role="status" style="flex-basis:100%"></p></form>` : ''}
  ${list.length ? eventTable([...list].reverse(), edit) : '<p class="empty">這段期間沒有相關的事件</p>'}</section>`;
  const show = (f) => { EV.form = f; EV.msg = null; eventBox(el, list); };
  if (F) {
    const f = $('#ev-form'), E = f.elements; F.open = true;
    E.title.value = F.title || ''; E.kind.value = F.kind || 'saving'; E.t0.value = toInput(F.from); E.t1.value = F.to ? toInput(F.to) : ''; E.key.value = F.key || ''; E.note.value = F.note || '';
    $('#ev-no').onclick = () => show(null);
    onSubmit(f, async (d) => {
      await post('events', {id: F.id ?? null, t0: fromInput(d.t0), t1: d.t1 ? fromInput(d.t1) : null, kind: d.kind, title: d.title, note: d.note, key: d.key});
      EV.form = null; EV.msg = [F.id ? '已修改' : '已新增', 'good']; setTimeout(() => (shown === 'trend' ? trendFetch() : go()), 0);
    });
  }
  if ($('#ev-add')) $('#ev-add').onclick = () => addEvent(nowS());
  el.querySelectorAll('[data-ee]').forEach((b) => b.onclick = () => show({...list.find((x) => x.id === +b.dataset.ee)}));
  el.querySelectorAll('[data-ex]').forEach((b) => b.onclick = async () => {
    if (!b.dataset.sure) { b.dataset.sure = 1; b.textContent = '確定刪除？'; return; }
    try { await post('events/remove', {id: +b.dataset.ex}); EV.msg = ['已刪除', 'good']; } catch (e) { EV.msg = [e.message, 'bad-t']; }
    shown === 'trend' ? trendFetch() : go();
  });
  EV.redraw = () => eventBox(el, list);
}
function addEvent(t) {
  if (!canEdit() || !EV.redraw) return;
  EV.form = {from: Math.round(t / 60) * 60}; EV.msg = null; EV.redraw();
  const f = $('#ev-form'); f.scrollIntoView({block: 'center'}); f.elements.title.focus();
}
