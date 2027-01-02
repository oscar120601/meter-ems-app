'use strict';
// 趨勢圖、綜合圖和歷史趨勢頁共用的規則：間隔能不能選、點位放哪一邊的軸、軸的範圍和提醒。都是純計算，不碰畫面
const Plot = (() => {
  const DAY = 86400, CELLS = 1500, NAMES = {L: '主軸', R: '副軸'};
  const IV = [60, 300, 600, 900, 1800, 3600, DAY];
  const every = (b) => b >= DAY ? '每天' : b >= 3600 ? `每 ${b / 3600} 小時` : `每 ${b / 60} 分鐘`;

  // ---------------------------------------------------------------- 間隔
  const ivBad = (span, b) => span / b > CELLS ? '期間太長' : span / b < 2 ? '期間太短' : '';
  // [秒數, 顯示的字, 能不能選]。auto 是目前自動用的間隔
  const ivOptions = (span, auto = 0) => [[0, auto ? `自動（${every(auto)}）` : '自動', true], ...IV.map((b) => { const bad = ivBad(span, b); return [b, every(b) + (bad ? `（${bad}）` : ''), !bad]; })];
  // 人選的間隔沒有照用時，說明原因
  const ivWhy = (why, want, got) => {
    const t = {long: `期間太長，放不下${every(want)}一格`, slow: `設備沒有讀到${every(want)}這麼密`, demand: '15 分鐘平均最細就是每 15 分鐘一格', old: `這段期間沒有${every(want)}的資料`}[why];
    return t ? `${t}，改用${every(got)}` : '';
  };
  // 合計和虛擬點位要先相加才能取最大、最小；相加用的是幾秒的平均，粗的時候要寫出來
  const stepNote = (step, bucket) => !(step > 60) ? '' : step >= bucket ? `合計最細只有${every(step)}的平均，取最大或最小會和平均相同` : `合計先算${every(step)}的平均，再取最大或最小`;
  // 用量一格多長：只有 15 分鐘、1 小時、1 天三種。want 是人選的，0 是自動
  const usageCell = (want, span) => Math.max(want ? (want <= 900 ? 900 : want <= 3600 ? 3600 : DAY) : span < 3 * 3600 ? 900 : span <= 2 * DAY ? 3600 : DAY, span > 16 * DAY ? DAY : 900);

  // ---------------------------------------------------------------- 主軸、副軸
  const fam = (u) => u === 'kWh' ? 'kW' : u;                                // 功率和用電量放同一邊
  // 下一個點位放哪一邊：同單位跟著走，主軸還空著就用主軸，其他放副軸
  function nextSide(unit, have) {
    const same = have.find((x) => fam(x.unit) === fam(unit));
    return same ? same.side : have.some((x) => x.side === 'L') ? 'R' : 'L';
  }
  const sides = (list) => { const have = []; list.forEach((x) => have.push({unit: x.unit, side: NAMES[x.side] ? x.side : nextSide(x.unit, have)})); return have.map((x) => x.side); };

  const val = (v) => v === '' || v == null || !Number.isFinite(+v) ? null : +v;
  const axErr = (a = {}) => { const lo = val(a.lo), hi = val(a.hi); return lo != null && hi != null && lo >= hi ? '最小值要比最大值小' : ''; };
  const nice = (v) => { const e = 10 ** Math.floor(Math.log10(v)); return +([1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((n) => n * e >= v * (1 - 1e-9)) * e).toPrecision(6); };
  const tidy = (v) => Math.abs(v) < 1e-9 ? 0 : +v.toPrecision(10);
  // rows：放在這一邊的線，[{unit, style, values}]；set：人填的 {lo, hi}。固定切 5 格，左右兩軸的格線才會對齊
  function axisRange(rows, set = {}) {
    if (!rows.length) return null;
    let lo = Infinity, hi = -Infinity;
    rows.forEach((r) => r.values.forEach((v) => { if (v != null) { if (v < lo) lo = v; if (v > hi) hi = v; } }));
    const any = lo <= hi, seen = [lo, hi], bar = rows.some((r) => r.style === 'bar'), temp = rows.every((r) => r.temp ?? r.unit === '°C'), one = 1 / (rows[0].k || 1);        // one：換單位後，原本的「1」有多大
    if (!any) [lo, hi] = [0, 1];
    // 柱狀和面積從 0 畫起；只有溫度的軸例外，0°C 不代表「沒有」。只有線條時，數值離 0 不遠才帶到 0
    if (bar || !temp && (rows.some((r) => r.style === 'area') || lo >= 0 && lo < hi * .6)) { lo = Math.min(0, lo); hi = Math.max(0, hi); }
    if (hi === lo) { const pad = Math.max(Math.abs(hi) * .05, .5 * one); if (lo !== 0 || !bar) lo -= lo === 0 ? 0 : pad; hi += pad; }
    let step = nice((hi - lo) / 5), min = Math.floor(lo / step + 1e-9) * step;
    while (min + 5 * step < hi - 1e-9 * Math.max(1, Math.abs(hi))) { step = nice(step * 1.05); min = Math.floor(lo / step + 1e-9) * step; }
    let max = min + 5 * step;
    if (!axErr(set)) {
      const a = val(set.lo), b = val(set.hi);
      if (a != null) min = a;
      if (b != null) max = b;
      if (min >= max) { if (a != null) max = min + 5 * nice(Math.max(1, Math.abs(min)) * .1); else min = max - 5 * nice(Math.max(1, Math.abs(max)) * .1); }       // 只填一邊，而且填到資料的另一頭
    }
    [min, max] = [tidy(min), tidy(max)];
    const e = (max - min) * 1e-9;
    return {min, max, step: (max - min) / 5, out: any && (seen[0] < min - e || seen[1] > max + e), bar, units: [...new Set(rows.map((r) => r.unit).filter(Boolean))]};
  }
  // ---------------------------------------------------------------- 換單位（只換顯示）。u 是 {id, name, k, add}，標準值 = 顯示值 × k + add
  const unitOf = (Q, id) => { const u = id && (Q.units || []).slice(1).find((x) => x[0] === id); return u ? {id, name: u[2], k: u[3], add: u[4]} : {id: '', name: Q.unit || '', k: 1, add: 0}; };
  const toUnit = (v, u) => v == null ? null : u.id ? (v - u.add) / u.k : v;
  const reUnit = (v, from, to) => tidy((v * from.k + from.add - to.add) / to.k);
  const zeros = (u) => Math.max(0, Math.ceil(Math.log10(u.k) - 1e-9));       // 換成大單位，小數要多留幾位
  const unitDigits = (d, u) => u.id ? Math.min(4, Math.max(0, d + Math.round(Math.log10(u.k)))) : d;
  // 同一邊、同一種量用同一個單位，柱子和線的高低才能比。rows：[{side, kind, unit}]，照第一個的
  const sameUnits = (rows) => rows.map((r) => rows.find((x) => x.side === r.side && x.kind === r.kind).unit || '');
  // 資料點的大小。gap 是兩點在畫面上的距離（像素）；太密就不畫
  const dotSize = (gap) => gap >= 8 - 1e-6 ? 7 : gap >= 4 - 1e-6 ? 4 : 0;
  // 前後都沒有資料的單獨一筆：線畫不出來，要另外畫點。data 是 [[時間, 值]]
  const alone = (data) => data.filter((x, i) => x[1] != null && data[i - 1]?.[1] == null && data[i + 1]?.[1] == null);
  // 圖下方要說的事：[{side, kind, text, unit}]
  function warnings(side, rows, r) {
    if (!r) return [];
    const out = [], n = NAMES[side];
    if (r.out) out.push({side, kind: 'out', text: `${n}有數值超出設定的範圍，圖上看不到完整的線或柱子`});
    if (r.bar && (r.min > 0 || r.max < 0)) out.push({side, kind: 'zero', text: `${n}的範圍沒有包含 0，柱狀的高度比例會失真`});
    const top = r.units.map((u) => [u, rows.filter((x) => x.unit === u).reduce((m, x) => x.values.reduce((k, v) => v == null ? k : Math.max(k, Math.abs(v)), m), 0)]).filter((x) => x[1] > 0).sort((a, b) => b[1] - a[1]);
    if (top.length > 1 && top[0][1] >= 10 * top.at(-1)[1]) out.push({side, kind: 'flat', unit: top.at(-1)[0], text: `${n}的 ${top.at(-1)[0]} 比 ${top[0][0]} 小很多，較小的那條會看起來是平的，建議換到另一邊`});
    return out;
  }
  return {DAY, CELLS, IV, NAMES, every, ivBad, ivOptions, ivWhy, stepNote, usageCell, fam, nextSide, sides, val, axErr, axisRange, unitOf, toUnit, reUnit, zeros, unitDigits, sameUnits, dotSize, alone, warnings};
})();
