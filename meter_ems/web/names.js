'use strict';
// 名稱：每個點位有描述名稱（給人看）和點名（工程用）。改名字的視窗，以及依空間或設備找點位，各頁共用
const tagOf = (id) => SITE.board_tags?.[id] || circuitOf(id)?.tag || id;
const ownName = (key) => circuitOf(key.slice(0, key.lastIndexOf(':')))?.labels?.[qOf(key)]?.[1] || '';
const pointTag = (key) => { const id = key.slice(0, key.lastIndexOf(':')), c = circuitOf(id); return isGroup(id) || c?.role === 'virtual' ? '' : c?.labels?.[qOf(key)]?.[0] || `${tagOf(id)}:${qOf(key)}`; };
const fullName = (key) => ownName(key) || `${label(key)} ${SITE.quantities[qOf(key)]?.name || ''}`;
const canRename = () => !ME.user || ME.user.role === 'admin';
const renameBtn = (key, what) => canRename() ? `<button type="button" class="text" data-rename="${esc(key)}" aria-label="改名字：${esc(what)}">改名字</button>` : '';

// ---------------------------------------------------------------- 依空間或設備找
const FIND = {q: '依量測項目', spot: '依空間', equip: '依設備'};
// 樓層由上往下排：RF、3F、1F、B1F；不是樓層的排後面，照名稱
const floorNo = (s) => { let m; return (m = /^R(\d*)F$/i.exec(s)) ? 1000 + +(m[1] || 1) : (m = /^(\d+)\s*(?:F|樓|層)$/i.exec(s)) ? +m[1] : (m = /^(?:B|地下)(\d+)\s*(?:F|樓|層)?$/i.exec(s)) ? -m[1] : null; };
const byFloor = (a, b) => { const x = floorNo(a), y = floorNo(b); return x != null && y != null ? y - x : x != null ? -1 : y != null ? 1 : a.localeCompare(b, 'zh-Hant', {numeric: true}); };
const inside = (c, by, path) => !!c[by] && path.every((x, i) => c[by][i] === x);
/** 有電表或感測器的每一層：[[路徑, 名稱, 第幾層]]，照樓層排好 */
function spotList(by) {
  const root = new Map();
  SITE.circuits.forEach((c) => { let at = root; (c[by] || []).forEach((x) => { if (!at.has(x)) at.set(x, new Map()); at = at.get(x); }); });
  const out = [], walk = (m, path) => [...m.keys()].sort(byFloor).forEach((x) => { out.push([[...path, x].join('/'), x, path.length]); walk(m.get(x), [...path, x]); });
  walk(root, []);
  return out;
}
const spotOptions = (by, sel) => spotList(by).map(([p, n, d]) => `<option value="${esc(p)}" ${p === sel ? 'selected' : ''}>${'\u3000'.repeat(d)}${esc(n)}</option>`).join('');
/** 這一處的點位：[[點位, 名稱, 說明]]。電表裝在哪裡就在哪裡找得到，和用電算在哪裡無關 */
function pointsAt(by, path, ok) {
  const key = (by === 'spot' ? 'loc.' : 'eq.') + path, sum = [...SITE.places, ...(SITE.equips || [])].includes(key) && ok('power_kw', true) ? [[`${key}:power_kw`, `${label(key + ':x')} ${SITE.quantities.power_kw.name}`, '這一處的合計']] : [];
  return [...sum, ...SITE.circuits.filter((c) => c.role !== 'virtual' && inside(c, by, path.split('/'))).flatMap((c) => c.quantities.filter((q) => ok(q)).map((q) => { const k = `${c.id}:${q}`; return [k, fullName(k), [pointTag(k), c[by].slice(path.split('/').length).join(' ')].filter(Boolean).join('・')]; }))];
}

// ---------------------------------------------------------------- 點位清單：名稱、點名、現在的值
const liveText = (live, key) => { const v = live[key]; return v ? esc(valText(qOf(key), v.v)) + (v.stale ? '<span class="warn-t">（舊值）</span>' : '') : '—'; };
const pointRow = (key, live) => { const name = fullName(key), c = circuitOf(key.slice(0, key.lastIndexOf(':'))); return `<li><span class="pt-n">${esc(name)}<small class="muted">${esc(pointTag(key))}</small></span><span class="num">${liveText(live, key)}</span><span class="pt-a">${SITE.quantities[qOf(key)].counter ? '' : `<button type="button" class="text" data-see="${esc(c.id)}" data-q="${esc(qOf(key))}" aria-label="看趨勢：${esc(name)}">看趨勢</button>`}${c.role === 'virtual' ? '' : renameBtn(key, name)}</span></li>`; };

