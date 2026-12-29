"""點位匯入：讀檔、核對、加入。每一列都要有交代，沒有一列無聲消失；原本的設備不會被改壞。"""
import base64
import csv
import io
import json
import time
from urllib.parse import unquote

import openpyxl
import pytest
from test_wizard import env  # noqa: F401

from meter_ems import config, importers, intake, intake_file
from meter_ems import templates as T
from meter_ems.intake import NAMES, SHEETS, STYLES, UNSURE

TPL = T.load_dir(T.BUILTIN_DIR)
M = "Modbus（閘道器或網路電表）"
EMPTY = {"site": {}, "lines": [], "devices": [], "nodes": []}


def row(s, n=2, **v):
    return {"s": s, "n": n, "v": {k: str(x) for k, x in v.items()}}


GW = row("line", 連線名稱="閘道", 通訊格式=M, **{"IP 位址或網址": "10.0.0.1"})


def meter(n=2, **v):
    return row("meter", n, **{"連線": "閘道", "站號": 1, "型號": "台達 DPM-C530", "迴路名稱": f"表{n}", **v})


def reg(n=2, **v):
    return row("point", n, **{"連線": "閘道", "站號或設備 IP": 9, "設備名稱": "水表", "量測項目": "累積水量", "單位": "m³", "點位位址": "0", "位址寫法": STYLES[0], "資料型別": "浮點數 32 位元", "字組順序": "ABCD（一般）", **v})


def check(rows, now=EMPTY):
    r = intake.check(rows, now, TPL)
    assert len(r["rows"]) == len(rows) == r["count"]["all"] == sum(r["count"][k] for k in ("ok", "warn", "err", "have"))
    return r


def said(r, i=-1):
    return "；".join(x["msg"] for x in r["rows"][i]["issues"])


def add(rows, now=EMPTY):
    return intake.Check(rows, now, TPL).apply()


def parse(x):
    lines = [{**ln, "host": ln.get("host") or ("http://10.9.9.9" if ln["protocol"] == "rest" else "" if ln["protocol"] in ("bacnet-ip", "snmp") else "10.9.9.9")} for ln in x["lines"]]
    return config.parse(json.loads(json.dumps({"site": {"name": "x"}, "lines": lines, "devices": x["devices"], "nodes": x["nodes"]})))


