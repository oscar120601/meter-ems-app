"""匯入：台大電表工具的長時記錄 CSV、電表通訊規劃對照表（Excel／CSV）。"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .config import Site
from .quantities import QUANTITIES
from .store import Store
from .templates import ConfigError

# 長時記錄欄位 → 量測代號
LONGTERM = {"kW": "power_kw", "PF": "pf", "Hz": "freq_hz", "kWh": "energy_kwh", "kWh反向": "energy_rev_kwh",
            "Ia": "current_a", "Ib": "current_b", "Ic": "current_c", "Va": "voltage_a", "Vb": "voltage_b", "Vc": "voltage_c",
            "Pa": "power_a_kw", "Pb": "power_b_kw", "Pc": "power_c_kw"}


def import_longterm(site: Site, store: Store, path: str | Path) -> dict:
    """samples.csv：每列一個迴路、一個時間。用 source_key（例如 GW-01/P1/ID14-6）對應迴路。"""
    by = {c.source_key: c for c in site.circuits if c.source_key}
    tz = timezone(timedelta(hours=site.utc_offset_h))
    rows, unknown, used, lo, hi = [], set(), 0, None, None
    total = 0
    with open(path, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        if not rd.fieldnames or "時間" not in rd.fieldnames or "key" not in rd.fieldnames:
            raise ConfigError("這不是長時記錄的 samples.csv：找不到「時間」和「key」欄位")
        for r in rd:
            total += 1
            if r.get("通訊") not in (None, "", "OK"):
                continue
            c = by.get(r["key"])
            if c is None:
                unknown.add(r["key"])
                continue
            try:
                ts = int(datetime.strptime(r["時間"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz).timestamp())
            except (ValueError, TypeError):
                continue
            used += 1
            lo, hi = min(lo or ts, ts), max(hi or ts, ts)
            vals = dict(r)
            for col, q in [*LONGTERM.items(), ("I", "current_avg")]:
                # 多迴路電表只有一個電流欄位；三相電表的 I 是最大相，不能當平均
                if q not in c.points or col == "I" and "current_a" in c.points:
                    continue
                try:
                    v = float(vals.get(col) or "")
                except ValueError:
                    continue
                if QUANTITIES[q].lo <= v <= QUANTITIES[q].hi:
                    rows.append((store.ids[f"{c.id}:{q}"], ts, v))
            if len(rows) > 50000:
                store.insert(rows)
                rows = []
    if rows:
        store.insert(rows)
    if used:
        store.rollup(lo, hi + 900)
    return {"rows": total, "imported": used, "unknown": sorted(unknown), "from": lo, "to": hi}


# ---------------------------------------------------------------- 對照表 → 案場設定檔
MAX_ROWS, MAX_COLS, MAX_BLANK = 10_000, 200, 2_000      # 對照表的列數、欄數；連續這麼多空白列就當成結束
MAX_UNZIP = 50_000_000


def _rows(rows) -> list[tuple[int, dict]] | None:
    """找出標題列，回傳 [(第幾列, 內容)]；沒有標題列回傳 None。"""
    head, out, blank, used = None, [], 0, 0
    for i, row in enumerate(rows, 1):
        vals = ["" if v is None else str(v).strip() for v in row]
        if not any(vals):                           # Excel 整欄套格式時，後面會跟著幾十萬列空白
            blank += 1
            if blank >= MAX_BLANK:
                break
            continue
        blank, used = 0, used + 1
        if used > MAX_ROWS:
            raise ConfigError(f"資料超過 {MAX_ROWS} 列，請確認是電表通訊規劃對照表")
        if head is not None:
            out.append((i, dict(zip(head, vals))))
        elif "轉換器編號" in vals:
            head = vals
    return out if head else None


def _table(path: Path) -> list[tuple[int, dict]]:
    raw = path.read_bytes()
    if path.suffix.lower() == ".csv":
        for enc in ("utf-8-sig", "cp950"):          # 台灣的 Excel 直接存 CSV 是 cp950
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ConfigError("CSV 的文字編碼讀不懂，請在 Excel 另存成「CSV UTF-8」")
        out = _rows(csv.reader(io.StringIO(text, newline="")))
        if out is None:
            raise ConfigError("找不到含「轉換器編號」的標題列")
        return out
    import openpyxl
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if sum(x.file_size for x in z.infolist()) > MAX_UNZIP:
            raise ConfigError("這個 Excel 檔的內容太大。請把對照表的工作表另存成新的檔案再匯入")
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)       # 從記憶體讀，不會占住檔案
    try:
        for ws in wb.worksheets:
            out = _rows(ws.iter_rows(values_only=True, max_col=MAX_COLS))
            if out is not None:
                return out
    finally:
        wb.close()
    raise ConfigError("找不到含「轉換器編號」標題列的工作表")


def _whole(text: str, what: str, lo: int, hi: int) -> int:
    """整數欄位。Excel 常把 1 存成 1.0。"""
    if not re.fullmatch(r"\d{1,6}(\.0+)?", text) or not lo <= int(text.split(".")[0]) <= hi:
        raise ValueError(f"{what}「{text}」不是 {lo} 到 {hi} 的數字")
    return int(text.split(".")[0])


def _ct(text: str) -> int:
    """CT 輸入：1 到 24，或電表上標的 A1～A12、B1～B12。"""
    if m := re.fullmatch(r"([ABab])\s*(\d{1,2})", text):
        if 1 <= int(m[2]) <= 12:
            return int(m[2]) + (12 if m[1] in "Bb" else 0)
        raise ValueError(f"CT輸入「{text}」不對，要在 A1～A12 或 B1～B12")
    return _whole(text, "CT輸入", 1, 24)


def _get(r: dict, *names: str) -> str:
    return next((str(r[n]).strip() for n in names if r.get(n) not in (None, "")), "")


def guess_template(text: str) -> str | None:
    t = text.upper()
    for key, tid in (("MA3222", "dpm-ma3222"), ("C530", "dpm-c530"), ("POWERMONITOR", "powermonitor-1000"),
                     ("1408", "powermonitor-1000"), ("THS307", "eyc-ths307")):
        if key in t:
            return tid
    return None


def guess_category(text: str) -> str:
    for words, name in ((("空調", "冰水", "冷卻", "AHU", "PAH", "送風"), "空調"), (("照明", "燈"), "照明"),
                        (("插座",), "插座"), (("電梯", "泵", "鐵捲門", "動力", "風機"), "動力")):
        if any(w in text for w in words):
            return name
    return "其他"


def site_from_table(path: str | Path, name: str, hosts: dict[str, str] | None = None, need_host: bool = True) -> tuple[dict, list[str]]:
    """對照表轉成案場設定。回傳 (設定, 沒有轉入的說明)。型號不認得的列會列在說明裡，不會默默略過。"""
    hosts = hosts or {}
    lines, devs, notes = {}, {}, []
    for i, r in _table(Path(path)):
        gw, unit = _get(r, "轉換器編號"), _get(r, "站號", "Modbus ID (實體站號)")
        if not gw or not unit:
            continue
        m = re.search(r"\d+", re.sub(r"(?i)rs-?\s*(232|422|485)", "", _get(r, "Port", "通訊埠(Port)")))
        port = int(m.group()) if m else 1
        host = _get(r, "轉換器IP位址") or hosts.get(gw, "")
        branch, label = _get(r, "分路編號"), _get(r, "迴路名稱", "迴路名稱與用途")
        title = " ".join(x for x in (branch, label) if x) or f"{gw} {unit}"
        tid = guess_template(_get(r, "電表型號") + _get(r, "型式", "電表型式"))
        if not tid:
            notes.append(f"第 {i} 列「{title}」：型號「{_get(r, '電表型號')}」沒有範本，未轉入")
            continue
        if not host and need_host:
            raise ConfigError(f"第 {i} 列：不知道 {gw} 的 IP，請用 --host {gw}=192.168.x.x 指定")
        lid = f"{gw}-P{port}"
        try:                                        # 一列寫錯只略過那一列，其他的照樣轉入
            unit = _whole(unit, "站號", 1, 247)
            tcp = _whole(_get(r, "Modbus TCP Port") or str(501 + port), "Modbus TCP Port", 1, 65535)
            ct = _ct(x) if tid == "dpm-ma3222" and (x := _get(r, "CT輸入")) else None
        except ValueError as e:
            notes.append(f"第 {i} 列「{title}」：{e}，未轉入")
            continue
        did = f"{lid}-{unit}"
        area = _get(r, "樓層")
        c = {"id": did, "name": title, "category": guess_category(title), "area": area, "source_key": f"{gw}/P{port}/ID{unit}"}
        m = re.search(r"-\s*(\d+)\s*$", _get(r, "多迴路通道", "多迴路通道 (幾之幾)"))
        if tid == "dpm-ma3222":
            if not m or not ct and not 1 <= int(m.group(1)) <= 24:
                notes.append(f"第 {i} 列「{title}」：多迴路電表沒有寫通道，或通道不在 1 到 24，未轉入")
                continue
            ch = int(m.group(1))
            c.update(id=f"{did}-{ch}", source_key=c["source_key"] + f"-{ch}", channel=ct or ch)
        lines.setdefault(lid, {"id": lid, "name": f"{gw} Port {port}", "protocol": "modbus-tcp", "host": host,
                               "port": tcp, "baud": 9600, "interval_s": 60, "slow_interval_s": 300})
        d = devs.setdefault(did, {"id": did, "name": f"{area} {_get(r, '錶箱編號')} 站號 {unit}".strip(), "line": lid,
                                  "unit": unit, "template": tid, "circuits": []})
        if d["template"] != tid or tid != "dpm-ma3222" and d["circuits"]:
            notes.append(f"第 {i} 列「{title}」：和前面的設備站號重複（{lid} 站號 {unit}），未轉入")
            continue
        d["circuits"].append(c)
    if not devs and not notes:
        raise ConfigError("對照表裡沒有可以轉入的電表。每一列都要有轉換器編號、站號和電表型號")
    return {"site": {"name": name, "utc_offset_h": 8, "carbon_factor": 0.467, "raw_days": 90},
            "lines": list(lines.values()), "devices": list(devs.values())}, notes


def dump_yaml(d: dict) -> str:
    return yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=140)


def write_csv(rows: list[dict], path: str | Path) -> None:
    """掃描結果存成 Excel 可以直接開的 CSV。"""
    from .export import safe                        # export 會用到 config，放最前面會互相等待

    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows([{k: safe(v) for k, v in r.items()} for r in rows])      # 設備名稱不能被試算表當成公式
