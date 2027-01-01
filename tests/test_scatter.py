"""散佈圖迴歸線、公式與 R²（任務單 24-3：S1）。"""
from tests.test_heat import _heat_vm


def test_scatter_regression_known_lines_and_bounds():
    """S1：已知直線（正斜率、負斜率、很小斜率、帶雜訊）、舊設定預設畫線、線不超出資料範圍、用文字色且無提示。"""
    out = _heat_vm("""
const run = async (opts, pts) => {
  const o = {...W.TYPES.scatter.opts, x: 'm1:temp_c', y: 'm1:power_kw', ...opts};
  const g = async () => ({
    bucket: 900,
    series: [
      {key: 'm1:temp_c', points: pts.map(([x, , i]) => [D0 + i * 900, x])},
      {key: 'm1:power_kw', points: pts.map(([, y, i]) => [D0 + i * 900, y])},
    ],
  });
  const m = await W.TYPES.scatter.data(o, g, {page: null, w: 600, h: 400, colors: () => ['#2685ff']});
  const opt = m.blocks[0].option;
  const text = m.blocks.find((b) => b.type === 'text').text;
  return {series: opt.series, text, rows: m.table.rows.length};
};

// 1. 完美正斜率：y = 3.21x + 45.6（12 點）
const pos = Array.from({length: 12}, (_, i) => [10 + i * 2, 3.21 * (10 + i * 2) + 45.6, i]);
// 2. 負斜率：y = -2.5x + 100（12 點）
const neg = Array.from({length: 12}, (_, i) => [5 + i, -2.5 * (5 + i) + 100, i]);
// 3. 很小的斜率：y = 0.00342x - 12.5（12 點）
const tiny = Array.from({length: 12}, (_, i) => [100 + i * 50, 0.00342 * (100 + i * 50) - 12.5, i]);
// 4. 極小的斜率（< 1e-4）：y = 2.5e-5 x + 10（不能顯示成 0）
const micro = Array.from({length: 12}, (_, i) => [1000 * i, 2.5e-5 * (1000 * i) + 10, i]);
// 5. 帶明顯雜訊的資料（10 點，R² 介於 0.7 與 0.9 之間，避免四捨五入成 1.00）
const noisy = [
  [1, 6, 0], [2, 3, 1], [3, 9, 2], [4, 7, 3], [5, 13, 4],
  [6, 11, 5], [7, 18, 6], [8, 15, 7], [9, 21, 8], [10, 19, 9],
];
// 6. 舊設定沒寫 fit 欄位（直接呼叫不帶 fit）：仍要畫迴歸線
const legacy = await W.TYPES.scatter.data({range: '7d', x: 'm1:temp_c', y: 'm1:power_kw'}, async () => ({
  bucket: 900,
  series: [
    {key: 'm1:temp_c', points: pos.map(([x, , i]) => [D0 + i * 900, x])},
    {key: 'm1:power_kw', points: pos.map(([, y, i]) => [D0 + i * 900, y])},
  ],
}), {page: null, w: 600, h: 400, colors: () => ['#2685ff']});

return {
  pos: await run({}, pos),
  neg: await run({}, neg),
  tiny: await run({}, tiny),
  micro: await run({}, micro),
  noisy: await run({}, noisy),
  legacySeries: legacy.blocks[0].option.series.length,
  legacyText: legacy.blocks[1].text,
  ink: ctx.Theme.chart().ink,
};
""")
    # 1. 正斜率公式、R²、兩行結構、線段起訖嚴格為 [minX, maxX]、文字色、無提示
    p = out["pos"]
    assert len(p["series"]) == 2
    line = p["series"][1]
    assert line["type"] == "line" and line["silent"] is True and line["tooltip"]["show"] is False
    assert line["lineStyle"]["color"] == out["ink"]
    assert line["data"][0][0] == 10 and line["data"][1][0] == 32
    assert abs(line["data"][0][1] - (3.21 * 10 + 45.6)) < 1e-9
    assert abs(line["data"][1][1] - (3.21 * 32 + 45.6)) < 1e-9
    lines = p["text"].split("\n")
    assert len(lines) == 2
    assert lines[0] == "y = 3.21x + 45.6，R² 1.00"
    assert "相關係數 1.00" in lines[1]

    # 2. 負斜率（用減號 −）
    assert out["neg"]["text"].split("\n")[0] == "y = −2.5x + 100，R² 1.00"

    # 3. 很小斜率與負截距（不變成 0）
    assert out["tiny"]["text"].split("\n")[0] == "y = 0.00342x − 12.5，R² 1.00"

    # 4. 極小斜率（< 1e-4）顯示科學記號，不顯示成 0
    micro_eq = out["micro"]["text"].split("\n")[0]
    assert "2.5×10⁻⁵x + 10" in micro_eq and "R² 1.00" in micro_eq

    # 5. 帶雜訊資料：與 Python 獨立手算 OLS 斜率、截距、R² 核對
    xs = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    ys = [6, 3, 9, 7, 13, 11, 18, 15, 21, 19]
    mx, my = sum(xs) / 10, sum(ys) / 10
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sx = sum((x - mx) ** 2 for x in xs)
    sy = sum((y - my) ** 2 for y in ys)
    slope, inter, r2 = sxy / sx, my - (sxy / sx) * mx, sxy * sxy / (sx * sy)
    assert out["noisy"]["text"].split("\n")[0] == f"y = {slope:.3g}x + {inter:.3g}，R² {r2:.2f}"
    assert out["noisy"]["series"][1]["data"][0][0] == 1 and out["noisy"]["series"][1]["data"][1][0] == 10

    # 6. 舊設定沒寫 fit 也會畫線
    assert out["legacySeries"] == 2 and "y = 3.21x + 45.6" in out["legacyText"]


