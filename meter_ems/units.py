"""單位表：現場的設備用什麼單位，就選什麼單位，程式換算成標準單位再存。

資料庫永遠存標準單位（每個維度的第一個）。標準值＝設備的值 × k ＋ add。
換算常數用精確定義；冷凍噸用 3.517 kW，和 chiller.py、README 一致。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

GAL_US, GAL_UK, FT3 = 3.785411784, 4.54609, 28.316846592        # 公升
FT, LB, HP = .3048, .45359237, .74569987158227022               # 公尺、公斤、kW（550 ft·lbf/s）
BTU, CAL = 1055.05585262, 4.1868                                # 焦耳
RT = 3.517                                                      # kW


@dataclass(frozen=True)
class Unit:
    id: str
    name: str
    k: float = 1.0
    add: float = 0.0


def _u(*rows) -> dict[str, Unit]:
    return {r[0]: Unit(*r) for r in rows}


# 維度 → 可以選的單位。第一個是標準單位，其他的公制在前、英制在後。同一種寫法在不同維度用同一個代號
UNITS: dict[str, dict[str, Unit]] = {
    "power": _u(("kw", "kW"), ("w", "W", .001), ("mw", "MW", 1000), ("hp", "HP（馬力）", HP)),
    "reactive": _u(("kvar", "kvar"), ("var", "var", .001), ("mvar", "Mvar", 1000)),
    "apparent": _u(("kva", "kVA"), ("va", "VA", .001), ("mva", "MVA", 1000)),
    "energy": _u(("kwh", "kWh"), ("wh", "Wh", .001), ("mwh", "MWh", 1000), ("gwh", "GWh", 1e6)),
    "reactive_energy": _u(("kvarh", "kvarh"), ("varh", "varh", .001), ("mvarh", "Mvarh", 1000)),
    "current": _u(("a", "A"), ("ma", "mA", .001), ("ka", "kA", 1000)),
    "voltage": _u(("v", "V"), ("mv", "mV", .001), ("kv", "kV", 1000)),
    "water_flow": _u(("lpm", "LPM"), ("lps", "L/s（LPS）", 60), ("lph", "L/h", 1 / 60), ("m3h", "m³/h（CMH）", 1000 / 60), ("m3min", "m³/min", 1000),
                     ("m3d", "m³/day（CMD）", 1000 / 1440), ("gpm_us", "GPM（美制）", GAL_US), ("gpm_uk", "GPM（英制）", GAL_UK), ("cfm", "ft³/min", FT3)),
    "volume": _u(("m3", "m³"), ("l", "L", .001), ("gal_us", "加侖（美制）", GAL_US / 1000), ("gal_uk", "加侖（英制）", GAL_UK / 1000), ("ft3", "ft³", FT3 / 1000)),
    "thermal": _u(("kw", "kW"), ("w", "W", .001), ("mw", "MW", 1000), ("rt", "RT（美制冷凍噸）", RT), ("kcalh", "kcal/h", CAL / 3600), ("mcalh", "Mcal/h", CAL / 3.6),
                  ("btuh", "BTU/h", BTU / 3.6e6), ("mbh", "MBH（千 BTU/h）", BTU / 3600)),
    "heat": _u(("kwh", "kWh"), ("mwh", "MWh", 1000), ("rth", "RTh（美制冷凍噸時）", RT), ("mj", "MJ", 1 / 3.6), ("gj", "GJ", 1000 / 3.6), ("kcal", "kcal", CAL / 3600),
               ("mcal", "Mcal", CAL / 3.6), ("btu", "BTU", BTU / 3.6e6), ("mmbtu", "MMBTU（百萬 BTU）", BTU / 3.6)),
    "temperature": _u(("c", "°C"), ("k", "K（絕對溫度）", 1, -273.15), ("f", "°F", 5 / 9, -160 / 9)),
    "temp_diff": _u(("k", "K"), ("f", "°F 溫差", 5 / 9)),                      # 溫差只乘 5/9，不減 32
    "air_flow": _u(("m3h", "CMH"), ("m3min", "CMM（m³/min）", 60), ("m3s", "CMS（m³/s）", 3600), ("lps", "L/s", 3.6), ("cfm", "CFM（ft³/min）", FT3 * .06)),
    "speed": _u(("ms", "m/s"), ("kmh", "km/h", 1 / 3.6), ("fpm", "ft/min", FT / 60)),
    "pressure": _u(("kpa", "kPa"), ("pa", "Pa", .001), ("hpa", "hPa", .1), ("mpa", "MPa", 1000), ("bar", "bar", 100), ("mbar", "mbar", .1), ("kgcm2", "kgf/cm²", 98.0665),
                   ("mh2o", "mH₂O", 9.80665), ("mmh2o", "mmH₂O", .00980665), ("mmhg", "mmHg", .133322387415), ("psi", "psi", 6.894757293168361), ("inh2o", "inH₂O", .24908891)),
    "gas_volume": _u(("m3", "m³"), ("l", "L", .001), ("ft3", "ft³", FT3 / 1000)),
    "gas_flow": _u(("m3h", "m³/h"), ("lpm", "L/min", .06), ("cfh", "ft³/h", FT3 / 1000)),
    "normal_volume": _u(("nm3", "Nm³"),),
    "normal_flow": _u(("nm3h", "Nm³/h"), ("nlpm", "NL/min", .06)),
    "mass": _u(("kg", "kg"), ("t", "t（公噸）", 1000), ("lb", "lb", LB)),
    "mass_flow": _u(("kgh", "kg/h"), ("th", "t/h（公噸/時）", 1000), ("lbh", "lb/h", LB)),
    "oil_volume": _u(("l", "L"), ("m3", "m³", 1000), ("gal_us", "加侖（美制）", GAL_US), ("gal_uk", "加侖（英制）", GAL_UK)),
    "oil_flow": _u(("lph", "L/h"), ("lpm", "L/min", 60), ("m3h", "m³/h", 1000), ("gph_us", "加侖/時（美制）", GAL_US)),
    "ppm": _u(("ppm", "ppm"),),
    "dust": _u(("ugm3", "µg/m³"), ("mgm3", "mg/m³", 1000)),
    "conductivity": _u(("uscm", "µS/cm"), ("mscm", "mS/cm", 1000)),
    "mgl": _u(("mgl", "mg/L"),),
    "turbidity": _u(("ntu", "NTU"),),
    "ph": _u(("ph", "pH"),),
    "percent": _u(("pct", "%"), ("ratio", "0–1 的比例", 100)),
    "frequency": _u(("hz", "Hz"), ("khz", "kHz", 1000)),
    "rpm": _u(("rpm", "rpm"),),
    "hours": _u(("h", "h"), ("min", "分鐘", 1 / 60), ("s", "秒", 1 / 3600)),
    "length": _u(("m", "m"), ("cm", "cm", .01), ("mm", "mm", .001)),
    "none": _u(("", ""),),                                                   # 功因、狀態、計算值：沒有單位
}


def standard(dim: str) -> Unit:
    return next(iter(UNITS[dim].values()))


def choices(dim: str) -> list[tuple[str, str, str, float, float]]:
    """圖表可以換成哪些單位來顯示：(代號, 選單上的名稱, 圖上的短名稱, k, add)，第一個是標準單位。

    只有一種的不給選。「0–1 的比例」是設備的寫法，不是人看圖用的單位，也不給選。
    """
    have = [u for u in UNITS[dim].values() if u.id != "ratio"]
    short = [u.name.split("（")[0] for u in have]
    return [(u.id, u.name, s if short.count(s) == 1 else u.name, u.k, u.add) for u, s in zip(have, short)] if len(have) > 1 else []


# ---------------------------------------------------------------- 看懂別人寫的單位
_SAME = {   # 其他寫法 → 單位代號。鍵是整理過的小寫；查的時候只看該量測項目能用的單位
    "l/s": "lps", "公升/秒": "lps", "l/sec": "lps", "l/min": "lpm", "公升/分": "lpm", "公升/分鐘": "lpm", "lit/min": "lpm", "l/h": "lph", "l/hr": "lph", "公升/時": "lph", "公升/小時": "lph",
    "cmh": "m3h", "m3/h": "m3h", "m3/hr": "m3h", "立方公尺/時": "m3h", "立方公尺/小時": "m3h", "噸/時": "m3h", "噸/小時": "m3h", "cmm": "m3min", "m3/min": "m3min", "立方公尺/分": "m3min",
    "cms": "m3s", "m3/s": "m3s", "cmd": "m3d", "m3/d": "m3d", "m3/day": "m3d", "噸/日": "m3d", "噸/天": "m3d", "立方公尺/日": "m3d", "usgpm": "gpm_us", "gpm(us)": "gpm_us", "gpm(美制)": "gpm_us", "us gpm": "gpm_us",
    "igpm": "gpm_uk", "gpm(uk)": "gpm_uk", "gpm(英制)": "gpm_uk", "ukgpm": "gpm_uk", "ft3/min": "cfm", "立方英尺/分": "cfm", "scfm": "", "cfh": "cfh", "ft3/h": "cfh", "ft3/hr": "cfh",
    "立方公尺": "m3", "cbm": "m3", "公升": "l", "liter": "l", "liters": "l", "litre": "l", "加侖(美制)": "gal_us", "usgal": "gal_us", "加侖(英制)": "gal_uk", "ukgal": "gal_uk", "立方英尺": "ft3", "cf": "ft3",
    "馬力": "hp", "安培": "a", "安": "a", "amp": "a", "amps": "a", "伏特": "v", "伏": "v", "volt": "v", "volts": "v", "瓦": "w", "watt": "w", "watts": "w", "千瓦": "kw", "千瓦時": "kwh", "kw·h": "kwh", "kw-h": "kwh", "kw.h": "kwh",
    "kvar-h": "kvarh", "冷凍噸": "rt", "冷凍噸時": "rth", "usrt": "rt", "ton": "rt", "rt(美制)": "rt", "rt(美制冷凍噸)": "rt", "rt·h": "rth", "rt-h": "rth", "usrth": "rth", "ton-h": "rth", "tonh": "rth", "btu/h": "btuh", "btu/hr": "btuh", "kbtu/h": "mbh", "kbtu/hr": "mbh", "kcal/h": "kcalh", "kcal/hr": "kcalh", "千卡/時": "kcalh", "千卡": "kcal", "大卡": "kcal",
    "°c": "c", "degc": "c", "攝氏": "c", "°f": "f", "degf": "f", "華氏": "f", "kelvin": "k", "°k": "k", "δ°c": "k", "δk": "k", "δ°f": "f", "°f溫差": "f",
    "m/s": "ms", "公尺/秒": "ms", "m/sec": "ms", "km/h": "kmh", "km/hr": "kmh", "公里/時": "kmh", "ft/min": "fpm", "kg/cm2": "kgcm2", "kgf/cm2": "kgcm2", "公斤/平方公分": "kgcm2", "psig": "psi", "psia": "psi",
    "mh2o": "mh2o", "maq": "mh2o", "mwc": "mh2o", "mmaq": "mmh2o", "mmwc": "mmh2o", "inwc": "inh2o", "inwg": "inh2o", "in.w.c.": "inh2o", "in.w.g.": "inh2o", "in w.c.": "inh2o", "torr": "mmhg",
    "nm3/h": "nm3h", "nm3/hr": "nm3h", "nl/min": "nlpm", "公斤": "kg", "公噸": "t", "噸": "t", "ton(公制)": "t", "磅": "lb", "lbs": "lb", "kg/h": "kgh", "kg/hr": "kgh", "公斤/時": "kgh", "t/h": "th", "t/hr": "th", "公噸/時": "th", "lb/h": "lbh", "lb/hr": "lbh",
    "ug/m3": "ugm3", "μg/m3": "ugm3", "mg/m3": "mgm3", "us/cm": "uscm", "μs/cm": "uscm", "ms/cm": "mscm", "mg/l": "mgl", "百分比": "pct", "%": "pct", "%rh": "pct", "percent": "pct", "比例": "ratio", "0-1": "ratio",
    "赫茲": "hz", "r/min": "rpm", "轉/分": "rpm", "小時": "h", "時": "h", "hr": "h", "hrs": "h", "hour": "h", "hours": "h", "分": "min", "分鐘": "min", "mins": "min", "minutes": "min", "秒": "s", "sec": "s", "seconds": "s",
    "公尺": "m", "米": "m", "公分": "cm", "公厘": "mm", "毫米": "mm",
}
_BY_DIM = {     # 同一個字在不同量測項目是不同單位
    "度": {"energy": "kwh", "volume": "m3", "gas_volume": "m3", "temperature": "c", "temp_diff": "k"},
    "噸": {"volume": "m3"}, "t": {"volume": "m3"}, "噸/時": {"mass_flow": "th"}, "噸/小時": {"mass_flow": "th"}, "t/h": {"water_flow": "m3h"},
    "℃": {"temp_diff": "k"}, "°c": {"temp_diff": "k"}, "c": {"temp_diff": "k"},
    "rt": {"heat": ""}, "ton": {"mass": "", "volume": ""}, "kwh": {},
}
_ASK = {    # 認得，但要人再看一眼：(採用的單位, 提醒)
    "gpm": ("gpm_us", "GPM 有美制和英制，先當成美制，請核對"), "gal": ("gal_us", "加侖有美制和英制，先當成美制，請核對"), "加侖": ("gal_us", "加侖有美制和英制，先當成美制，請核對"),
    "gallon": ("gal_us", "加侖有美制和英制，先當成美制，請核對"), "gallons": ("gal_us", "加侖有美制和英制，先當成美制，請核對"), "gph": ("gph_us", "加侖有美制和英制，先當成美制，請核對"),
    "rt": ("rt", "冷凍噸有美制和日制，先當成美制（3.517 kW），請核對"), "冷凍噸": ("rt", "冷凍噸有美制和日制，先當成美制（3.517 kW），請核對"), "ton": ("rt", "ton 先當成美制冷凍噸（3.517 kW），請核對"),
    "psig": ("psi", "錶壓和絕對壓力不會自動換算，照設備的數值存"), "psia": ("psi", "錶壓和絕對壓力不會自動換算，照設備的數值存"),
    "mbtu": ("", "MBTU 有人指千 BTU、有人指百萬 BTU，請自己選"), "mbtu/h": ("", "MBTU 有人指千 BTU、有人指百萬 BTU，請自己選"), "mbtuh": ("", "MBTU 有人指千 BTU、有人指百萬 BTU，請自己選"),
    "scfm": ("", "SCFM 是標準狀態的流量，不能直接換算，請先確認設備的說明書"),
}
# 大寫 M 是百萬、小寫 m 是千分之一，差十億倍：大小寫沒寫對就不猜
_CASE = {"mw": {"MW"}, "mwh": {"MWh", "MWH"}, "mvar": {"Mvar", "MVar", "MVAr", "MVAR"}, "mvarh": {"Mvarh", "MVarh", "MVArh", "MVARH", "MVARh"}, "mva": {"MVA"}, "ma": {"mA"}, "mv": {"mV"},
         "mpa": {"MPa", "MPA"}, "mj": {"MJ"}, "mcal": {"Mcal", "MCAL", "MCal"}, "mcal/h": {"Mcal/h", "Mcal/hr", "MCAL/H"}, "mcalh": {"Mcalh"}}


def tidy(text: str) -> str:
    """全形、上標、希臘字母的不同寫法統一成同一種。"""
    t = unicodedata.normalize("NFKC", str(text or "")).strip()
    t = t.replace("µ", "μ").replace("º", "°").replace("Δ", "δ").replace("／", "/").replace("每", "/").replace("–", "-")
    return re.sub(r"\s+", "", t)


def find(text: str, dim: str) -> tuple[str | None, str]:
    """把人或設備寫的單位對到單位代號：(代號, 提醒)。

    代號 None 表示不能確定，要人自己選；提醒不是空白就要標黃請人核對。空白當成標準單位。
    """
    raw = tidy(text)
    have = UNITS[dim]
    if not raw:
        return standard(dim).id, ""
    low = raw.lower()
    exact = {tidy(u.name): u.id for u in have.values()}
    if raw in exact:
        return exact[raw], _ASK.get(low, ("", ""))[1]
    if low in _CASE and raw not in _CASE[low]:
        return None, f"「{text}」的大小寫分不出是百萬（M）還是千分之一（m），請自己選"
    if low in _ASK:
        uid, note = _ASK[low]
        if not uid or uid in have:
            return uid or None, note
    if low in _BY_DIM and dim in _BY_DIM[low] and _BY_DIM[low][dim] in have:
        return _BY_DIM[low][dim], ""
    for uid in (_SAME.get(low), low.replace("/hr", "/h"), low.replace("/", ""), {tidy(u.name).lower(): u.id for u in have.values()}.get(low)):
        if uid and uid in have:
            return uid, ""
    return None, f"「{text}」不是這個量測項目能用的單位，可以選 {names(dim)}"


def doubtful(text: str) -> bool:
    """這個字看起來是單位，但有兩種可能（mw、gpm、ton），一定要請人看一眼。"""
    low = tidy(text).lower()
    return low in _CASE or low in _ASK


def names(dim: str) -> str:
    return "、".join(u.name for u in UNITS[dim].values() if u.name) or "（沒有單位）"
