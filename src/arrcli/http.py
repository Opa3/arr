"""A small JSON-over-HTTP client on the standard library (no dependencies on a bare host)."""

from __future__ import annotations

import http.client
import http.cookiejar
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Optional

LARGEST = 32 * 1024 * 1024
"""Bytes. More than any answer arr asks for."""
LONGEST = 120
"""Seconds until an answer has to be complete, however steadily it comes."""


class HttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _detail(error: urllib.error.HTTPError) -> str:
    """What the service says about its refusal, the beginning of it."""
    target = error.headers.get("Location") if 300 <= error.code < 400 else None
    if target:
        return f"leitet weiter nach {target[:200]}"
    try:
        return error.read(1200).decode("utf-8", "replace")[:300]
    except (OSError, http.client.HTTPException):
        return ""


class _SameServer(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only within the service. arr runs on the server itself and reaches what
    the service in its container does not, so it must not be sent somewhere else by one."""

    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Optional[urllib.request.Request]:
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            return None  # then the redirect itself is the answer, an error
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read(response: Any) -> bytes:
    """The answer, as far as it is one: not without end, neither in size nor in time."""
    until = time.monotonic() + LONGEST
    parts: List[bytes] = []
    size = 0
    while True:
        part = response.read1(1024 * 1024)
        if not part:
            if response.length:  # it announced more than it sent
                raise http.client.IncompleteRead(b"", response.length)
            return b"".join(parts)
        parts.append(part)
        size += len(part)
        if size > LARGEST:
            raise OSError(f"die Antwort ist größer als {LARGEST // 1024**2} MB")
        if time.monotonic() > until:
            raise OSError(f"die Antwort war nach {LONGEST} Sekunden nicht fertig")


class Http:
    def __init__(
        self,
        base_url: str,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 20,
        secrets: Iterable[str] = (),
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.secrets = [s for s in secrets if s]
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), _SameServer
        )

    def cookie(self, name: str) -> str:
        for cookie in self.jar:
            if cookie.name == name:
                return cookie.value or ""
        return ""

    def _mask(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "***")
        return text

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        form: Optional[Dict[str, str]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        """Returns the decoded JSON (or text, or None for an empty answer); raises HttpError."""
        data: Optional[bytes] = None
        merged = {"Accept": "application/json", **self.headers, **(headers or {})}
        if body is not None:
            data = json.dumps(body).encode()
            merged["Content-Type"] = "application/json"
        elif form is not None:
            data = urllib.parse.urlencode(form).encode()
            merged["Content-Type"] = "application/x-www-form-urlencoded"
        if data is None and method in ("POST", "PUT", "PATCH"):
            data = b""  # some servers insist on a Content-Length even without a body
        try:
            request = urllib.request.Request(
                self.base_url + path, data=data, headers=merged, method=method
            )
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = _read(response)
        except urllib.error.HTTPError as error:
            message = f"{method} {path}: HTTP {error.code} {_detail(error)}"
            raise HttpError(error.code, self._mask(message)) from None
        except (OSError, http.client.HTTPException, ValueError) as error:
            # Not only "nobody is there": also an answer that is none, or a key or an address with
            # characters that cannot be sent.
            reason = getattr(error, "reason", "") or error
            message = f"{method} {path}: nicht erreichbar ({reason})"
            raise HttpError(0, self._mask(message)) from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            return raw.decode("utf-8", "replace")

    def answers(self) -> bool:
        """Is somebody there who speaks HTTP, whatever they say? (A published port of Docker takes
        connections before the service in the container listens.)"""
        try:
            self.get("/")
        except HttpError as error:
            return error.status != 0
        return True

    def get(self, path: str, **kw: Any) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw: Any) -> Any:
        return self.request("POST", path, body=body, **kw)

    def put(self, path: str, body: Any = None, **kw: Any) -> Any:
        return self.request("PUT", path, body=body, **kw)

    def patch(self, path: str, body: Any = None, **kw: Any) -> Any:
        return self.request("PATCH", path, body=body, **kw)

    def post_form(self, path: str, form: Dict[str, str], **kw: Any) -> Any:
        return self.request("POST", path, form=form, **kw)
