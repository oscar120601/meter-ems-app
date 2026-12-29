"""填到一半的草稿：存在主機、換人換電腦都能繼續；不會互相蓋掉；存檔成功才刪；不存帳號密碼。"""
import json
import os
import stat

import pytest
from test_intake import EMPTY, GW, meter, reg
from test_wizard import env  # noqa: F401

from meter_ems import drafts, intake
from meter_ems import templates as T

TPL = T.load_dir(T.BUILTIN_DIR)
A, B = "a" * 24, "b" * 24


@pytest.fixture
def d(tmp_path):
    return drafts.Drafts(tmp_path)


def test_saved_on_the_host_and_continued_by_someone_else(d, tmp_path):
    r = d.save(A, 0, " B1 機房 ", True, [GW, meter(11)], "小明")
    assert r["rev"] == 1 and r["t"] > 1e9
    other = drafts.Drafts(tmp_path)                 # 重新啟動，或另一個人打開
    (h,) = other.list()
    assert (h["name"], h["n"], h["who"], h["rev"]) == ("B1 機房", 2, "小明", 1) and "rows" not in h
    got = other.load(A)
    assert [x["v"] for x in got["rows"]] == [GW["v"], meter(11)["v"]] and got["web"] is True and "by" not in got
    assert other.save(A, 1, "B1", True, [GW], "小華")["rev"] == 2 and d.list()[0]["who"] == "小華"


def test_two_people_do_not_overwrite_each_other(d):
    d.save(A, 0, "x", True, [GW], "小明", "p1")
    d.save(A, 1, "x", True, [GW, meter(11)], "小華", "p2")
    r = d.save(A, 1, "x", True, [], "小明", "p1")
    assert r["clash"]["who"] == "小華" and r["clash"]["n"] == 2 and r["clash"]["rev"] == 2
    assert len(d.load(A)["rows"]) == 2                                              # 沒有蓋掉
    assert d.save(A, 2, "x", True, [GW], "小明", "p1")["rev"] == 3                  # 人選了「用我的」
    with pytest.raises(ValueError, match="剛被別人改過"):
        d.drop(A, 2)
    d.drop(A, 3)
    assert d.list() == [] and d.save(A, 3, "x", True, [GW], "小明", "p1") == {"clash": {"gone": True}}


def test_a_lost_reply_is_not_a_clash(d):
    """存好了但回覆在半路斷掉：同一個畫面拿舊版本再存一次，不算和別人撞到。"""
    d.save(A, 0, "x", True, [GW], "小明", "p1")
    assert d.save(A, 0, "x", True, [GW, meter(11)], "小明", "p1")["rev"] == 2
    assert d.save(A, 0, "x", True, [GW], "小明", "")["clash"]["rev"] == 2
    d.save(B, 0, "y", True, [GW], "小明")
    d.save(B, 1, "y", True, [GW], "小華")
    assert "clash" in d.save(B, 1, "y", True, [GW], "小明")                         # 沒有說是哪個畫面，就不能當成同一個


def test_no_passwords_and_only_known_fields(d, tmp_path):
    rows = [{"s": "line", "n": 1, "v": {"連線名稱": "雲", "通訊格式": "REST API", "IP 位址或網址": "https://bob:s3cret@10.0.0.1/api", "密碼": "s3cret"}, "password": "s3cret", "auto": True}]
    d.save(A, 0, "x", False, rows, "")
    f = tmp_path / drafts.FOLDER / f"{A}.json"
    assert "s3cret" not in f.read_text(encoding="utf-8") and "bob" not in f.read_text(encoding="utf-8")
    r = d.load(A)["rows"][0]
    assert r["v"]["IP 位址或網址"] == "https://10.0.0.1/api" and "密碼" not in r["v"] and r["auto"]
    if os.name == "posix":
        assert stat.S_IMODE(f.stat().st_mode) == 0o600


@pytest.mark.parametrize("id", ["../../site", "a/b" * 4, "", "A" * 24, "a" * 41, None])
def test_ids_cannot_reach_other_files(d, id):
    for fn in (lambda: d.save(id, 0, "", True, [], ""), lambda: d.load(id), lambda: d.drop(id, 0)):
        with pytest.raises(ValueError, match="沒有這份草稿"):
            fn()


def test_limits_and_broken_files(d, tmp_path, monkeypatch):
    monkeypatch.setattr(drafts, "MAX_DRAFTS", 2)
    d.save(A, 0, "一", True, [GW], "")
    (tmp_path / drafts.FOLDER / f"{B}.json").write_text("{壞", encoding="utf-8")
    assert [(x["id"], x.get("bad")) for x in sorted(d.list(), key=lambda x: x["id"])] == [(A, None), (B, True)]
    with pytest.raises(ValueError, match="最多留 2 份"):
        d.save("c" * 24, 0, "三", True, [GW], "")
    assert d.save(A, 1, "一", True, [GW], "")["rev"] == 2                           # 滿了，已經有的還是能存
    with pytest.raises(ValueError, match="檔案壞了"):
        d.load(B)
    d.drop(B, 0)
    assert [x["id"] for x in d.list()] == [A]
    monkeypatch.setattr(drafts, "MAX_SIZE", 10)
    with pytest.raises(ValueError, match="內容太多"):
        d.save(A, 2, "一", True, [GW], "")
    assert d.load(A)["rev"] == 2
    with pytest.raises(ValueError, match="不在了"):
        d.load(B)


def test_a_full_disk_is_reported(d, monkeypatch):
    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(drafts, "write_text", full)
    with pytest.raises(ValueError, match="硬碟寫不進去"):
        d.save(A, 0, "x", True, [GW], "")


