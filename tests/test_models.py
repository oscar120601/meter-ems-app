"""新增電表型號：看懂手冊的點位表、檢查、試讀四種順序和前後差 1、存檔和還原、不能蓋掉內建、使用中不能刪。"""
import threading
import time

import pytest
import yaml
from test_wizard import env  # noqa: F401

from meter_ems import config, intake, models
from meter_ems import templates as T
from meter_ems.errors import CommError
from meter_ems.scheduler import LineWorker

TABLE = "Name\tRegister\tData Type\tUnits\nVoltage L-L Avg\t3026\tFLOAT32\tV\nCurrent Avg\t3010\tFLOAT32\tA\nActive Power Total\t3060\tFLOAT32\tW\nActive Energy Delivered\t3204\tINT64\tWh\nSerial Number\t130\tUINT32\t"


def model(text=TABLE, **k):
    r = models.paste(text)
    return models.clean({"name": "施耐德 PM5560", "style": r["style"], "fn": r["fn"], "pts": r["pts"], **k})


class Meter:
    """假電表：只有這些位址，問到沒有的就拒絕。"""

    def __init__(self, mem, fn=3):
        self.mem, self.fn, self.asked, self.fail = mem, fn, [], []

    def read(self, unit, function, address, count):
        self.asked.append((unit, function, address, count))
        if self.fail:
            raise self.fail.pop(0)
        if function != self.fn or any(address + i not in self.mem for i in range(count)):
            raise CommError("設備說沒有這個位址", "exception", 2)
        return [self.mem[address + i] for i in range(count)]

    def close(self):
        pass


def words(at, typ, order, v):
    return {at + i: w for i, w in enumerate(T.encode_reg(T.Reg(3, at, typ, order=order), v))}


def pm5560(order="CDAB", off=-1):
    """手冊從 1 開始數，所以實際的位址都少 1。"""
    return Meter({**words(3026 + off, "f32", order, 386.2), **words(3010 + off, "f32", order, 71.3), **words(3060 + off, "f32", order, 42600), **words(3204 + off, "i64", order, 18_250_400)})


# ---------------------------------------------------------------- 看懂點位表
def test_reads_a_manual_table():
    r = models.paste(TABLE)
    assert [(p["q"], p["a"], p["t"], p["u"]) for p in r["pts"]] == [("voltage_ll", "3026", "f32", "v"), ("current_avg", "3010", "f32", "a"), ("power_kw", "3060", "f32", "w"), ("energy_kwh", "3204", "i64", "wh"), ("", "130", "u32", "")]
    assert r["style"] == 0 and r["fn"] == 3 and r["notes"] == []


@pytest.mark.parametrize("text", [
    "1\t線電壓平均\t0x0100\tV\n2\tR 相電流\t0x0102\tA\n3\t總有效功率\t0x0110\tkW",                         # 沒有標題，第一欄是項次
    "項目,位址(Hex),單位\n線電壓平均,0100,V\nR 相電流,0102,A\n總有效功率,0110,kW",
    "線電壓平均   0100h   V\nR 相電流   0102h   A\n總有效功率   0110h   kW",                             # 從 PDF 複製，用空白對齊
    "0x0100 線電壓平均 V\n0x0102 R相電流 A\n0x0110 總有效功率 kW"])
def test_tables_in_other_shapes(text):
    r = models.paste(text)
    m = models.clean({"name": "x", "style": r["style"], "pts": r["pts"]})
    d = models.build(m, "x")["points"]
    assert {q: p["address"] for q, p in d.items()} == {"voltage_ll": 0x100, "current_a": 0x102, "power_kw": 0x110}
    assert "資料型別" in r["notes"][0]                                                # 沒寫型別要說出來


