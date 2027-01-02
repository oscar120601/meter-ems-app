"""監控點架構：上下層、空間、設備，和共用的加總規則（任務單 J 4.1、4.2）。資料都是虛構的。"""
import copy
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.config import ConfigError
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store
from meter_ems.tree import Flow, add_up
from tests.test_widgets_layout import _run_node

WEB = Path(__file__).parent.parent / "meter_ems" / "web"

DAY, OFF = 86400, 8 * 3600
TODAY = (int(time.time()) + OFF) // DAY * DAY - OFF
E, P = {"energy_kwh": {"path": "e"}}, {"power_kw": {"path": "p"}}

# 代號: (每小時幾度, 角色, 分類, 位置, 上層, 設備)。總表 100，三個總盤都裝在變電室，用電在各樓層
METERS = {
    "M": (100, "main", "總表", "B2F/變電室", "", ""),
    "AC": (40, "branch", "空調", "B2F/變電室", "M", ""),
    "LT": (30, "branch", "照明", "B2F/變電室", "M", ""),
    "PW": (20, "branch", "動力", "1F/廚房", "M", ""),
    "CH": (25, "sub", "空調", "B2F/機房", "AC", "冰水系統/1 號主機"),
    "PP": (5, "sub", "空調", "B2F/機房", "AC", "冰水系統/1 號主機"),
    "AH": (8, "sub", "空調", "3F/機房", "AC", "空調箱/3F"),
    "L1": (10, "sub", "照明", "1F/大廳", "LP1", ""),
    "L2": (12, "sub", "照明", "2F/辦公室", "LP2", ""),        # 上面隔兩個沒有電表的盤
    "L3": (5, "sub", "照明", "3F/辦公室", "LT", ""),
    "PS": (6, "sub", "插座", "1F/廚房", "PW", ""),
    "XX": (7, "sub", "照明", "2F/辦公室", "", ""),            # 上層待確認
}
CATS = {"空調": 40, "照明": 30, "動力": 14, "插座": 6}          # 加起來 90，總表多的 10 是未計量
FLOORS = {"1F": 30, "2F": 12, "3F": 13, "B2F": 30}           # 加起來 85，剩下 15 還沒分到空間
NODES = [{"id": "LP1", "name": "照明盤一", "parent": "LT"}, {"id": "LP2", "name": "照明盤二", "parent": "LP1", "check": "推定", "note": "看線號"}]


def conf(meters=METERS, nodes=NODES, extra=(), no_power=()):
    devs = [{"id": i, "line": "L", "name": i, "topic": i, "role": r, "category": c, "path": at, "points": E if i in no_power else E | P,
             **({"parent": up} if up else {}), **({"equip": eq} if eq else {})} for i, (_, r, c, at, up, eq) in meters.items()]
    return copy.deepcopy({"site": {"name": "虛構大樓"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}], "devices": [*devs, *extra], "nodes": nodes})


@pytest.fixture
def open_site(tmp_path):
    made = []

    def make(d=None, rate=None, gone=(), days=32):
        """rate 改某顆電表每小時幾度；gone 是完全沒有資料的電表。"""
        d = d or conf()
        site, st = config.parse(d), Store(tmp_path / f"{len(made)}.db")
        made.append(st)
        st.register(site.point_ids())
        speed = {i: v[0] for i, v in METERS.items()} | (rate or {})
        rows = []
        for t in range(TODAY - days * DAY, min(TODAY + DAY, int(time.time())), 900):
            for c in site.circuits:
                if c.id not in gone and c.id in speed:
                    v = speed[c.id]
                    rows += [(st.ids[f"{c.id}:energy_kwh"], t, 1000 + v * (t - TODAY + days * DAY) / 3600)] if "energy_kwh" in c.points else []
                    rows += [(st.ids[f"{c.id}:power_kw"], t, v)] if "power_kw" in c.points else []
                    rows += [(st.ids[f"{c.id}:energy_rev_kwh"], t, 100 + .1 * v * (t - TODAY + days * DAY) / 3600)] if "energy_rev_kwh" in c.points else []
        st.insert(rows)
        st.maintain(time.time())
        c = TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"})
        c.site = site
        return c
    yield make
    for st in made:
        st.db.close()


def f_month0():
    d = time.gmtime(time.time() + OFF)
    return TODAY - (d.tm_mday - 1) * DAY


def get(c, url, **k):
    r = c.get(url, params=k)
    assert r.status_code == 200, r.text
    return r.json()


def tree(c, view):
    return {n["key"]: n for n in get(c, "/api/tree", view=view, period="yesterday")["nodes"]}


