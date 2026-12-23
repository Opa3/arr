"""What arr sets in the download clients it installed itself, so that the other services can use
them: the login of qBittorrent; the known host names, folders and categories of SABnzbd. All of it
is best effort: a failure is reported, not fatal."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Sequence, Tuple
from urllib.parse import quote

from arrcli.http import Http, HttpError

TEMPORARY_PASSWORD = re.compile(r"temporary password[^:]*:\s*(\S+)", re.IGNORECASE)
NOT_ACCEPTED = (
    "das vorläufige Passwort aus dem Log gilt nicht (mehr). Hat qBittorrent schon ein eigenes "
    "Passwort, dann Benutzer und Passwort mit ARR_QBITTORRENT_USER und ARR_QBITTORRENT_PASSWORD "
    "übergeben"
)

SAB_INCOMPLETE = "/data/downloads/usenet/incomplete"
SAB_COMPLETE = "/data/downloads/usenet/complete"
"""Where SABnzbd downloads to, as every container sees it (``prepare.MEDIA_DIRS`` makes the
folders). By itself it downloads into its own config folder, which no other service sees."""


def qbittorrent_bootstrap(url: str, log: str, username: str, password: str, save_path: str) -> str:
    """Replace the temporary password qBittorrent prints at its first start by a login of arr's
    own choice and set the download folder. Returns "" on success, else the reason."""
    hits = TEMPORARY_PASSWORD.findall(log)
    if not hits:
        return (
            "kein vorläufiges Passwort im Log (qBittorrent ist schon eingerichtet; Benutzer und "
            "Passwort mit ARR_QBITTORRENT_USER und ARR_QBITTORRENT_PASSWORD übergeben)"
        )
    http = Http(url, secrets=[hits[-1], password])
    try:
        answer = http.post_form("/api/v2/auth/login", {"username": "admin", "password": hits[-1]})
    except HttpError as error:
        return NOT_ACCEPTED if error.status == 401 else error.message
    # Up to 5.1 the answer is "Ok." or "Fails."; since 5.2 it is empty (204) or a 401.
    if str(answer or "").strip().lower().startswith("fail"):
        return NOT_ACCEPTED
    prefs = {"web_ui_username": username, "web_ui_password": password, "save_path": save_path}
    try:
        http.post_form("/api/v2/app/setPreferences", {"json": json.dumps(prefs)})
    except HttpError as error:
        return error.message
    return ""


# --- SABnzbd -----------------------------------------------------------------------------------


class Sabnzbd:
    """Its settings over the API (``mode=get_config`` and ``set_config``). ``set_config`` answers
    with the value that is now in force, not with an error when it refused the new one."""

    def __init__(self, url: str, api_key: str, secrets: Sequence[str] = ()) -> None:
        hidden = [api_key, *secrets]
        self.http = Http(url, secrets=[*hidden, *(quote(s, safe="") for s in hidden)])
        self.key = api_key

    def _call(self, mode: str, section: str, **values: str) -> Dict[str, Any]:
        query = {"output": "json", "apikey": self.key, "mode": mode, "section": section, **values}
        path = "/api?" + "&".join(f"{k}={quote(v, safe='/')}" for k, v in query.items())
        try:
            answer = self.http.get(path)
        except HttpError as error:  # without the long query, it says nothing to a person
            raise HttpError(error.status, error.message.split(": ", 1)[-1]) from None
        if isinstance(answer, str) and "api key" in answer.lower():  # older versions, HTTP 200
            raise HttpError(403, f"SABnzbd: {answer.strip()[:100]}")
        if isinstance(answer, dict) and answer.get("status") is False:
            raise HttpError(400, f"SABnzbd: {answer.get('error') or 'Anfrage abgelehnt'}")
        config = answer.get("config") if isinstance(answer, dict) else None
        return config if isinstance(config, dict) else {}

    def misc(self, keyword: str) -> object:
        return (self._call("get_config", "misc", keyword=keyword).get("misc") or {}).get(keyword)

    def set_misc(self, keyword: str, value: str) -> object:
        """Returns the value in force afterwards."""
        after = self._call("set_config", "misc", keyword=keyword, value=value).get("misc") or {}
        return after[keyword] if keyword in after else self.misc(keyword)

    def categories(self) -> List[str]:
        entries = self._call("get_config", "categories").get("categories") or []
        if isinstance(entries, dict):
            entries = [entries]
        return [str(e.get("name", "")).lower() for e in entries if isinstance(e, dict)]

    def add_category(self, name: str, folder: str) -> None:
        self._call("set_config", "categories", keyword=name, dir=folder)


def sabnzbd_allow_hosts(url: str, api_key: str, hosts: List[str]) -> str:
    """SABnzbd answers "Hostname verification failed" to a name it does not know, and AudioARR
    and Filmarr call it by its container name. Add the names to ``host_whitelist``."""
    sab = Sabnzbd(url, api_key)
    try:
        current = _whitelist(sab.misc("host_whitelist"))
        wanted = list(current)
        wanted += [h for h in hosts if h.lower() not in {c.lower() for c in current}]
        if wanted != current:
            sab.set_misc("host_whitelist", ",".join(wanted))
    except HttpError as error:
        return error.message
    return ""


def _below(path: str, folder: str) -> bool:
    return path.rstrip("/") == folder or path.startswith(folder + "/")


def _in_own_folder(path: str) -> bool:
    """SABnzbd's default (``Downloads/complete``, relative to its config folder) or anything else
    in there: no other service sees it."""
    return not path.startswith("/") or _below(path, "/config")


def sabnzbd_folders(url: str, api_key: str, incomplete: str, complete: str) -> Tuple[bool, str]:
    """Let SABnzbd download into the media folder instead of its own config folder, where Radarr,
    Sonarr and AudioARR cannot take the finished files from. A folder outside that a person chose
    stays. Returns ``(changed, problem)``."""
    sab = Sabnzbd(url, api_key)
    changed = False
    problems: List[str] = []
    try:
        for keyword, wanted in (("download_dir", incomplete), ("complete_dir", complete)):
            current = str(sab.misc(keyword) or "").strip()
            if current.rstrip("/") == wanted:
                continue
            if not _in_own_folder(current):
                if not _below(current, "/data"):
                    problems.append(
                        f"der Ordner {current} bleibt, aber Radarr, Sonarr und AudioARR sehen "
                        f"nur, was unter /data liegt (vorgesehen: {wanted})"
                    )
                continue
            if str(sab.set_misc(keyword, wanted) or "").rstrip("/") == wanted:
                changed = True
            else:  # it refuses while downloads are in the queue
                problems.append(
                    f"der Ordner {wanted} wurde nicht angenommen (sind noch Downloads in der "
                    "Warteschlange?); danach noch einmal `arr connect sabnzbd`"
                )
    except HttpError as error:
        problems.append(error.message)
    return changed, "; ".join(problems)


def sabnzbd_category(url: str, api_key: str, name: str) -> None:
    """Make a category with a folder of the same name: Radarr and Sonarr refuse a download client
    whose category does not exist, and SABnzbd by itself only has ``movies``, ``tv``, ``audio``
    and ``software``. One that exists stays as it is. Raises ``HttpError``."""
    sab = Sabnzbd(url, api_key)
    if name.lower() in sab.categories():
        return
    sab.add_category(name, name)
    if name.lower() not in sab.categories():
        raise HttpError(400, "wurde nicht angelegt")


def _whitelist(value: object) -> List[str]:
    """SABnzbd gives ``host_whitelist`` as a list or as one string with commas."""
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return []