@pytest.mark.parametrize("name,unit,q", [
    ("Voltage A-B", "V", "voltage_ab"), ("Voltage L1-N", "V", "voltage_a"), ("Voltage L-N Avg", "V", ""), ("RS線電壓", "V", "voltage_ab"), ("V12", "", "voltage_ab"), ("Vab", "V", "voltage_ab"), ("U_CA", "V", "voltage_ca"),
    ("Current (A)", "", "current_avg"), ("Current A", "A", "current_a"), ("電流 T相", "A", "current_c"), ("Neutral current", "A", "current_n"), ("I2", "A", "current_b"), ("AverageCurrent", "A", "current_avg"),
    ("Active Power B", "kW", "power_b_kw"), ("3-Phase Active Power", "kW", "power_kw"), ("Reactive Power Total", "kvar", "reactive_kvar"), ("Apparent Power Total", "kVA", "apparent_kva"), ("Reactive Power L2", "kvar", ""),
    ("Power Factor Total", "", "pf"), ("Power Factor A", "", ""), ("THD Voltage", "%", "thd_v_pct"), ("THD Current A", "%", ""), ("Voltage Unbalance", "%", ""), ("Voltage Max", "V", ""), ("Max Demand", "kW", "demand_max_kw"), ("Present Demand", "kW", ""),
    ("Active Energy Delivered (Into Load)", "kWh", "energy_kwh"), ("Active Energy Received (Out of Load)", "kWh", "energy_rev_kwh"), ("Net Active Energy", "kWh", ""), ("Reactive Energy Delivered", "kvarh", "energy_kvarh"), ("Apparent Energy", "kVAh", ""),
    ("Active Energy Phase A", "kWh", ""), ("CT Ratio", "", ""), ("水流量", "LPM", "flow_lpm")])
def test_which_item(name, unit, q):
    assert models.item_of(name, unit) == q


def test_words_for_types_scales_and_addresses():
    want = {"FLOAT32": "f32", "Float": "f32", "INT16U": "u16", "INT32U": "u32", "Unsigned 16": "u16", "Signed Int 32": "i32", "S16": "i16", "IEEE 754": "f32", "DWORD": "u32", "BCD32": "bcd32", "double": "f64", "整數 32 位元（含負數）": "i32", "ASCII": ""}
    assert {k: models.type_of(k) for k in want} == want
    want = {"0.1": "0.1", "x0.1": "0.1", "1/10": "0.1", "/100": "0.01", "10^-3": "0.001", "1": "", "-": "", "10": "10", "abc": "abc"}
    assert {k: models._scale(k) for k in want} == want
    want = {"3026-3027": "3026", "40001~40002": "40001", "4x0001": "40001", "0x0100": "0x0100", "40,001": "40001", "100.0": "100"}
    assert {k: models._addr(k) for k in want} == want
    (p,) = models.paste("名稱\t位址\t型別\t單位\nR 相電壓\t100\tUINT16\t0.1 V")["pts"]          # 倍率和單位寫在同一格
    assert p["s"] == "0.1" and p["u"] == "v"


def test_nothing_disappears_and_doubts_are_said():
    r = models.paste("名稱\t位址\t型別\t單位\n線電壓\t100\tFLOAT32\tV\n線電壓 2\t102\tFLOAT32\tV\n水流量\t104\t怪型別\tGPM\n沒看過的\t106\tFLOAT32\t\n只有名稱\t\t\t")
    a, b, c, d, e = r["pts"]
    assert a["q"] == "voltage_ll" and b["q"] == "" and "先不收集" in b["w"] and d["q"] == "" and e["a"] == ""
    assert c["u"] == "" and "GPM" in c["w"] and c["t"] == "" and "怪型別" in c["w"]          # GPM 分不出美制英制，要人選
    assert models.paste("名稱\t位址\n線電壓\t1", have=["voltage_ll"])["pts"][0]["q"] == ""      # 再貼一段時不重複
    with pytest.raises(ValueError, match="哪一欄是位址"):
        models.paste("名稱\t說明\n電壓\t沒有位址")
    with pytest.raises(ValueError, match="先貼上"):
        models.paste(" \n ")
    many = models.paste("名稱\t位址\n" + "\n".join(f"點{i}\t{i}" for i in range(models.MAX_PTS + 7)))
    assert len(many["pts"]) == models.MAX_PTS and "後面 7 個" in many["notes"][0]


