"""系統設定的「電價與契約容量」（任務單 25-2 第二個 PR）。"""
import base64
import copy
import json
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pytest
import yaml
from test_alerts import env as alert_env  # noqa: F401
from test_intake import row
from test_site_settings import KEYS, _page, count_restarts, page, save  # noqa: F401
from test_terms import HV3, load, ts, world  # noqa: F401
from test_wizard import env  # noqa: F401

from meter_ems import tariff, term_settings
from meter_ems.accounts import Accounts, may
from meter_ems.term_settings import _next
from tests.test_widgets_layout import WEB

NOW = f"{datetime.now(timezone(timedelta(hours=8))):%Y-%m}"
LAST, NEXT = _next(NOW, -1), _next(NOW)
OWN = {"plan": "hv3", "rates": {"energy": {"peak": [9.5, None]}}}
CHANGES = [{"from": "2026-03", "contract_kw": 250}, {"from": "2026-06", "tariff": {"plan": "hv2", "pf": .95, "offdays": ["2026-09-28"]}, "carbon_factor": .45}]


def text(**site):
    d = {"site": {"name": "甲", "contract_kw": 200, "tariff": {"plan": "hv3"}, "自創欄位": {"甲": [1, 2]}, "changes": copy.deepcopy(CHANGES)} | site, "lines": [{"id": "A", "host": "10.0.0.1"}],
         "devices": [{"id": "a1", "line": "A", "unit": 1, "template": "dpm-c530"}], "沒看過的": "照留"}
    d["site"] = {k: v for k, v in d["site"].items() if v is not None}
    return yaml.safe_dump(d, allow_unicode=True, sort_keys=False)


@pytest.fixture
def form(page):  # noqa: F811
    """打開頁面：(client, app, 設定檔, 可以送回去的內容, 畫面上的清單)"""
    def fn(**site):
        c, app, f, b = page(text(**site))
        return c, app, f, b, c.post("/api/config/load", json={}).json()["terms"]
    return fn


def site_of(f):
    return yaml.safe_load(f.read_text(encoding="utf-8"))["site"]


def ask(c, b, t):
    r = c.post("/api/config/terms", json={"rev": b["rev"], "terms": t})
    return r.json() if r.status_code == 200 else r.json()["detail"]


def put(t, m, **k):
    """改一筆的幾個項目"""
    return t | {"changes": [x | k if x["from"] == m else x for x in t["changes"]]}


def add(t, **k):
    return t | {"changes": [*t["changes"], k]}


def drop(t, m):
    return t | {"changes": [x for x in t["changes"] if x["from"] != m]}


PLAN = {"plan": "hv3", "pf": None, "semi_kw": 0, "sat_kw": 0, "off_kw": 0, "own": False}


# ---------------------------------------------------------------- 讀和寫
def test_reads_the_whole_list(form):
    *_, t = form()
    assert t["first"] == {"kw": 200, "tariff": PLAN | {"days": 0}, "cf": .467} and (t["now"], t["min"], t["max"], t["max_rows"]) == (NOW, "2020-01", _next(NOW, 60), 60)
    assert t["changes"] == [{"from": "2026-03", "was": "2026-03", "kw": 250}, {"from": "2026-06", "was": "2026-06", "tariff": PLAN | {"plan": "hv2", "pf": .95, "days": 1}, "cf": .45}]
    assert {k: v["semi"] for k, v in t["plans"].items()} == {k: tariff.SEMI in v["contract"] for k, v in tariff.PLANS.items()}


