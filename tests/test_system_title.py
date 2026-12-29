"""任務單 G（系統名稱與虛擬點位）必測項目。"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import openpyxl
import pytest
import yaml
from fastapi.testclient import TestClient

from meter_ems import __main__ as cli
from meter_ems import accounts as A
from meter_ems import alerts, config, intake_file, monthly_pdf, wizard
from meter_ems.config import ConfigError, DEFAULT_TITLE, MAX_TITLE
from meter_ems.history import History
from meter_ems.scheduler import Collector
from meter_ems.server import create_app
from meter_ems.store import Store

WEB = Path(__file__).resolve().parent.parent / "meter_ems" / "web"


def _node_bin() -> str | None:
    if p := shutil.which("node"):
        return p
    for p in (Path.home() / ".local" / "share" / "oscar-finance-dev").glob("**/bin/node"):
        if p.is_file():
            return str(p)
    return None


def _run_node(script: str) -> dict:
    node = _node_bin()
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run([node, "-"], input=script, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout)


def _base_cfg(**site_extra):
    return {
        "site": {"name": "體育館", **site_extra},
        "lines": [{"id": "L1", "protocol": "mqtt", "host": "127.0.0.1"}],
        "devices": [{"id": "d1", "line": "L1", "name": "總表", "role": "main", "topic": "d1",
                     "points": {"power_kw": {"path": "p"}, "energy_kwh": {"path": "e"}}}],
    }


# ==================================================================== 1. title 欄位驗證
@pytest.mark.parametrize("raw,want", [
    (None, DEFAULT_TITLE),
    ("", DEFAULT_TITLE),
    ("   ", DEFAULT_TITLE),
    ("  台大 EMS  ", "台大 EMS"),
    ("一" * MAX_TITLE, "一" * MAX_TITLE),
    ("<b>台大</b> \"EMS\" '1'", "<b>台大</b> \"EMS\" '1'"),
])
def test_site_title_valid_cases(raw, want):
    cfg = _base_cfg() if raw is None else _base_cfg(title=raw)
    s = config.parse(cfg)
    assert s.title == want


@pytest.mark.parametrize("bad", [
    "一" * (MAX_TITLE + 1),
    "台大\nEMS",
    "台大\r\nEMS",
    "台大\x00EMS",
    123,
    True,
    False,
    ["台大"],
    {"a": 1},
])
def test_site_title_invalid_cases(bad):
    with pytest.raises(ConfigError):
        config.parse(_base_cfg(title=bad))


# ==================================================================== 2. 精靈儲存 title、保留其他欄位、清空還原預設
def test_wizard_saves_clears_and_preserves_other_fields(tmp_path):
    cfg_path = tmp_path / "site.yaml"
    old_doc = _base_cfg(contract_kw=220, report_by="總務處", work_hours=[7, 19], holidays=["2027-01-01"])
    cfg_path.write_text("# 由電表 EMS 寫入。舊註解\n" + yaml.safe_dump(old_doc, allow_unicode=True), encoding="utf-8")
    st = Store(tmp_path / "ems.db")
    site = config.load(cfg_path)
    st.register(site.point_ids())
    hist = History(st, cfg_path)
    wz = wizard.Wizard(cfg_path, site, Collector(site, st), hist, data=tmp_path)

    # 1. 讀出來沒有 title（預設空白）；存入「台大 EMS」
    got = wz.load()
    assert got["site"]["title"] is None
    b = wizard.Save(
        rev=got["rev"],
        site={**got["site"], "title": "  台大 EMS  "},
        lines=got["lines"],
        devices=got["devices"],
    )
    res = wz.save(b, "admin")
    assert res["saved"] is True
    raw_text = cfg_path.read_text(encoding="utf-8")
    assert raw_text.count("# 由") == 1 and "電表 EMS" not in raw_text
    reloaded = config.load(cfg_path)
    assert reloaded.title == "台大 EMS"
    assert reloaded.name == "體育館"
    assert reloaded.contract_kw == 220
    assert reloaded.report_by == "總務處"
    assert reloaded.work_hours == (7.0, 19.0)
    assert "2027-01-01" in reloaded.holidays

    # 2. 清空 title 恢復預設，且仍保留其他欄位
    got2 = wz.load()
    assert got2["site"]["title"] == "台大 EMS"
    b2 = wizard.Save(
        rev=got2["rev"],
        site={**got2["site"], "title": "   "},
        lines=got2["lines"],
        devices=got2["devices"],
    )
    wz.save(b2, "admin")
    saved_yaml = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert "title" not in saved_yaml["site"]
    assert config.load(cfg_path).title == DEFAULT_TITLE
    assert config.load(cfg_path).report_by == "總務處"

    # 3. 非文字（含 False）或過長 title 精靈拒絕
    got3 = wz.load()
    for bad_title in (False, 123, "一" * 31, "台大\nEMS"):
        with pytest.raises((ValueError, ConfigError)):
            wz.save(wizard.Save(rev=got3["rev"], site={**got3["site"], "title": bad_title}, lines=got3["lines"], devices=got3["devices"]), "admin")
    # 4. names.py 寫回設定檔時，舊註解「# 由電表 EMS 寫入…」只會換成新註解一行，不重複
    from meter_ems import names as N
    from meter_ems.queries import Queries
    from meter_ems.virtual import Virtuals
    import threading
    cfg_path.write_text("# 由電表 EMS 寫入。舊註解\n" + yaml.safe_dump(old_doc, allow_unicode=True), encoding="utf-8")
    site_n = config.load(cfg_path)
    hist_n = History(st, cfg_path)
    hist_n.note()
    qn = Queries(site_n, st)
    nm = N.Names(qn, threading.RLock(), hist_n, None, Virtuals(qn))
    nm.rename("d1", "d1", "總表新名", "", "總表", False, "admin")
    raw_after_rename = cfg_path.read_text(encoding="utf-8")
    assert raw_after_rename.count("# 由") == 1 and "# 由這套系統寫入" in raw_after_rename and "電表 EMS" not in raw_after_rename
    st.close()


# ==================================================================== 3. /api/me 隔離、/api/site、/api/health、通知標題、PDF 作者欄
def test_api_me_exposes_only_title_before_login_and_health_unchanged(tmp_path):
    st = Store(tmp_path / "ems.db")
    site = config.parse(_base_cfg(title="台大 EMS"))
    st.register(site.point_ids())
    acc = A.Accounts(tmp_path)
    acc.add("admin", "correct-horse-battery", "admin", first=True)
    c = TestClient(create_app(site, st, Collector(site, st), accounts=acc))

    me = c.get("/api/me").json()
    assert me["title"] == "台大 EMS" and me["login"] is True and me["user"] is None
    assert "體育館" not in json.dumps(me, ensure_ascii=False)
    assert c.get("/api/site").status_code == 401
    assert c.get("/api/health").json()["app"] == "meter-ems"

    # 登入後可取得完整 /api/site
    assert c.post("/api/login", json={"name": "admin", "password": "correct-horse-battery"}, headers={"X-EMS": "1"}).status_code == 200
    sd = c.get("/api/site").json()
    assert sd["title"] == "台大 EMS" and sd["name"] == "體育館"
    st.close()


def test_alerts_cli_test_and_pdf_author_use_site_title(tmp_path):
    site = config.parse(_base_cfg(title="台大 EMS"))
    st = Store(tmp_path / "al.db")
    st.register(site.point_ids())

    # 1. 告警標題用 [site.title]，且即使程式直接塞入換行也會去掉換行
    al = alerts.Alerts(site, st, None, Collector(site, st))
    item = (1, "on", (1, "dev:d1", "bad", "設備斷線", "總表沒有回應", 1_700_000_000, None, ""))
    title, body = al.message([item])
    assert title == "[台大 EMS] 體育館：設備斷線"
    _, body25 = al.message([item] * 25)
    assert "電表 EMS" not in body25 and "這套系統" in body25

    site.title = "台大\nEMS\r\n一館"
    t_clean, _ = al.message([item])
    assert "\n" not in t_clean and "\r" not in t_clean and t_clean == "[台大 EMS 一館] 體育館：設備斷線"

    # 2. CLI 測試通知標題也使用 site.title 並去除換行
    sent = []

    class FakeCh:
        name = "模擬"
        to = ["a@b.c"]

        def send(self, subj, msg, key):
            sent.append((subj, msg))

    site.alerts = type("AC", (), {"channels": [FakeCh()]})()
    assert cli.alert_test(site) == 0
    assert sent[0][0] == "[台大 EMS 一館] 體育館：測試通知"

    # 3. 月報 PDF 作者欄：沒寫 report_by 用 site.title，有寫仍用 report_by
    site_plain = config.parse(_base_cfg(title="台大 EMS"))
    site_by = config.parse(_base_cfg(title="台大 EMS", report_by="總務處營繕組"))
    r = {
        "month": "2026-11", "days": 30, "complete": 1.0, "total_kwh": 1000.0, "prev_kwh": None,
        "peak_kw": 50.0, "peak_at": 1_700_000_000, "contract_kw": None, "co2_t": 0.467,
        "carbon_factor": 0.467, "daily": [], "categories": [], "places": [], "top": [],
        "daily_peak": [], "idle": [], "chiller": None, "events": [], "cost": None,
        "quality": [], "highlights": [], "note": "", "warnings": [],
    }
    made = datetime(2026, 12, 1, tzinfo=timezone.utc)
    p1 = monthly_pdf.Page(site_plain, r, made)
    p2 = monthly_pdf.Page(site_by, r, made)
    assert p1.c._doc.info.author == "台大 EMS"
    assert p2.c._doc.info.author == "總務處營繕組"
    st.close()


# ==================================================================== 4. 範本檔名與標題不含系統名，且舊範本可匯入
def test_intake_filenames_titles_and_old_template_compatible(tmp_path):
    st = Store(tmp_path / "in.db")
    site = config.parse(_base_cfg(title="台大 EMS"))
    st.register(site.point_ids())
    wz = wizard.Wizard(tmp_path / "site.yaml", site, Collector(site, st), History(st, tmp_path / "site.yaml"), data=tmp_path)

    for kind, expect_name in [
        ("template", "點位匯入範本_通用.xlsx"),
        ("template-modbus-tcp", "點位匯入範本_Modbus.xlsx"),
        ("csv-meter", "CSV範本_電表.csv"),
        ("csv-point", "CSV範本_其他點位.csv"),
        ("now", "目前點位.xlsx"),
        ("found", "找到的點位.xlsx"),
        ("issues", "問題清單.xlsx"),
    ]:
        out = wz.intake_file(kind, [], {"lines": [], "devices": [], "nodes": []})
        data, fname = out[0], out[1]
        assert fname == expect_name and "電表EMS" not in fname and "台大" not in fname
        if fname.endswith(".xlsx"):
            wb = openpyxl.load_workbook(io.BytesIO(data))
            a1 = wb["說明"]["A1"].value
            assert "電表 EMS" not in a1 and "點位匯入範本" in a1

    # 舊版範本（說明頁 A1 仍是「電表 EMS 點位匯入範本」）照樣能匯入
    raw = intake_file.book(wz.templates())
    wb = openpyxl.load_workbook(io.BytesIO(raw))
    wb["說明"]["A1"] = "電表 EMS 點位匯入範本"
    wb["1 連線"].append(["閘道1", "Modbus TCP", "192.168.1.10", 502, 9600, 60, 300])
    wb["2 電表"].append(["閘道1", 1, "台達 DPM-C530", "大廳總表", "", "總表", "A 棟", "", "", "", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    parsed = intake_file.read("電表EMS_點位匯入範本_通用.xlsx", buf.getvalue())
    assert [r["s"] for r in parsed["rows"]] == ["line", "meter"]
    st.close()


# ==================================================================== 5. 虛擬點位文字、匯出與既有資料相容
def test_virtual_point_wording_and_export(tmp_path):
    st = Store(tmp_path / "vm.db")
    site = config.parse(_base_cfg(title="台大 EMS"))
    st.register(site.point_ids())
    c = TestClient(create_app(site, st, Collector(site, st)), headers={"X-EMS": "1"})

    r = c.post("/api/virtual", json={"name": "淨用電", "kind": "meter", "terms": [{"id": "d1", "k": 1}]})
    assert r.status_code == 200
    vid = r.json()["id"]
    # 類別欄位已改為「虛擬點位」，role 維持 'virtual'
    vc = next(x for x in c.get("/api/site").json()["circuits"] if x["id"] == vid)
    assert vc["role"] == "virtual" and vc["category"] == "虛擬點位"

    # 錯誤訊息也已改為「虛擬點位」
    bad = c.post("/api/virtual/remove", json={"id": "v-notexist"})
    assert bad.status_code == 400 and "虛擬點位" in bad.json()["detail"] and "虛擬電表" not in bad.json()["detail"]
    bad_exp = c.get("/api/export", params={"circuit": vid, "quantity": "power_kw", "from": 1_700_000_000, "to": 1_700_003_600, "bucket": 0})
    assert bad_exp.status_code == 400 and "虛擬點位" in bad_exp.json()["detail"] and "虛擬電表" not in bad_exp.json()["detail"]

    # 匯出 Excel 的點位清單線路與分類欄皆為「虛擬點位」
    exp = c.get("/api/export", params={"circuit": vid, "quantity": "power_kw", "from": 1_700_000_000, "to": 1_700_003_600, "bucket": 900})
    assert exp.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(exp.content))
    sheet_text = "\n".join(str(cell) for ws in wb.worksheets for row in ws.iter_rows(values_only=True) for cell in row if cell is not None)
    assert "虛擬點位" in sheet_text and "虛擬電表" not in sheet_text
    st.close()


# ==================================================================== 6. 掃描 web/ 與前端兩行同名、純文字、分頁標題
def test_web_has_no_old_names():
    """必測項目：掃描 meter_ems/web/ 不能再出現「虛擬電表」和「電表 EMS」。"""
    hits = []
    for p in sorted(WEB.rglob("*")):
        if not p.is_file() or "vendor" in p.parts:
            continue
        text = p.read_text(encoding="utf-8")
        for word in ("虛擬電表", "電表 EMS", "電表EMS", "不需要另外裝電表"):
            if word in text:
                hits.append(f"{p.relative_to(WEB)}: {word}")
    assert hits == [], f"web/ 仍殘留舊名稱：{hits}"


def test_frontend_brand_same_name_plain_text_and_login_title():
    """直接執行 app.js showBrand() 與 account.js showLogin()：兩行同名只顯示一行、HTML 字元當純文字、分頁標題正確。"""
    app_src = (WEB / "app.js").read_text(encoding="utf-8")
    acc_src = (WEB / "account.js").read_text(encoding="utf-8")
    zoom_src = (WEB / "zoom.js").read_text(encoding="utf-8")
    plot_src = (WEB / "plot.js").read_text(encoding="utf-8")

    out = _run_node(f"""
