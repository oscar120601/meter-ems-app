"""設定精靈：誰能用、存檔不動到其他設定、測試讀取不和收集互搶、存好後自動換成正式收集。"""
import base64
import json
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.accounts import Accounts
from meter_ems.scheduler import Collector, LineWorker
from meter_ems.server import create_app
from meter_ems.sim import SimSite
from meter_ems.store import Store
from meter_ems.wizard import Wizard

H = {"X-EMS": "1"}
SITE = """# 自己寫的說明
site: {name: 舊名稱, contract_kw: 100, holidays: ["2027-01-01"], tariff: {plan: hv3}}
lines:
- {id: A, name: 甲, host: 10.0.0.1, gap_ms: 50}
- {id: Q, protocol: mqtt, host: 10.0.0.9, username: u, password: very-secret}
devices:
- {id: a1, line: A, unit: 1, template: dpm-c530, name: 一號, parent: N1, path: 甲棟/1F, equip: 冰水系統/水泵, check: 推定, note: 看線號, unused: true}
- {id: a2, line: A, unit: 2, template: dpm-ma3222, circuits: [{id: a2-1, channel: 1, three_phase: true, name: 泵, reverse_ok: true}, {id: a2-4, channel: 4, name: 燈}]}
- {id: q1, line: Q, topic: t, points: {temp_c: {path: t}}}
nodes: [{id: N1, name: 動力盤, check: 待確認}]
backup: {keep: 3}
"""


@pytest.fixture
def env(tmp_path):
    f = tmp_path / "sites" / "site.yaml"
    f.parent.mkdir()
    f.write_text(SITE, encoding="utf-8")
    made = []

    def fn(client=("127.0.0.1", 5), host="127.0.0.1", restart=None, target=f):
        s = config.load(f)
        st = Store(tmp_path / f"data{len(made)}" / "s.db")
        st.register(s.point_ids())
        made.append(st)
        app = create_app(s, st, SimpleNamespace(workers=[]), site_file=f, setup_file=target, restart=restart, accounts=Accounts(tmp_path))
        return TestClient(app, base_url=f"http://{host}", client=client, headers=H), app, f
    yield fn
    for st in made:
        st.db.close()


def test_who_may_use_it(env, tmp_path):
    c, app, _ = env()
    assert c.post("/api/wizard/load", json={}).status_code == 200                   # 主機本人
    c, app, _ = env(("10.0.0.5", 5), "10.0.0.2")
    for path, body in (("load", {}), ("test", {"line": {}, "device": {}}), ("import-read", {"name": "a.csv", "data": ""}), ("save", {"rev": "", "site": {}, "lines": [], "devices": []})):
        assert c.post(f"/api/wizard/{path}", json=body).status_code == 403
        assert c.post(f"/api/wizard/{path}", json=body | {"code": "猜的"}).status_code == 403
    code = app.state.wizard.code
    assert c.post("/api/wizard/load", json={"code": code}).status_code == 200
    acc = Accounts(tmp_path)
    acc.add("boss", "password1", "admin")
    for r in ("engineer", "viewer"):
        acc.add(r, "password1", r)
    assert c.post("/api/wizard/load", json={"code": code}).status_code == 401       # 有帳號之後，設定碼就沒有用
    for who, want in (("engineer", 403), ("viewer", 403), ("boss", 200)):
        c.post("/api/login", json={"name": who, "password": "password1"})
        assert c.post("/api/wizard/load", json={"code": code}).status_code == want, who
    c, _, _ = env(target=None)
    c.post("/api/login", json={"name": "boss", "password": "password1"})
    assert "demo" in c.post("/api/wizard/load", json={}).json()["detail"]


