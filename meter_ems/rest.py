"""REST API 收集：定時用 GET 讀 JSON。只送 GET，不會改到對方的資料。"""
from __future__ import annotations

import base64
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__
from .config import Line, secret
from .errors import CommError
from .files import strip_login
from .payload import number, pick
from .sources import SourceWorker
from .templates import ConfigError
from .tls import context

TOTAL = 4                            # 整個回應最多等 timeout_s 的幾倍；對方一點一點送時才不會卡住整條線
MAX_BODY = 10 * 1024 * 1024
HINT = {401: "帳號、密碼或權杖不對", 403: "這個帳號沒有權限", 404: "沒有這個網址", 429: "對方限制讀取次數，請把 interval_s 調長"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """轉址時不跟過去，否則帳號或權杖可能被送到別的主機。"""

    def redirect_request(self, *_a, **_k):
        return None


class RestClient:
    def __init__(self, line: Line):
        o = line.options
        self.base, self.timeout = line.host.rstrip("/"), line.timeout_s
        extra = o.get("headers") or {}
        if not isinstance(extra, dict):
            raise ConfigError(f"線路「{line.id}」：headers 要寫成「名稱: 內容」")
        self.headers = {"Accept": "application/json", "User-Agent": f"meter-ems/{__version__}", **{str(k): str(v) for k, v in extra.items()}}
        token = secret(line, "token")
        if token:
            self.headers["Authorization"] = f"Bearer {token}"
        elif o.get("username"):
            self.headers["Authorization"] = "Basic " + base64.b64encode(f"{o['username']}:{secret(line) or ''}".encode()).decode()
        ctx = context()
        if o.get("verify_tls") is False:
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        # 預設直接連線：設備多半在內網，公司電腦設定的代理伺服器連不到
        proxy = urllib.request.ProxyHandler(None if o.get("use_proxy") else {})
        self.opener = urllib.request.build_opener(proxy, urllib.request.HTTPSHandler(context=ctx), _NoRedirect)

    def load(self, url: str):
        try:
            path = urllib.parse.quote(url.lstrip("/"), safe="/?&=%:,;@+$!*'()~")        # 中文和空格要轉碼
            req = urllib.request.Request(f"{self.base}/{path}", headers=self.headers)
            with self.opener.open(req, timeout=self.timeout) as r:
                body, end = bytearray(), time.monotonic() + TOTAL * self.timeout
                while len(body) <= MAX_BODY and (part := r.read1(65536)):
                    body += part
                    if time.monotonic() > end:
                        raise TimeoutError
        except urllib.error.HTTPError as e:
            e.close()
            if 300 <= e.code < 400:
                raise CommError(f"對方要求轉到 {strip_login(e.headers.get('Location', '別的網址'))}，請直接改設定檔的位址", "exception", e.code) from None
            # 401、429 和整個伺服器有關：整條線路一起放慢，避免帳號被鎖或被封鎖
            raise CommError(f"HTTP {e.code}：{HINT.get(e.code, '伺服器回應錯誤')}", "connect" if e.code in (401, 429) else "exception", e.code) from None
        except (TimeoutError, OSError, ValueError, urllib.error.URLError) as e:
            why = getattr(e, "reason", e)
            if isinstance(why, TimeoutError):
                raise CommError("伺服器沒有回應", "timeout") from None
            if isinstance(why, ssl.SSLCertVerificationError):
                raise CommError("HTTPS 憑證驗證失敗；設備用自簽憑證時可以設 verify_tls: false", "connect") from None
            raise CommError(f"連不到 {strip_login(self.base)}（{strip_login(str(why))}）", "connect") from None
        except Exception as e:                      # http.client 的格式錯誤，例如中途斷線
            raise CommError(f"回應格式不符（{type(e).__name__}）", "protocol") from None
        if len(body) > MAX_BODY:
            raise CommError("回應超過 10 MB，請改用範圍較小的網址", "protocol")
        try:
            return json.loads(body)
        except ValueError:
            raise CommError("回應不是 JSON", "protocol") from None

    def close(self) -> None:
        pass


class RestWorker(SourceWorker):
    @staticmethod
    def make_client(line: Line):
        return RestClient(line)

    @property
    def address(self) -> str:
        return strip_login(self.line.host)

    def extract(self, _device, r, data):
        return (r.url, r.path), number(pick(data, r.path) if r.path else data)
