"""點位匯入的檔案：產生範本、匯出、把 Excel／CSV 讀成 intake 的列。

讀的時候只負責「檔案裡寫了什麼」，對不對交給 intake.check。沒用到的欄位、跳過的工作表都寫進 notes，不默默略過。
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile

from . import importers, intake, units
from .export import safe
from .files import strip_login
from .intake import FIELDS, NAMES, SHEETS, STYLES, squash
from .quantities import QUANTITIES
from .templates import ConfigError

MAX_FILE, MAX_ROWS, MAX_COLS, MAX_BLANK, MAX_UNZIP = 5_000_000, 10_000, 200, 2_000, 50_000_000
SKIP = ("說明", "範例", "選單")                     # 我們的範本裡不用匯入的工作表
WHY = "問題"                                        # 問題清單多出來的一欄，匯回時不看
_M, _NO = "Modbus（閘道器或網路電表）", intake.UNSURE
EXAMPLE = {     # 範本的「範例」工作表。位址都是編的
    "site": [{"案場名稱": "範例大樓", "契約容量（kW）": 500, "趨勢多久記一筆": "15 分鐘"}],
    "line": [{"連線名稱": "B1 閘道器", "通訊格式": _M, "IP 位址或網址": "192.168.1.10", "連接埠": 502, "讀取間隔（秒）": 60}, {"連線名稱": "中央監控", "通訊格式": "BACnet/IP", "備註": "BACnet 空調控制器"},
             {"連線名稱": "圖控", "通訊格式": "OPC UA", "IP 位址或網址": "192.168.1.20"}, {"連線名稱": "水位感測", "通訊格式": "MQTT", "IP 位址或網址": "192.168.1.30"}, {"連線名稱": "機房設備", "通訊格式": "SNMP"},
             {"連線名稱": "太陽能", "通訊格式": "REST API", "IP 位址或網址": "http://192.168.1.45/api", "讀取間隔（秒）": 300}, {"連線名稱": "舊監控系統", "通訊格式": "資料庫（SQL Server）", "IP 位址或網址": "192.168.1.60", "資料庫名稱": "SCADA"}],
    "meter": [{"連線": "B1 閘道器", "站號": 1, "型號": "台達 DPM-C530", "迴路名稱": "大樓總表", "點名": "MP-1", "分類": "其他", "位置": "B1 電氣室", "用途": "總表"},
              {"連線": "B1 閘道器", "站號": 2, "型號": "台達 DPM-MA3222（多迴路）", "迴路名稱": "1F 照明", "第幾迴路": 1, "接線": "單相", "點名": "LP-1F-1", "分類": "照明", "位置": "1F", "用途": "分路", "上層": "MDP-1F", "確認狀態": "已確認"},
              {"連線": "B1 閘道器", "站號": 2, "型號": "台達 DPM-MA3222（多迴路）", "迴路名稱": "1F 空調箱", "第幾迴路": 4, "接線": "三相", "點名": "AP-1F-1", "分類": "空調", "位置": "1F", "用途": "分路", "上層": "MDP-1F", "設備": "空調箱/AHU-1F"}],
    "point": [{"連線": "B1 閘道器", "站號或設備 IP": 11, "設備名稱": "自來水總表", "量測項目": "累積水量", "單位": "m³", "點位位址": "40001", "位址寫法": STYLES[2], "資料型別": "整數 32 位元（不含負數）", "字組順序": "ABCD（一般）", "倍率": 0.01, "分類": "給水", "位置": "B1"},
              {"連線": "B1 閘道器", "站號或設備 IP": 11, "設備名稱": "自來水總表", "量測項目": "水流量", "單位": "LPS", "點位位址": "40003", "位址寫法": STYLES[2], "資料型別": "浮點數 32 位元", "字組順序": "CDAB（低字組在前）", "分類": "給水", "位置": "B1"},
              {"連線": "B1 閘道器", "站號或設備 IP": 12, "設備名稱": "冰水主機 1", "量測項目": "冰水出水溫度", "單位": "°F", "點位位址": "0x0100", "位址寫法": STYLES[3], "功能碼": "3（最常見）", "資料型別": "整數 16 位元（含負數）", "倍率": 0.1, "點名": "CH1.CHWS_T", "描述名稱": "1 號冰水主機 冰水出水溫度", "分類": "空調", "位置": "B1 機房", "設備": "冰水系統/1 號冰水主機"},
              {"連線": "B1 閘道器", "站號或設備 IP": 12, "設備名稱": "冰水主機 1", "量測項目": "冷凍能力", "單位": units.UNITS["thermal"]["rt"].name, "點位位址": "0x0102", "位址寫法": STYLES[3], "功能碼": "3（最常見）", "資料型別": "整數 16 位元（含負數）", "倍率": 0.1},
              {"連線": "中央監控", "站號或設備 IP": "192.168.1.50", "設備名稱": "AHU-3F", "量測項目": "送風溫度", "單位": "°C", "點位位址": "analog-input:3", "分類": "空調", "位置": "3F"},
              {"連線": "中央監控", "站號或設備 IP": "192.168.1.50", "設備名稱": "AHU-3F", "量測項目": "風量", "單位": "CFM", "點位位址": "analog-input:5"},
              {"連線": "圖控", "設備名稱": "冰水主機 3", "量測項目": "有效功率", "單位": "kW", "點位位址": "ns=2;s=CH3.kW", "分類": "空調", "位置": "B1 機房"},
              {"連線": "水位感測", "設備名稱": "頂樓水塔", "量測項目": "水位（%）", "單位": "%", "點位位址": "roof/tank", "內容裡的欄位": "level.percent", "分類": "給水", "位置": "RF"},
              {"連線": "機房設備", "站號或設備 IP": "192.168.1.61", "設備名稱": "機房 UPS", "量測項目": "有效功率", "單位": "W", "點位位址": "1.3.6.1.2.1.33.1.4.4.1.4.1", "分類": "動力", "位置": "機房"},
              {"連線": "太陽能", "設備名稱": "變流器 1", "量測項目": "有效功率", "單位": "W", "點位位址": "inverters", "內容裡的欄位": "items.[id=INV1].power_w", "分類": "其他", "位置": "RF", "用途": "不算用電"},
              {"連線": "舊監控系統", "設備名稱": "B2 泵浦", "量測項目": "有效功率", "單位": "kW", "點位位址": "select tag, value, logged_at from latest", "內容裡的欄位": "value", "篩選條件": "tag=PUMP_KW", "分類": "動力", "位置": "B2"}],
    "board": [{"名稱": "1F 分電盤", "點名": "MDP-1F", "上層": "MP-1", "確認狀態": "已確認", "備註": "看單線圖確認"}],
}
# 別人的表格：標題 → 我們的欄位。比對前去掉空白、括號和單位
SAME = {
    "連線": "連線代號 閘道器 閘道器編號 轉換器 轉換器編號 通訊轉換器 gateway gw line connection", "連線名稱": "閘道器 閘道器編號 轉換器編號 gateway",
    "通訊格式": "通訊協定 通訊協議 協定 protocol", "IP 位址或網址": "ip ip位址 ip地址 ipaddress 閘道器ip 轉換器ip位址 host 網址 位址ip", "連接埠": "tcp埠 tcpport port modbustcpport 通訊埠 埠號 埠", "資料庫名稱": "資料庫 database", "讀取間隔（秒）": "讀取間隔 間隔 週期 interval",
    "站號": "站號 slaveid unitid modbusid 從站 從站位址 slave id 站別 電表站號 設備站號 modbus站號 modbusid實體站號", "型號": "電表型號 設備型號 model 廠牌型號 型式", "迴路名稱": "迴路 迴路名稱與用途 用電迴路 名稱 電表名稱 表名 circuit name description 說明 負載名稱",
    "第幾迴路": "ct輸入 多迴路通道 通道 迴路編號 channel ch 第幾路", "接線": "接線方式 相線式 相數 wiring", "點名": "點位代號 迴路代號 代號 tag tagname 標籤 編號 盤號", "分類": "類別 用電分類 用途分類 category type", "位置": "樓層 地點 位置路徑 區域 area location floor", "用途": "角色 role",
    "上層": "上層電表 上層迴路 上游 電源來自 parent 上層盤", "設備": "所屬設備 設備系統 系統 equipment", "確認狀態": "狀態", "備註": "註記 remark note notes 備考",
    "站號或設備 IP": "站號 slaveid unitid modbusid 設備ip 設備位址 modbus站號", "設備名稱": "設備 device 儀表名稱 儀表", "量測項目": "項目 測項 量測 點位名稱 參數 parameter 資料名稱 物理量", "單位": "unit units", "點位位址": "位址 暫存器 暫存器位址 modbus位址 address register addr 節點 主題 topic oid 物件 object 地址", "內容裡的欄位": "欄位 json路徑 path",
    "篩選條件": "條件 filter where", "位址寫法": "位址格式", "功能碼": "function fc functioncode 讀取功能碼", "資料型別": "型別 資料型態 資料格式 datatype type", "字組順序": "wordorder 位元組順序 byteorder 字序 endian", "倍率": "比例 係數 scale factor ratio 乘數", "描述名稱": "描述 說明 description", "名稱": "盤名 配電盤 配電盤名稱",
}
_FLAT = {"meter": ("IP 位址或網址", "連接埠"), "point": ("通訊格式", "IP 位址或網址", "連接埠", "資料庫名稱")}      # 一張表寫完時，連線的欄位跟在後面
_NUM = {"站號", "站號或設備 IP", "第幾迴路", "連接埠", "倍率", "契約容量（kW）", "讀取間隔（秒）"}


def bare(text: str) -> str:
    """標題比對：去掉「＊」、括號裡的字、標點。"""
    return re.sub(r"[*＊:：/\\.\-_()（）]", "", re.sub(r"[（(][^）)]*[）)]", "", squash(text)))


_SAME = {f: [bare(f), *(bare(x) for x in w.split())] for f, w in SAME.items()}
_SAME["連線名稱"].insert(0, "連線代號")            # 兩個都有時，別張表用的是代號


def _name(title: str) -> str:
    return re.sub(r"\s+", " ", title.replace("＊", "").replace("*", "")).strip()


# ---------------------------------------------------------------- 讀
def _cell(v) -> str:
    """儲存格 → 文字。匯出時為了不被當成公式加的 ' 要拿掉。"""
    t = unicodedata.normalize("NFC", intake.plain(v))
    return t[1:].strip() if t[:1] == "'" and t[1:2] in ("=", "+", "-", "@") else t