def test_five_digit_addresses_and_function_codes():
    r = models.paste("名稱\t位址\t型別\n線電壓\t30001\tFLOAT32\n平均電流\t40003\tFLOAT32")
    d = models.build(models.clean({"name": "x", **r}), "x")
    assert r["style"] == 2 and d["points"]["voltage_ll"] | {} == {"address": 0, "type": "f32", "function": 4, "label": "線電壓", "at": "30001"} and "function" not in d["points"]["current_avg"]
    r = models.paste("名稱\t位址\t功能碼\n線電壓\t1\t04\n平均電流\t3\t04")
    assert r["fn"] == 4 and all("fn" not in p for p in r["pts"])                      # 全部相同就寫在型號上
    r = models.paste("名稱\t位址\t功能碼\n線電壓\t1\t03\n平均電流\t3\t04")
    assert [p["fn"] for p in r["pts"]] == [3, 4]
    d = models.build(models.clean({"name": "x", **r}), "x")["points"]
    assert d["current_avg"]["function"] == 4 and "function" not in d["voltage_ll"]
    with pytest.raises(ValueError, match="太多"):
        models.paste("x" * (models.MAX_TEXT + 1))


# ---------------------------------------------------------------- 檢查
def test_every_mistake_points_at_the_cell():
    pts = [{"q": "voltage_ll", "a": "", "u": "v", "t": "f32"}, {"q": "power_kw", "a": "xyz", "u": "", "t": ""}, {"q": "power_kw", "a": "5", "u": "kw", "t": "f32", "s": "0"}, {"q": "", "a": "壞"}, {"q": "pf", "a": "65535", "t": "f32"}]
    c = models.check(models.clean({"name": "x", "pts": pts}))
    assert [[b[0] for b in r["bad"]] for r in c["rows"]] == [["a"], ["a", "t", "u"], ["q", "s"], [], ["a"]]
    assert c["n"] == 4 and c["off"] == 1 and c["err"] == 4
    with pytest.raises(ValueError, match="第 1 列「平均線電壓」：還沒填位址"):
        models.build(models.clean({"name": "x", "pts": pts}), "x")
    with pytest.raises(ValueError, match="至少要有一個點"):
        models.build(models.clean({"name": "x", "pts": [{"q": "", "a": "1"}]}), "x")


@pytest.mark.parametrize("bad", [{"pts": "x"}, {"pts": [1]}, {"pts": [{}] * 501}, []])
def test_strange_content_is_refused(bad):
    with pytest.raises(ValueError):
        models.clean(bad)


def test_what_is_saved_can_be_opened_again():
    m = model(style=1, order="CDAB", checked="2026-12-29", gap=8)
    m["pts"][3] |= {"o": "ABCD", "d": 1, "s": "0.1"}
    m["pts"][0]["x"] = {"speed": "slow"}
    d = models.build(m, "m-1")
    assert d["points"]["voltage_ll"] == {"address": 3025, "type": "f32", "speed": "slow", "label": "Voltage L-L Avg", "at": "3026"}
    assert d["points"]["energy_kwh"] == {"address": 3204, "type": "i64", "scale": .1, "unit": "wh", "word_order": "ABCD", "label": "Active Energy Delivered", "at": "3204", "shift": 1}
    s = models.show(yaml.safe_load(yaml.safe_dump(d, sort_keys=False)))
    assert s == m | {"pts": m["pts"][:4]} and models.build(s, "m-1") == d              # 不收集的不存
    d["points"]["voltage_ll"]["address"] = 77                                         # 有人直接改了檔案
    s = models.show(d)
    assert s["style"] == 0 and s["pts"][0]["a"] == "77" and T.parse(models.build(s, "m-1")).points == T.parse(d).points


def test_built_in_files_survive_the_screen():
    for f in T.BUILTIN_DIR.glob("*.yaml"):
        d = yaml.safe_load(f.read_text(encoding="utf-8"))
        if models.easy(d):
            assert T.parse(models.build(models.show(d), d["id"])).points == T.parse(d).points, f.name
        else:
            assert d.get("channels") or any(p.get("plus") for p in d["points"].values())


