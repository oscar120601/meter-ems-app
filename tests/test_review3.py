"""第三次外部審查（v0.19.1）找到的問題。"""
import base64
import random
import threading
import time
from types import SimpleNamespace

import openpyxl
import pytest
from test_numbers import BOTH, D, cells
from test_numbers import make as mk  # noqa: F401
from test_wizard import env, sim  # noqa: F401

from meter_ems import importers, wizard
from meter_ems.errors import CommError
from meter_ems.scheduler import LineWorker
from meter_ems.templates import ConfigError
from meter_ems.virtual import Formula
from meter_ems.wizard import Wizard

Q = 900
V = "v:energy_kwh"


# ---------------------------------------------------------------- 虛擬電表
def pair(mk, a, b):  # noqa: F811
    """V = A - B；A 每格 25 度，B 每格 10 度，所以 V 每格 15 度。a、b 是有讀到的格。"""
    _, st, _ = mk(("a", "main", BOTH), ("b", "branch", BOTH))
    cells(st, "a:energy_kwh", [(D + Q * i, 1000 + 25 * i) for i in a], end=D + Q * 40)
    cells(st, "b:energy_kwh", [(D + Q * i, 500 + 10 * i) for i in b], end=D + Q * 40)
    st.virtual = {V: Formula({"a:energy_kwh": 1.0, "b:energy_kwh": -1.0}, {})}
    return st


def totals(st, i, j):
    t0, t1 = D + Q * i, D + Q * j
    return [st.energy([V], t0, t1).get(V, 0)] + [sum(v[0] for v in st.energy_buckets([V], t0, t1, b).get(V, {}).values()) for b in (Q, 3600, 86400)]


@pytest.mark.parametrize("a,b,i,j,n", [
    (range(11), range(5, 11), 0, 11, 5),                                    # B 比較晚才有資料
    (range(11), range(9), 0, 11, 8),                                        # B 在尾端斷線
    ([0, 1, 5, 6, 7, 8, 9], range(10), 3, 10, 8),                           # 從 A 斷線中間查起：恢復那一格含斷線期間，兩邊都從第 1 格之後算
    ([5, 6, 7, 8], [0, 1, 2, 3, 4, 6, 7, 8], 0, 9, 2),                      # A 剛裝好那一格 B 沒讀到：從第 6 格之後算
    (range(5), range(5, 9), 0, 9, 0),                                       # 從來沒有同時存在
])
def test_virtual_totals_agree(mk, a, b, i, j, n):  # noqa: F811
    assert totals(pair(mk, a, b), i, j) == pytest.approx([15 * n] * 4)


def test_virtual_meter_with_random_outages(mk):  # noqa: F811
    r = random.Random(3)
    for _ in range(25):
        a, b = ([i for i in range(r.randrange(6), 40) if r.random() < .7] for _ in "ab")
        st, both = pair(mk, a, b), sorted(set(a) & set(b))
        for i, j in ((0, 40), (r.randrange(1, 20), r.randrange(21, 40))):
            seen = [x for x in both if i <= x < j]
            before = [x for x in both if x < i]
            want = seen[-1] - (before[-1] if before else seen[0]) if seen else 0
            assert totals(st, i, j) == pytest.approx([15 * want] * 4), (a, b, i, j)
        m = r.randrange(1, 39)                                              # 分兩段查，加起來要等於一次查完
        assert totals(st, 0, m)[0] + totals(st, m, 40)[0] == pytest.approx(totals(st, 0, 40)[0])


def test_sources_read_once_an_hour_at_different_minutes(mk):  # noqa: F811
    st = pair(mk, range(0, 40, 4), range(2, 40, 4))
    assert totals(st, 0, 40)[0] == totals(st, 0, 40)[2] == pytest.approx(15 * 36)


# ---------------------------------------------------------------- 設定精靈
def test_only_addresses_a_meter_could_have(sim, tmp_path):  # noqa: F811
    wz = Wizard(tmp_path / "site.yaml", sim, SimpleNamespace(workers=[]), None)
    dev = {"id": "x", "unit": 1, "template": "dpm-c530"}
    local = {"host": sim.lines[0].host, "port": sim.lines[0].port}
    assert wz.test(local, dev, here=True)["ok"]                             # 在主機上可以連本機的閘道器程式
    for host in ("127.0.0.1", "localhost", "169.254.169.254", "0.0.0.0", "224.0.0.1", "::ffff:127.0.0.1"):
        with pytest.raises(ValueError, match="位址"):
            wz.test(local | {"host": host}, dev, here=False)
    with pytest.raises(ValueError, match="位址"):
        wz.test(local | {"host": "169.254.169.254"}, dev, here=True)