def _trim(rows) -> list[list[str]]:
    """列尾的空白拿掉；後面跟著幾十萬列空白時停下來。空白列留著，第幾列才對得上。"""
    out, blank, used = [], 0, 0
    for row in rows:
        vals = [_cell(v) for v in row[:MAX_COLS]]
        blank = 0 if any(vals) else blank + 1
        used += not blank
        if used > MAX_ROWS + 20:
            raise ConfigError(f"資料超過 {MAX_ROWS:,} 列，請分成幾個檔案匯入")
        if blank >= MAX_BLANK:
            break
        out.append(vals)
    while out and not any(out[-1]):
        out.pop()
    return out


def _merged(xml: bytes, rows: list[list[str]]) -> None:
    """直的合併儲存格：Excel 只有第一格有字，下面幾格補上同樣的字。"""
    from openpyxl.utils.cell import range_boundaries
    for ref in re.findall(rb'<(?:\w+:)?mergeCell\s[^>]*?ref="([A-Z0-9:]+)"', xml):
        try:
            c0, r0, _, r1 = range_boundaries(ref.decode())
        except ValueError:
            continue
        if r0 > len(rows) or c0 > len(rows[r0 - 1]) or not (v := rows[r0 - 1][c0 - 1]):
            continue
        for r in range(r0, min(r1, len(rows))):
            row = rows[r]
            if any(row):                            # 整列空白的不補，免得多出一列
                row.extend([""] * (c0 - len(row)))
                row[c0 - 1] = row[c0 - 1] or v


