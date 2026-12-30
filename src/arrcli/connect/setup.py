"""The first setup of the services that want one in the browser: Jellyfin, Audiobookshelf, Seerr.

Whoever opens a fresh one becomes its admin. arr is that visitor: it goes through the setup over
the API of the service, as its web page does, with an account of its own choice, and makes the
libraries for the folders that arr created. This module only knows the services; what to do when,
and what to say, is in ``links.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple, Union
from urllib.parse import urlencode

from arrcli.http import Http, HttpError

USER = "admin"
LANGUAGE, COUNTRY = "de", "DE"
"""For the pages of the services and for titles and descriptions: arr itself speaks German too."""


@dataclass(frozen=True)
class Library:
    title: str
    """Its name in the service."""
    folder: str
    """As every container sees it (``prepare.MEDIA_DIRS`` makes the folders)."""
    kind: str
    """What Jellyfin calls the type; for Audiobookshelf the icon."""
    filled_by: str
    """The service that puts something in there. Without it the library would stay empty."""


LIBRARIES: Dict[str, Tuple[Library, ...]] = {
    "jellyfin": (
        Library("Filme", "/data/movies", "movies", "radarr"),
        Library("Serien", "/data/tv", "tvshows", "sonarr"),
        Library("Filme 4K", "/data/movies-4k", "movies", "radarr4k"),
        Library("Serien 4K", "/data/tv-4k", "tvshows", "sonarr4k"),
    ),
    "audiobookshelf": (
        Library("Hörbücher", "/data/books", "audiobookshelf", "audiobookshelf"),
        Library("E-Books", "/data/ebooks", "books-1", "audioarr"),
    ),
}


def libraries_for(name: str, installed: Sequence[str]) -> List[Library]:
    return [lib for lib in LIBRARIES[name] if lib.filled_by in installed]


def covered(library: Library, have: Sequence[Tuple[str, List[str]]]) -> bool:
    """Does a library show this folder already, or one above it?"""
    folders = [folder.rstrip("/") for _title, paths in have for folder in paths]
    return any(library.folder == f or library.folder.startswith(f + "/") for f in folders)


class Service(Protocol):
    def create_admin(self, user: str, password: str) -> None:
        """Go through the first setup. Picks up one that was interrupted."""

    def new_key(self, user: str, password: str) -> str:
        """Log in and make an API key named ``arr``. ``HttpError`` 401: not this password."""

    def libraries(self) -> List[Tuple[str, List[str]]]:
        """The names of the libraries with their folders. Needs the API key."""

    def add_library(self, library: Library) -> None:
        """Make one and let the service look what is in its folder. Needs the API key."""


class Jellyfin:
    def __init__(self, url: str, api_key: str = "", secrets: Sequence[str] = ()) -> None:
        self.url, self.secrets = url, list(secrets)
        self.http = self._http(api_key)

    def _http(self, token: str) -> Http:
        who = 'MediaBrowser Client="arr", Device="arr", DeviceId="arr", Version="1"'
        if token:
            who += f', Token="{token}"'
        # Its first start and the first library take a while on a small server.
        return Http(self.url, {"Authorization": who}, timeout=60, secrets=[token, *self.secrets])

    def create_admin(self, user: str, password: str) -> None:
        self.http.post(
            "/Startup/Configuration",
            {
                "ServerName": "Jellyfin",  # by itself the ID of the container
                "UICulture": LANGUAGE,
                "MetadataCountryCode": COUNTRY,
                "PreferredMetadataLanguage": LANGUAGE,
            },
        )
        self.http.get("/Startup/User")  # makes the user that the next call renames
        try:
            self.http.post("/Startup/User", {"Name": user, "Password": password})
        except HttpError as error:
            # It takes a password only once. Is it the one from here, a run was interrupted;
            # else a person is in the middle of the setup, and this raises a 401.
            if error.status != 403:
                raise
            self._log_out(self._log_in(user, password))
        self.http.post("/Startup/RemoteAccess", {"EnableRemoteAccess": True})
        self.http.post("/Startup/Complete")

    def _log_in(self, user: str, password: str) -> Http:
        answer = self.http.post("/Users/AuthenticateByName", {"Username": user, "Pw": password})
        return self._http((answer or {}).get("AccessToken", ""))

    @staticmethod
    def _log_out(session: Http) -> None:
        session.post("/Sessions/Logout")

    def new_key(self, user: str, password: str) -> str:
        session = self._log_in(user, password)
        session.post("/Auth/Keys?app=arr")
        keys = (session.get("/Auth/Keys") or {}).get("Items") or []
        mine = [k for k in keys if k.get("AppName") == "arr"]
        self._log_out(session)
        if not mine:
            raise HttpError(500, "hat keinen API-Key herausgegeben")
        key = str(max(mine, key=lambda k: str(k.get("DateCreated")))["AccessToken"])
        self.http = self._http(key)
        return key

    def encoding(self) -> Dict[str, Any]:
        """The settings for converting video. Needs the API key."""
        return dict(self.http.get("/System/Configuration/encoding") or {})

    def set_encoding(self, settings: Dict[str, Any]) -> None:
        self.http.post("/System/Configuration/encoding", settings)

    def libraries(self) -> List[Tuple[str, List[str]]]:
        rows = self.http.get("/Library/VirtualFolders") or []
        return [(str(r.get("Name")), [str(p) for p in r.get("Locations") or []]) for r in rows]

    def _type_options(self, kind: str) -> List[Dict[str, Any]]:
        """Which sources a library asks, as Jellyfin's own page would tick them, and TheMovieDb
        for the seasons and episodes too: by itself that page leaves them without a title."""
        query = urlencode({"libraryContentType": kind, "isNewLibrary": "true"})
        found = self.http.get(f"/Libraries/AvailableOptions?{query}") or {}
        out = []
        for row in found.get("TypeOptions") or []:
            entry: Dict[str, Any] = {"Type": row.get("Type")}
            for what in ("MetadataFetchers", "ImageFetchers", "SimilarItemProviders"):
                offered = row.get(what) or []
                names = [o["Name"] for o in offered]
                wanted = [
                    o["Name"]
                    for o in offered
                    if o.get("DefaultEnabled")
                    or (o["Name"] == "TheMovieDb" and what != "SimilarItemProviders")
                ]
                entry[what], entry[f"{what[:-1]}Order"] = wanted, names
            out.append(entry)
        return out

    def add_library(self, library: Library) -> None:
        query = urlencode(
            {
                "name": library.title,
                "collectionType": library.kind,
                "paths": library.folder,
                "refreshLibrary": "false",
            }
        )
        options = {
            "EnableRealtimeMonitor": True,
            "PathInfos": [{"Path": library.folder}],
            "TypeOptions": self._type_options(library.kind),
        }
        self.http.post(f"/Library/VirtualFolders?{query}", {"LibraryOptions": options})
        self.http.post("/Library/Refresh")


class Audiobookshelf:
    def __init__(self, url: str, api_key: str = "", secrets: Sequence[str] = ()) -> None:
        self.url, self.secrets = url, list(secrets)
        self.http = self._http(api_key)

    def _http(self, token: str) -> Http:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return Http(self.url, headers, secrets=[token, *self.secrets])

    def create_admin(self, user: str, password: str) -> None:
        self.http.post("/init", {"newRoot": {"username": user, "password": password}})

    def new_key(self, user: str, password: str) -> str:
        answer = self.http.post("/login", {"username": user, "password": password}) or {}
        person = answer.get("user") or {}
        session = self._http(person.get("accessToken", ""))
        session.patch("/api/settings", {"language": LANGUAGE, "dateFormat": "dd.MM.yyyy"})
        made = session.post(
            "/api/api-keys", {"name": "arr", "userId": person.get("id"), "isActive": True}
        )
        key = str(((made or {}).get("apiKey") or {}).get("apiKey") or "")
        if not key:
            raise HttpError(500, "hat keinen API-Schlüssel herausgegeben")
        self.http = self._http(key)
        return key

    def libraries(self) -> List[Tuple[str, List[str]]]:
        rows = (self.http.get("/api/libraries") or {}).get("libraries") or []
        return [
            (str(r.get("name")), [str(f.get("fullPath")) for f in r.get("folders") or []])
            for r in rows
        ]

    def add_library(self, library: Library) -> None:
        made = self.http.post(
            "/api/libraries",
            {
                "name": library.title,
                "folders": [{"fullPath": library.folder}],
                "mediaType": "book",
                "icon": library.kind,
                "provider": f"audible.{LANGUAGE}",
            },
        )
        self.http.post(f"/api/libraries/{(made or {}).get('id')}/scan")


def service(
    name: str, url: str, api_key: str = "", secrets: Sequence[str] = ()
) -> Union[Jellyfin, Audiobookshelf]:
    """``secrets`` are masked in error messages, as the API key is."""
    return {"jellyfin": Jellyfin, "audiobookshelf": Audiobookshelf}[name](url, api_key, secrets)


# --- Seerr -------------------------------------------------------------------------------------

SEERR_JELLYFIN, SEERR_NOTHING = 2, 4
"""``mediaServerType``: Jellyfin is chosen, nothing is chosen yet."""


class SeerrSetup:
    """Seerr has no account of its own: its first user is the admin of Jellyfin."""

    def __init__(self, url: str, api_key: str = "", secrets: Sequence[str] = ()) -> None:
        headers = {"X-Api-Key": api_key} if api_key else {}
        self.http = Http(url, headers, timeout=60, secrets=[api_key, *secrets])

    def media_server(self) -> int:
        answer = self.http.get("/api/v1/settings/public") or {}
        return int(answer.get("mediaServerType") or SEERR_NOTHING)

    def log_in(self, user: str, password: str, address: Tuple[str, int, str]) -> None:
        """``address`` of Jellyfin as Seerr reaches it: host, port, base path. ``HttpError`` 401:
        Jellyfin does not know this password (any more)."""
        body: Dict[str, Any] = {"username": user, "password": password}
        if self.media_server() == SEERR_NOTHING:  # it takes the address only once
            host, port, base = address
            body.update(
                hostname=host, port=port, urlBase=base, useSsl=False, serverType=SEERR_JELLYFIN,
                email=user,
            )  # fmt: skip
        self.http.post("/api/v1/auth/jellyfin", body)

    def finish(self, browser_url: str) -> str:
        """Show it the libraries, tell it where a browser finds Jellyfin, and open Seerr. Returns
        its API key."""
        self.watch_libraries()
        self.http.post("/api/v1/settings/jellyfin", {"externalHostname": browser_url})
        self.http.post("/api/v1/settings/main", {"locale": LANGUAGE})
        self.http.post("/api/v1/settings/initialize")
        self.http.post("/api/v1/settings/jellyfin/sync", {"start": True})
        return str((self.http.get("/api/v1/settings/main") or {}).get("apiKey") or "")

    def watch_libraries(self, titles: Optional[Sequence[str]] = None) -> None:
        """Let Seerr look into the libraries of Jellyfin with these names, or into all of them."""
        try:
            found = self.http.post("/api/v1/settings/jellyfin/library/sync") or []
        except HttpError as error:
            if error.status != 404:  # Jellyfin has none yet
                raise
            found = []
        for library in found:
            if titles is None or library.get("name") in titles:
                self.http.put(
                    f"/api/v1/settings/jellyfin/library/{library['id']}", {"enabled": True}
                )
