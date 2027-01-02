"""儀表板的整頁位置（任務單 25-5）：位置和分類的合計、介面、存檔、改名，和每種小部件跟不跟著換。"""
import json
import random
import time

import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.queries import Queries
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store
from meter_ems.tree import Flow, add_up, cross
from tests.test_names import App, boot  # noqa: F401
from tests.test_places_ui import js, line
from tests.test_widgets_layout import WEB, _run_node

DAY, GONE = 86400, "找不到這個位置，請重新選"
EP = {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}


def meter(i, kw, spot, cat, parent="", pts=EP, **k):
    return {"id": i, "line": "L", "name": i, "topic": i, "category": cat, "path": spot, "points": pts, "role": "branch", "note": str(kw), **({"parent": parent} if parent else {}), **k}


# 括號裡是電表讀到的功率。A1 底下有 A2F 和 B1，跨兩棟；K 只有度數；A2F 扣掉下層後剩 4
METERS = [{**meter("M", 100, "A 棟/B1F", ""), "role": "main"},
          meter("A1", 50, "A 棟/1F", "照明", "M"), meter("A2F", 20, "A 棟/2F", "照明", "A1"), meter("AC", 16, "A 棟/2F", "空調", "A2F", equip="冰水系統/1 號"),
          meter("B1", 10, "B 棟/1F", "空調", "A1"), meter("K", 8, "A 棟/3F", "插座", "M", {"energy_kwh": {"path": "e"}}), meter("B2", 30, "B 棟/2F", "照明", "M")]


class Plant:
    """每顆電表的功率固定，度數照功率累積，答案用手就能算。"""

    def __init__(self, folder, meters=METERS, site=None):
        self.off = min((12 - time.gmtime().tm_hour) % 24, 14)   # 案場現在是凌晨 3 點到中午，剛過午夜或月初跑測試也有今天和本月的資料
        self.site = config.parse({"site": {"name": "測試廠", "contract_kw": 200, "utc_offset_h": self.off, **(site or {})}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}], "devices": meters})
        self.st = Store(folder / "ems.db")
        self.st.register(self.site.point_ids())
        t1, kw = int(time.time()), {m["id"]: float(m["note"]) for m in meters}
        t0 = t1 - 3 * DAY
        self.st.insert([(self.st.ids[p], t, kw[c] if q == "power_kw" else 1000 + kw[c] * (t - t0) / 3600) for p in self.site.point_ids() for c, q in [p.rsplit(":", 1)] for t in range(t0, t1, 300)])
        self.st.latest.update({f"{i}:power_kw": (t1, v) for i, v in kw.items() if f"{i}:power_kw" in self.st.ids})
        self.st.maintain(time.time())
        self.c = TestClient(create_app(self.site, self.st, Collector(self.site, self.st)), headers={"X-EMS": "1"})

    def get(self, url, code=200, **k):
        r = self.c.get("/api/" + url, params=k)
        assert r.status_code == code, r.text
        return r.json() if code == 200 else r.json()["detail"]


@pytest.fixture
def plant(tmp_path):
    made = []

    def make(**k):
        made.append(Plant(tmp_path, **k))
        return made[-1]
    yield make
    for p in made:
        p.st.db.close()


PLACES = ["loc.A 棟", "loc.A 棟/2F", "loc.B 棟", "loc.B 棟/1F", "loc.A 棟/3F", "eq.冰水系統", "eq.冰水系統/1 號"]


# ---------------------------------------------------------------- 計算
def test_categories_ranking_usage_and_the_tree_all_agree(plant):
    p = plant()
    views = {v: {n["key"]: n["kwh"] for n in p.get("tree", view=v, period="yesterday")["nodes"]} for v in ("place", "equip")}
    for at in PLACES:
        share = p.get("share", period="yesterday", place=at)
        want = views["equip" if at.startswith("eq.") else "place"][at]
        rank = sum(x["kwh"] for x in share["rows"])
        cats = p.get("site")["categories"]
        use = {s["key"]: sum(v for _, v in s["points"]) for s in p.get("usage", key=["total", *("cat." + c for c in cats)], bucket="hour", period="yesterday", place=at)["series"]}
        assert rank == pytest.approx(want) and use["total"] == pytest.approx(want), at
        assert sum(v for k, v in use.items() if k != "total") == pytest.approx(want), at
        for c in cats:
            assert use["cat." + c] == pytest.approx(sum(x["kwh"] for x in share["rows"] if x["category"] == c)), (at, c)
        assert share["total_kwh"] is None and share["missing"] == 0
    # 手算：A 棟 2F 是 16 的空調加 4 的照明；A1 的餘額 20 分散在兩棟，不算在任何一棟
    got = {x["id"]: x["kwh"] / 24 for x in p.get("share", period="yesterday", place="loc.A 棟/2F")["rows"]}
    assert got == {"AC": pytest.approx(16), "A2F": pytest.approx(4)}
    assert sum(x["kwh"] for x in p.get("share", period="yesterday", place="loc.A 棟")["rows"]) / 24 == pytest.approx(28)