def sheets(name: str, raw: bytes) -> tuple[list[tuple[str, list[list[str]]]], list[str]]:
    """檔案 → [(工作表名稱, 每一列的文字)] 和說明。"""
    kind = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if kind == "xls":
        raise ConfigError("這是舊版的 Excel 檔。請在 Excel 按「檔案、另存新檔」，類型選「Excel 活頁簿（.xlsx）」，再匯入新的檔案")
    if kind == "numbers":
        raise ConfigError("這是 Numbers 的檔案。請在 Numbers 按「檔案、輸出至、Excel」，再匯入輸出的 .xlsx 檔")
    if kind not in ("xlsx", "xlsm", "csv", "txt"):
        raise ConfigError("請選 .xlsx 或 .csv 檔")
    if len(raw) > MAX_FILE:
        raise ConfigError("檔案超過 5 MB，請把要匯入的工作表另存成新的檔案")
    if not raw:
        raise ConfigError("這個檔案是空的")
    if kind in ("csv", "txt"):
        for enc in ("utf-16",) if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp950"):       # 台灣的 Excel 直接存 CSV 是 cp950
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ConfigError("CSV 的文字編碼讀不懂，請在 Excel 另存成「CSV UTF-8（逗號分隔）」")
        first = next((x for x in text.splitlines() if x.strip()), "")
        sep = max(",\t;", key=first.count)
        try:
            return [("", _trim(csv.reader(io.StringIO(text, newline=""), delimiter=sep)))], []
        except csv.Error:
            raise ConfigError("這個 CSV 檔讀不懂，請在 Excel 另存成「CSV UTF-8（逗號分隔）」") from None
    import openpyxl
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            if sum(x.file_size for x in z.infolist()) > MAX_UNZIP:
                raise ConfigError("這個 Excel 檔的內容太大。請把要匯入的工作表另存成新的檔案")
            wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
            out, notes = [], []
            for ws in wb.worksheets:
                if ws.sheet_state != "visible":
                    notes.append(f"工作表「{ws.title}」是隱藏的，沒有匯入")
                    continue
                ws.reset_dimensions()               # 有些軟體寫的範圍不對，會漏讀
                rows = _trim(ws.iter_rows(values_only=True, max_col=MAX_COLS))
                if rows and ws._worksheet_path in z.namelist():
                    _merged(z.read(ws._worksheet_path), rows)
                out.append((ws.title, rows))
            wb.close()
    except ConfigError:
        raise
    except Exception:                               # 壞掉或加密的檔案，openpyxl 丟的錯誤很多種
        raise ConfigError("這個 Excel 檔打不開。可能有設密碼或損壞，請用 Excel 另存成新的 .xlsx 檔再試") from None
    if not any(r for _, r in out):
        raise ConfigError("這個檔案裡沒有內容")
    return out, notes


def _head(row: list[str], where: str, notes: list[str]) -> list[str]:
    """標題列。重複的標題只用第一個，並且說出來。"""
    out, seen = [], set()
    for x in row:
        n = _name(x)
        if n and squash(n) in seen:
            notes.append(f"{where}有兩個「{n}」欄位，用左邊的那一個")
            n = ""
        seen.add(squash(n))
        out.append(n)
    return out


def _ours(rows: list[list[str]], names: list[str], least: int) -> tuple[int, dict[str, int]] | None:
    """前幾列裡有沒有我們的標題列：(第幾列, {欄位: 第幾欄})。"""
    by = {squash(n): n for n in names}
    for i, row in enumerate(rows[:10]):
        at = {}
        for j, x in enumerate(row):
            if (n := by.get(squash(_name(x)))) and n not in at:
                at[n] = j
        if len(at) >= least:
            return i, at
    return None


def _take(rows: list[list[str]], start: int, at: dict[str, int]):
    for n, row in enumerate(rows[start:], start + 1):
        v = {f: row[j] for f, j in at.items() if j < len(row) and row[j]}
        if v:
            yield n, v


def _unused(head: list[str], at: dict[str, int], rows, start: int, where: str, notes: list[str]) -> None:
    left = [h for j, h in enumerate(head) if h and h != WHY and j not in at.values() and any(j < len(r) and r[j] for r in rows[start:])]
    if left:
        notes.append(f"{where}沒有用到的欄位：{'、'.join(left[:12])}{f' 等 {len(left)} 個' if len(left) > 12 else ''}")


class Lines:
    """一張表寫完的檔案沒有「1 連線」，從每一列整理出連線。"""

    def __init__(self, known: dict):
        self.known, self.rows, self.by = known, [], {}

    def name(self, n: int, v: dict, kind: str = _M, keep: dict | None = None) -> str:
        """v 是這一列跟連線有關的欄位。回傳連線名稱。"""
        host, port = v.get("IP 位址或網址", ""), v.get("連接埠", "")
        name = v.get("連線") or self.known["at"].get((host.lower(), port or "502")) or (f"{host}{f':{port}' if port and port != '502' else ''}" if host else "")
        if not name:
            return ""
        k = squash(name)
        if k not in self.by:
            row = {"連線名稱": name, "通訊格式": v.get("通訊格式") or self.known["kind"].get(k) or ("REST API" if host.startswith("http") else kind), **{f: v[f] for f in ("IP 位址或網址", "連接埠", "資料庫名稱") if v.get(f)}}
            self.by[k] = {"s": "line", "n": n, "v": row, "auto": True, **({"keep": keep} if keep else {})}
            self.rows.append(self.by[k])
        else:
            row = self.by[k]["v"]
            for f in ("IP 位址或網址", "連接埠", "資料庫名稱"):
                if v.get(f):
                    row.setdefault(f, v[f])
        return name


