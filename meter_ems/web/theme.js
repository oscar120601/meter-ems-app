'use strict';
// 外觀（跟隨系統／淺色／深色）與集中色表；在樣式表之前載入，避免先閃一下另一種顏色
const Theme = (() => {
  const KEY = 'ems-theme';
  const MODES = ['auto', 'light', 'dark'];
  // 8 組配色（任務單 D 4.4 定案）：[名稱, 淺色底 6 色, 深色底 6 色]
  const PALETTES = {
    delta:  ['台達藍',   ['#0373eb', '#0f7675', '#1822a3', '#004934', '#659aba', '#614884'], ['#2685ff', '#8cf1fb', '#676ba5', '#00dda2', '#58a8c6', '#cbbcff']],
    fresh:  ['森林',     ['#1eaa36', '#797837', '#00a59e', '#256500', '#247184', '#483c0e'], ['#3e8343', '#e2ea00', '#15f6d4', '#57b71e', '#15a1c2', '#c0bc80']],
    warm:   ['暖陽',     ['#b68e03', '#e05d93', '#62067c', '#612c00', '#646f00', '#8c4b74'], ['#fde482', '#bc3181', '#fecaff', '#a95f01', '#a6b604', '#ff73bd']],
    nature: ['大地',     ['#622b01', '#396227', '#ab9145', '#194758', '#836b58', '#3ba391'], ['#8a6a54', '#90bf80', '#fadb90', '#3596ab', '#c88b58', '#89eeda']],
    vivid:  ['鮮明',     ['#9803f9', '#125d00', '#fd1e98', '#019af0', '#829e02', '#133781'], ['#9809fb', '#3ac526', '#c92376', '#1dc0ff', '#c7e722', '#7682e7']],
    soft:   ['柔和',     ['#c07c8f', '#1e5b3a', '#7469a4', '#747836', '#489eb7', '#653b64'], ['#ffc6d4', '#7fc095', '#b2aded', '#9b8c49', '#97e6ff', '#a37bae']],
    wall:   ['大螢幕',   ['#09727b', '#d033bb', '#374300', '#520090', '#12a962', '#4792ff'], ['#80fffd', '#fb69d4', '#a5f507', '#d9c1ff', '#13cb7c', '#4aaaff']],
    safe:   ['色盲友善', ['#bb388e', '#646700', '#0271e7', '#3ba48d', '#6726af', '#004651'], ['#b7368b', '#827200', '#086de1', '#01ba99', '#b68afd', '#9dedff']],
  };
  const HEAT = {
    dark:  [[24, 41, 68], [57, 135, 229], [214, 232, 255]],
    light: [[226, 236, 250], [56, 130, 240], [15, 58, 138]],
  };
  const HEX = /^#[0-9a-f]{6}$/i;
  const mq = typeof matchMedia === 'function' ? matchMedia('(prefers-color-scheme: dark)') : {matches: true};
  const listeners = new Set();
  let mode = 'auto';
  try {
    const saved = localStorage.getItem(KEY);
    if (MODES.includes(saved)) mode = saved;
  } catch { /* 瀏覽器不給存偏好時，沿用預設 */ }

  const resolve = (m = mode) => m === 'auto' ? (mq.matches ? 'dark' : 'light') : m;
  let active = resolve();
  document.documentElement.dataset.theme = active;

  const syncSelects = () => document.querySelectorAll('[data-theme-pick]').forEach((s) => { s.value = mode; });

  function notify() {
    syncSelects();
    listeners.forEach((fn) => { try { fn(active); } catch { /* 單一圖表重畫失敗不影響其他 */ } });
  }

  function set(next) {
    if (!MODES.includes(next)) return;
    mode = next;
    try { localStorage.setItem(KEY, mode); } catch { /* 無痕或不給存時只在本次有效 */ }
    const now = resolve();
    const changed = now !== active;
    active = now;
    document.documentElement.dataset.theme = active;
    syncSelects();
    if (changed) notify();
  }

  const onSystem = () => {
    if (mode !== 'auto') return;
    const now = resolve();
    if (now === active) return;
    active = now;
    document.documentElement.dataset.theme = active;
    notify();
  };
  if (mq.addEventListener) mq.addEventListener('change', onSystem);
  else if (mq.addListener) mq.addListener(onSystem);

  function bind(el) {
    if (!el) return;
    el.dataset.themePick = '1';
    el.value = mode;
    el.onchange = () => set(el.value);
  }

  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue('--' + name).trim();

  function rgb(hex) {
    const h = hex.replace('#', '');
    return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
  }
  function luminance(hex) {
    const [r, g, b] = rgb(hex).map((v) => { const c = v / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  }
  function contrast(a, b) {
    if (!HEX.test(a) || !HEX.test(b)) return 21;
    const la = luminance(a), lb = luminance(b);
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
  }
  function alpha(hex, a) {
    if (!HEX.test(hex)) return hex;
    const [r, g, b] = rgb(hex);
    return `rgba(${r},${g},${b},${a})`;
  }
  function mix(hex) {
    if (!HEX.test(hex)) return hex;
    const target = active === 'dark' ? 255 : 18;
    return '#' + rgb(hex).map((v) => Math.round(v * 0.55 + target * 0.45).toString(16).padStart(2, '0')).join('');
  }
  function inkOn(hex) {
    if (!HEX.test(hex)) return css('ink');
    return contrast('#ffffff', hex) >= contrast('#0b1220', hex) ? '#ffffff' : '#0b1220';
  }
  function palette(id) {
    const p = PALETTES[id] || PALETTES.delta;
    return p[active === 'dark' ? 2 : 1];
  }
  // 同一張圖最多 8 條線，配色只有 6 色：從所有配色裡挑和現有顏色差最多、在底色上也看得清楚的補滿
  const lab = (hex) => {
    const [r, g, b] = rgb(hex).map((v) => { const c = v / 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
    const l = Math.cbrt(.4122 * r + .5363 * g + .0515 * b), m = Math.cbrt(.2119 * r + .6807 * g + .1074 * b), s = Math.cbrt(.0883 * r + .2817 * g + .63 * b);
    return [.2105 * l + .7936 * m - .0041 * s, 1.978 * l - 2.4286 * m + .4506 * s, .0259 * l + .7828 * m - .8087 * s];
  };
  const apart = (a, b) => { const x = lab(a), y = lab(b); return Math.hypot(x[0] - y[0], x[1] - y[1], x[2] - y[2]); };
  function extend(list, n = 8) {
    const out = [], card = css('card'), pool = Object.values(PALETTES).flatMap((p) => p[active === 'dark' ? 2 : 1]).filter((c) => contrast(c, card) >= 3);
    list.filter((c) => HEX.test(c)).slice(0, n).forEach((c) => { if (!out.some((x) => apart(x, c) < .02)) out.push(c); });      // 自訂時可能選了兩個一樣的
    while (out.length < n) {
      let best = pool[0], far = -1;
      pool.forEach((c) => { const d = Math.min(1, ...out.map((x) => apart(x, c))); if (d > far) { far = d; best = c; } });
      out.push(best);
    }
    return out;
  }
  function heatColor(f) {
    const [a, b, c] = HEAT[active] || HEAT.dark;
    const [x, y, k] = f < 0.6 ? [a, b, f / 0.6] : [b, c, (f - 0.6) / 0.4];
    return `rgb(${x.map((v, i) => Math.round(v + (y[i] - v) * k)).join(',')})`;
  }
  function chart() {
    const c1 = css('c1'), c2 = css('c2'), c3 = css('c3'), c4 = css('c4');
    return {
      page: css('page'), card: css('card'), field: css('field'), line: css('line'), strong: css('strong'),
      ink: css('ink'), muted: css('muted'), prev: css('prev'),
      c1, c2, c3, c4, series: [c1, c2, c3, c4],
      good: css('good'), warn: css('warn'), bad: css('bad'),
      barWarn: css('bar-warn'), barBad: css('bar-bad'),
      lampOn: css('lamp-on'), lampOff: css('lamp-off'),
      ev: css('ev'), evInk: css('ev-ink'), evFill: alpha(css('ev'), active === 'dark' ? 0.13 : 0.12),
      gapFill: alpha(css('muted'), active === 'dark' ? 0.16 : 0.18),
      areaFill: alpha(c1, active === 'dark' ? 0.12 : 0.14),
      bandStroke: alpha(c3, 0.48), bandFill: alpha(c3, active === 'dark' ? 0.16 : 0.14),
      pinBg: alpha(css('field'), 0.92),
    };
  }
  function lowContrast(hex) {
    return HEX.test(hex) && contrast(hex, css('card')) < 3;
  }

  document.addEventListener('DOMContentLoaded', () => bind(document.getElementById('theme-pick')));
  return {
    PALETTES, HEX, mode: () => mode, current: () => active, isDark: () => active === 'dark',
    set, bind, on: (fn) => { listeners.add(fn); return () => listeners.delete(fn); },
    css, palette, extend, apart, chart, contrast, lowContrast, alpha, mix, inkOn, heatColor,
  };
})();
