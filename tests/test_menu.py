"""左邊選單可以收合（任務單 25-8）。畫面寬度和圖表要用真的瀏覽器看，這裡檢查記住、自動展開和收起的規則。"""
import json
import re

from tests.test_widgets_layout import WEB, _run_node

PAGE = (WEB / "index.html").read_text(encoding="utf-8")
GROUPS = {g: re.findall(r'<a href="#(\w+)">', body) for g, body in re.findall(r'<details class="menu" id="([\w-]+)"[^>]*>(.*?)</details>', PAGE, re.S)}


def _menu(body: str, saved: dict | None = None, hash: str = "", broken: bool = False) -> dict:
    """用假的網頁跑 menu.js。body 裡可以用 open()、press()、page()、saved 和 reload()。"""
    return _run_node(rf"""
const vm = require('node:vm'), src = {json.dumps((WEB / "menu.js").read_text(encoding="utf-8"))}, GROUPS = {json.dumps(GROUPS)};
const saved = {json.dumps(saved or {})}, broken = {json.dumps(broken)};
let ctx, el, on;
const load = (hash) => {{
  on = {{}}; el = {{}};
  const hear = (t, k, f) => {{ ((on[t] ??= {{}})[k] ??= []).push(f); }};
  const make = (id, more = {{}}) => el[id] = {{id, attr: {{}}, cls: new Set(), textContent: '', inNav: true, focus() {{ ctx.focus = id; }}, setAttribute(k, v) {{ this.attr[k] = String(v); }}, addEventListener(k, f) {{ hear(id, k, f); }}, ...more}};
  const cl = (o) => ({{add: (c) => o.cls.add(c), remove: (c) => o.cls.delete(c), contains: (c) => o.cls.has(c), toggle: (c, v) => v ? o.cls.add(c) : o.cls.delete(c)}});
  for (const g of Object.keys(GROUPS)) {{
    const here = {{textContent: ''}}, sum = {{addEventListener: (k, f) => hear(g, k, f)}};
    make(g, {{open: false, here, querySelector: (s) => {{ if (s[0] === 'a' && !/^a\[href="#[\w-]*"\]$/.test(s)) throw new Error('bad selector'); return s === '.here' ? here : s === 'summary' ? sum : GROUPS[g].some((x) => s === `a[href="#${{x}}"]`) || null; }}}});
  }}
  for (const id of ['nav-hide', 'nav-show', 'nav-open', 'nav-box', 'nav-now']) make(id);
  const nav = make('nav', {{contains: (t) => !!t.inNav}}); nav.classList = cl(nav);
  const root = {{dataset: {{}}, cls: new Set()}}; root.classList = cl(root); el.root = root;
  ctx = {{location: {{hash}}, console, focus: '', matchMedia: () => ({{addEventListener: (k, f) => hear('narrow', k, f)}}), addEventListener: (k, f, cap) => hear('win', k, Object.assign(f, {{cap}})),
    localStorage: {{getItem: (k) => {{ if (broken) throw new Error('no'); return saved[k] ?? null; }}, setItem: (k, v) => {{ if (broken) throw new Error('no'); saved[k] = v; }}}},
    document: {{documentElement: root, getElementById: (i) => el[i], querySelector: () => nav, addEventListener: (k, f) => hear('doc', k, f)}}}};
  vm.createContext(ctx); vm.runInContext(src + ';globalThis.Menu = Menu;', ctx);
  ctx.early = [root.dataset.nav ?? 'on', root.cls.has('menu-wait')];
  fire('doc', 'DOMContentLoaded');
}};
const fire = (t, k, e = {{}}) => (on[t]?.[k] || []).forEach((f) => f(e));
const open = () => Object.keys(GROUPS).map((g) => +el[g].open).join('');
const press = (g) => {{ fire(g, 'click'); el[g].open = !el[g].open; }};
const page = (id, title = id, first = true) => ctx.Menu.at(id, title, first);
const drop = () => [el.nav.cls.has('open'), el['nav-open'].attr['aria-expanded'] ?? null];
load({json.dumps(hash)});
console.log(JSON.stringify((() => {{ {body} }})()));""")