def test_add_change_and_remove(form):
    c, app, f, b, t = form()
    old = f.read_text(encoding="utf-8")
    new = add(t, **{"from": NEXT, "kw": 300, "tariff": PLAN | {"off_kw": 50, "pf": .9}})
    r = ask(c, b, new)
    assert r["lost"] == [] and len(r["lines"]) == 1 and r["lines"][0].startswith("新增 ") and "契約容量 300 kW" in r["lines"][0] and "離峰契約 50 kW" in r["lines"][0]
    assert [(n["warn"], "以前的月份不變" in n["text"]) for n in r["notes"]] == [(False, True)] and f.read_text(encoding="utf-8") == old          # 只是預覽
    assert save(c, b, terms=new).status_code == 200
    want = yaml.safe_load(old)
    want["site"]["changes"].append({"from": NEXT, "contract_kw": 300, "tariff": {"plan": "hv3", "pf": .9, "off_kw": 50}})
    assert yaml.safe_load(f.read_text(encoding="utf-8")) == want                                     # 其他內容原封不動
    assert app.state.history.list()["versions"][0]["why"] == "系統設定"

    d = c.post("/api/config/load", json={}).json()
    b, t = {k: d[k] for k in KEYS}, d["terms"]
    assert t["changes"][-1] == {"from": NEXT, "was": NEXT, "kw": 300, "tariff": PLAN | {"off_kw": 50, "pf": .9, "days": 0}}
    x = dict(t["changes"][-1], **{"from": _next(NEXT), "kw": None})                                # 搬到別的月份，同時改成沒有契約，也不再改電價
    del x["tariff"]
    t = t | {"changes": [*t["changes"][:-1], x]}
    r = ask(c, b, t)
    assert len(r["lines"]) == 3 and "改成從" in r["lines"][0] and "從 300 kW 改成 沒有" in r["lines"][1] and "不再改電價" in r["lines"][2]
    assert save(c, b, terms=t).status_code == 200 and site_of(f)["changes"][-1] == {"from": _next(NEXT), "contract_kw": 0}

    d = c.post("/api/config/load", json={}).json()
    r = ask(c, {k: d[k] for k in KEYS}, drop(drop(d["terms"], _next(NEXT)), "2026-03"))
    assert [x[:3] for x in r["lines"]] == ["刪除 "] * 2 and any(n["warn"] and "2026 年 3 月" in n["text"] and "電費" in n["text"] for n in r["notes"])


def test_nothing_changed_writes_nothing(form):
    c, _, f, b, t = form(changes=list(reversed(CHANGES)), contract_kw=200.0)
    old = f.read_text(encoding="utf-8")
    assert ask(c, b, t) == {"lines": [], "notes": [], "lost": []}
    assert "沒有改" in save(c, b, terms=t).json()["detail"] and f.read_text(encoding="utf-8") == old
    assert save(c, b, terms=t, report_by="甲").status_code == 200 and site_of(f)["changes"] == list(reversed(CHANGES))      # 只改別的，這裡的寫法不變
    d = c.post("/api/config/load", json={}).json()
    assert save(c, {k: d[k] for k in KEYS}, terms=add(d["terms"], **{"from": NEXT, "kw": 1})).status_code == 200
    assert [x["from"] for x in site_of(f)["changes"]] == ["2026-06", "2026-03", NEXT]               # 原本沒有照順序，也不重排


def test_first_values(form):
    c, _, f, b, t = form(changes=None, contract_kw=None, tariff=None)
    assert t["first"] == {"kw": None, "tariff": None, "cf": .467} and t["changes"] == []
    r = ask(c, b, t | {"first": {"kw": 150, "tariff": PLAN, "cf": .5}})
    assert len(r["lines"]) == 3 and any("從一開始到現在" in n["text"] for n in r["notes"]) and any("自動寄給業主" in n["text"] for n in r["notes"])
    assert not any("改的是一開始的值" in n["text"] for n in r["notes"])                              # 本來沒有設定，是第一次填
    assert save(c, b, terms=t | {"first": {"kw": 150, "tariff": PLAN, "cf": .5}}).status_code == 200
    s = site_of(f)
    assert (s["contract_kw"], s["tariff"], s["carbon_factor"]) == (150, {"plan": "hv3"}, .5) and "changes" not in s
    d = c.post("/api/config/load", json={}).json()
    b, t = {k: d[k] for k in KEYS}, d["terms"]
    assert any("改的是一開始的值" in n["text"] for n in ask(c, b, t | {"first": t["first"] | {"kw": 160}})["notes"])
    assert save(c, b, terms=t | {"first": {"kw": None, "tariff": None, "cf": .467}}).status_code == 200
    assert "contract_kw" not in site_of(f) and "tariff" not in site_of(f)


# ---------------------------------------------------------------- 離峰日、自訂單價
def test_removing_a_row_keeps_its_offdays(form):
    c, _, f, b, t = form()
    was = load(site_of(f)).in_month("2026-09").card.offdays
    assert ask(c, b, drop(t, "2026-06"))["lost"] == [] and save(c, b, terms=drop(t, "2026-06")).status_code == 200
    s = site_of(f)
    assert s["tariff"] == {"plan": "hv3", "offdays": ["2026-09-28"]} and load(s).in_month("2026-09").card.offdays == was == {"2026-09-28"}


