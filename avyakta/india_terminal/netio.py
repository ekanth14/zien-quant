"""Broker market-data requests for the multi-provider adapters (Angel One, Dhan): an endpoint allowlist, the shared
quota, explicit error classes and secret redaction (multi-provider plan, sections 4 and 5).

* Allowlist: only authentication and market-data endpoints can be called. Order, position, fund, GTT or any other
  path is refused before a socket is opened. The data worker has no order-routing capability.
* Quota: every attempt is charged to provider:lane in quota.py before it is sent.
* Error classes: throttled (pause the lane), auth_required (log in again), not_entitled (no data subscription),
  bad_request / mapping (fix the request or the instrument map), server, network, refused. A throttle is never
  confused with an expired login or a permission failure.
* Redaction: tokens, keys, PINs and TOTP secrets never appear in messages, logs or the website. Headers are never
  echoed; known secret values, JWTs and credential-looking fields are masked from any provider text.
"""
from __future__ import annotations

import gzip
import json
import re
import socket
import time
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, Iterable, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from . import quota
from .providers.base import ProviderError

USER_AGENT = "Avyakta-market-data/1.0"
ANGEL_API = "https://apiconnect.angelone.in"
DHAN_API = "https://api.dhan.co/v2"

# (method, URL regex). Everything else is refused. Sources: Angel One smartapi-python SmartApi/smartConnect.py @
# 7f10dad8 (_routes) and Dhan DhanHQ-py src/dhanhq @ a7b384ab (dhan_http.py, _market_feed.py, _historical_data.py,
# auth.py, _security.py).
ALLOW: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "ANGEL": (
        ("POST", r"https://apiconnect\.angelone\.in/rest/auth/angelbroking/user/v1/loginByPassword"),
        ("POST", r"https://apiconnect\.angelone\.in/rest/auth/angelbroking/jwt/v1/generateTokens"),
        ("GET", r"https://apiconnect\.angelone\.in/rest/secure/angelbroking/user/v1/getProfile"),
        ("POST", r"https://apiconnect\.angelone\.in/rest/secure/angelbroking/market/v1/quote/?"),
        ("POST", r"https://apiconnect\.angelone\.in/rest/secure/angelbroking/historical/v1/getCandleData"),
        ("GET", r"https://margincalculator\.angelbroking\.com/OpenAPI_File/files/OpenAPIScripMaster\.json"),
        ("WSS", r"wss://smartapisocket\.angelone\.in/smart-stream"),
    ),
    "DHAN": (
        ("POST", r"https://api\.dhan\.co/v2/marketfeed/(ltp|ohlc|quote)"),
        ("POST", r"https://api\.dhan\.co/v2/charts/(historical|intraday)"),
        ("GET", r"https://api\.dhan\.co/v2/profile"),
        ("GET", r"https://api\.dhan\.co/v2/RenewToken"),
        ("GET", r"https://api\.dhan\.co/v2/instrument/(NSE_EQ|IDX_I)"),
        ("POST", r"https://auth\.dhan\.co/app/generateAccessToken\?[^#]*"),
        ("WSS", r"wss://api-feed\.dhan\.co\?version=2&[^#]*"),
    ),
    # Upstox with the read-only Analytics Token (GET only; no static IP needed for these): full market quote (500 keys),
    # historical and intraday candles V3, NSE market status.
    "UPSTOX": (
        ("GET", r"https://api\.upstox\.com/v2/market-quote/quotes\?instrument_key=[^#]*"),
        ("GET", r"https://api\.upstox\.com/v3/historical-candle/intraday/[^/?#]+/(minutes|hours|days)/\d+"),
        ("GET", r"https://api\.upstox\.com/v3/historical-candle/(?!intraday/)[^/?#]+/(minutes|hours|days|weeks|months)/\d+"
                r"/\d{4}-\d{2}-\d{2}(/\d{4}-\d{2}-\d{2})?"),
        ("GET", r"https://api\.upstox\.com/v2/market/status/NSE"),
    ),
}
ORDER_WORDS = ("order", "position", "holding", "fund", "margin", "gtt", "forever", "super", "edis", "tpin", "ip/",
               "killswitch", "trader", "convert", "basket", "trade", "pnl", "ledger")


class DataError(ProviderError):
    """A classified, secret-free market-data failure."""

    def __init__(self, provider: str, kind: str, message: str, status: Optional[int] = None, code: Optional[str] = None,
                 retry_after: Optional[float] = None):
        super().__init__(message)
        self.provider, self.kind, self.status, self.code, self.retry_after = provider, kind, status, code, retry_after


def allowed(provider: str, method: str, url: str) -> bool:
    """True only for an allowlisted (method, URL) whose path names nothing order- or account-like."""
    path = url.split("#", 1)[0]
    rest = re.sub(r"^[a-z]+://[^/?]+", "", path.split("?", 1)[0]).lower()
    if any(w in rest for w in ORDER_WORDS):
        return False
    return any(m == method.upper() and re.fullmatch(rx, path) for m, rx in ALLOW.get(provider, ()))


