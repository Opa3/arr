"""Talking to AudioARR and Filmarr: first start (admin and API key) and their settings API."""

from __future__ import annotations

import re
import secrets as token_source
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict

from arrcli.http import Http, HttpError
from arrcli.ui import UserError

TITLES = {"audioarr": "AudioARR", "filmarr": "Filmarr"}
SETUP_CODE = re.compile(r"setup code:\s*(\S+)")


@dataclass
class Access:
    """How arr talks to one app: the API key, and what it made up to get it."""

    key: str
    created_admin: bool = False
    admin_user: str = ""
    admin_password: str = ""


class App:
    """AudioARR or Filmarr: the same login and settings API, a different cookie prefix."""

    def __init__(self, name: str, base_url: str) -> None:
        self.name = name
        self.title = TITLES[name]
        self.base_url = base_url
        self.http = Http(base_url)

    # --- state --------------------------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        return self.http.get("/api/v1/auth/status")

    def waiting_for_setup(self) -> bool:
        return bool(self.status().get("setup_required"))

    def reachable(self) -> bool:
        try:
            self.http.get("/healthz")
            return True
        except HttpError as error:
            return error.status != 0

    def key_works(self, key: str) -> bool:
        probe = Http(self.base_url, {"X-Api-Key": key}, secrets=[key])
        try:
            probe.get("/api/v1/auth/me")
            return True
        except HttpError as error:
            if error.status in (401, 403):
                return False
            raise

    # --- first start ----------------------------------------------------------------------------

    def set_up(self, code: str, username: str, password: str) -> str:
        """Create the admin account with the setup code and make an API key. Returns the key."""
        self.http.post(
            "/api/v1/auth/setup",
            {"setup_code": code, "username": username, "password": password},
        )
        return self._new_key()

    def log_in_and_new_key(self, username: str, password: str) -> str:
        self.http.post("/api/v1/auth/login", {"username": username, "password": password})
        return self._new_key()

    def _new_key(self) -> str:
        csrf = self.http.cookie(f"{self.name}_csrf")
        answer = self.http.post("/api/v1/auth/api-key", headers={"X-CSRF-Token": csrf})
        key = (answer or {}).get("api_key", "")
        if not key:
            raise UserError(f"{self.title} hat keinen API-Key herausgegeben.")
        return key

    # --- settings with the key -----------------------------------------------------------------

    def with_key(self, key: str) -> Http:
        return Http(self.base_url, {"X-Api-Key": key}, secrets=[key])


def wait_for_setup_code(
    get_logs: Callable[[str], str], container: str, wait: float = 90, step: float = 3
) -> str:
    """The newest ``setup code:`` in the log of the container. The app writes it right after
    the start, so a fresh container needs a moment."""
    deadline = time.monotonic() + wait
    while True:
        hits = SETUP_CODE.findall(get_logs(container))
        if hits:
            return hits[-1]
        if time.monotonic() >= deadline:
            return ""
        time.sleep(step)


def new_admin_password() -> str:
    return token_source.token_urlsafe(18)
