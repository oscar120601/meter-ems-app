"""系統設定：在網頁上改假日、補班日、上班時間、月報的製作單位、通知、月報寄送、電價和契約容量，不必自己改 site.yaml。

和設定精靈用同一把鎖、同一套檢查和變更紀錄。只動有改的欄位，設定檔其他內容原封不動。
"""
from __future__ import annotations

import copy
import re
import threading
from datetime import date

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import Field

from . import notice_settings, tariff, term_settings
from .accounts import on_this_computer
from .config import parse_floor_m2
from .notify import SendError
from .wizard import Auth, Wizard, _not_a_meter

WHY = "系統設定"
MAX_DAYS, MAX_BY = 400, 60
DAYS = {"holidays": "假日", "workdays": "補班日"}


class Values(Auth):
    rev: str = Field(max_length=64)
    holidays: list[str] = Field(max_length=5000)
    workdays: list[str] = Field(max_length=5000)
    work_hours: list[float] = Field(max_length=10)
    report_by: str = Field(max_length=2000)
    floor_m2: object = None                         # 沒送這個欄位（舊網頁）就不動原本的面積；送 None 或空字串才清空
    notice: dict | None = None                      # 只送有改的部分；內容在 notice_settings 檢查
    terms: dict | None = None                       # 電價與契約容量的整份清單，有改才送；內容在 term_settings 檢查


class Terms(Auth):
    rev: str = Field(max_length=64)
    terms: dict


class Try(Auth):
    rev: str = Field(max_length=64)
    kind: str = Field(max_length=20)
    value: dict


class Quiet(APIRoute):
    """欄位格式不對時，預設會把整份送來的內容附在錯誤裡，那裡面有密碼。"""

    def get_route_handler(self):
        inner = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await inner(request)
            except RequestValidationError as e:
                raise RequestValidationError([{k: x[k] for k in ("type", "loc", "msg") if k in x} for x in e.errors()]) from None
        return handler


def _site(d: dict) -> dict:
    s = d.get("site") or {}
    if not isinstance(s, dict):
        raise ValueError("設定檔的 site 格式不對，請先修好設定檔")
    return s


def _line(x) -> str:
    """單行文字，去掉頭尾空白。"""
    return re.sub(r"\s*[\r\n\t]+\s*", " ", str(x or "")).strip()


def _now(d: dict) -> dict:
    """設定檔現在的值。日期有沒有加引號都讀得懂。"""
    s, out = _site(d), {}
    for k, name in DAYS.items():
        v = s.get(k) or []
        if not isinstance(v, list):
            raise ValueError(f"設定檔 site 的 {k}（{name}）要寫成 [\"2027-01-01\"] 這種格式，請先修好設定檔")
        out[k] = sorted({str(x) for x in v})
    h = s.get("work_hours", [8, 18])
    try:
        a, b = h
        out["work_hours"] = [float(a), float(b)]
    except (TypeError, ValueError):
        raise ValueError("設定檔 site 的 work_hours 要寫成 [8, 18] 這種格式，請先修好設定檔") from None
    return out | {"report_by": _line(s.get("report_by")), "floor_m2": parse_floor_m2(s.get("floor_m2"), "設定檔 site 的 floor_m2")}


def _clean(b: Values) -> dict:
    out = {}
    for k, name in DAYS.items():
        days = {x.strip() for x in b.__dict__[k]}
        for x in sorted(days):
            try:
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", x):
                    raise ValueError
                date.fromisoformat(x)
            except ValueError:
                raise ValueError(f"{name}裡的「{x[:20]}」不是存在的日期，請刪掉或改成正確的日期") from None
        if len(days) > MAX_DAYS:
            raise ValueError(f"{name}最多 {MAX_DAYS} 天，現在有 {len(days)} 天")
        out[k] = sorted(days)
    if both := sorted(set(out["holidays"]) & set(out["workdays"])):
        raise ValueError(f"{'、'.join(both[:5])} 同時是假日和補班日，請刪掉其中一個")
    h = b.work_hours
    if len(h) != 2 or not (0 <= h[0] <= 24 and 0 <= h[1] <= 24):
        raise ValueError("上班時間要在 0 點到 24 點之間")
    if h[0] >= h[1]:
        raise ValueError("上班的結束時間要晚於開始時間。目前不支援跨夜，例如 22 點到隔天 6 點")
    by = _line(b.report_by)
    if len(by) > MAX_BY:
        raise ValueError(f"月報製作單位最多 {MAX_BY} 個字，現在有 {len(by)} 個字")
    res = out | {"work_hours": list(h), "report_by": by}
    if "floor_m2" in b.model_fields_set:
        v = b.floor_m2
        if v is None or (isinstance(v, str) and not v.strip()):
            res["floor_m2"] = None
        else:
            res["floor_m2"] = parse_floor_m2(v, "全館樓地板面積")
    return res