def known_lines(lines: list[dict]) -> dict:
    return {"names": [str(x.get("name") or x["id"]) for x in lines], "kind": {squash(x.get("name") or x["id"]): intake.kind_of(x) for x in lines}, "at": {(str(x["host"]).lower(), str(x.get("port") or 502)): str(x.get("name") or x["id"]) for x in lines if x.get("host")}}


def read(name: str, raw: bytes, lines: list[dict] = (), ask: dict | None = None) -> dict:
    """檔案 → {"rows", "notes"}；認不得的表格 → {"map": 對欄位的資料}。ask 是人選好的對法。"""
    tabs, notes = sheets(name, raw)
    known = known_lines(list(lines))
    if ask:
        return _mapped(tabs, notes, known, ask)
    rows = _template(tabs, notes)
    for way in (_old_table, _scan, _flat):
        if rows is None:
            rows = way(tabs, notes, known)
    if rows is None:
        return {"map": _guess(tabs, notes), "notes": notes}
    if not rows:
        raise ConfigError("檔案裡只有標題，沒有可以匯入的列")
    return _done(rows, notes)


def _done(rows: list[dict], notes: list[str]) -> dict:
    if len(rows) > MAX_ROWS:
        raise ConfigError(f"資料超過 {MAX_ROWS:,} 列，請分成幾個檔案匯入")
    return {"rows": rows, "notes": notes}


def _template(tabs, notes: list[str]) -> list[dict] | None:
    """我們的範本或匯出檔。工作表改過名字的，看標題列認。"""
    found, other = {}, []
    for title, rows in tabs:
        s = next((k for k, t in SHEETS.items() if squash(t) == squash(title)), None)
        if s:
            got = _ours(rows, NAMES[s], 1 if s == "site" else 2)
        elif title in SKIP or not title:
            continue
        else:
            s, got = next(((k, g) for k in ("line", "point", "meter") if (g := _ours(rows, NAMES[k], 5)) and all(f in g[1] for f, must, *_ in FIELDS[k] if must)), (None, None))
        if got and s not in found:
            found[s] = (title, rows, *got)
        elif rows:
            other.append(title)
    if not {"line", "meter", "point"} & set(found):
        return None
    out, mine = [], []
    for s in SHEETS:
        if s not in found:
            continue
        title, rows, i, at = found[s]
        where = f"工作表「{title}」"
        _unused(_head(rows[i], where, mine), at, rows, i + 1, where, mine)
        out += [{"s": s, "n": n, "v": v} for n, v in _take(rows, i + 1, at)]
    if other:
        mine.append(f"沒有匯入的工作表：{'、'.join(other[:10])}")
    notes += mine
    return out


def _old_table(tabs, notes: list[str], known: dict) -> list[dict] | None:
    """電表通訊規劃對照表。代號和以前匯入的一樣，歷史資料才接得上。"""
    for title, rows in tabs:
        i = next((i for i, r in enumerate(rows) if "轉換器編號" in r), None)
        if i is None:
            continue
        lines, out, head = Lines(known), [], _head(rows[i], "", notes)
        hosts = {}
        for n, r in _take(rows, i + 1, {h: j for j, h in enumerate(head) if h}):
            get = lambda *names: next((r[x] for x in names if r.get(x)), "")
            gw, unit = get("轉換器編號"), get("站號", "Modbus ID (實體站號)")
            m = re.search(r"\d+", re.sub(r"(?i)rs-?\s*(232|422|485)", "", get("Port", "通訊埠(Port)")))
            port, host = int(m.group()) if m else 1, get("轉換器IP位址")
            branch, label, model = get("分路編號"), get("迴路名稱", "迴路名稱與用途"), get("電表型號")
            kind, area = get("型式", "電表型式"), get("樓層")
            title_ = " ".join(x for x in (branch, label) if x) or (f"{gw} {unit}" if gw and unit else "")
            v = {"站號": unit, "型號": model if importers.guess_template(model) else " ".join(x for x in (model, kind) if x), "迴路名稱": title_, "位置": area, "分類": importers.guess_category(title_) if title_ else ""}
            lid = f"{gw}-P{port}"
            if gw:
                v["連線"] = lines.name(n, {"連線": f"{gw} Port {port}", "IP 位址或網址": host, "連接埠": get("Modbus TCP Port") or str(501 + port)}, keep={"id": lid})
                if host and hosts.setdefault(lid, host) != host:
                    notes.append(f"第 {n} 列：{gw} 的 IP 和前面不同，用前面的 {hosts[lid]}")
            num = re.sub(r"\.0+$", "", unit)
            did = f"{lid}-{num}"
            keep = {"dev": did, "id": did, "name": f"{area} {get('錶箱編號')} 站號 {num}".strip()}
            if importers.guess_template(v["型號"]) == "dpm-ma3222" and (m := re.search(r"-\s*(\d+)\s*$", get("多迴路通道", "多迴路通道 (幾之幾)"))):
                v["第幾迴路"] = get("CT輸入") or str(int(m[1]))
                keep["id"] = f"{did}-{int(m[1])}"
            out.append({"s": "meter", "n": n, "v": {k: x for k, x in v.items() if x}, "keep": keep})
        return lines.rows + out
    return None