def test_offdays_with_nowhere_to_go_need_a_yes(form):
    c, _, f, b, t = form(tariff=None)
    old = f.read_text(encoding="utf-8")
    assert ask(c, b, drop(t, "2026-06"))["lost"] == ["補充的離峰日 2026-09-28"]
    for sure in ({}, {"sure": False}, {"sure": 1}):
        r = save(c, b, terms=drop(t, "2026-06") | sure)
        assert r.status_code == 400 and "我知道會刪掉" in r.json()["detail"] and f.read_text(encoding="utf-8") == old
    assert save(c, b, terms=drop(t, "2026-06") | {"sure": True}).status_code == 200


def test_changing_a_row_keeps_its_offdays_and_unknown_keys(form):
    c, _, f, b, t = form()
    p = t["changes"][1]["tariff"]
    assert save(c, b, terms=put(t, "2026-06", tariff=p | {"pf": .8})).status_code == 200
    assert site_of(f)["changes"][1]["tariff"] == {"plan": "hv2", "pf": .8, "offdays": ["2026-09-28"]}


@pytest.mark.parametrize("new, kept", [({"pf": .9}, True), ({"plan": "hv2"}, False), ({"own": False}, False)])
def test_own_rates(form, new, kept):
    c, _, f, b, t = form(tariff=OWN, changes=[{"from": "2026-03", "tariff": OWN}])
    assert t["first"]["tariff"]["own"] and t["changes"][0]["tariff"]["own"]
    for t2, name in ((t | {"first": t["first"] | {"tariff": t["first"]["tariff"] | new}}, "一開始"), (put(t, "2026-03", tariff=t["changes"][0]["tariff"] | new), "2026 年 3 月起")):
        assert ask(c, b, t2)["lost"] == ([] if kept else [name + "的自訂單價"])
        assert save(c, b, terms=t2).status_code == (200 if kept else 400)
        if kept:
            s = site_of(f)
            assert (s["tariff"] if name == "一開始" else s["changes"][0]["tariff"]) == OWN | {"pf": .9}
            d = c.post("/api/config/load", json={}).json()
            b, t = {k: d[k] for k in KEYS}, d["terms"]


def test_a_new_row_can_take_over_own_rates(form):
    c, _, f, b, t = form(tariff=OWN, changes=None)
    go = lambda **k: ask(c, b, add(t, **{"from": NEXT, "tariff": PLAN | k}))
    assert go(own=True) == f"{term_settings.ym(NEXT)}起的值和前一筆完全相同，沒有改變"
    assert "自訂單價" in go(own=True, pf=.9)["lines"][0] and "自訂單價" not in go(plan="hv2", own=True)["lines"][0] and "自訂單價" not in go()["lines"][0]
    assert save(c, b, terms=add(t, **{"from": NEXT, "tariff": PLAN | {"own": True, "pf": .9}})).status_code == 200 and site_of(f)["changes"][0]["tariff"] == {"plan": "hv3", "pf": .9, "rates": OWN["rates"]}
    d = c.post("/api/config/load", json={}).json()
    assert ask(c, {k: d[k] for k in KEYS}, drop(d["terms"], NEXT))["lost"] == [f"{term_settings.ym(NEXT)}起的自訂單價"]


# ---------------------------------------------------------------- 影響哪些月份
def _some(r, first=False):
    plan = lambda: {"plan": r.choice(["hv3", "hv2"]), "pf": r.choice([None, .8, .95]), "semi_kw": 0, "sat_kw": 0, "off_kw": r.choice([0, 0, 40]), "own": False}
    out = {"kw": r.choice([None, 100, 200, 250]), "tariff": plan(), "cf": r.choice([.4, .467, .5])}
    return out if first else {k: out[k] for k in r.sample(list(out), r.randint(1, 3))}


def _tries(seed):
    """隨機的一份設定和一次改動。回傳 (改之前的 site, 改之後的 site, 說明)，擋下的是 None"""
    r = random.Random(seed)
    s = {"contract_kw": 200, "tariff": {"plan": "hv3"}}
    to = lambda ms: {"first": _some(r, True), "changes": [{"from": m} | _some(r) for m in ms]}
    months = [_next(NOW, -i) for i in range(-3, 7)]
    try:
        term_settings.apply(s, to(r.sample(months, r.randint(0, 4))))
        t, old = term_settings.show(s), copy.deepcopy(s)
        for _ in range(r.randint(1, 2)):
            do, n = r.choice(["add", "edit", "move", "drop", "first"]), len(t["changes"])
            free = [m for m in months if m not in {x["from"] for x in t["changes"]}]
            if do == "first":
                t["first"] = _some(r, True)
            elif do == "add" or not n:
                t["changes"].append({"from": r.choice(free)} | _some(r))
            elif do == "drop":
                t["changes"].pop(r.randrange(n))
            elif do == "move":
                t["changes"][r.randrange(n)]["from"] = r.choice(free)
            else:
                i = r.randrange(n)
                t["changes"][i] = {k: t["changes"][i][k] for k in ("from", "was") if k in t["changes"][i]} | _some(r)
        return old, s, term_settings.check(s, t, load)
    except ValueError as e:
        assert "完全相同" in str(e)
        return None


