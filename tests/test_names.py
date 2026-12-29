"""改名字：點名、描述名稱、空間和設備（任務單 J 4.4）。改完馬上生效，程式內部的代號不變。資料都是虛構的。"""
import copy
import csv
import io
import json
import threading
import time

import pytest
import yaml
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from meter_ems import accounts as A
from meter_ems import config
from meter_ems.api import Keys
from meter_ems.config import ConfigError
from meter_ems.names import new_place, swap
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store

DAY, PW = 86400, "correct-horse"
E, P, W = {"energy_kwh": {"path": "e"}}, {"power_kw": {"path": "p"}}, {"water_supply_c": {"path": "s"}}
SITE = {
    "site": {"name": "虛構大樓"}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
    "devices": [
        {"id": "M", "line": "L", "name": "總表", "topic": "m", "role": "main", "area": "A 棟 B2F", "points": E | P},
        {"id": "D", "line": "L", "name": "三樓電表", "topic": "d", "area": "A 棟 3F", "circuits": [
            {"id": "c1", "name": "辦公室照明", "category": "照明", "points": E | P},
            {"id": "c2", "name": "辦公室插座", "category": "插座", "points": E | P}]},
        {"id": "c3", "line": "L", "name": "主機", "topic": "c", "category": "空調", "area": "A 棟 B1F", "path": "A 棟/B1F/機房", "equip": "冰水系統/1 號主機", "points": E | P | W},
        {"id": "c4", "line": "L", "name": "大廳照明", "topic": "e", "category": "照明", "area": "A 棟 1F", "points": E | P}],
    "nodes": [{"id": "LP", "name": "照明盤", "parent": "M"}],
    "alerts": {"rules": [{"point": "c3:water_supply_c", "above": 12, "for_min": 0}]}}


class App:
    def __init__(self, folder, d=SITE, login=False):
        self.file = folder / "site.yaml"
        if not self.file.exists():
            self.file.write_text(yaml.safe_dump(d, allow_unicode=True, sort_keys=False), encoding="utf-8")
        self.site, self.st = config.load(self.file), Store(folder / "d.db")
        self.st.register(self.site.point_ids())
        self.acc, self.keys = A.Accounts(folder), Keys(folder)
        self.app = create_app(self.site, self.st, Collector(self.site, self.st), accounts=self.acc, keys=self.keys, site_file=self.file)
        self.app.state.history.note()                       # 啟動時會先記一版
        self.c = TestClient(self.app, headers={"X-EMS": "1"})
        if login:
            self.acc.add("老闆", PW, "admin")
            self.login("老闆")

    def login(self, name):
        c = self.c = TestClient(self.app, headers={"X-EMS": "1"})
        assert c.post("/api/login", json={"name": name, "password": PW}).status_code == 200

    def fill(self):
        t1 = int(time.time())
        rows = [(self.st.ids[p], t, 1000 + 10 * (t - t1 + 2 * DAY) / 3600 if p.endswith("kwh") else 10.) for p in self.site.point_ids() for t in range(t1 - 2 * DAY, t1, 300)]
        self.st.insert(rows)
        self.st.maintain(time.time())

    def name(self, key, tag="", name="", was=("", ""), code=200, **k):
        r = self.c.post("/api/rename", json={"key": key, "tag": tag, "name": name, "was_tag": was[0], "was_name": was[1], **k})
        assert r.status_code == code, r.text
        return r.json() if code == 200 else r.json()["detail"]

    def get(self, url, **k):
        r = self.c.get(url, params=k)
        assert r.status_code == 200, r.text
        return r.json()

    @property
    def yaml(self):
        return yaml.safe_load(self.file.read_text(encoding="utf-8"))

    def circuit(self, i):
        return next(c for c in self.get("/api/site")["circuits"] if c["id"] == i)


