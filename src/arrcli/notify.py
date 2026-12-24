"""A message to the person's phone: to an ntfy topic, or into a Discord channel (webhook).

The address is a secret, whoever has it can write there. It never shows up in an error."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from arrcli import __version__
from arrcli.ui import UserError

_DISCORD = ("discord.com", "discordapp.com")


def check(url: str) -> None:
    """``UserError`` if this cannot be such an address."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or len(parts.path) < 2:
        raise UserError(
            "ARR_NOTIFY_URL ist die Adresse eines ntfy-Themas (https://ntfy.sh/mein-thema) oder "
            "eines Discord-Webhooks."
        )


def _request(url: str, title: str, text: str) -> urllib.request.Request:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    headers = {"User-Agent": f"arr/{__version__}"}
    if any(host == name or host.endswith("." + name) for name in _DISCORD):
        body = {"content": f"**{title}**\n{text}"[:1900], "allowed_mentions": {"parse": []}}
        headers["Content-Type"] = "application/json"
        # Discord turns away whoever does not introduce himself like this.
        headers["User-Agent"] = f"DiscordBot (https://github.com/Opa3/arr, {__version__})"
        return urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")
    # ntfy takes everything that could be a header as a query parameter, too. There an umlaut is
    # no trouble.
    query = [*urllib.parse.parse_qsl(parts.query), ("title", title)]
    address = parts._replace(query=urllib.parse.urlencode(query)).geturl()
    return urllib.request.Request(address, text.encode(), headers, method="POST")


def send(url: str, title: str, text: str) -> None:
    check(url)
    try:
        with urllib.request.urlopen(_request(url, title, text), timeout=20):
            pass
    except urllib.error.HTTPError as error:
        raise UserError(f"Die Nachricht wurde abgelehnt (HTTP {error.code}).") from None
    except (OSError, ValueError) as error:
        reason = getattr(error, "reason", error)
        raise UserError(f"Die Nachricht ging nicht raus: {reason}") from None
