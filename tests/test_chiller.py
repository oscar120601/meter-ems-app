"""空調效率：用手算得出答案的資料核對。"""
import io
import time

import openpyxl
import pytest
from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.chiller import Chillers
from meter_ems.queries import Queries
from meter_ems.server import create_app
from meter_ems.store import Store

W = ("flow_lpm", "water_supply_c", "water_return_c")


def raw(**plant):
    pts = lambda names: {q: {"path": q} for q in names}
    return {"site": {"name": "T", "utc_offset_h": 8}, "lines": [{"id": "L", "protocol": "mqtt", "host": "x"}],
            "devices": [{"id": "CH", "line": "L", "topic": "a", "points": pts(["power_kw", *W])},
                        {"id": "PU", "line": "L", "topic": "b", "points": pts(["power_kw"])},
                        {"id": "BTU", "line": "L", "topic": "c", "points": pts(["cooling_kw"])}],
            "chillers": [{"water": "CH", **plant}]}


def setup(tmp_path, slots, **plant):
    """slots：每 15 分鐘一格 (主機 kW, 水泵 kW, LPM, 出水, 回水)，None 表示沒資料。"""
    site = config.parse(raw(**plant))
    st = Store(tmp_path / "c.db", 90)
    st.register(site.point_ids())
    t0 = int(time.time()) // 900 * 900 - len(slots) * 900
    rows = []
    for i, x in enumerate(slots):
        for pid, v in zip(("CH:power_kw", "PU:power_kw", "CH:flow_lpm", "CH:water_supply_c", "CH:water_return_c"), x):
            if v is not None:
                rows += [(st.ids[pid], t0 + i * 900 + k * 300, v) for k in range(3)]
        rows.append((st.ids["BTU:cooling_kw"], t0 + i * 900, 351.7))
    st.insert(rows)
    st.maintain()
    return site, st, t0


def run(tmp_path, slots, **plant):
    site, st, t0 = setup(tmp_path, slots, **plant)
    return Chillers(Queries(site, st)).report("P1", t0, int(time.time()))


FULL = (70, 10, 1000, 7, 12)          # 1000/60 × 4.186 × 5 = 348.83 kW = 99.19 RT


def test_known_answer(tmp_path):
    r = run(tmp_path, [FULL] * 8, aux=["PU"], rated_rt=200, target_kw_rt=.6)
    m = r["total"]
    assert m["cop"] == pytest.approx(348.833 / 70, rel=1e-4)
    assert m["kw_rt"] == pytest.approx(70 / 99.185, rel=1e-4)
    assert m["system_kw_rt"] == pytest.approx(80 / 99.185, rel=1e-4)
    assert (m["kwh"], m["aux_kwh"], r["run_h"]) == (pytest.approx(140), pytest.approx(20), 2)
    assert m["rth"] == pytest.approx(198.37, rel=1e-4)
    assert r["saving_kwh"] == pytest.approx(140 - .6 * 198.37, rel=1e-3)
    assert r["load"] == pytest.approx(.4959, rel=1e-3) and [b["lo"] for b in r["bins"]] == [40]
    assert r["dt_c"] == pytest.approx(5) and r["low_dt_h"] == 0 and r["coverage"] == 1 and r["warnings"] == []


def test_efficiency_is_total_over_total(tmp_path):
    """高低負載混在一起時，要用總用電除以總冷凍噸時。"""
    r = run(tmp_path, [FULL, (30, 0, 500, 7, 9)])
    cool = 348.833 + 500 / 60 * 4.186 * 2
    assert r["total"]["cop"] == pytest.approx(cool / 100, rel=1e-4)
    assert r["low_dt_h"] == .25 and r["dt_c"] == pytest.approx((1000 * 5 + 500 * 2) / 1500)


def test_standby_missing_and_reversed(tmp_path):
    r = run(tmp_path, [FULL] * 4 + [(1, 0, 0, 14, 14)] * 2 + [(70, 10, None, 7, 12)] * 2 + [(70, 10, 1000, 12, 7)] * 4)
    assert r["idle_h"] == .5 and r["idle_kwh"] == pytest.approx(.5)          # 待機不算進效率
    assert r["total"]["kwh"] == pytest.approx(70) and r["run_h"] == 2        # 溫度裝反的不採用
    assert r["coverage"] == pytest.approx(10 / 12)
    assert any("溫度計裝反" in w for w in r["warnings"]) and any("83%" in w for w in r["warnings"])


def test_impossible_result_is_flagged(tmp_path):
    r = run(tmp_path, [(70, 0, 60000, 7, 12)] * 4)                            # 水流量倍率錯
    assert any("COP" in w and "不合理" in w for w in r["warnings"])


def test_no_data_and_never_on(tmp_path):
    r = run(tmp_path, [(70, 0, None, None, None)] * 4)
    assert r["total"] is None and r["warnings"]
    (tmp_path / "b").mkdir()
    r = run(tmp_path / "b", [(0, 0, 0, 14, 14)] * 4)
    assert r["total"] is None and r["warnings"] == [] and r["run_h"] == 0


def test_btu_meter(tmp_path):
    site, st, t0 = setup(tmp_path, [FULL] * 4)
    d = raw(cooling="BTU:cooling_kw", power=["CH"])
    d["chillers"][0].pop("water")
    q = Queries(config.parse(d), st)
    r = Chillers(q).report("P1", t0, int(time.time()))
    assert r["total"]["rth"] == pytest.approx(100, rel=1e-4) and r["dt_c"] is None and r["low_dt_h"] is None


@pytest.mark.parametrize("bad, word", [({"water": "XX"}, "XX"), ({"flow": "CH:power_kw"}, "flow_lpm"), ({"water": "PU"}, "三個點位"), ({"power": ["BTU"]}, "BTU"),
                                       ({"aux": ["CH"]}, "重複計算"), ({"rated_rt": 0}, "大於 0"), ({"rate": 1}, "rate")])
def test_config_errors(bad, word):
    with pytest.raises(config.ConfigError, match=word):
        config.parse(raw(**bad))


def test_api_and_excel(tmp_path):
    site, st, _ = setup(tmp_path, [FULL] * 8, target_kw_rt=.6)

    class Col:
        workers = []
    c = TestClient(create_app(site, st, Col()))
    r = c.get("/api/chiller?days=2").json()
    assert r["plants"] == [{"id": "P1", "name": "P1"}] and r["report"]["total"]["kwh"] == pytest.approx(140) and len(r["report"]["series"]) == 8
    assert c.get("/api/chiller?plant=nope").status_code == 400
    wb = openpyxl.load_workbook(io.BytesIO(c.get("/api/report/chiller?days=2").content))
    assert wb.sheetnames == ["每日效率", "各負載率", "說明"]
    assert sum(x[2] for x in wb["每日效率"].iter_rows(min_row=2, values_only=True)) == pytest.approx(140)
    d = raw()
    d.pop("chillers")
    assert TestClient(create_app(config.parse(d), st, Col())).get("/api/chiller").json() == {"plants": [], "report": None}