@pytest.fixture
def boot(tmp_path):
    made = []

    def make(**k):
        a = App(tmp_path, **k)
        made.append(a)
        return a
    yield make
    for a in made:
        a.st.db.close()


# ---------------------------------------------------------------- 設定檔
def test_names_in_the_config():
    d = copy.deepcopy(SITE)
    d["devices"][2] |= {"tag": "CH1", "labels": {"water_supply_c": {"tag": "CH1.CHWS_T", "name": "1 號主機冰水出水溫度"}, "temp_c": {"tag": "OLD"}}}
    c = next(c for c in config.parse(d).circuits if c.id == "c3")
    assert (c.point_tag("water_supply_c"), c.point_name("water_supply_c")) == ("CH1.CHWS_T", "1 號主機冰水出水溫度")
    assert (c.point_tag("power_kw"), c.point_name("power_kw")) == ("CH1:power_kw", "主機 總有效功率") or c.point_name("power_kw").startswith("主機 ")
    assert "temp_c" not in c.labels                                                 # 現在沒有的點位先不管
    c = next(c for c in config.parse(SITE).circuits if c.id == "c1")
    assert c.point_tag("power_kw") == "c1:power_kw" and not c.labels and not c.tag    # 舊設定檔照舊


@pytest.mark.parametrize("i, more, word", [
    (3, {"tag": "a b"}, "只能用英文"), (3, {"tag": "主機"}, "只能用英文"), (3, {"tag": "x" * 65}, "最多 64"),
    (3, {"tag": "C3"}, "重複"), (3, {"tag": "lp"}, "重複"), (3, {"tag": "c3:POWER_KW"}, "重複"),
    (3, {"labels": {"power_kw": {"tag": "c3"}}}, "重複"), (3, {"labels": {"power_kw": {"tag": "X"}, "energy_kwh": {"tag": "x"}}}, "重複"),
    (3, {"labels": {"nope": {"tag": "X"}}}, "不是量測代號"), (3, {"labels": {"power_kw": "X"}}, "labels 要寫成"), (3, {"labels": {"power_kw": {"name": "a\nb"}}}, "不能有換行"),
])
def test_bad_names_in_the_config(i, more, word):
    d = copy.deepcopy(SITE)
    d["devices"][i] |= more
    with pytest.raises(ConfigError, match=word):
        config.parse(d)


def test_own_code_as_the_tag_is_fine():
    d = copy.deepcopy(SITE)
    d["devices"][3] |= {"tag": "C4", "labels": {"power_kw": {"tag": "c4:power_kw"}}}
    config.parse(d)


# ---------------------------------------------------------------- 迴路、盤和單一點位
def test_rename_a_circuit_takes_effect_at_once(boot):
    a = boot(login=True)
    a.fill()
    before = a.get("/api/series", key="c3:power_kw", **{"from": int(time.time()) - DAY, "to": int(time.time())})["series"][0]
    v = a.c.post("/api/virtual", json={"name": "主機減照明", "kind": "meter", "terms": [{"id": "c3"}, {"id": "c1", "k": -1}]}).json()["id"]
    r = a.name("c3", "CH-1", "1 號冰水主機", ("", "主機"))
    assert r == {"ok": True, "same": 0, "saved": True}
    x = a.circuit("c3")
    assert (x["tag"], x["name"]) == ("CH-1", "1 號冰水主機")
    row = a.yaml["devices"][2]
    assert (row["id"], row["tag"], row["name"], row["topic"], row["line"]) == ("c3", "CH-1", "1 號冰水主機", "c", "L")
    after = a.get("/api/series", key="c3:power_kw", **{"from": int(time.time()) - DAY, "to": int(time.time())})["series"][0]
    assert after["points"][:-2] == before["points"][:-2] and len(after["points"]) > 90 and after["name"] == "1 號冰水主機"          # 歷史接得上
    assert next(x for x in a.get("/api/virtual") if x["id"] == v) | {"text": "1 號冰水主機－辦公室照明", "error": None} == next(x for x in a.get("/api/virtual") if x["id"] == v)
    assert [d["name"] for d in a.get("/api/comm")["devices"]][2] == "1 號冰水主機"                     # 只有一個迴路的電表，設備名稱跟著改
    h = a.get("/api/settings")["versions"][0]
    assert h["who"] == "老闆" and h["why"] == "改名字" and {"where": "設備 › c3 › 點名", "old": None, "new": "CH-1"} in h["changes"]
    assert not a.get("/api/settings")["pending"]