def _inside(xs, m):
    return any((not a or a <= m) and (not b or m <= b) for a, b in xs)


def test_affected_months_match_month_by_month():
    """影響月份和逐月比對一致，說明文字只在真的有以前的月份會變時才警告。"""
    n = warned = 0
    for seed in range(600):
        if not (got := _tries(seed)):
            continue
        old, new, r = got
        a, b = load(old), load(new)
        sp, bad = term_settings.spans(a, b), set()
        for i in range(-90, 70):
            m = _next(NOW, i)
            x, y = a.in_month(m), b.in_month(m)
            bill, co2 = (x.contract_kw, x.tariff) != (y.contract_kw, y.tariff), x.carbon_factor != y.carbon_factor
            assert (_inside(sp["電費"], m), _inside(sp["碳排"], m)) == (bill, co2), (seed, m)
            bad |= {"電費"} if bill and i <= 0 else set()
            bad |= {"碳排"} if co2 and i <= 0 else set()
        said = "".join(x["text"] for x in r["notes"] if "會重算" in x["text"] and "改的是一開始" not in x["text"])
        assert {k for k in ("電費", "碳排") if k in said} == bad, (seed, r)
        if r["lines"] and not bad and (sp["電費"] or sp["碳排"]):
            assert any("以前的月份不變" in x["text"] for x in r["notes"]), (seed, r)
        n, warned = n + 1, warned + bool(bad)
    assert n > 400 and 100 < warned < n


def test_real_bills_change_only_in_those_months(world):  # noqa: F811
    """真的算一次電費：沒說會變的月份，一毛都不能變。沒有契約容量的月份用建議值試算，不在比較範圍。"""
    y, m = int(NOW[:4]), int(NOW[5:])
    start = tuple(int(x) for x in _next(NOW, -5).split("-")) + (1,)
    bill = lambda s: {x["month"]: (x["total"], x["basic"], x["energy"]) for x in world(s, now=(y, m, 20, 12, 7), start=start).cost.report()["months"]}
    n = same = 0
    for seed in range(40):
        if not (got := _tries(seed)) or n == 8:
            continue
        old, new, _ = got
        sp, a, b, o, w = term_settings.spans(load(old), load(new))["電費"], bill(old), bill(new), load(old), load(new)
        for k in a:
            if o.in_month(k).contract_kw and w.in_month(k).contract_kw and not _inside(sp, k):
                assert a[k] == b[k], (seed, k)
                same += 1
        n += 1
    assert n == 8 and same > 5


@pytest.mark.parametrize("edit, words", [
    (lambda t: put(t, "2026-03", kw=260), ["2026 年 3 月到現在的電費"]),
    (lambda t: put(t, "2026-06", cf=.4), ["2026 年 6 月到現在的碳排"]),
    (lambda t: add(t, **{"from": "2026-04", "kw": 300}), ["2026 年 4 月到現在的電費"]),
    (lambda t: add(add(t, **{"from": "2026-04", "kw": 300}), **{"from": "2026-05", "kw": 250}), ["會重算 2026 年 4 月的電費"]),
    (lambda t: t | {"first": t["first"] | {"kw": 100}}, ["從一開始到 2026 年 2 月的電費", "改的是一開始的值"]),
])
def test_effect_in_words(form, edit, words):
    c, _, _, b, t = form()
    r = ask(c, b, edit(t))
    assert [n["warn"] for n in r["notes"]] == [True] * len(words) and all(w in n["text"] for w, n in zip(words, r["notes"])), r


def test_says_when_the_owner_will_start_to_see_costs(form):
    c, _, _, b, t = form(tariff=None, changes=None)
    told = lambda t: any("自動寄給業主" in n["text"] for n in ask(c, b, t)["notes"])
    assert told(add(t, **{"from": NOW, "tariff": PLAN})) and told(add(t, **{"from": NEXT, "tariff": PLAN})) and told(add(t, **{"from": _next(NOW, 3), "tariff": PLAN}))
    assert not told(add(t, **{"from": NEXT, "kw": 300})) and not told(add(t, **{"from": NEXT, "tariff": PLAN, "kw": None}))


