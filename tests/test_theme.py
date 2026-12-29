"""任務單 C（淺色、深色、跟隨系統與 8 組新配色）靜態與對比測試。"""
import math
import re
from pathlib import Path

from fastapi.testclient import TestClient

from meter_ems import config
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store

WEB = Path(__file__).parent.parent / "meter_ems" / "web"
DEMO = Path(__file__).parent.parent / "sites" / "demo.yaml"

# 任務單 D 4.4 定案的 8 組配色（淺色底 #ffffff、深色底 #131c2e）
EXPECTED_PALETTES = {
    "delta": ("台達藍",
              ["#0373eb", "#0f7675", "#1822a3", "#004934", "#659aba", "#614884"],
              ["#2685ff", "#8cf1fb", "#676ba5", "#00dda2", "#58a8c6", "#cbbcff"]),
    "fresh": ("森林",
              ["#1eaa36", "#797837", "#00a59e", "#256500", "#247184", "#483c0e"],
              ["#3e8343", "#e2ea00", "#15f6d4", "#57b71e", "#15a1c2", "#c0bc80"]),
    "warm": ("暖陽",
             ["#b68e03", "#e05d93", "#62067c", "#612c00", "#646f00", "#8c4b74"],
             ["#fde482", "#bc3181", "#fecaff", "#a95f01", "#a6b604", "#ff73bd"]),
    "nature": ("大地",
               ["#622b01", "#396227", "#ab9145", "#194758", "#836b58", "#3ba391"],
               ["#8a6a54", "#90bf80", "#fadb90", "#3596ab", "#c88b58", "#89eeda"]),
    "vivid": ("鮮明",
              ["#9803f9", "#125d00", "#fd1e98", "#019af0", "#829e02", "#133781"],
              ["#9809fb", "#3ac526", "#c92376", "#1dc0ff", "#c7e722", "#7682e7"]),
    "soft": ("柔和",
             ["#c07c8f", "#1e5b3a", "#7469a4", "#747836", "#489eb7", "#653b64"],
             ["#ffc6d4", "#7fc095", "#b2aded", "#9b8c49", "#97e6ff", "#a37bae"]),
    "wall": ("大螢幕",
             ["#09727b", "#d033bb", "#374300", "#520090", "#12a962", "#4792ff"],
             ["#80fffd", "#fb69d4", "#a5f507", "#d9c1ff", "#13cb7c", "#4aaaff"]),
    "safe": ("色盲友善",
             ["#bb388e", "#646700", "#0271e7", "#3ba48d", "#6726af", "#004651"],
             ["#b7368b", "#827200", "#086de1", "#01ba99", "#b68afd", "#9dedff"]),
}

# Machado, Oliveira & Fernandes (2009) 嚴重度 1.0 紅綠色盲線性 RGB 轉換矩陣
CVD_MATRICES = {
    "protan": (
        (0.152286, 1.052583, -0.204868),
        (0.114503, 0.786281, 0.099216),
        (-0.003882, -0.048116, 1.051998),
    ),
    "deutan": (
        (0.367322, 0.860646, -0.227968),
        (0.280085, 0.672501, 0.047413),
        (-0.011820, 0.042940, 0.968881),
    ),
}

COLOR_RE = re.compile(
    r"(?<!&)#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})(?![0-9a-zA-Z_-])"
    r"|\b(?:rgba?|hsla?)\s*\("
)