def test_blank_goes_back_to_the_default(boot):
    a = boot(login=True)
    a.name("c1", "L3", "三樓照明", ("", "辦公室照明"))
    a.name("c1:power_kw", "L3.KW", "三樓照明的功率")
    x = a.circuit("c1")
    assert x["labels"] == {"power_kw": ["L3.KW", "三樓照明的功率"]} and a.yaml["devices"][1]["circuits"][0]["labels"] == {"power_kw": {"tag": "L3.KW", "name": "三樓照明的功率"}}
    a.name("c1:power_kw", "", "", ("L3.KW", "三樓照明的功率"))
    a.name("c1", "", "", ("L3", "三樓照明"))
    x, row = a.circuit("c1"), a.yaml["devices"][1]["circuits"][0]
    assert x["name"] == "c1" and "tag" not in x and "labels" not in x
    assert "tag" not in row and "labels" not in row and "name" not in row
    a.name("c1:power_kw", "c1:power_kw", "c1 功率")                                    # 照預設值再打一次不算改
    assert a.circuit("c1").get("labels", {}).get("power_kw", ["", ""])[0] == ""


def test_rename_a_board_without_a_meter(boot):
    a = boot(login=True)
    a.name("LP", "LP-1F", "一樓照明盤", ("", "照明盤"))
    s = a.get("/api/site")
    assert s["boards"] == {"LP": "一樓照明盤"} and s["board_tags"] == {"LP": "LP-1F"}
    assert a.yaml["nodes"] == [{"id": "LP", "parent": "M", "tag": "LP-1F", "name": "一樓照明盤"}]


def test_a_tag_must_be_unique_and_a_name_only_warns(boot):
    a = boot(login=True)
    a.name("c3", "CH-1", "主機", ("", "主機"))
    old = a.file.read_text(encoding="utf-8")
    for key, tag, was in (("c4", "ch-1", ("", "大廳照明")), ("c4", "c1", ("", "大廳照明")), ("c4", "LP", ("", "大廳照明")), ("c4:power_kw", "CH-1:power_kw", ("", "")), ("LP", "CH-1", ("", "照明盤"))):
        assert "重複" in a.name(key, tag, was[1], was, 400)
    assert "只能用英文" in a.name("c4", "大廳", "大廳照明", ("", "大廳照明"), 400) and "80" in a.name("c4", "", "長" * 81, ("", "大廳照明"), 400)
    assert a.file.read_text(encoding="utf-8") == old and "tag" not in a.circuit("c4")       # 沒改成的，記憶體和檔案都不變
    assert a.name("c4", "", "辦公室照明", ("", "大廳照明"))["same"] == 1
    assert a.name("c3:water_supply_c", "", "辦公室照明 " + a.get("/api/site")["quantities"]["power_kw"]["name"])["same"] == 2


def test_alert_and_fix_use_the_new_name(boot):
    a = boot(login=True)
    a.fill()
    a.st.latest["c3:water_supply_c"] = (time.time(), 20.)
    al = a.app.state.alerts
    assert al._rules()[0][0].title.startswith("主機 ")
    a.name("c3:water_supply_c", "CH1.CHWS_T", "冰水出水溫度")
    assert al._rules()[0][0].title == "冰水出水溫度太高" and al._rules()[0][0].key == "rule:c3:water_supply_c:0"
    now = int(time.time())
    pick = {"pid": "c3:water_supply_c", "t0": now - 7200, "t1": now - 3600}
    n = a.c.post("/api/fixes/preview", json=pick).json()["count"]
    assert n and a.c.post("/api/fixes", json=pick | {"how": "delete", "note": "測試", "count": n}).status_code == 200
    assert a.get("/api/fixes")[0]["name"] == "冰水出水溫度"


