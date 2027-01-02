'use strict';
// 選單的展開和收起，記在瀏覽器。在樣式表之前載入，整條收起來的人打開網頁時才不會先閃一下
const Menu = (() => {
  const GROUPS = {'menu-day': true, 'menu-ana': true, 'menu-more': false};      // 第一次使用時要不要展開；menu-more 是以前就有的
  const root = document.documentElement, $id = (id) => document.getElementById(id);
  const read = (k) => { try { return localStorage.getItem(k); } catch { return null; } };
  const keep = (k, v) => { try { localStorage.setItem(k, v); } catch { /* 瀏覽器不給存就不記住 */ } };
  const narrow = matchMedia('(max-width:900px)');
  const groupOf = (id) => Object.keys(GROUPS).find((g) => $id(g).querySelector(`a[href="#${id}"]`));
  if (read('menu-bar') === '0') root.dataset.nav = 'off';
  root.classList.add('menu-wait');                  // 三組的狀態還沒套上之前先不顯示

  // 電腦：整條收起來或放回來
  function bar(on) {
    if (on) delete root.dataset.nav; else root.dataset.nav = 'off';
    keep('menu-bar', on ? '1' : '0');
    $id(on ? 'nav-hide' : 'nav-show').focus({preventScroll: true});
  }
  // 手機：標題列下面的選單。back 是收起後焦點要不要回到按鈕
  const nav = () => document.querySelector('nav');
  const isOpen = () => nav().classList.contains('open');
  function drop(on, back) {
    nav().classList.toggle('open', on);
    $id('nav-open').setAttribute('aria-expanded', on);
    if (back) $id('nav-open').focus({preventScroll: true});
  }
  // 換頁：目前頁面那一組自動展開（不記住），收起來的組標出目前在哪一頁。同一頁自動更新時不再展開，免得剛收起來又打開
  function at(id, title, first) {
    const mine = groupOf(id);
    for (const g of Object.keys(GROUPS)) $id(g).querySelector('.here').textContent = g === mine ? '目前在：' + title : '';
    $id('nav-now').textContent = title;
    if (first && mine) $id(mine).open = true;
  }
  document.addEventListener('DOMContentLoaded', () => {
    const now = groupOf(location.hash.slice(1).split('/')[0].replace(/[^\w-]/g, '') || 'overview');
    for (const [g, open] of Object.entries(GROUPS)) {
      const d = $id(g), was = read(g);
      d.open = g === now || (was == null ? open : was === '1');
      d.querySelector('summary').addEventListener('click', () => keep(g, d.open ? '0' : '1'));       // 這時還沒切換
    }
    root.classList.remove('menu-wait');
    $id('nav-hide').onclick = () => bar(false);
    $id('nav-show').onclick = () => bar(true);
    $id('nav-open').onclick = () => drop(!isOpen());
    $id('nav-box').addEventListener('click', (e) => { if (isOpen() && e.target.closest('a')) drop(false, true); });
    const away = (e) => { if (isOpen() && !nav().contains(e.target)) drop(false); };
    document.addEventListener('click', away);
    document.addEventListener('focusin', away);
    addEventListener('keydown', (e) => { if (e.key === 'Escape' && isOpen()) { e.preventDefault(); e.stopPropagation(); drop(false, true); } }, true);
    narrow.addEventListener('change', () => { if (isOpen()) drop(false); });
  });
  return {at};
})();
