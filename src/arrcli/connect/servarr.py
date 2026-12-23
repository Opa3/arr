"""The settings API that Radarr, Sonarr and Prowlarr share (``/api/v3`` and ``/api/v1``).

Their "providers" (download clients, Prowlarr's applications, indexer proxies) all work the
same way: ``GET <resource>/schema`` lists the kinds with their fields and defaults, a ``POST`` of
a filled-in copy creates one. Going through the schema (instead of a fixed body) keeps this
working when a version adds a field. Without ``forceSave`` the service tests the connection
first and refuses a setting that cannot work, with the reason; that is wanted here.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from arrcli.http import Http, HttpError

ERROR_MESSAGE = re.compile(r'"errorMessage"\s*:\s*"((?:[^"\\]|\\.)*)"')


def explain(error: HttpError) -> str:
    """What a refused setting says (the validation messages of the service), else the plain
    error."""
    messages = [m.replace('\\"', '"') for m in ERROR_MESSAGE.findall(error.message)]
    if messages:
        return f"{'; '.join(dict.fromkeys(messages))} (HTTP {error.status})"
    return error.message


def norm_url(url: Optional[str]) -> str:
    return (url or "").strip().rstrip("/").lower()


class Servarr:
    def __init__(self, http: Http, version: str) -> None:
        self.http = http
        self.base = f"/api/{version}"

    def list(self, resource: str) -> List[Dict[str, Any]]:
        return list(self.http.get(f"{self.base}/{resource}") or [])

    def read(self, resource: str) -> Dict[str, Any]:
        """A resource there is only one of (``config/host``)."""
        return dict(self.http.get(f"{self.base}/{resource}") or {})

    def update(self, resource: str, body: Dict[str, Any]) -> None:
        self.http.put(f"{self.base}/{resource}/{body['id']}", body)

    def create(self, resource: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return self.http.post(f"{self.base}/{resource}", body) or {}

    def template(self, resource: str, implementation: str) -> Dict[str, Any]:
        """The schema entry of one kind (``QBittorrent``, ``Radarr``, ``FlareSolverr``)."""
        for item in self.http.get(f"{self.base}/{resource}/schema") or []:
            if item.get("implementation") == implementation:
                return dict(item)
        raise LookupError(implementation)


def fields_of(item: Dict[str, Any]) -> Dict[str, Any]:
    """``{"host": "radarr", …}`` of an entry's ``fields`` list."""
    return {f.get("name"): f.get("value") for f in item.get("fields") or []}


def fill(item: Dict[str, Any], values: Dict[str, Any]) -> List[str]:
    """Set field values in a schema entry (in place). Returns the names the entry does not
    have (a version that renamed a field); those are left out, the service will say what is
    missing."""
    by_name = {f.get("name"): f for f in item.get("fields") or []}
    unknown = []
    for name, value in values.items():
        if name in by_name:
            by_name[name]["value"] = value
        else:
            unknown.append(name)
    return unknown


def tag_id(arr: Servarr, label: str, create: bool) -> Optional[int]:
    """The id of a tag; made if it is not there and ``create`` is on."""
    for tag in arr.list("tag"):
        if str(tag.get("label", "")).lower() == label.lower():
            return int(tag["id"])
    if not create:
        return None
    return int(arr.create("tag", {"label": label})["id"])