SCANS = (("BACnet", {"設備位址", "物件", "量測代號", "迴路名稱"}, "BACnet/IP", "物件"), ("SNMP", {"設備位址", "OID", "量測代號", "迴路名稱"}, "SNMP", "OID"), ("OPC UA", {"節點", "量測代號", "迴路名稱"}, "OPC UA", "節點"))


def _scan(tabs, notes: list[str], known: dict) -> list[dict] | None:
    """bacnet-scan、snmp-scan、opcua-scan 指令產生的檔案。迴路名稱空白的是沒有要匯入，和指令的規則一樣。"""
    from .bacnet import UNITS as BACNET_UNITS
    for _, rows in tabs:
        for name, need, kind, at in SCANS:
            if not rows or not need <= set(rows[0]):
                continue
            have = [n for n, k in known["kind"].items() if k == kind]
            line = next((x for x in known.get("names", []) if squash(x) in have), "") if len(have) == 1 else ""
            line = line or name
            lines, out, skip = Lines(known), [], 0
            for n, r in _take(rows, 1, {h: j for j, h in enumerate(rows[0]) if h}):
                title, q = r.get("迴路名稱", ""), r.get("量測代號", "")
                if not title:
                    skip += 1
                    continue
                m = QUANTITIES.get(q)
                was = r.get("單位", "")
                unit = r.get("換算單位", "") if name == "SNMP" else (BACNET_UNITS.get(was, ("", ""))[1] or ("%" if was == "percent" else "" if was == "no-units" else was)) if name == "BACnet" else ""
                if m:                               # 代號換成選單上的寫法
                    u = units.UNITS[m.dim].get(unit or units.standard(m.dim).id)
                    unit = (u.name or intake.NO_UNIT) if u else unit
                v = {"連線": lines.name(n, {"連線": line, "通訊格式": kind}), "站號或設備 IP": r.get("設備位址", ""), "設備名稱": r.get("設備名稱") or (r.get("設備位址", "") if name != "OPC UA" else title), "迴路名稱": title, "量測項目": m.name if m else q, "單位": unit,
                     "點位位址": r.get(at, "").replace(",", ":").replace(" ", "") if name == "BACnet" else r.get(at, ""), "倍率": r.get("scale", "") if r.get("scale") not in ("1", "1.0") else "", "分類": r.get("分類", ""), "位置": r.get("樓層", "")}
                out.append({"s": "point", "n": n, "v": {k: x for k, x in v.items() if x}})
            if skip:
                notes.append(f"有 {skip} 列沒有填「迴路名稱」，當成不要匯入")
            if not out:
                raise ConfigError("沒有可以匯入的列，請先在檔案裡填「量測代號」和「迴路名稱」")
            return lines.rows + out
    return None


def _flat(tabs, notes: list[str], known: dict) -> list[dict] | None:
    """CSV 範本：連線的 IP 和電表寫在同一張表。"""
    for title, rows in tabs:
        for s in ("point", "meter"):
            got = _ours(rows, [*NAMES[s], *_FLAT[s]], 4)
            if got and all(f in got[1] for f, must, *_ in FIELDS[s] if must):
                i, at = got
                where = f"工作表「{title}」" if title else ""
                _unused(_head(rows[i], where, notes), at, rows, i + 1, where, notes)
                return _split(s, _take(rows, i + 1, at), known)
        if (got := _ours(rows, NAMES["line"], 3)) and {"連線名稱", "通訊格式", "IP 位址或網址"} <= set(got[1]):
            return [{"s": "line", "n": n, "v": v} for n, v in _take(rows, got[0] + 1, got[1])]
    return None


def _split(s: str, rows, known: dict) -> list[dict]:
    lines, out = Lines(known), []
    for n, v in rows:
        if s == "line":
            out.append({"s": s, "n": n, "v": v})
            continue
        on = {f: v.pop(f) for f in _FLAT[s] if f in v} | ({"連線": v["連線"]} if v.get("連線") else {})
        if x := lines.name(n, on):
            v["連線"] = x
        out.append({"s": s, "n": n, "v": v})
    return lines.rows + out


# ---------- 對欄位 ----------
def _fields(s: str) -> list[str]:
    return [*NAMES[s][:1], *_FLAT.get(s, ()), *NAMES[s][1:]]


def _match(head: list[str], s: str) -> dict[str, int]:
    """標題 → 我們的欄位。先比完全相同，再比同義字，每一欄只用一次。"""
    keys, at = [bare(h) if h else "" for h in head], {}
    for rank in range(max(len(v) for v in _SAME.values())):
        for f in _fields(s):
            same = _SAME.get(f, [bare(f)])
            if f not in at and rank < len(same) and same[rank] in keys and (j := keys.index(same[rank])) not in at.values():
                at[f] = j
    return at


def _guess(tabs, notes: list[str], sheet: int | None = None, row: int | None = None, s: str = "") -> dict:
    """認不得的表格：先猜哪一張、標題在哪一列、每一欄是什麼，畫面上讓人改。"""
    best = None
    for i, (_, rows) in enumerate(tabs):
        if sheet is not None and i != sheet:
            continue
        for r in [row] if row is not None else range(min(len(rows), 20)):
            if r >= len(rows):
                continue
            head = [_name(x) for x in rows[r]]
            for k in [s] if s else ("meter", "point", "line"):
                n = len(_match(head, k)) - (2 if k == "line" else 0) + (1 if k == "point" and {"量測項目", "點位位址"} <= set(_match(head, k)) else 0)
                full = sum(bool(x) for x in head)
                if best is None or (n, full) > best[0]:
                    best = ((n, full), i, r, k)
    if best is None:
        raise ConfigError("這張工作表沒有內容")
    _, i, r, k = best
    rows = tabs[i][1]
    head = [_name(x) for x in rows[r]]
    at = {j: f for f, j in _match(head, k).items()}
    wide = max(len(x) for x in rows[r:r + 50])
    below = [x for x in rows[r + 1:] if any(x)]
    cols = [{"i": j, "name": head[j] if j < len(head) else "", "field": at.get(j, ""), "sample": [x[j][:60] if j < len(x) else "" for x in below[:3]]} for j in range(wide)]
    return {"sheets": [t or "這個檔案" for t, _ in tabs], "sheet": i, "row": r + 1, "s": k, "fields": {x: _fields(x) for x in ("line", "meter", "point")}, "must": {x: [f for f, must, *_ in FIELDS[x] if must] for x in ("line", "meter", "point")},
            "cols": [c for c in cols if c["name"] or any(c["sample"])], "count": len(below)}