def test_save_keeps_everything_it_does_not_show(env):
    again = threading.Event()
    c, app, f = env(restart=again.set)
    d = c.post("/api/wizard/load", json={}).json()
    assert "very-secret" not in json.dumps(d) and [x["id"] for x in d["devices"]] == ["a1", "a2", "q1"]
    assert d["lines"][1]["saved"] == ["password"] and d["lines"][1]["password"] is None and d["devices"][2]["circuits"][0]["points"] == {"temp_c": {"path": "t"}}
    body = {k: d[k] for k in ("rev", "site", "lines", "devices")}
    same = c.post("/api/wizard/save", json=body | {"dry": True}).json()
    assert not same["saved"] and f.read_text(encoding="utf-8") == SITE and same["load"][0]["name"] == "甲"
    body["site"]["name"] = "新名稱"
    body["lines"][0]["baud"] = 0
    body["devices"][0]["area"] = "2F"
    body["devices"][1]["circuits"][1]["three_phase"] = True
    del body["devices"][1]["circuits"][0]["three_phase"]
    body["devices"].append({"id": "a3", "line": "A", "unit": 3, "template": "dpm-c530", "name": "新的"})
    assert c.post("/api/wizard/save", json=body).json()["saved"] and again.wait(5)
    old, new = yaml.safe_load(SITE), yaml.safe_load(f.read_text(encoding="utf-8"))
    old["site"]["name"] = "新名稱"
    old["lines"][0] |= {"baud": 0, "protocol": "modbus-tcp"}
    old["devices"][0]["area"] = "2F"
    old["devices"][1]["circuits"][1]["three_phase"] = True
    del old["devices"][1]["circuits"][0]["three_phase"]
    old["devices"].append(body["devices"][3])
    assert new == old
    v = app.state.history.list()["versions"]
    assert v[0]["why"] == "設定精靈" and len(v) == 2 and app.state.history.get(v[1]["id"])["site.yaml"] == SITE
    r = c.post("/api/wizard/save", json=body)                                       # 畫面還停在舊的版本
    assert r.status_code == 400 and "重新整理" in r.json()["detail"]


def test_where_it_hangs_and_boards_without_a_meter(env):
    c, _, f = env()
    load = lambda: c.post("/api/wizard/load", json={}).json()
    save = lambda b: c.post("/api/wizard/save", json=b)
    d = load()
    a1 = d["devices"][0]
    assert [a1[k] for k in ("parent", "path", "equip", "check", "note")] == ["N1", "甲棟/1F", "冰水系統/水泵", "推定", "看線號"]
    assert d["nodes"][0]["id"] == "N1" and d["nodes"][0]["check"] == "待確認" and d["checks"] == ["已確認", "推定", "待確認"]
    kinds = {q["id"]: q["media"] for q in d["quantities"]}
    assert kinds["power_kw"] == ["電"] and kinds["temp_c"] == [] and kinds["water_m3"] == ["用水量"]
    body = {k: d[k] for k in ("rev", "site", "lines", "devices", "nodes")}
    a1 |= {"parent": "N2", "path": "甲棟/2F", "equip": "", "check": "", "note": " "}
    d["devices"][1]["circuits"][1] |= {"parent": "a1", "equip": "照明", "check": "待確認"}
    d["devices"][2]["circuits"][0] |= {"equip": "冰水系統/水泵", "note": "回水管"}
    body["nodes"] = [{"id": "N2", "name": "新盤", "parent": "N1", "check": "", "junk": 1}, d["nodes"][0]]
    assert save(body).json()["saved"]
    new = yaml.safe_load(f.read_text(encoding="utf-8"))
    assert new["devices"][0] == {"id": "a1", "line": "A", "unit": 1, "template": "dpm-c530", "name": "一號", "parent": "N2", "path": "甲棟/2F", "unused": True}
    assert new["devices"][1]["circuits"][1] == {"id": "a2-4", "channel": 4, "name": "燈", "parent": "a1", "equip": "照明", "check": "待確認"}
    assert new["devices"][2] | {"equip": "冰水系統/水泵", "note": "回水管"} == new["devices"][2]
    assert new["nodes"] == [{"id": "N2", "name": "新盤", "parent": "N1"}, {"id": "N1", "name": "動力盤", "check": "待確認"}]

    body["rev"] = load()["rev"]                                             # 繞一圈、找不到上層都要講清楚，不能寫進去
    keep = f.read_text(encoding="utf-8")
    body["nodes"][1]["parent"] = "N2"
    assert "繞了一圈" in save(body).json()["detail"]
    body["nodes"] = []
    r = save(body)
    assert r.status_code == 400 and "找不到上層" in r.json()["detail"] and f.read_text(encoding="utf-8") == keep
    a1["parent"] = ""
    assert save(body).json()["saved"] and "nodes" not in yaml.safe_load(f.read_text(encoding="utf-8"))