def test_every_calculation_takes_a_category_at_a_place(plant):
    p = plant()
    k, now = cross("cat.照明", "loc.A 棟"), int(time.time())
    s = p.get("series", key=f"{k}:power_kw", **{"from": now - DAY, "to": now, "bucket": 3600})["series"][0]
    assert s["name"] == "A 棟 照明合計" and s["points"][5][1] == pytest.approx(4)
    day0 = (now + p.off * 3600) // DAY * DAY - p.off * 3600
    assert p.get("heat", key=k, days=2)["days"][0]["kw"][3] == pytest.approx(4)
    d = p.get("duration", key=k, **{"from": day0 - DAY, "to": day0})
    assert d["max_kw"] == pytest.approx(4) and d["contract"] is None and d["name"] == "A 棟 照明合計"
    assert p.get("duration", key="total", **{"from": day0 - DAY, "to": day0})["contract"]
    assert p.get("period", key=k, period="today")["now_kwh"] is not None
    assert "ready" in p.get("forecast", key=k)
    assert p.get("compare", key=k, b0=day0 - 2 * DAY, b1=day0 - DAY, a0=day0 - DAY, a1=day0)
    for bad in ("cat.照明@loc.沒有", "cat.沒有@loc.A 棟", "cat.照明@B1", "cat.照明@cat.空調"):
        assert p.get("usage", 400, key=bad) and p.get("heat", 400, key=bad)


def test_overview_at_a_place_keeps_the_rest_for_the_whole_site(plant):
    p = plant()
    whole, a = p.get("overview"), p.get("overview", place="loc.B 棟")
    for k in ("demand_kw", "demand_ratio", "contract_kw", "devices_total", "devices_ok", "carbon_factor"):
        assert a[k] == whole[k], k
    assert a["power_kw"] == pytest.approx(40) and (a["power_have"], a["power_need"]) == (2, 2)
    assert a["month_kwh"] < whole["month_kwh"] and a["co2_t"] == pytest.approx(a["month_kwh"] * whole["carbon_factor"] / 1000)
    assert a["today_kwh"] == pytest.approx(p.get("period", key="loc.B 棟", period="today")["now_kwh"], rel=.02)
    assert sorted(a["used"]) == sorted(["cat.照明", "cat.空調"])
    assert a["sums"]["cat.空調@loc.B 棟"] == [["B1", []]] and a["sums"]["cat.插座@loc.B 棟"] == []
    only = p.get("overview", place="loc.A 棟/3F")                        # 這一層只有度數，沒有功率
    assert only["power_kw"] is None and only["month_kwh"] > 0 and only["used"] == ["cat.插座"]
    assert "used" not in p.get("overview") and p.get("overview")["power_kw"] == whole["power_kw"]       # 看過位置，全館的不受影響


def test_yesterday_is_only_compared_when_both_days_are_whole(plant, monkeypatch):
    p = plant()
    assert p.get("overview", place="loc.B 棟")["yesterday_kwh"] is not None
    real = Queries.sum_kwh
    monkeypatch.setattr(Queries, "sum_kwh", lambda self, key, t0, t1: (real(self, key, t0, t1)[0], False))
    got = p.get("overview", place="loc.A 棟")
    assert got["yesterday_kwh"] is None and got["today_kwh"] is not None