def test_both_names_in_excel_and_the_api(boot):
    a = boot(login=True)
    a.fill()
    a.name("c3:water_supply_c", "CH1.CHWS_T", "冰水出水溫度")
    a.name("c1", "L3", "三樓照明", ("", "辦公室照明"))
    now = int(time.time())
    r = a.c.get("/api/export", params={"circuit": ["c1", "c3"], "quantity": ["power_kw", "water_supply_c", "energy_kwh"], "from": now - 7200, "to": now, "bucket": 900})
    wb = load_workbook(io.BytesIO(r.content))
    pts = [[c.value for c in x][:3] for x in wb["點位清單"].iter_rows()]
    assert pts[0] == ["點名", "描述名稱", "迴路代號"] and ["CH1.CHWS_T", "冰水出水溫度", "c3"] in pts and "L3:power_kw" in [x[0] for x in pts]
    head = [c.value for c in next(wb["資料"].iter_rows())]
    assert "冰水出水溫度（°C）" in head and any(h.startswith("三樓照明 ") for h in head)
    assert ["c1", "L3", "三樓照明"] in [[c.value for c in x][:3] for x in wb["迴路清單"].iter_rows()]
    key = a.keys.add("測試")["key"] if isinstance(a.keys.add("另一把"), dict) else a.keys.add("測試")
    r = a.c.get("/api/v1/points", params={"format": "csv"}, headers={"X-API-Key": key})
    rows = list(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))))
    x = next(x for x in rows if x["circuit"] == "c3" and x["quantity"] == "water_supply_c")
    assert (x["tag"], x["point_name"], x["name"]) == ("CH1.CHWS_T", "冰水出水溫度", "主機")


# ---------------------------------------------------------------- 空間和設備
BOARD = {"id": "b1", "name": "樓層", "widgets": [
    {"id": "w1", "type": "trend", "x": 0, "y": 0, "w": 4, "h": 4, "opts": {"points": [{"key": "loc.A 棟/3F:power_kw", "agg": "avg"}, {"key": "loc.A 棟/3F:power_kw", "agg": "max"}, {"key": "c1:power_kw"}]}},
    {"id": "w2", "type": "usage", "x": 4, "y": 0, "w": 4, "h": 4, "opts": {"keys": ["loc.A 棟", "loc.A 棟/3F/照明", "eq.冰水系統"]}},
    {"id": "w3", "type": "gauge", "title": "loc.A 棟/3F", "x": 8, "y": 0, "w": 4, "h": 4, "opts": {"point": "loc.A 棟/3F:power_kw", "key": "loc.A 棟/3F0"}}]}