near = lambda v: pytest.approx(v * 24, rel=1e-6)


# ---------------------------------------------------------------- 三種樹
def test_floors_are_seen_and_add_up_to_the_main_meter(open_site):
    n = tree(open_site(), "place")
    assert {k[4:]: x["kwh"] for k, x in n.items() if x["parent"] == "total"} == {k: near(v) for k, v in FLOORS.items()} | {}
    assert n["total"]["kwh"] == near(100) and n["total"]["rest_kwh"] == near(15)
    assert n["loc.B2F/機房"]["kwh"] == near(30) and not n["loc.B2F/變電室"]["kwh"]     # 總盤裝在那裡，不等於電用在那裡
    assert n["loc.1F/廚房"]["kwh"] == near(20)                                       # 上下層都在廚房：用上層，不重複加
    assert n["PW"]["kwh"] == near(14) and n["PS"]["kwh"] == near(6) and "扣掉下層" in n["PW"]["name"]
    assert "XX" not in n and "AC" not in n


def test_feeder_goes_through_boards_without_a_meter(open_site):
    r = get(open_site(), "/api/tree", view="feeder", period="yesterday")
    n = {x["key"]: x for x in r["nodes"]}
    assert n["LP1"]["kind"] == "board" and n["LP1"]["parent"] == "LT" and n["LP1"]["kwh"] == near(22) and n["LP1"]["rest_kwh"] is None
    assert n["LP2"]["kwh"] == near(12) and n["LP2"]["check"] == "推定" and n["LP2"]["note"] == "看線號" and n["L2"]["parent"] == "LP2"
    assert n["LT"]["rest_kwh"] == near(3) and n["AC"]["rest_kwh"] == near(2)
    assert n["M"]["rest_kwh"] == near(10)
    assert r["loose"] == ["XX"] and n["XX"]["parent"] == "?" and n["XX"]["kwh"] == near(7) and n["XX"]["check"] == "待確認"
    assert n["?"]["parent"] is None and n["?"]["kwh"] is None and n["?"]["need"] == 1        # 自成一組，不給合計


def test_equipment(open_site):
    n = tree(open_site(), "equip")
    assert n["eq.冰水系統"]["kwh"] == n["eq.冰水系統/1 號主機"]["kwh"] == near(30) and n["eq.空調箱"]["kwh"] == near(8)
    assert n["total"]["rest_kwh"] == near(62)


def test_equipment_uses_the_parent_when_children_are_not_labelled():
    m = METERS | {"AC": (40, "branch", "空調", "B2F", "M", "空調系統"), "CH": (25, "sub", "空調", "B2F", "AC", ""), "PP": (5, "sub", "空調", "B2F", "AC", "空調系統/水泵"), "AH": (8, "sub", "空調", "3F", "AC", "")}
    f = Flow(config.parse(conf(m)))
    assert f.pieces("eq.空調系統") == [("AC", ())] and f.pieces("eq.空調系統/水泵") == [("PP", ())]
    m["AH"] = (*m["AH"][:5], "空調箱")                               # 有一顆明寫是別套，上層就不能整顆算進來
    f = Flow(config.parse(conf(m)))
    assert f.pieces("eq.空調系統") == [("CH", ()), ("PP", ())] and f.pieces("eq.空調箱") == [("AH", ())]


# ---------------------------------------------------------------- 每一頁的合計都一樣
def test_every_page_uses_the_same_sums(open_site):
    c = open_site()
    keys = {f"cat.{k}": v for k, v in CATS.items()} | {f"loc.{k}": v for k, v in FLOORS.items()} | {"eq.冰水系統": 30, "LP1": 22, "total": 100, "loc.B2F/機房/空調": 30}
    t0, t1 = TODAY - 3 * DAY, TODAY
    use = {s["key"]: s["points"] for s in get(c, "/api/usage", key=list(keys), bucket="day", **{"from": t0, "to": t1})["series"]}
    kw = {s["key"][:-9]: s["points"] for s in get(c, "/api/series", key=[f"{k}:power_kw" for k in list(keys)[:8]], **{"from": t0, "to": t1})["series"]}
    for k, v in keys.items():
        assert [p[1] for p in use[k]] == [near(v)] * 3, k
        assert k not in kw or {round(p[1], 6) for p in kw[k]} == {v}, k
        h = get(c, "/api/heat", key=k, days=5)
        assert {x and round(x, 6) for x in h["days"][2]["kw"]} == {v}
    assert len(kw) == 8
    share = get(c, "/api/share", **{"from": t0, "to": t1})
    assert sum(x["kwh"] for x in share["rows"]) == pytest.approx(90 * 72) and share["missing"] == 0
    by = lambda f: {k: pytest.approx(sum(x["kwh"] for x in share["rows"] if x[f] == k)) for k in {x[f] for x in share["rows"]}}
    assert by("category") == {k: v * 72 for k, v in CATS.items()}
    assert by("area")["還沒分到空間"] == 5 * 72 and by("area")["1F/廚房"] == 20 * 72
    ov = {x["name"]: x["kwh"] for x in get(c, "/api/overview")["categories"]}
    whole = sum(ov.values())
    if whole > 100:                                                 # 剛過午夜時還沒有用量
        assert {k: v / whole for k, v in ov.items()} == pytest.approx({k: v / 90 for k, v in CATS.items()}, rel=.02)