def test_missing_meters_stay_missing(tmp_path):
    p = Plant(tmp_path, [meter("X", 5, "A 棟", "照明")])
    try:
        for t in ("sample", "agg15", "trend"):
            p.st.db.execute(f"delete from {t}")
        p.st.latest.clear()
        p.st.db.commit()
        a = p.get("overview", place="loc.A 棟")
        assert a["power_kw"] is a["today_kwh"] is a["month_kwh"] is a["co2_t"] is None
        assert p.get("share", place="loc.A 棟")["missing"] == 1
    finally:
        p.st.db.close()


def test_random_trees_add_up():
    """每顆電表自己用掉的量是亂數，讀值是自己加全部下層。任何位置的每個分類，都要等於那裡的電表自己用掉的量。"""
    rnd, checked = random.Random(255), 0
    for _ in range(300):
        n, own, ms = rnd.randint(1, 14), {}, [{**meter("M", 0, "總盤", ""), "role": "main"}]
        for i in range(n):
            spot = "/".join(rnd.sample(["A", "B", "C"], 1) + rnd.sample(["1F", "2F"], rnd.randint(0, 1)) + rnd.sample(["東", "西"], rnd.randint(0, 1)))
            up = rnd.choice(["M", *(m["id"] for m in ms[1:])])
            ms.append(meter(f"m{i}", 0, spot, rnd.choice(["照明", "空調", "A@loc.B"]), up, EP if rnd.random() < .7 else {"energy_kwh": {"path": "e"}}, **({"equip": rnd.choice(["甲", "甲/1", "乙"])} if rnd.random() < .5 else {})))
            own[f"m{i}"] = rnd.randint(1, 50)
        f = Flow(config.parse({"site": {"name": "x"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}], "devices": ms}))
        kids = {m["id"]: [x["id"] for x in ms if x.get("parent") == m["id"]] for m in ms}
        read = {}

        def total(i):
            read[i] = own.get(i, 0) + sum(total(k) for k in kids[i])
            return read[i]
        total("M")
        cats = {m["id"]: m["category"] for m in ms}
        for at in [*f.spots, *f.equips]:
            of, xs = ("eq." if at.startswith("eq.") else "loc."), at.split(".", 1)[1].split("/")
            for cat in f.categories:
                want = sum(v for i, v in own.items() if cats[i] == cat and f.where[of][i][:len(xs)] == xs)
                assert (add_up(f.pieces(cross("cat." + cat, at), "energy_kwh"), read)[0] or 0) == want
            for q in ("energy_kwh", "power_kw"):
                each = [add_up(f.pieces(cross("cat." + c, at), q), read)[0] or 0 for c in f.categories]
                assert sum(each) == (add_up(f.pieces(at, q), read)[0] or 0)
            checked += 1
    assert checked > 1000


# ---------------------------------------------------------------- 介面
@pytest.mark.parametrize("url", ["share", "overview", "usage"])
def test_bad_places_and_energies_are_refused(plant, url):
    p, k = plant(), {"key": "total"} if url == "usage" else {}
    for bad in ("loc.沒有", "cat.照明", "A 棟", "total", "loc.A 棟/2F/照明", "B1"):
        assert p.get(url, 400, place=bad, **k) == GONE
    assert "只有電" in p.get(url, 400, energy="water", **k)
    assert p.get(url, place="loc.A 棟", energy="electric", **k) and p.get(url, place="", **k)


def test_two_places_never_share_a_cached_answer(plant):
    p = plant()
    for _ in range(2):
        seen = {}
        for at in ("", *PLACES):
            seen[at] = (json.dumps([x["id"] for x in p.get("share", period="yesterday", place=at)["rows"]]),
                        sum(v for _, v in p.get("usage", key="total", bucket="day", period="yesterday", place=at)["series"][0]["points"]), p.get("overview", place=at)["month_kwh"])
        want = {"": 88, "loc.A 棟": 28, "loc.A 棟/2F": 20, "loc.B 棟": 40, "loc.B 棟/1F": 10, "loc.A 棟/3F": 8, "eq.冰水系統": 16, "eq.冰水系統/1 號": 16}
        whole = 100 * 24                                  # 沒選位置時看總表
        assert {k: round(v[1] / 24) for k, v in seen.items()} == want | {"": whole / 24}
        assert len({v[2] for k, v in seen.items() if not k.startswith("eq.")}) == 6


