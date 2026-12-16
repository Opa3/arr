"""First-run steps for services that arr installed itself, so the apps can log in to them.
Both are best effort: they only run on a fresh service, and a failure is reported, not fatal."""

from __future__ import annotations

import json
import re
from typing import List

from arrcli.http import Http, HttpError

TEMPORARY_PASSWORD = re.compile(r"temporary password[^:]*:\s*(\S+)", re.IGNORECASE)


def qbittorrent_bootstrap(url: str, log: str, username: str, password: str, save_path: str) -> str:
    """Replace the temporary password qBittorrent prints at its first start by a login of arr's
    own choice and set the download folder. Returns "" on success, else the reason."""
    hits = TEMPORARY_PASSWORD.findall(log)
    if not hits:
        return (
            "kein vorläufiges Passwort im Log (qBittorrent ist schon eingerichtet; Benutzer und "
            "Passwort mit --qbittorrent-user und --qbittorrent-password übergeben)"
        )
    http = Http(url, secrets=[hits[-1], password])
    try:
        answer = http.post_form("/api/v2/auth/login", {"username": "admin", "password": hits[-1]})
        if str(answer).strip() != "Ok.":
            return "das vorläufige Passwort wurde nicht angenommen"
        prefs = {"web_ui_username": username, "web_ui_password": password, "save_path": save_path}
        http.post_form("/api/v2/app/setPreferences", {"json": json.dumps(prefs)})
    except HttpError as error:
        return error.message
    return ""


def sabnzbd_allow_hosts(url: str, api_key: str, hosts: List[str]) -> str:
    """SABnzbd answers "Hostname verification failed" to a name it does not know, and AudioARR
    and Filmarr call it by its container name. Add the names to ``host_whitelist``."""
    http = Http(url, secrets=[api_key])
    base = f"/api?output=json&apikey={api_key}&section=misc&keyword=host_whitelist"
    try:
        answer = http.get(f"{base}&mode=get_config")
        current = _whitelist(answer)
        wanted = list(current)
        wanted += [h for h in hosts if h.lower() not in {c.lower() for c in current}]
        if wanted != current:
            http.get(f"{base}&mode=set_config&value={','.join(wanted)}")
    except HttpError as error:
        return error.message
    return ""


def _whitelist(answer: object) -> List[str]:
    node: object = answer
    for key in ("config", "misc", "host_whitelist"):
        node = node.get(key) if isinstance(node, dict) else None
    if isinstance(node, list):
        return [str(item).strip() for item in node if str(item).strip()]
    if isinstance(node, str):
        return [part.strip() for part in node.split(",") if part.strip()]
    return []
