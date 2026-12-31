"""The command line: ``arr <command>``."""

from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from arrcli import (
    backrestcli,
    backupcli,
    custom,
    dockercli,
    gpu,
    gpucli,
    nascli,
    newtcli,
    paircli,
    proxy,
    proxycli,
    tui,
    updatercli,
    vpn,
)
from arrcli import commands as cmd
from arrcli.catalog import all_settings
from arrcli.config import Home
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.ui import Console, UserError

EPILOG = """\
Beispiele:
  arr                                 die Oberfläche: Dienste, CPU und RAM, starten und stoppen
  arr install                         Fragen beantworten, alles einrichten und starten
  arr install --packages audiobooks,movies,requests --media-dir /srv/media
  arr start | stop | restart [Dienst]    alle oder einzelne Dienste
  arr update                          neue Images laden und neu starten
  arr update audioarr                 nur AudioARR, mit Sicherung und Weg zurück
  arr updater on                      der Update-Knopf in AudioARR und Filmarr
  arr backup /srv/backups             alles sichern, was arr und die Dienste eingestellt haben
  arr backup /home/alex --move        umziehen: einpacken, danach bleibt hier alles gestoppt
  arr restore arr-backup-….tar.gz     zurückspielen, hier oder auf dem neuen Server
  arr backrest                        wie es um die nächtlichen Sicherungen steht (Paket backup)
  arr add series                      Serien dazunehmen
  arr connect [--list] [Dienst …] [--in Dienst]   Dienste verbinden (alle, ein Dienst, X in Y)
  arr connect --config-root /opt/yams/config     vorhandenes YAMS verbinden
  arr vpn [status|check|start|stop|logs|config|set|add|remove]   das VPN (gluetun) betreiben
  arr proxy [status|setup|set|add|remove|snippet|check]
                                      Domain und Reverse Proxy (Caddy, nur Newt, eigener unter IP)
  arr nas [setup|status|check|mount|remove]    ein NAS (NFS oder SMB) als Medienordner einbinden
  arr newt [status|allow|deny]        Pangolin: was Newt erreichen darf
  arr gpu [status|on|off]             Videos mit der Grafikkarte umrechnen (Jellyfin, Tdarr)
  arr pair [setup|join|status|switch|code|leave]
                                      zwei Server: fällt einer aus, übernimmt der andere
  arr docker [status|full|limited]    was Dockhand, Watchtower und Co. mit Docker dürfen
  arr config [list|get|set|unset|apply]    Einstellungen und Geheimnisse (.env) verwalten
  arr custom [list|edit|example]      eigene Dienste in compose.custom.yaml
Anleitung: docs/anleitung.md"""