// ---------------------------------------------------------------- 改名字
function renameDialog(key) {
  const place = /^(loc|eq)\./.test(key), i = place ? -1 : key.lastIndexOf(':'), id = i > 0 ? key.slice(0, i) : key, q = i > 0 ? key.slice(i + 1) : '', c = circuitOf(id);
  const was = place ? ['', key.slice(key.indexOf('.') + 1).split('/').at(-1)] : q ? c.labels?.[q] || ['', ''] : c ? [c.tag || '', c.name] : [SITE.board_tags?.[id] || '', SITE.boards[id]];
  const base = q ? [`${tagOf(id)}:${q}`, `${c.name} ${SITE.quantities[q].name}`] : [id, id], what = place ? (key[0] === 'l' ? '空間' : '設備') : q ? '點位' : c ? '迴路' : '配電盤';
  const d = document.createElement('dialog');
  d.className = 'b-dlg small';
  d.innerHTML = `<form class="form"><h2>改${what}的名字</h2><label>${place ? '名稱' : '描述名稱（給人看，圖表和報表用）'}<input name="name" maxlength="80" value="${esc(was[1])}" ${place ? 'required' : `placeholder="${esc(base[1])}"`}></label>
  ${place ? `<p class="muted">底下的電表和感測器會一起改，儀表板上用到這個${what}合計的地方也會跟著換。</p>` : `<label>點名（工程用，和圖面、點表對照）<input name="tag" maxlength="64" value="${esc(was[0])}" placeholder="${esc(base[0])}" autocapitalize="off" spellcheck="false"></label><p class="muted">點名全案場不能重複，可以用英文、數字和 . _ - # / :。留空就用淺色字的預設名稱。改名字不影響歷史資料、告警和儀表板。</p>`}
  ${SITE.demo ? '<p class="muted">試用模式改的名字，重新啟動後會恢復。</p>' : '<p class="muted">舊的名字留在「設定紀錄」頁。設定檔裡自己寫的 # 說明文字會消失。</p>'}
  <p role="status"></p><div class="seg"><button type="submit" class="main">改名字</button><button type="button" data-no>取消</button></div></form>`;
  document.body.append(d);
  const f = d.querySelector('form'), msg = d.querySelector('[role=status]'), ok = d.querySelector('[type=submit]'), no = d.querySelector('[data-no]'); let merge = false, changed = null;
  const say = (t, cls) => { msg.textContent = t; msg.className = cls; };
  d.addEventListener('close', () => {
    d.remove(); if (!changed) return;
    const at = decodeURIComponent(location.hash.split('/').slice(1).join('/'));
    if (place && location.hash.startsWith('#tree/') && (at + '/').startsWith(key + '/')) { TR.data = null; location.hash = '#tree/' + encodeURIComponent(changed.key + at.slice(key.length)); } else { TR.data = null; go(); }
  });
  no.onclick = () => d.close();
  f.oninput = () => { merge = false; ok.textContent = '改名字'; };
  f.onsubmit = async (e) => {
    e.preventDefault(); ok.disabled = true; say('', '');
    try {
      const r = await post('rename', {key, name: f.name.value.trim(), tag: f.tag ? f.tag.value.trim() : '', was_tag: was[0], was_name: was[1], merge});
      if (r.ask) { merge = true; ok.textContent = '合併'; say(r.ask, 'warn-t'); } else {
        changed = r; SITE = await api('site');
        if (!r.same) return d.close();
        say(`已改好。提醒：另外還有 ${r.same} 個${what}也叫這個名稱，看圖表時可能分不出來。`, 'warn-t'); ok.hidden = true; no.textContent = '知道了'; f.querySelectorAll('input').forEach((x) => { x.disabled = true; }); no.focus();
      }
    } catch (x) { say(x.message, 'bad-t'); }
    ok.disabled = false;
  };
  d.showModal(); f.name.select();
}
document.addEventListener('click', (e) => { const b = e.target.closest?.('[data-rename]'); if (b) renameDialog(b.dataset.rename); });
