"""A login for the management pages that come without one.

Radarr, Sonarr, Prowlarr, Bazarr, SABnzbd and Dockhand let everybody in until a person sets a
password, and (all but Dockhand) hand out their API key with it. arr wires them over their API, so
nobody ever has to open those pages, and an open door would go unnoticed. ``arr connect`` sets a
login where there is none. One that is there stays as it is, whoever set it and of whatever kind.

The API keys go on working, so what is connected already does not notice.
"""

from __future__ import annotations

from typing import Dict, List, Protocol

from arrcli.catalog import SOCKET_PORT, SOCKET_PROXY
from arrcli.connect.managed import Sabnzbd
from arrcli.connect.servarr import Servarr
from arrcli.http import Http, HttpError

USER = "arr"
SERVARR = {
    "radarr": "v3",
    "radarr4k": "v3",
    "sonarr": "v3",
    "sonarr4k": "v3",
    "prowlarr": "v1",
}
"""Those that share one settings API, with its version."""
KEYLESS = ("dockhand",)
"""They have no API key in a file: until they have a login, everybody may do everything."""
SERVICES_WITH_LOGIN: List[str] = [*SERVARR, "bazarr", "sabnzbd", *KEYLESS]


class Door(Protocol):
    def locked(self) -> bool:
        """Does somebody without the API key have to log in?"""

    def lock(self, user: str, password: str) -> None:
        """Set a login of this name. Raises ``HttpError`` if the service refuses it."""


class ServarrDoor:
    """``config/host``. A fresh service has the method ``none``; ``forms`` without a user is the
    same (newer versions start with it). ``external`` and ``oidc`` are a person's choice."""

    def __init__(self, arr: Servarr) -> None:
        self.arr = arr

    def locked(self) -> bool:
        host = self.arr.read("config/host")
        method = str(host.get("authenticationMethod") or "none").lower()
        return method not in ("none", "forms", "basic") or (
            method != "none" and bool(host.get("username"))
        )

    def lock(self, user: str, password: str) -> None:
        host = self.arr.read("config/host")
        host.update(
            authenticationMethod="forms",
            username=user,
            password=password,
            passwordConfirmation=password,
        )
        self.arr.update("config/host", host)


class BazarrDoor:
    PATH = "/api/system/settings"

    def __init__(self, http: Http) -> None:
        self.http = http

    def locked(self) -> bool:
        auth = (self.http.get(self.PATH) or {}).get("auth") or {}
        return str(auth.get("type") or "none").lower() != "none"

    def lock(self, user: str, password: str) -> None:
        self.http.post_form(
            self.PATH,
            {
                "settings-auth-type": "form",
                "settings-auth-username": user,
                "settings-auth-password": password,
            },
        )


class SabnzbdDoor:
    """It asks for a login once both are set, the user and the password."""

    def __init__(self, sab: Sabnzbd) -> None:
        self.sab = sab

    def locked(self) -> bool:
        return bool(self.sab.misc("username")) and bool(self.sab.misc("password"))

    def lock(self, user: str, password: str) -> None:
        self.sab.set_misc("username", user)
        self.sab.set_misc("password", password)


class DockhandDoor:
    """Dockhand starts without a login, and an account alone does not switch it on. Every account is
    an admin in the free edition. While the door is still open it also gets its Docker, the socket
    proxy: a person would have to look up that address."""

    ENVIRONMENT = "arr"

    def __init__(self, http: Http) -> None:
        self.http = http

    def locked(self) -> bool:
        try:
            settings = self.http.get("/api/auth/settings") or {}
        except HttpError as error:
            if error.status == 401:
                return True
            raise
        return bool(settings.get("authEnabled"))

    def lock(self, user: str, password: str) -> None:
        self._environment()
        accounts = self.http.get("/api/users") or []
        mine = [a["id"] for a in accounts if a.get("username") == user]
        if mine:
            self.http.put(f"/api/users/{mine[0]}", {"password": password})
        else:
            account = {"username": user, "password": password, "displayName": user}
            self.http.post("/api/users", account)
        self.http.put("/api/auth/settings", {"authEnabled": True})

    def _environment(self) -> None:
        known = self.http.get("/api/environments") or []
        if any(e.get("host") == SOCKET_PROXY for e in known):
            return
        names = [e.get("name") for e in known]
        name = self.ENVIRONMENT if self.ENVIRONMENT not in names else SOCKET_PROXY
        self.http.post(
            "/api/environments",
            {
                "name": name,
                "connectionType": "direct",
                "host": SOCKET_PROXY,
                "port": SOCKET_PORT,
                "protocol": "http",
            },
        )


def door(name: str, url: str, api_key: str, secrets: List[str]) -> Door:
    """The login of a service at ``url``. ``secrets`` are masked in error messages."""
    hidden = [api_key, *secrets]
    if name == "dockhand":
        return DockhandDoor(Http(url, secrets=hidden))
    if name == "sabnzbd":
        return SabnzbdDoor(Sabnzbd(url, api_key, secrets))
    if name == "bazarr":
        return BazarrDoor(Http(url, {"X-API-KEY": api_key}, secrets=hidden))
    headers: Dict[str, str] = {"X-Api-Key": api_key}
    return ServarrDoor(Servarr(Http(url, headers, secrets=hidden), SERVARR[name]))