def test_deleted_only_after_the_settings_are_saved(env, tmp_path):  # noqa: F811
    c, app, f = env()
    folder = next(tmp_path.glob("data*")) / drafts.FOLDER
    now = c.post("/api/wizard/load", json={}).json()
    assert now["drafts"] == []
    rows = [reg(20, 連線="甲"), meter(21, 連線="甲", 型號="PM5560", 站號=30)]
    r = c.post("/api/wizard/draft-save", json={"id": A, "name": "水表", "web": True, "rows": rows}).json()
    assert r["rev"] == 1 and (folder / f"{A}.json").exists() and "水表" not in f.read_text(encoding="utf-8")
    a = c.post("/api/wizard/import-apply", json={"rows": rows, "now": now}).json()
    body = {"rev": now["rev"], **{x: a[x] for x in ("site", "lines", "devices", "nodes")}}
    used = [{"id": A, "rev": 1, "left": [1]}, {"id": B, "rev": 1}, {"id": "../x", "rev": 1}, {"rev": None}]
    assert c.post("/api/wizard/save", json={**body, "drafts": used, "dry": True}).status_code == 200
    assert c.post("/api/wizard/save", json={**body, "rev": "舊的", "drafts": used}).status_code == 400
    assert c.post("/api/wizard/draft-list", json={}).json()[0]["n"] == 2                       # 試算和沒存成功都不刪
    assert c.post("/api/wizard/save", json={**body, "drafts": used}).status_code == 200
    (left,) = c.post("/api/wizard/draft-list", json={}).json()
    got = c.post("/api/wizard/draft-load", json={"id": A}).json()
    assert left["n"] == 1 and got["rows"][0]["v"]["型號"] == "PM5560" and got["name"] == "水表"  # 有錯沒加入的留著
    back = c.post("/api/wizard/load", json={}).json()
    assert back["drafts"][0]["id"] == A
    body = {"rev": back["rev"], **{x: back[x] for x in ("site", "lines", "devices", "nodes")}}
    c.post("/api/wizard/save", json={**body, "drafts": [{"id": A, "rev": 1}]})                  # 別人改過的不動
    assert len(c.post("/api/wizard/draft-list", json={}).json()) == 1
    rev = c.post("/api/wizard/load", json={}).json()["rev"]
    c.post("/api/wizard/save", json={**body, "rev": rev, "drafts": [{"id": A, "rev": 2}]})
    assert c.post("/api/wizard/draft-list", json={}).json() == []


def test_only_people_who_may_change_settings(env):  # noqa: F811
    c, app, _ = env(client=("192.0.2.9", 5))
    calls = {"draft-list": {}, "draft-load": {"id": A}, "draft-save": {"id": A, "rows": []}, "draft-drop": {"id": A}}
    for path, body in calls.items():
        assert c.post(f"/api/wizard/{path}", json=body).status_code == 403, path
        assert c.post(f"/api/wizard/{path}", json={**body, "code": app.state.wizard.code}).status_code in (200, 400), path


def test_menu_words_are_filled_in_but_doubtful_ones_are_not():
    """貼上的「kw」「DPM-C530」換成選單上的寫法。要人確認的留原文。"""
    M = "Modbus（閘道器或網路電表）"
    rows = [{"s": "line", "n": 1, "v": {"連線名稱": "B1", "通訊格式": "modbus tcp", "IP 位址或網址": "10.0.0.1"}},
            {"s": "meter", "n": 1, "v": {"連線": "b1", "站號": "1", "型號": "dpm c530", "迴路名稱": "一"}},
            {"s": "meter", "n": 2, "v": {"連線": "B1", "站號": "2", "型號": "DPM-C530A", "迴路名稱": "二", "用途": "main"}},
            {"s": "point", "n": 1, "v": {"連線": "B1", "站號或設備 IP": "3", "設備名稱": "水表", "量測項目": "用水量", "單位": "m3", "點位位址": "40001", "位址寫法": "五位數，例如 40001", "資料型別": "uint32", "字組順序": "cdab"}},
            {"s": "point", "n": 2, "v": {"連線": "B1", "站號或設備 IP": "4", "設備名稱": "水表", "量測項目": "累積用水量", "單位": "xyz", "點位位址": "40001", "位址寫法": "五位數，例如 40001", "資料型別": "不確定"}}]
    r = intake.check(rows, EMPTY, TPL)
    m = [x.get("menu", {}) for x in r["rows"]]
    assert m[0] == {"通訊格式": M} and m[1] == {"連線": "B1", "型號": "台達 DPM-C530"} and m[2] == {"用途": "總表"}
    assert m[3]["資料型別"] == "整數 32 位元（不含負數）" and m[3]["字組順序"] == "CDAB（低字組在前）" and m[3]["量測項目"] in r["opts"]["量測項目"]
    assert m[3]["單位"] in r["opts"]["單位"][m[3]["量測項目"]] and "單位" not in m[4] and "資料型別" not in m[4]
    for x, k in zip(rows, m):                       # 換過之後結果一樣，也不會再換一次
        x["v"].update(k)
    again = intake.check(rows, EMPTY, TPL)
    assert [x["st"] for x in again["rows"]] == [x["st"] for x in r["rows"]] and not any("menu" in x for x in again["rows"])
    assert r["kinds"] == {"B1": M}


def test_the_file_is_plain_json_without_extras(d, tmp_path):
    d.save(A, 0, "x" * 90, True, [{**GW, "def": "[]"}], "")
    got = json.loads((tmp_path / drafts.FOLDER / f"{A}.json").read_text(encoding="utf-8"))
    assert len(got["name"]) == 60 and set(got["rows"][0]) == {"s", "n", "v"}
