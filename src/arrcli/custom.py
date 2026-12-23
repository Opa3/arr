"""``arr custom``: the person's own services in ``compose.custom.yaml``.

The file is theirs: arr creates it once, never writes to it, and only reads the names of the
services in it so that ``arr start``, ``stop``, ``logs`` and the rest work for them as well.
"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
from typing import Dict, Tuple

from arrcli import monitor, prepare
from arrcli.context import Context
from arrcli.ui import UserError

ACTIONS = ["list", "edit", "example"]

EXAMPLES: Dict[str, Tuple[str, str]] = {
    "einfach": (
        "ein eigener Container im Netz von arr (erreicht die Dienste als http://radarr:7878)",
        """\
  homepage:
    image: ghcr.io/gethomepage/homepage:latest
    container_name: homepage
    restart: unless-stopped
    environment:
      HOMEPAGE_ALLOWED_HOSTS: "SERVER-IP:3001"  # womit du es öffnest, mit Komma auch mehrere
    volumes:
      - "${CONFIG_ROOT}/homepage:/app/config"
    ports:
      - "3001:3000"
""",
    ),
    "medien": (
        "ein Container mit den Medien und eigenem Konfigurationsordner (Werte aus .env)",
        """\
  mein-dienst:
    image: lscr.io/linuxserver/beispiel:latest
    container_name: mein-dienst
    restart: unless-stopped
    environment:
      PUID: "${PUID}"
      PGID: "${PGID}"
      TZ: "${TZ}"
    volumes:
      - "${CONFIG_ROOT}/mein-dienst:/config"
      - "${MEDIA_ROOT}:/data"
    ports:
      - "8123:8123"
""",
    ),
    "tunnel": (
        "ein Container im VPN-Tunnel (braucht das Paket vpn); gluetun veröffentlicht seinen Port",
        """\
  mein-dienst:
    image: ghcr.io/example/beispiel:latest
    container_name: mein-dienst
    restart: unless-stopped
    network_mode: "service:gluetun"
    depends_on:
      gluetun:
        condition: service_healthy

  gluetun:          # nur der Port kommt dazu, der Rest bleibt, wie arr ihn schreibt
    ports:
      - "8123:8123"
""",
    ),
}


def _editor() -> list:
    for name in ("VISUAL", "EDITOR"):
        value = os.environ.get(name)
        if value:
            return shlex.split(value)
    for candidate in ("nano", "vim", "vi"):
        if shutil.which(candidate):
            return [candidate]
    raise UserError("Kein Editor gefunden. Mit EDITOR=nano (oder vim) einen nennen.")


def cmd_custom(ctx: Context, a: argparse.Namespace) -> int:
    c = ctx.console
    ctx.home.require_installed()
    if a.action == "example":
        if not a.name:
            c.say("Beispiele für compose.custom.yaml (arr custom example NAME):")
            for name, (text, _snippet) in EXAMPLES.items():
                c.say(f"  {name:<9} {text}")
            return 0
        if a.name not in EXAMPLES:
            raise UserError(f"Das Beispiel „{a.name}“ gibt es nicht: {', '.join(EXAMPLES)}.")
        c.say(f"# Unter `services:` in {ctx.home.custom_file} einfügen:")
        c.say(EXAMPLES[a.name][1].rstrip("\n").replace("SERVER-IP", prepare.host_ip()))
        return 0
    if a.action == "edit":
        if not ctx.home.custom_file.exists():
            raise UserError(f"{ctx.home.custom_file} gibt es nicht (arr config apply legt es an).")
        subprocess.run([*_editor(), str(ctx.home.custom_file)], check=False)
        error = ctx.docker.validate()
        if error:
            c.fail(f"Docker Compose lehnt die Datei ab:\n{error}")
            c.say("Die Datei bleibt, wie du sie gespeichert hast. Nochmal: arr custom edit")
            return 1
        c.ok("Die Datei ist gültig. Starten: arr start " + " ".join(ctx.home.custom_services()))
        return 0
    # list
    names = ctx.home.custom_services()
    if not names:
        c.say(f"Keine eigenen Dienste in {ctx.home.custom_file}.")
        c.say("Beispiele: arr custom example. Bearbeiten: arr custom edit")
        return 0
    live = monitor.parse_ps(ctx.docker.ps_text())
    for name in names:
        c.say(f"{name:<20} {monitor.describe(live.get(name))[1]}")
    return 0