class SiteSettings:
    def __init__(self, wz: Wizard):
        self.wz, self.trying = wz, threading.Lock()

    def load(self, mail=None) -> dict:
        rev, d = self.wz._file()
        if not rev:
            raise ValueError("試用模式還沒有設定檔。請先用設定精靈接上真的電表，再回來設定")
        return {"rev": rev, "restart": self.wz.restart is not None, "max_days": MAX_DAYS, "max_by": MAX_BY,
                "offdays": {str(y): [f"{y}-{x}" for x in v.split()] for y, v in tariff.OFFDAYS.items()}, "notice": notice_settings.show(d), "mail": self._mail(mail), "terms": term_settings.show(_site(d))} | _now(d)

    @staticmethod
    def _mail(mail) -> dict | None:
        """下一次什麼時候寄月報，畫面用來說明改了以後會怎樣。"""
        if mail is None:
            return None
        last = mail.last_month(mail.clock())
        return {"next": mail.status().get("next") if mail.active else None, "last": last, "sent": mail.sent(last)}

    def save(self, b: Values, who: str) -> dict:
        want = _clean(b)
        with self.wz.saving:
            d = self.wz.same(b.rev)
            if not b.rev:
                raise ValueError("試用模式還沒有設定檔。請先用設定精靈接上真的電表，再回來設定")
            now = _now(d)
            diff = {k: v for k, v in want.items() if v != now[k]}
            new = self._terms(d, b.terms) if b.terms else None
            if not (notice_settings.apply(d, b.notice) if b.notice else False) and not diff and not (new and new["lines"]):
                raise ValueError("沒有改任何東西，不用存檔")
            if "work_hours" in diff:
                diff["work_hours"] = [int(x) if x == int(x) else x for x in want["work_hours"]]
            if "floor_m2" in diff and diff["floor_m2"] is not None and diff["floor_m2"] == int(diff["floor_m2"]):
                diff["floor_m2"] = int(diff["floor_m2"])
            if diff:
                site = d["site"] = dict(_site(d))
                for k, v in diff.items():
                    if v:
                        site[k] = v
                    else:                           # 清空就是沒有這項設定
                        site.pop(k, None)
            if new and new["lost"] and b.terms.get("sure") is not True:
                raise ValueError(f"{'、'.join(new['lost'])}會一起刪掉。確定的話，請先勾選「我知道會刪掉」再存檔")
            self.wz.parse(d)                        # 整份讀得懂才寫入
            self.wz.write(d, who, WHY)
        return {"saved": True, "restart": self.wz.again()}

    def _terms(self, d: dict, b: dict) -> dict:
        """把電價與契約容量放進 d。沒有改就不動，設定檔的寫法才不會變。"""
        site = copy.deepcopy(_site(d))
        r = term_settings.check(site, b, lambda s: self.wz.parse(d | {"site": s}))
        if r["lines"]:
            d["site"] = site
        return r

    def terms(self, b: Terms) -> dict:
        """還沒存檔，先看改了什麼、影響哪些月份。"""
        d = self.wz.same(b.rev)
        if not b.rev:
            raise ValueError("試用模式還沒有設定檔。請先用設定精靈接上真的電表，再回來設定")
        return self._terms(d, b.terms)

    def test(self, b: Try, here: bool) -> dict:
        if not self.trying.acquire(blocking=False):
            raise ValueError("正在送另一則測試，請等它送完再按")
        try:
            d = self.wz.same(b.rev)
            if not b.rev:
                raise ValueError("試用模式還沒有設定檔。請先用設定精靈接上真的電表，再回來設定")
            return notice_settings.try_one(d, b.kind, b.value, self.wz.site, lambda host, port: _not_a_meter(host, port, here))
        except SendError as e:
            raise ValueError(str(e)) from None
        finally:
            self.trying.release()


def install(app, wz: Wizard, gate, run) -> None:
    """權限和設定精靈相同：只有管理者；還沒有帳號時，要在主機上操作或輸入設定碼。"""
    api, ss = APIRouter(prefix="/api/config", route_class=Quiet), SiteSettings(wz)

    @api.post("/load")
    def load(b: Auth, request: Request):
        gate(request, b.code)
        return run(ss.load, getattr(app.state, "mail", None))

    @api.post("/save")
    def save(b: Values, request: Request):
        return run(ss.save, b, gate(request, b.code))

    @api.post("/terms")
    def terms(b: Terms, request: Request):
        gate(request, b.code)
        return run(ss.terms, b)

    @api.post("/test")
    def test(b: Try, request: Request):
        gate(request, b.code)
        return run(ss.test, b, on_this_computer(request))

    app.include_router(api)
