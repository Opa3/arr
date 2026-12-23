"""Stand-ins for AudioARR, Filmarr and a few services, speaking the real HTTP API on a local
port. They follow what the two apps' documentation says (docs/anmeldung.md, verbindungen.md,
einstellungen.md), not what the apps' code happens to do today."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, ClassVar, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlparse

from arrcli.config import Home

Reply = Tuple[int, Any, Dict[str, str]]

# --- docker compose ------------------------------------------------------------------------------

_NAMED = ("create", "exec", "kill", "logs", "pull", "restart", "rm", "run", "start", "stop", "up")
_WITH_VALUE = ("--tail", "--format", "--status", "--timeout", "-t")


def compose_services(home: Home) -> List[str]:
    """The services in ``compose.yaml`` and ``compose.custom.yaml``."""
    names = home.custom_services()
    inside = False
    for line in home.compose_file.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith((" ", "#")):
            inside = line.split("#", 1)[0].strip() == "services:"
        elif inside and re.fullmatch(r"  [\w.-]+:", line):
            names.append(line.strip()[:-1])
    return names


def unknown_services(home: Home, args: Sequence[str]) -> List[str]:
    """The names in a ``docker compose`` call that no compose file has: docker compose refuses
    them before it even talks to the daemon ("no such service")."""
    if not args or args[0] not in _NAMED or not home.compose_file.exists():
        return []
    names: List[str] = []
    skip = False
    for arg in args[1:]:
        if skip:
            skip = False
        elif arg in _WITH_VALUE:
            skip = True
        elif not arg.startswith("-"):
            names.append(arg)
            if args[0] in ("exec", "run"):  # the rest is the command in the container
                break
    known = compose_services(home)
    return [name for name in names if name not in known]


# --- the apps and services, over HTTP -----------------------------------------------------------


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


# --- Radarr, Sonarr, Prowlarr, Bazarr, Seerr ---------------------------------------------------


def _fields(*pairs: Tuple[str, Any]) -> List[Dict[str, Any]]:
    return [{"name": name, "value": value} for name, value in pairs]


def servarr_schemas(kind: str) -> Dict[str, List[Dict[str, Any]]]:
    """The ``/schema`` answers of Radarr or Sonarr (``kind``) and of Prowlarr (``prowlarr``)."""
    if kind == "prowlarr":
        return {
            "applications": [
                {
                    "implementation": "Radarr",
                    "fields": _fields(
                        ("prowlarrUrl", ""), ("baseUrl", ""), ("apiKey", ""),
                        ("syncCategories", [2000, 2010]),
                    ),
                },
                {
                    "implementation": "Sonarr",
                    "fields": _fields(
                        ("prowlarrUrl", ""), ("baseUrl", ""), ("apiKey", ""),
                        ("syncCategories", [5000]),
                    ),
                },
            ],
            "indexerproxy": [
                {
                    "implementation": "FlareSolverr",
                    "fields": _fields(("host", "http://localhost:8191/"), ("requestTimeout", 60)),
                },
            ],
        }  # fmt: skip
    category = "movieCategory" if kind == "radarr" else "tvCategory"
    return {
        "downloadclient": [
            {
                "implementation": "QBittorrent",
                "fields": _fields(
                    ("host", "localhost"), ("port", 8080), ("useSsl", False), ("urlBase", ""),
                    ("username", ""), ("password", ""), (category, kind),
                ),
            },
            {
                "implementation": "Sabnzbd",
                "fields": _fields(
                    ("host", "localhost"), ("port", 8080), ("useSsl", False), ("urlBase", ""),
                    ("apiKey", ""), (category, kind),
                ),
            },
        ]
    }  # fmt: skip


class FakeServarr(FakeServer):
    """Radarr, Sonarr or Prowlarr: the lists behind ``/api/v3`` (``/api/v1``), their schema, the
    connection test that makes a ``POST`` fail when ``reachable`` is off, and ``config/host``: a
    fresh one lets everybody in (``authenticationMethod`` is ``none``)."""

    def __init__(self, kind: str, api_key: str) -> None:
        super().__init__()
        self.kind, self.api_key = kind, api_key
        self.sabnzbd: Optional[FakeSabnzbd] = None
        """The SABnzbd that a download client is tested against (its category must exist)."""
        self.version = "v1" if kind == "prowlarr" else "v3"
        self.schemas = servarr_schemas(kind)
        self.items: Dict[str, List[Dict[str, Any]]] = {
            "downloadclient": [], "rootfolder": [], "applications": [], "indexerproxy": [],
            "tag": [],
        }  # fmt: skip
        self.reachable = True
        self.host: Dict[str, Any] = {
            "id": 1, "port": 7878, "authenticationMethod": "none",
            "authenticationRequired": "enabled", "username": "", "password": "",
            "passwordConfirmation": "",
        }  # fmt: skip
        self.passwords: List[str] = []
        """Those that were set, in this order (the service only shows a hash)."""

    def _host(self, method: str, rest: List[str], body: Any) -> Reply:
        """The settings of the server itself. With a login it wants a user and a password."""
        if method == "GET" and not rest:
            return 200, self.host, {}
        if method != "PUT" or rest != [str(self.host["id"])]:
            return 405, None, {}
        if body["authenticationMethod"] in ("basic", "forms"):
            for name in ("username", "password"):
                if not body.get(name):
                    return 400, [{"errorMessage": f"'{name}' must not be empty."}], {}
            if body["password"] != self.host["password"]:
                if body["passwordConfirmation"] != body["password"]:
                    return 400, [{"errorMessage": "Must match Password"}], {}
                self.passwords.append(body["password"])
        self.host = {**body, "password": "a-hash" if body["password"] else ""}
        self.host["passwordConfirmation"] = ""
        return 202, self.host, {}

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        if headers.get("X-Api-Key") != self.api_key:
            return 401, {"error": "Unauthorized"}, {}
        parts = urlparse(path).path.strip("/").split("/")  # api <version> <resource> [schema]
        if len(parts) < 3 or parts[:2] != ["api", self.version]:
            return 404, {"detail": "not found"}, {}
        if parts[2:4] == ["config", "host"]:
            return self._host(method, parts[4:], body)
        resource = parts[2]
        if resource not in self.items:
            return 404, {"detail": "not found"}, {}
        if len(parts) == 4 and parts[3] == "schema":
            return 200, self.schemas.get(resource, []), {}
        if method == "GET":
            return 200, self.items[resource], {}
        if resource != "tag" and resource != "rootfolder" and not self.reachable:
            return (
                400,
                [{"propertyName": "Host", "errorMessage": "Unable to connect to the service",
                  "severity": "error"}],
                {},
            )  # fmt: skip
        if resource == "downloadclient" and body.get("implementation") == "Sabnzbd":
            values = {f["name"]: f.get("value") for f in body["fields"]}
            category = values.get("movieCategory") or values.get("tvCategory")
            if self.sabnzbd is not None and category not in self.sabnzbd.categories:
                return (
                    400,
                    [{"propertyName": "Category", "errorMessage": "Category does not exist",
                      "severity": "error"}],
                    {},
                )  # fmt: skip
        row = {"id": len(self.items[resource]) + 1, **body}
        self.items[resource].append(row)
        return 201, row, {}


class FakeSabnzbd(FakeServer):
    """SABnzbd's API, as far as arr uses it: ``mode=get_config`` and ``set_config`` for the
    ``misc`` section and the categories. A refused value is no error: the answer shows the value
    that is still in force. A password is only shown as stars."""

    def __init__(self, api_key: str) -> None:
        super().__init__()
        self.api_key = api_key
        self.misc: Dict[str, Any] = {
            "download_dir": "Downloads/incomplete",
            "complete_dir": "Downloads/complete",
            "host_whitelist": ["f00dcafe1234"],
            "username": "",
            "password": "",
        }
        self.categories: Dict[str, Dict[str, Any]] = {
            name: {"name": name, "dir": "", "pp": "", "script": "Default", "priority": -100}
            for name in ("*", "movies", "tv", "audio", "software")
        }
        self.queue_busy = False
        """With downloads in the queue the temporary folder cannot change."""

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        query = {k: v[0] for k, v in parse_qs(urlparse(path).query).items()}
        if urlparse(path).path != "/api" or query.get("output") != "json":
            return 404, {"detail": "not found"}, {}
        if query.get("apikey") != self.api_key:
            return 200, {"status": False, "error": "API Key Incorrect"}, {}
        section, keyword = query.get("section", ""), query.get("keyword", "")
        if query["mode"] == "set_config":
            if section == "categories":
                name = keyword.lower()
                self.categories.setdefault(name, {"name": name})["dir"] = query.get("dir", "")
            elif keyword == "download_dir" and self.queue_busy:
                pass
            elif keyword == "host_whitelist":
                self.misc[keyword] = query["value"].split(",")
            else:
                self.misc[keyword] = query["value"]
        if section == "categories":
            found = [self.categories[k] for k in self.categories if not keyword or k == keyword]
            return 200, {"config": {"categories": found}}, {}
        value = self.misc.get(keyword)
        if keyword == "password" and value:
            value = "*" * 10
        return 200, {"config": {"misc": {keyword: value}}}, {}


class FakeQbittorrent(FakeServer):
    """qBittorrent's login and preferences. From 5.2 on it answers a login with 204 (or 401);
    before that with 200 and "Ok." (or "Fails.")."""

    def __init__(self, temporary: str = "Tmp-Pass-123", old: bool = False) -> None:
        super().__init__()
        self.temporary, self.old = temporary, old
        self.preferences: Dict[str, Any] = {}

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        route = urlparse(path).path
        if route == "/api/v2/auth/login":
            if (body.get("username"), body.get("password")) == ("admin", self.temporary):
                cookie = {"Set-Cookie": "QBT_SID_8081=abc; Path=/"}
                return (200, "Ok.", cookie) if self.old else (204, None, cookie)
            return (200, "Fails.", {}) if self.old else (401, None, {})
        if "QBT_SID_8081=abc" not in headers.get("Cookie", ""):
            return 403, None, {}
        if route == "/api/v2/app/setPreferences":
            self.preferences.update(json.loads(body["json"]))
            return (200, None, {}) if self.old else (204, None, {})
        return 404, None, {}


class FakeBazarr(FakeServer):
    """Bazarr's settings: ``GET`` gives JSON, ``POST`` takes ``settings-<section>-<key>`` form
    fields (as its web page sends them)."""

    def __init__(self, api_key: str) -> None:
        super().__init__()
        self.api_key = api_key
        self.settings: Dict[str, Dict[str, Any]] = {
            "auth": {"type": None, "username": "", "password": "", "apikey": api_key},
            "general": {"use_radarr": False, "use_sonarr": False},
            "radarr": {"ip": "127.0.0.1", "port": 7878, "apikey": ""},
            "sonarr": {"ip": "127.0.0.1", "port": 8989, "apikey": ""},
        }

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        if headers.get("X-API-KEY") != self.api_key:
            return 401, "Unauthorized", {}
        if urlparse(path).path != "/api/system/settings":
            return 404, {"detail": "not found"}, {}
        if method == "GET":
            return 200, self.settings, {}
        for key, value in (body or {}).items():
            _, section, name = key.split("-", 2)
            self.settings.setdefault(section, {})[name] = {"true": True, "false": False}.get(
                value, value
            )
        return 204, None, {}


class FakeSeerr(FakeServer):
    """Seerr: the radarr and sonarr server lists, and the test that lists profiles and folders.
    Until a person has set it up (``initialized``) it refuses its own API key."""

    def __init__(self, api_key: str) -> None:
        super().__init__()
        self.api_key = api_key
        self.initialized = True
        self.servers: Dict[str, List[Dict[str, Any]]] = {"radarr": [], "sonarr": []}
        self.profiles = [{"id": 4, "name": "HD - 1080p"}, {"id": 5, "name": "Ultra-HD"}]
        self.folders = [{"id": 1, "path": "/data/movies"}, {"id": 2, "path": "/data/tv"}]
        self.jellyfin = {"ip": "jellyfin", "port": 8096, "useSsl": False, "urlBase": ""}

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        parts = urlparse(path).path.strip("/").split("/")  # api v1 settings <kind> [test]
        if parts == ["api", "v1", "settings", "public"]:
            return 200, {"initialized": self.initialized, "applicationTitle": "Seerr"}, {}
        if not self.initialized or headers.get("X-Api-Key") != self.api_key:
            message = "You do not have permission to access this endpoint"
            return 403, {"status": 403, "error": message}, {}
        if parts == ["api", "v1", "settings", "jellyfin"]:
            return 200, self.jellyfin, {}
        if parts[:3] != ["api", "v1", "settings"] or len(parts) < 4 or parts[3] not in self.servers:
            return 404, {"detail": "not found"}, {}
        kind = parts[3]
        if len(parts) == 5 and parts[4] == "test":
            return 200, {"profiles": self.profiles, "rootFolders": self.folders, "tags": []}, {}
        if method == "GET":
            return 200, self.servers[kind], {}
        row = {"id": len(self.servers[kind]), **body}
        self.servers[kind].append(row)
        return 201, row, {}