def test_without_a_place_nothing_changes(plant):
    p = plant()
    for url, k in (("share", {"period": "yesterday"}), ("usage", {"key": ["total", "cat.照明"], "period": "yesterday"})):
        assert p.get(url, **k) == p.get(url, place="", energy="electric", **k)
    assert p.get("share", period="yesterday")["total_kwh"] == pytest.approx(2400)


# ---------------------------------------------------------------- 存檔
def board(**k):
    return {"id": "b1", "name": "樓層", "widgets": [{"id": "w1", "type": "kpi", "x": 0, "y": 0, "w": 6, "h": 4, "opts": {}}]} | k


def save(c, code=200, **k):
    r = c.post("/api/dashboards/save", json=board(**k))
    assert r.status_code == code, r.text
    return r.json() if code == 200 else r.json()["detail"]


def test_saving_a_place(plant, tmp_path):
    p = plant()
    assert save(p.c)["place"] == ""                                     # 舊的儀表板沒有這一欄
    assert save(p.c, rev=1, place="loc.A 棟/2F")["place"] == "loc.A 棟/2F"
    assert save(p.c, 400, rev=2, place="loc.沒有") == GONE and save(p.c, 400, rev=2, place="total") == GONE
    f = tmp_path / "dashboards.json"
    d = json.loads(f.read_text(encoding="utf-8"))
    bs = d["boards"] if isinstance(d, dict) else d
    next(b for b in bs if b["id"] == "b1")["place"] = "loc.拆掉的"          # 位置後來在設定精靈被拿掉
    f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    assert save(p.c, rev=2, name="改名字", place="loc.拆掉的")["name"] == "改名字"
    assert save(p.c, id="b2", place="loc.拆掉的")["place"] == "loc.拆掉的"      # 複製也可以
    assert save(p.c, 400, rev=3, place="loc.另一個沒有的") == GONE
    assert save(p.c, 409, rev=1, place="loc.A 棟")                          # 別人先存過


def test_renaming_a_space_moves_the_place(boot):  # noqa: F811
    a = boot(login=True)
    a.fill()
    save(a.c, place="loc.A 棟/3F")
    save(a.c, id="b2", place="loc.A 棟/1F")
    save(a.c, id="b3", place="eq.冰水系統/1 號主機")
    a.name("loc.A 棟/3F", name="辦公區")
    a.name("eq.冰水系統", name="冰機房")
    got = {b["id"]: (b.get("place", ""), b["rev"]) for b in a.get("/api/dashboards")["boards"]}
    assert got["b1"] == ("loc.A 棟/辦公區", 2) and got["b2"] == ("loc.A 棟/1F", 1) and got["b3"] == ("eq.冰機房/1 號主機", 2) and got["main"][0] == ""
    assert save(a.c, 409, rev=1, place="loc.A 棟/3F")                       # 改名時正在編輯的人，不會存回舊代號
    for at in ("loc.A 棟/辦公區", "eq.冰機房/1 號主機"):
        assert a.get("/api/share", period="yesterday", place=at)["rows"]
    assert a.c.get("/api/share", params={"place": "loc.A 棟/3F"}).status_code == 400
    a.name("loc.A 棟/辦公區", name="1F", merge=True)                         # 併到同一層
    got = {b["id"]: b.get("place", "") for b in a.get("/api/dashboards")["boards"]}
    assert got["b1"] == got["b2"] == "loc.A 棟/1F"


# ---------------------------------------------------------------- 畫面
FRONT = "\n".join(["const document = {addEventListener() {}, documentElement: {dataset: {}}, querySelectorAll: () => []}, getComputedStyle = () => ({getPropertyValue: () => '#131c2e'}), addEventListener = () => {}, localStorage = {getItem: () => null, setItem() {}}, numbered = (x) => x || [], full = (v) => v * 100 + '%', PAGES = {}, ME = {}, DAY = 86400; globalThis.devicePixelRatio = 1;",
                   *(line("app.js", x) for x in ("const esc", "const nf ", "const kwh", "const isGroup", "const isSpot", "const groupName", "const qOf")),
                   (WEB / "app.js").read_text(encoding="utf-8").split("// 「cat.空調@loc.A 棟」")[1].split("// 合計的名字")[0].split("\n", 1)[1],
                   line("analysis.js", "const circuitOf"), line("names.js", "const ownName"),
                   "const nowS = () => Date.now() / 1000, local = (t) => new Date((t + 28800) * 1000), toDate = (t) => local(t).toISOString().slice(0, 10), hm = (t) => local(t).toISOString().slice(11, 16), md = (t) => local(t).toISOString().slice(5, 10);"])