def test_names_and_old_pages_are_left_alone(env):
    """畫面沒有送的欄位不能不見：點名、點位名稱，還有舊版畫面不認得的上層和配電盤。"""
    c, _, f = env()
    site = yaml.safe_load(SITE)
    site["devices"][0] |= {"tag": "P-1", "labels": {"power_kw": {"tag": "P-1.KW", "name": "泵功率"}}}
    f.write_text(yaml.safe_dump(site, allow_unicode=True), encoding="utf-8")
    d = c.post("/api/wizard/load", json={}).json()
    body = {k: d[k] for k in ("rev", "site", "lines", "devices")}
    for k in ("parent", "path", "equip", "check", "note"):
        d["devices"][0].pop(k)
    d["devices"][0]["category"] = "動力"
    assert c.post("/api/wizard/save", json=body).json()["saved"]
    new = yaml.safe_load(f.read_text(encoding="utf-8"))
    assert new["devices"][0] == site["devices"][0] | {"category": "動力"} and new["nodes"] == site["nodes"]
    body["rev"] = c.post("/api/wizard/load", json={}).json()["rev"]         # 換成多迴路電表：這些欄位不能留在設備上
    d["devices"][0] |= {"template": "dpm-ma3222", "circuits": [{"id": "a1-1", "channel": 1, "name": "新的", "parent": "N1"}]}
    assert c.post("/api/wizard/save", json=body).json()["saved"]
    dev = yaml.safe_load(f.read_text(encoding="utf-8"))["devices"][0]
    assert dev["circuits"] == [{"id": "a1-1", "channel": 1, "name": "新的", "parent": "N1"}] and not {"parent", "equip", "tag", "labels", "path"} & set(dev)


@pytest.mark.parametrize("change,word", [
    (lambda b: b["site"].update(name=" "), "案場名稱"), (lambda b: b["lines"][0].update(host=""), "IP"), (lambda b: b["devices"][0].update(unit=None), "站號"), (lambda b: b["devices"][0].update(unit=2), "重複"),
    (lambda b: b["devices"][0].update(line="Z"), "閘道器"), (lambda b: b["devices"][0].update(line="Q"), "沒有任何迴路"),
    (lambda b: b["lines"][1].update(host="10.0.0.8"), "重新輸入密碼"), (lambda b: b["lines"][1].update(protocol="rest"), "通訊格式"), (lambda b: b["lines"][1].update(protocol="x"), "不支援"),
    (lambda b: b["devices"][2]["circuits"][0].update(points={}), "沒有任何點位"), (lambda b: b["devices"][2]["circuits"][0].update(points={"nope": {"path": "t"}}), "量測代號"),
    (lambda b: b["devices"][2]["circuits"][0].update(points=[1]), "點位"), (lambda b: b["devices"][0].update(template="x"), "範本"), (lambda b: b["devices"][0].update(id=""), "代號"),
    (lambda b: b["devices"][0].update(name={"a": 1}), "name"), (lambda b: b["devices"][0].update(unit="abc"), "abc"), (lambda b: b.update(lines=[], devices=[{"id": "z", "line": "A"}]), "閘道器"),
    (lambda b: b["devices"][1].update(circuits=[3]), "迴路"),
])
def test_mistakes_are_explained_and_nothing_is_written(env, change, word):
    c, _, f = env()
    d = c.post("/api/wizard/load", json={}).json()
    b = {k: d[k] for k in ("rev", "site", "lines", "devices")}
    change(b)
    r = c.post("/api/wizard/save", json=b)
    assert r.status_code == 400 and word in r.json()["detail"] and f.read_text(encoding="utf-8") == SITE