def test_off_hours_and_monthly_and_cost_do_not_count_twice(open_site):
    c = open_site()
    idle = get(c, "/api/idle", days=7)
    assert sum(x["kwh"] for x in idle["rows"]) == pytest.approx(90 * 24 * 7, rel=.01)
    m = time.strftime("%Y-%m", time.gmtime(TODAY + OFF - int(time.strftime("%d", time.gmtime(TODAY + OFF))) * DAY))
    r = get(c, "/api/monthly", month=m)
    part = lambda k: {x["name"]: x["share"] if "share" in x else x["kwh"] / r["kwh"] for x in r[k]}
    assert part("categories") == pytest.approx({k: v / 100 for k, v in CATS.items()})
    assert part("places") == pytest.approx({k: v / 100 for k, v in FLOORS.items()} | {"還沒分到空間": .05})
    assert sum(x["kwh"] for x in r["circuits"]) == pytest.approx(r["kwh"] * .9) and r["rest_kwh"] == pytest.approx(r["kwh"] * .1)


def test_forecast_and_compare_take_the_new_sums(open_site):
    c = open_site()
    f = get(c, "/api/forecast", key="cat.動力")
    assert f["ready"], f
    assert f["month_kwh"]["so_far"] == pytest.approx(14 * (time.time() - f_month0()) / 3600, abs=14 * .6)
    assert all(d["kwh"] == pytest.approx(14 * 24) and d["kw"] == pytest.approx(14) for d in f["days"])
    r = get(c, "/api/compare", key="cat.動力", b0=TODAY - 30 * DAY, b1=TODAY - 16 * DAY, a0=TODAY - 15 * DAY, a1=TODAY - DAY)
    assert "error" not in r and r["actual_kwh"] == pytest.approx(14 * 24 * 14)


def test_cost_by_circuit_adds_up_to_the_feeders(open_site):
    d = conf()
    d["site"] |= {"contract_kw": 200, "tariff": {"plan": "hv3"}}
    m = time.strftime("%Y-%m", time.gmtime(TODAY + OFF - int(time.strftime("%d", time.gmtime(TODAY + OFF))) * DAY))
    r = get(open_site(d, rate={"PS": 23}), "/api/cost/month", month=m)
    kwh = {x["circuit"]: x["kwh"] for x in r["rows"]}
    whole = kwh["CH"] / 25
    assert kwh == pytest.approx({k: v * whole for k, v in {"AC": 2, "LT": 3, "PW": -3, "CH": 25, "PP": 5, "AH": 8, "L1": 10, "L2": 12, "L3": 5, "PS": 23}.items()})
    assert sum(kwh.values()) == pytest.approx(90 * whole)                 # 下層比上層多時照樣是負的，加起來才會對
    assert {x["circuit"]: round(x["kw"], 6) for x in r["who"]}["LT"] == 3


def test_live_value_on_the_dashboard_uses_the_same_sums():
    src = (WEB / "widgets.js").read_text(encoding="utf-8")
    fn = src[src.index("  function now(live, key) {"):src.index("  // 同一個來源在每張圖用同一格顏色")]
    real = src[src.index("  const sumsOf = "):src.index("  /** 取一個小部件的資料")]
    got = _run_node(f"""
const srcOf = (k) => k.slice(0, k.lastIndexOf(':')), qOf = (k) => k.slice(k.lastIndexOf(':') + 1), group = (s) => s.startsWith('cat.') || s === 'old';
const SITE = {{sums: {{'cat.a': [['PW', ['PS']], ['L1', []]]}}}};
const where = () => '', extra = new Map();
{real}
{fn}
const v = (v, stale = false) => ({{v, t: 5, stale}});
console.log(JSON.stringify([now({{'PW:power_kw': v(20), 'PS:power_kw': v(6), 'L1:power_kw': v(3)}}, 'cat.a:power_kw'),
  now({{'PW:power_kw': v(20), 'PS:power_kw': v(6, true), 'L1:power_kw': v(3)}}, 'cat.a:power_kw'), now({{}}, 'cat.a:power_kw'), now({{'PW:power_kw': v(20)}}, 'PW:power_kw'), now({{}}, 'old:power_kw')]));
""")
    assert [(x["v"], x["miss"], x["stale"]) for x in got] == [(17, 0, False), (3, 1, False), (None, 3, True), (20, 0, False), (None, 0, True)]


