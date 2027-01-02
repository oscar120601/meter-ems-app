"""系統設定：假日、補班日、上班時間、月報製作單位（任務單 25-1 第一個 PR）。"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pytest
import yaml

from meter_ems import config, files, tariff, wizard
from meter_ems.accounts import Accounts, may
from tests.test_widgets_layout import WEB, _run_node
from tests.test_wizard import SITE as BASE
from tests.test_wizard import env  # noqa: F401

SITE = BASE.replace("tariff: {plan: hv3}}", "tariff: {plan: hv3}, 自創欄位: {甲: [1, 2]}}") + """alerts: {email: {host: mail.example, port: 465, security: ssl, username: a, password: mail-secret, from: a@example.com, to: [b@example.com]}}
chillers: []
沒看過的: 照留
"""
KEYS = ("rev", "holidays", "workdays", "work_hours", "report_by")


@pytest.fixture
def page(env):  # noqa: F811
    """打開頁面：(client, app, 設定檔, 可以直接送回去存檔的內容)"""
    def fn(text=SITE, **k):
        c, app, f = env(**k)
        f.write_text(text, encoding="utf-8")
        r = c.post("/api/config/load", json={})
        assert r.status_code == 200, r.text
        return c, app, f, {x: r.json()[x] for x in KEYS}
    return fn


def save(c, b, **k):
    return c.post("/api/config/save", json=b | k)


def test_only_these_four_change(page):
    again = threading.Event()
    c, app, f, b = page(restart=again.set)
    assert b["holidays"] == ["2027-01-01"] and b["workdays"] == [] and b["work_hours"] == [8, 18] and b["report_by"] == ""
    assert "secret" not in c.post("/api/config/load", json={}).text
    r = save(c, b, holidays=["2027-02-05", "2027-01-01", "2027-02-05"], workdays=["2027-02-20"], work_hours=[8.5, 17], report_by=" 甲公司\n工務部 ")
    assert r.json() == {"saved": True, "restart": True} and again.wait(5)
    old, new = yaml.safe_load(SITE), yaml.safe_load(f.read_text(encoding="utf-8"))
    old["site"] |= {"holidays": ["2027-01-01", "2027-02-05"], "workdays": ["2027-02-20"], "work_hours": [8.5, 17], "report_by": "甲公司 工務部"}
    assert new == old and "very-secret" in f.read_text(encoding="utf-8") and "mail-secret" in f.read_text(encoding="utf-8")
    s = config.load(f)
    assert s.holidays == {"2027-01-01", "2027-02-05"} and s.work_hours == (8.5, 17) and s.report_by == "甲公司 工務部"
    v = app.state.history.list()["versions"]
    assert v[0]["why"] == "系統設定" and {x["where"].split(" › ")[1] for x in v[0]["changes"]} == {"假日", "補班日", "上班時間", "月報製作單位"}
    assert app.state.history.get(v[1]["id"])["site.yaml"] == SITE                        # 改之前那一版留著，可以還原
    app.state.history.restore(v[1]["id"], "")
    assert f.read_text(encoding="utf-8") == SITE


def test_untouched_fields_are_not_written(page):
    c, _, f, b = page(SITE.replace('holidays: ["2027-01-01"]', "holidays: [2027-01-01, 2027-01-01], work_hours: [8.25, 18]"))       # 沒加引號的日期
    assert b["holidays"] == ["2027-01-01"] and b["work_hours"] == [8.25, 18]
    assert "沒有改" in save(c, b).json()["detail"]
    assert save(c, b, report_by="甲").json() == {"saved": True, "restart": False}        # 不能自動重新啟動
    s = yaml.safe_load(f.read_text(encoding="utf-8"))["site"]
    assert s["holidays"] == [date(2027, 1, 1)] * 2 and s["work_hours"] == [8.25, 18] and "workdays" not in s
    b = {x: c.post("/api/config/load", json={}).json()[x] for x in KEYS}
    assert save(c, b, holidays=[], report_by="").status_code == 200                       # 清空就拿掉
    s = yaml.safe_load(f.read_text(encoding="utf-8"))["site"]
    assert "holidays" not in s and "report_by" not in s


def count_restarts(app) -> list:
    """有沒有要求重新啟動。真的那個會等一下才在背景做，在那裡丟錯測試看不到。"""
    calls = []
    app.state.wizard.again = lambda: calls.append(1) or True
    return calls


LOTS = [(date(2027, 1, 1) + timedelta(i)).isoformat() for i in range(401)]


@pytest.mark.parametrize("change, word", [
    ({"holidays": ["2026-02-31"]}, "2026-02-31"), ({"workdays": ["2027/01/02"]}, "補班日"), ({"holidays": ["20270101"]}, "20270101"), ({"holidays": [""]}, "不是存在的日期"),
    ({"holidays": ["2027-01-02"], "workdays": ["2027-01-02"]}, "2027-01-02 同時是假日和補班日"),
    ({"work_hours": [22, 6]}, "跨夜"), ({"work_hours": [8, 8]}, "跨夜"), ({"work_hours": [8]}, "上班時間"), ({"work_hours": [-1, 8]}, "上班時間"), ({"work_hours": [8, 24.5]}, "上班時間"),
    ({"report_by": "字" * 61}, "現在有 61 個字"), ({"holidays": LOTS}, "401 天"), ({"workdays": LOTS}, "401 天"),
])
def test_mistakes_are_explained_and_nothing_is_written(page, change, word):
    c, app, f, b = page()
    again = count_restarts(app)
    r = save(c, b, **change)
    assert r.status_code == 400 and word in r.json()["detail"]
    assert f.read_text(encoding="utf-8") == SITE and not app.state.history.list()["versions"] and not again


def test_limits_are_allowed(page):
    c, _, f, b = page()
    assert save(c, b, holidays=LOTS[:400], work_hours=[0, 24], report_by="字" * 60).status_code == 200
    s = config.load(f)
    assert len(s.holidays) == 400 and s.work_hours == (0, 24) and s.report_by == "字" * 60


def test_old_file_with_a_day_that_does_not_exist(page):
    """以前就寫錯的照樣能啟動、能打開頁面，要刪掉才能存。"""
    c, _, f, b = page(SITE.replace('"2027-01-01"', '"2027-01-01", "2026-02-31"'))
    assert config.load(f) and b["holidays"] == ["2026-02-31", "2027-01-01"]
    assert "2026-02-31" in save(c, b, report_by="甲").json()["detail"]
    assert save(c, b, holidays=["2027-01-01"], report_by="甲").status_code == 200


def test_old_file_without_any_of_them(page):
    _, _, _, b = page(SITE.replace('holidays: ["2027-01-01"], ', ""))
    assert b["holidays"] == b["workdays"] == [] and b["work_hours"] == [8, 18]


def test_two_people_saving_at_once(page):
    c, app, f, b = page()
    go = threading.Barrier(2)

    def one(by):
        go.wait()
        return save(c, b, report_by=by)
    with ThreadPoolExecutor(2) as ex:
        rs = list(ex.map(one, ["甲", "乙"]))
    assert sorted(r.status_code for r in rs) == [200, 400]
    assert "剛被別人改過" in next(r for r in rs if r.status_code == 400).json()["detail"]
    assert config.load(f).report_by == ("甲" if rs[0].status_code == 200 else "乙")
    assert sum(v["why"] == "系統設定" for v in app.state.history.list()["versions"]) == 1


def test_wizard_and_this_page_do_not_overwrite_each_other(page):
    c, app, f, b = page()
    w = c.post("/api/wizard/load", json={}).json()
    w = {k: w[k] for k in ("rev", "site", "lines", "devices")}
    w["site"]["name"] = "新名稱"
    assert save(c, b, report_by="甲").status_code == 200
    r = c.post("/api/wizard/save", json=w)
    assert r.status_code == 400 and "剛被別人改過" in r.json()["detail"]
    w["rev"] = c.post("/api/wizard/load", json={}).json()["rev"]
    b["rev"] = w["rev"]
    assert c.post("/api/wizard/save", json=w).status_code == 200
    assert "剛被別人改過" in save(c, b, report_by="乙").json()["detail"]
    s = config.load(f)
    assert (s.name, s.report_by) == ("新名稱", "甲")
    assert f.read_text(encoding="utf-8").startswith("# 由設定精靈寫入") and app.state.history.list()["versions"][0]["why"] == "設定精靈"


def test_who_may_use_it(env, tmp_path):  # noqa: F811
    c, app, f = env(("10.0.0.5", 5), "10.0.0.2")
    body = {"rev": "", "holidays": [], "workdays": [], "work_hours": [8, 18], "report_by": ""}
    for path, b in (("load", {}), ("save", body)):
        assert c.post(f"/api/config/{path}", json=b).json()["detail"] == "請輸入設定碼"
        assert c.post(f"/api/config/{path}", json=b | {"code": "猜的"}).status_code == 403
        assert c.post(f"/api/config/{path}", json=b, headers={"X-EMS": ""}).status_code == 403
    assert c.post("/api/config/load", json={"code": app.state.wizard.code}).status_code == 200
    assert [may(r, "POST", "/api/config/load") for r in ("admin", "engineer", "viewer")] == [True, False, False]      # 進門就擋，不只靠頁面自己檢查
    acc = Accounts(tmp_path)
    acc.add("boss", "password1", "admin")
    for r in ("engineer", "viewer"):
        acc.add(r, "password1", r)
    assert c.post("/api/config/load", json={"code": app.state.wizard.code}).status_code == 401
    for who in ("engineer", "viewer"):
        c.post("/api/login", json={"name": who, "password": "password1"})
        assert c.post("/api/config/load", json={}).status_code == c.post("/api/config/save", json=body).status_code == 403, who
    c.post("/api/login", json={"name": "boss", "password": "password1"})
    d = c.post("/api/config/load", json={}).json()
    assert save(c, {k: d[k] for k in KEYS}, report_by="甲").status_code == 200
    assert app.state.history.list()["versions"][0]["who"] == "boss" and config.load(f).report_by == "甲"


def test_trial_mode_has_nothing_to_save(env, tmp_path):  # noqa: F811
    c, _, _ = env(target=tmp_path / "還沒有" / "site.yaml")
    b = {"rev": "", "holidays": [], "workdays": [], "work_hours": [8, 18], "report_by": "甲"}
    assert "接上真的電表" in c.post("/api/config/load", json={}).json()["detail"]
    assert "接上真的電表" in save(c, b).json()["detail"] and not (tmp_path / "還沒有").exists()
    c, _, _ = env(target=None)
    assert "demo" in c.post("/api/config/load", json={}).json()["detail"]


def test_folder_that_cannot_be_written(page, monkeypatch):
    c, app, f, b = page()
    again = count_restarts(app)

    def full(*a, **k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(wizard, "write_text", full)
    r = save(c, b, report_by="甲")
    assert r.status_code == 400 and "寫不進去" in r.json()["detail"] and f.read_text(encoding="utf-8") == SITE and not again
    monkeypatch.setattr(wizard, "write_text", files.write_text)
    assert save(c, b, report_by="甲").status_code == 200 and again == [1]                # 排除問題後同一頁可以再存


def test_new_holiday_counts_after_restart(page, env):  # noqa: F811
    """加一天平日假日，重新啟動後假日天數多 1，熱圖那天標成假日。"""
    c, _, f, b = page(SITE.replace('holidays: ["2027-01-01"], ', ""))
    day = (datetime.now(timezone.utc) + timedelta(hours=8)).date() - timedelta(2)
    while day.weekday() >= 5:
        day -= timedelta(1)
    look = lambda c: (c.get("/api/idle?days=14").json()["holidays"], [d["holiday"] for d in c.get("/api/heat?days=14").json()["days"]])
    n, marks = look(env()[0])                       # 存檔前啟動的
    assert save(c, b, holidays=[day.isoformat()]).status_code == 200
    n2, marks2 = look(env()[0])                     # 存檔後重新啟動的
    assert n2 == n + 1 and sum(marks2) == sum(marks) + 1


# ---------------------------------------------------------------- 畫面
def _page(body: str, data: dict | None = None) -> dict:
    d = {"rev": "r", "restart": True, "max_days": 400, "max_by": 60, "holidays": ["2027-01-01"], "workdays": ["2027-02-20"], "work_hours": [8, 18.25], "report_by": '<b>"甲"',
         "offdays": {str(y): [f"{y}-{x}" for x in v.split()] for y, v in tariff.OFFDAYS.items()}} | (data or {})
    src = (WEB / "site_settings.js").read_text(encoding="utf-8")
    return _run_node(f"""