# ---------------------------------------------------------------- 直接呼叫 API
BIG = [{"from": _next("2020-01", i), "kw": 100 + i} for i in range(61)]


@pytest.mark.parametrize("edit, word", [
    (lambda t: add(t, **{"from": "2019-12", "kw": 1}), "2020 年 1 月"), (lambda t: add(t, **{"from": _next(NOW, 61), "kw": 1}), "之間"), (lambda t: add(t, **{"from": "2026-13", "kw": 1}), "之間"),
    (lambda t: add(t, **{"from": "2026-3", "kw": 1}), "之間"), (lambda t: add(t, **{"from": "２０２６-03", "kw": 1}), "之間"), (lambda t: add(t, **{"from": "2026-07\n", "kw": 1}), "之間"),
    (lambda t: add(t, **{"from": "2026-03", "kw": 1}), "有兩筆"), (lambda t: put(t, "2026-06", **{"from": "2026-03"}), "有兩筆"), (lambda t: add(t, **{"from": "2026-07", "was": "2026-03", "kw": 1}), "格式不對"),
    (lambda t: t | {"changes": BIG}, "最多 60 筆"), (lambda t: add(t, **{"from": NEXT}), "至少勾選一項"), (lambda t: add(t, **{"from": NEXT, "kw": 250}), "完全相同"),
    (lambda t: put(t, "2026-03", kw=200), "完全相同"), (lambda t: add(t, **{"from": NEXT, "cf": .45}), "完全相同"),
    *[(lambda t, v=v: add(t, **{"from": NEXT, "kw": v}), "契約容量") for v in (0, -1, 1_000_001, "300", True, [1])], *[(lambda t, v=v: add(t, **{"from": NEXT, "cf": v}), "碳排係數") for v in (-.1, 2.1, None, "0.4")],
    *[(lambda t, v=v: add(t, **{"from": NEXT, "tariff": v}), "電價種類") for v in (None, {}, "hv3", {"plan": "zz"})], *[(lambda t, v=v: add(t, **{"from": NEXT, "tariff": PLAN | {"pf": v}}), "功率因數") for v in (0, 1.01, -1, "1")],
    (lambda t: add(t, **{"from": NEXT, "tariff": PLAN | {"plan": "hv2", "semi_kw": 5}}), "沒有半尖峰契約"), (lambda t: add(t, **{"from": NEXT, "tariff": PLAN | {"off_kw": -5}}), "離峰契約"),
    (lambda t: t | {"first": None}, "格式不對"), (lambda t: {"first": t["first"]}, "格式不對"), (lambda t: t | {"changes": ["2026-03"]}, "格式不對"), (lambda t: t | {"changes": [{"from": 3}]}, "格式不對"),
])
def test_mistakes_are_explained_and_nothing_is_written(form, edit, word):
    c, app, f, b, t = form()
    old, again = f.read_text(encoding="utf-8"), count_restarts(app)
    assert word in ask(c, b, edit(t))
    r = save(c, b, terms=edit(t) | {"sure": True}, report_by="甲")
    assert r.status_code == 400 and word in r.json()["detail"] and f.read_text(encoding="utf-8") == old and not again


def test_limits_are_allowed(form):
    c, _, _, b, t = form(changes=None)
    r = ask(c, b, t | {"changes": BIG[:60]})
    assert len(r["lines"]) == 60
    for x in ({"kw": .5}, {"kw": 1_000_000}, {"cf": 0}, {"cf": 2}, {"tariff": PLAN | {"pf": 1}}, {"tariff": PLAN | {"semi_kw": 5}}):
        assert len(ask(c, b, add(t, **{"from": _next(NOW, 60)} | x))["lines"]) == 1, x
    assert len(ask(c, b, add(t, **{"from": "2020-01", "kw": 1}))["lines"]) == 1


def test_old_rows_outside_the_range_do_not_block(form):
    """設定檔裡本來就有的，月份再早也照留；和前一筆相同的舊資料也不擋別的改動。"""
    c, _, f, b, t = form(changes=[{"from": "2015-01", "contract_kw": 200}, {"from": "2026-03", "contract_kw": 250}])
    assert save(c, b, terms=put(t, "2026-03", kw=260)).status_code == 200
    assert site_of(f)["changes"] == [{"from": "2015-01", "contract_kw": 200}, {"from": "2026-03", "contract_kw": 260}]


