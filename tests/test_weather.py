"""用電預測納入天氣。氣象署的回應依公開文件的格式寫成，沒有用真的授權碼連過。"""
import json
import math
import random
import time
from datetime import datetime, timedelta, timezone

import pytest
from test_forecast import D0, DAY, NOW, weekend
from test_monthly import make  # noqa: F401
from test_virtual import KW
from test_wizard import env  # noqa: F401

from meter_ems import config, tls, weather
from meter_ems.templates import ConfigError
from meter_ems.weather import Weather, WeatherConfig, observed, week

TZ = timezone(timedelta(hours=8))
_r = random.Random(3)
AIR = {D0 + i * DAY: 25 + 5 * math.sin(i / 5) + _r.uniform(-1.5, 1.5) for i in range(-130, 20)}
day0 = lambda t: int((t + 8 * 3600) // DAY * DAY - 8 * 3600)
iso = lambda t: datetime.fromtimestamp(t, TZ).isoformat()


def forecast_json(place="臺北市", old=False, shift=0.0):
    """目前（大寫開頭）和舊版（小寫開頭）兩種寫法。"""
    a0 = D0 + 6 * 3600 if NOW - D0 < 18 * 3600 else D0 + 18 * 3600
    spans = [(max(a0, 0) + i * 43200, a0 + (i + 1) * 43200) for i in range(14)]
    if old:
        el = {"elementName": "T", "time": [{"startTime": iso(a), "endTime": iso(b), "elementValue": [{"value": str(AIR[day0(a)] + shift), "measures": "攝氏度"}]} for a, b in spans]}
        return {"records": {"locations": [{"location": [{"locationName": "高雄市", "weatherElement": []}, {"locationName": place, "weatherElement": [el]}]}]}}
    el = {"ElementName": "平均溫度", "Time": [{"StartTime": iso(a), "EndTime": iso(b), "ElementValue": [{"Temperature": f"{AIR[day0(a)] + shift:.2f}"}]} for a, b in spans]}
    return {"records": {"Locations": [{"LocationsName": "臺灣", "Location": [{"LocationName": place, "WeatherElement": [{"ElementName": "最高溫度", "Time": []}, el]}]}]}}


def now_json(station="466920", temp="27.4"):
    return {"records": {"Station": [{"StationName": "臺北", "StationId": station, "ObsTime": {"DateTime": iso(NOW)}, "WeatherElement": {"Weather": "晴", "AirTemperature": temp}}]}}


def test_parse_forecast_and_observations():
    for old in (False, True):
        got = week(forecast_json(old=old), "臺北市")
        d = D0 + 2 * DAY
        assert got[d + 12 * 3600] == pytest.approx(AIR[d], abs=.01) and len(got) == 14 * 12
    with pytest.raises(ValueError, match="花蓮縣"):
        week(forecast_json(), "花蓮縣")
    assert list(observed(now_json(), "466920").values()) == [27.4]
    past = {"records": {"location": [{"station": {"StationID": "466920"}, "stationObsTimes": {"stationObsTime": [
        {"DateTime": iso(D0 + h * 3600), "weatherElements": {"AirTemperature": str(20 + h)}} for h in range(3)]}}]}}
    assert observed(past, "466920") == {D0 + h * 3600: 20.0 + h for h in range(3)}
    for bad in (now_json("467490"), now_json(temp="-99"), {}):
        with pytest.raises(ValueError, match="測站"):
            observed(bad, "466920")


@pytest.mark.parametrize("w,word", [
    ({"place": "臺北市", "key": "k"}, "point"), ({"point": "x"}, "不存在"), ({"point": "a", "place": "臺北市"}, "授權碼"), ({"point": "a", "place": "台北", "key": "k"}, "縣市"),
    ({"station": "../x", "key": "k"}, "station"), ({"station": "466920", "key_env": "NOPE_KEY"}, "NOPE_KEY"),
])
def test_config_errors(w, word, monkeypatch):
    monkeypatch.delenv("NOPE_KEY", raising=False)
    d = {"lines": [{"id": "L", "host": "h"}], "devices": [{"id": "a", "line": "L", "unit": 1, "template": "eyc-ths307"}]}
    with pytest.raises(ConfigError, match=word):
        config.parse(d | {"weather": w})
    s = config.parse(d | {"weather": {"point": "a", "place": "台中市", "key": "abc-secret"}})
    assert s.weather.place == "臺中市" and "abc-secret" not in repr(s.weather)


def test_update_keeps_going_and_remembers(tmp_path):
    cfg, asked = WeatherConfig("", "臺北市", "466920", "k"), []

    def get(name, key, **q):
        asked.append(name)
        if name == weather.PAST:
            raise ValueError("還沒開放")
        return now_json() if name == weather.NOW else forecast_json()
    w = Weather(cfg, tmp_path, day0, get=get)
    w.update()
    assert not w.error and w.obs and D0 + DAY in w.said
    again = Weather(cfg, tmp_path, day0, get=get)                   # 重新啟動後接著用
    assert again.obs == w.obs and again.ahead == w.ahead and again.said == w.said
    assert Weather(WeatherConfig("", "高雄市", "466920", "k"), tmp_path, day0).obs == {}         # 換了地方就不能混用
    again.get = lambda name, key, **q: now_json() if name == weather.NOW else (_ for _ in ()).throw(ValueError("連不到"))
    again.update()
    assert "連不到" in again.error and again.ahead                  # 預報抓不到，先用上次的
    again.clock = lambda: time.time() + 13 * 3600
    assert again.coming({}, {}) is None                             # 太舊就不用


def test_key_never_appears_in_errors(monkeypatch):
    def boom(req, **_):
        raise OSError("failed " + req.full_url)
    monkeypatch.setattr(weather.urllib.request, "urlopen", boom)
    for key in ("CWA-SECRET-123", "CWA SECRET/+=1"):                 # 有符號的會先編碼才放進網址
        with pytest.raises(ValueError) as e:
            weather.fetch(weather.WEEK, key)
        assert "SECRET" not in str(e.value) and "連不到" in str(e.value)


def test_tls_still_checks_the_server():
    import ssl
    c = tls.context(strict=False)
    assert c.verify_mode == ssl.CERT_REQUIRED and c.check_hostname and c.get_ca_certs() is not None


# ---------------------------------------------------------------- 預測
def cooling(per=.06):
    """超過 22°C 後，每高 1°C 上班日多用 6%。"""
    def kw(k, t):
        d = day0(t)
        busy = not weekend(t) and 8 <= (t - d) / 3600 < 18
        return KW[k] * (1 if busy else .2) * (1 + per * max(0, AIR[d] - 22))
    return kw


def ask(make, days=80, per=.06, said=5, bias=1.0, online=True, sensor=True, off=0.0):  # noqa: F811
    c = make(kw=cooling(per), start=D0 - days * DAY, end=NOW)
    fc = c.app.state.forecast
    w = fc.weather
    w.cfg = WeatherConfig("", "臺北市" if online else "", "466920", "k") if sensor else None
    w.obs = {D0 + i * DAY + h * 3600: AIR[D0 + i * DAY] for i in range(-days, 0) for h in range(24)}
    if online:
        w.get = lambda name, key, **q: now_json(temp=str(AIR[D0])) if name != weather.WEEK else forecast_json(shift=-bias)       # 縣市預報比現場低 1 度
        w.filled = "466920"
        w.said = {D0 - i * DAY: AIR[D0 - i * DAY] - bias + off * (-1) ** i for i in range(1, said + 1)}      # off：預報忽高忽低幾度
        w.update()
    return c.get("/api/forecast").json(), c


def test_forecast_follows_the_weather(make):  # noqa: F811
    r, c = ask(make)
    x = r["weather"]
    assert x["on"] and x["days"] >= 5 and x["error"] < x["plain"] * .5 and "每高 1°C" in x["text"], x
    plain, _ = ask(make, sensor=False, online=False)
    assert not plain["weather"]["on"] and plain["weather"]["days"] == 0
    want = lambda d: sum(cooling()("m", t) / 4 for t in range(d, d + DAY, 900))
    use = [d for d in range(1, 7) if str(r["days"][d]["day"]) in x["temps"]]
    miss = lambda rep: sum(abs(rep["days"][i]["kwh"] - want(rep["days"][i]["day"])) for i in use)
    assert len(use) >= 5 and miss(r) < miss(plain) * .3
    for i in use:
        assert r["days"][i]["lo"] <= want(r["days"][i]["day"]) <= r["days"][i]["hi"]
        assert x["temps"][str(r["days"][i]["day"])] == pytest.approx(AIR[r["days"][i]["day"]], abs=.8)      # 1 度的差已經校正；預報每 12 小時一段，跨日會差一點
        assert r["days"][i]["kw_lo"] <= r["days"][i]["kw"] <= r["days"][i]["kw_hi"]
    assert c.get("/api/report/forecast").status_code == 200


def test_weather_is_ignored_when_it_does_not_help(make):  # noqa: F811
    r, _ = ask(make, per=0)
    assert r["ready"] and r["weather"]["days"] == 0 and r["weather"]["why"]
    r, _ = ask(make, days=20)
    assert r["ready"] and r["weather"]["days"] == 0 and "28 天" in r["weather"]["why"]
    r, _ = ask(make, said=1)
    assert r["ready"] and r["weather"]["days"] <= 0 and (r["weather"]["days"] < 0 or "對照" in r["weather"]["why"])


def test_bad_temperature_forecast_is_not_trusted(make):  # noqa: F811
    """事後的實際氣溫很準，不代表事前的預報準：預報常差好幾度時不能採用，誤差也不能報得太好看。"""
    good, _ = ask(make, said=20)
    fair, _ = ask(make, said=20, off=1)
    bad, _ = ask(make, said=20, off=6)
    assert good["weather"]["on"] and good["weather"]["error"] < fair["weather"]["error"] < fair["weather"]["plain"]
    assert bad["weather"]["days"] == 0 and "預報的誤差" in bad["weather"]["why"]


def test_past_guesses_use_what_was_known_then(make):  # noqa: F811
    a, _ = ask(make, said=5)
    plain, _ = ask(make, sensor=False, online=False)
    old = {x["day"]: x["guess"] for x in plain["history"]}
    changed = [x["day"] for x in a["history"] if x["guess"] != old[x["day"]]]
    assert changed and min(changed) >= D0 - 2 * DAY                  # 要先有 3 天對照，之後的日子才有當時的預報可用


def test_works_without_internet(make):  # noqa: F811
    r, _ = ask(make, online=False)
    assert r["ready"] and r["weather"]["days"] in (0, -1) and not r["weather"]["temps"]


def test_backtest_never_sees_future_temperature(make):  # noqa: F811
    _, c = ask(make, online=False)
    f = c.app.state.forecast
    f.temps = dict(AIR)
    hist = {D0 - i * DAY: 1000 + 50 * AIR[D0 - i * DAY] for i in range(1, 41)}
    a = f.predict(hist, D0 + DAY, "p")
    f.temps = {d: (v if d < D0 else 99) for d, v in AIR.items()}
    assert f.predict(hist, D0 + DAY, "p") == a and f.predict(hist, D0 + DAY, "t") != a


def test_wizard_sets_weather(env):  # noqa: F811
    c, _, f = env()
    d = c.post("/api/wizard/load", json={}).json()
    assert d["weather"]["saved"] is False and "臺北市" in d["places"]
    b = {k: d[k] for k in ("rev", "site", "lines", "devices")} | {"weather": {"station": "466920", "place": "臺北市", "key": "CWA-SECRET"}}
    assert c.post("/api/wizard/save", json=b).json()["saved"]
    d = c.post("/api/wizard/load", json={}).json()
    assert d["weather"]["saved"] and "CWA-SECRET" not in json.dumps(d) and config.load(f).weather.key == "CWA-SECRET"
    assert c.post("/api/wizard/save", json=b | {"rev": d["rev"], "weather": d["weather"] | {"place": "高雄市"}}).json()["saved"]
    assert config.load(f).weather == WeatherConfig("", "高雄市", "466920", "CWA-SECRET")
    d = c.post("/api/wizard/load", json={}).json()
    c.post("/api/wizard/save", json=b | {"rev": d["rev"], "weather": {"station": "", "place": "", "point": ""}})
    assert "CWA-SECRET" not in f.read_text(encoding="utf-8")
