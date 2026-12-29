"""對外唯讀 API：金鑰、內容、範圍限制。"""
import csv
import io
import json
import time

import pytest
from fastapi.testclient import TestClient

from meter_ems import __main__ as cli
from meter_ems.api import Keys, parse_time
from meter_ems.server import create_app

from test_analysis import DAY, B, NoLines, fill, make, put

OPS = ["summary", "points", "latest", "history", "energy", "issues"]


@pytest.fixture
def api(tmp_path):
    s, st, q = make(tmp_path, ["a", "b"], b={"role": "main"})
    fill(st, "a", dict(power_kw=6), noise=0)
    fill(st, "b", {}, noise=0)
    c = TestClient(create_app(s, st, NoLines))
    c.store, c.keys, c.q = st, Keys(tmp_path), q
    c.key = c.keys.add("測試")
    c.headers["Authorization"] = f"Bearer {c.key}"
    return c


def test_every_endpoint_needs_a_key(api):
    good = api.headers.pop("Authorization")
    paths = [r.path for r in api.app.routes if getattr(r, "path", "").startswith("/api/v1")] or [f"/api/v1/{x}" for x in OPS]
    for p in {*paths, *(f"/api/v1/{x}" for x in OPS)}:
        assert api.get(p).status_code == 401
        assert api.get(p, headers={"Authorization": good + "x"}).status_code == 401
        assert api.get(p, headers={"Authorization": good}).status_code == 200
        assert api.post(p, headers={"Authorization": good}).status_code == 405             # 只能讀
    assert api.get("/api/v1/points", headers={"X-API-Key": api.key}).status_code == 200
    assert api.get("/api/v1/points", params={"api_key": api.key}).status_code == 200
    assert api.get("/api/v1/points", params={"api_key": "金鑰"}).status_code == 401


def test_key_lifecycle_takes_effect_without_restart(api):
    k2 = api.keys.add("另一把")
    use = lambda k: api.get("/api/v1/points", headers={"Authorization": f"Bearer {k}"}).status_code
    assert use(k2) == 200
    text = api.keys.path.read_text(encoding="utf-8")
    assert k2 not in text and api.key not in text                         # 檔案裡沒有金鑰原文
    assert api.keys.remove("另一把") and not api.keys.remove("另一把")
    assert use(k2) == 401 and use(api.key) == 200
    with pytest.raises(ValueError, match="已經有"):
        api.keys.add("測試")
    api.keys.path.write_text("壞掉", encoding="utf-8")
    assert use(api.key) == 401
    with pytest.raises(ValueError, match="壞了"):
        api.keys.add("新的")                                              # 不會默默蓋掉
    api.keys.path.unlink()
    assert use(api.key) == 401


def test_cli_keys(tmp_path, capsys):
    run = lambda *a: (cli.cli(["api-key", *a, "--data", str(tmp_path / "d")]), capsys.readouterr().out)
    code, out = run("add", "PowerBI")
    assert code == 0 and Keys(tmp_path / "d").ok(out.split()[-1])
    assert "PowerBI" in run("list")[1]
    assert run("add", "PowerBI")[0] != 0 and run("add")[0] != 0
    assert run("remove", "PowerBI")[0] == 0 and not Keys(tmp_path / "d").ok(out.split()[-1])


def test_energy_and_history_values(api):
    now = int(time.time())
    t1 = now // 3600 * 3600
    p = {"circuit": "a", "from": t1 - 5 * 3600 + 60, "to": t1, "bucket": 3600}         # 起點沒對齊，要補成整格
    e = api.get("/api/v1/energy", params=p).json()
    assert len(e) == 5 and all(x["kwh"] == pytest.approx(6) for x in e) and e[0]["role"] == "branch"
    assert e[0]["time"].endswith("+08:00") and parse_time(e[0]["time"], 0) == t1 - 5 * 3600
    h = api.get("/api/v1/history", params={**p, "quantity": "power_kw,current_a"}).json()
    assert [x["quantity"] for x in h] == ["power_kw"] * 5 + ["current_a"] * 5
    assert (h[0]["value"], h[0]["min"], h[0]["max"], h[0]["unit"]) == (6, 6, 6, "kW")
    ms = api.get("/api/v1/history", params={**p, "from": p["from"] * 1000, "to": t1 * 1000}).json()       # Grafana 給毫秒
    assert ms == h[:5]
    last = api.get("/api/v1/history", params={"circuit": "a", "bucket": 900}).json()[-1]["time"]
    assert parse_time(last, 8) + 900 <= time.time()                      # 沒結束的那一格不給
    assert {x["circuit"] for x in api.get("/api/v1/energy").json()} == {"a", "b"}


def test_other_endpoints_and_csv(api):
    now = int(time.time())
    api.store.sink(now - 5, [("a:power_kw", 7.5)])
    api.store.sink(now - 7200, [("a:current_a", 1)])
    api.store.flush()
    r = {x["quantity"]: x for x in api.get("/api/v1/latest").json()}
    assert r["power_kw"]["value"] == 7.5 and not r["power_kw"]["stale"] and r["current_a"]["stale"]
    assert len(api.get("/api/v1/points").json()) == 24
    s = api.get("/api/v1/summary").json()
    assert s["demo"] is False and s["power_kw"] is None and "month_kwh" in s
    for op in OPS[1:]:
        t = api.get(f"/api/v1/{op}", params={"format": "csv"})
        rows = list(csv.DictReader(io.StringIO(t.content.decode("utf-8-sig"))))
        j = api.get(f"/api/v1/{op}").json()
        assert len(rows) == len(j) and (not j or list(rows[0]) == list(j[0]))
    assert "NaN" not in json.dumps(s)


def test_bad_requests(api):
    now = int(time.time())
    for op, p, want in [("history", {"circuit": "zzz"}, "找不到迴路"), ("history", {"quantity": "xx"}, "量測代號"), ("history", {"quantity": "energy_kwh"}, "energy"),
                        ("history", {"bucket": 7}, "bucket"), ("energy", {"bucket": 300}, "900"), ("history", {"from": "昨天"}, "看不懂時間"),
                        ("history", {"from": now + 9999}, "from"), ("history", {"from": now - 80 * DAY, "bucket": 60}, "上限"),
                        ("history", {"from": now - 200 * DAY, "bucket": 60}, "15 分鐘"), ("points", {"format": "xml"}, "format")]:
        r = api.get(f"/api/v1/{op}", params=p)
        assert r.status_code == 400 and want in r.json()["detail"], (op, p, r.text)


def test_parse_time():
    t = 1798156800 - 8 * 3600
    assert parse_time("2026-12-25", 8) == parse_time("2026-12-25T00:00:00+08:00", 0) == parse_time("2026-12-25T00:00:00 08:00", 0) == parse_time("2026-12-24T16:00:00Z", 8) == parse_time(str(t), 8) == parse_time(f"{t}000", 8) == t