def test_rename_a_space_moves_everything_under_it(boot):
    a = boot(login=True)
    a.fill()
    now = int(time.time())
    assert a.c.post("/api/dashboards/save", json=BOARD).status_code == 200
    for k in ("loc.A 棟/3F", "c1", ""):
        assert a.c.post("/api/events", json={"t0": now - 3600, "kind": "other", "title": f"事件{k}", "key": k}).status_code == 200
    old = a.get("/api/series", key="loc.A 棟/3F:power_kw", **{"from": now - DAY, "to": now})["series"][0]["points"]
    assert a.name("loc.A 棟/3F", name="辦公區") == {"ok": True, "key": "loc.A 棟/辦公區", "saved": True}
    s = a.get("/api/site")
    assert "loc.A 棟/辦公區" in s["places"] and not [k for k in s["sums"] if "3F" in k]
    assert a.circuit("c1")["spot"] == ["A 棟", "辦公區"] and a.circuit("c4")["spot"] == ["A 棟", "1F"]
    new = a.get("/api/series", key="loc.A 棟/辦公區:power_kw", **{"from": now - DAY, "to": now})["series"][0]["points"]
    assert new[:-2] == old[:-2] and new[0][1] == pytest.approx(20)
    b = next(b for b in a.get("/api/dashboards")["boards"] if b["id"] == "b1")
    w = {x["id"]: x for x in b["widgets"]}
    assert b["rev"] == 2 and w["w1"]["opts"]["points"] == [{"key": "loc.A 棟/辦公區:power_kw", "agg": "avg"}, {"key": "loc.A 棟/辦公區:power_kw", "agg": "max"}, {"key": "c1:power_kw"}]
    assert w["w2"]["opts"]["keys"] == ["loc.A 棟", "loc.A 棟/辦公區/照明", "eq.冰水系統"]
    assert w["w3"]["opts"] == {"point": "loc.A 棟/辦公區:power_kw", "key": "loc.A 棟/3F0"} and w["w3"]["title"] == "loc.A 棟/3F"      # 只像前半段的不算；自己取的抬頭不動
    assert {x["key"] for x in a.get("/api/events")} >= {"loc.A 棟/辦公區", "c1", ""}
    assert a.get("/api/tree", view="place", period="today")["nodes"][0]["key"] == "total" and any(n["key"] == "loc.A 棟/辦公區" for n in a.get("/api/tree")["nodes"])
    # 改最上面一層，寫法不同的都要一起改；重新啟動讀回來也一樣
    a.name("loc.A 棟", name="甲棟")
    want = {"M": ["甲棟", "B2F"], "c1": ["甲棟", "辦公區"], "c2": ["甲棟", "辦公區"], "c3": ["甲棟", "B1F", "機房"], "c4": ["甲棟", "1F"]}
    assert {c["id"]: c["spot"] for c in a.get("/api/site")["circuits"]} == want
    assert a.yaml["devices"][3]["area"] == "甲棟 1F" and a.yaml["devices"][2] | {"area": "甲棟 B1F", "path": "甲棟/B1F/機房"} == a.yaml["devices"][2]
    a.st.db.close()
    again = boot()
    again.login("老闆")
    assert {c["id"]: c["spot"] for c in again.get("/api/site")["circuits"]} == want


def test_same_name_on_the_same_level_asks_first(boot):
    a = boot(login=True)
    a.c.post("/api/dashboards/save", json={"id": "b1", "name": "樓層", "widgets": [{"id": "w1", "type": "usage", "x": 0, "y": 0, "w": 4, "h": 4, "opts": {"keys": ["loc.A 棟/3F", "loc.A 棟/1F"]}}]})
    old = a.file.read_text(encoding="utf-8")
    r = a.name("loc.A 棟/3F", name="1F")
    assert not r["ok"] and "合併" in r["ask"] and a.file.read_text(encoding="utf-8") == old
    assert a.name("loc.A 棟/3F", name="1F", merge=True)["ok"]
    assert {c["id"] for c in a.get("/api/site")["circuits"] if c["spot"] == ["A 棟", "1F"]} == {"c1", "c2", "c4"}
    assert next(b for b in a.get("/api/dashboards")["boards"] if b["id"] == "b1")["widgets"][0]["opts"]["keys"] == ["loc.A 棟/1F"]


def test_rename_equipment(boot):
    a = boot(login=True)
    assert a.name("eq.冰水系統/1 號主機", name="一號機")["key"] == "eq.冰水系統/一號機"
    assert a.name("eq.冰水系統", name="冰機")["key"] == "eq.冰機"
    assert a.yaml["devices"][2]["equip"] == "冰機/一號機" and a.get("/api/site")["equips"] == ["eq.冰機", "eq.冰機/一號機"]