# ---------------------------------------------------------------- 試讀
def test_four_orders_and_the_addresses_next_to_it():
    r = models.trial(pm5560(), lambda: None, 7, model())
    assert r["ok"] and not r["error"] and r["at"] == 0                                 # 先拿線電壓核對
    assert set(r["near"]) >= {"-1"} and list(r["near"]["-1"]) == list(T.ORDERS)
    v, good = r["near"]["-1"]["CDAB"]
    assert abs(v - 386.2) < .01 and good and not r["near"]["-1"]["ABCD"][1]
    got = models.trial(pm5560(), lambda: None, 7, model(shift=-1, order="CDAB"))
    by = {x["i"]: x["v"]["CDAB"] for x in got["pts"]}
    assert [round(by[i][0], 1) for i in range(4)] == [386.2, 71.3, 42600, 18250400] and all(by[i][1] for i in range(4))      # 顯示設備的單位，和面板相同


@pytest.mark.parametrize("order", T.ORDERS)
def test_only_one_order_looks_right(order):
    r = models.trial(pm5560(order, 0), lambda: None, 1, model())
    assert round(r["near"]["0"][order][0], 1) == 386.2
    assert [o for o, x in r["near"]["0"].items() if x[1] and 100 < x[0] < 1000] == [order]


def test_reads_only_and_as_few_times_as_needed():
    far = Meter({i: 0 for i in range(2990, 3300)})
    r = models.trial(far, lambda: None, 5, model())
    assert r["gap"] == models.GAP and len(far.asked) == 6 and all(u == 5 and f == 3 for u, f, *_ in far.asked)      # 四段，加上前後各一次
    close = "名稱\t位址\t型別\n線電壓\t0\tFLOAT32\n平均電流\t4\tFLOAT32"
    whole, holes = Meter({i: 0 for i in range(9)}), Meter({0: 0, 1: 0, 4: 0, 5: 0})
    assert models.trial(whole, lambda: None, 1, model(close))["gap"] == models.GAP
    r = models.trial(holes, lambda: None, 1, model(close))                            # 中間的位址不存在，要分開讀
    assert r["gap"] == 0 and all(x["v"] for x in r["pts"])


def test_missing_addresses_do_not_stop_the_rest():
    m = pm5560(off=0)
    del m.mem[3010]
    r = models.trial(m, lambda: None, 1, model())
    assert r["ok"] and [bool(x["v"]) for x in r["pts"]] == [True, False, True, True] and "沒有這個位址" in r["pts"][1]["why"]
    r = models.trial(Meter({}), lambda: None, 1, model())
    assert not r["ok"] and "都不存在" in r["error"] and not r["down"]


def test_no_answer_is_told_apart_from_no_line(monkeypatch):
    m = pm5560(off=0)
    m.fail = [CommError("設備沒有回應", "timeout")]                                     # 偶爾漏一次，再問一次就好
    assert not models.trial(m, lambda: None, 1, model())["error"]
    m.fail = [CommError("設備沒有回應", "timeout")] * 2
    m.asked.clear()
    r = models.trial(m, lambda: None, 1, model())
    assert not r["ok"] and r["error"] == "設備沒有回應" and not r["down"] and len(m.asked) == 2          # 不再一點一點等下去
    m.fail = [CommError("連不到", "connect")]
    m.asked.clear()
    r = models.trial(m, lambda: None, 1, model())
    assert r["down"] and len(m.asked) == 1
    monkeypatch.setattr(models, "READ_S", -1)
    assert "時間到了" in models.trial(pm5560(), lambda: None, 1, model())["error"]