def _mapped(tabs, notes: list[str], known: dict, ask: dict) -> dict:
    s, i, r = str(ask.get("s") or ""), int(ask.get("sheet") or 0), max(int(ask.get("row") or 1), 1) - 1
    if s not in ("", "line", "meter", "point") or not 0 <= i < len(tabs):
        raise ConfigError("對欄位的內容不對，請重新選檔")
    if not isinstance(ask.get("cols"), dict):       # 換了工作表或標題列：重新猜
        return {"map": _guess(tabs, notes, i, r if ask.get("row") else None, s), "notes": notes}
    at: dict[str, int] = {}
    for j, f in ask["cols"].items():
        if f:
            if f not in _fields(s):
                raise ConfigError(f"沒有「{f}」這個欄位")
            if f in at:
                raise ConfigError(f"「{f}」選了兩次，一個欄位只能對一次")
            at[f] = int(j)
    if not at:
        raise ConfigError("還沒有選任何欄位")
    rows = tabs[i][1]
    head = [_name(x) for x in rows[r]] if r < len(rows) else []
    _unused(head, at, rows, r + 1, "", notes)
    out = _split(s, _take(rows, r + 1, at), known)
    if not out:
        raise ConfigError("標題下面沒有內容。請確認標題在第幾列")
    if s == "point":
        _fill(out, at, notes)
    return _done(out, notes)


def _fill(rows: list[dict], at: dict[str, int], notes: list[str]) -> None:
    """別人的點位表常缺這兩欄。看得出來就先填，並且說出來。"""
    pts = [r["v"] for r in rows if r["s"] == "point"]
    if "設備名稱" not in at:
        for v in pts:
            if name := f"{v.get('連線', '')} {'站號 ' if v['站號或設備 IP'].isdigit() else ''}{v['站號或設備 IP']}".strip() if v.get("站號或設備 IP") else v.get("迴路名稱"):
                v["設備名稱"] = name
        notes.append("檔案裡沒有設備名稱，先用連線和站號當名稱")
    if "位址寫法" not in at:
        text = [re.sub(r"\.0+$", "", v["點位位址"]) for v in pts if v.get("點位位址")]
        style = STYLES[3] if text and all(re.fullmatch(r"0[xX][0-9a-fA-F]{1,4}", x) for x in text) else STYLES[2] if text and all(re.fullmatch(r"[0134]\d{4,5}", x) and 1 <= int(x[1:]) <= 65536 for x in text) else ""
        if style:
            for v in pts:
                v["位址寫法"] = style
            notes.append(f"位址都像「{text[0]}」，先當成「{style}」的寫法。請和手冊核對")


# ---------------------------------------------------------------- 寫
def _put(v, f: str):
    """填進 Excel 的值：站號這些寫成數字，其他是文字，而且不能變成公式。"""
    if v is None or v == "":
        return None
    t = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", intake.plain(v))
    if f in _NUM and re.fullmatch(r"-?\d{1,12}(\.\d+)?", t):
        return float(t) if "." in t else int(t)
    return safe(t)


_REG = ("位址寫法", "功能碼", "資料型別", "字組順序")
# 只填一種通訊格式的範本：(名稱, 用不到的欄位, 點位位址的提示, 這一種一定要填的欄位)。欄位名稱和通用範本相同，匯入走同一條路
ONLY = {
    "modbus-tcp": ("Modbus", ("資料庫名稱", "內容裡的欄位", "篩選條件"), "手冊上的暫存器位址，例如 40001。寫法選在「位址寫法」。", ("IP 位址或網址", "站號或設備 IP", "位址寫法")),
    "bacnet-ip": ("BACnet", ("IP 位址或網址", "資料庫名稱", "內容裡的欄位", "篩選條件", *_REG), "物件種類和編號，例如 analog-input:3。", ("站號或設備 IP",)),
    "opc-ua": ("OPC UA", ("資料庫名稱", "站號或設備 IP", "內容裡的欄位", "篩選條件", *_REG), "節點，例如 ns=2;s=Meter1.kW。", ("IP 位址或網址",)),
    "mqtt": ("MQTT", ("資料庫名稱", "站號或設備 IP", "篩選條件", *_REG), "主題，要寫完整，不能用 # 或 +。例如 building/b1/tank。", ("IP 位址或網址",)),
    "snmp": ("SNMP", ("IP 位址或網址", "資料庫名稱", "內容裡的欄位", "篩選條件", *_REG), "OID，例如 1.3.6.1.2.1.33.1.2.4.0。", ("站號或設備 IP",)),
    "rest": ("REST API", ("資料庫名稱", "站號或設備 IP", "篩選條件", *_REG), "網址後面的路徑，例如 inverter/1。伺服器網址填在「1 連線」。", ("IP 位址或網址", "內容裡的欄位")),
    "database": ("資料庫", ("站號或設備 IP", *_REG), "SELECT 開頭的查詢，例如 select tag, value from latest。", ("資料庫名稱", "內容裡的欄位")),
}