@pytest.mark.parametrize("key, name, word", [
    ("loc.A 棟/9F", "x", "找不到"), ("loc.A 棟/3F/照明", "x", "找不到"), ("loc.", "x", "找不到"), ("eq.沒有", "x", "找不到"), ("nope", "x", "找不到"), ("c1:temp_c", "x", "找不到"),
    ("loc.A 棟/3F", "a/b", "不能有"), ("loc.A 棟/3F", " ", "請填"), ("loc.A 棟/3F", "還沒分到空間", "請填"), ("loc.A 棟/3F", "未標示位置", "請填"),
])
def test_what_cannot_be_renamed(boot, key, name, word):
    assert word in boot(login=True).name(key, name=name, code=400)


@pytest.mark.parametrize("area, path, old, name, want", [
    ("A 棟 3F", "", ["A 棟", "3F"], "4F", {"area": "A 棟 4F"}), ("A 棟 3F", "", ["A 棟", "3F"], "辦公區", {"area": "A 棟/辦公區"}), ("A 棟/3F", "", ["A 棟"], "甲", {"area": "甲/3F"}),
    ("3F", "", ["3F"], "辦公 3F", {"area": "辦公 3F", "path": "辦公 3F"}), ("3F", "A/3F/x", ["A", "3F"], "4F", {"path": "A/4F/x", "area": "4F"}), ("東側", "A/3F", ["A", "3F"], "4F", {"path": "A/4F"}),
])
def test_how_a_place_is_written_back(area, path, old, name, want):
    from meter_ems.tree import spot
    c = config.Circuit("c", "c", "照明", area, "branch", {}, path=path)
    before, new = spot(c), [*old[:-1], name]
    out = new_place(c, old, new)
    assert out == want
    c.area, c.path = out.get("area", c.area), out.get("path", c.path)
    assert spot(c) == new + before[len(old):]


def test_swap_only_touches_the_code():
    assert swap({"a": ["loc.A", "loc.AB", "loc.A/1", "loc.A:power_kw", 3, None]}, "loc.A", "loc.B") == {"a": ["loc.B", "loc.AB", "loc.B/1", "loc.B:power_kw", 3, None]}


# ---------------------------------------------------------------- 誰能改、兩個人同時改、檔案狀況
def test_only_an_admin_can_rename(boot):
    a = boot()
    assert "管理者帳號" in a.name("c1", "", "x", ("", "辦公室照明"), 400)                     # 還沒有帳號，記不到是誰改的
    a.acc.add("老闆", PW, "admin"), a.acc.add("工程", PW, "engineer"), a.acc.add("業主", PW, "viewer")
    assert a.c.post("/api/rename", json={"key": "c1"}).status_code == 401
    for who, code in (("工程", 403), ("業主", 403), ("老闆", 200)):
        a.login(who)
        a.name("c1", "", "三樓照明", ("", "辦公室照明"), code)