SITE = """
const c = (id, spot, category, quantities = ['power_kw', 'energy_kwh']) => ({id, name: id, spot, equip: [], quantities, role: 'branch', category, labels: {}});
let SITE = {name: '測試廠', utc_offset_h: 8, categories: ['照明', '空調', '插座'], places: ['loc.A 棟', 'loc.A 棟/2F', 'loc.B 棟'], equips: ['eq.冰水系統'], boards: {},
  quantities: {power_kw: {name: '有效功率', unit: 'kW', digits: 1, group: '電力'}, energy_kwh: {name: '度數', unit: 'kWh', digits: 0, counter: true, group: '電力', use: '用電量'}, water_m3: {name: '水', unit: 'm³', digits: 0, counter: true, use: '用水量'}},
  sums: {total: [['a', []], ['b', []]], 'cat.照明': [['a', []]], 'loc.A 棟': [['a', []]], 'loc.B 棟': [['b', []]]}, circuits: [c('a', ['A 棟', '2F'], '照明'), c('b', ['B 棟'], '空調')]};
const asked = [], LIVE = {'a:power_kw': {v: 7, t: 1, stale: false}, 'b:power_kw': {v: 5, t: 1, stale: false}};
const answers = {live: LIVE, overview: {power_kw: 12, power_have: 2, power_need: 2, today_kwh: 1, month_kwh: 1, co2_t: 1, carbon_factor: .5, demand_kw: 9, demand_ratio: null, devices_ok: 1, devices_total: 1, contract_kw: 99}};
const api = async (p) => { asked.push(p); const k = p.split('?')[0]; return k !== 'overview' ? answers[k] || {} : {...answers.overview, ...(p.includes('place=') ? {power_kw: 7, used: ['cat.照明'], sums: {'cat.照明@loc.A 棟': [['a', []]], 'cat.空調@loc.A 棟': [], 'cat.插座@loc.A 棟': []}} : {})}; };
"""


def front(script):
    return _run_node(FRONT + js("theme.js", "zoom.js", "plot.js", "widgets.js") + SITE + "(async () => { const ctx = (more = {}) => ({w: 400, h: 300, colors: (l) => l.map((x) => x), eight: () => Array(8).fill('#000000'), page: null, win: null, ...more});" + script + "})();")


def test_every_widget_says_what_it_does_with_a_place():
    got = front("console.log(JSON.stringify(Object.fromEntries(Object.entries(Widgets.TYPES).map(([k, t]) => [k, t.place ?? null]))));")
    assert got == {**dict.fromkeys(["kpi", "usage", "pie", "rank", "flow", "lamps"], "data"),
                   **dict.fromkeys(["number", "gauge", "compare", "progress", "table", "trend", "mixed", "heat", "week", "scatter", "hist", "duration", "picture", "forecast", "saving"], "keys"),
                   **dict.fromkeys(["alerts", "demand", "offline", "issues", "cost", "contract", "chiller"], "all"), **dict.fromkeys(["phase", "remind", "note", "clock"], "none")}


def test_labels_and_which_ones_move():
    got = front("""
const W = Widgets, T = (type, opts = {}) => W.placeText({type, opts}), all = Object.keys(W.TYPES);
const none = all.map((t) => T(t)).join('');
W.setWhere(() => 'loc.A 棟/2F');
console.log(JSON.stringify({none, all: Object.fromEntries(all.map((t) => [t, T(t, t === 'number' || t === 'table' || t === 'picture' ? {points: [{key: 'total:power_kw'}]} : {})])), own: T('kpi', {own_place: true}), kpi: T('kpi', {items: ['demand', 'comm']}),
  one: T('gauge', {point: 'a:power_kw'}), other: T('duration', {key: 'loc.B 棟'}), water: T('usage', {quantity: 'water_m3', keys: ['a']}), pick: T('usage', {by: 'pick', keys: ['a']}), lamp: T('lamps', {circuits: ['a']}), old: T('heat', {key: 'cat.照明'}), ghost: T('gauge', {point: 'cat.沒有:power_kw'})}));""")
    assert got["none"] == ""
    whole, free = ["alerts", "demand", "offline", "issues", "cost", "contract", "chiller"], ["phase", "remind", "note", "clock"]
    for k, v in got["all"].items():
        assert v == ("全館" if k in whole else "" if k in free else "A 棟 2F"), k
    assert got["own"] == got["kpi"] == "全館"
    assert got["one"] == got["other"] == got["water"] == got["pick"] == got["lamp"] == got["ghost"] == "" and got["old"] == "A 棟 2F"