def test_every_page_is_still_in_the_same_group():
    assert GROUPS == {
        "menu-day": ["overview", "boards", "trend", "tree"], "menu-ana": ["usage", "issues", "forecast", "monthly", "export"],
        "menu-more": ["setup", "config", "comm", "handover", "alerts", "quality", "fix", "virtual", "settings", "account"]}
    assert PAGE.index("menu.js") < PAGE.index("style.css")                               # 在樣式表之前，才不會先閃一下
    header = PAGE[PAGE.index("<header>"):PAGE.index("</header>")]
    assert 'id="nav-show"' in header                                                    # 登入頁和大螢幕會藏掉標題，按鈕要跟著不見


def test_first_time_looks_like_before():
    assert _menu("return [open(), ctx.early, el.root.cls.has('menu-wait')];") == ["110", ["on", True], False]


def test_own_choice_is_kept_but_automatic_opening_is_not():
    r = _menu("""
      const o = {}; press('menu-ana'); page('overview'); o.closed = open();
      page('usage', '用電分析'); o.auto = open(); load('#overview'); o.again = open();
      press('menu-day'); page('overview', '總覽', false); o.refresh = [open(), el['menu-day'].here.textContent, el['menu-ana'].here.textContent];
      page('trend', '歷史趨勢'); o.next = open(); o.saved = {...saved}; return o;""")
    assert r == {"closed": "100", "auto": "110", "again": "100", "refresh": ["000", "目前在：總覽", ""], "next": "100", "saved": {"menu-ana": "0", "menu-day": "0"}}


def test_old_setting_still_counts_and_deep_link_opens_its_group():
    assert _menu("return open();", {"menu-more": "1"}) == "111"
    assert _menu("return [open(), {...saved}];", {"menu-more": "0"}, "#settings") == ["111", {"menu-more": "0"}]
    assert _menu("return open();", {"menu-day": "0"}, "#boards/b1") == "110"
    assert _menu("return open();", hash='#"]<x') == "110"                                 # 網址亂打也不能壞掉


def test_whole_bar_can_be_put_away():
    r = _menu("""
      const o = {}; el['nav-hide'].onclick(); o.off = [el.root.dataset.nav, ctx.focus, saved['menu-bar']]; load(''); o.early = ctx.early[0];
      el['nav-show'].onclick(); o.on = [el.root.dataset.nav ?? 'on', ctx.focus, saved['menu-bar']]; return o;""")
    assert r == {"off": ["off", "nav-show", "0"], "early": "off", "on": ["on", "nav-hide", "1"]}


def test_works_when_the_browser_refuses_to_store():
    assert _menu("press('menu-more'); el['nav-hide'].onclick(); return [open(), el.root.dataset.nav];", broken=True) == ["111", "off"]


def test_phone_menu_closes():
    r = _menu("""
      const o = {}, b = el['nav-open'], esc = {key: 'Escape', preventDefault() { o.stopped = (o.stopped || 0) + 1; }, stopPropagation() { o.stopped = (o.stopped || 0) + 1; }};
      fire('win', 'keydown', esc); o.idle = [o.stopped ?? 0, ctx.focus];
      b.onclick(); o.open = drop(); b.onclick(); o.again = drop();
      b.onclick(); fire('win', 'keydown', esc); o.esc = [drop(), ctx.focus, o.stopped];
      b.onclick(); fire('doc', 'click', {target: {inNav: true}}); fire('nav-box', 'click', {target: {closest: () => null}}); o.inside = drop();
      fire('doc', 'click', {target: {}}); o.outside = drop();
      b.onclick(); fire('doc', 'focusin', {target: {}}); o.tab = drop();
      b.onclick(); fire('nav-box', 'click', {target: {closest: () => ({})}}); o.pick = drop();
      b.onclick(); fire('narrow', 'change'); o.wide = drop(); page('trend', '歷史趨勢'); o.now = el['nav-now'].textContent; return o;""")
    shut = [False, "false"]
    assert r.pop("idle") == [0, ""] and r.pop("stopped") == 2 and r.pop("now") == "歷史趨勢"       # 沒打開時不搶 Esc
    assert r.pop("esc") == [shut, "nav-open", 2]
    assert r == {"open": [True, "true"], "again": shut, "inside": [True, "true"], "outside": shut, "tab": shut, "pick": shut, "wide": shut}
