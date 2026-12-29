"""用電預測用的氣溫：過去的來自案場的室外溫度點位或中央氣象署測站，未來一週的來自中央氣象署縣市預報。

中央氣象署開放資料可以商用，但每個使用者要自己申請免費的授權碼。連不上時預測照常，只是不看天氣。
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .files import write_text
from .templates import ConfigError
from .tls import context

log = logging.getLogger("meter_ems")
BASE = "https://opendata.cwa.gov.tw/api/v1/rest/datastore/"
WEEK, NOW, PAST = "F-D0047-091", "O-A0003-001", "C-B0024-001"       # 一週縣市預報、現在觀測、過去 30 天觀測
PLACES = ("基隆市", "臺北市", "新北市", "桃園市", "新竹市", "新竹縣", "苗栗縣", "臺中市", "彰化縣", "南投縣", "雲林縣", "嘉義市", "嘉義縣", "臺南市",
          "高雄市", "屏東縣", "宜蘭縣", "花蓮縣", "臺東縣", "澎湖縣", "金門縣", "連江縣")
TZ = timezone(timedelta(hours=8))
H, DAY = 3600, 86400
KEEP = 400 * DAY
MAX_BODY = 20_000_000
FULL = 20                           # 一天至少要有幾個小時的氣溫才算
PAIRS = 3                           # 預報和實測至少要對照幾天
FIRST_MISS = 1.5                    # 還沒累積夠對照之前，假設預報平均差幾度


@dataclass(frozen=True)
class WeatherConfig:
    point: str = ""                 # 室外溫度的迴路代號
    place: str = ""                 # 縣市
    station: str = ""               # 測站編號，沒有室外溫度計時用
    key: str = field(default="", repr=False)


def parse(d: dict | None, circuits) -> WeatherConfig | None:
    if not d:
        return None
    if not isinstance(d, dict):
        raise ConfigError("weather 的格式不對，請參考 README")
    point, place, station = (str(d.get(k) or "").strip() for k in ("point", "place", "station"))
    place = place.replace("台", "臺")
    if point and not any(c.id == point and "temp_c" in c.points for c in circuits):
        raise ConfigError(f"weather 的 point「{point}」不存在，或沒有溫度點位")
    if place and place not in PLACES:
        raise ConfigError(f"weather 的 place「{place}」要寫縣市名稱，例如 臺北市")
    if station and not re.fullmatch(r"[A-Za-z0-9]{3,10}", station):
        raise ConfigError("weather 的 station 要寫測站編號，例如 466920（臺北）")
    env, key = d.get("key_env"), str(d.get("key") or "").strip()
    if env:
        key = os.environ.get(str(env), "")
        if not key:
            raise ConfigError(f"weather：沒有設定環境變數 {env}")
    if (place or station) and not key:
        raise ConfigError("weather 要用中央氣象署的資料時，要有授權碼（key）")
    if not point and not station:
        raise ConfigError("weather 要有 point（案場的室外溫度）或 station（氣象署測站編號），才知道過去的氣溫")
    return WeatherConfig(point, place, station, key)


# ---------------------------------------------------------------- 中央氣象署
def fetch(dataset: str, key: str, **query) -> dict:
    url = f"{BASE}{dataset}?" + urllib.parse.urlencode({"Authorization": key, "format": "JSON", **query})
    req = urllib.request.Request(url, headers={"User-Agent": f"meter-ems/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=20, context=context(strict=False)) as r:
            body = r.read(MAX_BODY + 1)
        if len(body) > MAX_BODY:
            raise ValueError("回應太大")
        return json.loads(body)
    except urllib.error.HTTPError as e:             # 錯誤訊息不能帶出網址，裡面有授權碼
        e.close()
        raise ValueError("授權碼不對或已經失效" if e.code in (401, 403) else f"氣象署回應 HTTP {e.code}") from None
    except (OSError, urllib.error.URLError) as e:
        why = re.sub(r"Authorization=[^&\s]+", "Authorization=…", str(getattr(e, "reason", e)))
        raise ValueError(f"連不到氣象署開放資料平臺（{why.replace(key, '…')[:120]}）") from None
    except json.JSONDecodeError:
        raise ValueError("氣象署的回應不是 JSON") from None


def _low(d):
    """欄位名稱的大小寫，新舊版不同，一律轉小寫。"""
    if isinstance(d, dict):
        return {str(k).lower(): _low(v) for k, v in d.items()}
    return [_low(x) for x in d] if isinstance(d, list) else d


def _temp(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if -30 < x < 50 else None              # -99 之類是缺測


def _when(v) -> int | None:
    try:
        t = datetime.fromisoformat(str(v).strip())
    except ValueError:
        return None
    return int((t if t.tzinfo else t.replace(tzinfo=TZ)).timestamp())


def week(data: dict, place: str) -> dict[int, float]:
    """縣市預報 → {整點: 平均溫度}。"""
    found: dict[int, float] = {}
    todo = [_low(data)]
    while todo:
        x = todo.pop()
        if isinstance(x, list):
            todo += x
        elif isinstance(x, dict):
            if str(x.get("locationname", "")).replace("台", "臺") == place and isinstance(x.get("weatherelement"), list):
                for el in x["weatherelement"]:
                    if el.get("elementname") not in ("平均溫度", "T"):
                        continue
                    for t in el.get("time") or []:
                        a, b = _when(t.get("starttime")), _when(t.get("endtime"))
                        vals = t.get("elementvalue")
                        v = next((n for i in (vals if isinstance(vals, list) else [vals]) if isinstance(i, dict) for k in ("temperature", "value") if (n := _temp(i.get(k))) is not None), None)
                        if a and b and v is not None and 0 < b - a <= DAY:
                            found |= {h: v for h in range(-(-a // H) * H, b, H)}
            else:
                todo += [v for v in x.values() if isinstance(v, (dict, list))]
    if not found:
        raise ValueError(f"氣象署的預報裡找不到{place}的平均溫度")
    return found


def observed(data: dict, station: str) -> dict[int, float]:
    """觀測資料 → {整點: 氣溫}。現在觀測和過去 30 天的層級不同，只認「時間」和「氣溫」這兩個欄位。"""
    out: dict[int, float] = {}

    def walk(x, sid):
        if isinstance(x, list):
            for i in x:
                walk(i, sid)
        elif isinstance(x, dict):
            here = x.get("stationid") or (x.get("station") if isinstance(x.get("station"), dict) else {}).get("stationid") if not isinstance(x.get("station"), list) else None
            sid = str(here or sid)
            when = x.get("datetime") or (x.get("obstime") if isinstance(x.get("obstime"), dict) else {}).get("datetime")
            el = next((x[k] for k in ("weatherelement", "weatherelements") if isinstance(x.get(k), dict)), x)
            t, v = _when(when) if when else None, _temp(el.get("airtemperature"))
            if t and v is not None and sid in ("", station):
                out[t // H * H] = v
            for k in x.values():
                walk(k, sid)
    walk(_low(data), "")
    if not out:
        raise ValueError(f"氣象署的觀測資料裡找不到測站 {station} 的氣溫，請核對測站編號")
    return out


# ---------------------------------------------------------------- 保管與更新
class Weather:
    """每小時更新一次，存在 data/weather.json。預報也留下來，之後和實測對照，才知道這裡的預報通常差幾度。"""

    def __init__(self, cfg: WeatherConfig | None, folder: Path, day0, clock=time.time, get=fetch):
        self.cfg, self.day0, self.clock, self.get = cfg, day0, clock, get
        self.path = Path(folder) / "weather.json"
        self.obs: dict[int, float] = {}
        self.ahead: dict[int, float] = {}           # 最新的預報，每小時一筆
        self.said: dict[int, float] = {}            # {日期: 當天第一次拿到的隔天預報平均}
        self.at, self.error, self.filled = 0.0, "", ""
        self.lock, self.stop_flag, self.thread = threading.Lock(), threading.Event(), None
        self._load()

    @property
    def online(self) -> bool:
        return self.cfg is not None and bool(self.cfg.key)

    def _load(self) -> None:
        who = [self.cfg.place, self.cfg.station] if self.cfg else []
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if d.get("who") != who:                 # 換了縣市或測站，舊的不能混用
                return
            self.obs, self.ahead, self.said = ({int(k): float(v) for k, v in d[n].items()} for n in ("obs", "ahead", "said"))
            self.at, self.filled = float(d["at"]), str(d.get("filled", ""))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.obs, self.ahead, self.said = {}, {}, {}

    def update(self) -> None:
        """抓一次。一項失敗不影響另一項。"""
        now, bad, c = self.clock(), [], self.cfg
        obs, ahead = {}, {}
        if c.station:
            jobs = [(NOW, {"StationId": c.station})] + ([(PAST, {"StationID": c.station})] if self.filled != c.station else [])
            for name, q in jobs:
                try:
                    obs |= observed(self.get(name, c.key, **q), c.station)
                    if name == PAST:
                        self.filled = c.station
                except ValueError as e:
                    if name == NOW:                 # 補過去 30 天只是錦上添花，下次再試
                        bad.append(str(e))
        if c.place:
            try:
                ahead = week(self.get(WEEK, c.key, LocationName=c.place), c.place)
            except ValueError as e:
                bad.append(str(e))
        with self.lock:
            self.obs = {t: v for t, v in {**self.obs, **obs}.items() if t > now - KEEP and t <= now}
            if ahead:
                self.ahead, self.at = ahead, now
                d = self.day0(now) + DAY
                if (m := mean_day(ahead, d)) is not None:
                    self.said.setdefault(d, m)
            self.said = {d: v for d, v in self.said.items() if d > now - KEEP}
            self.error = "；".join(dict.fromkeys(bad))
            text = json.dumps({"who": [c.place, c.station], "at": self.at, "filled": self.filled, "obs": self.obs, "ahead": self.ahead, "said": self.said})
        try:
            write_text(self.path, text)
        except OSError as e:
            log.warning("氣溫資料寫不進去：%s", e)

    def _run(self) -> None:
        while not self.stop_flag.is_set():
            try:
                self.update()
            except Exception:                       # 對方改格式也不能影響收集
                self.error = "氣象署的資料格式和預期不同"
                log.exception("更新氣溫失敗")
            self.stop_flag.wait(600 if self.error else H)

    def start(self) -> None:
        if self.online:
            self.thread = threading.Thread(target=self._run, daemon=True, name="weather")
            self.thread.start()

    def stop(self) -> None:
        self.stop_flag.set()
        if self.thread:
            self.thread.join(2)

    # ---------- 給預測用 ----------
    def past(self) -> dict[int, float]:
        """測站每天的平均氣溫。"""
        with self.lock:
            obs = dict(self.obs)
        return {d: m for d in sorted({self.day0(t) for t in obs}) if (m := mean_day(obs, d)) is not None}

    def coming(self, real: dict[int, float], today: dict[int, float]) -> dict | None:
        """接下來幾天的平均氣溫，換算成和 real（預測所用的室外溫度）同一個基準。today：今天已經過去的每小時實測。"""
        now = self.clock()
        with self.lock:
            ahead, said, at = dict(self.ahead), dict(self.said), self.at
        if not ahead or now - at > 12 * H:          # 太久沒更新，不能當成現在的預報
            return None
        diff, then = [], {}                         # then：以前每一天，用當時拿到的預報和當時已知的差距換算的氣溫
        for d in sorted(said):
            if len(diff) >= PAIRS:
                then[d] = said[d] + sum(diff[-30:]) / len(diff[-30:])
            if d in real:
                diff.append(real[d] - said[d])
        diff = diff[-30:]
        if len(diff) < PAIRS:
            return {"days": {}, "pairs": len(diff)}
        bias = sum(diff) / len(diff)
        miss = max(.5, (sum((x - bias) ** 2 for x in diff) / (len(diff) - 1)) ** .5)
        if len(diff) < 14:
            miss = max(miss, FIRST_MISS)
        hours = {t: v + bias for t, v in ahead.items()} | today
        d0 = self.day0(now)
        days = {d: m for i in range(8) if (m := mean_day(hours, d := d0 + i * DAY)) is not None}
        return {"days": days, "pairs": len(diff), "bias": bias, "miss": miss, "then": then}


def mean_day(hours: dict[int, float], d: int) -> float | None:
    v = [hours[t] for t in range(d, d + DAY, H) if t in hours]
    return sum(v) / len(v) if len(v) >= FULL else None
