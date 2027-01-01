"""一週 7 天疊圖，附數值表（任務單 24-7）。"""
import calendar
import io
import json

import openpyxl
from fastapi.testclient import TestClient

from meter_ems.server import create_app
from meter_ems.store import B15
from tests.test_heat import NoLines, make_site, put
from tests.test_tree_pick import _boards_points_harness
from tests.test_widgets_layout import WEB, _run_node

DAY, OFF = 86400, 8 * 3600


def _ts(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> int:
    return calendar.timegm((y, m, d, hh, mm, 0)) - OFF


def _js(name: str) -> str:
    return json.dumps((WEB / name).read_text(encoding="utf-8"))


def _week_vm(body: str, now_ts: int, *, circuits=None, own_names=None, theme_mode="dark", palette="default") -> dict:
    """載入真實的 theme / zoom / plot / widgets，可自訂 circuits、ownName、深淺色與配色。"""
    from meter_ems.quantities import QUANTITIES
    from meter_ems.units import choices

    qs = {
        k: {
            "name": v.name, "unit": v.unit, "group": v.group, "digits": v.digits,
            "counter": v.counter, "use": v.use, "states": v.states, "dim": v.dim,
            "units": [] if v.states else choices(v.dim),
        }
        for k, v in QUANTITIES.items()
    }
    if circuits is None:
        circuits = [
            {"id": "m1", "name": "冰機1", "role": "branch", "category": "空調",
             "quantities": ["power_kw", "energy_kwh", "temp_c", "run_state"]},
            {"id": "m2", "name": "照明表", "role": "branch", "category": "照明",
             "quantities": ["energy_kwh"]},
            {"id": "w1", "name": "自來水表", "role": "branch", "category": "公設",
             "quantities": ["water_m3"]},
            {"id": "t1", "name": "外氣溫度計", "role": "sensor", "category": "環境",
             "quantities": ["temp_c"]},
            {"id": "v1", "name": "空調占比", "role": "virtual", "category": "空調",
             "quantities": ["power_kw", "calc"]},
        ]
    site = {
        "name": "測試廠", "utc_offset_h": 8, "categories": ["空調", "照明", "公設", "環境"],
        "places": [], "equips": [], "boards": {}, "quantities": qs, "circuits": circuits,
    }
    own_map = own_names or {}
    return _run_node(f"""
const vm = require('node:vm');
const SITE = {json.dumps(site, ensure_ascii=False)};
const OWN = {json.dumps(own_map, ensure_ascii=False)};
const NOW = {now_ts};
let downloads = [];
const ctx = {{
  SITE, DAY: 86400, ME: {{user: {{role: 'viewer'}}}},
  nowS: () => NOW,
  nf: (v, d = 0) => v == null ? '—' : Number(v).toLocaleString('en-US', {{minimumFractionDigits: d, maximumFractionDigits: d}}),
  esc: (s) => String(s ?? '').replace(/[&<>"']/g, (c) => `&#${{c.charCodeAt(0)}};`),
  local: (t) => new Date((t + 28800) * 1000),
  toDate: (t) => new Date((t + 28800) * 1000).toISOString().slice(0, 10),
  hm: (t) => new Date((t + 28800) * 1000).toISOString().slice(11, 16),
  md: (t) => {{ const d = new Date((t + 28800) * 1000); return (d.getUTCMonth() + 1) + '/' + d.getUTCDate(); }},
  kwh: (v) => v == null ? '—' : Number(v).toLocaleString('en-US', {{maximumFractionDigits: 1}}),
  isGroup: (id) => id === 'total' || id.startsWith('cat.'),
  groupName: (s) => s.startsWith('cat.') ? s.slice(4) : s,
  circuitOf: (id) => SITE.circuits.find((c) => c.id === id),
  ownName: (k) => OWN[k] || '',
  qOf: (k) => k.slice(k.lastIndexOf(':') + 1),
  numbered: (x) => x || [],
  full: (v) => Math.round(v * 100) + '%',
  api: async () => ({{}}),
  Blob: class FakeBlob {{ constructor(parts, opts) {{ this.textVal = parts.join(''); this.opts = opts; }} }},
  URL: {{ createObjectURL: (b) => b.textVal, revokeObjectURL() {{}} }},
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  addEventListener() {{}}, removeEventListener() {{}},
  localStorage: {{getItem: () => null, setItem() {{}}}},
  getComputedStyle: () => ({{getPropertyValue: () => '#131c2e'}}),
  document: {{
    documentElement: {{dataset: {{theme: {json.dumps(theme_mode)}}}}},
    addEventListener() {{}},
    querySelectorAll: () => [],
    createElement: (tag) => ({{ tag, click() {{ downloads.push({{download: this.download, content: this.href}}); }} }}),
  }},
  console, setTimeout: () => 0, clearTimeout() {{}},
}};
vm.createContext(ctx);
for (const [src, name] of [
  [{_js("theme.js")}, 'Theme'],
  [{_js("zoom.js")}, 'Zoom'],
  [{_js("plot.js")}, 'Plot'],
  [{_js("widgets.js")}, 'Widgets'],
  [{_js("board_layout.js")}, 'BoardLayout'],
]) vm.runInContext(src + `\\nglobalThis.${{name}} = ${{name}};`, ctx);
const W = ctx.Widgets, Zoom = ctx.Zoom, Theme = ctx.Theme, BL = ctx.BoardLayout;
const {{toDate, local, md, hm}} = ctx;
const makeCtx = (extra = {{}}) => ({{
  page: null, win: null, w: 640, h: 240, big: false, forPng: false, safe: false,
  colors: () => Theme.palette({json.dumps(palette)}),
  eight: () => Theme.extend(Theme.palette({json.dumps(palette)})),
  ...extra,
}});
(async () => {{
{body}
}})().then((r) => console.log(JSON.stringify(r))).catch((e) => {{ console.error(e); process.exit(1); }});
""")


def test_week_registration_order_and_min_size():
    """小部件註冊：代號 week、放在圖表熱圖後面、預設 6×5、最小 4×4、可切表格且不倒序、檢視者可看。"""
    out = _week_vm("""
      const keys = Object.keys(W.TYPES);
      const t = W.TYPES.week;
      return {
        exists: !!t,
        afterHeat: keys.indexOf('week') === keys.indexOf('heat') + 1,
        name: t?.name, cat: t?.cat, size: t?.size, every: t?.every, page: t?.page, eng: !!t?.eng,
        opts: t?.opts, fields: t?.fields,
        minSize: BL.MIN_SIZES.week,
        inTabular: W.TABULAR.has('week'),
        inTimeDesc: W.TIME_DESC.has('week'),
        spanText: W.spanText({type: 'week', opts: {}}),
      };
    """, _ts(2026, 12, 31, 12, 0))
    assert out["exists"] is True
    assert out["afterHeat"] is True
    assert out["name"] == "一週疊圖" and out["cat"] == "圖表"
    assert out["size"] == [6, 5] and out["minSize"] == [4, 4]
    assert out["every"] == 300 and out["page"] is True and out["eng"] is False
    assert out["opts"] == {"point": "total:power_kw"}
    assert out["fields"] == [{"k": "point", "t": "points", "n": "點位", "max": 1, "one": True, "counter": True}]
    assert out["inTabular"] is True and out["inTimeDesc"] is False
    assert out["spanText"] == "最近 7 天"


def test_which_seven_days_all_modes_and_cross_year():
    """看哪 7 天：無整頁時間、翻期往復、每一種整頁時間、不跟著整頁時間、自訂 1 天／超過 7 天、跨年、上個月標題檔名。"""
    # 2026-12-15 14:30（同一年）與 2027-01-01 10:00（跨年）
    dec15 = _ts(2026, 12, 15, 14, 30)
    jan1 = _ts(2027, 1, 1, 10, 0)

    out_same = _week_vm("""
      const cfg = {type: 'week', opts: {point: 'total:power_kw'}};
      const ownCfg = {type: 'week', opts: {point: 'total:power_kw', own_time: true}};
      const spanOf = (w) => [toDate(w.from), toDate(w.end - 86400), Math.round((w.end - w.from) / 86400), w.label, w.file, w.png, w.fixed];

      const own = spanOf(W.windowOf(cfg, null, null, null, NOW));
      // 翻前一期兩次再翻回兩次
      const f1 = W.stepFlip(cfg, null, -1, NOW);
      const f2 = W.stepFlip(cfg, f1, -1, NOW);
      const b1 = W.stepFlip(cfg, f2, 1, NOW);
      const b2 = W.stepFlip(cfg, b1, 1, NOW);
      const wF1 = spanOf(W.windowOf(cfg, null, f1, null, NOW));
      const wF2 = spanOf(W.windowOf(cfg, null, f2, null, NOW));
      const fi0 = W.flipInfo(cfg, null, null, NOW);
      const fi1 = W.flipInfo(cfg, null, f1, NOW);

      // 整頁時間每一種選項 + 自訂 1 天 + 自訂超過 7 天
      const pages = {};
      for (const s of ['today', 'yesterday', '7d', '30d', 'month', 'last_month', '2026-12-10~2026-12-10', '2026-11-01~2026-12-12']) {
        const pg = Zoom.pageRange(s, NOW, 28800);
        pages[s] = spanOf(W.windowOf(cfg, pg, null, null, NOW));
      }
      // own_time 忽略整頁時間，且可單獨翻期
      const lmPg = Zoom.pageRange('last_month', NOW, 28800);
      const ownIgnore = spanOf(W.windowOf(ownCfg, lmPg, null, null, NOW));
      const fiFollow = W.flipInfo(cfg, lmPg, null, NOW);
      const fiOwn = W.flipInfo(ownCfg, lmPg, null, NOW);

      // 實際下載 CSV 檔名驗證：整頁時間「上個月」時檔名是最後 7 天，不是「上個月」
      W.csv(cfg, {table: {head: ['時間'], rows: [['0 點']]}}, null, lmPg, null, null);
      const lastMonthFile = downloads.at(-1).download;

      return {own, f1, f2, b1, b2, wF1, wF2, fi0, fi1, pages, ownIgnore, fiFollow, fiOwn, lastMonthFile};
    """, dec15)

    assert out_same["own"] == ["2026-12-09", "2026-12-15", 7, "最近 7 天", "20261209-20261215", "12/9–12/15", False]
    assert out_same["wF1"] == ["2026-12-02", "2026-12-08", 7, "12/2–12/8", "20261202-20261208", "12/2–12/8", True]
    assert out_same["wF2"] == ["2026-11-25", "2026-12-01", 7, "11/25–12/1", "20261125-20261201", "11/25–12/1", True]
    assert out_same["b1"] == out_same["f1"]
    assert out_same["b2"] is None
    assert out_same["fi0"] == {"show": True, "canPrev": True, "canNext": False, "why": "", "flipped": False, "backText": "回到現在"}
    assert out_same["fi1"] == {"show": True, "canPrev": True, "canNext": True, "why": "", "flipped": True, "backText": "回到現在"}

    pages = out_same["pages"]
    assert pages["today"] == ["2026-12-09", "2026-12-15", 7, "12/9–12/15", "20261209-20261215", "12/9–12/15", False]
    assert pages["yesterday"] == ["2026-12-08", "2026-12-14", 7, "12/8–12/14", "20261208-20261214", "12/8–12/14", True]
    assert pages["7d"] == ["2026-12-09", "2026-12-15", 7, "12/9–12/15", "20261209-20261215", "12/9–12/15", False]
    assert pages["30d"] == ["2026-12-09", "2026-12-15", 7, "12/9–12/15", "20261209-20261215", "12/9–12/15", False]
    assert pages["month"] == ["2026-12-09", "2026-12-15", 7, "12/9–12/15", "20261209-20261215", "12/9–12/15", False]
    assert pages["last_month"] == ["2026-11-24", "2026-11-30", 7, "11/24–11/30", "20261124-20261130", "11/24–11/30", True]
    assert "上個月" not in pages["last_month"][3] and "上個月" not in pages["last_month"][5]
    assert pages["2026-12-10~2026-12-10"] == ["2026-12-04", "2026-12-10", 7, "12/4–12/10", "20261204-20261210", "12/4–12/10", True]
    assert pages["2026-11-01~2026-12-12"] == ["2026-12-06", "2026-12-12", 7, "12/6–12/12", "20261206-20261212", "12/6–12/12", True]
    assert out_same["ownIgnore"] == out_same["own"]
    assert out_same["fiFollow"]["show"] is False and out_same["fiOwn"]["show"] is True
    assert out_same["lastMonthFile"] == "測試廠_一週疊圖_20261124-20261130.csv"

    # 跨年（2027-01-01）
    out_cross = _week_vm("""
      const cfg = {type: 'week', opts: {point: 'total:power_kw'}};
      const spanOf = (w) => [toDate(w.from), toDate(w.end - 86400), Math.round((w.end - w.from) / 86400), w.label, w.file, w.png];
      return {
        own: spanOf(W.windowOf(cfg, null, null, null, NOW)),
        today: spanOf(W.windowOf(cfg, Zoom.pageRange('today', NOW, 28800), null, null, NOW)),
        lastMonth: spanOf(W.windowOf(cfg, Zoom.pageRange('last_month', NOW, 28800), null, null, NOW)),
        flipped: spanOf(W.windowOf(cfg, null, W.stepFlip(cfg, null, -1, NOW), null, NOW)),
      };
    """, jan1)
    assert out_cross["own"] == ["2026-12-26", "2027-01-01", 7, "最近 7 天", "20261226-20270101", "2026/12/26–2027/1/1"]
    assert out_cross["today"] == ["2026-12-26", "2027-01-01", 7, "2026/12/26–2027/1/1", "20261226-20270101", "2026/12/26–2027/1/1"]
    assert out_cross["lastMonth"] == ["2026-12-25", "2026-12-31", 7, "2026/12/25–2026/12/31", "20261225-20261231", "2026/12/25–2026/12/31"]
    assert out_cross["flipped"] == ["2026-12-19", "2026-12-25", 7, "2026/12/19–2026/12/25", "20261219-20261225", "2026/12/19–2026/12/25"]


def test_weekday_colors_palettes_and_colorblind_safe():
    """顏色跟著星期幾且翻期不變；8 組配色×深淺色前 7 色兩兩不同；色盲友善 7 種符號且虛線僅代表假日。"""
    now = _ts(2027, 1, 1, 10, 0)
    for mode in ("dark", "light"):
        out = _week_vm("""
          const mkDays = (startDay) => Array.from({length: 7}, (_, i) => ({
            day: startDay + i * 86400,
            holiday: [0, 6].includes(local(startDay + i * 86400).getUTCDay()),
            kw: Array.from({length: 24}, (_, h) => 50 + i * 5 + h),
          }));
          // 兩組不同起始星期幾的 7 天（週六開始 vs 週三開始）
          const dSat = mkDays(NOW - 10 * 3600 - 6 * 86400);  // 2026-12-26 (Sat) ~ 2027-01-01 (Fri)
          const dWed = mkDays(NOW - 10 * 3600 - 9 * 86400);  // 2026-12-23 (Wed) ~ 2026-12-29 (Tue)

          const byPalette = {};
          for (const pid of Object.keys(Theme.PALETTES)) {
            const c = {
              page: null, win: null, w: 700, h: 260, big: false, forPng: false,
              safe: pid === 'safe',
              colors: () => Theme.palette(pid),
              eight: () => Theme.extend(Theme.palette(pid)),
            };
            const m1 = await W.TYPES.week.data({point: 'total:power_kw'}, async () => ({days: dSat}), c);
            const m2 = await W.TYPES.week.data({point: 'total:power_kw'}, async () => ({days: dWed}), c);
            const lines1 = m1.blocks[0].option.series.filter((s) => s.type === 'line');
            const lines2 = m2.blocks[0].option.series.filter((s) => s.type === 'line');
            const map1 = Object.fromEntries(dSat.map((d, i) => [local(d.day).getUTCDay(), lines1[i].color]));
            const map2 = Object.fromEntries(dWed.map((d, i) => [local(d.day).getUTCDay(), lines2[i].color]));
            byPalette[pid] = {
              distinct: new Set(lines1.map((s) => s.color)).size,
              sameAcrossShift: JSON.stringify(map1) === JSON.stringify(map2),
              syms: lines1.map((s) => s.symbol),
              showSyms: lines1.map((s) => s.showSymbol),
              lineTypes: lines1.map((s) => s.lineStyle.type),
              holidays: dSat.map((d) => d.holiday),
            };
          }
          return byPalette;
        """, now, theme_mode=mode)
        assert len(out) == 8
        for pid, r in out.items():
            assert r["distinct"] == 7, (mode, pid, r)
            assert r["sameAcrossShift"] is True, (mode, pid, r)
            # 虛線只代表假日（色盲模式也一樣）
            expected_lt = ["dashed" if h else "solid" for h in r["holidays"]]
            assert r["lineTypes"] == expected_lt, (mode, pid, r)
            if pid == "safe":
                assert len(set(r["syms"])) == 7, (mode, r["syms"])
                assert all(r["showSyms"]) is True
            else:
                assert all(not x for x in r["showSyms"])


def test_missing_data_isolated_dots_today_and_comparison_rules():
    """缺資料（中間缺、整天缺、開頭沒資料、單一小時、剛過 0 點、剛過 1 點、全空）與最高最低比較規則。"""
    # 2026-12-31（週四）不同時間點
    noon = _ts(2026, 12, 31, 12, 30)
    just_past_0 = _ts(2026, 12, 31, 0, 15)
    just_past_1 = _ts(2026, 12, 31, 1, 15)
    d0 = _ts(2026, 12, 25, 0, 0)  # 週五 ~ 週四 (12/25..12/31)

    # 1. 中間缺 + 整天缺 + 單一小時 + 比較平手取較早 + 今天不參加比較
    out1 = _week_vm(f"""
      const d0 = {d0};
      const days = [
        // 12/25 (五) 完整 24h，平均 100
        {{day: d0 + 0 * 86400, holiday: false, kw: Array(24).fill(100)}},
        // 12/26 (六) 假日，完整 24h，平均 60（最低）
        {{day: d0 + 1 * 86400, holiday: true, kw: Array(24).fill(60)}},
        // 12/27 (日) 假日，完整 24h，平均 60（和 12/26 平手，應取較早的 12/26）
        {{day: d0 + 2 * 86400, holiday: true, kw: Array(24).fill(60)}},
        // 12/28 (一) 完整 24h，平均 100（和 12/25 平手，應取較早的 12/25）
        {{day: d0 + 3 * 86400, holiday: false, kw: Array(24).fill(100)}},
        // 12/29 (二) 中間缺 3 小時（h=2,3,4）且 h=5 是單獨一小時（h=4,6 都缺）；平均 200 但不參加比較！
        {{day: d0 + 4 * 86400, holiday: false, kw: Array.from({{length: 24}}, (_, h) => [2, 3, 4, 6].includes(h) ? null : 200)}},
        // 12/30 (三) 整天缺
        {{day: d0 + 5 * 86400, holiday: false, kw: Array(24).fill(null)}},
        // 12/31 (四) 今天到 12 點（h=0..11 有值，平均 300，不參加比較；h=12..23 還沒到不算缺）
        {{day: d0 + 6 * 86400, holiday: false, kw: Array.from({{length: 24}}, (_, h) => h < 12 ? 300 : null)}},
      ];
      const mSmall = await W.TYPES.week.data({{point: 'total:power_kw'}}, async () => ({{days}}), makeCtx({{w: 640, h: 240, big: false}}));
      const mBig = await W.TYPES.week.data({{point: 'total:power_kw'}}, async () => ({{days}}), makeCtx({{w: 960, h: 520, big: true}}));
      const opt = mBig.blocks[0].option;
      const lines = opt.series.filter((s) => s.type === 'line');
      const dots = opt.series.filter((s) => s.type === 'scatter');
      const fmtTbl = W.toTableBlocks({{type: 'week', opts: {{}}}}, mSmall, {{big: false}});
      return {{
        lineCount: lines.length,
        connectNullsAllFalse: lines.every((s) => s.connectNulls === false),
        legendCount: opt.legend.data.length,
        hasWholeMissingInLegend: opt.legend.data.includes('週三 12/30'),
        todayWidth: lines[6].lineStyle.width,
        otherWidth: lines[0].lineStyle.width,
        dots: dots.map((s) => ({{name: s.name, data: s.data}})),
        smallTexts: mSmall.blocks.filter((b) => b.type === 'text'),
        bigTexts: mBig.blocks.filter((b) => b.type === 'text'),
        tableTexts: fmtTbl.filter((b) => b.type === 'text'),
        tableSummaryAvg: mBig.table.rows[24],
        tableFormattedRow2: fmtTbl.find((b) => b.type === 'table').rows[2],
        tableFormattedAvg: fmtTbl.find((b) => b.type === 'table').rows[24],
      }};
    """, noon)

    assert out1["lineCount"] == 7 and out1["legendCount"] == 7
    assert out1["connectNullsAllFalse"] is True
    assert out1["hasWholeMissingInLegend"] is True
    assert out1["todayWidth"] > out1["otherWidth"]
    # 12/29 的 h=5 是前後都缺的單一小時，應畫出 scatter 點
    assert out1["dots"] == [{"name": "週二 12/29", "data": [[5, 200]]}]
    # 最高取平手中較早的 12/25（100），最低取平手中較早的 12/26（60）；12/29(200) 與今天(300)都不參加比較
    big_all = "\n".join(b["text"] for b in out1["bigTexts"])
    assert "總用電・平均最高 週五 12/25（100.0 kW），最低 週六 12/26（60.0 kW）" in big_all
    assert "粗線是今天，資料到 12 點；虛線是假日" in big_all
    assert "12/29 缺 4 小時、12/30 缺 24 小時的資料，平均只算有資料的時數" in big_all
    # 今天 12 點以後還沒到，不應報 12/31 缺資料
    assert "12/31 缺" not in big_all
    # 沒放大時收合成「⚠ 另有 2 項說明，放大後可看」（warn 色），切表格時展開全部
    small_texts = out1["smallTexts"]
    assert len(small_texts) == 2
    assert small_texts[1]["level"] == "warn"
    assert "另有 2 項說明，放大後可看" in small_texts[1]["text"]
    assert "\n".join(b["text"] for b in out1["tableTexts"]) == big_all
    # 表格缺資料為 '—'，平均只算有資料時數（12/29 平均仍是 200，不是 200*20/24；12/30 整天缺為 '—'）
    assert out1["tableFormattedRow2"][5] == "—" and out1["tableFormattedRow2"][6] == "—"
    assert out1["tableFormattedAvg"] == ["平均", "100.0", "60.0", "60.0", "100.0", "200.0", "—", "300.0"]

    # 2. 資料從中間才開始（12/25~12/27 沒有，12/28 10:00 才開始；之後 12/29 缺 2 小時）+ 完整日不到 2 天
    out2 = _week_vm(f"""
      const d0 = {d0};
      const days = [
        {{day: d0 + 0 * 86400, holiday: false, kw: Array(24).fill(null)}},
        {{day: d0 + 1 * 86400, holiday: true, kw: Array(24).fill(null)}},
        {{day: d0 + 2 * 86400, holiday: true, kw: Array(24).fill(null)}},
        {{day: d0 + 3 * 86400, holiday: false, kw: Array.from({{length: 24}}, (_, h) => h >= 10 ? 80 : null)}},
        {{day: d0 + 4 * 86400, holiday: false, kw: Array.from({{length: 24}}, (_, h) => [5, 6].includes(h) ? null : 90)}},
        {{day: d0 + 5 * 86400, holiday: false, kw: Array(24).fill(85)}},
        {{day: d0 + 6 * 86400, holiday: false, kw: Array.from({{length: 24}}, (_, h) => h < 12 ? 95 : null)}},
      ];
      const m = await W.TYPES.week.data({{point: 'total:power_kw'}}, async () => ({{days}}), makeCtx({{big: true}}));
      return {{texts: m.blocks.filter((b) => b.type === 'text')}};
    """, noon)
    txt2 = "\n".join(b["text"] for b in out2["texts"])
    assert "總用電・每小時平均" in txt2  # 只有 12/30 完整 24h，不到 2 天
    assert "資料從 2026-12-28 10:00 才開始" in txt2
    assert "12/25 缺" not in txt2 and "12/26 缺" not in txt2 and "12/27 缺" not in txt2 and "12/28 缺" not in txt2
    assert "12/29 缺 2 小時的資料" in txt2

    # 3. 今天剛過 0 點（00:15，今天還沒有任何值）和剛過 1 點（01:15，只有今天 0 點一個值）
    out3 = _week_vm(f"""
      const d0 = {d0};
      const prev6 = Array.from({{length: 6}}, (_, i) => ({{day: d0 + i * 86400, holiday: false, kw: Array(24).fill(50 + i)}}));
      const days0 = [...prev6, {{day: d0 + 6 * 86400, holiday: false, kw: Array(24).fill(null)}}];
      const m0 = await W.TYPES.week.data({{point: 'total:power_kw'}}, async () => ({{days: days0}}), makeCtx({{big: true}}));
      const emptyDays = Array.from({{length: 7}}, (_, i) => ({{day: d0 + i * 86400, holiday: false, kw: Array(24).fill(null)}}));
      const mEmpty = await W.TYPES.week.data({{point: 'total:power_kw'}}, async () => ({{days: emptyDays}}), makeCtx({{big: true}}));
      return {{
        texts0: m0.blocks.filter((b) => b.type === 'text'),
        emptyBlocks: mEmpty.blocks,
      }};
    """, just_past_0)
    txt0 = "\n".join(b["text"] for b in out3["texts0"])
    assert "粗線是今天，還沒有資料" in txt0
    assert "缺" not in txt0  # 00:15 今天還沒過完任何一小時，不算缺
    assert out3["emptyBlocks"] == [{"type": "text", "text": "這段期間沒有資料", "center": True}]

    out4 = _week_vm(f"""
      const d0 = {d0};
      const prev6 = Array.from({{length: 6}}, (_, i) => ({{day: d0 + i * 86400, holiday: false, kw: Array(24).fill(50 + i)}}));
      const days1 = [...prev6, {{day: d0 + 6 * 86400, holiday: false, kw: [77, ...Array(23).fill(null)]}}];
      const m1 = await W.TYPES.week.data({{point: 'total:power_kw'}}, async () => ({{days: days1}}), makeCtx({{big: true}}));
      const dots = m1.blocks[0].option.series.filter((s) => s.type === 'scatter');
      return {{
        texts1: m1.blocks.filter((b) => b.type === 'text'),
        dots: dots.map((s) => ({{name: s.name, data: s.data, symbolSize: s.symbolSize}})),
      }};
    """, just_past_1)
    txt1 = "\n".join(b["text"] for b in out4["texts1"])
    assert "粗線是今天，資料到 1 點" in txt1
    assert "缺" not in txt1
    assert out4["dots"] == [{"name": "週四 12/31", "data": [[0, 77]], "symbolSize": 8}]


def test_legend_three_widths_never_scroll_and_tooltip_format():
    """圖例三段寬度（6×5、4×4、390 px 手機）永不翻頁；滑鼠提示標小時、列 7 天、含假日與今天、缺值寫—、XSS 安全。"""
    now = _ts(2026, 12, 31, 10, 0)
    d0 = _ts(2026, 12, 25, 0, 0)
    out = _week_vm(f"""
      const d0 = {d0};
      const days = Array.from({{length: 7}}, (_, i) => ({{
        day: d0 + i * 86400,
        holiday: i === 1 || i === 2,
        kw: Array.from({{length: 24}}, (_, h) => i === 4 && h === 8 ? null : 100 + i * 10 + h),
      }}));
      const run = async (w, h, big = false) => {{
        const m = await W.TYPES.week.data({{point: 'total:power_kw'}}, async () => ({{days}}), makeCtx({{w, h, big}}));
        const opt = m.blocks[0].option;
        return {{
          legType: opt.legend.type,
          legData: opt.legend.data,
          tip8: opt.tooltip.formatter(opt.legend.data.map((name) => ({{seriesName: name, dataIndex: 8}}))),
          tipHiddenOne: opt.tooltip.formatter(opt.legend.data.slice(1).map((name) => ({{seriesName: name, dataIndex: 8}}))),
        }};
      }};
      return {{
        w6x5: await run(642, 230),
        w4x4: await run(412, 170),
        w390: await run(330, 170),
      }};
    """, now)
    assert out["w6x5"]["legType"] == "plain"
    assert out["w6x5"]["legData"] == ["週五 12/25", "週六 12/26", "週日 12/27", "週一 12/28", "週二 12/29", "週三 12/30", "週四 12/31"]
    assert out["w4x4"]["legType"] == "plain"
    assert out["w4x4"]["legData"] == ["週五", "週六", "週日", "週一", "週二", "週三", "週四"]
    assert out["w390"]["legType"] == "plain"
    assert out["w390"]["legData"] == ["五", "六", "日", "一", "二", "三", "四"]
    tip8 = out["w6x5"]["tip8"]
    assert "<b>8 點</b>" in tip8
    assert "12/26 週六 假" in tip8
    assert "12/31 週四（今天）" in tip8
    assert "<b>—</b>" in tip8  # 12/29 h=8 缺資料
    assert "12/25 週五" not in out["w6x5"]["tipHiddenOne"]


def test_real_backend_all_point_types_holidays_heat_parity_and_exports(tmp_path):
    """接真實 /api/heat 與 /api/table.xlsx：7 種點位（含國定假日與補班週六）、與熱圖逐格相同、Excel/CSV 附期間與全部說明。"""
    # 2025-12-26 (五) ~ 2026-01-01 (四，國定假日)；2025-12-27 (六) 設為補班日；一律在過去，任何年份皆可執行
    devs = [
        {"id": "m1", "line": "L", "topic": "m1", "name": "冰機1", "category": "空調", "role": "branch",
         "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}, "temp_c": {"path": "t"}, "run_state": {"path": "r"}}},
        {"id": "m2", "line": "L", "topic": "m2", "name": "照明表", "category": "照明", "role": "branch",
         "points": {"energy_kwh": {"path": "e"}}},
        {"id": "w1", "line": "L", "topic": "w1", "name": "自來水表", "role": "info",
         "points": {"water_m3": {"path": "w"}}},
    ]
    virts = [
        {"name": "虛擬合成", "kind": "value", "quantity": "power_kw",
         "terms": [{"id": "m1", "quantity": "power_kw", "k": 0.5}]},
    ]
    s, st, q, _an, (v1_id,) = make_site(
        tmp_path, devs, virtuals=virts,
        site={"name": "測試廠", "holidays": ["2026-01-01"], "workdays": ["2025-12-27"]},
    )
    d0 = _ts(2025, 12, 26, 0, 0)
    rolled = d0 + 7 * DAY
    # 寫入 7 天每 15 分鐘資料（2025-12-26 ~ 2026-01-01 00:00..11:45），含前一小時讓第 0 小時累積增量可算
    e_m1, e_m2, w_m3 = 1000.0, 500.0, 200.0
    p_rows, e1_rows, e2_rows, w_rows, t_rows, r_rows = [], [], [], [], [], []
    for k in range(-4, 0):
        t = d0 + k * B15
        e_m1 += 10.0
        e_m2 += 1.25
        w_m3 += 0.3
        e1_rows.append((t, e_m1, e_m1, e_m1, e_m1))
        e2_rows.append((t, e_m2, e_m2, e_m2, e_m2))
        w_rows.append((t, w_m3, w_m3, w_m3, w_m3))
    for day_i in range(7):
        day_t = d0 + day_i * DAY
        max_h = 24 if day_i < 6 else 12  # 第 7 天（2026-01-01）只寫到 12:00
        for h in range(max_h):
            # 12/29 (day_i=3) 的 3 點故意留空，測缺資料與熱圖逐格一致
            if day_i == 3 and h == 3:
                continue
            for qi in range(4):
                t = day_t + h * 3600 + qi * B15
                p = 40.0 + day_i * 10.0 + h * 0.5
                e_m1 += p * 0.25
                e_m2 += (5.0 + day_i) * 0.25
                w_m3 += (1.2 + day_i * 0.1) * 0.25
                temp = 18.0 + day_i * 0.5 + h * 0.2
                run = 1.0 if (8 <= h < 18) else 0.0
                p_rows.append((t, p, p, p, p))
                e1_rows.append((t, e_m1, e_m1, e_m1, e_m1))
                e2_rows.append((t, e_m2, e_m2, e_m2, e_m2))
                w_rows.append((t, w_m3, w_m3, w_m3, w_m3))
                t_rows.append((t, temp, temp, temp, temp))
                r_rows.append((t, run, run, run, run))
    put(st, "m1:power_kw", p_rows, rolled)
    put(st, "m1:energy_kwh", e1_rows, rolled)
    put(st, "m2:energy_kwh", e2_rows, rolled)
    put(st, "w1:water_m3", w_rows, rolled)
    put(st, "m1:temp_c", t_rows, rolled)
    put(st, "m1:run_state", r_rows, rolled)

    client = TestClient(create_app(s, st, NoLines))

    t_from, t_to = d0, d0 + 7 * DAY
    points = [
        ("total", "power_kw"),
        ("m1", "power_kw"),
        ("m2", "energy_kwh"),
        ("w1", "water_m3"),
        ("m1", "temp_c"),
        ("m1", "run_state"),
        (v1_id, "power_kw"),
    ]
    api_data = {}
    for src, qk in points:
        resp = client.get(f"/api/heat?key={src}&quantity={qk}&from={t_from}&to={t_to}")
        assert resp.status_code == 200, (src, qk, resp.text)
        body = resp.json()
        assert len(body["days"]) == 7, (src, qk, len(body["days"]))
        api_data[f"{src}:{qk}"] = body

    # 驗證假日標記：2025-12-26 週五 -> False，2025-12-27 補班週六 -> False，2025-12-28 週日 -> True，2026-01-01 國定假日週四 -> True
    hols = [d["holiday"] for d in api_data["total:power_kw"]["days"]]
    assert hols == [False, False, True, False, False, False, True], hols

    # 用前端真實 widgets.js 跑 7 種點位，比對熱圖與一週疊圖逐格一致、單位與小數位數、軸範圍與文字
    now_jan1 = _ts(2026, 1, 1, 12, 30)
    circuits = [
        {"id": "m1", "name": "冰機1", "role": "branch", "category": "空調",
         "quantities": ["power_kw", "energy_kwh", "temp_c", "run_state"]},
        {"id": "m2", "name": "照明表", "role": "branch", "category": "照明",
         "quantities": ["energy_kwh"]},
        {"id": "w1", "name": "自來水表", "role": "info", "category": "公設",
         "quantities": ["water_m3"]},
        {"id": v1_id, "name": "虛擬合成", "role": "virtual", "category": "空調",
         "quantities": ["power_kw"]},
    ]
    out = _week_vm(f"""
      const DATA = {json.dumps(api_data, ensure_ascii=False)};
      const win = {{kind: 'page', fromPage: true, flipped: false, from: {t_from}, to: {now_jan1}, end: {t_to}, label: '2025/12/26–2026/1/1', file: '20251226-20260101', png: '2025/12/26–2026/1/1'}};
      const results = {{}};
      for (const pt of Object.keys(DATA)) {{
        const g = async () => DATA[pt];
        const mw = await W.TYPES.week.data({{point: pt}}, g, makeCtx({{win, big: true}}));
        const mh = await W.TYPES.heat.data({{point: pt, days: 7}}, g, makeCtx({{win, big: true}}));
        const opt = mw.blocks[0].option;
        const lines = opt.series.filter((s) => s.type === 'line');
        // 逐格比對 heat 與 week（heat.table.rows[day][2+h] === week.table.rows[h][1+day]）
        let parityOk = true;
        for (let di = 0; di < 7; di++) {{
          for (let h = 0; h < 24; h++) {{
            const hv = mh.table.rows[di][2 + h], wv = mw.table.rows[h][1 + di];
            if (hv !== wv) parityOk = false;
          }}
        }}
        results[pt] = {{
          parityOk,
          yName: opt.yAxis.name, yMin: opt.yAxis.min ?? null, yMax: opt.yAxis.max ?? null, yScale: !!opt.yAxis.scale,
          lineTypes: lines.map((s) => s.lineStyle.type),
          head: mw.table.head,
          rowCount: mw.table.rows.length,
          summaryLabels: mw.table.rows.slice(24).map((r) => r[0]),
          colDigits: mw.meta.colDigits,
          notes: mw.table.notes,
          texts: mw.blocks.filter((b) => b.type === 'text').map((b) => b.text),
          table: mw.table,
        }};
      }}
      // 順便測試 CSV 下載（含期間與 4.4 全部文字）
      const cfg = {{type: 'week', opts: {{point: 'total:power_kw'}}}};
      W.csv(cfg, {{table: results['total:power_kw'].table}}, null, Zoom.pageRange('today', NOW, 28800), null, null);
      results.__csv = downloads.at(-1);
      return results;
    """, now_jan1, circuits=circuits)

    for pt in api_data:
        r = out[pt]
        assert r["parityOk"] is True, pt
        assert r["rowCount"] == 27, pt
        # 補班週六實線、週日虛線、國定假日週四虛線
        assert r["lineTypes"] == ["solid", "solid", "dashed", "solid", "solid", "solid", "dashed"], (pt, r["lineTypes"])
        assert r["head"][1] == "週五 12/26" and r["head"][2] == "週六 12/27" and r["head"][3] == "週日 12/28 假" and r["head"][7] == "週四 1/1 假"

    # 各點位單位、軸範圍與小數位數
    assert out["total:power_kw"]["yName"] == "kW" and out["total:power_kw"]["yMin"] == 0
    assert out["total:power_kw"]["summaryLabels"] == ["平均", "最高", "最低"]
    assert out["m2:energy_kwh"]["yName"] == "kWh" and out["m2:energy_kwh"]["yMin"] == 0
    assert out["m2:energy_kwh"]["summaryLabels"] == ["合計", "最高", "最低"]
    assert "合計最多" in out["m2:energy_kwh"]["texts"][0]
    assert out["w1:water_m3"]["yName"] == "m³" and out["w1:water_m3"]["yMin"] == 0
    assert out["w1:water_m3"]["summaryLabels"] == ["合計", "最高", "最低"]
    assert "用水量" in out["w1:water_m3"]["texts"][0]
    assert out["m1:temp_c"]["yName"] == "°C" and out["m1:temp_c"]["yMin"] is None and out["m1:temp_c"]["yScale"] is True
    assert out["m1:run_state"]["yName"] == "%" and out["m1:run_state"]["yMin"] == 0 and out["m1:run_state"]["yMax"] == 100
    assert out["m1:run_state"]["colDigits"][1] == 0
    assert out[f"{v1_id}:power_kw"]["yName"] == "kW" and "虛擬合成" in out[f"{v1_id}:power_kw"]["texts"][0]

    # 測試真實 POST /api/table.xlsx 匯出含期間與 4.4 全部文字（資料在「資料」分頁，期間與說明在「說明」分頁）
    tbl = out["total:power_kw"]["table"]
    xresp = client.post("/api/table.xlsx", headers={"X-EMS": "1"}, json={"name": "一週疊圖", **tbl})
    assert xresp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(xresp.content))
    ws = wb["資料"]
    all_cells = [list(r) for r in ws.iter_rows(values_only=True)]
    assert all_cells[0][0] == "時間（kW）"
    assert all_cells[1][0] == "0 點" and all_cells[24][0] == "23 點"
    assert [all_cells[25][0], all_cells[26][0], all_cells[27][0]] == ["平均", "最高", "最低"]
    notes_ws = wb["說明"]
    notes_text = "\n".join(str(c) for r in notes_ws.iter_rows(values_only=True) for c in r if c is not None)
    assert "2025-12-26 到 2026-01-01" in notes_text
    assert "粗線是今天" in notes_text and "虛線是假日" in notes_text
    # total 含只有度數的 m2，12/29 缺 3 點後 4 點為斷線恢復留空，合計缺 2 小時；純功率迴路 m1 缺 1 小時
    assert "12/29 缺 2 小時" in notes_text
    assert "12/29 缺 1 小時" in "\n".join(out["m1:power_kw"]["texts"])

    # CSV 同步驗證
    csv_text = out["__csv"]["content"]
    assert out["__csv"]["download"] == "測試廠_一週疊圖_20251226-20260101.csv"
    assert "2025-12-26 到 2026-01-01" in csv_text
    assert "12/29 缺 2 小時" in csv_text


def test_negative_power_axis_does_not_force_zero_and_tree_pick_parity():
    """負功率時縱軸不強制從 0 開始；從樹選點位規則與清單及存檔完全一致。"""
    now = _ts(2026, 12, 31, 12, 0)
    d0 = _ts(2026, 12, 25, 0, 0)
    out = _week_vm(f"""
      const d0 = {d0};
      const days = Array.from({{length: 7}}, (_, i) => ({{
        day: d0 + i * 86400, holiday: false,
        kw: Array.from({{length: 24}}, (_, h) => h === 12 ? -15.5 : 10),
      }}));
      const m = await W.TYPES.week.data({{point: 'total:power_kw'}}, async () => ({{days}}), makeCtx({{big: true}}));
      return {{yMin: m.blocks[0].option.yAxis.min ?? null, yScale: !!m.blocks[0].option.yAxis.scale}};
    """, now)
    assert out["yMin"] is None and out["yScale"] is True

    # 從樹選與從清單選存檔一致
    tree_out = _boards_points_harness("""
      const T = Pick.build(place, 'place'), open = allOpen(T);
      const fd = {k: 'point', t: 'points', n: '點位', max: 1, one: true, counter: true};
      const can = canPick(fd);
      const treeKeys = new Set(Pick.rows(T, {open, can}).rows.filter((x) => x.p).map((x) => x.p.key));
      const listKeys = SITE.circuits.flatMap((x) => x.quantities.filter((q) => can(q, false)).map((q) => `${x.id}:${q}`));
      const dTree = {type: 'week', opts: {point: 'total:power_kw'}};
      const dList = {type: 'week', opts: {point: 'total:power_kw'}};
      const fTree = pointsField(fd, dTree, () => {});
      const fList = pointsField(fd, dList, () => {});
      fTree.addKey('w1:water_m3', false, null, null);
      const sel = fList.querySelector('[data-q]'); sel.value = 'water_m3'; sel.onchange();
      const cb = fList.querySelectorAll('.checks input').find((i) => i.value === 'w1:water_m3');
      cb.checked = true; cb.onchange();
      fTree.stop(); fList.stop();
      out.missing = listKeys.filter((k) => !treeKeys.has(k));
      out.sameSaved = JSON.stringify(dTree.opts) === JSON.stringify(dList.opts);
      out.saved = dTree.opts;
    """)
    assert tree_out["missing"] == []
    assert tree_out["sameSaved"] is True
    assert tree_out["saved"] == {"point": "w1:water_m3"}


def test_flat_or_tiny_diff_days_show_similar_summary():
    """必改 1：最高與最低顯示數字相同（完全相等、整週運轉 100%、差異小於四捨五入精度、累積值相同）改寫「每天…都差不多」。"""
    now = _ts(2026, 12, 31, 12, 0)
    d0 = _ts(2026, 12, 25, 0, 0)
    out = _week_vm(f"""
      const d0 = {d0};
      const mk = (valsByDay) => valsByDay.map((kw, i) => ({{day: d0 + i * 86400, holiday: false, kw}}));
      const run = async (pt, valsByDay) => {{
        const m = await W.TYPES.week.data({{point: pt}}, async () => ({{days: mk(valsByDay)}}), makeCtx({{big: true}}));
        return m.blocks.find((b) => b.type === 'text').text.split('\\n')[0];
      }};
      // 1. 功率全部固定 50.0 kW（前 6 天完整、第 7 天今天只到 12 點）
      const pDays = [...Array.from({{length: 6}}, () => Array(24).fill(50)), Array.from({{length: 24}}, (_, h) => h < 12 ? 50 : null)];
      // 2. 溫度有微小差異（25.66 vs 25.74，顯示都為 25.7 °C）
      const tDays = [...Array.from({{length: 6}}, (_, i) => Array(24).fill(25.66 + i * 0.015)), Array.from({{length: 24}}, (_, h) => h < 12 ? 25.7 : null)];
      // 3. 運轉狀態整週都是 1（顯示 100 %）
      const rDays = [...Array.from({{length: 6}}, () => Array(24).fill(1)), Array.from({{length: 24}}, (_, h) => h < 12 ? 1 : null)];
      // 4. 累積值（用電量）每天合計微小差異四捨五入後同為 240.0 kWh
      const eDays = [...Array.from({{length: 6}}, (_, i) => Array(24).fill(10 + (i - 2.5) * 0.0005)), Array.from({{length: 24}}, (_, h) => h < 12 ? 10 : null)];
      return {{
        power: await run('total:power_kw', pDays),
        temp: await run('m1:temp_c', tDays),
        runState: await run('m1:run_state', rDays),
        energy: await run('m2:energy_kwh', eDays),
      }};
    """, now)
    assert out["power"] == "總用電・每天平均都差不多（50.0 kW）"
    assert out["temp"] == "冰機1 溫度・每天平均都差不多（25.7 °C）"
    assert out["runState"] == "冰機1 運轉時間比例・每天平均都差不多（100 %）"
    assert out["energy"] == "照明表 用電量・每天合計都差不多（240.0 kWh）"


def test_table_last_three_rows_exact_values_hourly_varying_and_partial_day():
    """必改 2：每小時數值皆不同，逐日核對表格最後 3 列（平均／合計、最高、最低），含不滿 24 小時與整天缺資料。"""
    import pytest

    now = _ts(2026, 12, 31, 12, 0)
    d0 = _ts(2026, 12, 25, 0, 0)
    # 7 天每小時都不同：day0..3 完整 24h、day4 僅 6 小時有值（不滿 24h）、day5 整天缺、day6 今天 12 小時
    power_grid = [
        [round(10.0 + d * 7.3 + h * 1.7 + (h % 5) * 2.1, 2) for h in range(24)]
        for d in range(4)
    ] + [
        [round(55.5 + h * 3.1, 2) if h in (1, 4, 7, 13, 18, 22) else None for h in range(24)],
        [None] * 24,
        [round(30.2 + h * 2.4, 2) if h < 12 else None for h in range(24)],
    ]
    energy_grid = [
        [round(2.5 + d * 1.1 + h * 0.4 + (h % 3) * 0.6, 2) for h in range(24)]
        for d in range(4)
    ] + [
        [round(4.0 + h * 0.5, 2) if h in (0, 6, 12, 18) else None for h in range(24)],
        [None] * 24,
        [round(3.1 + h * 0.3, 2) if h < 12 else None for h in range(24)],
    ]

    out = _week_vm(f"""
      const d0 = {d0};
      const pGrid = {json.dumps(power_grid)};
      const eGrid = {json.dumps(energy_grid)};
      const run = async (pt, grid) => {{
        const days = grid.map((kw, i) => ({{day: d0 + i * 86400, holiday: false, kw}}));
        const m = await W.TYPES.week.data({{point: pt}}, async () => ({{days}}), makeCtx({{big: true}}));
        const fmt = W.toTableBlocks({{type: 'week', opts: {{}}}}, m, {{big: true}}).find((b) => b.type === 'table');
        return {{raw: m.table.rows.slice(24), fmt: fmt.rows.slice(24)}};
      }};
      return {{
        power: await run('total:power_kw', pGrid),
        energy: await run('m2:energy_kwh', eGrid),
      }};
    """, now)

    # 功率：核對每一天的 平均、最高、最低（原始數值與格式化顯示）
    p_raw, p_fmt = out["power"]["raw"], out["power"]["fmt"]
    assert [r[0] for r in p_raw] == ["平均", "最高", "最低"]
    assert [r[0] for r in p_fmt] == ["平均", "最高", "最低"]
    for di, day_vals in enumerate(power_grid):
        have = [v for v in day_vals if v is not None]
        if not have:
            assert p_raw[0][di + 1] is None and p_raw[1][di + 1] is None and p_raw[2][di + 1] is None
            assert p_fmt[0][di + 1] == "—" and p_fmt[1][di + 1] == "—" and p_fmt[2][di + 1] == "—"
        else:
            exp_avg, exp_hi, exp_lo = sum(have) / len(have), max(have), min(have)
            assert p_raw[0][di + 1] == pytest.approx(exp_avg), di
            assert p_raw[1][di + 1] == pytest.approx(exp_hi), di
            assert p_raw[2][di + 1] == pytest.approx(exp_lo), di
            assert p_fmt[0][di + 1] == f"{exp_avg:,.1f}"
            assert p_fmt[1][di + 1] == f"{exp_hi:,.1f}"
            assert p_fmt[2][di + 1] == f"{exp_lo:,.1f}"

    # 累積值（用電量）：核對每一天的 合計、最高、最低（合計必須是總和而非平均）
    e_raw, e_fmt = out["energy"]["raw"], out["energy"]["fmt"]
    assert [r[0] for r in e_raw] == ["合計", "最高", "最低"]
    assert [r[0] for r in e_fmt] == ["合計", "最高", "最低"]
    for di, day_vals in enumerate(energy_grid):
        have = [v for v in day_vals if v is not None]
        if not have:
            assert e_raw[0][di + 1] is None and e_raw[1][di + 1] is None and e_raw[2][di + 1] is None
            assert e_fmt[0][di + 1] == "—" and e_fmt[1][di + 1] == "—" and e_fmt[2][di + 1] == "—"
        else:
            exp_sum, exp_hi, exp_lo = sum(have), max(have), min(have)
            assert e_raw[0][di + 1] == pytest.approx(exp_sum), di
            assert e_raw[1][di + 1] == pytest.approx(exp_hi), di
            assert e_raw[2][di + 1] == pytest.approx(exp_lo), di
            assert e_fmt[0][di + 1] == f"{exp_sum:,.1f}"
            assert e_fmt[1][di + 1] == f"{exp_hi:,.1f}"
            assert e_fmt[2][di + 1] == f"{exp_lo:,.1f}"