def forms() -> dict:
    """網頁表格用的欄位：必填和提示和範本相同；選了連線之後，用不到的欄位不顯示。"""
    return {"fields": {s: [[n, bool(m), tip] for n, m, _, tip in fs if s != "line" or n != "備註"] for s, fs in FIELDS.items()},
            "kinds": {k: {"id": p, "hide": list(ONLY[p][1]), "need": list(ONLY[p][3]), "where": ONLY[p][2]} for k, (p, *_) in intake.PROTO.items()}}


HELP = [("點位匯入範本",), (), ("1", "「1 連線」填閘道器或設備", "有幾個 IP（或同一個閘道器有幾個埠），就填幾列。"), ("2", "「2 電表」填選單裡有的電表", "選好型號就會自動帶出全部點位，不用填位址。"),
        ("3", "「3 其他點位」填其他設備", "水表、感測器、冰水主機、BACnet、MQTT 等，一列一個點位。沒有就留空。"), ("4", "存檔，拖進畫面", "有錯會標出是哪一格、怎麼改，也可以直接在畫面改。"), (),
        ("", "深藍色標題有「＊」", "一定要填。"), ("", "淺灰色標題", "可以空白。"), ("", "黃色格子", "這一列還缺這一格。"), ("", "選單裡找不到", "直接打字也可以，匯入時會問你。"), ("", "上層還不知道", "留空白。匯入後會列在「上層待確認」，程式不會自己猜。"), (),
        ("", "不要填密碼", "帳號和密碼匯入後在畫面輸入，這份檔案沒有密碼欄。"), ("", "「範例」工作表", "只是給你參考，不會被匯入。"), ("", "再匯入一次", "已經有的設備不會變成兩份。空白的格子表示不改，檔案裡沒有的設備也不會被刪除。")]