const vm = require('node:vm');
const els = {{}};
const mk = (id) => ({{
  id, hidden: false, textContent: '', innerHTML: '', title: '', value: '', className: '', dataset: {{}},
  style: {{}},
  focus() {{}}, setAttribute() {{}}, removeAttribute() {{}},
  querySelector: () => mk('sub'), querySelectorAll: () => [],
}});
const getEl = (s) => (els[s] ||= mk(s));
const doc = {{
  title: '', activeElement: null,
  querySelector: (s) => s === '#login' ? null : getEl(s),
  querySelectorAll: () => [],
  addEventListener: () => {{}},
}};
const ctx = {{
  document: doc,
  addEventListener: () => {{}}, removeEventListener: () => {{}},
  setTimeout, clearTimeout,
  Theme: {{on: () => {{}}, bind: () => {{}}, palette: () => ['#111'], chart: () => ({{}})}},
  location: {{hash: '#overview', port: '8600', reload: () => {{}}}},
}};
vm.createContext(ctx);
vm.runInContext({json.dumps(zoom_src)} + '\\nglobalThis.Zoom = Zoom;', ctx);
vm.runInContext({json.dumps(plot_src)} + '\\nglobalThis.Plot = Plot;', ctx);
vm.runInContext({json.dumps(app_src)} + '\\nglobalThis.__g = {{ showBrand, sysTitle, setSite: (s) => (SITE = s), setMe: (m) => (ME = m) }};', ctx);
vm.runInContext({json.dumps(acc_src)} + '\\nglobalThis.showLogin = showLogin;', ctx);