def test_unreadable_file_still_opens_the_other_tabs(page):  # noqa: F811
    c, _, _, b = page(text(contract_kw="很多"))
    t = c.post("/api/config/load", json={}).json()["terms"]
    assert list(t) == ["error"] and "讀不懂" in t["error"]
    r = c.post("/api/config/terms", json={"rev": b["rev"], "terms": {"first": {}, "changes": []}})
    assert r.status_code == 400


# ---------------------------------------------------------------- 誰能用、同時改
def test_who_may_use_it(env, tmp_path):  # noqa: F811
    c, app, f = env(("10.0.0.5", 5), "10.0.0.2")
    b = {"rev": "", "terms": {"first": {}, "changes": []}}
    assert c.post("/api/config/terms", json=b).json()["detail"] == "請輸入設定碼" and c.post("/api/config/terms", json=b | {"code": "猜的"}).status_code == 403
    assert c.post("/api/config/terms", json=b, headers={"X-EMS": ""}).status_code == 403
    assert [may(r, "POST", "/api/config/terms") for r in ("admin", "engineer", "viewer")] == [True, False, False]
    acc = Accounts(tmp_path)
    acc.add("boss", "password1", "admin")
    acc.add("eng", "password1", "engineer")
    c.post("/api/login", json={"name": "eng", "password": "password1"})
    assert c.post("/api/config/terms", json=b).status_code == 403
    c.post("/api/login", json={"name": "boss", "password": "password1"})
    assert c.post("/api/config/terms", json=b).status_code == 400


def test_trial_mode(env, tmp_path):  # noqa: F811
    c, _, _ = env(target=tmp_path / "還沒有" / "site.yaml")
    assert "接上真的電表" in c.post("/api/config/terms", json={"rev": "", "terms": {"first": {}, "changes": []}}).json()["detail"]


def test_two_people_saving_at_once(form):
    c, _, f, b, t = form()
    go = threading.Barrier(2)

    def one(kw):
        go.wait()
        return save(c, b, terms=add(t, **{"from": NEXT, "kw": kw}))
    with ThreadPoolExecutor(2) as ex:
        rs = list(ex.map(one, [301, 302]))
    assert sorted(r.status_code for r in rs) == [200, 400] and "剛被別人改過" in next(r for r in rs if r.status_code == 400).json()["detail"]
    assert site_of(f)["changes"][-1]["contract_kw"] == (301 if rs[0].status_code == 200 else 302)
    assert "剛被別人改過" in ask(c, b, t)


def test_restoring_waits_for_a_save(form, tmp_path):
    """還原設定要等正在存的那一次寫完，才不會互相蓋掉。"""
    c, app, f, b, t = form()
    Accounts(tmp_path).add("boss", "password1", "admin")
    assert c.post("/api/login", json={"name": "boss", "password": "password1"}).status_code == 200
    old = f.read_text(encoding="utf-8")
    assert save(c, b, terms=add(t, **{"from": NEXT, "kw": 300})).status_code == 200
    first = app.state.history.list()["versions"][-1]["id"]
    with ThreadPoolExecutor(1) as ex:
        with app.state.wizard.saving:
            job = ex.submit(c.post, "/api/settings/restore", json={"id": first})
            time.sleep(.4)
            assert not job.done() and f.read_text(encoding="utf-8") != old
        assert job.result(10).status_code == 200
    assert f.read_text(encoding="utf-8") == old


# ---------------------------------------------------------------- 設定精靈、匯入
def test_wizard_shows_the_present_contract(env):  # noqa: F811
    c, _, f = env()
    get = lambda: c.post("/api/wizard/load", json={}).json()
    assert get()["contract"] is None
    for changes, kw in (([{"from": "2026-03", "contract_kw": 250}, {"from": NEXT, "contract_kw": 999}], 250), ([{"from": NEXT, "contract_kw": 999}], 100), ([{"from": "2026-06", "contract_kw": 0}, {"from": "2026-03", "contract_kw": 250}], None)):
        d = yaml.safe_load(f.read_text(encoding="utf-8"))
        d["site"]["changes"] = changes
        f.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
        now = get()
        assert now["contract"] == {"kw": kw} and now["site"]["contract_kw"] == 100
    r = c.post("/api/wizard/save", json={k: now[k] for k in ("rev", "site", "lines", "devices", "nodes")} | {"site": now["site"] | {"contract_kw": 300}})
    assert r.status_code == 400 and "「系統設定」的「電價與契約容量」" in r.json()["detail"]
    sent = {"site": now["site"], "lines": now["lines"], "devices": now["devices"], "nodes": now["nodes"]}
    got = c.post("/api/wizard/import-check", json={"rows": [row("site", 案場名稱="新名稱", **{"契約容量（kW）": 300})], "now": sent}).json()["rows"][0]
    assert got["st"] == "err" and "電價與契約容量" in str(got)


