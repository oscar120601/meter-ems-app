"""系統設定的「通知與月報寄送」：Email、LINE、停擺通知、告警門檻、月報寄送。

密碼、token 和監看網址只進不出，畫面只知道有沒有設定過。錯誤訊息也不能帶出它們的內容。
"""
from __future__ import annotations

import math
import re
import time
import urllib.parse

from . import notify

MAX_TO = 20
LIMITS = {"offline_min": ("設備斷線幾分鐘才通知", 10, 1, 1440), "contract_pct": ("預估需量到契約容量的幾 %", 95, 50, 100), "disk_free_gb": ("硬碟剩多少 GB", 2, 0, 1000)}
SECURITY = {465: "ssl", 25: "none"}
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?")
LINE_ID = re.compile(r"[UCR][0-9a-fA-F]{32}")
KINDS = ("email", "line", "heartbeat")
SECRET = {"email": "password", "line": "token", "heartbeat": "url"}


# ---------------------------------------------------------------- 讀設定檔
def _part(d: dict, key: str, where: str) -> dict:
    v = d.get(key) or {}
    if not isinstance(v, dict):
        raise ValueError(f"設定檔的 {where} 格式不對，請先修好設定檔")
    return v


def _list(v) -> list[str]:
    return [str(x).strip() for x in (v if isinstance(v, list) else [v]) if x]


def _num(v, default):
    """設定檔裡的數字。看不懂的照原樣給畫面，讓人看得到要改什麼。"""
    if v is None:
        return default
    try:
        n = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(v) if not math.isfinite(n) else int(n) if n == int(n) else n


def _has(x: dict, key: str) -> dict:
    """密碼有沒有設定過、是不是用環境變數，不含內容。"""
    env = x.get(f"{key}_env")
    return {"has": bool(env) or x.get(key) not in (None, ""), "env": str(env or "")}


def _email(x: dict) -> dict:
    port, user = _num(x.get("port"), 587), str(x.get("username") or "")
    return {"host": str(x.get("host") or ""), "port": port, "security": str(x.get("security") or SECURITY.get(port, "starttls")), "username": user,
            "from": str(x.get("from") or user), "to": _list(x.get("to"))}


def _ratio(v):
    n = _num(v, .95)
    return n if isinstance(n, str) else _num(round(n * 100, 4), 95)


def show(d: dict) -> dict:
    """設定檔現在的值，給畫面用。"""
    a, m = _part(d, "alerts", "alerts"), _part(d, "monthly_mail", "monthly_mail")
    e, ln, h = (_part(a, k, f"alerts 的 {k}") for k in KINDS)
    return {"email": {"use": bool(e)} | _email(e) | _has(e, "password"), "line": {"use": bool(ln), "to": _list(ln.get("to"))} | _has(ln, "token"),
            "heartbeat": {"use": bool(h), "every_min": _num(h.get("every_min"), 5)} | _has(h, "url"),
            "limits": {"offline_min": _num(a.get("offline_min"), 10), "contract_pct": _ratio(a.get("contract_ratio")), "disk_free_gb": _num(a.get("disk_free_gb"), 2)},
            "monthly": {"use": bool(m), "to": _list(m.get("to")), "day": _num(m.get("day"), 3), "hour": _num(m.get("hour"), 9), "min_complete": _num(m.get("min_complete"), .95)}}


# ---------------------------------------------------------------- 檢查畫面送來的
def _text(v, name: str, most: int = 300) -> str:
    s = "" if v is None else v
    if not isinstance(s, str) or len(s) > most:
        raise ValueError(f"{name}的內容不對或太長")
    return s


def _plain(v, name: str, most: int = 300) -> str:
    """一個字都不能有空白的欄位；貼上時頭尾多的空白和換行先去掉。"""
    s = _text(v, name, most).strip()
    if re.search(r"[^\x21-\x7e]", s):
        raise ValueError(f"{name}不能有空白、換行或中文，請檢查有沒有多貼到東西")
    return s


def _number(v, name: str, low: float, high: float, whole: bool = False):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high or whole and v != int(v):
        raise ValueError(f"{name}要是 {low} 到 {high} 之間的{'整數' if whole else '數字'}")
    return int(v) if v == int(v) else v