@pytest.fixture
def sim():
    s = config.parse({"lines": [{"id": "L", "host": "x", "interval_s": 1, "slow_interval_s": 1}], "devices": [
        {"id": f"d{u}", "line": "L", "unit": u, "template": "dpm-c530", "category": "照明"} for u in (1, 2, 3)]})
    x = SimSite(s)
    s.lines[0].host, s.lines[0].port = x.start()["L"]
    yield s
    x.stop()


def test_reading_waits_its_turn_on_a_busy_line(sim, tmp_path, monkeypatch):
    now, most, real = [0], [0], LineWorker._fetch

    def fetch(self, *a):
        now[0] += 1
        most[0] = max(most[0], now[0])
        try:
            time.sleep(.02)
            return real(self, *a)
        finally:
            now[0] -= 1
    monkeypatch.setattr(LineWorker, "_fetch", fetch)
    got = []
    col = Collector(sim, lambda t, r: got.extend(r))
    wz = Wizard(tmp_path / "site.yaml", sim, col, None)
    line = {"host": sim.lines[0].host, "port": sim.lines[0].port}
    before = wz.test(line, {"id": "x", "unit": 1, "template": "dpm-c530"})             # 還沒開始收集：自己連線
    assert before["ok"] and next(v["v"] for v in before["circuits"][0]["values"] if v["q"] == "voltage_a") > 100
    col.start()
    try:
        rs = [wz.test(line, {"id": "x", "unit": u, "template": "dpm-c530"}) for u in (1, 2, 3, 77)]
        assert [r["ok"] for r in rs] == [True, True, True, False] and rs[3]["error"] and not rs[3]["down"]
        n = len(got)
        time.sleep(1.5)
        assert most[0] == 1 and len(got) > n                       # 從頭到尾同時只有一個在問，收集也沒有停
        with pytest.raises(ValueError, match="站號"):
            wz.test(line, {"id": "x", "unit": 999, "template": "dpm-c530"})
    finally:
        col.stop()


def test_own_points_read_the_same_as_the_model(sim, tmp_path):
    """沒有型號、逐點填位址的 Modbus 設備：讀到的值和同一個暫存器用型號讀的相同，單位另外換算。"""
    p = sim.devices[0].template.points
    a, wh = p["voltage_a"].regs[0], p["energy_kwh"].regs[0]
    spec = lambda r, **x: {"address": r.address, "type": r.type, "function": r.function, "word_order": r.order, "scale": r.scale, **x}
    wz = Wizard(tmp_path / "site.yaml", sim, Collector(sim, lambda t, r: None), None)
    line = {"host": sim.lines[0].host, "port": sim.lines[0].port}
    r = wz.test(line, {"id": "x", "unit": 2, "circuits": [{"id": "x", "name": "表", "points": {"voltage_a": spec(a), "energy_kwh": spec(wh, unit="wh")}}]})
    got, want = ({v["q"]: v["v"] for v in x["circuits"][0]["values"]} for x in (r, wz.test(line, {"id": "x", "unit": 2, "template": "dpm-c530"})))
    assert r["ok"] and got["voltage_a"] == pytest.approx(want["voltage_a"], rel=.05) and got["energy_kwh"] == pytest.approx(want["energy_kwh"] / 1000, rel=.01)


