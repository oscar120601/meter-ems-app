"""點位匯入的草稿：填到一半的內容存在這台電腦的 data/import-drafts/，一份一個檔案，換一台電腦登入也能繼續。

草稿不影響收集，也不進設定檔。裡面有內網 IP，所以檔案只給執行這個程式的帳號看，內容不寫進日誌。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from . import intake
from .files import strip_login, write_text

FOLDER = "import-drafts"
MAX_DRAFTS, MAX_SIZE = 20, 20_000_000
ID = re.compile(r"[a-z0-9]{8,40}")


def _slim(r: dict) -> dict:
    """只留範本上有的欄位。沒有帳號密碼的欄位，寫在網址裡的也拿掉。"""
    v = {k: strip_login(x[:intake.MAX_TEXT]) for k, x in r["v"].items() if k in intake.NAMES[r["s"]] and x}
    return {"s": r["s"], "n": r["n"], "v": v, **{k: r[k] for k in ("auto", "upd", "keep") if r.get(k)}}


class Drafts:
    def __init__(self, folder: str | Path):
        self.folder, self.lock = Path(folder) / FOLDER, threading.Lock()

    def _path(self, id: str) -> Path:
        if not isinstance(id, str) or not ID.fullmatch(id):
            raise ValueError("沒有這份草稿")
        return self.folder / f"{id}.json"

    def _read(self, id: str) -> dict | None:
        f = self._path(id)
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            return {"id": id, "name": str(d["name"]), "who": str(d["who"]), "t": float(d["t"]), "rev": int(d["rev"]), "by": str(d.get("by") or ""), "web": bool(d["web"]), "rows": intake.clean(d["rows"])}
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError):
            raise ValueError("這份草稿的檔案壞了，讀不出來") from None

    @staticmethod
    def _head(d: dict) -> dict:
        return {k: d[k] for k in ("id", "name", "who", "t", "rev")} | {"n": len(d["rows"])}

    def list(self) -> list[dict]:
        out = []
        for f in self.folder.glob("*.json"):
            if ID.fullmatch(f.stem):
                try:
                    if d := self._read(f.stem):
                        out.append(self._head(d))
                except (ValueError, OSError):       # 壞掉的也列出來，才丟得掉
                    try:
                        out.append({"id": f.stem, "name": "", "who": "", "t": f.stat().st_mtime, "rev": 0, "n": 0, "bad": True})
                    except OSError:
                        pass                        # 剛好被別人刪掉就略過
        return sorted(out, key=lambda d: -d["t"])

    def load(self, id: str) -> dict:
        with self.lock:
            if d := self._read(id):
                return {k: x for k, x in d.items() if k != "by"}
        raise ValueError("這份草稿已經不在了，可能已經加入或被丟掉")

    def save(self, id: str, rev: int, name: str, web: bool, rows, who: str, by: str = "") -> dict:
        """rev 是上次拿到的版本。別人先存過就不存，把對方的時間和名字告訴畫面，讓人選。

        by 是哪一個開著的畫面。上一次就是它存的，版本對不上只是網路斷掉、沒收到回覆，不算和別人撞到。"""
        rows = [_slim(r) for r in intake.clean(rows)]
        with self.lock:
            was = self._read(id)
            if (was["rev"] if was else 0) != rev and not (was and by and was["by"] == by):
                return {"clash": self._head(was) if was else {"gone": True}}
            if not was and len(list(self.folder.glob("*.json"))) >= MAX_DRAFTS:
                raise ValueError(f"最多留 {MAX_DRAFTS} 份草稿，請先丟掉不用的")
            d = {"name": name.strip()[:60] or "未命名", "who": who, "t": round(time.time(), 3), "rev": (was["rev"] if was else rev) + 1, "by": by, "web": web, "rows": rows}
            self._write(id, d)
        return {"rev": d["rev"], "t": d["t"]}

    def _write(self, id: str, d: dict) -> None:
        text = json.dumps(d, ensure_ascii=False)
        if len(text) > MAX_SIZE:
            raise ValueError("內容太多，請分成幾份")
        try:
            write_text(self._path(id), text, private=True)
        except OSError as e:
            raise ValueError(f"主機的硬碟寫不進去（{e.strerror or '不明原因'}）") from None

    def drop(self, id: str, rev: int) -> None:
        with self.lock:
            try:
                was = self._read(id)
            except ValueError:
                was = {"rev": rev}                  # 壞掉的沒有版本可以比
            if was and was["rev"] != rev:
                raise ValueError("這份草稿剛被別人改過，沒有丟掉。請重新打開這一頁再看一次")
            self._path(id).unlink(missing_ok=True)

    def finish(self, used: list[dict], who: str) -> None:
        """設定存檔成功之後：用掉的草稿刪掉。有錯而沒有加入的列（left）留著，之後還能繼續改。加入以後又被別人改過的不動。"""
        for u in used:
            with self.lock:
                try:
                    d = self._read(u.get("id"))
                    if not d or d["rev"] != u.get("rev"):
                        continue
                    if left := [d["rows"][i] for i in u.get("left") or [] if 0 <= i < len(d["rows"])]:
                        self._write(d.pop("id"), d | {"rows": [_slim(r) for r in left], "rev": d["rev"] + 1, "who": who, "t": round(time.time(), 3)})
                    else:
                        self._path(d["id"]).unlink(missing_ok=True)
                except (ValueError, TypeError, OSError):     # 設定已經存好了，草稿清不掉不算失敗
                    continue