const vm = require('node:vm');
const nodes = {{}}, heard = {{}};
const ctx = {{console, Date, Math, Map, Object, JSON, PAGES: {{}}, shown: 'config', WZ: {{code: ''}}, pageClean: [], asked: 0, yes: false,
  p2: (n) => String(n).padStart(2, '0'), nowS: () => Date.UTC(2027, 0, 1) / 1000, local: (t) => new Date(t * 1000),
  esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => '&#' + c.charCodeAt(0) + ';'),
  $: (s) => nodes[s] ??= {{focus() {{}}, elements: {{a: {{focus() {{}}}}, b: {{}}}}}}, document: {{querySelectorAll: () => []}},
  location: {{hash: '#config'}}, history: {{replaceState: (a, b, h) => {{ ctx.location.hash = h; }}}}, addEventListener: (k, f) => {{ heard[k] = f; }}, confirm: () => {{ ctx.asked++; return ctx.yes; }}}};
ctx.nodes = nodes; ctx.heard = heard; vm.createContext(ctx);
vm.runInContext({json.dumps(src)} + `\\n;CF.data = ${{{json.dumps(json.dumps(d))}}}; CF.now = cfCopy(CF.data); cfDraw();
const html = () => nodes['#view'].innerHTML, foot = () => cfFoot(), off = () => /data-a="save" disabled/.test(foot());
const add = (k, a, b = '') => {{ cfSubmit({{dataset: {{add: k}}, elements: {{a: {{value: a}}, b: {{value: b}}}}}}); return CF.msg[k][0]; }};
const click = (a) => cfClick({{dataset: {{a}}}}), del = (k, day) => cfClick({{dataset: {{del: k, day}}}});
globalThis.out = (() => {{ {body} }})();`, ctx);
console.log(JSON.stringify(ctx.out));""")


def test_page_add_remove_and_undo():
    r = _page("""
      const o = {first: off(), safe: !html().includes('<b>"') && html().includes('&#60;b&#62;'), odd: html().includes('18:15'), next: html().includes('2028 年還沒有填假日')};
      o.range = add('holidays', '2027-02-04', '2027-02-08'); o.days = [...CF.now.holidays]; o.on = off(); o.weekend = html().includes('2/6（六）、2/7（日） 本來就是假日');
      o.again = add('holidays', '2027-02-04'); o.clash = add('workdays', '2027-02-04'); o.back = add('holidays', '2027-02-09', '2027-02-08'); o.year = add('holidays', '2027-02-09', '2099-02-08');
      o.weekday = (add('workdays', '2027-03-02'), html().includes('3/2（二） 本來就是上班日'));
      del('holidays', '2027-02-05'); o.diff = cfDiff(); o.redo = foot().includes('重算');
      click('undo'); o.undone = off() && !cfDirty(); CF.now.report_by = '乙'; o.only = foot().includes('重算'); CF.now.report_by = '字'.repeat(61); o.long = [off(), cfWrong()];
      CF.now = cfCopy(CF.data); CF.now.work_hours = [20, 6]; o.night = [off(), cfWrong()]; return o;""")
    assert r["first"] and r["safe"] and r["odd"] and r["next"]
    assert r["days"] == ["2027-01-01", "2027-02-04", "2027-02-05", "2027-02-06", "2027-02-07", "2027-02-08"] and "5 天" in r["range"] and not r["on"] and r["weekend"]
    assert "已經有了" in r["again"] and "已經是假日" in r["clash"] and "之後" in r["back"] and "年份" in r["year"] and r["weekday"]
    assert r["diff"] == ["假日增加 2027/2/4（四）、2027/2/6（六）、2027/2/7（日）、2027/2/8（一）", "補班日增加 2027/3/2（二）"] and r["redo"]
    assert r["undone"] and not r["only"] and r["long"] == [True, "月報製作單位最多 60 個字，現在有 61 個字"] and r["night"][0] and "跨夜" in r["night"][1]


def test_page_takes_offdays_only_after_confirming():
    r = _page("""
      nodes['#cf-year'] = {value: '2027'}; const o = {};
      click('take'); o.asked = [CF.take.add.length, CF.take.skip, cfDirty()]; click('take-no'); o.no = cfDirty();
      click('take'); click('take-ok'); o.n = CF.now.holidays.length; click('take'); o.left = CF.take.add.length; return o;""", {"workdays": ["2027-02-06"]})
    n = len(tariff.OFFDAYS[2027].split())
    assert r == {"asked": [n - 2, ["2027-02-06"], False], "no": False, "n": n - 1, "left": 0}


def test_page_marks_days_that_do_not_exist():
    r = _page("""const o = {html: html().includes('2026-02-31，沒有這一天'), why: cfWrong()}; CF.now.report_by = '乙'; o.off = off(); del('holidays', '2026-02-31'); o.ok = !off(); return o;""", {"holidays": ["2026-02-31", "2027-01-01"]})
    assert r["html"] and "2026-02-31" in r["why"] and r["off"] and r["ok"]


def test_leaving_without_saving_asks_first():
    r = _page("""
      const o = {}, leave = () => { let stop = 0; location.hash = '#trend'; heard.hashchange({stopImmediatePropagation: () => { stop++; }}); const h = location.hash; location.hash = '#config'; return [stop, h]; };
      const close = () => { let n = 0; heard.beforeunload({preventDefault: () => { n++; }}); return n; };
      o.clean = [leave(), close(), asked]; CF.now.report_by = '乙'; o.stay = [leave(), close(), CF.now.report_by]; yes = true; o.go = [leave(), close(), CF.data]; return o;""")
    assert r == {"clean": [[0, "#trend"], 0, 0], "stay": [[1, "#config"], 1, "乙"], "go": [[0, "#trend"], 0, None]}


def test_menu_hides_it_from_others():
    src = (WEB / "account.js").read_text(encoding="utf-8").splitlines()[2]
    r = _run_node(src.split("//")[0] + "\nconsole.log(JSON.stringify(HIDE));")
    assert "config" in r["engineer"] and "config" in r["viewer"]
    page = (WEB / "index.html").read_text(encoding="utf-8")
    assert '<a href="#config">系統設定</a>' in page and page.index("wizard.js") < page.index("site_settings.js")