def _people(v, name: str, rule: re.Pattern, hint: str) -> list[str]:
    if not isinstance(v, list) or len(v) > 1000 or any(not isinstance(x, str) for x in v):
        raise ValueError(f"{name}的格式不對")
    out = {}
    for x in (x.strip() for x in v):
        if x and not rule.fullmatch(x):
            raise ValueError(f"{name}裡的「{x[:60]}」不對，{hint}")
        if x:
            out.setdefault(x.lower(), x)
    if not out:
        raise ValueError(f"請填{name}")
    if len(out) > MAX_TO:
        raise ValueError(f"{name}最多 {MAX_TO} 個，現在有 {len(out)} 個")
    return list(out.values())


def _mails(v, name: str) -> list[str]:
    return _people(v, name, ADDRESS, "要是完整的電子郵件地址，一行一個")


def _keep(new: dict, key: str, fresh: str) -> None:
    """有重新輸入才換掉；改成直接存在設定檔，不再用環境變數。"""
    if fresh:
        new[key] = fresh
        new.pop(f"{key}_env", None)


def _password(v) -> str:
    s = _text(v, "Email 的密碼", 1000)
    if re.search(r"[^\x20-\x7e]", s):               # 郵件登入只收這些字；不說是哪個字
        raise ValueError("Email 的密碼只能有英文、數字和符號，請檢查有沒有多貼到換行或中文")
    return s


def _set_email(old: dict, b: dict) -> dict:
    want = {"host": _plain(b.get("host"), "郵件伺服器", 255), "port": _number(b.get("port"), "Email 的埠號", 1, 65535, True), "security": b.get("security"),
            "username": _text(b.get("username"), "Email 的帳號").strip(), "from": _plain(b.get("from"), "寄件人"), "to": _mails(b.get("to"), "告警收件人")}
    if not want["host"] or not re.fullmatch(r"[A-Za-z0-9.:_-]+", want["host"]):
        raise ValueError("郵件伺服器要填名稱或 IP，例如 smtp.gmail.com，不用加 http://")
    if want["security"] not in ("starttls", "ssl", "none"):
        raise ValueError("Email 的加密方式要選 STARTTLS、SSL 或不加密")
    if re.search(r"[^\x20-\x7e]", want["username"]):
        raise ValueError("Email 的帳號不能有中文或換行")
    if not ADDRESS.fullmatch(want["from"]):
        raise ValueError("寄件人要是完整的電子郵件地址")
    fresh, was, new = _password(b.get("password")), _email(old), dict(old)
    have = _has(old, "password")["has"]
    if fresh and not want["username"]:
        raise ValueError("有填 Email 的密碼，但沒有填帳號")
    moved = was["host"].lower() != want["host"].lower() or any(was[k] != want[k] for k in ("port", "security", "username"))
    if want["username"] and not fresh:
        if have and moved:                          # 不然改成別人的伺服器，就能收到原本的密碼
            raise ValueError("郵件伺服器、埠號、加密方式或帳號改了，請重新輸入密碼")
        if not have:
            raise ValueError("請輸入 Email 的密碼")
    if not want["username"]:
        new.pop("password", None)
        new.pop("password_env", None)
    _keep(new, "password", fresh)
    for k, v in want.items():                       # 順序不能換：沒寫的加密方式和寄件人會跟著埠號、帳號變
        if _email(new)[k] != v:
            new[k] = v
    return new


def _set_line(old: dict, b: dict) -> dict:
    new, to, fresh = dict(old), _people(b.get("to"), "LINE 收件人", LINE_ID, "要填使用者 ID 或群組 ID（U 或 C 開頭共 33 個字），不是名稱"), _plain(b.get("token"), "LINE 的 token", 2000)
    if not fresh and not _has(old, "token")["has"]:
        raise ValueError("請輸入 LINE 的 channel access token")
    _keep(new, "token", fresh)
    if _list(old.get("to")) != to:
        new["to"] = to
    return new


def _url_host(url: str) -> tuple[str, int]:
    u = urllib.parse.urlsplit(url)
    if u.scheme.lower() not in ("http", "https") or not u.hostname or u.username is not None:
        raise ValueError
    return u.hostname, u.port or (443 if u.scheme.lower() == "https" else 80)


