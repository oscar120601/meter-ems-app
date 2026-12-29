"""對外 HTTPS 連線共用的憑證設定。"""
from __future__ import annotations

import ssl
from pathlib import Path

MAC_CA = Path("/etc/ssl/cert.pem")


def context(strict: bool = True) -> ssl.SSLContext:
    """免安裝版在 Mac 上可能找不到 Python 自己的憑證清單，改用系統的。

    strict=False：仍然檢查簽發單位、網址和效期，只是不要求憑證欄位完全符合 RFC 5280
    （Python 3.13 起預設要求，有些政府網站的憑證少了其中的欄位）。
    """
    ctx = ssl.create_default_context()
    if not ctx.cert_store_stats()["x509_ca"] and not ctx.get_ca_certs() and MAC_CA.is_file():
        ctx.load_verify_locations(MAC_CA)
    if not strict:
        ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return ctx