def xlsx(**sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
    return wb


def raw(wb):
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def read(data, name="a.xlsx", lines=(), ask=None):
    return intake_file.read(name, data, list(lines), ask)


# ---------------------------------------------------------------- 範本
def test_template_is_accepted_without_changes():
    """範例的每一列都能直接匯入，也真的讀得懂；匯出再匯入，每一列都是「沒有變更」。"""
    rows = intake_file.example_rows()
    r = check(rows)
    assert r["count"]["ok"] == len(rows)
    now = add(rows)
    s = parse(now)
    by = {c.name: c for c in s.circuits}
    assert by["大樓總表"].role == "main" and by["1F 空調箱"].parent == "board-1" and [c["three_phase"] for c in now["devices"][1]["circuits"]] == [False, True]
    w = by["自來水總表"].points["water_m3"].regs[0]
    assert (w.address, w.type, w.function) == (0, "u32", 3) and by["冰水主機 1"].points["water_supply_c"].regs[0].address == 0x100
    out = intake.Now(now, TPL)
    assert len(out.rows) == len(rows) and not out.left
    again = read(intake_file.book(TPL, out.rows), lines=now["lines"])
    r = check(again["rows"], now)
    assert r["count"]["have"] == len(rows) and not any(x["diff"] for x in r["rows"]) and not again["notes"]
    same = add(again["rows"], now)
    assert {k: same[k] for k in EMPTY} == {k: now[k] for k in EMPTY}


def test_template_workbook():
    wb = openpyxl.load_workbook(io.BytesIO(intake_file.book(TPL)))
    assert wb.sheetnames == ["案場", "說明", "1 連線", "2 電表", "3 其他點位", "配電盤", "範例", "選單"]
    for s, title in SHEETS.items():
        ws = wb[title]
        head = [c.value for c in ws[1]]
        assert [h.rstrip("＊") for h in head] == NAMES[s] and [h.endswith("＊") for h in head] == [bool(f[1]) for f in intake.FIELDS[s]]
        assert ws.freeze_panes
    dv = {tuple(str(d.sqref).split(":"))[0]: d for d in wb["3 其他點位"].data_validations.dataValidation}
    q = dv["E2"]
    assert q.type == "list" and q.errorStyle == "warning" and q.promptTitle == "量測項目"                 # 只警告，不禁止
    col = q.formula1.split("$")[1]
    assert set(intake.QNAMES) == {c.value for c in wb["選單"][col][1:] if c.value}
    assert wb["3 其他點位"]["G500"].number_format == "@" and wb["選單"].protection.sheet
    assert wb["2 電表"].conditional_formatting
    with pytest.raises(T.ConfigError, match="沒有可以匯入的列"):
        read(intake_file.book(TPL))                 # 空白範本要說清楚，不是默默成功


@pytest.mark.parametrize("kind", intake_file.ONLY)
def test_template_for_one_protocol(kind):
    """只有一種通訊格式的範本：欄位比較少，填好以後和通用範本匯入的結果相同。"""
    rows = [r for s in SHEETS for r in ({"s": s, "n": 2, "v": {k: intake.plain(x) for k, x in v.items()}} for v in intake_file._examples(s, kind)) if s not in ("site", "board")]
    rows = [{**r, "v": {k: x for k, x in r["v"].items() if k not in ("上層", "備註")}} for r in rows]
    assert {r["s"] for r in rows} == ({"line", "meter", "point"} if kind == "modbus-tcp" else {"line", "point"})
    wb = openpyxl.load_workbook(io.BytesIO(intake_file.book(TPL, only=kind)))
    assert ("2 電表" in wb.sheetnames) == (kind == "modbus-tcp") and [x.value for x in wb["選單"]["A"]][1:] == [n for n, x in intake.PROTO.items() if x[0] == kind] + [None] * (wb["選單"].max_row - 1 - sum(x[0] == kind for x in intake.PROTO.values()))
    for s in ("line", "meter", "point"):
        if SHEETS[s] not in wb.sheetnames:
            continue
        ws = wb[SHEETS[s]]
        head = [c.value.rstrip("＊") for c in ws[1]]
        for i, r in enumerate([r for r in rows if r["s"] == s], 2):
            assert set(r["v"]) <= set(head), "範例用到的欄位，範本裡都要有"
            for f, x in r["v"].items():
                ws.cell(i, head.index(f) + 1).value = x
        assert all(f in head for f, must, *_ in intake.FIELDS[s] if must)
        star = {c.value.rstrip("＊") for c in ws[1] if c.value.endswith("＊")}
        for r in [r for r in rows if r["s"] == s][:1]:             # 標「＊」的少填一格，匯入時一定有話說
            for f in star:
                less = [{**x, "v": {k: y for k, y in x["v"].items() if k != f}} if x is r else x for x in rows]
                assert check(less)["rows"][rows.index(r)]["st"] in ("err", "warn"), (s, f)
    got = read(raw(wb))
    assert "map" not in got and got["notes"] == [] and check(got["rows"])["count"]["ok"] == len(rows)
    same = check(read(intake_file.book(TPL, rows))["rows"])
    assert add(got["rows"]) == add(read(intake_file.book(TPL, rows))["rows"]) and same["count"]["ok"] == len(rows)
    text = [c.value for r in wb["說明"] for c in r if c.value]
    assert intake_file.ONLY[kind][0] in text[0] and [x for x in text if x in ("1", "2", "3", "4")] == (["1", "2", "3", "4"] if kind == "modbus-tcp" else ["1", "2", "3"])


def test_menus_come_from_the_program():
    o = check([GW])["opts"]
    assert set(o["單位"]["水流量"]) == {u.name for u in intake.units.UNITS[intake.QUANTITIES["flow_lpm"].dim].values()}
    assert o["型號"] == [t.name for t in TPL.values() if t.protocol == "modbus-tcp"]


# ---------------------------------------------------------------- 示範檔（故意有錯）
def demo():
    p = intake_file.EXAMPLE
    c530, ma = "台達 DPM-C530", "台達 DPM-MA3222（多迴路）"
    head = lambda s: NAMES[s]
    line = [[x.get(f) for f in head("line")] for x in p["line"]]
    mt = [("B1 閘道器", 1, c530, "大樓總表"), ("B1 閘道器", 2, ma, "1F 照明", 1), ("B1 閘道器", 2, ma, "1F 插座", 2), ("B1 閘道器", 2, ma, "1F 走廊照明"), ("B1 閘道器", None, c530, "2F 空調箱"),
          ("B1 閘道器", 4, "施耐德 PM5560", "冰水主機 1"), ("B1 閘道器", 5, "施耐德 PM5560", "冰水主機 2"), ("B1 閘道氣", 6, c530, "電梯"), ("B1 閘道器", 7, "宇田 eYc THS307 溫濕度計", "機房溫濕度")]
    x = lambda **v: [v.get(f) for f in head("point")]
    hexa = dict(連線="B1 閘道器", 位址寫法=STYLES[3], 功能碼="3（最常見）")
    flow = dict(量測項目="水流量", 單位="GPM", 點位位址="0x0104", 資料型別="浮點數 32 位元", 字組順序="ABCD（一般）")
    pts = [[v.get(f) for f in head("point")] for v in (*p["point"][:3], *p["point"][4:])]
    pts[3:3] = [x(**hexa, **flow, **{"站號或設備 IP": 12, "設備名稱": "冰水主機 1"}), x(**hexa, **flow, **{"站號或設備 IP": 13, "設備名稱": "冰水主機 2"}),
                x(**hexa, 量測項目="冷凍能力", 單位="psi", 點位位址="0x0102", 資料型別="整數 16 位元（含負數）", **{"站號或設備 IP": 13, "設備名稱": "冰水主機 2"}),
                x(連線="B1 閘道器", 量測項目="瓦斯量", 單位="m³", 點位位址="100", 位址寫法=STYLES[1], 資料型別="整數 32 位元（不含負數）", 字組順序=UNSURE, **{"站號或設備 IP": 14, "設備名稱": "瓦斯表"})]
    return raw(xlsx(**{"1 連線": [head("line"), *line], "2 電表": [head("meter"), *mt], "3 其他點位": [head("point"), *pts], "範例": [head("line"), ["不要匯入", M]]}))


HAVE = {"site": {"name": "x"}, "nodes": [], "lines": [{"id": "GW1", "name": "B1 閘道器", "protocol": "modbus-tcp", "host": "192.168.1.10", "port": 502, "interval_s": 60}],
        "devices": [{"id": "GW1-1", "name": "大樓總表", "line": "GW1", "unit": 1, "template": "dpm-c530", "role": "main"}, {"id": "GW1-7", "name": "機房溫濕度", "line": "GW1", "unit": 7, "template": "eyc-ths307"}]}


def test_demo_file_counts():
    """任務單的示範檔：30 列。範例頁寫 19 可以、2 已有，這裡是 18 和 3：兩台既有電表所在的連線也算已經有了。"""
    got = read(demo(), lines=HAVE["lines"])["rows"]
    r = check(got, HAVE)
    assert r["count"] == {"all": 30, "ok": 18, "warn": 3, "err": 6, "have": 3}
    text = [said(r, i) for i in range(30)]
    for word in ("要填是第幾迴路", "「站號」是空的", "還不認得「施耐德 PM5560」", "是不是「B1 閘道器」", "「psi」不能用在「冷凍能力」", "先當成美制", "不確定"):
        assert any(word in t for t in text), word
    key = [x["key"] for y in r["rows"] for x in y["issues"] if "PM5560" in x["msg"]]
    assert len(key) == 2 and key[0] == key[1]       # 同一個型號一次改完
    now = add(got, HAVE)
    parse(now)
    assert now["added"] == {"line": 6, "meter": 2, "point": 13} and now["devices"][:2] == HAVE["devices"]


# ---------------------------------------------------------------- 讀檔
def test_nothing_disappears_from_the_old_table(tmp_path):
    """舊對照表：轉得進去的和指令的結果相同；沒有站號、型號不認得的列也要列出來。"""
    text = ("轉換器編號,站號,通訊埠(Port),轉換器IP位址,電表型號,型式,迴路名稱,樓層,多迴路通道,CT輸入,錶箱編號\nGW-01,5,Port 2,10.0.0.1,DPM-C530,,照明,1F,,,EMS1\nGW-01,6,Port 2,,沒聽過,,插座,,,,\nGW-01,,Port 2,,DPM-C530,,忘了站號,,,,\n"
            "GW-01,7,Port 1,10.0.0.1,DPM-MA3222,,泵,B1,36-1,A4,EMS2\nGW-01,7,Port 1,10.0.0.1,DPM-MA3222,,燈,B1,36-2,,EMS2\n")
    f = tmp_path / "a.csv"
    f.write_bytes(text.encode("cp950"))
    want, _ = importers.site_from_table(f, "x")
    got = read(f.read_bytes(), "a.csv")
    rows = got["rows"]
    r = check(rows)
    assert (len(rows), r["count"]["err"]) == (7, 2) and "沒聽過" in said(r, 3) and "站號" in said(r, 4)
    now = add(rows)
    assert [(x["id"], x["host"], x["port"], x["name"]) for x in now["lines"]] == [(x["id"], x["host"], x["port"], x["name"]) for x in want["lines"]]
    a, b = config.parse(want), parse(now)
    keys = ("id", "name", "category", "area", "points")
    assert [[getattr(c, k) for k in keys] for c in a.circuits] == [[getattr(c, k) for k in keys] for c in b.circuits]


@pytest.mark.parametrize("enc", ["utf-8", "utf-8-sig", "cp950", "utf-16"])
@pytest.mark.parametrize("sep", [",", "\t"])
def test_csv_encodings(enc, sep):
    head, vals = intake_file.flat_csv("meter").decode("utf-8-sig").strip().split(","), {"連線": "閘道", "IP 位址或網址": "10.0.0.1", "站號": "1.0", "型號": "DPM-C530", "迴路名稱": "冷卻水塔"}
    got = read((sep.join(head) + "\r\n" + sep.join(vals.get(h.rstrip("＊"), "") for h in head) + "\r\n").encode(enc), "表.csv")
    assert [x["s"] for x in got["rows"]] == ["line", "meter"] and got["rows"][0]["auto"]
    assert check(got["rows"])["count"]["ok"] == 2 and add(got["rows"])["devices"][0]["unit"] == 1


def test_flat_csv_for_points():
    head = [h.rstrip("＊") for h in intake_file.flat_csv("point").decode("utf-8-sig").strip().split(",")]
    v = {"連線": "雲端", "通訊格式": "MQTT", "IP 位址或網址": "10.0.0.3", "設備名稱": "水塔", "量測項目": "水位（%）", "單位": "%", "點位位址": "roof/tank"}
    b = io.StringIO()
    csv.writer(b).writerows([head, [v.get(h, "") for h in head]])
    now = add(read(b.getvalue().encode(), "a.csv")["rows"])
    assert now["lines"][0]["protocol"] == "mqtt" and parse(now).circuits[0].points["water_level_pct"].regs[0].topic == "roof/tank"


def test_messy_workbook():
    """站號是 1.0、合併儲存格、中間空白列、重複標題、多的欄位、隱藏工作表、前面有說明文字。"""
    wb = xlsx(**{"1 連線": [["連線名稱＊", "通訊格式＊", "IP 位址或網址"], ["閘道", M, "10.0.0.1"]],
                 "2 電表": [["公司抬頭"], [], ["連線＊", "站號＊", "型號＊", "迴路名稱＊", "迴路名稱", "保管人"], ["閘道", 1.0, "DPM-C530", "甲", "別的", "某人"], [], [None, 2, "DPM-C530", "乙"], [None, 3.0, "DPM-C530", "丙"]],
                 "藏起來": [["連線", "站號"], ["閘道", 99]]})
    wb["2 電表"].merge_cells("A4:A7")
    wb["藏起來"].sheet_state = "hidden"
    got = read(raw(wb))
    assert [(x["n"], x["v"].get("連線"), x["v"]["站號"], x["v"]["迴路名稱"]) for x in got["rows"][1:]] == [(4, "閘道", "1", "甲"), (6, "閘道", "2", "乙"), (7, "閘道", "3", "丙")]
    text = "；".join(got["notes"])
    assert "「藏起來」是隱藏的" in text and "保管人" in text and "兩個「迴路名稱」" in text
    assert check(got["rows"])["count"]["ok"] == 4


@pytest.mark.parametrize("name,data,word", [
    ("a.xls", b"x", "另存新檔"), ("a.numbers", b"x", "輸出至"), ("a.pdf", b"x", ".xlsx 或 .csv"), ("a.xlsx", b"PK bad", "打不開"), ("a.xlsx", b"", "空的"), ("a.csv", b"\xff\x00\x81", "編碼"), ("a.csv", b"x" * 5_000_001, "5 MB")])
def test_files_it_cannot_read(name, data, word):
    with pytest.raises(T.ConfigError, match=word):
        read(data, name)


def test_limits(monkeypatch):
    data = raw(xlsx(**{"2 電表": [NAMES["meter"], *[["閘道", i, "DPM-C530", "x"] for i in range(60)]]}))
    monkeypatch.setattr(intake_file, "MAX_ROWS", 20)
    with pytest.raises(T.ConfigError, match="20 列"):
        read(data)
    many = ([str(i)] for i in range(3000))              # 超過就停，不會先把整份讀完。只用有限的列數，上限壞掉時才不會吃光記憶體
    with pytest.raises(T.ConfigError, match="20 列"):
        intake_file._trim(many)
    assert int(next(many)[0]) < 100
    monkeypatch.setattr(intake_file, "MAX_UNZIP", 1000)
    with pytest.raises(T.ConfigError, match="太大"):
        read(data)


def test_other_peoples_tables():
    """欄名不同的表格：先猜、讓人改，再照選好的對法讀。寫「閘道器」不會整份拒絕。"""
    data = raw(xlsx(**{"封面": [["某某大樓"]], "清單": [["製表"], ["閘道器", "IP", "Slave ID", "電表型號", "名稱", "樓層", "採購單號"], ["GW1", "10.0.0.8", 3, "DPM-C530", "泵", "B1", "X1"], ["GW1", "10.0.0.8", 4, "DPM-C530A", "燈", "B1", "X2"]]}))
    m = read(data)["map"]
    assert (m["sheets"][m["sheet"]], m["row"], m["s"], m["count"]) == ("清單", 2, "meter", 2)
    at = {c["name"]: c["field"] for c in m["cols"]}
    assert at == {"閘道器": "連線", "IP": "IP 位址或網址", "Slave ID": "站號", "電表型號": "型號", "名稱": "迴路名稱", "樓層": "位置", "採購單號": ""} and m["cols"][2]["sample"] == ["3", "4"]
    ask = {"sheet": m["sheet"], "row": 2, "s": "meter", "cols": {str(c["i"]): c["field"] for c in m["cols"]}}
    got = read(data, ask=ask)
    assert "採購單號" in got["notes"][0] and [x["s"] for x in got["rows"]] == ["line", "meter", "meter"] and got["rows"][0]["v"]["IP 位址或網址"] == "10.0.0.8"
    r = check(got["rows"])
    assert (r["count"]["ok"], r["count"]["warn"]) == (2, 1)
    assert read(data, ask={"sheet": 0, "s": "line"})["map"]["sheet"] == 0
    with pytest.raises(T.ConfigError, match="選了兩次"):
        read(data, ask={**ask, "cols": {"0": "連線", "1": "連線"}})


def test_a_table_without_addresses_is_not_a_line_table():
    assert read(raw(xlsx(表=[["連線名稱", "連接埠", "備註"], ["A", 502, "x"]])))["map"]["count"] == 1


def test_other_peoples_point_table():
    """六位數的位址、項目名稱和我們不同、字組順序寫「待確認」、整個迴路共用一個點名。"""
    rows = [["迴路代號", "迴路名稱", "項目", "連線代號", "站號", "Modbus 位址", "功能碼", "資料型別", "字組順序", "單位"],
            ["CH-1", "主機", "冰水出水溫度", "G1", 13, "406001", 3, "FLOAT32", "待確認", "℃"], ["CH-1", "主機", "冰水出水流量", "G1", 13, "406003", 3, "FLOAT32", "CDAB", "LPM"], ["CH-1", "主機", "累積反向電能", "G1", 13, "406005", 3, "UINT32", "ABCD", "kWh"]]
    data = raw(xlsx(表=rows))
    m = read(data)["map"]
    assert m["s"] == "point"
    got = read(data, ask={"sheet": 0, "row": 1, "s": "point", "cols": {str(c["i"]): c["field"] for c in m["cols"]}})
    r = check(got["rows"])
    assert r["count"]["err"] == 0 and any("五位數" in t for t in got["notes"])
    c = parse(add(got["rows"])).circuits[0]
    assert {q: (p.regs[0].address, p.regs[0].type, p.regs[0].order) for q, p in c.points.items()} == {"water_supply_c": (6000, "f32", "ABCD"), "flow_lpm": (6002, "f32", "CDAB"), "energy_rev_kwh": (6004, "u32", "ABCD")} and c.tag == "CH-1"


def test_scan_files():
    """bacnet-scan、opcua-scan、snmp-scan 的檔案直接匯入；沒有填迴路名稱的要說有幾列。"""
    from meter_ems import bacnet, opcua, snmp
    def text(cols, *rows):
        b = io.StringIO()
        csv.writer(b).writerows([cols, *rows])
        return b.getvalue().encode("utf-8-sig")
    b = text(bacnet.COLUMNS, ["10.0.0.5", 7, "AHU", "analog-input,3", "SAT", 55, "degrees-fahrenheit", "supply_air_c", "空調箱", "空調", "3F"], ["10.0.0.5", 7, "AHU", "analog-input,4", "x", 1, "", "", "", "", ""])
    got = read(b, "bacnet.csv")
    assert "1 列沒有填「迴路名稱」" in got["notes"][0]
    now = add(got["rows"])
    c = parse(now).circuits[0]
    assert (c.name, now["devices"][0]["circuits"][0]["points"]) == ("空調箱", {"supply_air_c": {"object": "analog-input,3", "unit": "f"}})
    now = add(read(text(opcua.COLUMNS, ["ns=2;s=a", "a", "a", 1, "power_kw", "主機", "空調", "B1", "0.001"]), "o.csv")["rows"])
    assert now["devices"][0]["circuits"][0]["points"] == {"power_kw": {"node": "ns=2;s=a", "scale": 0.001}}
    now = add(read(text(snmp.COLUMNS, ["10.0.0.6", "UPS", "1.3.6.1.2.1.33", "x", 1, "W", "0.1", "w", "power_kw", "UPS", "", ""]), "s.csv")["rows"])
    assert now["devices"][0]["circuits"][0]["points"] == {"power_kw": {"oid": "1.3.6.1.2.1.33", "scale": 0.1, "unit": "w"}}


# ---------------------------------------------------------------- 檢查
@pytest.mark.parametrize("at,style,fn,want", [
    ("40001", STYLES[2], "", (0, 3)), ("30011", STYLES[2], "", (10, 4)), ("400001", STYLES[2], "", (0, 3)), ("10001", STYLES[2], "", (0, 2)), ("00001", STYLES[2], "", (0, 1)), ("0", STYLES[0], "", (0, 3)), ("1", STYLES[1], "", (0, 3)),
    ("0x0100", STYLES[3], "4（輸入暫存器）", (256, 4)), ("100", STYLES[3], "", (256, 3)), ("1FH", STYLES[3], "", (31, 3)), ("40001.0", STYLES[2], "", (0, 3)), ("0x10", STYLES[0], "", (16, 3))])
def test_addresses(at, style, fn, want):
    p = parse(add([GW, reg(點位位址=at, 位址寫法=style, 功能碼=fn, 量測項目="運轉狀態", 單位="")] if want[1] < 3 else [GW, reg(點位位址=at, 位址寫法=style, 功能碼=fn)])).circuits[0].points
    x = next(iter(p.values())).regs[0]
    assert (x.address, x.function) == want and (x.type == "bit") == (want[1] < 3)


@pytest.mark.parametrize("at,style,extra,word", [
    ("0", STYLES[1], {}, "對不起來"), ("99999", STYLES[2], {}, "對不起來"), ("70000", STYLES[0], {}, "對不起來"), ("xyz", STYLES[3], {}, "對不起來"), ("5", "", {}, "從 0 還是 1"), ("40001", STYLES[2], {"功能碼": "4（輸入暫存器）"}, "功能碼 3")])
def test_wrong_addresses(at, style, extra, word):
    r = check([GW, reg(點位位址=at, 位址寫法=style, **extra)])
    assert r["rows"][1]["st"] == "err" and word in said(r)


P = {   # 通訊格式：(連線, 點位, 缺了就要有錯的欄位)
    "BACnet/IP": ({}, {"站號或設備 IP": "10.0.0.5", "點位位址": "analog-input:3"}, "站號或設備 IP"),
    "OPC UA": ({"IP 位址或網址": "10.0.0.2"}, {"點位位址": "ns=2;s=A.kW"}, "點位位址"),
    "MQTT": ({"IP 位址或網址": "10.0.0.3"}, {"點位位址": "a/b", "內容裡的欄位": "x.y"}, "點位位址"),
    "SNMP": ({}, {"站號或設備 IP": "10.0.0.6", "點位位址": "1.3.6.1.2.1.33"}, "站號或設備 IP"),
    "REST API": ({"IP 位址或網址": "http://10.0.0.4/api"}, {"點位位址": "inv", "內容裡的欄位": "p"}, "內容裡的欄位"),
    "資料庫（SQL Server）": ({"IP 位址或網址": "10.0.0.7", "資料庫名稱": "S"}, {"點位位址": "select tag, v from t", "內容裡的欄位": "v", "篩選條件": "tag=A"}, "內容裡的欄位"),
    "資料庫（PostgreSQL）": ({"IP 位址或網址": "10.0.0.7", "資料庫名稱": "S"}, {"點位位址": "select v from t", "內容裡的欄位": "v"}, "內容裡的欄位"),
    "資料庫（MySQL／MariaDB）": ({"IP 位址或網址": "10.0.0.7", "資料庫名稱": "S"}, {"點位位址": "select v from t", "內容裡的欄位": "v"}, "內容裡的欄位"),
    M: ({"IP 位址或網址": "10.0.0.1"}, {"站號或設備 IP": 5, "點位位址": "40001", "位址寫法": STYLES[2], "資料型別": "FLOAT32", "字組順序": "CDAB"}, "站號或設備 IP"),
}


@pytest.mark.parametrize("kind", P)
def test_every_protocol(kind):
    line, pt, must = P[kind]
    rows = [row("line", 連線名稱="線", 通訊格式=kind, **line), row("point", 連線="線", 設備名稱="機", 量測項目="有效功率", 單位="W", 倍率="0.1", **pt)]
    assert check(rows)["count"]["ok"] == 2
    now = add(rows)
    s = parse(now)
    x = s.circuits[0].points["power_kw"]
    assert s.devices[0].line.protocol == intake.PROTO[kind][0] and x.regs[0].scale * x.k == pytest.approx(0.0001)
    assert not any(x["diff"] for x in check(read(intake_file.book(TPL, intake.Now(now, TPL).rows), lines=now["lines"])["rows"], now)["rows"])
    for f in (must, "點位位址", "量測項目", "單位"):
        bad = [rows[0], {**rows[1], "v": {k: v for k, v in rows[1]["v"].items() if k != f}}]
        r = check(bad)
        assert r["rows"][1]["st"] == "err" and any(x["f"] == f for x in r["rows"][1]["issues"]), f


@pytest.mark.parametrize("kind,change,word", [
    ("資料庫（SQL Server）", {"點位位址": "delete from t"}, "SELECT"), ("資料庫（SQL Server）", {"點位位址": "select 1; drop table t"}, ""), ("資料庫（SQL Server）", {"篩選條件": "tag"}, "欄位=值"), ("MQTT", {"點位位址": "a/#"}, "不能用 #"), ("REST API", {"點位位址": "http://x/y"}, "只填網址後面"),
    ("BACnet/IP", {"站號或設備 IP": "12"}, "不是 IP"), ("BACnet/IP", {"點位位址": "AI3"}, "analog-input:3"), ("SNMP", {"點位位址": "abc"}, "OID"), ("OPC UA", {"點位位址": "A.kW"}, "ns=2"), (M, {"資料型別": "FLOAT99"}, "不在選單"), (M, {"倍率": "0"}, "不能是 0"), (M, {"站號或設備 IP": "300"}, "1 到 247")])
def test_what_is_wrong_is_explained(kind, change, word):
    line, pt, _ = P[kind]
    r = check([row("line", 連線名稱="線", 通訊格式=kind, **line), row("point", 連線="線", 設備名稱="機", 量測項目="有效功率", 單位="W", **{**pt, **change})])
    assert r["rows"][1]["st"] == "err" and word in said(r)


def test_models():
    r = check([GW, meter(型號="DPM-C530A"), meter(3, 站號=2, 型號="dpm-c530"), meter(4, 站號=3, 型號="PM5560"), meter(5, 站號=4, 型號="台達DPM－C530")])
    assert [x["st"] for x in r["rows"]] == ["ok", "warn", "ok", "err", "ok"]
    x = r["rows"][1]["issues"][0]
    assert x["need"] and x["guess"] == "台達 DPM-C530" and "DPM-C530A" in x["msg"]


def test_units():
    r = check([GW, reg(2, 量測項目="水流量", 單位="GPM"), reg(3, 量測項目="水流量", 單位="LPS", 迴路名稱="b"), reg(4, 單位="加侖", 迴路名稱="c"), reg(5, 單位="噸", 迴路名稱="d"), reg(6, 單位="kW", 迴路名稱="e")])
    assert [x["st"] for x in r["rows"]] == ["ok", "warn", "ok", "warn", "ok", "err"]
    assert "美制" in said(r, 1) and "LPM" in r["rows"][2]["note"] and r["rows"][1]["issues"][0]["guess"] in r["opts"]["單位"]["水流量"]


def test_duplicates_and_conflicts():
    r = check([GW, meter(2), meter(3), meter(4, 站號=2, 點名="A-1"), meter(5, 站號=3, 點名="a-1"), reg(2, **{"站號或設備 IP": 1}), row("line", 3, 連線名稱="另一條", 通訊格式=M, **{"IP 位址或網址": "10.0.0.1"})])
    assert [x["st"] for x in r["rows"]] == ["ok", "ok", "err", "ok", "err", "err", "err"]
    assert "站號相同" in said(r, 2) and "點名「a-1」重複" in said(r, 4) and "2 電表" in said(r, 5) and "同一個埠" in said(r, 6)


def test_one_unit_is_one_meter():
    ma = "台達 DPM-MA3222（多迴路）"
    r = check([GW, meter(2, 型號=ma, 第幾迴路=1), meter(3)])
    assert r["rows"][2]["st"] == "err" and "同一個站號只能是一種電表" in said(r)
    now = add([GW, meter(2), meter(3, 站號=2, 點名="P-2"), reg(4)])
    r = check([meter(2, 型號=ma, 第幾迴路=1), meter(3, 站號=9)], now)
    assert "不能直接互換" in said(r, 0) and "逐點填的設備" in said(r, 1)
    assert "已經是" in said(check([meter(3, 點名="P-2")], now))


def test_lines_must_be_right_first():
    """連線不對時，用到它的列也要說清楚，不能照樣加入。"""
    r = check([row("line", 連線名稱="閘道", 通訊格式=M, 連接埠=99999, **{"IP 位址或網址": "10.0.0.1"}), meter()])
    assert [x["st"] for x in r["rows"]] == ["err", "err"] and "第 2 列" in said(r) and add([row("line", 連線名稱="閘道", 通訊格式="沒聽過"), meter()])["devices"] == []
    assert "3 其他點位" in said(check([row("line", 連線名稱="閘道", 通訊格式="BACnet/IP"), meter()]))
    db = row("line", 連線名稱="庫", 通訊格式="資料庫（SQL Server）", **{"IP 位址或網址": "10.0.0.7"})
    assert "要填資料庫名稱" in said(check([db]))
    lite = row("line", 連線名稱="檔", 通訊格式="資料庫（SQLite 檔案）", 資料庫名稱="a.db")
    assert check([lite])["count"]["ok"] == 1 and intake.check([lite], EMPTY, TPL, False)["count"]["err"] == 1


def test_point_names_and_places():
    """點位的點名不能重複、不能悄悄換到別台；同一個迴路寫了兩種位置，用先寫的並且說出來。"""
    r = check([GW, reg(2, 點名="W.V"), reg(3, 迴路名稱="b", 點名="w.v"), reg(4, 迴路名稱="c", 位置="B1"), reg(5, 迴路名稱="c", 量測項目="水流量", 單位="LPM", 位置="B2")])
    assert [x["st"] for x in r["rows"]] == ["ok", "ok", "err", "ok", "warn"] and "重複" in said(r, 2) and "用第 4 列的「B1」" in said(r)
    now = add([GW, reg(2, 點名="W.V")])
    r = check([reg(2, 點名="W.V", **{"站號或設備 IP": 8})], now)
    assert r["rows"][0]["st"] == "err" and "要換位址" in said(r)


@pytest.mark.parametrize("name,q", [("累積反向電能", "energy_rev_kwh"), ("反向有效電度", "energy_rev_kwh"), ("總有效電度", "energy_kwh"), ("無效電度", "energy_kvarh")])
def test_names_people_use_for_energy(name, q):
    assert intake.guess(name, "kvarh" if q == "energy_kvarh" else "kWh") == q


def test_filling_a_new_site_and_its_first_values():
    """案場資料本來是空白的直接填；讀取間隔比慢速間隔長時，慢速間隔要跟著拉長。"""
    site = row("site", 案場名稱="甲大樓", **{"契約容量（kW）": 500})
    now = {**EMPTY, "site": {"name": "甲大樓"}}
    assert check([site], now)["rows"][0]["st"] == "ok" and add([site], now)["site"]["contract_kw"] == 500
    assert check([site], {**EMPTY, "site": {"name": "甲大樓", "contract_kw": 300}})["rows"][0]["st"] == "have"       # 本來有值的要問
    x = add([row("line", 連線名稱="慢", 通訊格式=M, **{"IP 位址或網址": "10.0.0.1", "讀取間隔（秒）": "900.0"})])["lines"][0]
    assert (x["interval_s"], x["slow_interval_s"]) == (900, 900) and isinstance(x["interval_s"], int)


def test_a_name_equal_to_the_id_is_not_stored_twice():
    d = add([GW, meter(2, 點名="GW1-1")])["devices"][0]
    assert d["id"] == "GW1-1" and not d.get("tag")


def test_renaming_a_meter_written_with_one_circuit():
    now = {**HAVE, "devices": [{"id": "D", "line": "GW1", "unit": 3, "name": "舊", "template": "dpm-c530", "circuits": [{"id": "D", "name": "舊"}]}]}
    d = add([{**meter(連線="B1 閘道器", 站號=3, 迴路名稱="新"), "upd": True}], now)["devices"][0]
    assert (d["name"], d["circuits"][0]["name"]) == ("新", "新")


def test_updating_a_channel_keeps_its_wiring():
    """檔案沒寫接線就不改，三相不能變回單相。"""
    ma = {"型號": "台達 DPM-MA3222（多迴路）", "第幾迴路": 4}
    now = add([GW, meter(2, 接線="三相", **ma)])
    c = add([{**meter(2, **{**ma, "迴路名稱": "改名"}), "upd": True}], now)["devices"][0]["circuits"][0]
    assert (c["name"], c["three_phase"]) == ("改名", True)


def test_updating_one_thing_leaves_the_rest_as_written():
    """只改描述名稱或迴路名稱時，點位的寫法原樣不動；描述名稱和預設的一樣就不用存。"""
    now = add([GW, reg(2, 點名="W.V")])
    before = json.loads(json.dumps(now["devices"][0]["circuits"][0]["points"]))
    c = add([{**reg(2, 點名="W.V", 迴路名稱="進水", 描述名稱="進水總量"), "upd": True}], now)["devices"][0]["circuits"][0]
    assert c["name"] == "進水" and c["points"] == before and c["labels"]["water_m3"] == {"tag": "W.V", "name": "進水總量"}
    assert "name" not in add([GW, reg(2, 點名="W.V", 描述名稱="水表 累積水量")])["devices"][0]["circuits"][0]["labels"]["water_m3"]


def test_points_from_one_address_share_it():
    """REST 同一個網址的點位，網址只寫一次；另一個網址的寫在自己身上。"""
    api = {"連線": "線", "設備名稱": "機", "單位": "W"}
    rows = [row("line", 連線名稱="線", 通訊格式="REST API", **{"IP 位址或網址": "http://10.0.0.4/api"}), *[row("point", i, 量測項目=q, 點位位址=u, **{**api, "內容裡的欄位": "p", "單位": n}) for i, (q, u, n) in enumerate((("有效功率", "inv", "W"), ("平均電流", "inv", "A"), ("頻率", "grid", "Hz")), 2)]]
    c = add(rows)["devices"][0]["circuits"][0]
    assert c["url"] == "inv" and [x.get("url") for x in c["points"].values()] == [None, None, "grid"]


def test_names_and_rows_have_a_limit():
    assert "最多" in said(check([GW, meter(迴路名稱="長" * (config.MAX_NAME + 1))]))
    with pytest.raises(ValueError, match="列數太多"):
        intake.clean([{}] * 20_001)


def test_channels():
    ma = "台達 DPM-MA3222（多迴路）"
    r = check([GW, meter(2, 型號=ma, 第幾迴路="A4", 接線="三相四線"), meter(3, 型號=ma, 第幾迴路="B1～B3"), meter(4, 型號=ma, 第幾迴路=5, 接線="三相"), meter(5, 型號=ma, 第幾迴路=25), meter(6, 站號=2, 第幾迴路="I1～I3"), meter(7, 站號=3, 第幾迴路=5), meter(8, 型號=ma, 第幾迴路="36-7")])
    assert [x["st"] for x in r["rows"]] == ["ok", "ok", "ok", "err", "err", "ok", "err", "ok"]
    now = add([GW, meter(2, 型號=ma, 第幾迴路="A4", 接線="三相四線"), meter(3, 型號=ma, 第幾迴路="B1～B3")])
    assert [(c["channel"], c["three_phase"]) for c in now["devices"][0]["circuits"]] == [(4, True), (13, True)]


def test_parents():
    """空白的上層不替人決定；找不到、同名、繞圈都要說；那一列沒加入時改成待確認。"""
    base = [GW, meter(2, 迴路名稱="總", 點名="M"), meter(3, 站號=2, 迴路名稱="甲", 上層="M"), meter(4, 站號=3, 迴路名稱="乙", 上層="甲"), meter(5, 站號=4, 迴路名稱="丙")]
    now = add(base)
    d = {x["name"]: x for x in now["devices"]}
    assert (d["甲"]["parent"], d["乙"]["parent"]) == (d["總"]["id"], d["甲"]["id"]) and "parent" not in d["丙"]
    assert "找不到" in said(check([*base, meter(6, 站號=5, 上層="沒有")]))
    assert "2 個都叫" in said(check([*base, meter(6, 站號=5, 迴路名稱="甲"), meter(7, 站號=6, 上層="甲")]))
    assert "繞成一圈" in said(check([GW, meter(2, 迴路名稱="總", 上層="甲"), meter(3, 站號=2, 迴路名稱="甲", 上層="總")]))
    rows = [GW, meter(2, 迴路名稱="總", 型號="沒聽過"), meter(3, 站號=2, 迴路名稱="甲", 上層="總")]
    r = check(rows)
    x = add(rows)["devices"][0]
    assert r["rows"][2]["st"] == "warn" and (x["parent"], x["check"]) == ("", "待確認")


# ---------------------------------------------------------------- 已經有的設備
def test_update_changes_only_what_is_written():
    now = {**HAVE, "devices": [{**HAVE["devices"][0], "category": "空調", "note": "舊備註", "reverse_ok": True}, {"id": "W", "line": "GW1", "unit": 9, "name": "水表", "circuits": [{"id": "W", "name": "水表", "points": {"water_m3": {"address": 0, "type": "u32", "scale": 0.1, "add": 5}, "flow_lpm": {"address": 2, "type": "f32"}}}]}]}
    rows = [meter(2, 連線="B1 閘道器", 迴路名稱="總表", 位置="B1"), reg(3, 連線="B1 閘道器", 倍率="0.01", 點位位址="0", 資料型別="整數 32 位元（不含負數）")]
    r = check(rows, now)
    assert [x["st"] for x in r["rows"]] == ["have", "have"] and ["迴路名稱", "大樓總表", "總表"] in r["rows"][0]["diff"] and r["rows"][1]["diff"] == [["倍率", "0.1", "0.01"]]
    same = add(rows, now)
    assert same["devices"] == now["devices"] and same["added"] == {}                # 沒有選「用新的」就完全不動
    new = add([{**x, "upd": True} for x in rows], now)["devices"]
    assert new[0] == {**now["devices"][0], "name": "總表", "area": "B1"}
    assert new[1]["circuits"][0]["points"] == {"water_m3": {"address": 0, "type": "u32", "scale": 0.01, "add": 5}, "flow_lpm": {"address": 2, "type": "f32"}}


def test_finds_the_same_device_by_name_tag_or_place():
    now = add([GW, meter(2, 點名="P-1")])
    r = check([row("line", 連線名稱="改了名字", 通訊格式=M, **{"IP 位址或網址": "10.0.0.1"}), meter(2, 連線="改了名字", 站號=8, 點名="P-1")], now)
    assert [x["st"] for x in r["rows"]] == ["have", "have"] and ["站號", "1", "8"] in r["rows"][1]["diff"]
    assert "已經是" in said(check([meter(2, 站號=5, 點名="P-1"), meter(3, 站號=1)], add([GW, meter(2, 點名="P-1"), meter(3, 站號=5, 迴路名稱="別台")])), 0)


def test_moving_to_another_site_loses_nothing():
    """匯出的檔案拿到空的案場匯入：感測器標的「不算用電」也要跟著走。"""
    now = add([GW, meter(2, 點名="M-1", 用途="總表"), meter(3, 站號=7, 型號="宇田 eYc THS307", 用途="不算用電", 設備="氣象站"), reg(4, 用途="不算用電", 上層="")])
    new = add(read(intake_file.book(TPL, intake.Now(now, TPL).rows))["rows"])
    look = lambda x: sorted((c["name"], c.get("role"), c.get("tag") or c["id"], c.get("equip")) for d in x["devices"] for c in d.get("circuits") or [d])
    assert look(new) == look(now) and [r for _, r, *_ in look(now)].count("info") == 2


def test_new_ids_never_reuse_old_ones():
    now = add([GW, meter()], {**EMPTY, "used": ["GW1", "GW2-1"]})
    assert now["lines"][0]["id"] == "GW2" and now["devices"][0]["id"] == "GW2-1-2"      # 用過的代號有舊的歷史資料


# ---------------------------------------------------------------- 網頁用的 API
def b64(b):
    return base64.b64encode(b).decode()


def test_through_the_wizard(env):  # noqa: F811
    c, _, f = env()
    now = c.post("/api/wizard/load", json={}).json()
    before = f.read_text(encoding="utf-8")
    d = c.post("/api/wizard/import-file", json={"kind": "now"})
    assert d.status_code == 200 and "UTF-8''" in d.headers["content-disposition"] and b"very-secret" not in d.content
    r = c.post("/api/wizard/import-read", json={"name": "a.xlsx", "data": b64(d.content), "now": now}).json()
    k = c.post("/api/wizard/import-check", json={"rows": r["rows"], "now": now})
    assert k.status_code == 200, k.text
    k = k.json()
    assert k["count"]["have"] == k["count"]["all"] == 8 and not any(x["diff"] for x in k["rows"]) and k["problem"] == ""
    rows = [*r["rows"], reg(20, 連線="甲", 單位="加侖"), meter(21, 連線="甲", 型號="PM5560", 站號=30)]
    d = c.post("/api/wizard/import-file", json={"kind": "issues", "rows": rows, "now": now})
    got = c.post("/api/wizard/import-read", json={"name": "問題.xlsx", "data": b64(d.content), "now": now}).json()
    ws = openpyxl.load_workbook(io.BytesIO(d.content))["2 電表"]
    assert ws.cell(1, ws.max_column).value == "問題" and "PM5560" in ws.cell(2, ws.max_column).value
    assert [x["s"] for x in got["rows"]] == ["line", "line", "meter", "point"] and not got["notes"]       # 問題清單可以直接匯回
    a = c.post("/api/wizard/import-apply", json={"rows": rows, "now": now}).json()
    assert a["added"] == {"point": 1} and f.read_text(encoding="utf-8") == before                          # 還沒存檔，檔案不變
    s = c.post("/api/wizard/save", json={**{x: now[x] for x in ("rev",)}, **{x: a[x] for x in ("site", "lines", "devices", "nodes")}})
    assert s.status_code == 200, s.text
    site = config.load(f)
    w = next(x for x in site.circuits if x.name == "水表")
    assert w.points["water_m3"].k == pytest.approx(0.003785411784) and w.device.unit == 9
    assert "very-secret" in f.read_text(encoding="utf-8") and "reverse_ok" in f.read_text(encoding="utf-8")
    back = c.post("/api/wizard/load", json={}).json()
    x = next(d for d in back["devices"] if d["id"] == "A-9")
    assert x["unit"] == 9 and x["circuits"][0]["points"]["water_m3"]["address"] == 0
    assert c.post("/api/wizard/save", json={"rev": back["rev"], "dry": True, **{k: back[k] for k in ("site", "lines", "devices", "nodes")}}).status_code == 200


def test_nothing_is_added_when_the_result_cannot_be_read(env, monkeypatch):  # noqa: F811
    c, app, _ = env()
    monkeypatch.setattr(type(app.state.wizard), "_problem", lambda *a: "壞了")
    r = c.post("/api/wizard/import-apply", json={"rows": [GW, meter()], "now": EMPTY})
    assert r.status_code == 400 and "沒有加入：壞了" in r.json()["detail"]


def test_unfinished_devices_on_screen_do_not_block_an_import(env):  # noqa: F811
    c, _, _ = env()
    now = {**EMPTY, "lines": [{"id": "L", "name": "閘道", "protocol": "modbus-tcp", "host": "10.0.0.1", "port": 502}], "devices": [{"id": "D", "line": "L", "unit": None, "name": "", "template": "dpm-c530"}]}
    r = c.post("/api/wizard/import-check", json={"rows": [meter(站號=5)], "now": now}).json()
    assert r["problem"] == "" and r["count"]["ok"] == 1


def test_says_which_devices_are_not_in_the_export(env):  # noqa: F811
    c, _, _ = env()
    now = {**EMPTY, "lines": [{"id": "B", "name": "中央監控", "protocol": "bacnet-ip"}], "devices": [{"id": "U", "line": "B", "name": "自訂機", "address": "10.0.0.9", "template": "my-own"}]}
    r = c.post("/api/wizard/import-file", json={"kind": "now", "now": now})
    text = "".join(str(x.value or "") for y in openpyxl.load_workbook(io.BytesIO(r.content))["說明"] for x in y)
    assert "自訂機" in unquote(r.headers["x-tell"]) and "自訂機" in text


def test_only_whoever_may_use_the_wizard(env):  # noqa: F811
    c, _, _ = env(client=("10.0.0.7", 5), host="10.0.0.1")
    for path, body in (("read", {"name": "a.csv", "data": ""}), ("check", {"rows": [], "now": {}}), ("apply", {"rows": [], "now": {}}), ("file", {"kind": "now"})):
        assert c.post(f"/api/wizard/import-{path}", json=body).status_code == 403, path


def test_bad_requests_are_explained(env):  # noqa: F811
    c, _, _ = env()
    for path, body in (("read", {"name": "a.csv", "data": "###"}), ("check", {"rows": [{"s": "x", "v": {}}], "now": EMPTY}), ("check", {"rows": [{"s": "meter", "v": 3}], "now": EMPTY}), ("file", {"kind": "x"})):
        r = c.post(f"/api/wizard/import-{path}", json=body)
        assert r.status_code == 400 and r.json()["detail"], path


def test_formula_text_stays_text():
    rows = [GW, meter(迴路名稱="=1+1", 備註="-待查")]
    data = intake_file.book(TPL, rows)
    ws = openpyxl.load_workbook(io.BytesIO(data))["2 電表"]
    assert ws["D2"].data_type == "s" and ws["D2"].value == "'=1+1"
    v = read(data)["rows"][1]["v"]
    assert (v["迴路名稱"], v["備註"]) == ("=1+1", "-待查")


def test_three_hundred_rows_are_quick():
    rows = [GW, *[meter(i, 站號=i, 迴路名稱=f"表{i}", 上層="表2" if i > 2 else "") for i in range(2, 240)], *[reg(i, **{"站號或設備 IP": 240 + i % 8}, 迴路名稱=f"水{i}") for i in range(80)]]
    t = time.time()
    data = intake_file.book(TPL, rows)
    r = check(read(data)["rows"])
    now = add(read(data)["rows"])
    assert r["count"]["ok"] == len(rows) and len(now["devices"]) == 246 and time.time() - t < 5