def test_two_mains_and_a_branch_that_does_not_say_which(open_site):
    d = conf()
    d["devices"].append({"id": "M2", "line": "L", "topic": "m2", "role": "main", "points": E | P})
    next(x for x in d["devices"] if x["id"] == "AC").pop("parent")
    n = tree(open_site(d), "feeder")
    assert n["AC"]["check"] == "待確認" and n["LT"]["check"] == "" and n["CH"]["check"] == ""


# ---------------------------------------------------------------- 缺資料、比上層多、只有度數
def test_a_missing_meter_is_not_guessed(open_site):
    c = open_site(gone=("L2", "PS"))
    n = tree(c, "place")
    assert n["loc.2F"]["kwh"] is None and n["loc.2F"]["have"] == 0
    assert n["total"]["rest_kwh"] is None                          # 有一層算不出來，就不說還有多少沒分到
    assert n["loc.1F/廚房"]["kwh"] == near(20)                      # 上層有資料，下層缺了也不影響整間
    assert n["PW"]["kwh"] is None                                   # 但是扣不掉，單獨這顆就算不出來
    f = tree(c, "feeder")
    assert f["LT"]["rest_kwh"] is None and f["LP1"]["have"] == 1 and f["LP1"]["need"] == 2
    share = get(c, "/api/share", period="yesterday")
    assert share["missing"] == 4                                    # L2、PS，和扣不掉的 LT、PW
    assert get(c, "/api/usage", key="cat.動力", bucket="day", n=5)["series"][0]["points"] == []


def test_children_reading_more_than_the_parent_show_as_negative(open_site):
    c = open_site(rate={"PS": 23})
    assert tree(c, "feeder")["PW"]["rest_kwh"] == near(-3)
    n = tree(c, "place")
    assert n["PW"]["kwh"] == near(-3) and n["loc.1F/廚房"]["kwh"] == near(20)       # 不藏起來，合計仍等於上層


def test_main_meter_with_only_kwh(open_site):
    c = open_site(conf(no_power=("M", "AC")))
    s = get(c, "/api/series", key=["total:power_kw", "cat.空調:power_kw"], **{"from": TODAY - DAY, "to": TODAY})["series"]
    assert {round(p[1], 6) for p in s[0]["points"]} == {30 + 20 + 25 + 5 + 8}          # 沒有功率的那一層，用下層補
    assert {round(p[1], 6) for p in s[1]["points"]} == {25 + 5 + 8}
    assert tree(c, "place")["total"]["kwh"] == near(100)


def test_without_a_main_meter_nested_branches_count_once(open_site):
    m = {k: v for k, v in METERS.items() if k != "M"} | {k: (*METERS[k][:4], "", "") for k in ("AC", "LT", "PW")}
    m["L3"] = (5, "branch", "照明", "3F/辦公室", "LT", "")
    n = tree(open_site(conf(m)), "place")
    assert n["total"]["kwh"] == near(90) and n["total"]["rest_kwh"] == near(5)


def test_reverse_energy_skips_meters_without_it(open_site):
    d = conf()
    for x in d["devices"]:
        if x["id"] in ("LT", "L1", "PW"):                                # 只有這三顆量得到反向，其他的不能讓整個合計算不出來
            x["points"] = x["points"] | {"energy_rev_kwh": {"path": "r"}}
    c = open_site(d)
    use = lambda k: get(c, "/api/usage", key=k, bucket="day", reverse=True, **{"from": TODAY - DAY, "to": TODAY})["series"][0]["points"]
    assert use("cat.照明")[0][1] == pytest.approx(72, rel=.02) and use("cat.動力")[0][1] == pytest.approx(48, rel=.02)       # 插座那顆沒有反向，不必扣


# ---------------------------------------------------------------- 上層待確認、不同能源
def test_a_meter_with_unknown_parent_is_readable_but_never_summed(open_site):
    c = open_site()
    assert get(c, "/api/usage", key="XX", bucket="day", **{"from": TODAY - DAY, "to": TODAY})["series"][0]["points"][0][1] == near(7)
    f = Flow(c.site)
    assert [x.id for x in f.loose] == ["XX"]
    assert all("XX" not in (i, *minus) for k in f.sets for i, minus in f.pieces(k))


