"""``arr install``, and the writing of the installation that ``add``, ``remove`` and
``config regenerate`` share."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Dict, List, Optional

from arrcli import compose, prepare
from arrcli.catalog import PACKAGES, SERVICES, resolve_package_names
from arrcli.config import State
from arrcli.context import Context
from arrcli.ui import UserError


def write_all(ctx: Context, state: State, env: Dict[str, str]) -> None:
    """Write ``arr.json``, ``.env`` and ``compose.yaml``; ``compose.custom.yaml`` only if it is
    not there yet (it is the person's file)."""
    home = ctx.home
    home.save_state(state)
    home.save_env(env)
    home.compose_file.write_text(compose.render(state), encoding="utf-8")
    if not home.custom_file.exists():
        home.custom_file.write_text(compose.CUSTOM_TEMPLATE, encoding="utf-8")


def check_compose(ctx: Context) -> None:
    error = ctx.docker.validate()
    if error:
        raise UserError(
            "Docker Compose lehnt die erzeugte compose.yaml ab. Das ist ein Fehler in arr oder "
            f"in .env:\n{error}"
        )


def ensure_folders(ctx: Context, state: State, env: Dict[str, str]) -> None:
    media, config = prepare.folders(state, Path(env["MEDIA_ROOT"]), Path(env["CONFIG_ROOT"]))
    created, warning = prepare.create_folders(media, config, int(env["PUID"]), int(env["PGID"]))
    if created:
        ctx.console.ok(f"{len(created)} Ordner angelegt.")
    if warning:
        ctx.console.warn(warning)


def ask_vpn(ctx: Context, state: State, env: Dict[str, str], provider: str, kind: str) -> None:
    """Fill in what gluetun needs. Secrets come from the environment (``ARR_VPN_*``) or are
    asked for without echo; they are never taken from the command line."""
    console = ctx.console
    if provider:
        env["VPN_SERVICE_PROVIDER"] = provider
    if kind:
        state.vpn_type = kind
    if not env.get("VPN_SERVICE_PROVIDER"):
        console.say(
            "Anbieter wie in https://github.com/qdm12/gluetun-wiki/tree/main/setup/providers "
            "(zum Beispiel protonvpn, mullvad, nordvpn)."
        )
        env["VPN_SERVICE_PROVIDER"] = console.ask("VPN-Anbieter", "protonvpn")
    if state.vpn_type == "openvpn":
        env["OPENVPN_USER"] = (
            env.get("OPENVPN_USER")
            or os.environ.get("ARR_VPN_USER")
            or (
                console.ask(
                    "VPN-Benutzername (nicht das Konto-Login, siehe Anleitung des Anbieters)"
                )
            )
        )
        env["OPENVPN_PASSWORD"] = (
            env.get("OPENVPN_PASSWORD")
            or os.environ.get("ARR_VPN_PASSWORD")
            or console.ask("VPN-Passwort", secret=True)
        )
    else:
        env["WIREGUARD_PRIVATE_KEY"] = (
            env.get("WIREGUARD_PRIVATE_KEY")
            or os.environ.get("ARR_WIREGUARD_KEY")
            or console.ask("WireGuard Private Key", secret=True)
        )
        if "WIREGUARD_ADDRESSES" not in env:
            env["WIREGUARD_ADDRESSES"] = os.environ.get("ARR_WIREGUARD_ADDRESSES") or console.ask(
                "WireGuard-Adresse (z. B. 10.2.0.2/32; bei manchen Anbietern leer lassen)", ""
            )
    env.setdefault("VPN_PORT_FORWARDING", "off")
    missing = prepare.vpn_missing(state, env)
    if missing:
        raise UserError(
            f"Für das VPN fehlt: {', '.join(missing)}. Im Terminal wird danach gefragt; ohne "
            "Terminal als Umgebungsvariable übergeben (ARR_VPN_USER, ARR_VPN_PASSWORD, "
            "ARR_WIREGUARD_KEY) oder in .env eintragen."
        )


def pick_packages(ctx: Context, raw: Optional[str]) -> List[str]:
    console = ctx.console
    if raw:
        try:
            return resolve_package_names(raw.split(","))
        except KeyError as error:
            known = ", ".join(PACKAGES)
            raise UserError(f"Ein Paket „{error.args[0]}“ gibt es nicht. Pakete: {known}") from None
    options = [(p.name, p.title, p.description) for p in PACKAGES.values()]
    picked = console.choose_many("Was soll installiert werden?", options, [])
    if not picked:
        raise UserError(
            "Kein Paket gewählt. Zum Beispiel: arr install --packages audiobooks,movies "
            f"(Pakete: {', '.join(PACKAGES)})"
        )
    return resolve_package_names(picked)


def wait_for_containers(ctx: Context, names: List[str], seconds: int = 120) -> List[str]:
    """Wait until the containers run; returns the ones that still do not."""
    console = ctx.console
    console.say("Warte, bis alles läuft …")
    deadline = time.monotonic() + seconds
    missing = list(names)
    while time.monotonic() < deadline:
        running = set(ctx.docker.running())
        missing = [n for n in names if n not in running]
        if not missing:
            return []
        time.sleep(3)
    return missing


def login_for_private_images(ctx: Context, state: State, env: Dict[str, str]) -> None:
    """AudioARR and Filmarr come from a private registry: log in to ghcr.io once.

    The GitHub name and token come from ``ARR_GHCR_USER`` and ``ARR_GHCR_TOKEN`` or are asked for
    (the token without echo). They go to ``docker login`` through stdin, never onto a command
    line, and arr does not keep them (Docker keeps the login in its own config file).
    """
    console = ctx.console
    for name in state.services():
        svc = SERVICES[name]
        if not svc.private_image:
            continue
        image = svc.image
        for key in ("AUDIOARR_VERSION", "FILMARR_VERSION"):
            image = image.replace("${" + key + "}", env.get(key, ""))
        if not ctx.docker.login_needed(image):
            continue
        console.warn(f"Das Image {image} ist privat, Docker ist noch nicht angemeldet.")
        user = os.environ.get("ARR_GHCR_USER", "")
        token = os.environ.get("ARR_GHCR_TOKEN", "")
        if not token and console.interactive:
            console.say(
                "  Dafür braucht es einen GitHub-Token mit dem Recht read:packages "
                "(https://github.com/settings/tokens)."
            )
            user = console.ask("GitHub-Name (Enter: selbst anmelden)", user)
            if user:
                token = console.ask("GitHub-Token", secret=True)
        if user and token:
            error = ctx.docker.login("ghcr.io", user, token)
            if error:
                raise UserError(f"Die Anmeldung bei ghcr.io ist fehlgeschlagen: {error}")
            if ctx.docker.login_needed(image):
                raise UserError(
                    "Angemeldet, aber das Image ist trotzdem nicht erreichbar. Hat der Token das "
                    "Recht read:packages und darf das GitHub-Konto das Paket lesen?"
                )
            console.ok("Bei ghcr.io angemeldet.")
            return
        console.say(
            "  Einmal anmelden (Token mit dem Recht read:packages):\n"
            '    echo "$GITHUB_TOKEN" | docker login ghcr.io -u <GitHub-Name> --password-stdin\n'
            "  oder arr die Daten geben: ARR_GHCR_USER und ARR_GHCR_TOKEN als Umgebungsvariablen."
        )
        if not console.interactive:
            raise UserError("Ohne Anmeldung bei ghcr.io lässt sich das Image nicht laden.")
        console.ask("Enter, wenn die Anmeldung erledigt ist")
        if ctx.docker.login_needed(image):
            raise UserError("Docker ist weiterhin nicht bei ghcr.io angemeldet.")
        return