def test_scatter_regression_four_edge_cases():
    """S1 表格 4 種情況：不到 10 點、橫軸全同、縱軸全同（含 IEEE 754 小數 0.3）、取消勾選。"""
    out = _heat_vm("""
const run = async (opts, pts) => {
  const o = {...W.TYPES.scatter.opts, x: 'm1:temp_c', y: 'm1:power_kw', ...opts};
  const g = async () => ({
    bucket: 900,
    series: [
      {key: 'm1:temp_c', points: pts.map(([x, , i]) => [D0 + i * 900, x])},
      {key: 'm1:power_kw', points: pts.map(([, y, i]) => [D0 + i * 900, y])},
    ],
  });
  const m = await W.TYPES.scatter.data(o, g, {page: null, w: 600, h: 400, colors: () => ['#2685ff']});
  return {series: m.blocks[0].option.series, text: m.blocks.find((b) => b.type === 'text').text};
};

// 1. 不到 10 個時段（9 點）
const few = Array.from({length: 9}, (_, i) => [i, 2 * i + 1, i]);
// 2. 橫軸全部一樣（12 點，含 0.3 測浮點精度）
const sameX = Array.from({length: 12}, (_, i) => [0.3, 10 + i, i]);
// 3. 縱軸全部一樣（12 點，含 0.3 測浮點精度）
const sameY = Array.from({length: 12}, (_, i) => [10 + i, 0.3, i]);
// 4. 沒有勾選畫迴歸線（fit: false）
const offPts = Array.from({length: 12}, (_, i) => [i, 3 * i + 5, i]);

return {
  few: await run({}, few),
  sameX: await run({}, sameX),
  sameY: await run({}, sameY),
  off: await run({fit: false}, offPts),
};
""")
    # 1. 不到 10 個時段：不畫線，第一行提示
    assert len(out["few"]["series"]) == 1
    assert out["few"]["text"].split("\n")[0] == "資料不到 10 個時段，不畫迴歸線"

    # 2. 橫軸全部一樣：不畫線，第一行提示
    assert len(out["sameX"]["series"]) == 1
    assert out["sameX"]["text"].split("\n")[0] == "橫軸的值都一樣，算不出迴歸線"

    # 3. 縱軸全部一樣：畫水平線，R² 寫「—」
    assert len(out["sameY"]["series"]) == 2
    assert out["sameY"]["series"][1]["data"] == [[10, 0.3], [21, 0.3]]
    assert out["sameY"]["text"].split("\n")[0] == "y = 0.3，R² —"

    # 4. 沒有勾選：不畫線、不寫公式和原因，只有原本一行
    assert len(out["off"]["series"]) == 1
    assert "\n" not in out["off"]["text"]
    assert out["off"]["text"].startswith("相關係數 ")


def test_scatter_constant_float_noise_and_tiny_variation():
    """第 1 輪必改 2：固定值經平均後差在小數第 15 位仍視為相同；微小真變化（0.001～0.002）不能誤判。"""
    out = _heat_vm("""
const run = async (pts) => {
  const o = {...W.TYPES.scatter.opts, x: 'm1:temp_c', y: 'm1:power_kw'};
  const g = async () => ({
    bucket: 900,
    series: [
      {key: 'm1:temp_c', points: pts.map(([x, , i]) => [D0 + i * 900, x])},
      {key: 'm1:power_kw', points: pts.map(([, y, i]) => [D0 + i * 900, y])},
    ],
  });
  const m = await W.TYPES.scatter.data(o, g, {page: null, w: 600, h: 400, colors: () => ['#2685ff']});
  return {nSeries: m.blocks[0].option.series.length, first: m.blocks.find((b) => b.type === 'text').text.split('\\n')[0]};
};

const flatX = Array.from({length: 15}, (_, i) => [23.1 + (i % 3 - 1) * 3.5e-15, 10 + i * 2, i]);
const flatY = Array.from({length: 15}, (_, i) => [10 + i * 2, 23.1 + (i % 3 - 1) * 3.5e-15, i]);
const tinyReal = Array.from({length: 12}, (_, i) => [0.001 + i * 0.0001, 2 * (0.001 + i * 0.0001) + 1, i]);
return {flatX: await run(flatX), flatY: await run(flatY), tinyReal: await run(tinyReal)};
""")
    assert out["flatX"]["nSeries"] == 1 and out["flatX"]["first"] == "橫軸的值都一樣，算不出迴歸線"
    assert out["flatY"]["nSeries"] == 2 and out["flatY"]["first"] == "y = 23.1，R² —"
    assert out["tinyReal"]["nSeries"] == 2 and out["tinyReal"]["first"] == "y = 2x + 1，R² 1.00"

