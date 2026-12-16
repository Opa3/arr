"""The command line: ``arr <command>``."""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from arrcli import commands as cmd
from arrcli.config import Home
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.ui import Console, UserError

EPILOG = """\
Beispiele:
  arr install                         Fragen beantworten, alles einrichten und starten
  arr install --packages audiobooks,movies,requests --media-dir /srv/media
  arr start | stop | restart [Dienst]    alle oder einzelne Dienste
  arr update                          neue Images laden und neu starten
  arr add series                      Serien dazunehmen
  arr connect --config-root /opt/yams/config     vorhandenes YAMS mit AudioARR/Filmarr verbinden
Anleitung: docs/anleitung.md"""


def _common(default: object) -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--home", default=default, metavar="ORDNER",
        help="Ordner der Installation (Vorgabe: $ARR_HOME oder /opt/arr)",
    )  # fmt: skip
    parent.add_argument(
        "-y", "--yes", action="store_true", default=default or False,
        help="Fragen mit „ja“ beantworten und nie nachfragen",
    )  # fmt: skip
    return parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="arr",
        description="Hörbücher, Filme und Serien: installieren und betreiben mit einem Befehl.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[_common(None)],
    )
    sub = parser.add_subparsers(dest="command", metavar="Befehl")
    hidden = _common(argparse.SUPPRESS)

    def add(name: str, func, help_text: str, **kw) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, parents=[hidden], **kw)
        p.set_defaults(func=func)
        return p

    p = add("install", cmd.cmd_install, "einrichten: Pakete wählen, Dateien schreiben, starten")
    p.add_argument("--packages", help="audiobooks,movies,series,requests,usenet,vpn,websearch")
    p.add_argument("--without", action="append", metavar="DIENST",
                   help="einen Dienst eines Pakets weglassen (zum Beispiel filmarr)")  # fmt: skip
    p.add_argument("--media-dir", metavar="ORDNER", help="Medienordner (Vorgabe: /srv/media)")
    p.add_argument("--user", help="Benutzer, dem die Dateien gehören")
    p.add_argument("--puid", type=int)
    p.add_argument("--pgid", type=int)
    p.add_argument("--tz", help="Zeitzone, zum Beispiel Europe/Berlin")
    p.add_argument("--vpn", action="store_true", help="gluetun für qBittorrent und Prowlarr")
    p.add_argument("--vpn-provider")
    p.add_argument("--vpn-type", choices=["wireguard", "openvpn"])
    p.add_argument("--no-start", action="store_true", help="nur Dateien schreiben")
    p.add_argument("--no-connect", action="store_true", help="die Dienste nicht verbinden")

    for name, func, text in (
        ("start", cmd.cmd_start, "Dienste starten (alle oder die genannten)"),
        ("stop", cmd.cmd_stop, "Dienste stoppen"),
        ("restart", cmd.cmd_restart, "Dienste neu starten"),
        ("pull", cmd.cmd_pull, "neue Images laden, ohne umzustellen"),
        ("destroy", cmd.cmd_destroy, "Container entfernen (Einstellungen und Medien bleiben)"),
    ):
        p = add(name, func, text)
        p.add_argument("services", nargs="*", metavar="Dienst")

    p = add("logs", cmd.cmd_logs, "Logs anzeigen")
    p.add_argument("services", nargs="*", metavar="Dienst")
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("--tail", type=int, default=200)

    add("status", cmd.cmd_status, "zeigen, was läuft")
    p = add("update", cmd.cmd_update, "alle Container aktualisieren")
    p.add_argument("--audioarr", metavar="VERSION", help="AudioARR auf diese Version stellen")
    p.add_argument("--filmarr", metavar="VERSION", help="Filmarr auf diese Version stellen")

    p = add("backup", cmd.cmd_backup, "Einstellungen und Konfigurationen sichern")
    p.add_argument("destination", metavar="ORDNER")
    p.add_argument("--hot", action="store_true", help="ohne die Dienste vorher zu stoppen")

    add("check-vpn", cmd.cmd_check_vpn, "prüfen, ob qBittorrent und Prowlarr im VPN sind")
    p = add("urls", cmd.cmd_urls, "die Adressen der Dienste zeigen")
    p.add_argument("--host", help="Adresse des Servers (Vorgabe: die erste des Servers)")
    add("services", cmd.cmd_services, "alle Dienste, die arr kennt")
    add("packages", cmd.cmd_packages, "alle Pakete, die arr kennt")
    p = add("add", cmd.cmd_add, "ein Paket oder einen Dienst dazunehmen")
    p.add_argument("names", nargs="+", metavar="Paket|Dienst")
    p = add("remove", cmd.cmd_remove, "ein Paket oder einen Dienst wegnehmen")
    p.add_argument("names", nargs="+", metavar="Paket|Dienst")
    p = add("config", cmd.cmd_config, "Einstellungen zeigen oder die Dateien neu schreiben")
    p.add_argument("action", choices=["show", "regenerate"], nargs="?", default="show")

    p = add("connect", cmd.cmd_connect, "API-Keys der Dienste in AudioARR und Filmarr eintragen")
    p.add_argument(
        "--config-root",
        metavar="ORDNER",
        help="Ordner mit den Konfigurationen der Dienste (z. B. /opt/yams/config)",
    )
    p.add_argument(
        "--address",
        choices=["container", "host"],
        help="Adressen der Dienste für die Apps: Containername oder Server-IP:Port",
    )
    p.add_argument("--host-ip", help="Adresse des Servers für --address host")
    p.add_argument("--audioarr-url", help="so erreicht arr AudioARR (http://127.0.0.1:8585)")
    p.add_argument("--filmarr-url", help="so erreicht arr Filmarr (http://127.0.0.1:8586)")
    p.add_argument("--audioarr-key", help="API-Key von AudioARR (oder $ARR_AUDIOARR_KEY)")
    p.add_argument("--filmarr-key", help="API-Key von Filmarr (oder $ARR_FILMARR_KEY)")
    p.add_argument("--qbittorrent-user")
    p.add_argument("--qbittorrent-password", help="oder $ARR_QBITTORRENT_PASSWORD")
    p.add_argument("--abs-token", help="API-Token von Audiobookshelf (oder $ARR_ABS_TOKEN)")
    p.add_argument("--abs-url", help="Adresse von Audiobookshelf für AudioARR")
    p.add_argument("--url", action="append", metavar="DIENST=ADRESSE",
                   help="Adresse eines Dienstes, wie die Apps ihn erreichen")  # fmt: skip
    p.add_argument("--dir", action="append", metavar="DIENST=ORDNER",
                   help="Konfigurationsordner eines Dienstes, wenn er abweicht")  # fmt: skip
    p.add_argument("--only", choices=["audioarr", "filmarr"], help="nur diese App")
    p.add_argument("--force", action="store_true", help="auch Eingetragenes überschreiben")
    p.add_argument("--dry-run", action="store_true", help="nur zeigen, nichts ändern")
    p.add_argument("--rotate-keys", action="store_true",
                   help="neuen API-Key erzeugen, wenn arr den Admin angelegt hat")  # fmt: skip

    p = add("credentials", cmd.cmd_credentials, "Zugänge zeigen, die arr angelegt hat")
    p.add_argument("--show-keys", action="store_true", help="auch die API-Keys zeigen")
    add("self-update", cmd.cmd_self_update, "arr selbst aktualisieren (git pull)")
    add("version", cmd.cmd_version, "Version von arr")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    console = Console(assume_yes=bool(args.yes))
    home = Home.locate(args.home or "")
    ctx = Context(home, console, Docker(home))
    try:
        return int(args.func(ctx, args) or 0)
    except UserError as error:
        console.fail(str(error))
        return 1
    except KeyboardInterrupt:
        console.say("\nAbgebrochen.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
