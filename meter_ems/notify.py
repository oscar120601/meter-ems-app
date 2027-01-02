"""把告警送到 Email 和 LINE。"""
from __future__ import annotations

import http.client
import json
import os
import smtplib
import urllib.error
import urllib.request
import uuid
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from . import tls
from .templates import ConfigError

LINE_URL = "https://api.line.me/v2/bot/message/push"
TIMEOUT = 20


class SendError(Exception):
    pass


def _secret(d: dict, key: str, where: str) -> str:
    env = d.get(f"{key}_env")
    v = os.environ.get(str(env)) if env else d.get(key)
    if env and v is None:
        raise ConfigError(f"{where}：沒有設定環境變數 {env}")
    return "" if v is None else str(v)


def _to(d: dict, where: str) -> list[str]:
    v = d.get("to")
    v = [str(x).strip() for x in (v if isinstance(v, list) else [v]) if x]
    if not v:
        raise ConfigError(f"{where} 缺少收件對象 to")
    return v


def _check(d, allowed: set, where: str) -> dict:
    if not isinstance(d, dict):
        raise ConfigError(f"{where} 的格式不對")
    if bad := set(d) - allowed:
        raise ConfigError(f"{where} 沒有這個設定：{'、'.join(sorted(map(str, bad)))}")
    return d


class Email:
    id, name = "email", "Email"

    def __init__(self, d: dict):
        w = "alerts 的 email"
        _check(d, {"host", "port", "security", "username", "password", "password_env", "from", "to"}, w)
        if not d.get("host"):
            raise ConfigError(f"{w} 缺少 host（郵件伺服器）")
        self.host, self.port = str(d["host"]), int(d.get("port", 587))
        self.security = str(d.get("security") or {465: "ssl", 25: "none"}.get(self.port, "starttls"))
        if self.security not in ("ssl", "starttls", "none"):
            raise ConfigError(f"{w} 的 security 只能是 starttls、ssl、none")
        self.username, self.password = str(d.get("username") or ""), _secret(d, "password", w)
        self.sender, self.to = str(d.get("from") or self.username), _to(d, w)
        if "@" not in self.sender or any("@" not in x for x in self.to):
            raise ConfigError(f"{w} 的 from 和 to 要是完整的電子郵件地址")

    def send(self, subject: str, body: str, _key: str) -> None:
        self.deliver(subject, body, self.to)

    def deliver(self, subject: str, body: str, to: list[str], pdfs=()) -> None:
        """pdfs 是附件：[(檔名, 內容)]。"""
        m = EmailMessage()
        m["Subject"], m["From"], m["To"] = " ".join(subject.split()), self.sender, ", ".join(to)
        m["Date"], m["Message-ID"] = formatdate(), make_msgid(domain=self.sender.rsplit("@", 1)[1])
        m.set_content(body)
        for name, data in pdfs:
            m.add_attachment(data, maintype="application", subtype="pdf", filename=name)
        ctx = tls.context()
        try:
            with (smtplib.SMTP_SSL(self.host, self.port, timeout=TIMEOUT, context=ctx) if self.security == "ssl" else smtplib.SMTP(self.host, self.port, timeout=TIMEOUT)) as s:
                if self.security == "starttls":
                    s.starttls(context=ctx)
                if self.username:
                    s.login(self.username, self.password)
                refused = s.send_message(m)
        except smtplib.SMTPAuthenticationError:
            raise SendError("郵件伺服器不接受帳號密碼；Gmail 等信箱要用「應用程式密碼」") from None
        except smtplib.SMTPRecipientsRefused as e:
            raise SendError(f"郵件伺服器拒絕收件人：{'、'.join(e.recipients)}") from None
        except UnicodeError:                        # 原本的訊息會帶出密碼裡的字
            raise SendError("寄不出去：帳號、密碼或收件地址裡有郵件伺服器不收的字（例如中文）") from None
        except (OSError, smtplib.SMTPException, ValueError) as e:
            raise SendError(f"寄不出去：{e}") from None
        if refused:                                 # 其他人已收到，重寄會重複，只留下說明
            raise PartlySent(f"郵件伺服器拒絕部分收件人：{'、'.join(refused)}")


