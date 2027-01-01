"""登入與權限。沒有建立任何帳號時不用登入；建立第一個帳號後，所有畫面和資料都要登入才看得到。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .files import write_text

USER_FILE = "users.json"
COOKIE = "ems_session"
ROLES = {"admin": "管理者", "engineer": "工程人員", "viewer": "檢視者"}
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


class Accounts:
    def __init__(self, folder: str | Path):
        self.path = Path(folder) / USER_FILE
        self.lock = threading.RLock()
        self._stamp, self._data = None, None
        self._hashing = threading.Semaphore(2)       # 雜湊很吃 CPU，同時最多兩個，不影響收集
        self._dummy = secrets.token_bytes(16)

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
                    if len(d["secret"]) < 32 or not d["users"] or any(u["role"] not in ROLES or not u["salt"] or not u["hash"] for u in d["users"].values()):
                        raise ValueError
                except (ValueError, KeyError, TypeError, AttributeError):
                    raise ValueError(f"{self.path} 的內容壞了，請從備份還原這個檔案") from None
                self._stamp, self._data = stamp, d
            return self._data

    def _save(self, d: dict) -> None:
        write_text(self.path, json.dumps(d, ensure_ascii=False, indent=1), private=True)
        self._stamp = None

    def _change(self, fn) -> None:
        with self.lock:
            d = json.loads(json.dumps(self.load()))
            fn(d)
            if not any(u["role"] == "admin" for u in d["users"].values()):
                raise ValueError("至少要留一個管理者")
            d["secret"] = d["secret"] or secrets.token_hex(32)
            self._save(d)

    # ---------- 帳號 ----------
    @property
    def enabled(self) -> bool:
        return bool(self.load()["users"])

    def users(self) -> list[dict]:
        return [{"name": n, "role": u["role"], "role_name": ROLES[u["role"]], "created": u.get("created", "")} for n, u in self.load()["users"].items()]

    @staticmethod
    def _password(password: str) -> dict:
        if not MIN_PASSWORD <= len(password) <= 200:
            raise ValueError(f"密碼至少要 {MIN_PASSWORD} 個字")
        salt = secrets.token_bytes(16)
        return {"salt": salt.hex(), "hash": _hash(password, salt)}

    def add(self, name: str, password: str, role: str, first: bool = False) -> None:
        if not NAME.fullmatch(name):
            raise ValueError("帳號只能用文字、數字和 . _ - @，最多 40 個字")
        if role not in ROLES:
            raise ValueError("沒有這種權限")
        pw = self._password(password)

        def fn(d):
            if first and d["users"]:
                raise ValueError("已經有帳號了，請重新整理後登入")
            if name in d["users"]:
                raise ValueError(f"已經有「{name}」這個帳號")
            if not d["users"] and role != "admin":
                raise ValueError("第一個帳號要是管理者")
            d["users"][name] = {"role": role, **pw, "created": time.strftime("%Y-%m-%d %H:%M")}
        self._change(fn)

    def update(self, name: str, role: str | None = None, password: str | None = None) -> None:
        if role is not None and role not in ROLES:
            raise ValueError("沒有這種權限")
        pw = self._password(password) if password is not None else {}

        def fn(d):
            if name not in d["users"]:
                raise ValueError(f"沒有「{name}」這個帳號")
            d["users"][name].update(pw, **({"role": role} if role else {}))
        self._change(fn)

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

    # ---------- 登入憑證：簽章內含密碼雜湊，改密碼或刪帳號後舊的立刻失效 ----------
    def _sign(self, d: dict, name: str, exp: str) -> str:
        """exp 是「到期時間.亂數」；沒有亂數的是舊版發的，到期前仍然有效。"""
        return hmac.new(bytes.fromhex(d["secret"]), f"{name}\n{exp}\n{d['users'][name]['hash']}".encode(), hashlib.sha256).hexdigest()

    def token(self, name: str, seconds: int) -> str:
        exp = f"{int(time.time()) + seconds}.{secrets.token_hex(8)}"         # 同一秒登入的兩台裝置也要是不同的憑證，登出才不會互相影響
        return f"{base64.urlsafe_b64encode(name.encode()).decode().rstrip('=')}.{exp}.{self._sign(self.load(), name, exp)}"

    def user(self, token: str) -> dict | None:
        d = self.load()
        try:
            n, rest = token.split(".", 1)
            exp, sig = rest.rsplit(".", 1)
            name, end = base64.urlsafe_b64decode(n + "=" * (-len(n) % 4)).decode(), int(exp.split(".")[0])
        except ValueError:
            return None
        if name not in d["users"] or end < time.time() or not hmac.compare_digest(sig.encode(), self._sign(d, name, exp).encode()):
            return None
        if sig in d.get("out", {}):                  # 已經登出的
            return None
        return {"name": name, "role": d["users"][name]["role"]}

    def sign_out(self, token: str) -> None:
        """登出後這份憑證就不能再用，就算之前被人複製走。其他裝置的登入不受影響。"""
        if self.user(token) is None:
            return
        exp, sig = token.split(".")[1], token.rsplit(".", 1)[1]

        def fn(d):
            now = time.time()
            d["out"] = {s: e for s, e in d.get("out", {}).items() if e > now} | {sig: int(exp)}
        self._change(fn)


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


class Change(BaseModel):
    name: str
    role: str | None = None
    password: str | None = None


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
    if path.startswith("/api/wizard/") or path == "/api/rename":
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


def install(app: FastAPI, acc: Accounts, title: str = "能源管理系統") -> None:
    tries = Tries()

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

    def check(request: Request, name: str, password: str):
        ip = request.client.host if request.client else ""
        if tries.blocked(ip, name):
            raise HTTPException(429, "輸錯太多次，請過 5 分鐘再試")
        if not acc.verify(name, password):
            tries.fail(ip, name)
            raise HTTPException(400, "帳號或密碼不對")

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
        check(request, b.name.strip(), b.password)
        sign_in(request, response, b.name.strip(), b.remember)
        return {"ok": True}

    @api.post("/logout")
    def logout(request: Request, response: Response):
        try:
            acc.sign_out(request.cookies.get(COOKIE, ""))
        except (ValueError, OSError):
            pass                                    # 帳號檔讀寫不了，至少把瀏覽器的登入清掉
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @api.post("/setup")
    def setup(b: Login, request: Request, response: Response):
        if not on_this_computer(request):
            raise HTTPException(403, "第一個帳號只能在執行這套系統的那台電腦上建立")
        run(acc.add, b.name.strip(), b.password, "admin", first=True)
        sign_in(request, response, b.name.strip(), b.remember)
        return {"ok": True}

    @api.post("/password")
    def password(b: MyPassword, request: Request, response: Response):
        name = request.state.user["name"]
        check(request, name, b.old)
        run(acc.update, name, password=b.new)
        sign_in(request, response, name, False)
        return {"ok": True}

    @api.get("/users")
    def users():
        return acc.users()

    @api.post("/users")
    def add(b: NewUser):
        run(acc.add, b.name.strip(), b.password, b.role)
        return acc.users()

    @api.post("/users/update")
    def update(b: Change):
        run(acc.update, b.name, b.role, b.password)
        return acc.users()

    @api.post("/users/remove")
    def remove(b: Name, request: Request):
        if b.name == request.state.user["name"]:
            raise HTTPException(400, "不能刪除自己的帳號")
        run(acc.remove, b.name)
        return acc.users()

    app.include_router(api)