def test_keys_are_swapped_and_nothing_else():
    got = front("""
const W = Widgets, keep = {points: [{key: 'total:power_kw', name: '我的'}, {key: 'cat.照明:energy_kwh'}, {key: 'b:power_kw'}, {key: 'loc.B 棟:power_kw'}]}, before = JSON.stringify(keep), f = (s) => s === 'total' ? 'P' : s;
console.log(JSON.stringify({a: W.remap('trend', keep, f).points.map((p) => p.key), same: JSON.stringify(keep) === before, heat: W.remap('heat', {key: 'total'}, f), sc: W.remap('scatter', {x: 'total:power_kw', y: ''}, f), d: W.remap('duration', {key: ''}, f), two: groupName('cat.照明@loc.A 棟/2F'), plain: [groupName('total'), groupName('cat.照明'), groupName('loc.A 棟/2F')], bad: crossOf('cat.照明@loc.沒有')}));""")
    assert got["a"] == ["P:power_kw", "cat.照明:energy_kwh", "b:power_kw", "loc.B 棟:power_kw"] and got["same"]
    assert got["heat"] == {"point": "P:power_kw"} and got["sc"] == {"x": "P:power_kw", "y": ""} and got["d"]["key"] == "P"
    assert got["two"] == "A 棟 2F 照明" and got["plain"] == ["總用電", "照明", "A 棟 2F"] and got["bad"] is None


def test_what_a_widget_shows_at_a_place():
    got = front("""
const W = Widgets, out = {}; let at = 'loc.A 棟';
W.setWhere(() => at);
const g = (p) => W.get(p, 0), run = (type, opts, more) => W.collect({type, opts}, g, ctx(more)), text = (m) => m.blocks.map((b) => b.text || '').join('');
out.number = (await run('number', {points: [{key: 'total:power_kw'}, {key: 'cat.照明:power_kw'}, {key: 'cat.空調:power_kw'}, {key: 'b:power_kw'}]})).blocks[0].items.map((x) => [x.label, x.value, x.sub]);
out.kpi = (await run('kpi', {items: ['power', 'demand', 'comm']})).blocks[0].items.map((x) => [x.label, x.value]);
const ids = []; const gauge = await run('gauge', {point: 'total:power_kw'}, {colors: (l) => (ids.push(...l), l.map(() => '#123456'))});
out.gauge = {max: gauge.blocks[0].option.series[0].max, name: gauge.blocks[1].text, ids};
out.none = text(await run('gauge', {point: 'cat.空調:power_kw'})); out.saving = text(await run('saving', {key: 'cat.插座', b0: 'x', b1: 'x', a0: 'x', a1: 'x'})); out.rank = text(await run('rank', {cat: '空調', period: 'today'}));
out.lamps = (await run('lamps', {})).blocks[0].items.map((x) => x.name); answers.period = {now_kwh: null, from: 0}; out.progress = text(await run('progress', {target: 5, period: 'today', key: 'total'}));
out.own = (await run('kpi', {items: ['power', 'demand'], own_place: true})).blocks[0].items.map((x) => [x.label, x.value]);
answers.usage = {from: 0, to: 7200, open: 0, series: [{key: 'total', points: [[0, 1], [3600, 2]]}]}; asked.length = 0;
out.usage = (await run('usage', {by: 'total', bucket: 'hour'})).table.head; await run('usage', {by: 'category', bucket: 'hour'}); out.asked = asked.filter((x) => x.startsWith('usage')).map(decodeURIComponent);
answers.share = {rows: [{id: 'a', name: 'a', category: '照明', area: 'x', kwh: 3}], total_kwh: null, missing: 0, first: 0};
out.flow = (await run('flow', {period: 'today', to: 'area'})).table.rows[0]; out.share = decodeURIComponent(asked.filter((x) => x.startsWith('share')).at(-1));
at = 'loc.拆掉的'; asked.length = 0; out.gone = {};
for (const t of Object.keys(W.TYPES).filter((t) => ['data', 'keys'].includes(W.TYPES[t].place))) out.gone[t] = text(await run(t, {points: [{key: 'total:power_kw'}], x: 'total:power_kw', target: 1, image: 'x'}));
out.quiet = asked.length; at = 'loc.很長很長很長很長的大樓名稱/東側會議廳'; SITE.places.push(at); SITE.sums[at] = [['a', []]]; out.long = (await run('table', {points: [{key: 'total:power_kw'}]})).table.rows[0][0]; at = 'loc.拆掉的'; out.still = (await run('number', {points: [{key: 'b:power_kw'}]})).blocks[0].items[0].value;
console.log(JSON.stringify(out));""")
    assert got["number"] == [["A 棟", "7.0", ""], ["A 棟 照明", "7.0", ""], ["A 棟 空調", "—", "這個位置沒有資料"], ["b", "5.0", ""]]
    assert got["kpi"] == [["目前總功率", "7.0"], ["今日最高需量（全館）", "9"], ["通訊正常（全館）", "1 / 1"]]
    assert got["gauge"]["max"] == 10 and got["gauge"]["name"] == "A 棟 有效功率" and got["gauge"]["ids"] == ["total"]       # 不拿全館的契約容量當刻度；顏色和全館時一樣
    assert got["long"] == "東側會議廳"                                       # 太長的只寫最後一層，全名在標題旁
    assert got["none"] == got["saving"] == got["rank"] == "這個位置沒有資料" and got["lamps"] == ["a"]
    assert got["progress"] == "這段期間沒有資料"                            # 不當成 0%
    assert got["own"] == [["目前總功率", "12.0"], ["今日最高需量", "9"]]
    assert got["usage"] == ["時間", "A 棟（kWh）"]
    assert all("place=loc.A 棟" in x for x in got["asked"]) and "key=cat.照明" in got["asked"][1] and "空調" not in got["asked"][1]
    assert got["flow"][0] == "A 棟" and "place=loc.A 棟" in got["share"]
    assert set(got["gone"].values()) == {GONE} and len(got["gone"]) == 21 and got["quiet"] == 0 and got["still"] == "5.0"