def book(tpls: dict, rows: list[dict] = (), why: dict[int, str] | None = None, tell: str = "", only: str = "") -> bytes:
    """範本、匯出檔、問題清單都是這一份。why 是「第幾筆 → 問題」，有給就多一欄。tell 是要寫在說明頁的話。only 是只給一種通訊格式用的範本。"""
    import openpyxl
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter as L
    from openpyxl.worksheet.datavalidation import DataValidation
    from openpyxl.worksheet.properties import PageSetupProperties

    kind, drop, where, need = ONLY.get(only, ("", (), "", ()))
    cols = {s: [(n, m or n in need, w, where if where and n == "點位位址" else tip) for n, m, w, tip in fs if n not in drop] for s, fs in FIELDS.items() if s != "meter" or only in ("", intake.MODBUS)}
    must, opt, gap, face = PatternFill("solid", fgColor="1F4E79"), PatternFill("solid", fgColor="D9E2EC"), PatternFill("solid", bgColor="FFE08A"), "Microsoft JhengHei"
    font, white, dark = Font(name=face, size=12), Font(name=face, size=12, bold=True, color="FFFFFF"), Font(name=face, size=12, bold=True, color="1B2733")
    middle = Alignment(horizontal="center", vertical="center", wrap_text=True)
    wb = openpyxl.Workbook()

    def head(ws, s, row=1, extra=False):
        for i, (n, m, w, _) in enumerate(cols[s] + ([(WHY, 0, 60, "")] if extra else []), 1):
            c = ws.cell(row, i, n + ("＊" if m else ""))
            c.fill, c.font, c.alignment = must if m else opt, white if m else dark, middle
            ws.column_dimensions[L(i)].width = max(w, ws.column_dimensions[L(i)].width if row > 1 else 0)
        ws.row_dimensions[row].height = 32

    menus = {k: v for k, v in intake._opts(tpls, []).items() if k not in ("連線", "單位")}
    if only:
        menus["通訊格式"] = [n for n, x in intake.PROTO.items() if x[0] == only]
    menus["單位"] = list(dict.fromkeys(n for us in intake._UNIT_NAMES.values() for n in us))
    count = {s: sum(r["s"] == s for r in rows) for s in SHEETS}
    first = wb.active
    first.title = "說明"
    first.sheet_view.showGridLines = False
    for k, w in (("A", 6), ("B", 30), ("C", 78)):
        first.column_dimensions[k].width = w
    text = list(HELP)
    if kind:
        text[0] = (f"點位匯入範本：{kind}",)
        if "IP 位址或網址" in drop:
            text[2] = ("1", "「1 連線」填一列就夠", "取一個名字、選通訊格式。設備的 IP 填在「3 其他點位」。")
    if "meter" not in cols:                         # 沒有「2 電表」：步驟少一個
        at = next(i for i, r in enumerate(text) if r[:1] == ("2",))
        text[at:at + 3] = [("2", "「3 其他點位」填要收的點位", "一列一個點位。這一種通訊格式不用填「2 電表」，所以沒有那一張。"), ("3", *text[at + 2][1:])]
    if kind:
        text.append(("", f"這份只給 {kind} 用", "其他通訊格式請下載那一種的範本，或用通用範本。好幾份可以一份一份匯入。"))
    for i, r in enumerate([*text, *([("", "沒有列出的設備", tell)] if tell else [])], 1):
        for j, v in enumerate(r, 1):
            c = first.cell(i, j, v)
            c.font, c.alignment = Font(name=face, size=20 if i == 1 else 12, bold=i == 1 or j < 3), Alignment(vertical="center", wrap_text=i > 1)
        first.row_dimensions[i].height = 36 if i == 1 else 26
    for r in first.iter_rows(min_col=2, max_col=2):
        if r[0].value in (look := {"深藍色標題有「＊」": must, "淺灰色標題": opt, "黃色格子": PatternFill("solid", fgColor="FFE08A")}):
            r[0].fill = look[r[0].value]
            if look[r[0].value] is must:
                r[0].font = white
    todo = [("site", wb.create_sheet(SHEETS["site"], 0))] + [(s, wb.create_sheet(SHEETS[s])) for s in ("line", "meter", "point", "board") if s in cols]
    ex, menu = wb.create_sheet("範例"), wb.create_sheet("選單")
    ref = {}
    for i, (k, vals) in enumerate(menus.items(), 1):
        menu.cell(1, i, k).font = dark
        menu.column_dimensions[L(i)].width = 28
        for j, x in enumerate(vals, 2):
            menu.cell(j, i, x).font = font
        ref[k] = f"'選單'!${L(i)}$2:${L(i)}${len(vals) + 1}"
    menu.protection.sheet = True
    ref["連線"] = f"'{SHEETS['line']}'!$A$2:$A${max(count['line'] + 100, 200)}"
    whole = {"站號": (1, 247), "第幾迴路": (1, 24), "連接埠": (1, 65535)}
    for s, ws in todo:
        mine, end = cols[s], 2 if s == "site" else max(count[s] + 500, 1000)
        head(ws, s, extra=why is not None)
        ws.freeze_panes = {"site": "A2", "line": "B2", "meter": "E2", "point": "D2", "board": "B2"}[s]
        last = L(len(mine))
        for i, (n, m, _, tip) in enumerate(mine, 1):
            rng, num = f"{L(i)}2:{L(i)}{end}", whole.get(n)
            dv = DataValidation(type="list", formula1=ref[n], allow_blank=True) if n in ref else DataValidation(type="whole", operator="between", formula1=str(num[0]), formula2=str(num[1]), allow_blank=True) if num else DataValidation(allow_blank=True)
            dv.promptTitle, dv.prompt, dv.showInputMessage = n[:32], tip[:250], True
            if n in ref or num:                     # 只警告不禁止，選單沒有的型號也要能打
                dv.showErrorMessage, dv.errorStyle = True, "warning"
                dv.errorTitle, dv.error = ("和選單不同", "選單裡沒有這個。仍然可以保留，匯入時會再問你。") if n in ref else ("數字不在範圍", f"要在 {num[0]} 到 {num[1]} 之間。")
            ws.add_data_validation(dv)
            dv.add(rng)
            if m:
                ws.conditional_formatting.add(rng, FormulaRule(formula=[f'AND(LEN({L(i)}2)=0,COUNTA($A2:${last}2)>0)'], fill=gap))
            if n == "IP 位址或網址":
                ws.conditional_formatting.add(rng, FormulaRule(formula=[f'AND(LEN({L(i)}2)=0,LEN($B2)>0,LEFT($B2,6)<>"BACnet",$B2<>"SNMP",ISERROR(SEARCH("SQLite",$B2)))'], fill=gap))
            if n == "資料庫名稱":
                ws.conditional_formatting.add(rng, FormulaRule(formula=[f'AND(LEN({L(i)}2)=0,LEFT($B2,3)="資料庫")'], fill=gap))
            text = n in ("點位位址", "點名", "站號或設備 IP", "篩選條件", "上層")      # 文字格式，Excel 才不會把 0x、1-2 改掉
            for r in range(2, (end if n == "點位位址" else min(end, count[s] + 60)) + 1):
                c = ws.cell(r, i)
                c.font = font
                if text:
                    c.number_format = "@"
    at = dict.fromkeys(SHEETS, 1)
    sheet = dict(todo)
    for k, r in enumerate(rows):
        s = r["s"]
        at[s] += 1
        for i, f in enumerate(NAMES[s], 1):
            raw = r["v"].get(f)
            if (x := _put(strip_login(raw) if isinstance(raw, str) else raw, f)) is not None:
                sheet[s].cell(at[s], i).value = x
        if why is not None and why.get(k):
            c = sheet[s].cell(at[s], len(NAMES[s]) + 1, safe(strip_login(why[k])))
            c.font, c.alignment = font, Alignment(wrap_text=True, vertical="center")
    ex.cell(1, 1, "這一張只是參考，不會被匯入").font = Font(name=face, size=14, bold=True)
    r = 3
    for s, _ in todo:
        ex.cell(r, 1, SHEETS[s]).font = Font(name=face, size=13, bold=True)
        head(ex, s, r + 1)
        r += 2
        for v in _examples(s, only):
            for i, (f, *_) in enumerate(cols[s], 1):
                if f in v:
                    ex.cell(r, i, _put(v[f], f)).font = font
            r += 1
        r += 1
    for ws in wb:
        ws.page_setup.orientation, ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = "landscape", 1, 0
        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    wb.active = wb.index(first if not rows else sheet[max(("line", "meter", "point"), key=count.get)])
    for ws in wb:
        ws.sheet_view.tabSelected = ws is wb.active
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _examples(s: str, only: str) -> list[dict]:
    """那種通訊格式的範例：用到它的連線才列。"""
    if not only or s in ("site", "board"):
        return EXAMPLE[s]
    on = {x["連線名稱"] for x in EXAMPLE["line"] if intake.PROTO[x["通訊格式"]][0] == only}
    return [x for x in EXAMPLE[s] if x.get("連線名稱", x.get("連線")) in on]


def flat_csv(s: str) -> bytes:
    """CSV 範本：一張表，連線的 IP 寫在同一列。CSV 沒有下拉選單。"""
    must = {f for f, m, *_ in FIELDS[s] if m} | {"IP 位址或網址"}
    buf = io.StringIO()
    csv.writer(buf).writerow([f + ("＊" if f in must else "") for f in _fields(s)])
    return b"\xef\xbb\xbf" + buf.getvalue().encode()


def example_rows() -> list[dict]:
    return [{"s": s, "n": i, "v": {k: intake.plain(x) for k, x in v.items()}} for s in SHEETS for i, v in enumerate(EXAMPLE[s], 2)]
