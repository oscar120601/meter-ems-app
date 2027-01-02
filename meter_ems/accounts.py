"""登入與權限。沒有建立任何帳號時不用登入；建立第一個帳號後，所有畫面和資料都要登入才看得到。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .files import write_text

log = logging.getLogger("meter_ems")
USER_FILE = "users.json"
COOKIE = "ems_session"
ROLES = {"admin": "管理者", "engineer": "工程人員", "viewer": "檢視者"}
STATUS_NAME = {"ok": "正常", "off": "已停用", "expired": "已到期"}
LOG_DAYS, LOG_MAX, LOG_MERGE_S = 400, 20_000, 300
LOG_KINDS = {
    "login_ok": "登入成功",
    "login_fail": "登入失敗",
    "blocked": "暫停登入",
    "logout": "登出",
    "password": "自己改密碼",
    "setup": "建立第一個管理者",
    "add": "新增帳號",
    "remove": "刪除帳號",
    "role": "改權限",
    "reset_pw": "重設密碼",
    "disable": "停用帳號",
    "enable": "啟用帳號",
    "until": "改到期日",
}
_UNSET = object()
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
MIN_PASSWORD = 8
HOURS, REMEMBER_DAYS = 12, 90
TRY_WINDOW, TRY_IP, TRY_NAME = 300, 10, 30           # 5 分鐘內每個 IP、每個帳號可以輸錯的次數
NAME = re.compile(r"[\w.@-]{1,40}")
# 檢視者只能看，而且只能看這裡列的；新增的 API 沒有列進來就看不到，不會不小心開放
VIEWER_WRITE = {"/api/table.xlsx"}                   # 把畫面上的表格轉成 Excel，不會改到資料
VIEWER = {"/api/site", "/api/overview", "/api/live", "/api/series", "/api/idle", "/api/heat", "/api/duration", "/api/compare", "/api/cost", "/api/cost/month", "/api/chiller", "/api/export",
          "/api/report/idle", "/api/report/compare", "/api/report/cost", "/api/report/chiller", "/api/report/tree", "/api/report/monthly", "/api/password",
          "/api/dashboards", "/api/share", "/api/period", "/api/usage", "/api/demand", "/api/tree", "/api/events", "/api/monthly"}
# 網頁只能執行自己的程式，就算有人把程式碼存進名稱或設定裡也跑不起來
HEADERS = {"Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'",
           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}
PUBLIC = {"/api/me", "/api/login", "/api/logout", "/api/setup", "/api/health"}


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()


MAX_UNTIL = date(2999, 12, 31)


def _parse_date(s) -> date:
    if not isinstance(s, str) or not DATE_RE.fullmatch(s):
        raise ValueError("到期日格式不對，請寫成 YYYY-MM-DD")
    return date.fromisoformat(s)


def _valid_date(s) -> str:
    d = _parse_date(s)
    if d > MAX_UNTIL:
        raise ValueError("到期日最晚到 2999-12-31，不設期限請留空")
    return s


class Accounts:
    def __init__(self, folder: str | Path, tz_offset_h: float | None = None, clock=None):
        self.path = Path(folder) / USER_FILE
        self.lock = threading.RLock()
        self._stamp, self._data = None, None
        self._hashing = threading.Semaphore(2)       # 雜湊很吃 CPU，同時最多兩個，不影響收集
        self._dummy = secrets.token_bytes(16)
        self._tz_set = tz_offset_h is not None
        self.off_s = int(round((8.0 if tz_offset_h is None else tz_offset_h) * 3600))
        self._clock = clock

    def _now(self) -> float:
        return time.time() if self._clock is None else self._clock()

    # ---------- 檔案 ----------
    def load(self) -> dict:
        """讀帳號檔，改過才重讀。檔案壞掉時丟出錯誤，不會變成不用登入。"""
        with self.lock:
            try:
                s = self.path.stat()
            except FileNotFoundError:
                self._stamp = self._data = None
                return {"secret": "", "users": {}}
            stamp = (s.st_mtime_ns, s.st_size, s.st_ino)
            if stamp != self._stamp or self._data is None:
                try:
                    d = json.loads(self.path.read_text(encoding="utf-8"))
                    if len(d["secret"]) < 32 or not d["users"]:
                        raise ValueError
                    for u in d["users"].values():
                        if u["role"] not in ROLES or not u["salt"] or not u["hash"]:
                            raise ValueError
                        if "off" in u and not isinstance(u["off"], bool):
                            raise ValueError
                        if "until" in u and u["until"] is not None:
                            _parse_date(u["until"])
                        if "rev" in u and (isinstance(u["rev"], bool) or not isinstance(u["rev"], int) or u["rev"] < 0):
                            raise ValueError
                except (ValueError, KeyError, TypeError, AttributeError):
                    raise ValueError(f"{self.path} 的內容壞了，請從備份還原這個檔案") from None
                self._stamp, self._data = stamp, d
            return self._data

    def _save(self, d: dict) -> None:
        write_text(self.path, json.dumps(d, ensure_ascii=False, indent=1), private=True)
        self._stamp = None

    def _expired(self, u: dict, now: float | None = None) -> bool:
        until = u.get("until")
        if not until:
            return False
        y, m, day = map(int, until.split("-"))
        tz = timezone(timedelta(seconds=self.off_s))
        try:
            end_ts = (datetime(y, m, day, tzinfo=tz) + timedelta(days=1)).timestamp()
        except (OverflowError, OSError, ValueError):
            return False
        return (self._now() if now is None else now) >= end_ts

    def _status(self, u: dict, now: float | None = None) -> str:
        if u.get("off"):
            return "off"
        if self._expired(u, now):
            return "expired"
        return "ok"

    def _change(self, fn) -> None:
        with self.lock:
            d = json.loads(json.dumps(self.load()))
            fn(d)
            if not any(u["role"] == "admin" and not u.get("off") and not u.get("until") for u in d["users"].values()):
                raise ValueError("至少要留一個正常使用、而且沒有到期日的管理者")
            d["secret"] = d["secret"] or secrets.token_hex(32)
            self._save(d)

    # ---------- 帳號 ----------
    @property
    def enabled(self) -> bool:
        return bool(self.load()["users"])

    def exists(self, name: str) -> bool:
        return name in self.load()["users"]

    def state(self, name: str) -> str | None:
        u = self.load()["users"].get(name)
        return self._status(u) if u is not None else None

    def users(self) -> list[dict]:
        now = self._now()
        out = []
        for n, u in self.load()["users"].items():
            st = self._status(u, now)
            out.append({"name": n, "role": u["role"], "role_name": ROLES[u["role"]], "created": u.get("created", ""),
                        "off": bool(u.get("off")), "until": u.get("until"), "status": st, "status_name": STATUS_NAME[st]})
        return out

    @staticmethod
    def _password(password: str) -> dict:
        if not MIN_PASSWORD <= len(password) <= 200:
            raise ValueError(f"密碼至少要 {MIN_PASSWORD} 個字")
        salt = secrets.token_bytes(16)
        return {"salt": salt.hex(), "hash": _hash(password, salt)}

    def add(self, name: str, password: str, role: str, first: bool = False, until: str | None = None) -> None:
        if not NAME.fullmatch(name):
            raise ValueError("帳號只能用文字、數字和 . _ - @，最多 40 個字")
        if role not in ROLES:
            raise ValueError("沒有這種權限")
        clean_until = _valid_date(until) if until else None
        pw = self._password(password)

        def fn(d):
            if first and d["users"]:
                raise ValueError("已經有帳號了，請重新整理後登入")
            if name in d["users"]:
                raise ValueError(f"已經有「{name}」這個帳號")
            if not d["users"] and role != "admin":
                raise ValueError("第一個帳號要是管理者")
            u = {"role": role, **pw, "created": time.strftime("%Y-%m-%d %H:%M")}
            if clean_until:
                u["until"] = clean_until
            d["users"][name] = u
        self._change(fn)

    def update(self, name: str, role: str | None = None, password: str | None = None, off: bool | None = None, until=_UNSET) -> None:
        if role is not None and role not in ROLES:
            raise ValueError("沒有這種權限")
        pw = self._password(password) if password is not None else {}
        clean_until = _UNSET if until is _UNSET else (None if not until else _valid_date(until))

        def fn(d):
            if name not in d["users"]:
                raise ValueError(f"沒有「{name}」這個帳號")
            u = d["users"][name]
            was_expired = self._expired(u)
            u.update(pw, **({"role": role} if role else {}))
            if off is True:
                if not u.get("off"):
                    u["off"] = True
                    u["rev"] = u.get("rev", 0) + 1
            elif off is False:
                u.pop("off", None)
                if clean_until is _UNSET and u.get("until") and was_expired:
                    u.pop("until", None)
            if clean_until is not _UNSET:
                if clean_until is None:
                    u.pop("until", None)
                else:
                    u["until"] = clean_until
            if was_expired and not self._expired(u) and not u.get("off"):
                u["rev"] = u.get("rev", 0) + 1
        self._change(fn)

    def enable(self, name: str) -> None:
        """啟用帳號，同時清掉已經過期的到期日。"""
        self.update(name, off=False)

    def disable(self, name: str) -> None:
        """停用帳號，原本的登入立即失效且重啟後不會復活。"""
        self.update(name, off=True)

    def remove(self, name: str) -> None:
        def fn(d):
            if d["users"].pop(name, None) is None:
                raise ValueError(f"沒有「{name}」這個帳號")
        self._change(fn)

    def verify(self, name: str, password: str) -> bool:
        u = self.load()["users"].get(name)
        if len(password) > 200:
            return False
        with self._hashing:                          # 沒有這個帳號也照樣算一次，回應時間才不會洩漏帳號是否存在
            h = _hash(password, bytes.fromhex(u["salt"]) if u else self._dummy)
        return u is not None and hmac.compare_digest(h, u["hash"])

    # ---------- 登入憑證：簽章內含密碼雜湊與停用次數，改密碼、刪帳號或停用後舊的立刻失效 ----------
    def _sign(self, d: dict, name: str, exp: str) -> str:
        """exp 是「到期時間.亂數」；沒有亂數或沒有 rev 的是舊版發的，未停用前仍然有效。"""
        u = d["users"][name]
        rev = u.get("rev", 0)
        msg = f"{name}\n{exp}\n{u['hash']}" + (f"\n{rev}" if rev else "")
        return hmac.new(bytes.fromhex(d["secret"]), msg.encode(), hashlib.sha256).hexdigest()

    def token(self, name: str, seconds: int) -> str:
        exp = f"{int(self._now()) + seconds}.{secrets.token_hex(8)}"        # 同一秒登入的兩台裝置也要是不同的憑證，登出才不會互相影響
        return f"{base64.urlsafe_b64encode(name.encode()).decode().rstrip('=')}.{exp}.{self._sign(self.load(), name, exp)}"

    def user(self, token: str) -> dict | None:
        d = self.load()
        try:
            n, rest = token.split(".", 1)
            exp, sig = rest.rsplit(".", 1)
            name, end = base64.urlsafe_b64decode(n + "=" * (-len(n) % 4)).decode(), int(exp.split(".")[0])
        except ValueError:
            return None
        now = self._now()
        if name not in d["users"] or end < now or not hmac.compare_digest(sig.encode(), self._sign(d, name, exp).encode()):
            return None
        if sig in d.get("out", {}):                  # 已經登出的
            return None
        u = d["users"][name]
        if u.get("off") or self._expired(u, now):
            return None
        return {"name": name, "role": u["role"]}

    def sign_out(self, token: str) -> None:
        """登出後這份憑證就不能再用，就算之前被人複製走。其他裝置的登入不受影響。"""
        if self.user(token) is None:
            return
        exp, sig = token.split(".")[1], token.rsplit(".", 1)[1]

        def fn(d):
            now = self._now()
            d["out"] = {s: e for s, e in d.get("out", {}).items() if e > now} | {sig: int(exp)}
        self._change(fn)


class AccountLog:
    """登入和帳號異動紀錄（存在資料庫 account_log 表）。資料庫寫不進去時只印錯誤，不擋登入與操作。"""

    def __init__(self, store, clock=None):
        self.store, self._clock = store, clock

    def record(self, kind: str, target: str = "", who: str = "", ip: str = "", note: str = "") -> None:
        now = int(time.time() if self._clock is None else self._clock())
        try:
            with self.store.lock:
                db = self.store.db
                merged = False
                if kind in ("login_fail", "blocked"):
                    row = db.execute("select id, ts, kind, note from account_log where target=? and ip=? order by id desc limit 1", (target, ip)).fetchone()
                    if row and row[2] == kind and row[3] == note and 0 <= now - row[1] <= LOG_MERGE_S:
                        db.execute("update account_log set count=count+1 where id=?", (row[0],))
                        merged = True
                if not merged:
                    db.execute("insert into account_log(ts, kind, target, who, ip, note, count) values(?,?,?,?,?,?,1)", (now, kind, target[:80], who[:80], ip[:80], note[:200]))
                cutoff = now - LOG_DAYS * 86400
                db.execute("delete from account_log where ts<?", (cutoff,))
                db.execute("delete from account_log where id not in (select id from account_log order by id desc limit ?)", (LOG_MAX,))
                db.commit()
        except Exception as e:
            log.error("帳號紀錄寫入失敗：%s", e)

    def list(self, target: str = "", only_fail: bool = False, limit: int = 50, offset: int = 0) -> dict:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        where, args = [], []
        t = target.strip()
        if t:
            where.append("instr(lower(target), lower(?)) > 0")
            args.append(t)
        if only_fail:
            where.append("kind in ('login_fail', 'blocked')")
        sql_w = (" where " + " and ".join(where)) if where else ""
        c = self.store.reader()
        try:
            total = c.execute(f"select count(*) from account_log{sql_w}", args).fetchone()[0]
            rows = c.execute(f"select id, ts, kind, target, who, ip, note, count from account_log{sql_w} order by ts desc, id desc limit ? offset ?", (*args, limit, offset)).fetchall()
        finally:
            c.close()
        items = [{"id": r[0], "ts": r[1], "kind": r[2], "kind_name": LOG_KINDS.get(r[2], r[2]), "target": r[3], "who": r[4], "ip": r[5], "note": r[6], "count": r[7]} for r in rows]
        return {"items": items, "total": total, "has_more": offset + len(items) < total, "keep_days": LOG_DAYS, "keep_max": LOG_MAX}


class Tries:
    """登入失敗次數。"""

    def __init__(self):
        self.lock, self.fails = threading.Lock(), defaultdict(deque)

    def blocked(self, ip: str, name: str) -> bool:
        now = time.time()
        with self.lock:
            for k in [k for k, q in self.fails.items() if not q or q[-1] < now - TRY_WINDOW]:
                del self.fails[k]
            return any(sum(t > now - TRY_WINDOW for t in self.fails.get(k, ())) >= n for k, n in ((("ip", ip), TRY_IP), (("name", name), TRY_NAME)))

    def fail(self, ip: str, name: str = "") -> None:
        with self.lock:
            for k in (("ip", ip), ("name", name)) if name else (("ip", ip),):
                self.fails[k].append(time.time())
                while len(self.fails[k]) > TRY_NAME:
                    self.fails[k].popleft()


class Login(BaseModel):
    name: str = Field(max_length=100)
    password: str = Field(max_length=1000)
    remember: bool = False


class NewUser(BaseModel):
    name: str
    password: str
    role: str
    until: str | None = None


class Change(BaseModel):
    name: str
    role: str | None = None
    password: str | None = None
    off: bool | None = None
    until: str | None = None


class Name(BaseModel):
    name: str


class MyPassword(BaseModel):
    old: str
    new: str


def may(role: str, method: str, path: str) -> bool:
    if path in PUBLIC or path == "/api/password":
        return True
    if path == "/api/users" or path.startswith("/api/users/"):
        return role == "admin"
    if path.startswith(("/api/wizard/", "/api/config/", "/api/bring/")) or path == "/api/rename":
        return role == "admin"
    if role in ("admin", "engineer"):
        return True
    if method not in ("GET", "HEAD"):
        return path in VIEWER_WRITE
    return path in VIEWER or path.startswith("/api/dashboards/image/")


def on_this_computer(r: Request) -> bool:
    """只有在主機本人的瀏覽器才能建立第一個帳號，免得同網段的人搶先設定。"""
    host = re.sub(r":\d+$", "", r.headers.get("host") or "")
    # 有這些標頭代表經過代理，來源看起來是本機，其實可能是別人
    proxied = any(h in r.headers for h in ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip", "forwarded", "via"))
    return r.client is not None and r.client.host in ("127.0.0.1", "::1") and host in ("127.0.0.1", "localhost", "[::1]") and not proxied


def install(app: FastAPI, acc: Accounts, title: str = "能源管理系統", store=None) -> None:
    tries = Tries()
    alog = AccountLog(store, clock=acc._now) if store is not None else None
    app.state.account_log = alog

    def rec(kind: str, target: str = "", who: str = "", request: Request | None = None, note: str = "") -> None:
        if alog is not None:
            ip = request.client.host if request and request.client else ""
            alog.record(kind, target, who, ip, note)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.scope["path"]
        request.state.user = None
        # /api/v1 用金鑰，不看登入；網頁檔案本身沒有資料
        if path.startswith("/api/") and not path.startswith("/api/v1/"):
            # 其他網站的網頁送不出這個標頭，擋掉借用登入身分的請求
            if request.method not in ("GET", "HEAD") and request.headers.get("x-ems") != "1":
                return JSONResponse({"detail": "請從這套系統的畫面操作"}, 403)
            try:
                need = acc.enabled
                user = acc.user(request.cookies.get(COOKIE, "")) if need else None
            except (ValueError, OSError):
                return JSONResponse({"detail": "帳號檔讀不出來，請看主機上的說明或從備份還原 users.json"}, 503)
            request.state.user = user
            if need and user is None and path not in PUBLIC:
                return JSONResponse({"detail": "請先登入"}, 401)
            if need and user is not None and not may(user["role"], request.method, path):
                return JSONResponse({"detail": "這個帳號沒有權限"}, 403)
            if not need and (path == "/api/password" or path.startswith("/api/users")):
                return JSONResponse({"detail": "還沒有建立帳號"}, 403)
        r = await call_next(request)
        if path.startswith("/api/"):
            r.headers.setdefault("Cache-Control", "no-store")
        for k, v in HEADERS.items():
            r.headers.setdefault(k, v)
        return r

    api = APIRouter(prefix="/api")

    def run(fn, *a, **k):
        try:
            return fn(*a, **k)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    def sign_in(request: Request, response: Response, name: str, remember: bool):
        sec = REMEMBER_DAYS * 86400 if remember else HOURS * 3600
        response.set_cookie(COOKIE, acc.token(name, sec), max_age=sec if remember else None, httponly=True, samesite="strict", secure=request.url.scheme == "https")

    def safe_target(name: str) -> str:
        """帳號不存在時不寫輸入內容，避免把誤打在帳號欄的密碼記進資料庫。"""
        try:
            return name if acc.exists(name) else "不存在的帳號"
        except (ValueError, OSError):
            return "不存在的帳號"

    def check(request: Request, name: str, password: str, check_status: bool = False):
        ip = request.client.host if request.client else ""
        if tries.blocked(ip, name):
            rec("blocked", safe_target(name), "", request, "輸錯太多次，暫停 5 分鐘")
            raise HTTPException(429, "輸錯太多次，請過 5 分鐘再試")
        if not acc.verify(name, password):
            tries.fail(ip, name)
            rec("login_fail", safe_target(name), "", request, "帳號或密碼不對")
            raise HTTPException(400, "帳號或密碼不對")
        if check_status:
            st = acc.state(name)
            if st == "off":
                rec("login_fail", name, "", request, "帳號已停用")
                raise HTTPException(400, "這個帳號已停用，請找管理者")
            if st == "expired":
                rec("login_fail", name, "", request, "帳號已到期")
                raise HTTPException(400, "這個帳號已到期，請找管理者")

    boot = secrets.token_hex(4)                      # 每次啟動都不同，網頁用來判斷重新啟動好了沒

    @api.get("/health")
    def health():
        ok = getattr(app.state, "healthy", lambda: True)()
        return JSONResponse({"app": "meter-ems", "ok": ok, "boot": boot}, 200 if ok else 503)

    @api.get("/me")
    def me(request: Request):
        need, u = acc.enabled, request.state.user
        return {"title": title, "login": need, "user": u and {**u, "role_name": ROLES[u["role"]]}, "can_setup": not need and on_this_computer(request), "roles": ROLES, "min_password": MIN_PASSWORD}

    @api.post("/login")
    def login(b: Login, request: Request, response: Response):
        name = b.name.strip()
        check(request, name, b.password, check_status=True)
        sign_in(request, response, name, b.remember)
        rec("login_ok", name, name, request)
        return {"ok": True}

    @api.post("/logout")
    def logout(request: Request, response: Response):
        u = request.state.user
        try:
            acc.sign_out(request.cookies.get(COOKIE, ""))
        except (ValueError, OSError):
            pass                                    # 帳號檔讀寫不了，至少把瀏覽器的登入清掉
        if u:
            rec("logout", u["name"], u["name"], request)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @api.post("/setup")
    def setup(b: Login, request: Request, response: Response):
        if not on_this_computer(request):
            raise HTTPException(403, "第一個帳號只能在執行這套系統的那台電腦上建立")
        name = b.name.strip()
        run(acc.add, name, b.password, "admin", first=True)
        sign_in(request, response, name, b.remember)
        rec("setup", name, name, request)
        return {"ok": True}

    @api.post("/password")
    def password(b: MyPassword, request: Request, response: Response):
        name = request.state.user["name"]
        check(request, name, b.old)
        run(acc.update, name, password=b.new)
        sign_in(request, response, name, False)
        rec("password", name, name, request)
        return {"ok": True}

    @api.get("/users")
    def users():
        return acc.users()

    @api.post("/users")
    def add(b: NewUser, request: Request):
        name = b.name.strip()
        run(acc.add, name, b.password, b.role, False, b.until)
        actor = request.state.user["name"]
        note = ROLES[b.role] + (f"，到期日 {b.until}" if b.until else "")
        rec("add", name, actor, request, note)
        return acc.users()

    @api.post("/users/update")
    def update(b: Change, request: Request):
        actor = request.state.user["name"]
        has_until = "until" in b.model_fields_set
        if b.name == actor:
            if b.off is True:
                raise HTTPException(400, "不能停用自己的帳號")
            if has_until and b.until:
                raise HTTPException(400, "不能替自己設定到期日")
        run(acc.update, b.name, b.role, b.password, b.off, b.until if has_until else _UNSET)
        if b.role is not None:
            rec("role", b.name, actor, request, ROLES[b.role])
        if b.password is not None:
            rec("reset_pw", b.name, actor, request)
        if b.off is True:
            rec("disable", b.name, actor, request)
        elif b.off is False:
            rec("enable", b.name, actor, request)
        if has_until:
            rec("until", b.name, actor, request, f"到期日 {b.until}" if b.until else "清除到期日")
        return acc.users()

    @api.post("/users/remove")
    def remove(b: Name, request: Request):
        actor = request.state.user["name"]
        if b.name == actor:
            raise HTTPException(400, "不能刪除自己的帳號")
        run(acc.remove, b.name)
        rec("remove", b.name, actor, request)
        return acc.users()

    @api.get("/users/log")
    def user_log(target: str = Query("", max_length=80), only_fail: bool = False, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200)):
        if alog is None:
            return {"items": [], "total": 0, "has_more": False, "keep_days": LOG_DAYS, "keep_max": LOG_MAX}
        return alog.list(target, only_fail, limit, offset)

    app.include_router(api)
