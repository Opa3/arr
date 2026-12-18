# arr

Hörbücher, Filme und Serien auf einem eigenen Server: **ein Installer, ein Befehl.** `arr` richtet
die Dienste (Audiobookshelf, Radarr, Sonarr, Jellyfin, Prowlarr, qBittorrent und mehr) als
Docker-Container ein, erzeugt die Konfiguration, startet, stoppt und aktualisiert alles. Dazu kommen
ein VPN (gluetun), eine zentrale Verwaltung aller Einstellungen und Geheimnisse und eigene Dienste
in einer eigenen Datei. Gedacht wie [YAMS](https://yams.media).

Läuft auf Linux mit Python 3.9 oder neuer; fehlt Docker, installiert `install.sh` es für Debian,
Ubuntu, Raspberry Pi OS, Fedora, RHEL, CentOS, Rocky, AlmaLinux, Arch Linux und openSUSE (und was
darauf aufbaut). Die Oberfläche und die Anleitung sind auf Deutsch.

**AudioARR und Filmarr** sind zwei eigene Apps des Autors für Hörbücher, Filme und Serien. Ihre
Images sind privat. Wer Zugang hat, wählt die Pakete `audioarr` und `filmarr`; `arr` trägt dann
auch die API-Keys der anderen Dienste dort ein. Alles andere funktioniert ohne sie und ohne
Anmeldung.

```bash
curl -fsSL https://raw.githubusercontent.com/Opa3/arr/main/get.sh | sudo bash   # ein Befehl
arr                                # danach: die Oberfläche (oder arr start | stop | update | …)
```

`arr` ohne Befehl öffnet im Terminal eine Übersicht: alle Dienste mit Zustand, **CPU und RAM**,
starten, stoppen, neu starten, Logs lesen, Pakete dazunehmen (zum Beispiel ein zweites Radarr und
Sonarr für 4K). Dafür braucht `arr` nichts außer Python: die Oberfläche nutzt `curses` aus der
Standardbibliothek.

Der Installer fragt, was installiert werden soll und wohin (Vorschläge `/opt/arr` und
`/srv/media`). Wer das Skript vorher lesen will (empfohlen), holt das Repository und startet es
selbst:

```bash
git clone https://github.com/Opa3/arr.git /opt/arr-cli && sudo /opt/arr-cli/install.sh
```

## Pakete

| Paket | Dienste |
|---|---|
| `audiobooks` | Audiobookshelf, Prowlarr, qBittorrent |
| `movies` | Radarr, Jellyfin, Bazarr, Prowlarr, qBittorrent |
| `series` | Sonarr, Jellyfin, Bazarr, Prowlarr, qBittorrent |
| `movies4k` | Radarr 4K: ein zweites Radarr nur für 4K (braucht `movies`) |
| `series4k` | Sonarr 4K: ein zweites Sonarr nur für 4K (braucht `series`) |
| `requests` | Seerr (braucht `movies` oder `series`) |
| `audioarr` | AudioARR (privates Image; braucht `audiobooks`) |
| `filmarr` | Filmarr (privates Image; braucht `movies` oder `series`) |
| `usenet` | SABnzbd |
| `vpn` | gluetun: qBittorrent, Prowlarr und Mousehole laufen im VPN; welche Dienste noch (bis hin zu allen), wählst du bei der Installation oder mit `arr vpn` und `v` in der Oberfläche |
| `mam` | Mousehole: hält die Adresse bei MyAnonamouse aktuell (braucht `audiobooks`) |
| `websearch` | SearXNG für die KI-Hilfen von AudioARR (braucht `audioarr`) |
| `proxy` | Caddy: die Apps unter eigenen Namen mit HTTPS (braucht eine Domain, Ports 80 und 443) |
| `newt` | Newt: verbindet den Server mit deinem Pangolin, ohne offene Ports; erreicht nur die Dienste, die du freigibst (`arr newt`) |
| `flaresolverr` | FlareSolverr: löst Cloudflare-Prüfungen für Indexer in Prowlarr |
| `qui` | qui: eine zweite Oberfläche für qBittorrent |
| `homarr` | Homarr: Startseite mit Kacheln für alle Dienste |
| `dockhand`, `beszel`, `autoheal`, `watchtower` | Dockhand (Container im Browser), Beszel-Agent (meldet den Server an einen Hub), Autoheal (startet kranke Container neu), Watchtower (lädt nachts neue Images, außer für AudioARR, Filmarr und gluetun). **Diese vier bekommen den Docker-Zugang**, siehe die [Anleitung](docs/anleitung.md#zusatzdienste) |

Ohne Fragen: `sudo ./install.sh -y --packages audiobooks,movies,requests --media-dir /srv/media`.

## Befehle

`tui` (auch: `arr` allein), `install`, `start`, `stop`, `restart`, `status`, `logs`, `pull`,
`update`, `add`, `remove`, `config`, `connect`, `credentials`, `backup`, `urls`, `destroy`,
`self-update`, dazu fünf, die etwas verwalten:

- `arr vpn status | check | start | stop | restart | logs | config | set | add | remove | providers`:
  das VPN betreiben, die aktuelle Einstellung von gluetun sehen und wählen, welche Dienste durch das
  VPN laufen (`arr vpn add radarr`, `arr vpn set --services all`)
- `arr proxy status | set | add | remove | snippet | check`: Domain und Reverse Proxy (Caddy von
  `arr` oder dein eigener)
- `arr config list | get | set | unset | apply`: alle Einstellungen und Geheimnisse an einem Ort
  (`.env`), Geheimnisse nie in der Befehlszeile
- `arr newt status | allow | deny`: was Newt (Pangolin) erreichen darf; vorgegeben nur die Dienste für
  Leute, in einem eigenen Docker-Netz
- `arr custom list | edit | example`: eigene Dienste in `compose.custom.yaml`

`arr --help` zeigt sie mit Beispielen.

## Weiter

- [Anleitung](docs/anleitung.md): installieren, Pakete, VPN und MyAnonamouse, Domain und Reverse
  Proxy, Einstellungen und
  Geheimnisse, eigene Dienste, was nach der Installation von Hand bleibt, aktualisieren, sichern,
  Fehlersuche
- [Dienste verbinden](docs/verbinden.md): für AudioARR und Filmarr: woher `arr` die Schlüssel
  nimmt, und wie du ein vorhandenes YAMS anbindest (`arr connect --config-root /opt/yams/config`)
- [Entwicklung](docs/entwicklung.md): Aufbau, Tests, was noch nicht an einem echten Server lief

## Stand

Gebaut und getestet gegen Nachbauten der Apps und `docker compose config` für jede
Paket-Kombination (Python 3.9 bis 3.13). **Noch nicht an einem echten Server probiert**: das ist
der Probebetrieb. Nicht enthalten: die Verknüpfung der Dienste untereinander (Radarr und Sonarr mit
Prowlarr und qBittorrent), Jellyfins Einrichtungsassistent, Audiobookshelfs Root-Konto.

MIT-Lizenz, siehe [LICENSE](LICENSE).
