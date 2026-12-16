"""Stand-ins for AudioARR, Filmarr and a few services, speaking the real HTTP API on a local
port. They follow what the two apps' documentation says (docs/anmeldung.md, verbindungen.md,
einstellungen.md), not what the apps' code happens to do today."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, ClassVar, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

Reply = Tuple[int, Any, Dict[str, str]]


class FakeServer:
    """A threaded HTTP server that hands every request to ``self.handle``."""

    def __init__(self) -> None:
        self.requests: List[Tuple[str, str, Any]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _do(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                ctype = self.headers.get("Content-Type", "")
                if "json" in ctype and raw:
                    body: Any = json.loads(raw)
                elif "urlencoded" in ctype:
                    body = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
                else:
                    body = None
                owner.requests.append((self.command, self.path, body))
                status, payload, extra = owner.handle(self.command, self.path, self.headers, body)
                data = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for key, value in extra.items():
                    for part in value.split("\n"):
                        self.send_header(key, part)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _do

            def log_message(self, *args: Any) -> None:  # silence
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> FakeServer:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:  # pragma: no cover
        raise NotImplementedError


class FakeApp(FakeServer):
    """AudioARR or Filmarr: first-start setup, API key, settings, connections."""

    SECRETS: ClassVar[set] = {"api_key", "password", "token"}

    def __init__(self, name: str, setup_code: str = "SETUP-1234") -> None:
        super().__init__()
        self.name = name
        self.setup_code = setup_code
        self.admin: Optional[Tuple[str, str]] = None
        self.api_key = ""
        self.keys_made = 0
        self.settings: Dict[str, Dict[str, Any]] = {}
        self.connections: List[Dict[str, Any]] = []
        self.libraries: List[Dict[str, Any]] = []
        self.test_ok = True

    def _new_key(self) -> str:
        self.keys_made += 1
        self.api_key = f"{self.name}-key-{self.keys_made}"
        return self.api_key

    def _session_headers(self) -> Dict[str, str]:
        return {
            "Set-Cookie": f"{self.name}_session=s1; Path=/\n{self.name}_csrf=csrf1; Path=/",
        }

    def _public(self, section: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for key, value in self.settings.get(section, {}).items():
            if key in self.SECRETS:
                out[f"{key}_set"] = bool(value)
            else:
                out[key] = value
        return out

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        route = urlparse(path).path
        if route == "/healthz":
            return 200, {"status": "ok"}, {}
        if route == "/api/v1/auth/status":
            return 200, {"setup_required": self.admin is None}, {}
        if route == "/api/v1/auth/setup":
            if self.admin is not None:
                return 409, {"detail": {"code": "setup_done"}}, {}
            if body.get("setup_code") != self.setup_code:
                return 401, {"detail": {"code": "invalid_setup_code"}}, {}
            self.admin = (body["username"], body["password"])
            return 200, {"setup_required": False}, self._session_headers()
        if route == "/api/v1/auth/login":
            if self.admin == (body.get("username"), body.get("password")):
                return 200, {}, self._session_headers()
            return 401, {"detail": {"code": "invalid_credentials"}}, {}
        if route == "/api/v1/auth/api-key" and method == "POST":
            cookie = headers.get("Cookie", "")
            if f"{self.name}_session=s1" not in cookie:
                return 401, {"detail": "login"}, {}
            if headers.get("X-CSRF-Token") != "csrf1":
                return 403, {"detail": "csrf"}, {}
            return 201, {"api_key": self._new_key()}, {}

        # Everything below needs the API key.
        if not self.api_key or headers.get("X-Api-Key") != self.api_key:
            return 401, {"detail": "unauthorized"}, {}
        if route == "/api/v1/auth/me":
            return 200, {"name": "api"}, {}
        return self._api(method, route, body)

    def _api(self, method: str, route: str, body: Any) -> Reply:
        parts = route.strip("/").split("/")  # api v1 <area> ...
        area = parts[2] if len(parts) > 2 else ""
        rest = parts[3:]
        if area == "settings" and rest:
            section = rest[0]
            if len(rest) == 2 and rest[1] == "test":
                return 200, {"ok": self.test_ok, "message": "" if self.test_ok else "nope"}, {}
            if len(rest) == 2 and rest[1] == "libraries":
                return 200, {"ok": True, "libraries": self.libraries}, {}
            if method == "PATCH":
                self.settings.setdefault(section, {}).update(body)
            return 200, self._public(section), {}
        if area == "companions" and rest[-1:] == ["test"]:
            return 200, {"ok": self.test_ok, "message": ""}, {}
        if area == "connections":
            return self._connections(method, rest, body)
        return 404, {"detail": "not found"}, {}

    def _connections(self, method: str, rest: List[str], body: Any) -> Reply:
        if not rest and method == "GET":
            return 200, [self._row(c) for c in self.connections], {}
        if not rest and method == "POST":
            if any(c["kind"] == body["kind"] for c in self.connections):
                return 409, {"detail": "exists"}, {}
            row = {"id": len(self.connections) + 1, **body}
            self.connections.append(row)
            return 201, self._row(row), {}
        row = next(c for c in self.connections if str(c["id"]) == rest[0])
        if len(rest) == 2 and rest[1] == "test":
            return 200, {"ok": self.test_ok, "version": "1.2.3", "message": ""}, {}
        if method == "PATCH":
            row.update(body)
        return 200, self._row(row), {}

    def _row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: v for k, v in row.items() if k not in self.SECRETS}
        out["api_key_set"] = bool(row.get("api_key"))
        return out


class RouteServer(FakeServer):
    """A server for services with a handful of fixed answers: ``routes[(method, path)]``."""

    def __init__(self, routes: Dict[Tuple[str, str], Callable[[Any], Reply]]) -> None:
        super().__init__()
        self.routes = routes

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        handler = self.routes.get((method, urlparse(path).path))
        if handler is None:
            return 404, {"detail": "not found"}, {}
        return handler(body)