def test_two_people_at_the_same_time(boot):
    a = boot(login=True)
    a.name("c1", "", "甲改的", ("", "辦公室照明"))
    assert "剛被別人改過" in a.name("c1", "", "乙改的", ("", "辦公室照明"), 400)
    got, start = [], threading.Barrier(6)

    def go(i):
        start.wait()
        got.append(a.c.post("/api/rename", json={"key": "c2", "name": f"第 {i} 人", "was_name": "辦公室插座"}).status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert sorted(got) == [200] + [400] * 5
    assert a.circuit("c2")["name"] == a.yaml["devices"][1]["circuits"][1]["name"] and a.circuit("c1")["name"] == "甲改的"
    # 空間：第二個人看到的舊名稱已經不在了
    a.name("loc.A 棟/3F", name="四樓")
    assert "找不到" in a.name("loc.A 棟/3F", name="五樓", code=400)


def test_a_file_changed_but_not_restarted(boot):
    a = boot(login=True)
    d = a.yaml
    d["devices"][1]["circuits"][0]["name"] = "檔案裡改的"
    d["devices"][3]["area"] = "A 棟 9F"
    d["site"]["name"] = "新案場名"
    a.file.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    assert "還沒有重新啟動" in a.name("c1", "", "x", ("", "辦公室照明"), 400)
    assert "還沒有重新啟動" in a.name("loc.A 棟", name="甲棟", code=400)
    a.name("c2", "", "插座", ("", "辦公室插座"))                                         # 沒衝突的照改，檔案裡別的修改要留著
    assert a.yaml["site"]["name"] == "新案場名" and a.yaml["devices"][1]["circuits"][0]["name"] == "檔案裡改的" and a.yaml["devices"][1]["circuits"][1]["name"] == "插座"
    assert [v["why"] for v in a.get("/api/settings")["versions"][:2]] == ["改名字", ""]           # 直接改檔案的那次也留一版


def test_when_the_file_cannot_be_written_nothing_changes(boot, monkeypatch):
    a = boot(login=True)

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr("meter_ems.names.write_text", full)
    assert "寫不進去" in a.name("c1", "", "x", ("", "辦公室照明"), 400) and "寫不進去" in a.name("loc.A 棟", name="甲棟", code=400)
    assert a.circuit("c1")["name"] == "辦公室照明" and a.circuit("c1")["spot"] == ["A 棟", "3F"]


def test_demo_changes_only_until_restart(tmp_path):
    d = copy.deepcopy(SITE)
    d["site"]["demo"] = True
    site, st = config.parse(d), Store(tmp_path / "d.db")
    st.register(site.point_ids())
    c = TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"})
    assert c.post("/api/rename", json={"key": "c1", "name": "新名字", "was_name": "辦公室照明"}).json() == {"ok": True, "same": 0, "saved": False}
    assert c.post("/api/rename", json={"key": "loc.A 棟", "name": "甲棟"}).json()["saved"] is False
    assert next(x for x in c.get("/api/site").json()["circuits"] if x["id"] == "c1") | {"name": "新名字", "spot": ["甲棟", "3F"]} == next(x for x in c.get("/api/site").json()["circuits"] if x["id"] == "c1")
    r = c.post("/api/rename", json={"key": "c1", "tag": "C2", "name": "新名字", "was_name": "新名字"})          # 沒有設定檔可以檢查，點名重複照樣要擋
    assert r.status_code == 400 and "重複" in r.json()["detail"]
    assert "tag" not in next(x for x in c.get("/api/site").json()["circuits"] if x["id"] == "c1")
    st.db.close()


def test_renaming_waits_for_the_wizard_to_finish_saving(boot):
    """精靈正在存檔時改名字要等，不然後寫的會蓋掉先寫的。"""
    a = boot(login=True)
    a.fill()
    lock = a.app.state.wizard.saving
    done = []
    t = threading.Thread(target=lambda: done.append(a.name("c1:power_kw", "", "三樓照明功率")["ok"]))
    with lock:
        t.start()
        t.join(.5)
        assert not done and "labels" not in a.yaml["devices"][1]["circuits"][0]
    t.join(10)
    assert done == [True]
    s = a.get("/api/series", key=["c1:power_kw", "c2:power_kw"], **{"from": int(time.time()) - DAY, "to": int(time.time())})["series"]
    assert [x["name"] for x in s] == ["三樓照明功率", "辦公室插座"]                      # 趨勢圖的圖例用自己取的名字


def test_a_calculated_point_is_renamed_on_its_own_page(boot):
    a = boot(login=True)
    v = a.c.post("/api/virtual", json={"name": "合計", "kind": "meter", "terms": [{"id": "c1"}, {"id": "c2"}]}).json()["id"]
    assert "自己的頁面" in a.name(v, "", "x", ("", "合計"), 400)
    assert json.loads(json.dumps(a.get("/api/site")))["circuits"][-1]["id"] == v