def test_one_word_values_and_a_chosen_point():
    m = model("名稱\t位址\t型別\t單位\t倍率\n線電壓\t10\tUINT16\tV\t0.1\n平均電流\t20\tFLOAT32\tA\t")
    r = models.trial(Meter({9: 5, 10: 3862, 11: 7, 19: 1, **words(20, "f32", "ABCD", 9), 22: 1}), lambda: None, 1, m)
    assert r["near"]["0"] == {"ABCD": [pytest.approx(386.2), True]} and r["near"]["1"]["ABCD"][0] == pytest.approx(.7)       # 一個位址沒有順序的問題
    assert models.trial(Meter({i: 0 for i in range(40)}), lambda: None, 1, m, 1)["at"] == 1
    m = model("名稱\t位址\t型別\n線電壓\t10\tBCD16")
    assert models.trial(Meter({10: 0x3A62}), lambda: None, 1, m)["near"]["0"]["ABCD"] == [None, False]      # 不是 BCD


def test_a_borrowed_connection_stays_open_and_stops_in_time(monkeypatch):
    closed = []
    monkeypatch.setattr(Meter, "close", lambda self: closed.append(self))
    ln = config.parse_lines({"lines": [{"id": "A", "host": "10.0.0.1", "gap_ms": 0}]}, None)[0]
    stop, m = threading.Event(), pm5560(off=0)
    assert models.read_once(ln, 1, model(), None, m, stop)["ok"] and not closed       # 收集正在用的連線不能關
    stop.set()
    m.asked.clear()
    r = models.read_once(ln, 1, model(), None, m, stop)
    assert not r["ok"] and "重新啟動" in r["error"] and not m.asked                     # 正在關閉時不再讀
    monkeypatch.setattr(models, "ModbusTCPClient", lambda *_: m)
    assert models.read_once(ln, 1, model(), None)["ok"] and closed == [m]              # 自己連的，讀完要關


# ---------------------------------------------------------------- 存檔、刪除、匯出、匯入
def test_save_use_change_and_delete(env):  # noqa: F811
    c, app, f = env()
    post = lambda path, **b: c.post(f"/api/wizard/{path}", json=b)
    r = post("model-save", model=model(style=1, order="CDAB")).json()
    assert r["id"] == "m-pm5560" and r["used"] == [] and any(t["name"] == "施耐德 PM5560" for t in r["templates"]) and r["models"][0]["n"] == 4
    assert T.load_dir(f.parent / "templates")["m-pm5560"].points["voltage_ll"].regs[0].address == 3025
    top = c.get("/api/settings").json()["versions"][0]
    assert top["why"] == "新增電表型號「施耐德 PM5560」" and "template" not in str(top["changes"])
    d = post("load").json()
    d["devices"][0]["template"] = "m-pm5560"
    assert post("save", rev=d["rev"], site=d["site"], lines=d["lines"], devices=d["devices"]).status_code == 200
    (m,) = post("load").json()["models"]
    assert m["used"] == ["一號"] and m["easy"] and m["checked"] == ""
    r = post("model-drop", id="m-pm5560", rev=m["rev"])                               # 使用中的不能刪，說明是哪幾台
    assert r.status_code == 400 and "1 台設備正在用" in r.json()["detail"] and "一號" in r.json()["detail"]
    o = post("model-open", id="m-pm5560").json()
    o["m"]["pts"][0]["a"] = "3028"
    assert post("model-save", id=o["id"], rev=o["rev"], model=o["m"]).json()["used"] == ["一號"]
    r = post("model-save", id=o["id"], rev=o["rev"], model=o["m"])                    # 拿舊的來存：剛被別人改過
    assert r.status_code == 400 and "剛被別人改過" in r.json()["detail"]
    d = post("load").json()
    d["devices"][0]["template"] = "dpm-c530"
    post("save", rev=d["rev"], site=d["site"], lines=d["lines"], devices=d["devices"])
    m = post("load").json()["models"][0]
    assert post("model-drop", id=m["id"], rev="舊的").status_code == 400
    r = post("model-drop", id=m["id"], rev=m["rev"]).json()
    assert r["models"] == [] and not (f.parent / "templates" / "m-pm5560.yaml").exists()
    vs = c.get("/api/settings").json()["versions"]
    assert vs[0]["why"] == "刪除電表型號「施耐德 PM5560」"
    v = next(x for x in vs if x["why"].startswith("修改電表型號"))
    assert v["changes"][0]["where"] == "型號 施耐德 PM5560 › 點位 › 平均線電壓 › 位址"
    app.state.wizard.history.restore(v["id"], "甲")              # 設定紀錄可以還原
    assert T.load_dir(f.parent / "templates")["m-pm5560"].points["voltage_ll"].regs[0].address == 3027