def _set_heartbeat(old: dict, b: dict) -> dict:
    new, every, fresh = dict(old), _number(b.get("every_min"), "停擺通知幾分鐘報一次平安", 1, 1440), _plain(b.get("url"), "停擺通知的網址", 2000)
    if fresh:
        try:
            _url_host(fresh)
        except ValueError:
            raise ValueError("停擺通知的網址不對，要從 http:// 或 https:// 開始，網址裡不能有帳號密碼") from None
        if not fresh.startswith(("http://", "https://")):
            fresh = re.sub(r"^[^:]+", lambda m: m[0].lower(), fresh)
    elif not _has(old, "url")["has"]:
        raise ValueError("請輸入停擺通知的網址")
    _keep(new, "url", fresh)
    if _num(old.get("every_min"), 5) != every:
        new["every_min"] = every
    return new


SET = {"email": _set_email, "line": _set_line, "heartbeat": _set_heartbeat}


def _asked(b: dict, k: str) -> dict:
    v = b[k]
    if not isinstance(v, dict):
        raise ValueError("送來的通知設定格式不對")
    return v


def apply(d: dict, b: dict) -> bool:
    """把畫面送來的部分放進 d，沒送的不動、也不檢查。回傳有沒有改。"""
    if bad := set(b) - {*KINDS, "limits", "monthly"}:
        raise ValueError(f"沒有這項設定：{'、'.join(sorted(bad))[:60]}")
    a, was = dict(_part(d, "alerts", "alerts")), (d.get("alerts"), d.get("monthly_mail"))
    for k in KINDS:
        if k not in b:
            continue
        v = _asked(b, k)
        if v.get("use") is True:
            a[k] = SET[k](_part(a, k, f"alerts 的 {k}"), v)
        elif v.get("use") is False:
            a.pop(k, None)
        else:
            raise ValueError("送來的通知設定格式不對")
    if "limits" in b:
        v, now = _asked(b, "limits"), show(d)["limits"]
        for k, (name, _, low, high) in LIMITS.items():
            n = _number(v.get(k), name, low, high)
            if n != now[k]:
                a["contract_ratio" if k == "contract_pct" else k] = round(n / 100, 6) if k == "contract_pct" else n
    m = dict(_part(d, "monthly_mail", "monthly_mail"))
    if "monthly" in b:
        v = _asked(b, "monthly")
        if v.get("use") is False:
            m = {}
        elif v.get("use") is True:
            now = show(d)["monthly"]
            new = {"to": _mails(v.get("to"), "業主收件人"), "day": _number(v.get("day"), "月報寄送日", 1, 28, True), "hour": _number(v.get("hour"), "月報寄送的時間", 0, 23, True)}
            m |= {k: x for k, x in new.items() if x != now[k]}
        else:
            raise ValueError("送來的通知設定格式不對")
    if m and not a.get("email"):
        raise ValueError("月報要用 Email 寄。請先設定 Email，或把月報寄送關掉")
    for k, v in (("alerts", a), ("monthly_mail", m)):
        if v:
            d[k] = v
        elif d.get(k):
            d.pop(k)
    return (d.get("alerts"), d.get("monthly_mail")) != was


# ---------------------------------------------------------------- 送一則測試
def hello(site) -> tuple[str, str]:
    one = lambda s: " ".join(str(s or "").splitlines()).strip()
    return f"[{one(site.title)}] {one(site.name)}：測試通知", "收到這則訊息，表示告警通知設定正確。"


def try_one(d: dict, kind: str, b: dict, site, blocked) -> dict:
    """用畫面上還沒存的內容送一則。blocked(位址, 埠) 說這個位址能不能連。業主的信箱不在這裡，不會收到。"""
    if kind not in KINDS:
        raise ValueError("沒有這種通知")
    x = SET[kind](_part(_part(d, "alerts", "alerts"), kind, f"alerts 的 {kind}"), b)
    ch = {"email": notify.Email, "line": notify.Line, "heartbeat": notify.Heartbeat}[kind](x)
    if kind != "line":
        try:
            at = (ch.host, ch.port) if kind == "email" else _url_host(ch.url)
        except ValueError:
            raise ValueError("停擺通知的網址不對，請重新輸入") from None
        if blocked(*at):
            raise ValueError("這個位址指向執行這套系統的電腦自己，或是特殊位址。要測試請到那台電腦上操作")
    if kind == "heartbeat":
        ch.step(time.time())
        if ch.error:
            raise notify.SendError(ch.error)
        return {"to": [], "note": ""}
    try:
        ch.send(*hello(site), f"test-{time.time()}")
    except notify.PartlySent as e:
        return {"to": ch.to, "note": str(e)}
    return {"to": ch.to, "note": ""}