def test_lines_drop_what_is_not_here_and_keep_colours():
    got = front("""
const W = Widgets, now = nowS(), seen = []; W.setWhere(() => 'loc.A 棟');
const g = async (p) => { seen.push(decodeURIComponent(p)); return {bucket: 900, why: null, events: [], series: [...new URLSearchParams(p.split('?')[1]).getAll('key')].map((key) => ({key, name: key, points: [[now - 7200, 1, 1, 1], [now - 6300, 2, 2, 2]], complete: 1}))}; };
const pts = [{key: 'total:power_kw'}, {key: 'cat.空調:power_kw'}, {key: 'b:power_kw'}, {key: 'loc.A 棟:power_kw'}], ids = [];
const t = await W.collect({type: 'trend', opts: {points: pts}}, g, ctx({colors: (l) => (ids.push(...l), l.map(() => '#123456'))}));
const mix = (p) => W.collect({type: 'mixed', opts: {points: p}}, g, ctx({eight: () => [...'01234567'].map((x) => '#' + x.repeat(6))})).then((m) => m.blocks[0].option.series.map((s) => s.color));
const three = [{key: 'cat.照明:power_kw'}, {key: 'b:power_kw'}, {key: 'total:power_kw'}], at = await mix(three);
W.setWhere(() => ''); const before = await mix(three);
W.setWhere(() => 'loc.A 棟'); const only = await W.collect({type: 'trend', opts: {points: [{key: 'cat.空調:power_kw'}]}}, g, ctx());
console.log(JSON.stringify({head: t.table.head, ids, last: t.blocks.at(-1).text, ask: seen[0], at, before, only: only.blocks.map((b) => b.text)}));""")
    assert got["head"] == ["時間", "A 棟（kW）", "b（kW）"] and got["ids"] == ["total", "b"] and got["last"] == "空調：這個位置沒有資料"
    assert got["ask"].count("key=loc.A 棟:power_kw") == 1 and "total" not in got["ask"]
    assert got["at"] == got["before"] and got["only"] == ["這個位置沒有資料"]