def test_changing_between_a_model_and_own_points(env):
    """同一台從型號改成逐點填、再改回來，舊的寫法不會留下來混在一起。"""
    c, _, f = env()
    save = lambda d, x: c.post("/api/wizard/save", json={k: d[k] for k in ("rev", "site", "lines", "nodes")} | {"devices": [x, *d["devices"][1:]]})
    d = c.post("/api/wizard/load", json={}).json()
    assert save(d, {"id": "a1", "line": "A", "unit": 1, "name": "水表", "circuits": [{"id": "a1", "name": "水表", "points": {"water_m3": {"address": 4, "type": "u32"}}}]}).status_code == 200
    x = yaml.safe_load(f.read_text(encoding="utf-8"))["devices"][0]
    assert "template" not in x and config.load(f).circuits[0].points["water_m3"].regs[0].address == 4
    d = c.post("/api/wizard/load", json={}).json()
    assert save(d, {"id": "a1", "line": "A", "unit": 1, "name": "電表", "template": "dpm-c530"}).status_code == 200
    assert "water_m3" not in config.load(f).circuits[0].points and "power_kw" in config.load(f).circuits[0].points


def test_hand_written_points_go_away_when_a_model_is_chosen(env):
    """點位直接寫在設備上（沒有 circuits）的，換成型號以後不留在檔案裡。"""
    c, _, f = env()
    x = yaml.safe_load(f.read_text(encoding="utf-8"))
    x["devices"][0] = {"id": "a1", "line": "A", "unit": 1, "name": "水表", "points": {"water_m3": {"address": 4, "type": "u32"}}}
    f.write_text(yaml.safe_dump(x, allow_unicode=True), encoding="utf-8")
    d = c.post("/api/wizard/load", json={}).json()
    assert d["devices"][0]["circuits"][0]["points"]["water_m3"]["address"] == 4
    r = c.post("/api/wizard/save", json={k: d[k] for k in ("rev", "site", "lines", "nodes")} | {"devices": [{"id": "a1", "line": "A", "unit": 1, "name": "電表", "template": "dpm-c530"}, *d["devices"][1:]]})
    assert r.status_code == 200 and "points" not in yaml.safe_load(f.read_text(encoding="utf-8"))["devices"][0]


def test_unreachable_gateway(sim, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    r = Wizard(tmp_path / "site.yaml", sim, SimpleNamespace(workers=[]), None).test({"host": "127.0.0.1", "port": port}, {"id": "x", "unit": 1, "template": "dpm-c530"})
    assert not r["ok"] and r["down"] and "連不到" in r["error"]


def test_from_trial_to_real_collection(sim, tmp_path):
    """從試用模式開始：用精靈存檔後，程式自己換成正式收集，再改一次也會自己重新啟動。"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log = open(tmp_path / "log.txt", "w+", encoding="utf-8")
    p = subprocess.Popen([sys.executable, "-m", "meter_ems", "start", "--sites", str(tmp_path / "sites"), "--data", str(tmp_path / "data"), "--port", str(port)], stdout=log, stderr=log)

    def ask(path, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{port}/api/{path}", None if body is None else json.dumps(body).encode(), {**H, "Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(r, timeout=20))

    def wait(ok):
        end = time.time() + 90
        while True:
            try:
                if ok():
                    return
            except OSError:
                pass
            log.flush()
            assert time.time() < end and p.poll() is None, (tmp_path / "log.txt").read_text(encoding="utf-8", errors="replace")
            time.sleep(.3)
    try:
        wait(lambda: ask("site")["demo"])
        d = ask("wizard/load", {})
        assert d["new"] and d["restart"] and d["templates"]
        body = {"rev": d["rev"], "site": {"name": "新案場"}, "lines": [{"id": "G", "host": sim.lines[0].host, "port": sim.lines[0].port}],
                "devices": [{"id": "m1", "line": "G", "unit": 1, "template": "dpm-c530", "name": "總表", "role": "main"}]}
        ask("wizard/save", body)
        wait(lambda: not ask("site")["demo"] and ask("live").get("m1:power_kw"))
        boot, body["rev"], body["site"]["name"] = ask("health")["boot"], ask("wizard/load", {})["rev"], "改名"
        ask("wizard/save", body)
        wait(lambda: ask("health")["boot"] != boot and ask("site")["name"] == "改名")
        log.flush()
        assert "不正常結束" not in (tmp_path / "log.txt").read_text(encoding="utf-8", errors="replace")
    finally:
        p.terminate()
        p.wait(90)
        log.close()