# ---------------------------------------------------------------- 換月的三個小問題
def test_month_total_starts_over_at_midnight(world):  # noqa: F811
    """本月用電暫存 5 分鐘，跨月時不能把上個月的度數算給新的月份。"""
    w = world({"contract_kw": 200}, now=(2027, 4, 30, 23, 58), end=(2027, 5, 2))
    live = lambda: (w.q._cache.pop("overview", None), w.q.overview())[1]["month_kwh"]
    april = live()
    w.t = ts(2027, 5, 1, 0, 1)
    assert april > 50_000 and live() < 1_000


def test_last_quarter_hour_before_the_contract_ends(alert_env):  # noqa: F811
    """這個月起取消契約，上個月最後 15 分鐘超約還是要通知。"""
    e = alert_env(site={"contract_kw": 100, "changes": [{"from": "2027-01", "contract_kw": 0}]}, t0=datetime(2026, 12, 31, 23, 44, 30, tzinfo=timezone(timedelta(hours=8))))
    e.run(1, kw=40)
    e.run(14, kw=60)
    n = len(e.ch.sent)
    e.run(6, kw=60)
    assert any("已經超約" in s for s in e.titles[n:])
    n = len(e.ch.sent)
    e.run(40, kw=60)
    assert not any("超約" in s and "恢復" not in s for s in e.titles[n:])


# ---------------------------------------------------------------- 畫面
TERMS = {"first": {"kw": 200, "tariff": PLAN | {"days": 0, "own": True}, "cf": .467}, "now": "2027-01", "min": "2020-01", "max": "2032-01", "max_rows": 60,
         "changes": [{"from": "2026-03", "was": "2026-03", "kw": 250}, {"from": "2027-06", "was": "2027-06", "tariff": PLAN | {"plan": "hv2", "pf": .95}, "cf": .45}],
         "plans": {"hv3": {"name": "高壓三段式", "semi": True}, "hv2": {"name": "高壓二段式", "semi": False}}}


def _tm(body: str, **terms):
    src = base64.b64encode((WEB / "term_settings.js").read_bytes()).decode()
    return _page(f"""
      globalThis.nf = (x, d = 0) => Number(x).toFixed(d); globalThis.sent = []; globalThis.reply = {{lines: ['改了'], notes: [{{text: '<i>重算', warn: true}}], lost: []}};
      globalThis.post = (u, b) => {{ sent.push([u, b]); return {{then: (f) => f(reply)}}; }};
      (0, eval)(${{JSON.stringify(Buffer.from('{src}', 'base64').toString() + ';Object.assign(globalThis, {{TM, tmAt, tmStep, tmSay, tmValue, tmForm, tmClick, tmInput, tmChange, tmSubmit, tmDiff}})')}}); CF.tab = 'price'; cfDraw();
      const act = (a, m) => tmClick({{dataset: {{a: 'tm-' + a, m}}}}), tick = (k, checked) => tmChange({{dataset: {{t: 'on', k}}, type: 'checkbox', checked}}), pick = (t, value) => tmChange({{dataset: {{t}}, type: 'select-one', value}}), type = (t, value) => tmInput({{dataset: {{t}}, type: 'number', value}});
      const flag = (t, checked) => tmChange({{dataset: {{t}}, type: 'checkbox', checked}}), took = (r) => {{ TM.seen = r; cfDraw(); }};
      {body}""", {"terms": TERMS | terms})


def test_page_shows_the_list():
    r = _tm("return {html: html(), step: [tmStep('2026-12', 1), tmStep('2027-01', -1)], off: off(), at: [tmAt('kw', '2026-02'), tmAt('kw', '2026-03'), tmAt('cf', '2027-05')]};")
    h = r["html"]
    assert h.index("2027 年 6 月起") < h.index("2026 年 3 月起</h3>") < h.index("一開始的值</h3>") and h.count(">現在</span>") == 1 and h.count("還沒開始") == 1
    assert "200 kW → <b>250 kW</b>" in h and "高壓三段式（自訂單價） → <b>高壓二段式（功率因數 0.95）</b>" in h and "0.467 kg/kWh → <b>0.45 kg/kWh</b>" in h
    assert r["step"] == ["2027-01", "2026-12"] and r["at"] == [[200, ""], [250, "2026-03"], [.467, ""]] and r["off"]


