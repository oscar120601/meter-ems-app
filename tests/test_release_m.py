"""任務單 M（4.2 一天資料圖表、4.3 版本號、4.4 補看修正）的測試。"""
from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml
from fastapi.testclient import TestClient

import meter_ems
from meter_ems import config, drafts, files, history, intake, opcua, rest, tree, wizard
from meter_ems.errors import CommError
from meter_ems.queries import Queries
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store

WEB = Path(__file__).resolve().parent.parent / "meter_ems" / "web"


def _run_node(code: str) -> dict:
    node = shutil.which("node") or str(Path.home() / ".local/share/oscar-finance-dev/node/bin/node")
    p = subprocess.run([node, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert p.returncode == 0, f"node failed ({p.returncode}): {p.stderr}"
    return json.loads(p.stdout)


# ==================================================================== 1. 4.3 版本號
def test_version_is_0_23_0():
    assert meter_ems.__version__ == "0.23.0"


# ==================================================================== 2. 4.2 一天／兩天／14 天／沒有資料的共用 chart()
def test_chart_single_day_two_days_14_days_and_empty():
    """1 天資料時日期軸落在那一天附近且畫點與標數值；2 天與 14 天不變；沒有資料顯示空狀態。"""
    app_src = (WEB / "app.js").read_text(encoding="utf-8")
    tree_src = (WEB / "tree.js").read_text(encoding="utf-8")
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")

    out = _run_node(f"""
const vm = require('node:vm');
const calls = [];
function FakeUPlot(opts, data, el) {{
  const texts = [];
  const u = {{
    opts, data, el,
    bbox: {{left: 60, top: 10, width: 500, height: 160}},
    over: {{offsetLeft: 60}},
    cursor: {{idx: null, left: -1}},
    ctx: {{
      save() {{}}, restore() {{}}, beginPath() {{}}, moveTo() {{}}, lineTo() {{}}, stroke() {{}}, fill() {{}}, fillRect() {{}}, setLineDash() {{}},
      measureText: (s) => ({{width: String(s).length * 7}}),
      fillText(t, x, y) {{ texts.push(String(t)); }},
    }},
    valToPos: (v, axis) => axis === 'x' ? 310 : 80,
    posToVal: () => 0,
    setSize() {{}},
    destroy() {{}},
  }};
  (opts.hooks?.draw || []).forEach((fn) => fn(u));
  const xRange = typeof opts.scales?.x?.range === 'function' ? opts.scales.x.range() : null;
  const xSplits = typeof opts.axes?.[0]?.splits === 'function' ? opts.axes[0].splits() : null;
  const xLabels = xSplits ? opts.axes[0].values(u, xSplits, 0, 0, 86400) : null;
  calls.push({{
    len: data[0].length,
    xRange,
    xSplits,
    xLabels,
    pointsShow: opts.series[1].points.show,
    texts,
  }});
  return u;
}}

const mkEl = () => ({{
  clientWidth: 640, isConnected: true, innerHTML: '', className: '', hidden: false,
  style: {{}}, dataset: {{}}, children: [],
  classList: {{ add() {{}}, remove() {{}}, toggle() {{}}, contains: () => false }},
  parentNode: {{ insertBefore() {{}} }},
  getBoundingClientRect: () => ({{left: 0, top: 0, width: 640, height: 200}}),
  append() {{}}, remove() {{}}, setAttribute() {{}}, closest: () => null,
  querySelector: () => null, querySelectorAll: () => [],
  addEventListener() {{}}, removeEventListener() {{}},
}});
const els = {{}};
const getEl = (s) => (els[s] ||= mkEl());
const doc = {{
  title: '',
  createElement: () => mkEl(),
  querySelector: (s) => getEl(s),
  querySelectorAll: () => [],
  addEventListener() {{}},
}};
const ctx = {{
  document: doc,
  devicePixelRatio: 1,
  uPlot: FakeUPlot,
  ResizeObserver: class {{ observe() {{}} disconnect() {{}} }},
  Theme: {{
    on: () => () => {{}},
    bind: () => {{}},
    chart: () => ({{ink: '#111', muted: '#666', line: '#ddd', c1: '#0373eb', areaFill: 'rgba(0,0,0,.1)', gapFill: '#eee', ev: '#f00', evFill: '#fee', evInk: '#fff'}}),
  }},
  location: {{hash: '#tree', port: '8600', reload() {{}}}},
  addEventListener() {{}}, removeEventListener() {{}}, setTimeout, clearTimeout,
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(app_src)} + '\\nSITE = {{utc_offset_h: 8, circuits: [], quantities: {{}}}}; globalThis.chart = chart; globalThis.canRename = () => false; globalThis.circuitOf = () => null; globalThis.tagOf = () => ""; globalThis.renameBtn = () => ""; globalThis.wireTrend = () => {{}};', ctx);
vm.runInContext({json.dumps(tree_src)} + '\\nglobalThis.trDetail = trDetail;', ctx);

const day0 = 1798473600; // 2026-12-29 00:00 +08:00
// 1 天
ctx.chart(mkEl(), () => ({{times: [day0], unit: 'kWh', digits: 0, height: 200, daily: true, series: [{{name: '總用電', values: [420], color: '#0373eb'}}]}}));
// 1 天多條線：只畫點，不標數值
ctx.chart(mkEl(), () => ({{times: [day0], unit: 'kW', digits: 0, height: 200, daily: true, series: [{{name: '預期', values: [239], color: '#0373eb'}}, {{name: '上限', values: [248], color: '#0f7675'}}]}}));
// 2 天
ctx.chart(mkEl(), () => ({{times: [day0, day0 + 86400], unit: 'kWh', digits: 0, height: 200, daily: true, series: [{{name: '總用電', values: [420, 510], color: '#0373eb'}}]}}));
// 14 天
const d14 = Array.from({{length: 14}}, (_, i) => day0 + i * 86400);
ctx.chart(mkEl(), () => ({{times: d14, unit: 'kWh', digits: 0, height: 200, daily: true, series: [{{name: '總用電', values: d14.map((_, i) => 400 + i), color: '#0373eb'}}]}}));
// 其他頁（例如總覽：帶明確 range、多筆資料）維持不變
ctx.chart(mkEl(), () => ({{times: [day0, day0 + 900], unit: 'kW', digits: 0, range: [day0, day0 + 86400], series: [{{name: '今天', values: [100, 120], color: '#0373eb'}}]}}));

// 全部沒有資料：呼叫 tree.js 的 trDetail
const emptyCountBefore = calls.length;
const node = {{key: 'total', name: '總用電', kind: 'root', parent: null, kwh: null, kw: null, kw_miss: 0, prev_kwh: null, have: 0, need: 1, rest_kwh: null, kids: []}};
ctx.trDetail(new Map([['total', node]]), node, {{view: 'place', from: day0, to: day0 + 86400, nodes: [node]}}, {{}}, {{series: [{{points: []}}]}});
const emptyHtml = els['#tr-day'].innerHTML;
const emptyCalledUplot = calls.length > emptyCountBefore;

console.log(JSON.stringify({{calls, emptyHtml, emptyCalledUplot}}));
""")
    one, multi, two, fourteen, other = out["calls"]
    day0 = 1798473600
    assert one["len"] == 1
    assert one["xRange"] == [day0 - 86400, day0 + 86400]
    assert one["xSplits"] == [day0 - 86400, day0, day0 + 86400]
    assert one["xLabels"] == ["12/28", "12/29", "12/30"]
    assert one["pointsShow"] is True
    assert "420 kWh" in one["texts"]

    assert multi["len"] == 1
    assert multi["pointsShow"] is True
    assert multi["texts"] == []

    assert two["len"] == 2 and two["xRange"] is None and two["xSplits"] is None and two["pointsShow"] is False and two["texts"] == []
    assert fourteen["len"] == 14 and fourteen["xRange"] is None and fourteen["xSplits"] is None and fourteen["pointsShow"] is False and fourteen["texts"] == []
    assert other["xRange"] == [day0, day0 + 86400] and other["xSplits"] is None and other["pointsShow"] is False
    assert "還沒有資料" in out["emptyHtml"] and out["emptyCalledUplot"] is False


# ==================================================================== 3. 4.4 Item 1：「不算用電」（role=info）不進合計
def _flow(*more):
    n = 0

    def dev(cid, role, **k):
        nonlocal n
        n += 1
        d = {"id": cid, "line": "G", "unit": n, "template": "dpm-c530", "name": cid, **k}
        if role is not None:
            d["role"] = role
        return d

    return tree.Flow(config.parse({
        "site": {"name": "x"},
        "lines": [{"id": "G", "host": "127.0.0.1", "port": 1}],
        "devices": [dev("M", "main"), dev("B", "branch", category="空調"), *(dev(i, r, **k) for i, r, k in more)],
    }))


@pytest.mark.parametrize("up", ["B", "M"])
def test_info_role_excluded_from_counted_and_loose(up):
    f = _flow(("I", "info", {"parent": up, "category": "參考"}))
    assert [c.id for c in f.counted] == ["B"]
    assert f.categories == ["空調"]
    assert list(f.pieces("cat.空調")) == [("B", ())]
    assert not f.loose


def test_sub_under_info_still_counted_and_subtracted_from_parent(tmp_path):
    s = config.parse({
        "site": {"name": "x"},
        "lines": [{"id": "G", "host": "127.0.0.1", "port": 1}],
        "devices": [
            {"id": "M", "line": "G", "unit": 1, "template": "dpm-c530", "name": "總表", "role": "main"},
            {"id": "B", "line": "G", "unit": 2, "template": "dpm-c530", "name": "空調盤", "role": "branch", "category": "空調"},
            {"id": "I", "line": "G", "unit": 3, "template": "dpm-c530", "name": "參考表", "role": "info", "parent": "B"},
            {"id": "S", "line": "G", "unit": 4, "template": "dpm-c530", "name": "照明", "role": "sub", "parent": "I", "category": "照明"},
        ],
    })
    f = tree.Flow(s)
    assert sorted(c.id for c in f.counted) == ["B", "S"]
    assert list(f.pieces("cat.空調")) == [("B", ("S",))]
    # 配電樹上 S 仍掛在 B 底下，不會跳掉變掛到 total
    st = Store(tmp_path / "t.db")
    st.register(s.point_ids())
    q = Queries(s, st)
    rep = tree.Tree(q, None).between("feeder", 1_700_000_000, 1_700_003_600)
    by = {n["key"]: n for n in rep["nodes"]}
    assert "I" not in by and by["S"]["parent"] == "B"
    st.close()


def test_energy_only_default_info_not_counted():
    s = config.parse({
        "site": {"name": "x"},
        "lines": [{"id": "G", "protocol": "mqtt", "host": "127.0.0.1"}],
        "devices": [
            {"id": "M", "line": "G", "name": "總表", "role": "main", "topic": "m", "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}},
            {"id": "E", "line": "G", "name": "只有度數", "parent": "M", "topic": "e", "points": {"energy_kwh": {"path": "e"}}},
        ],
    })
    assert s.circuits[1].role == "info"
    f = tree.Flow(s)
    assert f.counted == [] and f.loose == []


# ==================================================================== 4. 4.4 Item 2：共用函式去除網址帳密
URL = "http://bob:s3@cret@127.0.0.1/api"


@pytest.mark.parametrize("raw, want", [
    (URL, "http://127.0.0.1/api"),
    ("http://bob:s3cret@h/api", "http://h/api"),
    ("opc.tcp://u:p@w@h:4840/x", "opc.tcp://h:4840/x"),
    ("http://h/@me?a=x@y", "http://h/@me?a=x@y"),
    ("192.168.1.10", "192.168.1.10"),
])
def test_strip_login_shared_and_drafts(raw, want):
    assert files.strip_login(raw) == want
    assert drafts._slim({"s": "line", "n": 1, "v": {"IP 位址或網址": raw}})["v"]["IP 位址或網址"] == want


def test_export_comm_and_errors_hide_url_login(tmp_path):
    cfg = tmp_path / "site.yaml"
    cfg.write_text(
        f'site: {{name: x}}\n'
        f'lines:\n'
        f'  - {{id: R, name: 雲, protocol: rest, host: "{URL}", timeout_s: 0.2}}\n'
        f'  - {{id: O, name: 圖控, protocol: opc-ua, host: "opc.tcp://u:p@ssword@127.0.0.1:1/x", timeout_s: 0.2}}\n'
        f'devices:\n'
        f'  - {{id: d1, line: R, name: 表1, points: {{power_kw: {{url: /m, path: p}}}}}}\n'
        f'  - {{id: d2, line: O, name: 表2, points: {{power_kw: {{node: "ns=2;s=kW"}}}}}}\n',
        encoding="utf-8",
    )
    s = config.load(cfg)
    st = Store(tmp_path / "x.db")
    st.register(s.point_ids())
    w = wizard.Wizard(cfg, s, Collector(s, None), None)

    # 1. 匯出目前點位與問題清單不含帳密，且匯回仍認得原本連線
    for kind, rows_arg in [("now", None), ("issues", [{"s": "line", "n": 2, "v": {"連線名稱": "新", "通訊格式": "REST API", "IP 位址或網址": URL}}])]:
        z = zipfile.ZipFile(io.BytesIO(w.intake_file(kind, rows_arg, None)[0]))
        assert not any(b"cret" in z.read(n) or b"ssword" in z.read(n) for n in z.namelist())
    rows = intake.Now(w._now(None), w.templates()).rows
    assert not any("cret" in str(r) or "ssword" in str(r) for r in rows)
    assert {x["st"] for x in intake.check(rows, w._now(None), w.templates(), True)["rows"]} == {"have"}
    # site.yaml 原文不動
    assert URL in cfg.read_text(encoding="utf-8")

    # 2. /api/comm 不含帳密（REST 與 OPC UA）
    c = TestClient(create_app(s, st, Collector(s, None), site_file=cfg, setup_file=cfg))
    r = c.get("/api/comm")
    assert r.status_code == 200 and "cret" not in r.text and "ssword" not in r.text and "127.0.0.1" in r.text

    # 3. REST / OPC UA 連線錯誤訊息也不外流帳密
    with pytest.raises(CommError) as er:
        rest.RestClient(s.lines[0]).load("/m")
    assert "cret" not in str(er.value)
    rline = config.Line("R2", "雲2", "rest", "http://bob:s3cret@127.0.0.1:1/api", 0, 0, 60, 300, 0.2, 0)
    with pytest.raises(CommError) as er2:
        rest.RestClient(rline).load("/m")
    assert "s3cret" not in str(er2.value) and "127.0.0.1" in str(er2.value)
    with pytest.raises(CommError) as eo:
        opcua.client_for(s.lines[1]).read(["ns=2;s=kW"])
    assert "ssword" not in str(eo.value) and any(x in str(eo.value) for x in ("127.0.0.1", "沒有回應"))
    st.close()


# ==================================================================== 5. 4.4 Item 4：草稿清單讀到一半壞檔被刪不報錯
def test_draft_list_skips_removed_corrupt_file(tmp_path, monkeypatch):
    d = drafts.Drafts(tmp_path)
    d.folder.mkdir()
    (d.folder / "aaaaaaaa.json").write_text("壞")
    d.save("bbbbbbbb", 0, "好的草稿", True, [{"s": "site", "n": 2, "v": {"案場名稱": "A"}}], "admin")
    real_read = d._read

    def flaky(i):
        if i == "aaaaaaaa":
            (d.folder / f"{i}.json").unlink()
            raise ValueError("壞")
        return real_read(i)

    monkeypatch.setattr(d, "_read", flaky)
    got = d.list()
    assert [x["id"] for x in got] == ["bbbbbbbb"]


# ==================================================================== 6. 4.4 Item 5：dragstart 開頭清掉 lastPtr
def test_boards_dragstart_clears_last_ptr():
    src = (WEB / "boards.js").read_text(encoding="utf-8")
    i = src.index("B.grid.on('dragstart'")
    body = src[i:i + 160]
    assert "lastPtr = null;" in body


# ==================================================================== 7. 第 1 輪審查退回 4 項修正的對應測試
@pytest.mark.parametrize("proto, host, bare, point", [
    ("opc-ua", "opc.tcp://bob:s3cret@127.0.0.1:4840/x", "opc.tcp://127.0.0.1:4840/x", '{node: "ns=2;s=kW"}'),
    ("rest", "http://bob:s3@cret@127.0.0.1/api", "http://127.0.0.1/api", "{url: /m, path: p}"),
])
def test_import_back_keeps_login_on_other_change_and_replaces_on_new_host(tmp_path, proto, host, bare, point):
    def run_round(change):
        f = tmp_path / "site.yaml"
        f.write_text(
            f'site: {{name: x}}\n'
            f'lines: [{{id: L, name: 圖控, protocol: {proto}, host: "{host}"}}]\n'
            f'devices: [{{id: d1, line: L, name: 表1, points: {{power_kw: {point}}}}}]\n',
            encoding="utf-8",
        )
        wz = wizard.Wizard(f, config.load(f), NS(workers=[]), NS(note=lambda *a, **k: None), data=tmp_path)
        got = wz.load()
        now = {k: got[k] for k in ("site", "lines", "devices", "nodes")}
        rows = wz.intake_read("目前點位.xlsx", base64.b64encode(wz.intake_file("now", None, now)[0]).decode(), None, now)["rows"]
        for r in rows:
            r["upd"] = True
            if r["s"] == "line":
                r["v"].update(change)
        res = wz.intake_check(rows, now)["rows"]
        a = wz.intake_apply(rows, now)
        wz.save(wizard.Save(code="", rev=got["rev"], site=a.get("site") or now["site"], lines=a["lines"], devices=a["devices"], nodes=a["nodes"]), "t")
        diff = [d[0] for r, x in zip(rows, res) if r["s"] == "line" for d in x["diff"]]
        return diff, yaml.safe_load(f.read_text(encoding="utf-8"))["lines"][0]

    # 只改讀取間隔 → 網址原本的帳密必須留著
    diff, line = run_round({"讀取間隔（秒）": "30"})
    assert diff == ["讀取間隔（秒）"] and line["interval_s"] == 30
    assert line["host"] == host

    # 真的換位址 → 採用新位址，不把舊帳密帶過去
    new_host = bare.replace("127.0.0.1", "127.0.0.2")
    diff2, line2 = run_round({"IP 位址或網址": new_host})
    assert "IP 位址或網址" in diff2 and line2["host"] == new_host


def test_long_opcua_error_strips_login_before_truncating():
    c = opcua.OpcUaClient("opc.tcp://127.0.0.1:1/x")

    async def boom(_c):
        raise RuntimeError("x" * 130 + " opc.tcp://bob:s3cretpassword@127.0.0.1:4840/x failed")

    c.client = object()
    c.drop = lambda: None
    with pytest.raises(CommError) as e:
        c.run(boom)
    assert "s3cre" not in str(e.value)


def test_history_mask_hides_url_login():
    a = {"site.yaml": 'lines: [{id: O, name: 圖, protocol: opc-ua, host: "opc.tcp://bob:s3cret@h1/x"}]\n'}
    b = {"site.yaml": a["site.yaml"].replace("h1", "h2")}
    got = str(history._mask(history.diff(a, b)))
    assert "h1" in got and "h2" in got and "s3cret" not in got
    # 舊版存下來的紀錄若還含帳密，經 _mask() 也會遮掉
    legacy = [{"where": "線路 › O › 位址", "old": "opc.tcp://bob:s3cret@h1/x", "new": "opc.tcp://bob:s3cret@h2/x"}]
    masked = history._mask(legacy)
    assert masked == [{"where": "線路 › O › 位址", "old": "opc.tcp://h1/x", "new": "opc.tcp://h2/x"}]
