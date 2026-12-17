# Änderungen

Das Format folgt [Keep a Changelog](https://keepachangelog.com/de/1.1.0/).

## [Unveröffentlicht]

### Neu

- `arr install`: Pakete wählen (`audiobooks`, `movies`, `series`, `requests`, `usenet`, `vpn`,
  `websearch`), `compose.yaml` und `.env` erzeugen, Ordner anlegen, starten.
- Befehle `start`, `stop`, `restart`, `status`, `logs`, `pull`, `update`, `add`, `remove`, `config`,
  `backup`, `check-vpn`, `destroy`, `urls`, `services`, `packages`, `credentials`, `self-update`.
- `arr connect`: API-Keys von Radarr, Sonarr, Prowlarr, SABnzbd, Bazarr, Seerr und Jellyfin aus den
  Konfigurationsdateien lesen und in AudioARR und Filmarr eintragen; Ersteinrichtung der beiden
  Apps; die Apps untereinander verbinden. Auch für ein vorhandenes System wie YAMS.
- `install.sh` richtet den Befehl `arr` ein und installiert auf Wunsch Docker.
- VPN über gluetun für qBittorrent und Prowlarr.
- `get.sh`: ein Befehl, der `arr` holt und die Einrichtung startet (`curl … | sudo bash`); holt
  auch ein privates Repository mit `GITHUB_TOKEN`.
- `arr install` fragt nach dem Ordner von `arr` und dem Medienordner (mit Vorschlägen, Hinweis zum
  freien Platz und einer Zusammenfassung vor dem Schreiben); ein anderer Ordner als `/opt/arr` wird
  in `/etc/arr/home` gemerkt. Die Anmeldung bei `ghcr.io` fragt GitHub-Name und Token (ohne Echo)
  oder liest `ARR_GHCR_USER` und `ARR_GHCR_TOKEN`.
- `arr vpn status | check | start | stop | restart | logs | config | set`; `arr vpn config` zeigt
  die Einstellung von gluetun und vergleicht sie mit dem laufenden Container.
- `arr config list | get | set | unset | apply`: Einstellungen und Geheimnisse zentral in `.env`;
  Geheimnisse werden ohne Echo oder über die Standardeingabe gesetzt und nie angezeigt.
- Paket `mam` mit [Mousehole](https://hub.docker.com/r/tmmrtn/mousehole) für MyAnonamouse, im VPN-Tunnel.
- `arr custom list | edit | example`: eigene Dienste in `compose.custom.yaml`; `arr start` & Co.
  kennen ihre Namen.
- `arr self-update` nutzt `GITHUB_TOKEN` für ein privates Repository.

- `install.sh` erkennt das Betriebssystem und installiert Docker mit dem Compose-Plugin, wo es
  fehlt: Debian, Ubuntu, Raspberry Pi OS, Linux Mint und Verwandte, Fedora, RHEL, CentOS, Rocky und
  AlmaLinux mit dem offiziellen Skript von get.docker.com, Arch Linux und openSUSE aus den Paketen
  der Distribution; für alles andere nennt es Dockers Anleitung. Python und git kommen von `apt`,
  `dnf`, `yum`, `pacman` oder `zypper`; ein neueres `python3.x` neben einem zu alten `python3`
  wird genommen. `--dry-run` zeigt nur, was getan würde. Podman wird als „nicht Docker“ erkannt.

- VPN-Anbieter: `arr` kennt jetzt 24 Anbieter von gluetun (Proton VPN, Mullvad, NordVPN, PIA,
  Surfshark, Windscribe, IVPN, AirVPN und weitere) samt ihren Zugangsdaten. `arr install` zeigt eine
  Liste und fragt genau das, was der gewählte Anbieter braucht (zum Beispiel bei Mullvad Schlüssel
  und Adresse, bei Windscribe dazu den Preshared Key), mit dem Hinweis, wo man es findet. Anbieter
  `custom`: eigener WireGuard-Server oder eigene `.ovpn`-Datei (`--vpn-ovpn`). Ein Anbieter, der
  nicht in der Liste steht, geht weiter. `arr vpn providers` listet sie. Beim Wechsel des
  Anbieters (`arr vpn set --provider`) werden die Zugangsdaten des alten entfernt. Port-Weiterleitung
  gibt es für Proton VPN, PIA, Perfect Privacy und PrivateVPN (`--vpn-port-forwarding`), samt
  `PORT_FORWARD_ONLY` und dem `+pmp` bei Proton mit OpenVPN. `arr start` und `arr vpn start` prüfen
  vorher, ob die Zugangsdaten zum Anbieter passen.

### Geändert

- AudioARR und Filmarr sind Pakete für sich (`audioarr`, `filmarr`). Ihre Images sind privat; die
  Pakete `audiobooks`, `movies` und `series` laufen ohne sie und ohne Anmeldung bei `ghcr.io`.
  `websearch` braucht jetzt `audioarr`. Eine `arr.json` aus der Zeit davor wird beim Lesen
  ergänzt, damit nichts verschwindet. `arr connect` sagt, wenn keine der beiden Apps da ist,
  dass es nichts zu verbinden gibt.
- `arr install` ohne Terminal braucht den VPN-Anbieter ausdrücklich (`--vpn-provider` oder
  `ARR_VPN_PROVIDER`); vorher nahm es stillschweigend `protonvpn`. `--vpn-provider` schaltet
  `--vpn` mit ein. In `compose.yaml` ist nur noch der WireGuard-Schlüssel Pflicht; ob die
  OpenVPN-Zugangsdaten reichen, prüft `arr` selbst (manche Anbieter brauchen keinen Benutzer oder
  kein Passwort).
- Fehlt die Zeitzone auf dem Server, nimmt `arr` UTC (vorher Europe/Berlin).
- Die Abschlussmeldung von `arr install` und `arr remove` nennt nur, was zur Auswahl passt;
  `arr remove` nennt bei Abhängigkeiten, was mit entfernt werden muss.
- CI läuft nur auf GitHub-Runnern (das Repository ist öffentlich).
- Neue Installationen starten mit AudioARR 0.14.0 und Filmarr 0.5.0 (vorher 0.13.0 und 0.4.0).