@pytest.mark.parametrize("name,why", [("", "請填"), ("　", "請填"), ("台達 DPM-C530", "內建"), ("dpm c530", "內建"), ("C530", "內建"), ("x" * 61, "60"), ("--", "文字"), ("施耐德　pm5560", "已經有")])
def test_names_that_cannot_be_used(env, name, why):  # noqa: F811
    c, _, f = env()
    assert c.post("/api/wizard/model-save", json={"model": model()}).status_code == 200
    r = c.post("/api/wizard/model-save", json={"model": model(name=name)})
    assert r.status_code == 400 and why in r.json()["detail"]
    assert len(list((f.parent / "templates").iterdir())) == 1


def test_names_without_letters_and_similar_names(env):  # noqa: F811
    c, *_ = env()
    ids = [c.post("/api/wizard/model-save", json={"model": model(name=n)}).json()["id"] for n in ("水表", "電表甲", "DPM-C530A", "PM-5560", "PM 5560/A")]
    assert ids == ["m-model", "m-model-2", "m-dpm-c530a", "m-pm-5560", "m-pm-5560-a"]
    tpls = c.app.state.wizard.templates()
    assert intake.model_of("DPM-C530A", tpls) == ("m-dpm-c530a", True)                # 匯入時不再當成 DPM-C530


def test_a_change_that_breaks_the_settings_is_not_saved(env):  # noqa: F811
    c, _, f = env()
    c.post("/api/wizard/model-save", json={"model": model()})
    d = yaml.safe_load(f.read_text(encoding="utf-8"))
    d["devices"][0] |= {"template": "m-pm5560", "only": ["voltage_ll"]}
    f.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    o = c.post("/api/wizard/model-open", json={"id": "m-pm5560"}).json()
    o["m"]["pts"] = o["m"]["pts"][1:]
    was = (f.parent / "templates" / "m-pm5560.yaml").read_text(encoding="utf-8")
    r = c.post("/api/wizard/model-save", json={"id": o["id"], "rev": o["rev"], "model": o["m"]})
    assert r.status_code == 400 and "讀不懂" in r.json()["detail"] and (f.parent / "templates" / "m-pm5560.yaml").read_text(encoding="utf-8") == was


def test_take_a_model_to_another_site(env):  # noqa: F811
    c, _, f = env()
    post = lambda path, **b: c.post(f"/api/wizard/{path}", json=b)
    post("model-save", model=model(style=1, checked="2026-12-29"))
    x = post("model-file", id="m-pm5560").json()
    assert x["name"] == "電表型號_施耐德 PM5560.yaml" and "10.0.0" not in x["text"]
    r = post("model-take", text=x["text"]).json()
    assert r["same"] == "施耐德 PM5560" and "id" not in r                               # 同名的先問，不直接蓋掉
    assert post("model-take", text=x["text"].replace("3026", "3028").replace("3025", "3027"), over=True).json()["id"] == "m-pm5560"
    assert post("model-open", id="m-pm5560").json()["m"]["pts"][0]["a"] == "3028"
    two = post("model-take", text=x["text"].replace("施耐德 PM5560", "施耐德 PM5561") + "secret: 不認得的\n").json()
    assert two["id"] == "m-pm5561" and "secret" not in (f.parent / "templates" / "m-pm5561.yaml").read_text(encoding="utf-8")
    odd = post("model-save", model=model(name='甲/乙:"丙"')).json()["id"]
    assert post("model-file", id=odd).json()["name"] == "電表型號_甲_乙__丙_.yaml"        # 檔名不能用的字換掉
    ma = (T.BUILTIN_DIR / "dpm_ma3222.yaml").read_text(encoding="utf-8").replace("name: ", "name: 改過的")
    r = post("model-take", text=ma).json()                                           # 多迴路的可以匯入、匯出，不能在畫面上改
    m = next(m for m in r["models"] if m["id"] == r["id"])
    assert m["channels"] == 24 and not m["easy"] and r["id"] != "dpm-ma3222"
    assert post("model-open", id=r["id"]).status_code == 400
    config.load(f)


