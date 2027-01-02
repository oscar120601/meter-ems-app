"""設定變更紀錄：每次啟動比對 site.yaml 和自訂範本，改過就留一版，可以看差異和還原。"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

import yaml

from .files import strip_login
from .quantities import QUANTITIES
from .templates import ConfigError

HIDE = re.compile(r"password|token|secret|url|headers|username|community|^key(_env)?$", re.I)
KEEP = 300
BY_MONTH = ("site", "changes")                  # 依月份生效的契約容量、電價、碳排係數，用月份當路徑
LABEL = {"site": "案場", "lines": "線路", "devices": "設備", "circuits": "迴路", "alerts": "告警", "backup": "備份", "monthly_mail": "月報寄送", "chillers": "冰水系統", "clock": "主機時間", "contract_kw": "契約容量", "changes": "依月份", "tariff": "電價",
         "host": "位址", "port": "連接埠", "unit": "站號", "template": "電表範本", "interval_s": "讀取週期", "slow_interval_s": "慢速週期", "name": "名稱", "category": "分類", "area": "樓層", "role": "角色",
         "channel": "輸入", "holidays": "假日", "workdays": "補班日", "work_hours": "上班時間", "report_by": "月報製作單位", "floor_m2": "全館面積", "carbon_factor": "碳排係數", "points": "點位", "scale": "倍率", "address": "位址", "path": "位置階層", "parent": "上層迴路", "nodes": "配電盤", "equip": "設備", "check": "確認狀態", "note": "備註", "tag": "點名", "labels": "點位名稱",
         "type": "型別", "function": "功能碼", "word_order": "字組順序", "max_gap": "合併讀取", "manual": "手冊", "style": "位址寫法", "shift": "位址差", "checked": "核對日期", "label": "名稱", "at": "手冊上的位址"}


def _flat(x, path=()) -> dict[tuple, object]:
    """攤平成 {路徑: 值}。清單用 id 當路徑，調換順序不會被當成修改。"""
    if isinstance(x, dict):
        items = x.items()
    elif isinstance(x, list) and x and all(isinstance(v, dict) and v.get("id") is not None for v in x):
        items = ((v["id"], v) for v in x)
    elif path == BY_MONTH and isinstance(x, list) and x and all(isinstance(v, dict) and v.get("from") for v in x):
        items = ((f"{v['from']} 起", {k: y for k, y in v.items() if k != "from"}) for v in x)
    else:
        return {path: x}
    out = {}
    for k, v in items:
        out |= _flat(v, (*path, str(k)))
    return out or {path: {}}


def diff(a: dict[str, str], b: dict[str, str]) -> list[dict]:
    """兩版設定差在哪裡：[{where, old, new}]"""
    out = []
    for f in sorted(set(a) | set(b)):
        try:
            x, y = _flat(yaml.safe_load(a.get(f, "")) or {}), _flat(yaml.safe_load(b.get(f, "")) or {})
        except yaml.YAMLError:
            x, y = {}, {(): "格式有誤"}
        head = [] if f == "site.yaml" else [f"型號 {next((d[('name',)] for d in (y, x) if d.get(('name',))), Path(f).name)}"]
        gone = lambda p, other: p if p[:2] == BY_MONTH else next((p[:i] for i in range(1, len(p)) if not any(q[:i] == p[:i] for q in other)), p)
        seen = set()
        for p in sorted(set(x) | set(y)):
            if p in x and p in y and x[p] == y[p]:
                continue
            q = gone(p, y) if p not in y else gone(p, x) if p not in x else p        # 整台設備新增或刪除只列一行
            if q in seen or q == ():
                continue
            seen.add(q)
            whole = q != p
            val = lambda d: None if p not in d else "（整項）" if whole else "（不顯示）" if any(HIDE.search(k) for k in q) else "、".join(map(str, d[p])) if isinstance(d[p], list) else str(d[p])
            out.append({"where": " › ".join(head + [LABEL.get(k) or (QUANTITIES[k].name if ("labels" in q or "points" in q) and k in QUANTITIES else k) for k in q]), "old": val(x), "new": val(y)})
    return out


def _mask(changes: list[dict]) -> list[dict]:
    """舊版本留下的紀錄可能還有當時沒遮到的內容，列出來之前再遮一次。"""
    hide = lambda v: v if v is None or v == "（整項）" else "（不顯示）"
    clean = lambda v: strip_login(v) if isinstance(v, str) else v
    return [x | ({"old": hide(x["old"]), "new": hide(x["new"])} if any(HIDE.search(k) for k in x["where"].split(" › ")) else {"old": clean(x["old"]), "new": clean(x["new"])}) for x in changes]


class History:
    def __init__(self, store, site_file, clock=time.time, off: int = 28800):
        self.off = off
        self.store, self.file, self.clock = store, Path(site_file) if site_file else None, clock

    def read(self) -> dict[str, str]:
        t = self.file.parent / "templates"
        return {"site.yaml": self.file.read_text(encoding="utf-8")} | ({f"templates/{p.name}": p.read_text(encoding="utf-8") for p in sorted(t.glob("*.yaml"))} if t.is_dir() else {})

    def _last(self, db):
        r = db.execute("select id, files from config_rev order by id desc limit 1").fetchone()
        return (r[0], json.loads(r[1])) if r else (None, None)

    def note(self, who: str = "", why: str = "") -> bool:
        """設定和上一版不同就留一版。回傳有沒有變。"""
        if not self.file or not self.file.is_file():
            return False
        now = self.read()
        with self.store.lock:
            db = self.store.db
            _, old = self._last(db)
            if old == now:
                return False
            changes = [] if old is None else diff(old, now)
            db.execute("insert into config_rev(made, who, why, files, changes) values(?,?,?,?,?)", (int(self.clock()), who, why or ("第一次記錄" if old is None else ""), json.dumps(now, ensure_ascii=False), json.dumps(changes, ensure_ascii=False)))
            db.execute("delete from config_rev where id not in (select id from config_rev order by id desc limit ?)", (KEEP,))
            db.commit()
        return True

    def list(self) -> dict:
        c = self.store.reader()
        try:
            rows = c.execute("select id, made, who, why, changes from config_rev order by id desc").fetchall()
            _, last = self._last(c)
        finally:
            c.close()
        try:
            pending = bool(self.file and last is not None and self.read() != last)
        except OSError:
            pending = False
        return {"file": bool(self.file), "pending": pending, "versions": [{"id": i, "made": m, "who": w, "why": y, "changes": _mask(json.loads(ch))} for i, m, w, y, ch in rows]}

    def get(self, i: int) -> dict[str, str]:
        c = self.store.reader()
        try:
            r = c.execute("select files from config_rev where id=?", (i,)).fetchone()
        finally:
            c.close()
        if not r:
            raise ValueError("找不到這一版設定")
        return json.loads(r[0])

    def restore(self, i: int, who: str) -> None:
        """寫回設定檔，重新啟動後生效。先檢查那一版讀得懂，而且現在的設定也會留一版。"""
        from . import config
        files = self.get(i)
        if any(not re.fullmatch(r"site\.yaml|templates/[^/\\]+", n) or ".." in n for n in files):
            raise ValueError("這一版設定的檔名不對，不能還原")
        if not self.file:
            raise ValueError("試用模式沒有設定檔")
        with tempfile.TemporaryDirectory() as d:
            for name, text in files.items():
                (Path(d) / name).parent.mkdir(exist_ok=True)
                (Path(d) / name).write_text(text, encoding="utf-8")
            try:
                config.parse(yaml.safe_load(files["site.yaml"]) or {}, Path(d) / "templates", self.file.parent)
            except (ConfigError, yaml.YAMLError, ValueError, TypeError, AttributeError) as e:
                raise ValueError(f"這一版設定現在不能用：{e}") from None
        self.note()
        made = []
        try:
            for name, text in files.items():
                p = self.file.parent / name
                p.parent.mkdir(exist_ok=True)
                tmp = p.with_name(p.name + ".new")
                made.append((tmp, p))
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:       # 先確實寫進硬碟再換掉舊的，停電才不會變成空檔
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
            for tmp, p in made:
                os.replace(tmp, p)
        except OSError as e:
            raise ValueError(f"設定檔寫不進去：{e.strerror or e}。容器版請確認 config 資料夾可以寫入") from None
        finally:
            for tmp, _ in made:
                tmp.unlink(missing_ok=True)
        r = next(x for x in self.list()["versions"] if x["id"] == i)
        t = time.gmtime(r["made"] + self.off)
        self.note(who, f"還原成 {t.tm_mon}/{t.tm_mday} {t.tm_hour:02}:{t.tm_min:02} 的版本")