def test_reading_does_not_wait_for_hours(sim, tmp_path, monkeypatch):  # noqa: F811
    got = []
    monkeypatch.setattr(Wizard, "_read", staticmethod(lambda ln, *a: got.append(ln.timeout_s)))
    Wizard(tmp_path / "site.yaml", sim, SimpleNamespace(workers=[]), None).test({"host": "10.0.0.1", "timeout_s": 3600}, {"id": "x", "unit": 1, "template": "dpm-c530"})
    assert got == [wizard.MAX_WAIT_S]


def test_setup_code_cannot_be_guessed_forever(env):  # noqa: F811
    c, app, _ = env(("10.0.0.5", 5), "10.0.0.2")
    load = lambda code="": c.post("/api/wizard/load", json={"code": code}).status_code
    assert [load() for _ in range(15)] == [403] * 15                        # 只是打開頁面，還沒輸入
    assert [load("x") for _ in range(11)] == [403] * 10 + [429] and load(app.state.wizard.code) == 429


def test_stopping_wakes_up_whoever_is_waiting(sim):  # noqa: F811
    w = LineWorker(sim.lines[0], sim.devices, lambda *a: None)
    began, seen = threading.Event(), []

    def ask(fn):
        try:
            w.ask(fn, 30)
        except CommError as e:
            seen.append(str(e))
    ts = [threading.Thread(target=ask, args=(f,)) for f in (lambda: (began.set(), time.sleep(.3)), lambda: 1, lambda: 1)]
    for t in ts:
        t.start()
    w.start()
    end = time.monotonic() + 5
    while not began.is_set() and time.monotonic() < end:
        time.sleep(.01)
    w.stop()
    for t in ts:
        t.join(5)
    ask(lambda: 1)                                                          # 停了之後才來問的
    assert not any(t.is_alive() for t in ts) and seen and all("重新啟動" in x for x in seen)
    assert time.monotonic() < end + 5


# ---------------------------------------------------------------- 對照表
HEAD = ["轉換器編號", "站號", "Port", "電表型號", "迴路名稱", "多迴路通道", "CT輸入"]


def book(path, *rows, blank=0):
    wb = openpyxl.Workbook()
    for r in rows:
        wb.active.append(r)
    for i in range(blank):
        wb.active.cell(len(rows) + 1 + i, 1).number_format = "0.00"
    wb.save(path)


def test_excel_file_through_the_wizard(env, tmp_path):  # noqa: F811
    """Windows 不能刪除還開著的檔案，所以這一項在 Windows 上也要通過。"""
    c, _, _ = env()
    book(tmp_path / "a.xlsx", ["說明"], HEAD, ["GW-01", 5, 1, "DPM-C530", "照明"], blank=30_000)
    r = c.post("/api/wizard/import-read", json={"name": "a.xlsx", "data": base64.b64encode((tmp_path / "a.xlsx").read_bytes()).decode()})
    assert r.status_code == 200 and [x["v"].get("站號") for x in r.json()["rows"]] == [None, "5"]


def test_table_limits(tmp_path, monkeypatch):
    book(tmp_path / "a.xlsx", HEAD, *[["GW-01", 1, 1, "DPM-C530", "x"]] * 30)
    monkeypatch.setattr(importers, "MAX_ROWS", 20)
    with pytest.raises(ConfigError, match="20 列"):
        importers._table(tmp_path / "a.xlsx")
    monkeypatch.setattr(importers, "MAX_UNZIP", 1000)
    with pytest.raises(ConfigError, match="太大"):
        importers._table(tmp_path / "a.xlsx")


def test_one_bad_row_does_not_stop_the_rest(tmp_path):
    f = tmp_path / "t.csv"
    rows = [HEAD, ["GW-01", "1.0", "1", "DPM-C530", "照明", "", ""], [""] * 7, *[["GW-01", "2", "1", "DPM-MA3222", f"迴路{i}", f"1-{i}", ct] for i, ct in enumerate(("A1", "4.0", "B12", "", "待定", "A13", "25"), 1)],
            ["GW-01", "待定", "1", "DPM-C530", "插座", "", ""], ["GW-01", "300", "1", "DPM-C530", "插座", "", ""], ["GW-02", "1", "1", "DPM-MA3222", "空", "", ""]]
    f.write_bytes("\r\n".join(",".join(r) for r in rows).encode("cp950"))   # 台灣的 Excel 直接存 CSV
    d, notes = importers.site_from_table(f, "x", need_host=False)
    assert [c.get("channel") for x in d["devices"] for c in x["circuits"]] == [None, 1, 4, 24, 4] and [x["id"] for x in d["lines"]] == ["GW-01-P1"]
    assert [n.split("列")[0] for n in notes] == [f"第 {i} " for i in (8, 9, 10, 11, 12, 13)] and "待定" in notes[0]


@pytest.mark.parametrize("text", ["foo,bar\n1,2\n", "", "轉換器編號,站號\n,\n"])
def test_unrelated_csv_is_refused(tmp_path, text):
    (tmp_path / "t.csv").write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        importers.site_from_table(tmp_path / "t.csv", "x", need_host=False)