class PartlySent(SendError):
    """部分收件人已收到，不要整封重寄。"""


class Line:
    id, name = "line", "LINE"

    def __init__(self, d: dict):
        w = "alerts 的 line"
        _check(d, {"token", "token_env", "to"}, w)
        self.token, self.to, self.url = _secret(d, "token", w), _to(d, w), LINE_URL
        if not self.token:
            raise ConfigError(f"{w} 缺少 token（Messaging API 的 channel access token）")
        if bad := [x for x in self.to if x[:1] not in "UCR" or len(x) != 33]:
            raise ConfigError(f"{w} 的 to 要填 LINE 的使用者 ID 或群組 ID（U 或 C 開頭共 33 個字），不是「{bad[0]}」這種名稱")

    def send(self, subject: str, body: str, key: str) -> None:
        errors = []
        for to in self.to:
            data = json.dumps({"to": to, "messages": [{"type": "text", "text": f"{subject}\n\n{body}"[:4900]}]}, ensure_ascii=False).encode()
            # 同一則重送時帶同一個代號，LINE 不會重複送出
            req = urllib.request.Request(self.url, data, {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}", "X-Line-Retry-Key": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{key}/{to}"))})
            try:
                urllib.request.urlopen(req, timeout=TIMEOUT).close()
            except urllib.error.HTTPError as e:
                e.close()
                if e.code != 409:                   # 409：這一則之前已經送成功
                    errors.append({400: "收件 ID 不對，或對方沒有加這個官方帳號好友", 401: "token 不對或已失效", 403: "這個帳號沒有發送權限", 429: "這個月的免費則數用完了，或送得太快"}.get(e.code, f"LINE 回應 HTTP {e.code}"))
            except OSError as e:
                errors.append(f"連不到 LINE：{getattr(e, 'reason', e)}")
            except (ValueError, http.client.HTTPException) as e:        # 原本的訊息會把整段 token 帶出來
                errors.append("token 裡有不能用的字（例如換行、空白或中文），請重新複製" if isinstance(e, ValueError) else "LINE 的回應看不懂")
        if errors:
            raise SendError("；".join(dict.fromkeys(errors)))


def channels(d: dict) -> list:
    return [cls(d[k]) for k, cls in (("email", Email), ("line", Line)) if d.get(k)]


class Heartbeat:
    """定時向外部監看服務報平安。主機停電或斷網時，由對方發現沒收到而通知。"""

    def __init__(self, d):
        w = "alerts 的 heartbeat"
        _check(d, {"url", "url_env", "every_min"}, w)
        self.url, self.every = _secret(d, "url", w), float(d.get("every_min", 5)) * 60
        if not self.url.startswith(("http://", "https://")):
            raise ConfigError(f"{w} 的 url 要從 http:// 或 https:// 開始寫")
        if self.every < 60:
            raise ConfigError(f"{w} 的 every_min 至少 1 分鐘")
        self.next, self.last_ok, self.error = 0.0, None, ""

    def step(self, now: float) -> None:
        if now < self.next and self.next - now <= self.every:
            return
        self.next = now + self.every
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url, headers={"User-Agent": "meter-ems"}), timeout=TIMEOUT) as r:
                r.read(1000)
            self.last_ok, self.error = now, ""
        except urllib.error.HTTPError as e:             # 網址等於密碼，錯誤訊息不能帶出來
            self.error, self.next = f"監看服務回應 {e.code}", now + 60
        except (http.client.InvalidURL, ValueError):
            self.error, self.next = "網址的格式不對，請重新設定", now + 60
        except (OSError, http.client.HTTPException):
            self.error, self.next = "連不到監看服務", now + 60

    def status(self) -> dict:
        return {"last_ok": self.last_ok, "error": self.error, "every_min": self.every / 60}