def _common(default: object) -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--home", default=default, metavar="ORDNER",
        help="Ordner der Installation (Vorgabe: $ARR_HOME, /etc/arr/home oder /opt/arr)",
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

    add("tui", tui.cmd_tui, "die Oberfläche im Terminal (auch: arr ohne Befehl)")
    p = add("install", cmd.cmd_install, "einrichten: Pakete wählen, Dateien schreiben, starten")
    p.add_argument("--packages", help="audiobooks,movies,series,requests,usenet,vpn,proxy,newt,…")
    p.add_argument("--without", action="append", metavar="DIENST",
                   help="einen Dienst eines Pakets weglassen (zum Beispiel filmarr)")  # fmt: skip
    p.add_argument("--media-dir", metavar="ORDNER", help="Medienordner (Vorgabe: /srv/media)")
    p.add_argument("--user", help="Benutzer, dem die Dateien gehören")
    p.add_argument("--puid", type=int)
    p.add_argument("--pgid", type=int)
    p.add_argument("--tz", help="Zeitzone, zum Beispiel Europe/Berlin")
    p.add_argument("--vpn", action="store_true", help="gluetun: Dienste durchs VPN schicken")
    p.add_argument(
        "--vpn-services",
        metavar="LISTE",
        help="was durchs VPN geht: all (alles, was es kann) oder eine Liste wie "
        "qbittorrent,prowlarr (Vorgabe: qBittorrent, Prowlarr, Mousehole; schaltet --vpn ein)",
    )
    p.add_argument(
        "--vpn-provider",
        metavar="ANBIETER",
        help="VPN-Anbieter (schaltet --vpn ein; die Liste: arr vpn providers)",
    )
    p.add_argument("--vpn-type", choices=["wireguard", "openvpn"])
    p.add_argument(
        "--vpn-ovpn",
        metavar="DATEI",
        help="eigene OpenVPN-Datei (mit --vpn-provider custom --vpn-type openvpn)",
    )
    p.add_argument(
        "--vpn-port-forwarding",
        choices=["on", "off"],
        help="Port-Weiterleitung beim Anbieter (nur wo gluetun sie kann)",
    )
    p.add_argument(
        "--domain",
        metavar="DOMAIN",
        help="Domain für die Apps, zum Beispiel media.example.com (auch eine Adresse geht)",
    )
    p.add_argument(
        "--proxy",
        choices=proxy.MODES,
        help="Reverse Proxy: caddy (von arr), newt (nur Pangolins Newt), external (ein eigener) "
        "oder none (Vorgabe: newt, wenn Newt dabei ist, sonst mit --domain caddy)",
    )
    p.add_argument(
        "--proxy-ip",
        metavar="ADRESSE",
        help="IP-Adresse des eigenen Proxys (127.0.0.1: auf diesem Server); nur ihm glauben "
        "AudioARR und Filmarr, wer der Besucher ist",
    )
    p.add_argument(
        "--proxy-tls",
        choices=["auto", "internal", "off"],
        help="Zertifikate: auto (Let's Encrypt), internal (Caddys eigene Stelle), off",
    )
    p.add_argument("--proxy-email", metavar="ADRESSE", help="E-Mail für Let's Encrypt")
    nascli.add_arguments(p)  # --nas …: the media on a NAS (the media folder is then the mount)
    p.add_argument(
        "--newt-services",
        metavar="LISTE",
        help="was Newt (Pangolin) erreichen darf, zum Beispiel jellyfin,seerr (Vorgabe: die "
        "Dienste für Leute; Newt kommt mit --packages …,newt)",
    )
    for setting in all_settings().values():  # what a service cannot start without (not secrets)
        if setting.option:
            p.add_argument(
                "--" + setting.option,
                dest="opt_" + setting.option.replace("-", "_"),
                metavar="WERT",
                help=f"{setting.label} ({setting.env})",
            )
    p.add_argument(
        "--gpu",
        choices=["auto", "none", *gpu.KINDS],
        help="Videos mit der Grafikkarte umrechnen (ohne: mit Terminal wird gefragt)",
    )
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
    p = add("update", cmd.cmd_update, "alle Container aktualisieren, oder nur AudioARR, Filmarr")
    p.add_argument(
        "services", nargs="*", metavar="App",
        help="audioarr, filmarr: nur diese App auf das neueste Release, mit Sicherung der "
             "Einstellungen und zurück zur alten Version, wenn die neue nicht läuft",
    )  # fmt: skip
    p.add_argument("--audioarr", metavar="VERSION", help="AudioARR auf diese Version stellen")
    p.add_argument("--filmarr", metavar="VERSION", help="Filmarr auf diese Version stellen")

    p = add("backup", backupcli.cmd_backup, "Einstellungen und Konfigurationen sichern")
    p.add_argument("destination", nargs="?", metavar="ORDNER")
    p.add_argument("--hot", action="store_true", help="ohne die Dienste vorher zu stoppen")
    p.add_argument(
        "--move",
        action="store_true",
        help="für den Umzug: die Dienste danach gestoppt lassen und sagen, wie es auf dem neuen "
        "Server weitergeht",
    )
    p = add(
        "restore",
        backupcli.cmd_restore,
        "eine Sicherung zurückspielen, auch auf einem neuen Server",
    )
    p.add_argument(
        "file", nargs="?", metavar="SICHERUNG",
        help="die arr-backup-….tar.gz von arr backup, oder der Ordner, in den Backrest sichert",
    )  # fmt: skip
    p.add_argument(
        "--snapshot",
        metavar="KENNUNG",
        help="bei Backrest: welche Sicherung (Vorgabe: arr fragt; latest: die neueste)",
    )
    p.add_argument(
        "--sha256",
        metavar="PRÜFSUMME",
        help="die Prüfsumme, die arr backup genannt hat: eine andere Datei nimmt arr dann nicht",
    )
    p.add_argument("--dry-run", action="store_true", help="nur zeigen, was es täte")
    p.add_argument("--no-start", action="store_true", help="nur auspacken, nichts starten")
    p.add_argument(
        "--media-dir",
        metavar="ORDNER",
        help="Medienordner auf diesem Server (Vorgabe: wie auf dem alten)",
    )
    p.add_argument(
        "--config-dir",
        metavar="ORDNER",
        help="Ordner für die Einstellungen der Dienste (Vorgabe: wie auf dem alten)",
    )
    p.add_argument("--user", help="Benutzer, dem die Dateien gehören (Vorgabe: dieselbe ID)")
    nascli.add_arguments(p)  # --nas …: another NAS than the one in the backup

    add("check-vpn", cmd.cmd_check_vpn, "wie `arr vpn check`")
    p = add("urls", cmd.cmd_urls, "die Adressen der Dienste zeigen")
    p.add_argument("--host", help="Adresse des Servers (Vorgabe: die erste des Servers)")
    add("services", cmd.cmd_services, "alle Dienste, die arr kennt")
    add("packages", cmd.cmd_packages, "alle Pakete, die arr kennt")
    p = add("add", cmd.cmd_add, "ein Paket oder einen Dienst dazunehmen")
    p.add_argument("names", nargs="+", metavar="Paket|Dienst")
    p = add("remove", cmd.cmd_remove, "ein Paket oder einen Dienst wegnehmen")
    p.add_argument("names", nargs="+", metavar="Paket|Dienst")
    p = add("config", cmd.cmd_config, "Einstellungen und Geheimnisse (.env) zentral verwalten")
    p.add_argument(
        "action",
        choices=cmd.CONFIG_ACTIONS,
        nargs="?",
        default="show",
        help="show | list | get NAME | set NAME [WERT] | unset NAME | regenerate | apply",
    )
    p.add_argument("key", nargs="?", metavar="NAME")
    p.add_argument("value", nargs="?", metavar="WERT")
    p.add_argument("--show-secrets", action="store_true", help="bei list auch Geheimnisse zeigen")

    p = add("vpn", vpn.cmd_vpn, "das VPN (gluetun) betreiben: status, check, start, stop …")
    p.add_argument(
        "action",
        choices=vpn.ACTIONS,
        metavar="Aktion",
        nargs="?",
        default="status",
        help="status (Vorgabe) | check | start | stop | restart | logs | config | set | "
        "add DIENST | remove DIENST | providers",
    )
    p.add_argument("names", nargs="*", metavar="Dienst", help="bei add und remove")
    p.add_argument("-f", "--follow", action="store_true", help="bei logs: mitlesen")
    p.add_argument("--tail", type=int, default=200, help="bei logs: so viele Zeilen")
    p.add_argument("--provider", help="bei set: VPN-Anbieter (siehe gluetun-Wiki)")
    p.add_argument(
        "--type", choices=["wireguard", "openvpn"], help="bei set: WireGuard oder OpenVPN"
    )
    p.add_argument("--countries", help='bei set: Länder, getrennt mit Komma ("" für alle)')
    p.add_argument("--port-forwarding", choices=["on", "off"], help="bei set")
    p.add_argument(
        "--ovpn", metavar="DATEI", help="bei set: eigene OpenVPN-Datei (Anbieter custom)"
    )
    p.add_argument(
        "--services",
        help="bei set: Dienste im Tunnel, zum Beispiel qbittorrent,prowlarr, oder all für alles",
    )
    p.add_argument(
        "--no-apply", action="store_true", help="bei set, add, remove: nur schreiben, nicht starten"
    )

    p = add(
        "proxy",
        proxycli.cmd_proxy,
        "Domain und Reverse Proxy: status, setup, set, add, remove, snippet, check",
    )
    p.add_argument(
        "action",
        choices=proxycli.ACTIONS,
        metavar="Aktion",
        nargs="?",
        default="status",
        help="status (Vorgabe) | setup (fragt) | set | add DIENST | remove DIENST | "
        "snippet [nginx|caddy] | check",
    )
    p.add_argument("names", nargs="*", metavar="Dienst")
    p.add_argument("--domain", help="bei set: die Domain (arr bildet jellyfin.<Domain> usw.)")
    p.add_argument("--mode", choices=proxy.MODES, help="bei set: wer der Proxy ist")
    p.add_argument(
        "--ip",
        metavar="ADRESSE",
        help="bei set: IP-Adresse des eigenen Proxys, 127.0.0.1 auf diesem Server "
        '("" zum Entfernen)',
    )
    p.add_argument(
        "--tls", choices=["auto", "internal", "off"], help="bei set: Zertifikate (nur Caddy)"
    )
    p.add_argument("--email", help='bei set: E-Mail für Let\'s Encrypt ("" zum Entfernen)')
    p.add_argument(
        "--host",
        action="append",
        metavar="DIENST=NAME",
        help="bei set und add: einen anderen Namen für einen Dienst (jellyfin=kino.example.com)",
    )
    p.add_argument(
        "--target",
        metavar="ADRESSE",
        help="bei snippet: unter dieser Adresse erreicht dein Proxy diesen Server (127.0.0.1)",
    )
    p.add_argument(
        "--no-apply", action="store_true", help="bei setup, set, add, remove: nur schreiben"
    )

    p = add(
        "nas",
        nascli.cmd_nas,
        "ein NAS (NFS oder SMB) als Medienordner einbinden: setup, status, check, mount, remove",
    )
    p.add_argument(
        "action",
        choices=nascli.ACTIONS,
        metavar="Aktion",
        nargs="?",
        default=None,
        help="setup (der Assistent) | status | check | mount | remove; ohne Angabe: status, "
        "wenn schon eingerichtet, sonst der Assistent",
    )
    nascli.add_arguments(p)
    p.add_argument("--mount", metavar="ORDNER", help="bei setup: wohin (Vorgabe: der Medienordner)")
    p.add_argument("--puid", type=int, help="bei setup und check: Benutzer-ID der Dienste")
    p.add_argument("--pgid", type=int, help="bei setup und check: Gruppen-ID der Dienste")

    p = add("newt", newtcli.cmd_newt, "Pangolin (Newt): was Newt erreichen darf")
    p.add_argument(
        "action",
        choices=newtcli.ACTIONS,
        metavar="Aktion",
        nargs="?",
        default="status",
        help="status (Vorgabe) | allow DIENST | deny DIENST",
    )
    p.add_argument("names", nargs="*", metavar="Dienst")
    p.add_argument("--no-apply", action="store_true", help="bei allow und deny: nur schreiben")

    p = add("gpu", gpucli.cmd_gpu, "Videos mit der Grafikkarte umrechnen (Jellyfin, Tdarr)")
    p.add_argument(
        "action",
        choices=gpucli.ACTIONS,
        metavar="Aktion",
        nargs="?",
        default="status",
        help="status (Vorgabe) | on [intel|amd|nvidia] | off",
    )
    p.add_argument("kind", nargs="?", choices=gpu.KINDS, metavar="Karte")
    p.add_argument("--no-apply", action="store_true", help="bei on und off: nur schreiben")

    p = add("docker", dockercli.cmd_docker, "was die Dienste mit Docker dürfen (Socket-Proxy)")
    p.add_argument(
        "action",
        choices=dockercli.ACTIONS,
        metavar="Aktion",
        nargs="?",
        default="status",
        help="status (Vorgabe) | full DIENST (alles erlauben) | limited DIENST (nur das Nötige)",
    )
    p.add_argument("names", nargs="*", metavar="Dienst")
    p.add_argument("--no-apply", action="store_true", help="bei full und limited: nur schreiben")

    p = add(
        "updater",
        updatercli.cmd_updater,
        "der Update-Knopf in AudioARR und Filmarr: status, on, off",
    )
    p.add_argument(
        "action",
        choices=updatercli.ACTIONS,
        metavar="Aktion",
        nargs="?",
        default="status",
        help="status (Vorgabe) | on | off | run (das ruft systemd auf)",
    )

    p = add(
        "pair",
        paircli.cmd_pair,
        "zwei Server mit denselben Diensten, der zweite springt von selbst ein: setup, join, "
        "status, switch, code, leave",
    )
    paircli.add_arguments(p)

    p = add(
        "backrest",
        backrestcli.cmd_backrest,
        "die nächtlichen Sicherungen mit Backrest: status, copy, accept",
    )
    p.add_argument(
        "action",
        choices=backrestcli.ACTIONS,
        metavar="Aktion",
        nargs="?",
        default="status",
        help="status (Vorgabe) | copy (die Kopie der Einstellungen jetzt erneuern) | accept (die "
        "Platte, die jetzt eingehängt ist, ist die richtige) | run (das ruft systemd auf)",
    )

    p = add("custom", custom.cmd_custom, "eigene Dienste in compose.custom.yaml")
    p.add_argument("action", choices=custom.ACTIONS, nargs="?", default="list",
                   help="list | edit | example [NAME]")  # fmt: skip
    p.add_argument("name", nargs="?", metavar="NAME")

    p = add(
        "connect",
        cmd.cmd_connect,
        "Dienste einrichten (Konten, Bibliotheken) und miteinander verbinden: Radarr, Sonarr, "
        "Prowlarr, Download-Clients, Jellyfin, Audiobookshelf, Seerr, Bazarr, AudioARR, Filmarr",
    )
    p.add_argument(
        "services", nargs="*", metavar="Dienst",
        help="nur Verbindungen dieser Dienste: einer = alles, was ihn betrifft, mehrere = nur "
             "die zwischen ihnen (arr connect qbittorrent radarr)",
    )  # fmt: skip
    p.add_argument(
        "--in", dest="into", action="append", metavar="DIENST",
        help="nur in diesen Dienst eintragen: arr connect qbittorrent --in radarr "
             "trägt qBittorrent nur in Radarr ein",
    )  # fmt: skip
    p.add_argument(
        "--list", action="store_true",
        help="alle Verbindungen mit Stand zeigen (nichts ändern), dazu die Adressen "
             "zum Eintragen von Hand",
    )  # fmt: skip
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
    p.add_argument("--qbittorrent-user", metavar="NAME", help="oder $ARR_QBITTORRENT_USER")
    for name, title in cmd.CONNECT_SECRETS.items():
        # Any other value is only taken to say why arr does not want it there.
        p.add_argument(
            f"--{name.replace('_', '-')}", nargs="?", const="-", metavar="-",
            help=f"{title}: arr fragt danach (ohne Terminal: Standardeingabe), oder "
                 f"$ARR_{name.upper()}",
        )  # fmt: skip
    p.add_argument("--abs-url", help="Adresse von Audiobookshelf für AudioARR")
    p.add_argument("--url", action="append", metavar="DIENST=ADRESSE",
                   help="Adresse eines Dienstes, wie die Apps ihn erreichen")  # fmt: skip
    p.add_argument("--dir", action="append", metavar="DIENST=ORDNER",
                   help="Konfigurationsordner eines Dienstes, wenn er abweicht")  # fmt: skip
    p.add_argument("--only", choices=["audioarr", "filmarr"], help="nur diese App")
    p.add_argument(
        "--force", action="store_true",
        help="in AudioARR und Filmarr Eingetragenes überschreiben; in den anderen Diensten nur "
             "dazu eintragen: den Stammordner von arr neben deinem, eine ausgeschaltete "
             "Anmeldung von arr, eine gelöschte Bibliothek",
    )  # fmt: skip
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
    home = Home.locate(args.home or "")
    if not getattr(args, "func", None):
        # Without a command: the screen if there is a terminal and an installation, else help.
        if not (home.installed() and sys.stdin.isatty() and sys.stdout.isatty()):
            parser.print_help()
            return 0
        args.func = tui.cmd_tui
    console = Console(assume_yes=bool(args.yes))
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