// 1. 登入頁：只看 ME.title，HTML 標籤走 textContent 不進 innerHTML
ctx.__g.setMe({{title: '<b>台大</b> "EMS"', login: true, user: null, min_password: 8}});
ctx.__g.setSite(null);
ctx.showLogin();
const loginDocTitle = doc.title;
const loginH1Text = els['#login h1'].textContent;
const loginViewHasRawTag = els['#view'].innerHTML.includes('<b>台大</b>');

// 2. 兩行不同名：兩行都顯示
ctx.__g.setSite({{title: '台大 EMS', name: '體育館'}});
ctx.__g.showBrand();
const diff = {{
  t: els['#sys-title'].textContent,
  tAttr: els['#sys-title'].title,
  s: els['#site-name'].textContent,
  sHidden: els['#site-name'].hidden,
}};

// 3. 兩行同名：只顯示一行（#site-name 隱藏）
ctx.__g.setSite({{title: '體育館 EMS', name: '體育館 EMS'}});
ctx.__g.showBrand();
const same = {{
  t: els['#sys-title'].textContent,
  sHidden: els['#site-name'].hidden,
}};

console.log(JSON.stringify({{loginDocTitle, loginH1Text, loginViewHasRawTag, diff, same}}));
""")
    assert out["loginDocTitle"] == '登入｜<b>台大</b> "EMS"'
    assert out["loginH1Text"] == '<b>台大</b> "EMS"'
    assert out["loginViewHasRawTag"] is False
    assert out["diff"] == {"t": "台大 EMS", "tAttr": "台大 EMS", "s": "體育館", "sHidden": False}
    assert out["same"] == {"t": "體育館 EMS", "sHidden": True}
