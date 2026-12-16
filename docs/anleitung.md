# Anleitung: arr einrichten und betreiben

`arr` richtet auf einem Linux-Server in einem Rutsch ein, was man für Hörbücher, Filme und Serien
braucht: die Dienste laufen als Docker-Container, die Dateien dafür schreibt `arr` selbst, und
AudioARR und Filmarr bekommen die API-Keys der anderen Dienste eingetragen, ohne dass du sie
abtippst. Das Vorbild ist [YAMS](https://yams.media): ein Installer und ein Befehl, der alles
starten, stoppen und aktualisieren kann.

Diese Anleitung geht von vorn nach hinten durch: [Voraussetzungen](#1-voraussetzungen),
[Installieren](#2-installieren), [Pakete und Dienste](#3-pakete-und-dienste),
[Befehle](#4-befehle), [VPN](#5-vpn), [was von Hand bleibt](#6-nach-der-installation-was-von-hand-bleibt),
[eigene Container](#7-eigene-container), [Aktualisieren und Sichern](#8-aktualisieren-und-sichern),
[neben YAMS](#9-arr-neben-yams-oder-mit-einem-vorhandenen-system) und die
[Fehlersuche](#10-fehlersuche).

## 1. Voraussetzungen

- Ein Linux-Server, Debian oder Ubuntu am besten (ein LXC-Container oder eine VM geht auch). Andere
  Linux-Systeme gehen, nur das automatische Nachinstallieren von Paketen nutzt `apt`.
- Root-Rechte oder `sudo`.
- Docker mit dem Compose-Plugin (`docker compose version`). Fehlt Docker, bietet `install.sh` an,
  es mit dem offiziellen Skript von get.docker.com zu installieren.
- Python 3.9 oder neuer und `git` (bei Debian 11 und Ubuntu 22.04 oder neuer schon dabei). `arr`
  braucht sonst nichts: keine Pakete aus dem Netz, keine virtuelle Umgebung.
- Zum Laden der Images von AudioARR und Filmarr eine Anmeldung bei `ghcr.io`: die beiden Images
  liegen in einer privaten Registry. Ein GitHub-Token mit dem Recht `read:packages` reicht
  ([Token anlegen](https://github.com/settings/tokens)); `arr install` zeigt den Befehl, wenn die
  Anmeldung fehlt:
  ```bash
  echo "$GITHUB_TOKEN" | docker login ghcr.io -u <GitHub-Name> --password-stdin
  ```
- Ein Ordner für die Medien, der groß genug ist. Vorgabe: `/srv/media`. Downloads und Bibliothek
  liegen darin auf **einem** Dateisystem, damit Hardlinks beim Import funktionieren und nichts
  doppelt Platz braucht.

## 2. Installieren

Das Repository ist privat. Mit einem Zugang auschecken (SSH-Schlüssel, `gh auth login` oder ein
Token) und das Skript starten:

```bash
git clone git@github.com:Opa3/arr.git /opt/arr-cli
cd /opt/arr-cli
sudo ./install.sh
```

`install.sh` prüft Python und Docker, legt den Befehl `arr` an (`/usr/local/bin/arr`, zeigt auf
diesen Ordner) und startet `arr install`. Das fragt nach, was installiert werden soll:

```
Was soll installiert werden?
  1) [ ] audiobooks: Audiobookshelf und AudioARR, dazu Prowlarr und qBittorrent
  2) [ ] movies: Radarr, Jellyfin, Bazarr und Filmarr, dazu Prowlarr und qBittorrent
  ...
Nummern mit Komma, Enter für die Vorauswahl:
```

Ohne Fragen, zum Beispiel für ein Skript:

```bash
sudo ./install.sh -y --packages audiobooks,movies,series,requests \
     --media-dir /srv/media --user elias --tz Europe/Berlin
```

Was dabei passiert:

1. `arr` schreibt `arr.json` (was du gewählt hast), `.env` (Pfade, Versionen, Geheimnisse),
   `compose.yaml` (aus der Auswahl erzeugt) und, nur beim ersten Mal, `compose.custom.yaml`.
2. Es legt die Ordner an (`/srv/media/movies`, `books`, `downloads/torrents` …, und je einen
   Konfigurationsordner unter `/opt/arr/config`) und gibt die neuen Ordner dem Benutzer, der in
   `PUID:PGID` steht. Ordner, die es schon gibt, fasst es nicht an.
3. Es lässt Docker Compose die erzeugte Datei prüfen und lädt die Images.
4. Es startet alles, wartet, bis die Container laufen, und **trägt die API-Keys ein**: zuerst
   Admin-Zugang und API-Key für AudioARR und Filmarr (siehe [verbinden.md](verbinden.md)), dann die
   Schlüssel von Radarr, Sonarr, Prowlarr … dort hinein.
5. Am Ende stehen alle Adressen im Terminal, und was danach von Hand bleibt.

Nur Dateien schreiben und noch nicht starten: `--no-start`. Nicht verbinden: `--no-connect`.

Alles liegt unter `/opt/arr` (ändern mit `--home` oder `ARR_HOME`):

| Datei oder Ordner | Inhalt | Anfassen? |
|---|---|---|
| `arr.json` | gewählte Pakete und Dienste | nein, `arr add` und `arr remove` ändern es |
| `.env` | Pfade, Zeitzone, Versionen von AudioARR und Filmarr, VPN-Zugang, SearXNG-Schlüssel. Nur für den Besitzer lesbar (`0600`) | ja, danach `arr config regenerate` |
| `compose.yaml` | erzeugt, wird bei jedem Lauf neu geschrieben | **nein** |
| `compose.custom.yaml` | deine eigenen Container, `arr` legt sie einmal an und ändert sie nie | ja |
| `.arr-secrets.json` | Admin-Passwörter und API-Keys, die `arr` selbst angelegt hat (`0600`) | nein, `arr credentials` zeigt sie |
| `config/<dienst>/` | die Einstellungen der Dienste | über deren Weboberfläche |

Die Medien liegen im Medienordner: `movies/`, `tv/`, `books/` und `downloads/torrents/`,
`downloads/usenet/…`. In jedem Container ist er als `/data` eingehängt, in Radarr zum Beispiel
heißt der Stammordner also `/data/movies`.

## 3. Pakete und Dienste

Ein **Paket** ist, was du haben willst; es bringt die Dienste mit, die es braucht. Dienste, die
mehrere Pakete brauchen (Prowlarr, qBittorrent, Jellyfin), gibt es nur einmal.

| Paket | Dienste | Hinweis |
|---|---|---|
| `audiobooks` | Audiobookshelf, AudioARR, Prowlarr, qBittorrent | alles rund um Hörbücher |
| `movies` | Radarr, Jellyfin, Bazarr, Filmarr, Prowlarr, qBittorrent | alles rund um Filme |
| `series` | Sonarr, Jellyfin, Bazarr, Filmarr, Prowlarr, qBittorrent | alles rund um Serien |
| `requests` | Seerr | Anfragen von Leuten; braucht `movies` oder `series` |
| `usenet` | SABnzbd | zweiter Weg zum Laden, neben Torrents |
| `vpn` | gluetun | schickt qBittorrent und Prowlarr durchs VPN, siehe [VPN](#5-vpn) |
| `websearch` | SearXNG | Websuche für die KI-Hilfen von AudioARR; braucht `audiobooks` |

Einzelne Dienste weglassen: `--without filmarr` beim Installieren, später `arr remove filmarr`.
Einen einzelnen Dienst dazunehmen geht auch: `arr add sabnzbd`. `arr packages` und `arr services`
zeigen alles, was es gibt, und was davon installiert ist.

Die Adressen (`arr urls` zeigt sie mit der IP des Servers):

| Dienst | Port | Dienst | Port |
|---|---|---|---|
| AudioARR | 8585 | Prowlarr | 9696 |
| Filmarr | 8586 | qBittorrent | 8081 |
| Audiobookshelf | 13378 | SABnzbd | 8080 |
| Radarr | 7878 | Jellyfin | 8096 |
| Sonarr | 8989 | Seerr | 5055 |
| Bazarr | 6767 | SearXNG | (nur intern) |

Alle Container hängen in einem Docker-Netz `arr_network` (Vorgabe `172.29.60.0/24`, in `.env`
unter `ARR_SUBNET` änderbar) und sind dort unter ihrem Namen erreichbar: AudioARR spricht Radarr
als `http://radarr:7878` an. Die Images kommen von LinuxServer.io (`:latest`), AudioARR und
Filmarr von `ghcr.io/opa3/…` in der Version aus `.env`.

## 4. Befehle

| Befehl | Was er tut |
|---|---|
| `arr install` | einrichten, siehe oben |
| `arr start [Dienst …]` | alle oder einzelne Dienste starten |
| `arr stop [Dienst …]` | stoppen |
| `arr restart [Dienst …]` | neu starten |
| `arr status` | zeigen, was läuft |
| `arr logs [-f] [--tail N] [Dienst …]` | Logs |
| `arr pull [Dienst …]` | neue Images laden, ohne etwas umzustellen |
| `arr update [--audioarr X.Y.Z] [--filmarr X.Y.Z]` | Images laden und neu starten, auf Wunsch AudioARR und Filmarr auf eine Version stellen |
| `arr add Paket\|Dienst …` | dazunehmen, starten |
| `arr remove Paket\|Dienst …` | wegnehmen; die Einstellungen in `config/` bleiben liegen |
| `arr config [regenerate]` | Auswahl zeigen, oder die Dateien nach einer Änderung in `.env` neu schreiben |
| `arr connect …` | API-Keys in AudioARR und Filmarr eintragen, siehe [verbinden.md](verbinden.md) |
| `arr credentials [--show-keys]` | die Zugänge, die `arr` angelegt hat |
| `arr urls`, `arr services`, `arr packages` | Listen |
| `arr backup ORDNER` | alles unter `/opt/arr` als `.tar.gz` sichern |
| `arr check-vpn` | prüfen, ob qBittorrent und Prowlarr wirklich über das VPN gehen |
| `arr destroy [Dienst …]` | Container und Netz entfernen; Einstellungen und Medien bleiben |
| `arr self-update` | `arr` selbst aktualisieren (`git pull`) |

Mit `-y` beantwortet `arr` Rückfragen mit „ja“; das gilt auch für `update`, `remove` und
`destroy`, die sonst nachfragen. Jeder Befehl nimmt `--home ORDNER` für eine andere Installation.

## 5. VPN

Mit dem Paket `vpn` läuft [gluetun](https://github.com/qdm12/gluetun) als Tunnel. qBittorrent und
Prowlarr hängen im Netz dieses Containers (`network_mode: service:gluetun`): geht der Tunnel
aus, haben sie keine Verbindung, und es gibt nichts, das an ihm vorbei ins Netz geht. Ihre Ports
veröffentlicht gluetun, deshalb bleiben die Adressen gleich. Die anderen Dienste erreichen sie als
`gluetun:8081` und `gluetun:9696`; `arr connect` trägt das richtig ein.

```bash
sudo ./install.sh -y --packages audiobooks,vpn --vpn-provider protonvpn \
     --media-dir /srv/media
```

Die Zugangsdaten gehören nicht in die Befehlszeile (sie stünden in der Prozessliste). `arr` fragt im
Terminal danach, oder du gibst sie als Umgebungsvariable mit:

| Variable | Wofür |
|---|---|
| `ARR_WIREGUARD_KEY` | WireGuard: der private Schlüssel (Vorgabe, `--vpn-type wireguard`) |
| `ARR_WIREGUARD_ADDRESSES` | WireGuard: die Adresse, zum Beispiel `10.2.0.2/32` (bei manchen Anbietern leer) |
| `ARR_VPN_USER`, `ARR_VPN_PASSWORD` | OpenVPN (`--vpn-type openvpn`) |

Sie landen in `.env` (nur für den Besitzer lesbar), nie in `compose.yaml`. Welche Anbieter gluetun
kennt und was sie brauchen, steht in der [gluetun-Wiki](https://github.com/qdm12/gluetun-wiki).
Port-Weiterleitung (für Torrents oft nützlich) schaltest du in `.env` mit `VPN_PORT_FORWARDING=on`;
danach `arr config regenerate && arr start`.

`arr check-vpn` fragt eine „Wie ist meine Adresse“-Seite einmal vom Server und einmal aus den
Containern und warnt, wenn beide dieselbe Adresse sehen.

AudioARRs Anfragen an MyAnonamouse können durch denselben Tunnel gehen: gluetun hat einen
HTTP-Proxy, den die anderen Container als `http://gluetun:8888` erreichen. Ob AudioARR ihn nutzt,
stellst du in AudioARR selbst ein (der Weg über den Proxy ist von `arr` aus nicht ausprobiert).

## 6. Nach der Installation: was von Hand bleibt

`arr` richtet die Dienste ein und verbindet **AudioARR und Filmarr** mit ihnen. Was in den Diensten
selbst zu entscheiden ist (Benutzer, Indexer, Bibliotheken), macht es nicht für dich. In dieser
Reihenfolge geht es am glattesten:

1. **Audiobookshelf** (`:13378`): beim ersten Öffnen das Root-Konto anlegen, eine Bibliothek vom Typ
   „Hörbücher“ mit dem Ordner `/data/books` erstellen, dann einen API-Schlüssel des Admin-Kontos holen
   (Einstellungen → API-Schlüssel, in älteren Versionen das Token beim Benutzer). Danach:
   `arr connect --abs-token <Token>` (oder `ARR_ABS_TOKEN`); es trägt Adresse, Token und die
   Bibliothek in AudioARR ein.
2. **Prowlarr** (`:9696`): Indexer eintragen. Radarr und Sonarr unter Settings → Apps hinzufügen
   (Adressen `http://radarr:7878`, `http://sonarr:8989`, Prowlarr selbst als `http://prowlarr:9696`;
   bei VPN heißt Prowlarr `http://gluetun:9696`). Danach `arr connect`, damit Prowlarr auch in
   AudioARR und Filmarr steht.
3. **qBittorrent**: `arr` legt beim ersten Start den Zugang „arr“ mit zufälligem Passwort an und
   setzt den Download-Ordner auf `/data/downloads/torrents` (`arr credentials` zeigt das Passwort).
   In Radarr und Sonarr unter Settings → Download Clients qBittorrent eintragen
   (`http://qbittorrent:8081`, bei VPN `http://gluetun:8081`), Kategorien `radarr` und `tv-sonarr`.
   AudioARR nimmt die Kategorie `audioarr`; die Kategorien nicht mischen.
4. **Radarr, Sonarr**: Stammordner `/data/movies` und `/data/tv`.
5. **Jellyfin** (`:8096`): Einrichtungsassistent, Bibliotheken auf `/data/movies` und `/data/tv`.
   Für Filmarr unter Dashboard → API-Schlüssel einen Schlüssel „Filmarr“ anlegen; `arr connect`
   liest ihn aus Jellyfins Datenbank.
6. **Seerr** (`:5055`): mit Jellyfin verbinden, dann Radarr und Sonarr eintragen. Seerr schreibt
   seinen API-Key erst nach dieser Einrichtung; `arr connect` holt ihn dann nach.
7. **Anmeldung** in AudioARR und Filmarr (zum Beispiel Keycloak) stellst du in deren Einstellungen
   ein. Das ist nicht Sache von `arr`.

Immer wenn ein Dienst einen neuen Schlüssel bekommen hat, `arr connect` noch einmal laufen lassen:
es ergänzt, was fehlt, und ändert nichts, was schon eingetragen ist.

Die neuen Funktionen von AudioARR und Filmarr (Gesamtübersicht, KI, Qualitätsregeln …) sind dort
ab Werk aus. `arr` schaltet keine davon ein.

## 7. Eigene Container

Alles, was `arr` nicht kennt, kommt in `compose.custom.yaml`. Die Datei ist deine; `arr` legt sie
einmal an und ändert sie nie. Container darin sind im selben Netz und erreichen die Dienste von
`arr` unter ihrem Namen:

```yaml
services:
  homepage:
    image: ghcr.io/gethomepage/homepage:latest
    container_name: homepage
    restart: unless-stopped
    ports:
      - "3000:3000"
```

`arr start`, `arr stop` und `arr status` nehmen diese Dienste mit.

## 8. Aktualisieren und Sichern

**Die Dienste von Drittanbietern** (Radarr, Jellyfin …) laufen auf `:latest`: `arr update` lädt
neue Images und startet neu. `arr pull` lädt nur vor, ohne etwas zu ändern.

**AudioARR und Filmarr** haben feste Versionen in `.env`, damit ein Update nicht überrascht. Neue
Versionen stehen in deren Änderungsprotokoll, und manche bauen die Datenbank um. Deshalb erst
sichern, dann stellen:

```bash
arr backup /srv/backups
arr update --audioarr 0.13.0 --filmarr 0.4.0
```

`arr backup` stoppt die Dienste (damit die Datenbanken ruhig sind), packt `/opt/arr` ohne
Jellyfins Zwischenspeicher in ein `.tar.gz` (nur für den Besitzer lesbar: **es enthält Passwörter
und API-Keys**) und startet wieder. `--hot` sichert, ohne zu stoppen. Die Medien sichert das nicht.

**arr selbst** aktualisierst du mit `arr self-update` (ein `git pull`). Die neue Version schreibt
`compose.yaml` beim nächsten Lauf neu; deine `.env` und `compose.custom.yaml` bleiben.

## 9. arr neben YAMS oder mit einem vorhandenen System

**Vorhandenes YAMS (oder ein anderes System) behalten und nur die Schlüssel eintragen:**
AudioARR und Filmarr laufen schon, die anderen Dienste liegen in einem YAMS-Ordner. Dann liest
`arr connect` direkt aus dessen Konfigurationsordnern:

```bash
arr connect --config-root /opt/yams/config --host-ip 10.10.70.100
```

Die Adressen der Dienste sind dann `http://<Server-IP>:<Port>` (`--address host`), weil AudioARR
und Filmarr nicht im selben Docker-Netz hängen müssen. Ist ein Dienst anders erreichbar (zum
Beispiel qBittorrent hinter gluetun), gibt `--url qbittorrent=http://gluetun:8081` die Adresse vor.
Mehr dazu, auch zu den Schlüsseln pro Dienst, in [verbinden.md](verbinden.md).

**YAMS durch arr ersetzen:** nicht vorgesehen und nicht ausprobiert. Beide wollen dieselben Ports
(Radarr 7878 und so weiter), und `arr` legt Medienordner und Konfigurationen neu an. Wer es
versuchen will, stoppt YAMS ganz, setzt `CONFIG_ROOT` in `.env` auf den Konfigurationsordner von
YAMS und sichert vorher beides.

## 10. Fehlersuche

| Was | Woran es liegt, was hilft |
|---|---|
| „Docker ist nicht bereit“ | `docker info` als dieser Benutzer probieren; als root starten oder den Benutzer in die Gruppe `docker` aufnehmen und neu anmelden. Docker aus snap geht nicht. |
| „Diese Ports sind schon belegt“ | läuft noch YAMS oder ein anderer Dienst auf 7878, 8081 …? Erst stoppen. `ss -ltnp` zeigt, wer den Port hat. |
| AudioARR oder Filmarr lassen sich nicht laden (`denied`, `unauthorized`) | bei `ghcr.io` anmelden (Abschnitt 1). |
| „Im Log von audioarr steht kein setup code“ | der Container läuft noch nicht oder das Log ist schon lang. `docker logs audioarr \| grep 'setup code'`; sonst den Admin in der Weboberfläche anlegen, einen API-Key erzeugen und `arr connect --audioarr-key …`. |
| „… hat schon einen Admin, und arr kennt keinen gültigen API-Key“ | Admin hast du selbst angelegt: in der App unter Einstellungen → Anmeldung → „API-Key erzeugen“ und mit `--audioarr-key` oder `ARR_AUDIOARR_KEY` (`--filmarr-key` …) übergeben. Hat `arr` den Admin angelegt, macht `arr connect --rotate-keys` einen neuen Key. |
| Verbindung eingetragen, aber der Test meldet „Hostname verification failed“ (SABnzbd) | SABnzbd kennt den Namen `sabnzbd` nicht. `arr connect` trägt ihn in `host_whitelist` ein; sonst von Hand: SABnzbd → Config → Special → `host_whitelist`. |
| qBittorrent: „kein vorläufiges Passwort im Log“ | qBittorrent ist schon eingerichtet. Benutzer und Passwort mit `--qbittorrent-user` und `--qbittorrent-password` (oder `ARR_QBITTORRENT_PASSWORD`) übergeben. |
| Ein Dienst fehlt bei `arr connect` mit „kein ApiKey“ | der Dienst hat seine Datei noch nicht geschrieben (erster Start nicht fertig) oder, bei Seerr, die Einrichtung fehlt. Warten oder einrichten, dann `arr connect`. |
| `arr connect` soll nur zeigen, was es täte | `--dry-run`. Schon Eingetragenes überschreibt nur `--force`. |
| compose.yaml sieht falsch aus | sie wird bei jedem Lauf neu geschrieben, Änderungen darin gehen verloren. Werte gehören in `.env`, eigene Container in `compose.custom.yaml`, danach `arr config regenerate`. |
| Nichts geht, weil `.env` kaputt ist | `arr config regenerate` meldet, was fehlt. Eine Sicherung davon liegt in jeder `arr backup`-Datei. |

Hilft das nicht: `arr logs <Dienst>` und `arr status` zeigen mehr, und die Ausgabe von
`docker compose -f /opt/arr/compose.yaml config` zeigt, was Docker daraus macht.
