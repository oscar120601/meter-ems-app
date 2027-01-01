'use strict';
// 儀表板排版與共用工具：並排縮寬計算、自動排整齊、最小寬高、復原歷程、內嵌 SVG 圖示與配色縮圖
const BoardLayout = (() => {
  const COLS = 12;
  const WIDTH_PRESETS = [[3, '1/4'], [4, '1/3'], [6, '1/2'], [8, '2/3'], [12, '整列']];

  // 各小部件合理的最小寬高（欄 × 列）；已存小部件若比這個小，由 minSizeOf 保留原值不硬撐大
  const MIN_SIZES = {
    kpi: [4, 4], number: [2, 3], gauge: [3, 4], compare: [3, 4], progress: [3, 4], table: [4, 3],
    trend: [4, 4], mixed: [4, 4], usage: [4, 4], pie: [3, 4], rank: [3, 4], heat: [4, 4], week: [4, 4], flow: [4, 4],
    scatter: [4, 4], hist: [4, 4], duration: [4, 4], phase: [5, 4], picture: [4, 4],
    alerts: [4, 3], demand: [3, 4], offline: [3, 3], issues: [4, 3], lamps: [3, 3], remind: [3, 3],
    cost: [4, 5], contract: [4, 4], forecast: [4, 5], chiller: [4, 5], saving: [4, 4],
    note: [2, 3], clock: [2, 3],
  };

  function minSizeOf(w) {
    const def = MIN_SIZES[w && w.type] || [3, 3];
    const cw = w && w.w > 0 ? w.w : def[0];
    const ch = w && w.h > 0 ? w.h : def[1];
    return [Math.min(def[0], cw), Math.min(def[1], ch)];
  }

  // 獨立的並排縮寬計算：輸入同一列由左到右的 [{id, w, minW}]，總寬超過 cols 時依可縮空間平均縮小，不低於 minW
  function fitRow(items, cols = COLS) {
    if (!items || !items.length) return {ok: true, items: []};
    const norm = items.map((it) => {
      const minW = Math.max(1, Math.min(cols, Math.round(it.minW ?? 2)));
      const w = Math.max(minW, Math.min(cols, Math.round(it.w ?? minW)));
      return {id: it.id, w, minW};
    });
    const sumMin = norm.reduce((a, b) => a + b.minW, 0);
    if (sumMin > cols) {
      return {ok: false, reason: `這一列小部件的最小寬度合計 ${sumMin} 欄，超過 ${cols} 欄，放不下，已換到下一列`};
    }
    const ws = norm.map((it) => it.w);
    let over = ws.reduce((a, b) => a + b, 0) - cols;
    while (over > 0) {
      let best = -1;
      for (let i = 0; i < ws.length; i++) {
        if (ws[i] <= norm[i].minW) continue;
        const slack = ws[i] - norm[i].minW;
        if (best < 0 || slack > ws[best] - norm[best].minW || (slack === ws[best] - norm[best].minW && ws[i] > ws[best])) {
          best = i;
        }
      }
      if (best < 0) break;
      ws[best]--;
      over--;
    }
    let x = 0;
    const out = norm.map((it, i) => {
      const placed = {id: it.id, x, w: ws[i], minW: it.minW};
      x += ws[i];
      return placed;
    });
    return {ok: true, items: out};
  }

  // 把同一水平範圍內上下疊放的小部件合成一欄，避免並排時拆散上下結構
  function groupColumns(peers) {
    const sorted = [...peers].sort((a, b) => a.x - b.x || a.y - b.y);
    const cols = [];
    sorted.forEach((p) => {
      const px1 = p.x + p.w;
      const hit = cols.find((c) => p.x < c.x1 && px1 > c.x0);
      if (hit) {
        hit.members.push(p);
        hit.x0 = Math.min(hit.x0, p.x);
        hit.x1 = Math.max(hit.x1, px1);
      } else {
        cols.push({members: [p], x0: p.x, x1: px1});
      }
    });
    return cols.map((c, idx) => {
      const w = c.x1 - c.x0;
      // 同一欄內若有多個小部件，取每個垂直切面上同時存在的小部件最小寬度總和的最大值
      let minW = 1;
      const ys = [...new Set(c.members.flatMap((m) => [m.y, m.y + m.h]))].sort((a, b) => a - b);
      for (let i = 0; i < ys.length - 1; i++) {
        const mid = (ys[i] + ys[i + 1]) / 2;
        const sum = c.members.filter((m) => m.y <= mid && m.y + m.h > mid).reduce((a, m) => a + minSizeOf(m)[0], 0);
        if (sum > minW) minW = sum;
      }
      return {id: 'col_' + idx, members: c.members, x0: c.x0, w, minW};
    });
  }

  const byReading = (ws) => [...ws].sort((a, b) => a.y - b.y || a.x - b.x);

  // 依 order 的先後，由上往下把每個小部件放到不重疊的最高位置（和 GridStack 往上靠的規則相同），回傳仍照 widgets 原本的順序
  function stack(widgets, order) {
    const floor = Array(COLS).fill(0), ys = new Map();
    order.forEach((w) => {
      const x1 = Math.min(COLS, w.x + w.w), y = Math.max(0, ...floor.slice(w.x, x1));
      ys.set(w.id, y);
      floor.fill(y + w.h, w.x, x1);
    });
    return widgets.map((w) => ({...w, y: ys.get(w.id)}));
  }

  // 位置重疊時由 firstId 優先，其他往下讓，結果不受存檔順序影響
  function settle(widgets, firstId) {
    return stack(widgets, [...widgets].sort((a, b) => a.y - b.y || (b.id === firstId) - (a.id === firstId) || a.x - b.x));
  }

  // 把 dragId 並排到 targetId 的左邊或右邊，同一列其餘欄位（含上下疊放）一起縮寬並維持上下關係
  function placeBeside(widgets, dragId, targetId, side = 'right', cols = COLS) {
    const drag = widgets.find((w) => w.id === dragId);
    const target = widgets.find((w) => w.id === targetId);
    if (!drag || !target || dragId === targetId) return {ok: false, reason: '找不到目標小部件'};
    const rowY = target.y;
    const peers = widgets.filter((w) => w.id !== dragId && w.y < target.y + target.h && w.y + w.h > target.y);
    const clusters = groupColumns(peers);
    const dragCluster = {id: dragId, members: [drag], x0: drag.x, w: drag.w, minW: minSizeOf(drag)[0], isDrag: true};
    const ordered = [];
    let inserted = false;
    clusters.forEach((cl) => {
      if (cl.members.some((m) => m.id === targetId)) {
        if (side === 'left') ordered.push(dragCluster, cl);
        else ordered.push(cl, dragCluster);
        inserted = true;
      } else {
        ordered.push(cl);
      }
    });
    if (!inserted) ordered.push(dragCluster);
    const fit = fitRow(ordered.map((cl) => ({id: cl.id, w: cl.w, minW: cl.minW})), cols);
    if (!fit.ok) return fit;
    const byCol = new Map(fit.items.map((it) => [it.id, it]));
    const updates = new Map();
    ordered.forEach((cl) => {
      const m = byCol.get(cl.id);
      if (cl.isDrag) {
        updates.set(dragId, {x: m.x, y: rowY, w: m.w});
      } else {
        // 整欄一起移動與縮寬：同欄內單一佔滿的部件直接套用欄寬，若有水平並排子部件則依該子列重算
        const ys = [...new Set(cl.members.map((x) => x.y))];
        ys.forEach((y) => {
          const sameY = cl.members.filter((x) => x.y === y).sort((a, b) => a.x - b.x);
          if (sameY.length === 1) {
            updates.set(sameY[0].id, {x: m.x, y: sameY[0].y, w: m.w});
          } else {
            const sub = fitRow(sameY.map((x) => ({id: x.id, w: x.w, minW: minSizeOf(x)[0]})), m.w);
            if (sub.ok) sub.items.forEach((si) => updates.set(si.id, {x: m.x + si.x, y, w: si.w}));
          }
        });
      }
    });
    const next = widgets.map((w) => {
      const u = updates.get(w.id);
      return u ? {...w, x: u.x, y: u.y, w: u.w} : {...w};
    });
    return {ok: true, widgets: settle(next, dragId), placed: byCol.get(dragId), row: fit.items};
  }

  // 真的放不下時：那一列不動，被拖的放到那一列正下方，再下面的往下讓
  function placeBelowRow(widgets, dragId, targetId) {
    const target = widgets.find((w) => w.id === targetId);
    if (!target) return null;
    const row = widgets.filter((w) => w.id !== dragId && w.y < target.y + target.h && w.y + w.h > target.y);
    const y = Math.max(...row.map((w) => w.y + w.h));
    return settle(widgets.map((w) => (w.id === dragId ? {...w, x: 0, y} : w)), dragId);
  }

  // 鍵盤上下移動：排到同欄相鄰小部件的後面或前面；已經到底或到頂時回傳 null
  function moveVertical(widgets, id, dy) {
    const cur = widgets.find((w) => w.id === id);
    if (!cur || !dy) return null;
    const near = widgets.filter((o) => o.id !== id && o.x < cur.x + cur.w && o.x + o.w > cur.x
      && (dy > 0 ? o.y >= cur.y + cur.h : o.y + o.h <= cur.y));
    if (!near.length) return null;
    const edge = dy > 0 ? Math.min(...near.map((o) => o.y)) : Math.max(...near.map((o) => o.y + o.h));
    const band = near.filter((o) => (dy > 0 ? o.y : o.y + o.h) === edge);
    const order = byReading(widgets.filter((w) => w.id !== id));
    const at = band.map((o) => order.indexOf(o));
    order.splice(dy > 0 ? Math.max(...at) + 1 : Math.min(...at), 0, cur);
    return stack(widgets, order);
  }

  // 拖到某列空白處、但差幾欄放不下時，自動縮成那個空位的寬度（不低於 minW）
  function fitIntoGap(widgets, dragId, dropX, dropY, cols = COLS) {
    const drag = widgets.find((w) => w.id === dragId);
    if (!drag) return null;
    const minW = minSizeOf(drag)[0];
    const occ = Array(cols).fill(false);
    widgets.forEach((w) => {
      if (w.id === dragId) return;
      if (w.y < dropY + drag.h && w.y + w.h > dropY) {
        for (let c = Math.max(0, w.x); c < Math.min(cols, w.x + w.w); c++) occ[c] = true;
      }
    });
    const x = Math.max(0, Math.min(cols - 1, Math.floor(dropX)));
    if (occ[x]) return null;
    let l = x, r = x;
    while (l > 0 && !occ[l - 1]) l--;
    while (r + 1 < cols && !occ[r + 1]) r++;
    const gapW = r - l + 1;
    if (gapW >= drag.w || gapW < minW) return null;
    return {x: l, y: dropY, w: gapW};
  }

  // 自動排整齊：保留閱讀順序（上到下、左到右），緊密貼齊各列並消除多餘空白
  function tidyLayout(widgets, cols = COLS) {
    const sorted = [...widgets].sort((a, b) => a.y - b.y || a.x - b.x);
    const out = [];
    let y = 0;
    let row = [];
    let rowW = 0;
    const flush = () => {
      if (!row.length) return;
      let x = 0;
      const rowH = Math.max(...row.map((w) => w.h));
      row.forEach((w) => {
        out.push({...w, x, y});
        x += w.w;
      });
      y += rowH;
      row = [];
      rowW = 0;
    };
    sorted.forEach((w) => {
      const clampedW = Math.max(1, Math.min(cols, w.w));
      if (row.length && rowW + clampedW > cols) flush();
      row.push({...w, w: clampedW});
      rowW += clampedW;
    });
    flush();
    return out;
  }

  // 復原堆疊（保留最近 30 步）
  class UndoStack {
    constructor(max = 30) {
      this.max = max;
      this.stack = [];
    }
    get size() { return this.stack.length; }
    get canUndo() { return this.stack.length > 0; }
    push(snapshot) {
      this.stack.push(JSON.parse(JSON.stringify(snapshot)));
      if (this.stack.length > this.max) this.stack.shift();
    }
    undo() {
      return this.stack.length ? this.stack.pop() : null;
    }
    clear() { this.stack = []; }
  }

  // 一致的線條圖示（全部內嵌 SVG，不連外部網站）
  const svg = (paths, size = 16) =>
    `<svg width="${size}" height="${size}" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
  const ICONS = {
    expand: svg('<path d="M12.5 3.5h4v4M7.5 16.5h-4v-4M16.5 3.5l-5 5M3.5 16.5l5-5"/>'),
    download: svg('<path d="M10 3.5v9m0 0l-3.5-3.5M10 12.5l3.5-3.5M4 16.5h12"/>'),
    settings: svg('<circle cx="10" cy="10" r="2.8"/><path d="M10 3.2v1.6m0 10.4v1.6M3.2 10h1.6m10.4 0h1.6M5.2 5.2l1.1 1.1m7.4 7.4l1.1 1.1M14.8 5.2l-1.1 1.1m-7.4 7.4l-1.1 1.1"/>'),
    copy: svg('<rect x="7" y="7" width="9.5" height="9.5" rx="1.6"/><path d="M13 7V5.1A1.6 1.6 0 0 0 11.4 3.5H5.1A1.6 1.6 0 0 0 3.5 5.1v6.3A1.6 1.6 0 0 0 5.1 13H7"/>'),
    trash: svg('<path d="M4 5.5h12M8 5.5V4a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v1.5M6 5.5l.7 10.2a1.3 1.3 0 0 0 1.3 1.3h4a1.3 1.3 0 0 0 1.3-1.3L14 5.5M8.5 9v5M11.5 9v5"/>'),
    pencil: svg('<path d="M13.8 3.6a1.7 1.7 0 0 1 2.4 2.4L7 15.2l-3.5.9.9-3.5 9.4-9z"/>', 14),
    close: svg('<path d="M5 5l10 10M15 5L5 15"/>'),
    undo: svg('<path d="M4.5 8.5H12a4 4 0 1 1 0 8H8.5M4.5 8.5L8 5M4.5 8.5L8 12"/>'),
    tidy: svg('<rect x="3" y="3.5" width="6" height="5.5" rx="1"/><rect x="11" y="3.5" width="6" height="5.5" rx="1"/><rect x="3" y="11" width="14" height="5.5" rx="1"/>'),
    more: svg('<circle cx="5" cy="10" r="1.4" fill="currentColor" stroke="none"/><circle cx="10" cy="10" r="1.4" fill="currentColor" stroke="none"/><circle cx="15" cy="10" r="1.4" fill="currentColor" stroke="none"/>'),
    table: svg('<rect x="3" y="4" width="14" height="12" rx="1.5"/><path d="M3 8.5h14M8.5 8.5V16"/>'),
    chart: svg('<path d="M3.5 15.5h13M5.5 12l3-4 3 2.5 3.5-5"/>'),
  };

  // 配色選擇用的縮小儀表板預覽（依這個儀表板的實際小部件位置與類型繪製縮圖；空版面時用堆疊柱＋折線）
  function previewSvg(colors, safe = false, widgets = null) {
    const cs = (colors && colors.length ? colors : ['var(--c1)']).slice(0, 6);
    const c = (i) => cs[i % cs.length];
    const dash = ['', '4 2', '2 2', '6 2 2 2'];
    if (Array.isArray(widgets) && widgets.length) {
      const ws = [...widgets].sort((a, b) => a.y - b.y || a.x - b.x).slice(0, 8);
      const maxY = Math.max(4, ...ws.map((w) => (w.y || 0) + (w.h || 4)));
      const W = 182, H = 68, sx = W / COLS, sy = Math.min(H / maxY, 8);
      const totalH = Math.min(H, maxY * sy), offY = Math.max(0, (H - totalH) / 2);
      const shapes = ws.map((w, idx) => {
        const x = (w.x || 0) * sx + 1.5, y = offY + (w.y || 0) * sy + 1.5;
        const bw = Math.max(10, (w.w || 4) * sx - 3), bh = Math.max(8, (w.h || 4) * sy - 3);
        let inner = '';
        if (w.type === 'pie') {
          const r = Math.max(3, Math.min(bw, bh) * 0.34), cx = x + bw / 2, cy = y + bh / 2;
          const p = 2 * Math.PI * r;
          inner = [0.45, 0.3, 0.25].map((f, i, a) => {
            const off = a.slice(0, i).reduce((s, v) => s + v, 0) * p;
            return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="none" stroke="${c(i)}" stroke-width="${Math.max(2, r * 0.45).toFixed(1)}" stroke-dasharray="${(f * p).toFixed(1)} ${p.toFixed(1)}" stroke-dashoffset="${(-off).toFixed(1)}"/>`;
          }).join('');
        } else if (w.type === 'gauge') {
          const r = Math.max(3, Math.min(bw, bh) * 0.36), cx = x + bw / 2, cy = y + bh * 0.62;
          inner = `<path d="M ${(cx - r).toFixed(1)} ${cy.toFixed(1)} A ${r.toFixed(1)} ${r.toFixed(1)} 0 0 1 ${(cx + r).toFixed(1)} ${cy.toFixed(1)}" fill="none" stroke="${c(0)}" stroke-width="2.5" stroke-linecap="round"/>`;
        } else if (['usage', 'rank', 'cost', 'contract', 'compare', 'progress'].includes(w.type)) {
          const n = Math.min(5, Math.max(2, Math.floor((bw - 4) / 6))), gap = (bw - 4) / n;
          inner = Array.from({length: n}, (_, i) => {
            const h = Math.max(3, (bh - 5) * (0.45 + ((i * 37 + idx * 17) % 50) / 100));
            return `<rect x="${(x + 2 + i * gap).toFixed(1)}" y="${(y + bh - 2 - h).toFixed(1)}" width="${Math.max(2, gap - 1.5).toFixed(1)}" height="${h.toFixed(1)}" rx="0.8" fill="${c((i + idx) % cs.length)}"/>`;
          }).join('');
        } else if (['kpi', 'number', 'clock', 'lamps'].includes(w.type)) {
          inner = `<rect x="${(x + 3).toFixed(1)}" y="${(y + bh * 0.35).toFixed(1)}" width="${Math.max(6, bw * 0.55).toFixed(1)}" height="${Math.max(2.5, bh * 0.25).toFixed(1)}" rx="1" fill="${c(idx % cs.length)}"/>`;
        } else {
          const pts = (s) => [0, 0.25, 0.5, 0.75, 1].map((t, j) => `${(x + 2 + t * (bw - 4)).toFixed(1)} ${(y + bh - 3 - (bh - 6) * (0.25 + 0.55 * (((j * 29 + s * 19 + idx * 11) % 10) / 10))).toFixed(1)}`).join(' L');
          inner = [0, 1, 2].map((s) => `<path d="M${pts(s)}" fill="none" stroke="${c((s + idx) % cs.length)}" stroke-width="1.6" stroke-linecap="round"${safe && dash[s] ? ` stroke-dasharray="${dash[s]}"` : ''}/>`).join('');
        }
        return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="2.5" fill="var(--card)" stroke="var(--line)" stroke-width="0.8"/>${inner}`;
      }).join('');
      return `<svg class="pal-svg" viewBox="0 0 ${W} ${H}" aria-hidden="true">${shapes}</svg>`;
    }
    const bars = [
      [12, 10, 8, 7, 6],
      [9, 11, 9, 6, 5],
      [14, 9, 10, 7, 6],
      [11, 10, 8, 8, 5],
      [15, 11, 9, 7, 7],
    ];
    let rects = '';
    bars.forEach((col, xi) => {
      let y = 58;
      col.forEach((h, si) => {
        y -= h;
        rects += `<rect x="${8 + xi * 15}" y="${y}" width="11" height="${h - 1}" rx="1" fill="${c(si)}"/>`;
      });
    });
    const lines = [
      [0, 'M92 44 L109 36 L126 40 L143 24 L160 28 L174 14'],
      [1, 'M92 49 L109 44 L126 36 L143 39 L160 22 L174 25'],
      [2, 'M92 54 L109 49 L126 46 L143 34 L160 36 L174 28'],
      [3, 'M92 57 L109 53 L126 51 L143 45 L160 44 L174 37'],
    ].map(([i, d]) => `<path d="${d}" fill="none" stroke="${c(i)}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"${safe && dash[i] ? ` stroke-dasharray="${dash[i]}"` : ''}/>`).join('');
    return `<svg class="pal-svg" viewBox="0 0 182 64" aria-hidden="true"><line x1="6" y1="58" x2="82" y2="58" stroke="var(--line)" stroke-width="1"/><line x1="90" y1="58" x2="176" y2="58" stroke="var(--line)" stroke-width="1"/>${rects}${lines}</svg>`;
  }

  return {COLS, WIDTH_PRESETS, MIN_SIZES, minSizeOf, fitRow, groupColumns, placeBeside, placeBelowRow, moveVertical, fitIntoGap, tidyLayout, UndoStack, ICONS, previewSvg};
})();
