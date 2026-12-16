# arr

Hörbücher, Filme und Serien auf einem Server: **ein Installer, ein Befehl.** `arr` richtet die
Dienste als Docker-Container ein, erzeugt die Konfiguration, startet, stoppt und aktualisiert alles
und trägt die API-Keys der Dienste in [AudioARR](https://github.com/Opa3/AudioARR) und
[Filmarr](https://github.com/Opa3/Filmarr) ein. Gedacht wie [YAMS](https://yams.media), aber mit
AudioARR und Filmarr als Teil des Ganzen.

```bash
curl -fsSL https://raw.githubusercontent.com/Opa3/arr/main/get.sh | sudo bash   # ein Befehl
arr status                         # danach: arr start | stop | update | pull | …
```

Der Installer fragt, was installiert werden soll und wohin (Vorschläge `/opt/arr` und
`/srv/media`). Solange das Repository privat ist, geht die Adresse oben nicht; dann:

```bash
git clone https://github.com/Opa3/arr.git /opt/arr-cli && sudo /opt/arr-cli/install.sh
```

## Pakete

| Paket | Dienste |
|---|---|
| `audiobooks` | Audiobookshelf, AudioARR, Prowlarr, qBittorrent |
| `movies` | Radarr, Jellyfin, Bazarr, Filmarr, Prowlarr, qBittorrent |
| `series` | Sonarr, Jellyfin, Bazarr, Filmarr, Prowlarr, qBittorrent |
| `requests` | Seerr (braucht `movies` oder `series`) |
| `usenet` | SABnzbd |
| `vpn` | gluetun: qBittorrent, Prowlarr und Mousehole laufen im VPN |
| `mam` | Mousehole: hält die Adresse bei MyAnonamouse aktuell (braucht `audiobooks`) |
| `websearch` | SearXNG für die KI-Hilfen von AudioARR |

Ohne Fragen: `sudo ./install.sh -y --packages audiobooks,movies,requests --media-dir /srv/media`.

## Befehle

`install`, `start`, `stop`, `restart`, `status`, `logs`, `pull`, `update`, `add`, `remove`,
`config`, `connect`, `credentials`, `backup`, `urls`, `destroy`, `self-update`, dazu drei, die
etwas verwalten:

- `arr vpn status | check | start | stop | restart | logs | config | set`: das VPN betreiben und
  die aktuelle Einstellung von gluetun sehen
- `arr config list | get | set | unset | apply`: alle Einstellungen und Geheimnisse an einem Ort
  (`.env`), Geheimnisse nie in der Befehlszeile
- `arr custom list | edit | example`: eigene Dienste in `compose.custom.yaml`

`arr --help` zeigt sie mit Beispielen.

## Weiter

- [Anleitung](docs/anleitung.md): installieren, Pakete, VPN und MyAnonamouse, Einstellungen und
  Geheimnisse, eigene Dienste, was nach der Installation von Hand bleibt, aktualisieren, sichern,
  Fehlersuche
- [Dienste verbinden](docs/verbinden.md): woher `arr` die Schlüssel nimmt, und wie du ein
  vorhandenes YAMS anbindest (`arr connect --config-root /opt/yams/config`)
- [Entwicklung](docs/entwicklung.md): Aufbau, Tests, was noch nicht an einem echten Server lief

## Stand

Gebaut und getestet gegen Nachbauten der Apps und `docker compose config` für jede
Paket-Kombination (Python 3.9 bis 3.13). **Noch nicht an einem echten Server probiert**: das ist
der Probebetrieb. Nicht enthalten: die Verknüpfung der Dienste untereinander (Radarr und Sonarr mit
Prowlarr und qBittorrent), Jellyfins Einrichtungsassistent, Audiobookshelfs Root-Konto.

MIT-Lizenz, siehe [LICENSE](LICENSE).