def check_allowed(provider: str, method: str, url: str) -> None:
    if not allowed(provider, method, url):
        raise DataError(provider, "refused", f"{provider}: {method} {redact_url(url)} is not an allowed market-data "
                                             "or login endpoint (the data worker never routes orders)")


# ------------------------------------------------------------------------------------------- redaction
_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")
_FIELD = re.compile(r"(?i)((?:access[-_]?token|jwt[-_]?token|refresh[-_]?token|feed[-_]?token|authorization|"
                    r"x-privatekey|x-api-key|api[-_]?key|app[-_]?secret|password|pin|totp|token|secret|client[-_]?id|"
                    r"dhanclientid|clientcode)[\"']?\s*[:=]\s*[\"']?(?:bearer\s+)?)([^\"'\s,&}]+)")


def redact(text: Any, secrets: Iterable[str] = ()) -> str:
    s = str(text)
    for sec in sorted({x for x in secrets if x and len(str(x)) >= 4}, key=len, reverse=True):
        s = s.replace(str(sec), "[redacted]")
    s = _JWT.sub("[jwt]", s)
    s = _FIELD.sub(lambda m: m.group(1) + "[redacted]", s)
    return s


def redact_url(url: str) -> str:
    base, _, query = url.partition("?")
    return base + ("?[query redacted]" if query else "")


# ------------------------------------------------------------------------------------------- classification
DHAN_KIND = {"DH-901": "auth_required", "807": "auth_required", "808": "auth_required", "809": "auth_required",
             "810": "auth_required", "DH-902": "not_entitled", "806": "not_entitled", "DH-911": "not_entitled",
             "DH-904": "throttled", "805": "throttled", "DH-905": "bad_request", "811": "bad_request",
             "812": "bad_request", "814": "bad_request", "804": "bad_request", "813": "mapping", "DH-907": "data",
             "DH-908": "server", "DH-909": "server", "800": "server", "DH-910": "server", "DH-903": "not_entitled"}
ANGEL_AUTH = ("AG8001", "AG8002", "AG8003", "AB8050", "AB8051", "AB1010", "AB1011")


def classify(provider: str, status: Optional[int], payload: Any, text: str = "") -> Tuple[str, Optional[str]]:
    """(kind, provider code) for a failed reply."""
    code = None
    if isinstance(payload, dict):
        code = payload.get("errorCode") or payload.get("errorcode") or payload.get("error_code") or payload.get("code")
        if isinstance(payload.get("remarks"), dict):
            code = code or payload["remarks"].get("error_code")
        errs = payload.get("errors")
        if not code and isinstance(errs, list) and errs and isinstance(errs[0], dict):   # Upstox: {"errors": [{...}]}
            code = errs[0].get("errorCode") or errs[0].get("error_code")
        code = str(code) if code not in (None, "") else None
    low = (text or "").lower() + " " + json.dumps(payload).lower() if payload is not None else (text or "").lower()
    if status == 429 or "exceeding access rate" in low or "too many requests" in low or "rate limit" in low:
        return "throttled", code
    if provider == "DHAN" and ("dh-902" in low or "data apis plan" in low or "data api plan" in low):
        # "This API requires a Data APIs Plan. Current plan: Free Plan": no subscription, not a login problem
        return "not_entitled", code or "DH-902"
    if provider == "UPSTOX" and code == "UDAPI10005":                 # Upstox: too many requests
        return "throttled", code
    if provider == "UPSTOX" and status == 403:                         # an endpoint this token may not use
        return "not_entitled", code
    if provider == "ANGEL" and code == "AB1021":
        # SmartAPI's "Too many requests", also reported on getCandleData far below the published 3/s, 180/min,
        # 5,000/h (forum, 2026): a pause for the lane and a lower ceiling for the day, never a hard failure
        return "throttled", code
    if provider == "DHAN" and code in DHAN_KIND:
        return DHAN_KIND[code], code
    if provider == "ANGEL":
        if code in ANGEL_AUTH or "tokenexception" in low or "invalid token" in low or "token expired" in low:
            return "auth_required", code
        if code == "AB1009" or "symbol not found" in low:
            return "mapping", code
        if "invalid totp" in low or "invalid pin" in low or "ab1000" in low or "ab1001" in low:
            return "auth_required", code
    if status in (401,):
        return "auth_required", code
    if status == 403:
        return "not_entitled" if provider == "DHAN" else "auth_required", code
    if status in (400, 404, 405, 409, 422):
        return "bad_request", code
    if status is not None and status >= 500:
        return "server", code
    return "data", code


def _retry_after(headers) -> Optional[float]:
    if headers is None:
        return None
    v = headers.get("Retry-After")
    if not v:
        return None
    try:
        return max(0.0, float(v))
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(v).timestamp() - time.time())
        except (TypeError, ValueError):
            return None