def _srgb_to_lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _hex_to_lin(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return tuple(_srgb_to_lin(int(h[i:i + 2], 16) / 255.0) for i in (0, 2, 4))


def _contrast(a: str, b: str) -> float:
    la = sum(w * c for w, c in zip((0.2126, 0.7152, 0.0722), _hex_to_lin(a)))
    lb = sum(w * c for w, c in zip((0.2126, 0.7152, 0.0722), _hex_to_lin(b)))
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _lin_to_oklab(r: float, g: float, b: float) -> tuple[float, float, float]:
    l_ = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_ = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_ = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    lc, mc, sc = math.cbrt(max(0.0, l_)), math.cbrt(max(0.0, m_)), math.cbrt(max(0.0, s_))
    return (
        0.2104542553 * lc + 0.7936177850 * mc - 0.0040720468 * sc,
        1.9779984951 * lc - 2.4285922050 * mc + 0.4505937099 * sc,
        0.0259040371 * lc + 0.7827717662 * mc - 0.8086757660 * sc,
    )


def _delta_e(a: str, b: str, cvd: str | None = None) -> float:
    def conv(h: str) -> tuple[float, float, float]:
        r, g, bl = _hex_to_lin(h)
        if cvd:
            m = CVD_MATRICES[cvd]
            r, g, bl = (
                max(0.0, min(1.0, m[0][0] * r + m[0][1] * g + m[0][2] * bl)),
                max(0.0, min(1.0, m[1][0] * r + m[1][1] * g + m[1][2] * bl)),
                max(0.0, min(1.0, m[2][0] * r + m[2][1] * g + m[2][2] * bl)),
            )
        return _lin_to_oklab(r, g, bl)
    x, y = conv(a), conv(b)
    return math.dist(x, y) * 100.0


def _parse_css_vars() -> tuple[dict[str, str], dict[str, str], str]:
    css = (WEB / "style.css").read_text(encoding="utf-8")
    m_dark = re.search(r"^:root\{([^}]+)\}", css, re.M)
    m_light = re.search(r'^:root\[data-theme="light"\]\{([^}]+)\}', css, re.M)
    assert m_dark and m_light
    parse = lambda block: dict(re.findall(r"--([a-z0-9-]+):\s*([^;]+)", block))
    rest = css[:m_dark.start()] + css[m_dark.end():m_light.start()] + css[m_light.end():]
    return parse(m_dark.group(1)), parse(m_light.group(1)), rest


def _parse_palettes() -> dict[str, tuple[str, list[str], list[str]]]:
    js = (WEB / "theme.js").read_text(encoding="utf-8")
    m = re.search(r"const PALETTES = \{([\s\S]*?)\n  \};", js)
    assert m, "theme.js 缺少 PALETTES 定義"
    out = {}
    for km in re.finditer(r"(\w+):\s*\['([^']+)',\s*\[([^\]]+)\],\s*\[([^\]]+)\]", m.group(1)):
        hexes = lambda s: re.findall(r"#[0-9a-fA-F]{6}", s)
        out[km.group(1)] = (km.group(2), hexes(km.group(3)), hexes(km.group(4)))
    return out


def test_no_hardcoded_colors_outside_allowed_files():
    _, _, css_rest = _parse_css_vars()
    assert not COLOR_RE.findall(css_rest), f"style.css 變數區外出現寫死色碼：{COLOR_RE.findall(css_rest)}"
    offenders = {}
    for p in sorted(WEB.iterdir()):
        if p.is_dir() or p.name in ("theme.js", "style.css"):
            continue
        text = p.read_text(encoding="utf-8")
        # 略過純註解行，只掃實際程式碼與樣式
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
        hits = COLOR_RE.findall(code)
        if hits:
            offenders[p.name] = hits
    assert not offenders, f"允許清單外有寫死色碼：{offenders}"


def test_css_contrast_for_light_and_dark():
    dark, light, _ = _parse_css_vars()
    assert light["card"] == "#ffffff" and dark["card"] == "#131c2e"
    for mode, v in (("dark", dark), ("light", light)):
        for k in ("ink", "muted", "nav", "nav-hover", "link", "good", "warn", "bad"):
            for bg in ("card", "page", "side"):
                ratio = _contrast(v[k], v[bg])
                assert ratio >= 4.5, f"{mode} 文字 --{k}({v[k]}) 在 --{bg}({v[bg]}) 對比 {ratio:.2f} < 4.5"
        for k in ("strong", "sel-border", "c1", "c2", "c3", "c4", "bar-warn", "bar-bad", "lamp-on", "lamp-off", "prev", "ev", "focus"):
            for bg in ("card", "page"):
                ratio = _contrast(v[k], v[bg])
                assert ratio >= 3.0, f"{mode} 線條/邊界 --{k}({v[k]}) 在 --{bg}({v[bg]}) 對比 {ratio:.2f} < 3.0"
        for fg, bg in (("btn-ink", "btn"), ("btn-ink", "btn-hover"), ("sel-ink", "sel"), ("bad", "banner-bg"),
                       ("bad", "tag-bad-bg"), ("warn", "tag-warn-bg"), ("tag-info-ink", "tag-info-bg"), ("ev-ink", "ev")):
            ratio = _contrast(v[fg], v[bg])
            assert ratio >= 4.5, f"{mode} 元件 --{fg}({v[fg]}) 在 --{bg}({v[bg]}) 對比 {ratio:.2f} < 4.5"


def test_palettes_match_spec_and_separation():
    pals = _parse_palettes()
    assert pals == EXPECTED_PALETTES
    for pid, (_, light_cols, dark_cols) in pals.items():
        for mode, cols, bg in (("light", light_cols, "#ffffff"), ("dark", dark_cols, "#131c2e")):
            assert len(cols) == 6
            for c in cols:
                assert _contrast(c, bg) >= 3.0, f"{pid} {mode} {c} 在 {bg} 對比不足 3:1"
            for i in range(len(cols) - 1):
                assert _delta_e(cols[i], cols[i + 1]) >= 15.0, f"{pid} {mode} 相鄰 {i}/{i+1} 色差不足"
                for cvd in ("protan", "deutan"):
                    assert _delta_e(cols[i], cols[i + 1], cvd) >= 8.0, f"{pid} {mode} 相鄰 {i}/{i+1} {cvd} 色差不足"
            for i in range(len(cols)):
                for j in range(i + 1, len(cols)):
                    assert _delta_e(cols[i], cols[j]) >= 13.0, f"{pid} {mode} {i}/{j} 色差不足"
                    for cvd in ("protan", "deutan"):
                        assert _delta_e(cols[i], cols[j], cvd) >= 6.0, f"{pid} {mode} {i}/{j} {cvd} 色差不足"


def test_index_loads_theme_before_stylesheet_and_serves(tmp_path):
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert html.index('src="theme.js"') < html.index('href="style.css"')
    assert 'id="theme-pick"' in html
    site = config.load(DEMO)
    st = Store(tmp_path / "t.db")
    st.register(site.point_ids())
    try:
        c = TestClient(create_app(site, st, Collector(site, st)))
        assert c.get("/theme.js").status_code == 200
        assert "PALETTES" in c.get("/theme.js").text
    finally:
        st.db.close()
