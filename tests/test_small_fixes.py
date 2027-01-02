"""v0.24.0 小修正 B2～B4 測試：硬碟用量估計、安裝包說明網址、build.yml 公開專案條件。"""
import json
import re
from pathlib import Path

import yaml

from tests.test_widgets_layout import WEB, _run_node

ROOT = Path(__file__).resolve().parent.parent


def test_wizard_and_readme_disk_estimates_match():
    """4.B2：設定精靈的四個選項顯示實測硬碟用量，README 表格與精靈一致。"""
    src = (WEB / "wizard.js").read_text(encoding="utf-8")
    out = _run_node(f"""
const vm = require('node:vm');
const ctx = {{SITE: {{circuits: [], boards: {{}}}}, document: {{}}, addEventListener() {{}}, PAGES: {{}}}};
vm.createContext(ctx);
vm.runInContext({json.dumps(src)} + '\\nglobalThis.WZ_TREND = WZ_TREND; globalThis.wzTrendGB = wzTrendGB;', ctx);
console.log(JSON.stringify({{
  def: ctx.wzTrendGB(0),
  rows: ctx.WZ_TREND.map(([m, n, y]) => [m, n, y, ctx.wzTrendGB(m)]),
}}));
""")
    assert out["def"] == "2.1"
    assert out["rows"] == [
        [5, "5 分鐘", 3, "3.9"],
        [15, "15 分鐘", 9, "2.1"],
        [30, "30 分鐘", 18, "3.9"],
        [60, "1 小時", 36, "3.9"],
    ]

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    sec = readme.split("## 歷史資料", 1)[1]
    assert "容量是估計值" in sec and "不含每分鐘的原始值" in sec
    table = dict(re.findall(r"\|\s*(5 分鐘|15 分鐘（預設）|30 分鐘|1 小時)\s*\|\s*\d+\s*年\s*\|\s*([0-9.]+)\s*GB\s*\|", sec))
    assert table == {"5 分鐘": "3.9", "15 分鐘（預設）": "2.1", "30 分鐘": "3.9", "1 小時": "3.9"}
    for _m, name, _y, gb in out["rows"]:
        key = f"{name}（預設）" if name == "15 分鐘" else name
        assert table[key] == gb


def test_packaging_guides_point_to_public_repo():
    """4.B3：Windows 和 Mac 使用說明都沒有私人專案網址，改指向公開專案。"""
    private_url = re.compile(r"https://github\.com/oscar120601/meter-ems(?![-\w])")
    public_url = "https://github.com/oscar120601/meter-ems-app"
    for name in ("使用說明.txt", "使用說明_Mac.txt"):
        text = (ROOT / "packaging" / name).read_text(encoding="utf-8")
        assert public_url in text, name
        assert not private_url.search(text), name


def test_build_workflow_runs_push_only_on_public_repo():
    """4.B4：build.yml 保留，推送時 plan 限定公開專案，手動執行兩邊都保留。"""
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8"))
    plan = wf["jobs"]["plan"]
    cond = str(plan.get("if", "")).strip()
    assert cond, "plan job 必須加上 if 條件"

    def eval_cond(event_name: str, repo: str) -> bool:
        expr = cond.replace("github.event_name", repr(event_name)).replace("github.repository", repr(repo))
        expr = expr.replace("&&", " and ").replace("||", " or ")
        assert set(re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", re.sub(r"'[^']*'", "", expr))) <= {"and", "or", "not"}
        return bool(eval(expr, {"__builtins__": {}}))

    assert eval_cond("push", "oscar120601/meter-ems") is False
    assert eval_cond("push", "oscar120601/meter-ems-app") is True
    assert eval_cond("workflow_dispatch", "oscar120601/meter-ems") is True
    assert eval_cond("workflow_dispatch", "oscar120601/meter-ems-app") is True

    # 其他工作都要依賴 plan 且看 plan 的輸出，plan 被略過時會跟著略過
    for name, job in wf["jobs"].items():
        if name == "plan":
            continue
        needs = job.get("needs", [])
        needs = [needs] if isinstance(needs, str) else list(needs)
        assert "plan" in needs, name
        assert "needs.plan.outputs." in str(job.get("if", "")), name