def test_water_is_a_separate_tree():
    water = lambda i, up="": {"id": i, "line": "L", "topic": i, "points": {"water_m3": {"path": "w"}}, **({"parent": up} if up else {})}
    s = config.parse(conf(extra=[water("W1"), water("W2", "W1")]))
    assert all(x.id not in ("W1", "W2") for x in Flow(s).counted)
    with pytest.raises(ConfigError, match="不是同一種能源"):
        config.parse(conf(extra=[water("W1", "LT")]))
    with pytest.raises(ConfigError, match="沒有功率或電能"):
        config.parse(conf(METERS | {"L3": (5, "sub", "照明", "3F", "W1", "")}, extra=[water("W1")]))


# ---------------------------------------------------------------- 設定檔
@pytest.mark.parametrize("nodes, word", [
    ([{"id": "LP1", "parent": "LP2"}, {"id": "LP2", "parent": "LP1"}], "繞了一圈"),
    ([{"id": "LP1", "parent": "NO"}, {"id": "LP2"}], "找不到上層迴路或配電盤「NO」"),
    ([{"id": "LP1"}], "找不到上層迴路或配電盤「LP2」"),
    ([*NODES, {"id": "LT"}], "LT"),
    ([*NODES, {"id": "loc.x"}], "不能"),
    ([*NODES, {"id": "a:b"}], "不能有冒號"),
    ([{"id": "LP1"}, {"id": "LP2", "check": "大概"}], "已確認、推定、待確認"),
])
def test_config_errors(nodes, word):
    with pytest.raises(ConfigError, match=re.escape(word)):
        config.parse(conf(nodes=nodes))


def test_a_board_without_a_parent_hangs_under_the_only_main_meter(open_site):
    m = METERS | {"PW": (*METERS["PW"][:4], "MB", "")}
    n = tree(open_site(conf(m, [*NODES, {"id": "MB", "name": "動力盤"}])), "feeder")
    assert n["MB"]["parent"] == "M" and n["MB"]["kwh"] == near(20) and n["M"]["rest_kwh"] == near(10)


def test_old_dashboard_codes_still_answer(open_site):
    """改版前存的合計代號，包含總盤裝設的地方，都不能變成「不存在」。"""
    c = open_site()
    for k in ("total", "cat.照明", "loc.B2F", "loc.B2F/變電室", "loc.B2F/變電室/空調", "loc.1F/廚房/動力"):
        get(c, "/api/heat", key=k), get(c, "/api/forecast", key=k), get(c, "/api/period", key=k)
        get(c, "/api/compare", key=k, b0=TODAY - 30 * DAY, b1=TODAY - 16 * DAY, a0=TODAY - 15 * DAY, a1=TODAY - DAY)
        get(c, "/api/usage", key=k, bucket="day", n=3)
        get(c, "/api/series", key=f"{k}:power_kw", **{"from": TODAY - DAY, "to": TODAY})
    assert c.get("/api/usage", params={"key": "loc.9F"}).status_code == 400


def test_site_menu(open_site):
    s = get(open_site(), "/api/site")
    assert s["boards"] == {"LP1": "照明盤一", "LP2": "照明盤二"} and "loc.1F/大廳" in s["places"] and "eq.冰水系統" in s["equips"]
    assert not any("照明" in p or "變電室" in p for p in s["places"])                 # 選單不列分類那一層，也不列沒有用電的地方
    assert s["sums"]["LP1"] == [["L1", []], ["L2", []]] and s["sums"]["cat.動力"] == [["PW", ["PS"]]]


def test_adding():
    assert add_up([("a", ("b",)), ("c", ())], {"a": 5, "b": 2, "c": 1}) == (4, 2)
    assert add_up([("a", ("b",)), ("c", ())], {"a": 5, "c": 1}) == (1, 1) and add_up([("a", ("b",))], {"a": 5}) == (None, 0) and add_up([], {}) == (None, 0)


def test_big_site_is_quick():
    """200 個迴路、五層深：關係只算一次，合計不必每次重走。"""
    m = {"M": METERS["M"]}
    for i in range(200):
        m[f"c{i}"] = (1, "sub" if i > 4 else "branch", f"類{i % 7}", f"{i % 9}F/{i % 23}室", "M" if i < 5 else f"c{(i - 5) // 3}", f"系統{i % 5}/設備{i % 40}")
    s = config.parse(conf(m, []))
    a = time.perf_counter()
    f = Flow(s)
    for k in f.sets:
        f.pieces(k)
    assert time.perf_counter() - a < 1