def test_page_form_starts_from_the_previous_values():
    r = _tm("""
      const o = {}; act('add'); o.start = [TM.edit.from, tmValue(), html().includes('data-k="kw"'), html().includes('data-t="kw"')];
      tick('kw', true); o.kw = tmValue(); type('kw', '300'); o.typed = tmValue(); type('kw', ''); o.empty = tmValue(); flag('none', true); o.none = tmValue(); tick('kw', false);
      tick('tariff', true); o.tariff = tmValue(); o.own = html().includes('沿用設定檔裡的自訂單價'); act('more'); type('semi_kw', '5'); o.semi = tmValue().tariff.semi_kw;
      pick('plan', 'hv2'); o.two = [tmValue().tariff, html().includes('沿用'), html().includes('data-t="semi_kw"')]; tick('tariff', false);
      o.wrong = [foot().includes('還沒按'), off()]; CF.now.report_by = '乙'; o.wrong2 = [foot().includes('還沒按'), off()];
      pick('year', '2026'); pick('month', '3'); o.same = [TM.edit.row.from, TM.edit.on.kw, TM.edit.kw, TM.msg[0]]; act('no'); o.closed = TM.edit; return o;""")
    own = {"plan": "hv3", "pf": None, "own": True, "semi_kw": 0, "sat_kw": 0, "off_kw": 0}
    assert r["start"] == ["2027-02", {}, True, False] and [r[k]["kw"] for k in ("kw", "typed", "empty", "none")] == [250, 300, 0, None]
    assert r["tariff"] == {"tariff": own} and r["own"] and r["semi"] == 5 and r["two"] == [own | {"plan": "hv2", "own": False}, False, False]
    assert r["wrong"] == [False, True] and r["wrong2"] == [True, True]
    assert r["same"][:3] == ["2026-03", True, 250] and "已經有一筆" in r["same"][3] and r["closed"] is None


def test_page_without_a_contract_can_type_at_once():
    r = _tm("act('add'); tick('kw', true); return [TM.edit.none, html().includes('disabled value') || /data-t=\"kw\"[^>]*disabled/.test(html())];", first={"kw": None, "tariff": None, "cf": .467}, changes=[])
    assert r == [False, False]


def test_page_next_month_already_has_a_row():
    r = _tm("act('add'); return [TM.edit.row?.from, TM.msg[0]];", changes=[{"from": "2027-02", "was": "2027-02", "kw": 1}])
    assert r[0] == "2027-02" and "已經有一筆" in r[1]


def test_page_asks_before_losing_something():
    r = _tm("""
      const o = {none: [cfDiff(), CF.more.price.body() === undefined]};
      took({lines: ['刪除 <b>'], notes: [{text: '<i>重算', warn: true}], lost: ['自訂單價']}); o.ask = [foot(), off()];
      flag('sure', true); o.ok = [off(), CF.more.price.body().sure, CF.more.price.body().changes.length]; cfClick({dataset: {a: 'undo'}}); o.undo = [cfDiff(), TM.sure]; return o;""")
    assert r["none"] == [[], True] and "自訂單價會一起刪掉" in r["ask"][0] and "&#60;i" in r["ask"][0] and "<i>" not in r["ask"][0] and "刪除 <b>" not in r["ask"][0] and r["ask"][1]
    assert r["ok"] == [False, True, 2] and r["undo"] == [[], False]


def test_page_says_when_the_file_cannot_be_read():
    r = _page(f"""(0, eval)(${{JSON.stringify(Buffer.from('{base64.b64encode((WEB / "term_settings.js").read_bytes()).decode()}', 'base64').toString())}}); CF.tab = 'price'; cfDraw(); CF.now.report_by = '乙'; return [html(), off()];""", {"terms": {"error": "讀不懂<"}})
    assert "讀不懂&#60;" in r[0] and "data-a=\"tm-add\"" not in r[0] and r[1] is False


def test_page_ticking_again_takes_the_value_before_this_row():
    r = _tm("act('edit', '2026-03'); const own = TM.edit.kw; tick('kw', false); tick('kw', true); return [own, TM.edit.kw];")
    assert r == [250, 200]