@pytest.mark.parametrize("text,why", [("", "不是電表型號檔"), ("a: [", "不是電表型號檔"), ("site: {name: x}\nlines: []", "不是電表型號檔"), ("- 1", "不是電表型號檔"), ("points: 5", "不是電表型號檔"), ("a: &a [1]\nb: *a\npoints: {pf: {address: 1, type: f32}}", "不是電表型號檔"),
                                      ("name: 甲\npoints: {pf: {address: 99999, type: f32}}", "0～65535"), ("name: 甲\npoints: {怪: {address: 1, type: f32}}", "沒有這個量測代號"), ("name: 甲\nprotocol: mqtt\npoints: {pf: {topic: a}}", "只能匯入 Modbus"),
                                      ("name: 台達 DPM-C530\npoints: {pf: {address: 1, type: f32}}", "內建"), ("name: 甲\nchannels: {count: 3, group_size: 3, groups: [0], points: {pf: {offset: 1}}}", "不是電表型號檔"), ("x" * 300_001, "太")])
def test_files_that_are_not_models(env, text, why):  # noqa: F811
    c, _, f = env()
    r = c.post("/api/wizard/model-take", json={"text": text})
    assert r.status_code in (400, 422) and (r.status_code == 422 or why in r.json()["detail"])
    assert not (f.parent / "templates").exists()


def test_only_people_who_may_change_settings(env):  # noqa: F811
    c, *_ = env(("10.0.0.5", 5), "10.0.0.2")
    for path, body in (("model-paste", {"text": "x"}), ("model-check", {"model": {}}), ("model-read", {"line": {}, "unit": 1, "model": {}}), ("model-save", {"model": model()}), ("model-open", {"id": "x"}), ("model-drop", {"id": "x"}), ("model-file", {"id": "x"}), ("model-take", {"text": "x"})):
        assert c.post(f"/api/wizard/{path}", json=body).status_code == 403, path


# ---------------------------------------------------------------- 不和收集互搶
def test_trial_waits_its_turn_on_a_busy_line(env):  # noqa: F811
    c, app, f = env()
    s = config.load(f)
    ln = s.lines[0]
    inside, clash = [], []

    class Slow(Meter):
        def read(self, *a):
            if inside:
                clash.append(a)
            inside.append(1)
            self.asked.append(a)
            time.sleep(.01)
            inside.pop()
            return [0] * a[3]
    meter = Slow({})
    ln.gap_ms = 0
    w = LineWorker(ln, [d for d in s.devices if d.line is ln], lambda *_: None, meter)
    app.state.wizard.collector.workers.append(w)
    w.start()
    try:
        r = c.post("/api/wizard/model-read", json={"line": {"id": "A", "host": "10.0.0.1"}, "unit": 9, "model": model()})
        assert r.status_code == 200 and r.json()["ok"], r.text
        assert not clash and {1, 9} <= {a[0] for a in meter.asked}                    # 用同一條連線，收集也照常
    finally:
        w.stop()
        w.join(5)


def test_trial_does_not_reach_this_computer(env):  # noqa: F811
    c, *_ = env(("10.0.0.5", 5), "10.0.0.2")
    code = c.app.state.wizard.code
    r = c.post("/api/wizard/model-read", json={"code": code, "line": {"id": "new", "host": "127.0.0.1"}, "unit": 1, "model": model()})
    assert r.status_code == 400 and "不是電表" in r.json()["detail"]