# ------------------------------------------------------------------------------------------- request
def never_sent(exc: BaseException) -> str:
    """Why a request certainly never reached the provider ("" when it may have: a timeout or a dropped connection
    can happen after the provider received it, so those keep their charge)."""
    import errno
    reason = getattr(exc, "reason", exc) if isinstance(exc, URLError) else exc
    if isinstance(reason, socket.gaierror):
        return "no DNS (offline?)"
    if isinstance(reason, ConnectionRefusedError):
        return "connection refused"
    if isinstance(reason, OSError) and getattr(reason, "errno", None) in (errno.ENETUNREACH, errno.EHOSTUNREACH,
                                                                         errno.ENETDOWN, errno.EADDRNOTAVAIL):
        return "no network"
    return ""


def request(provider: str, method: str, url: str, *, lane: str, priority: str = "general", endpoint: str = "",
            headers: Optional[Dict[str, str]] = None, body: Any = None, timeout: float = 12.0,
            secrets: Iterable[str] = (), raw: bool = False, limit: int = 50_000_000, runtime=None,
            opener: Callable = urlopen, charge: bool = True) -> Any:
    """One allowlisted, quota-charged request. Returns parsed JSON (or bytes when raw). Raises DataError."""
    check_allowed(provider, method, url)
    endpoint = endpoint or re.sub(r"^[a-z]+://[^/?]+", "", url.split("?", 1)[0])
    if charge:
        quota.acquire(provider, lane, priority=priority, endpoint=endpoint, runtime=runtime)
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Accept": "application/json", "User-Agent": USER_AGENT, **(headers or {})}
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    try:
        with opener(Request(url, data=data, headers=hdrs, method=method), timeout=timeout) as r:  # noqa: S310
            blob = r.read(limit + 1)
            if r.headers.get("Content-Encoding") == "gzip" or blob[:2] == b"\x1f\x8b":
                blob = gzip.decompress(blob)
    except HTTPError as exc:
        try:
            text = exc.read(65536).decode("utf-8", "replace")
        except Exception:
            text = ""
        try:
            payload = json.loads(text) if text else None
        except ValueError:
            payload = None
        kind, code = classify(provider, exc.code, payload, text)
        retry = _retry_after(exc.headers)
        msg = _message(payload)
        _note(provider, lane, kind, endpoint, f"HTTP {exc.code}" + (f" {code}" if code else "") +
              (f": {redact(msg, secrets)[:120]}" if msg else ""), retry, runtime)
        raise DataError(provider, kind, f"{provider} {kind.replace('_', ' ')} on {endpoint} (HTTP {exc.code}"
                        + (f", {code}" if code else "") + ")" + (f": {redact(msg, secrets)[:120]}" if msg else ""),
                        exc.code, code, retry) from None
    except (URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        unsent = never_sent(exc)
        if charge and unsent:
            quota.refund(provider, lane, endpoint, runtime=runtime)          # it never left the Mac: costs nothing
        why = type(exc).__name__ + (f": {unsent}" if unsent else "")
        quota.note_health(provider, False, endpoint, "network", why, runtime=runtime)
        raise DataError(provider, "network", f"{provider} unreachable on {endpoint} ({why})") from None
    if len(blob) > limit:
        raise DataError(provider, "data", f"{provider} reply on {endpoint} too large")
    if raw:
        quota.note_health(provider, True, endpoint, runtime=runtime)
        return blob
    try:
        payload = json.loads(blob)
    except ValueError:
        quota.note_health(provider, False, endpoint, "unreadable", "not JSON", runtime=runtime)
        raise DataError(provider, "data", f"{provider} sent an unreadable reply on {endpoint}") from None
    failed = isinstance(payload, dict) and (payload.get("status") is False
                                            or str(payload.get("status")).lower() in ("failure", "error")
                                            or bool(payload.get("errorCode")))
    if failed:
        kind, code = classify(provider, 200, payload)
        msg = _message(payload) or payload.get("remarks")
        _note(provider, lane, kind, endpoint, f"{code or ''} {redact(msg, secrets)[:120]}".strip(), None, runtime)
        raise DataError(provider, kind, f"{provider} {kind.replace('_', ' ')} on {endpoint}"
                        + (f" ({code})" if code else "") + (f": {redact(msg, secrets)[:120]}" if msg else ""), 200, code)
    quota.note_health(provider, True, endpoint, runtime=runtime)
    return payload


def _message(payload: Any) -> Optional[str]:
    """The provider's own error text: errorMessage / message, or Upstox's errors[0].message."""
    if not isinstance(payload, dict):
        return None
    msg = payload.get("errorMessage") or payload.get("message")
    errs = payload.get("errors")
    if not msg and isinstance(errs, list) and errs and isinstance(errs[0], dict):
        msg = errs[0].get("message")
    return msg


def _note(provider, lane, kind, endpoint, detail, retry, runtime) -> None:
    try:
        if kind == "throttled":
            quota.note_throttled(provider, lane, retry, f"{endpoint}: {detail}", runtime=runtime)
        quota.note_health(provider, False, endpoint, kind, detail, runtime=runtime)
    except Exception:
        pass


def jwt_expiry(token: str) -> Optional[float]:
    """The `exp` of a JWT (no signature check: only to know when to renew)."""
    import base64
    try:
        part = str(token).split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        return None
