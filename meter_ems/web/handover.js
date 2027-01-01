'use strict';
// 點交總表：把全部點位的設定、通訊狀態、最後讀值、近 7 天完整率與換表次數整理成一張表，並依篩選下載 Excel
const HandoverUI = (() => {
  const PAGE_STEP = 200;
  const FILTERS = [
    ['all', '全部'],
    ['problem', '有問題'],
    ['low', '完整率低於 95%'],
    ['no_data', '還沒有資料'],
    ['changed', '有換表'],
  ];
  const EV_NAMES = {reset: '讀數歸零', exclude: '不計入', wrap: '計滿重新起算'};
  const STATUS_CLS = {
    ok: 'good', wait: 'muted',
    line_down: 'bad-t', offline: 'bad-t', silent: 'bad-t', unsupported: 'bad-t',
    no_data: 'warn-t', stale: 'warn-t', unstable: 'warn-t', source_problem: 'warn-t',
  };

  const state = {q: '', filter: 'all', line: '', qty: '', sort: 'default', asc: true, limit: PAGE_STEP, open: new Set(), data: null};

  const statusCls = (s) => STATUS_CLS[s] || '';
  const fmtVal = (r) => {
    if (r.value == null) return '—';
    if (r.states && r.states.length) return r.states[r.value >= 0.5 ? 1 : 0];
    return nf(r.value, r.digits ?? 1) + (r.unit ? ' ' + r.unit : '');
  };
  const fmtRate = (r) => r.rate == null ? '—' : r.rate >= 1 ? '100%' : nf(Math.min(r.rate, 0.999) * 100, 1) + '%';
  const fmtRateNum = (r) => r.rate == null ? null : r.rate >= 1 ? 100 : +Math.min(r.rate * 100, 99.9).toFixed(1);
  const fmtDt = (t) => t == null ? '' : `${toDate(t)} ${hm(t)}`;
  const fmtInterval = (r) => r.interval_s == null ? '—' : r.protocol === 'mqtt' ? `每 ${r.interval_s} 秒存一筆` : `每 ${r.interval_s} 秒`;
  const fmtOtherEvents = (ev) => Object.entries(ev || {}).filter(([, n]) => n > 0).map(([k, n]) => `${EV_NAMES[k] || k} ${n} 次`).join('、');

  function filterRows(rows, st = state) {
    const q = (st.q || '').trim().toLowerCase();
    return rows.filter((r) => {
      if (st.filter === 'problem' && !r.problem) return false;
      if (st.filter === 'low' && !(r.rate != null && r.rate < 0.95)) return false;
      if (st.filter === 'no_data' && !r.no_data) return false;
      if (st.filter === 'changed' && !(r.changes != null && r.changes > 0)) return false;
      if (st.line && r.line_id !== st.line) return false;
      if (st.qty && r.quantity !== st.qty) return false;
      if (q) {
        const hay = `${r.name}\n${r.tag}\n${r.place}\n${r.device}\n${r.line}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function sortRows(rows, st = state) {
    const dir = st.asc ? 1 : -1;
    const out = [...rows];
    out.sort((a, b) => {
      if (st.sort === 'place') {
        const c = a.place.localeCompare(b.place, 'zh-Hant', {numeric: true});
        return c ? c * dir : a.order - b.order;
      }
      if (st.sort === 'rate') {
        if (a.rate == null && b.rate == null) return a.order - b.order;
        if (a.rate == null) return 1;
        if (b.rate == null) return -1;
        return a.rate === b.rate ? a.order - b.order : (a.rate - b.rate) * dir;
      }
      if (st.sort === 'ts') {
        if (a.ts == null && b.ts == null) return a.order - b.order;
        if (a.ts == null) return 1;
        if (b.ts == null) return -1;
        return a.ts === b.ts ? a.order - b.order : (a.ts - b.ts) * dir;
      }
      // 預設：有問題在前，再依線路、設備、設定檔順序（order）
      if (a.problem !== b.problem) return a.problem ? -1 : 1;
      return a.order - b.order;
    });
    return out;
  }

  function filterDesc(data, st = state) {
    const parts = [];
    const fName = (FILTERS.find(([k]) => k === st.filter) || FILTERS[0])[1];
    if (st.filter !== 'all') parts.push(`顯示：${fName}`);
    if (st.line) {
      const ln = (data.lines || []).find((x) => x.id === st.line);
      parts.push(`線路：${ln ? ln.name : st.line}`);
    }
    if (st.qty) {
      const q = (data.quantities || []).find((x) => x.id === st.qty);
      parts.push(`量測項目：${q ? q.name : st.qty}`);
    }
    if ((st.q || '').trim()) parts.push(`搜尋：${st.q.trim()}`);
    return parts.length ? parts.join('；') : '全部（無篩選）';
  }

  function buildExport(data, matched, st = state) {
    const head = [
      '描述名稱', '點名', '位置', '設備', '線路', '設備位址', '狀態',
      '最後讀值', '單位', '最後讀到時間', '近 7 天完整率（%）', '完整率起算',
      '換表次數', '其他登記', '分類', '用途', '配電上層', '屬於哪套設備',
      '確認狀態', '備註', '通訊格式', '型號', '量測項目', '讀取位址',
      '倍率', '多久讀一次', '多久記一筆',
    ];
    const rows = matched.map((r) => {
      const valCell = r.value == null ? null : (r.states && r.states.length ? r.states[r.value >= 0.5 ? 1 : 0] : +nf(r.value, r.digits ?? 1).replace(/,/g, ''));   // 和畫面同位數
      const otherEv = fmtOtherEvents(r.other_events);
      const noteParts = [r.note];
      if (r.virtual_counter) noteParts.push('累積值是用來源算的，不顯示即時讀值');
      if (r.problem_sources?.length) noteParts.push('有問題的來源：' + r.problem_sources.map((s) => `${s.name}（${s.status_text}）`).join('、'));
      return [
        r.name, r.tag, r.place, r.device, r.line || '—', r.where || '—', r.status_text,
        valCell, r.unit || '—', fmtDt(r.ts) || '—', fmtRateNum(r), r.rate_from ? `從 ${md(r.rate_from)} 開始` : '',
        r.changes == null ? '—' : r.changes, otherEv || '—', r.category || '—', r.role || '—', r.parent || '—', r.equip || '—',
        r.check || '—', noteParts.filter(Boolean).join('；') || '—', r.protocol_name || '—', r.template || '—', r.quantity_name || '—', r.address || '—',
        r.scale || '—', fmtInterval(r), `${r.trend_min} 分鐘`,
      ];
    });
    const sm = data.summary || {total: 0, problems: 0, low_rate: 0, no_data: 0};
    const notes = [
      ['篩選條件', filterDesc(data, st)],
      ['點位統計', `符合 ${nf(matched.length)} 個（全案場共 ${nf(sm.total)} 個；有問題 ${nf(sm.problems)}、完整率低於 95% ${nf(sm.low_rate)}、還沒有資料 ${nf(sm.no_data)}）`],
      ['完整率期間', `${fmtDt(data.rate_from)} 到 ${fmtDt(data.rate_at)}（最近 7 天）`],
      ['完整率算法', '有讀到資料的 15 分鐘格數，除以應有的格數；從該點位第一筆資料開始算。缺資料的時段不會當成 0。'],
      ['程式版本', SITE.version ? 'v' + SITE.version : '—'],
      ['安全提醒', '內含設備位址，交給別人以前請先確認'],
    ];
    return {
      fileName: `${SITE.name}_點交總表_${toDate(data.now).replace(/-/g, '')}.xlsx`,
      payload: {name: '點交總表', head, rows, notes},
    };
  }

  function detailHtml(r) {
    const items = [
      ['分類', r.category || '—'],
      ['用途', r.role || '—'],
      ['配電上層', r.parent || '—'],
      ['屬於哪套設備', r.equip || '—'],
      ['確認狀態', r.check || '—'],
      ['備註', r.note || '—'],
      ['通訊格式', r.protocol_name || '—'],
      ['型號', r.template || '—'],
      ['量測項目', r.quantity_name || '—'],
      ['單位', r.unit || '—'],
      ['讀取位址', r.address || '—'],
      ['倍率', r.scale || '—'],
      ['多久讀一次', fmtInterval(r)],
      ['多久記一筆', `${r.trend_min} 分鐘`],
    ];
    const extra = [];
    if (r.problem_sources?.length) {
      extra.push(`<p class="warn-t">有問題的來源：${r.problem_sources.map((s) => `${esc(s.name)}（${esc(s.status_text)}）`).join('、')}</p>`);
    }
    if (r.virtual_counter) {
      extra.push('<p class="muted">累積值是用來源算的，不顯示即時讀值。</p>');
    }
    const otherEv = fmtOtherEvents(r.other_events);
    if (otherEv) {
      extra.push(`<p class="muted">其他登記（不算換表）：${esc(otherEv)}。</p>`);
    }
    const links = [
      '<a class="link" href="#comm">到點位與通訊</a>',
      '<a class="link" href="#quality">到資料品質</a>',
      ...(typeof allowed === 'function' && allowed('setup') ? ['<a class="link" href="#setup">到設定精靈</a>'] : []),
    ];
    return `<tr class="ho-detail"><td colspan="8"><div class="ho-dl">${items.map(([k, v]) => `<div><span class="muted">${esc(k)}</span><span>${esc(v)}</span></div>`).join('')}</div>${extra.join('')}<div class="ho-links">${links.join('')}</div></td></tr>`;
  }

  function rowHtml(r) {
    const open = state.open.has(r.pid);
    const devSub = [r.line, r.where].filter(Boolean).join('・');
    const rateLow = r.rate != null && r.rate < 0.95;
    const changesHtml = r.changes == null ? '—' : r.changes > 0
      ? `<a class="link" href="#quality">${nf(r.changes)} 次</a>`
      : '0';
    return `<tr data-pid="${esc(r.pid)}">
      <th scope="row">${esc(r.name)}<br><span class="muted ho-sub">${esc(r.tag)}</span></th>
      <td data-l="位置">${esc(r.place)}</td>
      <td data-l="設備">${esc(r.device)}${devSub ? `<br><span class="muted ho-sub">${esc(devSub)}</span>` : ''}</td>
      <td data-l="狀態"><span class="${statusCls(r.status)}">${esc(r.status_text)}</span></td>
      <td data-l="最後讀值" class="num">${esc(fmtVal(r))}${r.ts != null ? `<br><span class="muted ho-sub">${esc(stamp(r.ts))}</span>` : ''}</td>
      <td data-l="近 7 天完整率" class="num ${rateLow ? 'warn-t' : ''}">${esc(fmtRate(r))}${r.rate_from ? `<br><span class="muted ho-sub">從 ${esc(md(r.rate_from))} 開始</span>` : ''}</td>
      <td data-l="換表次數" class="num">${changesHtml}</td>
      <td data-l="看設定"><button type="button" class="text" data-ho-open="${esc(r.pid)}" aria-expanded="${open}">${open ? '收起' : '看設定'}</button></td>
    </tr>${open ? detailHtml(r) : ''}`;
  }

  function hasActiveFilter() {
    return state.filter !== 'all' || !!state.line || !!state.qty || !!state.q.trim();
  }

  function syncSortHeaders() {
    document.querySelectorAll('[data-ho-sort]').forEach((btn) => {
      const k = btn.dataset.hoSort, on = state.sort === k;
      const th = btn.closest('th');
      if (th) th.setAttribute('aria-sort', on ? (state.asc ? 'ascending' : 'descending') : 'none');
      const arrow = btn.querySelector('.ho-arr');
      if (arrow) arrow.textContent = on ? (state.asc ? ' ▲' : ' ▼') : '';
    });
  }

  function renderTable() {
    const data = state.data;
    if (!data) return;
    const matched = sortRows(filterRows(data.rows, state), state);
    const shownRows = matched.slice(0, state.limit);
    const info = $('#ho-info');
    if (info) {
      info.innerHTML = `符合 <b>${nf(matched.length)}</b> 個` + (hasActiveFilter() ? ' <button type="button" class="text" id="ho-clear">清除篩選</button>' : '');
      const clr = $('#ho-clear');
      if (clr) clr.onclick = clearFilters;
    }
    const dl = $('#ho-xlsx');
    if (dl) dl.disabled = matched.length === 0;
    const scrollBox = $('#ho-scroll');
    const sx = scrollBox ? scrollBox.scrollLeft : 0;
    const tbody = $('#ho-tbody');
    if (tbody) {
      const had = tbody.contains(document.activeElement) ? document.activeElement.dataset.hoOpen : null;   // 重畫後焦點留在同一顆按鈕
      tbody.innerHTML = shownRows.length
        ? shownRows.map(rowHtml).join('')
        : `<tr><td colspan="8" class="empty">找不到符合條件的點位${hasActiveFilter() ? '　<button type="button" class="text" id="ho-clear2">清除篩選</button>' : ''}</td></tr>`;
      const clr2 = $('#ho-clear2');
      if (clr2) clr2.onclick = clearFilters;
      tbody.querySelectorAll('[data-ho-open]').forEach((b) => {
        b.onclick = () => {
          const pid = b.dataset.hoOpen;
          state.open.has(pid) ? state.open.delete(pid) : state.open.add(pid);
          renderTable();
        };
        if (had && b.dataset.hoOpen === had) b.focus({preventScroll: true});
      });
    }
    if (scrollBox) scrollBox.scrollLeft = sx;
    const more = $('#ho-more');
    if (more) {
      const left = matched.length - shownRows.length;
      more.hidden = left <= 0;
      more.textContent = `再列 ${Math.min(PAGE_STEP, left)} 個（還有 ${nf(left)} 個）`;
    }
    syncSortHeaders();
  }

  function clearFilters() {
    state.q = ''; state.filter = 'all'; state.line = ''; state.qty = ''; state.limit = PAGE_STEP;
    const qEl = $('#ho-q'); if (qEl) qEl.value = '';
    const fEl = $('#ho-filter'); if (fEl) fEl.value = 'all';
    const lEl = $('#ho-line'); if (lEl) lEl.value = '';
    const yEl = $('#ho-qty'); if (yEl) yEl.value = '';
    syncTiles();
    renderTable();
  }

  function syncTiles() {
    const sm = state.data?.summary || {total: 0, problems: 0, low_rate: 0, no_data: 0};
    const vals = {all: sm.total, problem: sm.problems, low: sm.low_rate, no_data: sm.no_data};
    document.querySelectorAll('[data-ho-tile]').forEach((b) => {
      const k = b.dataset.hoTile;
      const num = b.querySelector('b');
      if (num) num.textContent = nf(vals[k]);
      b.setAttribute('aria-pressed', String(state.filter === k));
      if (k === 'problem') num?.classList.toggle('bad-t', vals[k] > 0);
      if (k === 'low' || k === 'no_data') num?.classList.toggle('warn-t', vals[k] > 0);
    });
  }

  function syncSelectOptions(sel, items, allLabel, curVal) {
    if (!sel) return;
    const html = `<option value="">${esc(allLabel)}</option>` + items.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}${x.unit ? `（${esc(x.unit)}）` : ''}</option>`).join('');
    if (sel.dataset.h !== html) {
      sel.innerHTML = html;
      sel.dataset.h = html;
    }
    sel.value = items.some((x) => x.id === curVal) ? curVal : '';
  }

  function mountShell() {
    $('#view').innerHTML = `
      <div class="row ho-tiles">
        <button type="button" class="card tile ho-tile" data-ho-tile="all" aria-pressed="true"><span class="muted">全部點位</span><b>0</b><span class="muted">含感測器與虛擬點位</span></button>
        <button type="button" class="card tile ho-tile" data-ho-tile="problem" aria-pressed="false"><span class="muted">有問題</span><b>0</b><span class="muted">點一下只看有問題的</span></button>
        <button type="button" class="card tile ho-tile" data-ho-tile="low" aria-pressed="false"><span class="muted">完整率低於 95%</span><b>0</b><span class="muted">近 7 天有缺漏</span></button>
        <button type="button" class="card tile ho-tile" data-ho-tile="no_data" aria-pressed="false"><span class="muted">還沒有資料</span><b>0</b><span class="muted">尚未收到任何讀值</span></button>
      </div>
      <section class="card">
        <div class="tools ho-bar">
          <label>搜尋<input type="search" id="ho-q" placeholder="名稱、點名、位置、設備、線路" aria-label="搜尋點位"></label>
          <label>看哪些<select id="ho-filter">${FILTERS.map(([k, n]) => `<option value="${k}">${n}</option>`).join('')}</select></label>
          <label>線路<select id="ho-line"><option value="">全部線路</option></select></label>
          <label>量測項目<select id="ho-qty"><option value="">全部量測項目</option></select></label>
          <div class="ho-actions">
            <span id="ho-info" class="muted" role="status"></span>
            <button type="button" class="main" id="ho-xlsx">下載 Excel</button>
          </div>
        </div>
        <p id="ho-msg" role="status" class="muted" hidden></p>
        <div class="scroll" id="ho-scroll">
          <table class="stack ho-tbl">
            <thead>
              <tr>
                <th scope="col"><button type="button" class="text ho-sort" data-ho-sort="default">點位<span class="ho-arr"></span></button></th>
                <th scope="col"><button type="button" class="text ho-sort" data-ho-sort="place">位置<span class="ho-arr"></span></button></th>
                <th scope="col">設備</th>
                <th scope="col">狀態</th>
                <th scope="col" class="num"><button type="button" class="text ho-sort" data-ho-sort="ts">最後讀值<span class="ho-arr"></span></button></th>
                <th scope="col" class="num"><button type="button" class="text ho-sort" data-ho-sort="rate">近 7 天完整率<span class="ho-arr"></span></button></th>
                <th scope="col" class="num">換表次數</th>
                <th scope="col">看設定</th>
              </tr>
            </thead>
            <tbody id="ho-tbody"></tbody>
          </table>
        </div>
        <div class="ho-foot"><button type="button" id="ho-more" hidden></button></div>
      </section>`;

    $('#ho-q').value = state.q;
    $('#ho-filter').value = state.filter;
    $('#ho-q').oninput = (e) => { state.q = e.target.value; state.limit = PAGE_STEP; renderTable(); };
    $('#ho-filter').onchange = (e) => { state.filter = e.target.value; state.limit = PAGE_STEP; syncTiles(); renderTable(); };
    $('#ho-line').onchange = (e) => { state.line = e.target.value; state.limit = PAGE_STEP; renderTable(); };
    $('#ho-qty').onchange = (e) => { state.qty = e.target.value; state.limit = PAGE_STEP; renderTable(); };
    document.querySelectorAll('[data-ho-tile]').forEach((b) => {
      b.onclick = () => {
        const k = b.dataset.hoTile;
        state.filter = state.filter === k && k !== 'all' ? 'all' : k;
        state.limit = PAGE_STEP;
        $('#ho-filter').value = state.filter;
        syncTiles();
        renderTable();
      };
    });
    document.querySelectorAll('[data-ho-sort]').forEach((b) => {
      b.onclick = () => {
        const k = b.dataset.hoSort;
        if (k === 'default') { state.sort = 'default'; state.asc = true; }
        else if (state.sort === k) state.asc = !state.asc;
        else { state.sort = k; state.asc = k === 'place' || k === 'rate'; }
        renderTable();
      };
    });
    $('#ho-more').onclick = () => { state.limit += PAGE_STEP; renderTable(); };
    $('#ho-xlsx').onclick = async () => {
      if (!state.data) return;
      const msg = $('#ho-msg'), btn = $('#ho-xlsx');
      const matched = sortRows(filterRows(state.data.rows, state), state);
      if (!matched.length) return;
      const {fileName, payload} = buildExport(state.data, matched, state);
      btn.disabled = true;
      msg.hidden = false; msg.className = 'muted'; msg.textContent = '正在產生 Excel…';
      try {
        const r = await fetch('api/table.xlsx', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-EMS': '1'}, body: JSON.stringify(payload)});
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || '下載失敗（' + r.status + '）');
        const blob = await r.blob();
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = fileName.replace(/[\\/:*?"<>|]/g, '_');
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 60000);
        msg.className = 'good'; msg.textContent = `已下載 ${nf(matched.length)} 個點位`;
      } catch (e) {
        msg.className = 'bad-t'; msg.textContent = e instanceof TypeError ? '連不到收集主機' : e.message;
      } finally {
        btn.disabled = false;
      }
    };
  }

  async function page(alive, first) {
    if (first || !$('#ho-tbody')) mountShell();
    const data = await api('handover');
    if (!alive()) return;
    state.data = data;
    $('#subtitle').textContent = `${stamp(data.now)} 更新・完整率算到 ${hm(data.rate_at)}`;
    syncSelectOptions($('#ho-line'), data.lines || [], '全部線路', state.line);
    state.line = $('#ho-line').value;
    syncSelectOptions($('#ho-qty'), data.quantities || [], '全部量測項目', state.qty);
    state.qty = $('#ho-qty').value;
    syncTiles();
    renderTable();
  }

  PAGES.handover = ['點交總表', page, 60000];
  return {state, filterRows, sortRows, buildExport, fmtVal, fmtRate, fmtRateNum, fmtInterval, fmtOtherEvents, statusCls, rowHtml, detailHtml};
})();
