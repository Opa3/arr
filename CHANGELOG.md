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
