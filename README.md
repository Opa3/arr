# arr

Hörbücher, Filme und Serien auf einem eigenen Server: **ein Installer, ein Befehl.** `arr` richtet
die Dienste (Audiobookshelf, Radarr, Sonarr, Jellyfin, Prowlarr, qBittorrent und mehr) als
Docker-Container ein, erzeugt die Konfiguration, startet, stoppt und aktualisiert alles. Dazu kommen
ein VPN (gluetun), eine zentrale Verwaltung aller Einstellungen und Geheimnisse und eigene Dienste
in einer eigenen Datei. Gedacht wie [YAMS](https://yams.media).

Läuft auf Linux mit Python 3.9 oder neuer; fehlt Docker, installiert `install.sh` es für Debian,
Ubuntu, Raspberry Pi OS, Fedora, RHEL, CentOS, Rocky, AlmaLinux, Arch Linux und openSUSE (und was
darauf aufbaut). Die Oberfläche und die Anleitung sind auf Deutsch.

Nach der Installation ist alles eingerichtet: Jellyfin, Audiobookshelf und Seerr haben einen Admin und
ihre Bibliotheken, die anderen Dienste eine Anmeldung, und alle kennen einander. Die Passwörter zeigt
`arr credentials`. Von Hand bleiben die Indexer in Prowlarr und dein Geschmack bei der Qualität.

**AudioARR und Filmarr** sind zwei eigene Apps des Autors für Hörbücher, Filme und Serien. Wer sie
haben will, wählt die Pakete `audioarr` und `filmarr`; `arr` trägt dann auch die API-Keys der
anderen Dienste dort ein. Alles andere funktioniert ohne sie. Ein Konto oder ein Token braucht es
für nichts davon.

```bash
curl -fsSL https://raw.githubusercontent.com/Opa3/arr/main/get.sh | sudo bash   # ein Befehl
arr                                # danach: die Oberfläche (oder arr start | stop | update | …)
```

`arr` ohne Befehl öffnet im Terminal eine Übersicht: alle Dienste mit Zustand, **CPU und RAM**,
starten, stoppen, neu starten, Logs lesen, Pakete mit der Leertaste an- und abwählen (zum Beispiel
ein zweites Radarr und Sonarr für 4K) und dabei sehen, wie weit es ist. Dafür braucht `arr` nichts außer Python: die Oberfläche nutzt `curses` aus der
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
| `audioarr` | AudioARR (braucht `audiobooks`) |
| `filmarr` | Filmarr (braucht `movies` oder `series`) |
| `tdarr` | Tdarr: rechnet Filme und Serien im Hintergrund in ein kleineres Format um (braucht `movies` oder `series`, [mehr](docs/grafikkarte.md)) |
| `usenet` | SABnzbd |
| `vpn` | gluetun: qBittorrent, Prowlarr und Mousehole laufen im VPN; welche Dienste noch (bis hin zu allen), wählst du bei der Installation oder mit `arr vpn` und `v` in der Oberfläche |
| `mam` | Mousehole: hält die Adresse bei MyAnonamouse aktuell (braucht `audiobooks`) |
| `websearch` | SearXNG für die KI-Hilfen von AudioARR (braucht `audioarr`) |
| `proxy` | Caddy: die Apps unter eigenen Namen mit HTTPS (braucht eine Domain, Ports 80 und 443) |
| `newt` | Newt: verbindet den Server mit deinem Pangolin, ohne offene Ports; erreicht nur die Dienste, die du freigibst (`arr newt`) |
| `flaresolverr` | FlareSolverr: löst Cloudflare-Prüfungen für Indexer in Prowlarr |
| `qui` | qui: eine zweite Oberfläche für qBittorrent |
| `backup` | Backrest: sichert alle Einstellungen jede Nacht im laufenden Betrieb, verschlüsselt, auf eine andere Platte, ein NAS oder in die Cloud ([mehr](docs/anleitung.md#jede-nacht-von-selbst-backrest)) |
| `unpackerr` | Unpackerr: entpackt Filme und Serien, die als RAR-Archiv im Torrent stecken (braucht `movies` oder `series`) |
| `recyclarr` | Recyclarr: Qualitätsprofile der TRaSH-Guides für Radarr und Sonarr (braucht `movies` oder `series`; unnötig, wenn Filmarr die Qualität regelt) |
| `homarr` | Homarr: Startseite mit Kacheln für alle Dienste |
| `dockhand`, `beszel`, `autoheal`, `watchtower` | Dockhand (Container im Browser), Beszel-Agent (meldet den Server an einen Hub), Autoheal (startet kranke Container neu), Watchtower (lädt nachts neue Images, außer für AudioARR, Filmarr, gluetun und diese vier). Mit Docker sprechen sie nur über einen Socket-Proxy, der für jeden nur das Nötige durchlässt, siehe die [Anleitung](docs/anleitung.md#docker-zugang) |

Ohne Fragen: `sudo ./install.sh -y --packages audiobooks,movies,requests --media-dir /srv/media`.

## Befehle

`tui` (auch: `arr` allein), `install`, `start`, `stop`, `restart`, `status`, `logs`, `pull`,
`update`, `add`, `remove`, `config`, `connect`, `credentials`, `backup`, `restore`, `urls`, `destroy`,
`self-update`, dazu einige, die mehr können:

- `arr backup ORDNER --move` und `arr restore DATEI`: auf einen neuen Server
  [umziehen](docs/anleitung.md#auf-einen-neuen-server-umziehen), mit allen Einstellungen, Zugängen und
  dem NAS; `arr restore` nimmt auch den Ordner, in den Backrest sichert
- `arr backrest status | accept`: wie es um die nächtlichen Sicherungen steht (Paket `backup`)
- `arr vpn status | check | start | stop | restart | logs | config | set | add | remove | providers`:
  das VPN betreiben, die aktuelle Einstellung von gluetun sehen und wählen, welche Dienste durch das
  VPN laufen (`arr vpn add radarr`, `arr vpn set --services all`)
- `arr proxy status | setup | set | add | remove | snippet | check`: Domain und Reverse Proxy (Caddy
  von `arr`, dein eigener unter seiner IP-Adresse oder nur Newt)
- `arr nas setup | status | check | mount | remove`: ein NAS (NFS oder SMB) als Medienordner
  einbinden, mit einem Assistenten; `arr install` fragt es auch
- `arr config list | get | set | unset | apply`: alle Einstellungen und Geheimnisse an einem Ort
  (`.env`), Geheimnisse nie in der Befehlszeile
- `arr newt status | allow | deny`: was Newt (Pangolin) erreichen darf; vorgegeben nur die Dienste für
  Leute, in einem eigenen Docker-Netz
- `arr pair setup | join | status | switch | code | leave`: [zwei Server](docs/zwei-server.md) mit
  denselben Diensten und einem gemeinsamen NAS; fällt einer aus, übernimmt der andere von selbst
- `arr updater status | on | off`: AudioARR und Filmarr aus der App heraus aktualisieren, mit
  Sicherung und Rückweg, ohne ihnen Docker-Zugang zu geben; `arr update audioarr` macht dasselbe
  von Hand
- `arr gpu status | on | off`: Jellyfin und Tdarr rechnen Videos mit der [Grafikkarte](docs/grafikkarte.md)
  um (Intel, AMD, NVIDIA)
- `arr custom list | edit | example`: eigene Dienste in `compose.custom.yaml`

`arr --help` zeigt sie mit Beispielen.

## Weiter

- [Anleitung](docs/anleitung.md): installieren (auch mit den Medien auf einem NAS), Pakete, VPN und
  MyAnonamouse, Domain und Reverse Proxy, Einstellungen und
  Geheimnisse, eigene Dienste, was nach der Installation von Hand bleibt, aktualisieren, sichern, auf einen
  neuen Server umziehen, Fehlersuche
- [Zwei Server](docs/zwei-server.md): einer springt ein, wenn der andere ausfällt; einrichten, wechseln,
  Pangolin mit zwei Zielen, was dabei verloren gehen kann
- [Dienste verbinden](docs/verbinden.md): `arr connect` trägt die Dienste ineinander ein (Radarr,
  Sonarr, Prowlarr, Download-Clients, Bazarr, Seerr, FlareSolverr, Unpackerr, Recyclarr) und in
  AudioARR und Filmarr;
  dazu die Konten und Bibliotheken in Jellyfin, Audiobookshelf und Seerr;
  alle oder einzelne (`arr connect radarr`, `arr connect qbittorrent --in radarr`), die Adressen für
  das, was von Hand bleibt (`arr connect --list`, in der Oberfläche `c`), und wie du ein vorhandenes
  YAMS anbindest (`arr connect --config-root /opt/yams/config`)
- [Entwicklung](docs/entwicklung.md): Aufbau, Tests, was mit echten Diensten lief und was noch nicht

## Stand

Automatisch getestet gegen Nachbauten der Apps und mit `docker compose config` für jede
Paket-Kombination (Python 3.9 bis 3.13). Dazu einmal von Hand mit den echten Diensten in Docker
durchgespielt: Installation, Verbindungen, VPN, Sicherung, Umzug auf einen zweiten Server, Update, zwei
Server, von denen einer ausfällt.
**Noch nicht probiert** sind ein echter Download bis in die Bibliothek, ein echter VPN-Anbieter, ein
echtes NAS und ein echtes Zertifikat; die ganze Liste steht in [Entwicklung](docs/entwicklung.md).
Nicht enthalten: Indexer in Prowlarr, die trägst du selbst ein.

MIT-Lizenz, siehe [LICENSE](LICENSE).
