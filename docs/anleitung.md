# Anleitung: arr einrichten und betreiben

`arr` richtet auf einem Linux-Server in einem Rutsch ein, was man für Hörbücher, Filme und Serien
braucht: die Dienste laufen als Docker-Container, die Dateien dafür schreibt `arr` selbst, und ein
Befehl startet, stoppt und aktualisiert alles. Das Vorbild ist [YAMS](https://yams.media).

**AudioARR und Filmarr** sind zwei eigene Apps des Autors. Sie sind Pakete für sich (`audioarr`,
`filmarr`): wer sie will, nimmt sie dazu, und `arr` trägt ihnen dann die API-Keys der anderen
Dienste ein, ohne dass du sie abtippst. Alles andere in dieser Anleitung gilt ohne sie.

Diese Anleitung geht von vorn nach hinten durch: [Voraussetzungen](#1-voraussetzungen),
[Installieren](#2-installieren) (dort auch: [Medien auf einem NAS](#die-medien-liegen-auf-einem-nas)),
[Pakete und Dienste](#3-pakete-und-dienste),
[Befehle](#4-befehle), [VPN und MyAnonamouse](#5-vpn-und-myanonamouse),
[Domain und Reverse Proxy](#6-domain-und-reverse-proxy),
[was von Hand bleibt](#7-nach-der-installation-was-von-hand-bleibt),
[eigene Dienste](#8-eigene-dienste), [Einstellungen und Geheimnisse](#9-einstellungen-und-geheimnisse),
[Aktualisieren und Sichern](#10-aktualisieren-und-sichern),
[neben YAMS](#11-arr-neben-yams-oder-mit-einem-vorhandenen-system) und die
[Fehlersuche](#12-fehlersuche). Eine eigene Seite haben [zwei Server, von denen einer
einspringt](zwei-server.md), wenn der andere ausfällt.

## 1. Voraussetzungen

- Ein Linux-Server (ein Raspberry Pi, ein LXC-Container oder eine VM geht auch; unter Windows WSL2
  mit Ubuntu). macOS geht nicht: dort eine Linux-VM nehmen.
- Root-Rechte oder `sudo`.
- Docker mit dem Compose-Plugin (`docker compose version`). Fehlt Docker, installiert `install.sh`
  es, nachdem es gefragt hat (mit `-y` ohne Frage), und zwar so, wie es das System vorsieht:

  | System | Weg |
  | --- | --- |
  | Debian, Ubuntu, Raspberry Pi OS, Linux Mint, Pop!_OS … | das offizielle Skript von [get.docker.com](https://get.docker.com) (Docker-Repository, `docker-ce` und `docker-compose-plugin`) |
  | Fedora, RHEL, CentOS, Rocky Linux, AlmaLinux, Oracle Linux | dasselbe Skript (`dnf`) |
  | Arch Linux, Manjaro, EndeavourOS … | `pacman -S docker docker-compose` |
  | openSUSE Leap und Tumbleweed | `zypper install docker docker-compose` |
  | alles andere (Alpine, NixOS, Amazon Linux …) | nichts: `install.sh` nennt die [Anleitung von Docker](https://docs.docker.com/engine/install/) und bricht ab |

  Danach startet es den Dienst (`systemctl enable --now docker`). Was `install.sh` täte, zeigt
  `./install.sh --dry-run`, ohne etwas zu ändern. Podman statt Docker und Docker aus snap gehen
  nicht.
- Python 3.9 oder neuer und `git` (bei Debian 11, Ubuntu 22.04, Fedora, Rocky 9 und neuer schon
  dabei). Fehlen sie, installiert `install.sh` sie mit `apt`, `dnf`, `pacman` oder `zypper`.
  Ist der `python3` des Systems zu alt, nimmt es ein neueres daneben (`python3.11` zum Beispiel).
  `arr` braucht sonst nichts: keine Pakete aus dem Netz, keine virtuelle Umgebung.
- Ein Ordner für die Medien, der groß genug ist. Vorschlag: `/srv/media`. Downloads und Bibliothek
  liegen darin auf **einem** Dateisystem, damit Hardlinks beim Import funktionieren und nichts
  doppelt Platz braucht.

## 2. Installieren

**Ein Befehl** (auf dem Server, als Benutzer mit `sudo`; ein Konto oder Token braucht es nicht):

```bash
curl -fsSL https://raw.githubusercontent.com/Opa3/arr/main/get.sh | sudo bash
```

`get.sh` holt `arr` nach `/opt/arr-cli` (ein zweites Mal aufgerufen: aktualisiert es), richtet den
Befehl `arr` ein und startet `arr install`. Alles hinter `bash -s --` geht an `arr install`, zum
Beispiel `… | sudo bash -s -- --packages audiobooks,movies -y`. Eine Installation von einem anderen
Server hierher holen: `--restore DATEI`, siehe [Umziehen](#auf-einen-neuen-server-umziehen).

**Erst lesen, dann ausführen** (ein Skript aus dem Netz mit `sudo` zu starten, ist immer ein
Vertrauensvorschuss): das Repository holen, `get.sh` und `install.sh` ansehen, dann starten:

```bash
git clone https://github.com/Opa3/arr.git /opt/arr-cli
sudo /opt/arr-cli/install.sh
```

Nur wer `arr` aus einer eigenen privaten Kopie holt, braucht etwas dazu: `ARR_REPO` nennt die
Adresse, und ein Token mit Leserecht steht in `GITHUB_TOKEN`. Es geht über die Umgebung an `git`,
nie in eine Befehlszeile und nie in `.git/config`. `arr self-update` nutzt `GITHUB_TOKEN` genauso.

`install.sh` prüft Python und Docker (und installiert, was fehlt, siehe
[Voraussetzungen](#1-voraussetzungen)), legt den Befehl `arr` an (`/usr/local/bin/arr`, zeigt auf den
Ordner von `arr`) und startet `arr install`. Das fragt:

```
Was soll installiert werden?
  1) [ ] audiobooks: Audiobookshelf, dazu Prowlarr und qBittorrent
  2) [ ] movies: Radarr, Jellyfin und Bazarr, dazu Prowlarr und qBittorrent
  ...
Nummern mit Komma, Enter für die Vorauswahl:

Wohin sollen arr und die Einstellungen der Dienste?
  Vorschlag: /opt/arr. Braucht wenig Platz; am besten auf der schnellen Systemplatte. …
Ordner für arr [/opt/arr]:
  Frei auf dem Laufwerk: 212.4 GB

Liegen die Medien auf einem NAS (Netzwerkfreigabe)? [j/N]:

Wo liegen die Medien?
  Vorschlag: /srv/media, ein Ordner auf einem großen Laufwerk für Filme, Serien, Hörbücher und
  Downloads zusammen. Nur auf einem Laufwerk gehen Hardlinks beim Import: nichts braucht doppelt Platz.
Medienordner [/srv/media]:
  Frei auf dem Laufwerk: 3.6 TB
```

Zu den Ordnern: Enter nimmt den Vorschlag. Mit `j` bei der Frage nach dem NAS startet der Assistent
aus [Die Medien liegen auf einem NAS](#die-medien-liegen-auf-einem-nas) statt der Frage nach dem
Medienordner. `arr` sagt, wie viel Platz auf dem Laufwerk frei ist,
und warnt unter 5 GB (für `arr`) und 100 GB (für die Medien). Der Ordner von `arr` enthält die
Dateien von `arr` und die Einstellungen der Dienste; der Medienordner ist der große. Wer einen
anderen Ordner als `/opt/arr` wählt, muss ihn danach nicht mehr nennen: `arr` merkt ihn sich in
`/etc/arr/home`. Die Reihenfolge, wenn mehrere Angaben da sind: `--home`, `ARR_HOME`,
`/etc/arr/home`, `/opt/arr`. Vor dem Schreiben steht eine Zusammenfassung („Das wird
eingerichtet“) und die Frage „So einrichten?“.

Danach fragt `arr`, ob die Apps auch über eine **Domain** erreichbar sein sollen (Enter: nein),
und wenn ja, wer der Reverse Proxy ist (Caddy von `arr`, ein eigener unter seiner IP-Adresse oder
nur Newt) und wie die Zertifikate entstehen, siehe
[Domain und Reverse Proxy](#6-domain-und-reverse-proxy).

Ohne Fragen, zum Beispiel für ein Skript:

```bash
sudo ./install.sh -y --packages audiobooks,movies,series,requests \
     --media-dir /srv/media --user media --tz Europe/Berlin
```

Ohne Terminal oder mit `-y` gelten die Vorschläge (`/opt/arr`, `/srv/media`), sofern nichts
anderes dabeisteht (`--home`, `--media-dir`).

Was dabei passiert:

1. `arr` schreibt `arr.json` (was du gewählt hast), `.env` (Pfade, Versionen, Geheimnisse),
   `compose.yaml` (aus der Auswahl erzeugt) und, nur beim ersten Mal, `compose.custom.yaml`.
2. Es legt die Ordner an (`/srv/media/movies`, `books`, `downloads/torrents` …, und je einen
   Konfigurationsordner unter `/opt/arr/config`) und gibt die neuen Ordner dem Benutzer, der in
   `PUID:PGID` steht (`/opt/arr/config` selbst bleibt bei root). Ordner, die es schon gibt, fasst es
   nicht an.
3. Es lässt Docker Compose die erzeugte Datei prüfen und lädt die Images.
4. Es startet alles, wartet, bis die Dienste antworten, und richtet sie ein: Anmeldungen für die
   Verwaltungswerkzeuge, **Konto und Bibliotheken in Jellyfin und Audiobookshelf**, Seerr mit dem
   Konto von Jellyfin. Dann verbindet es die Dienste miteinander; sind AudioARR oder Filmarr dabei,
   bekommen auch sie einen Admin-Zugang und alle API-Keys (siehe [verbinden.md](verbinden.md)).
5. Am Ende stehen alle Adressen im Terminal, und was danach von Hand bleibt.

Nur Dateien schreiben und noch nicht starten: `--no-start`. Nicht verbinden: `--no-connect`.

Alles liegt im Ordner von `arr` (Vorschlag `/opt/arr`, ändern mit `--home` oder `ARR_HOME`):

| Datei oder Ordner | Inhalt | Anfassen? |
|---|---|---|
| `arr.json` | gewählte Pakete und Dienste | nein, `arr add` und `arr remove` ändern es |
| `.env` | Pfade, Zeitzone, Versionen von AudioARR und Filmarr, VPN-Zugang, Mousehole-Passwort, SearXNG-Schlüssel. Nur für den Besitzer lesbar (`0600`). **Der eine Ort für Einstellungen und Geheimnisse** | ja, mit `arr config set`, danach `arr config apply` |
| `compose.yaml` | erzeugt, wird bei jedem Lauf neu geschrieben | **nein** |
| `compose.custom.yaml` | deine eigenen Dienste, `arr` legt die Datei einmal an und ändert sie nie | ja, mit `arr custom edit` |
| `.arr-secrets.json` | Admin-Passwörter und API-Keys, die `arr` selbst angelegt hat (`0600`) | nein, `arr credentials` zeigt sie |
| `config/<dienst>/` | die Einstellungen der Dienste | über deren Weboberfläche |

Die Medien liegen im Medienordner: `movies/`, `tv/`, `books/`, mit AudioARR `ebooks/`, und
`downloads/torrents/`, `downloads/usenet/…`. In jedem Container ist er als `/data` eingehängt, in Radarr zum Beispiel
heißt der Stammordner also `/data/movies`.

### Die Medien liegen auf einem NAS

Der Medienordner darf eine Freigabe deines NAS sein (Synology, QNAP, TrueNAS, Unraid, OpenMediaVault,
Fritz!Box-NAS, ein Windows-Rechner …). Dafür gibt es einen Assistenten, der die Freigabe auf dem
Server einbindet, zum Beispiel unter `/srv/media`:

- bei `arr install`: auf die Frage „Liegen die Medien auf einem NAS?“ mit `j` antworten (sie kommt
  nur, wenn du den Medienordner nicht schon mit `--media-dir` genannt hast);
- später, oder mit einem schon eingerichteten `arr`: `sudo arr nas`, oder in der
  [Oberfläche](#die-oberfläche) die Taste `n` (zum Einrichten mit `sudo arr` starten).

**Vorher am NAS** (das kann `arr` nicht für dich):

- eine Freigabe anlegen, auf der Filme, Serien, Hörbücher **und Downloads** zusammen liegen: nur auf
  einer Freigabe gehen Hardlinks beim Import, und nichts braucht doppelt Platz.
- **NFS:** in den NFS-Rechten der Freigabe die Adresse dieses Servers zulassen. NFS kennt keine
  Anmeldung, es zählt die Benutzer-ID: der Benutzer, dem die Dateien gehören sollen (`PUID:PGID`,
  `id <benutzer>` zeigt sie), muss auf der Freigabe schreiben dürfen. Bei „root squash“ (üblich) darf
  root nicht schreiben; `arr` legt die Ordner dann selbst als dieser Benutzer an.
- **SMB:** ein Benutzer mit Passwort, der auf die Freigabe schreiben darf (oder die Freigabe für Gäste
  öffnen). Für `arr` sehen alle Dateien danach aus, als gehörten sie `PUID:PGID`.

|  | NFS | SMB |
|---|---|---|
| Passt zu | Linux, Synology, TrueNAS, Unraid, OpenMediaVault | fast jedem NAS, auch Fritz!Box und Windows |
| Hardlinks (kein doppelter Platz beim Import) | ja | meist nein: Importe kopieren, bis die Downloads nicht mehr geseedet werden |
| Anmeldung | nach Server-Adresse und Benutzer-ID | Benutzer und Passwort |
| Geschwindigkeit | schnell | etwas langsamer |

Wer die Wahl hat, nimmt NFS.

Der Assistent fragt der Reihe nach:

```
Wie ist das NAS erreichbar?
  1) NFS: Linux-Freigabe (Synology, TrueNAS, Unraid …); schnell, Hardlinks gehen
  2) SMB: Windows-Freigabe, kann fast jedes NAS (auch Fritz!Box); Hardlinks meist nicht
  3) Ist schon eingebunden (zum Beispiel vom Proxmox-Host durchgereicht): nur prüfen
Nummer [1]:
Adresse des NAS (Name oder IP, zum Beispiel 192.168.1.10): 192.168.1.10
✓ 192.168.1.10 antwortet (Port 2049).
Das NAS bietet an:
  1) /volume1/media
  2) /volume1/backup
Nummer oder Name der Freigabe: 1
Wohin einbinden? Das wird der Medienordner [/srv/media]:
Docker erst nach dem NAS starten? [J/n]:
```

Bei SMB kommen vorher Benutzer und Passwort (das Passwort bleibt unsichtbar), damit `arr` die
Freigaben des NAS auflisten kann; fehlen `showmount` oder `smbclient`, tippst du den Namen der
Freigabe selbst. Dann steht da, was passieren wird, und erst nach „So einrichten?“ passiert es.

Was `arr` dabei tut, in dieser Reihenfolge:

1. Fehlt das Programm zum Einbinden (`nfs-common` / `nfs-utils`, `cifs-utils`), fragt es, ob es das
   Paket installieren soll (Debian, Ubuntu, Fedora, RHEL und Verwandte, Arch, openSUSE).
2. Es bindet die Freigabe **zur Probe** ein, mit genau den Optionen, die später in `/etc/fstab`
   stehen. Klappt das nicht, ändert es nichts und sagt, woran es wahrscheinlich liegt (falsches
   Passwort, Adresse nicht freigegeben, Pfad falsch, NAS nicht erreichbar, SMB-Version …).
3. Erst dann schreibt es einen Block in `/etc/fstab` (zwischen zwei Kommentarzeilen von `arr`; alles
   andere dort bleibt, die alte Datei liegt als `/etc/fstab.arr-backup` daneben). Der Eintrag hat
   `nofail`: ist das NAS beim Hochfahren nicht da, startet der Server trotzdem.
4. **SMB-Passwort:** nie in `/etc/fstab` (die kann jeder lesen), sondern in
   `/etc/arr/nas.credentials`, nur für root lesbar. Auch nie in einer Befehlszeile: ohne Terminal
   liest `arr` es aus der Umgebungsvariable `ARR_NAS_PASSWORD`.
5. Auf Wunsch (Vorschlag: ja) legt es `/etc/systemd/system/docker.service.d/arr-nas.conf` an: Docker
   startet erst, wenn das NAS eingebunden ist. Sonst sähen die Dienste nach einem Neustart, wenn der
   Server schneller hochkommt als das NAS, einen leeren Ordner und schrieben dort hinein (oder hielten
   die Bibliothek für leer). Preis: ist das NAS beim Hochfahren nicht da, bleibt Docker aus,
   bis du es eingebunden hast (`sudo arr nas mount` bindet ein und startet Docker).
6. Es prüft, ob `PUID:PGID` auf der Freigabe schreiben kann, ob Hardlinks gehen und ob die
   Einstellungen der Dienste (die Datenbanken, `CONFIG_ROOT`) auf dem lokalen Laufwerk liegen. Die
   gehören **nie** auf ein NAS: SQLite geht auf Netzlaufwerken kaputt. Deshalb bleibt der Ordner von
   `arr` auf dem Server; nur der Medienordner liegt auf dem NAS.

Ohne Fragen, zum Beispiel für ein Skript (das Passwort nur bei SMB, nur über die Umgebung):

```bash
export ARR_NAS_PASSWORD='…'
sudo -E ./install.sh -y --packages audiobooks,movies --media-dir /srv/media \
     --nas smb://nas/medien --nas-user alex
# NFS: --nas nfs://192.168.1.10/volume1/media     (auch: 192.168.1.10:/volume1/media, //nas/medien)
# weitere Mount-Optionen, zum Beispiel für ein altes NAS: --nas-options vers=2.1
```

**Im Alltag** (`arr nas` ohne Angabe zeigt den Zustand, und ohne eingerichtetes NAS startet es den
Assistenten):

| Befehl | Was er tut |
|---|---|
| `arr nas status` | wo der Medienordner liegt, ob er eingebunden ist, was `arr` dafür eingetragen hat |
| `arr nas check` | schreibt und liest eine Datei als `PUID:PGID`, probiert einen Hardlink, prüft freien Platz und dass die Einstellungen lokal liegen |
| `sudo arr nas mount` | bindet das NAS wieder ein (nach einem Ausfall oder wenn es beim Hochfahren fehlte) und startet Docker, wenn er darauf gewartet hat |
| `sudo arr nas remove` | nimmt zurück, was `arr` eingetragen hat (fstab-Block, Zugangsdaten, Docker-Warten) und hängt die Freigabe aus; die Dateien auf dem NAS bleiben |

**`arr` startet nichts, solange das NAS fehlt.** Ist ein NAS eingerichtet und der Medienordner nicht
eingebunden, lehnen `arr start`, `restart`, `update`, `add` und die Oberfläche das Starten von
Containern ab, statt sie in einen leeren Ordner schreiben zu lassen. Anhalten geht immer.
Dienste, die laufen, während das NAS ausfällt, sehen es nach dem Wiedereinbinden erst nach
`arr restart`.

**Schon Medien auf dem Server?** `arr` kopiert nichts. Die Dateien liegen nach dem Einbinden unter
dem Ordner weiter, sind aber nicht zu sehen (der Assistent fragt vorher nach). Zum Umziehen: erst
einen anderen Ordner einbinden (zum Beispiel `/mnt/nas`), `rsync -a /srv/media/ /mnt/nas/`, dann
`arr nas setup` mit `/srv/media` als Ordner.

**In einem Proxmox-Container (LXC)** darf der Container meist nicht selbst einbinden. Dann bindest du
das NAS auf dem Proxmox-Host ein (dort mit demselben Assistenten oder von Hand) und gibst den Ordner
dem Container als Mount-Point (`pct set <ID> -mp0 /pfad/auf/dem/host,mp=/srv/media`). Im Assistenten
wählst du dann „3) Ist schon eingebunden“: `arr` prüft den Ordner, merkt ihn sich und startet
keine Container, solange dort nichts eingebunden ist. Bei einem unprivilegierten Container sind die
Benutzer-IDs verschoben (Proxmox rechnet 100000 drauf): `PUID:PGID` passt dann nicht zu den Rechten
am NAS, sondern zur verschobenen Nummer.

**Ein zweiter Server, der einspringt?** Mit den Medien auf dem NAS geht das: fällt der eine aus,
übernimmt der andere mit denselben Diensten und Einstellungen, siehe [Zwei Server](zwei-server.md).

## 3. Pakete und Dienste

Ein **Paket** ist, was du haben willst; es bringt die Dienste mit, die es braucht. Dienste, die
mehrere Pakete brauchen (Prowlarr, qBittorrent, Jellyfin), gibt es nur einmal.

| Paket | Dienste | Hinweis |
|---|---|---|
| `audiobooks` | Audiobookshelf, Prowlarr, qBittorrent | alles rund um Hörbücher |
| `movies` | Radarr, Jellyfin, Bazarr, Prowlarr, qBittorrent | alles rund um Filme |
| `series` | Sonarr, Jellyfin, Bazarr, Prowlarr, qBittorrent | alles rund um Serien |
| `movies4k` | Radarr 4K | ein zweites Radarr nur für 4K, neben dem normalen; braucht `movies`, siehe [Radarr und Sonarr für 4K](#radarr-und-sonarr-für-4k) |
| `series4k` | Sonarr 4K | ein zweites Sonarr nur für 4K; braucht `series` |
| `audioarr` | AudioARR | eigene App des Autors; braucht `audiobooks` |
| `filmarr` | Filmarr | eigene App des Autors; braucht `movies` oder `series` |
| `tdarr` | Tdarr | rechnet Filme und Serien im Hintergrund in ein kleineres Format um; braucht `movies` oder `series`, siehe [Grafikkarte und Tdarr](grafikkarte.md) |
| `requests` | Seerr | Anfragen von Leuten; braucht `movies` oder `series` |
| `usenet` | SABnzbd | zweiter Weg zum Laden, neben Torrents |
| `vpn` | gluetun | schickt Dienste durchs VPN: Vorgabe qBittorrent, Prowlarr und Mousehole, auf Wunsch jeder einzelne oder alle, siehe [VPN](#5-vpn-und-myanonamouse) |
| `mam` | Mousehole | hält die Adresse bei MyAnonamouse aktuell; braucht `audiobooks` |
| `websearch` | SearXNG | Websuche für die KI-Hilfen von AudioARR; braucht `audioarr` |
| `proxy` | Caddy | Reverse Proxy: die Apps unter eigenen Namen mit HTTPS; braucht eine Domain und die Ports 80 und 443, siehe [Domain und Reverse Proxy](#6-domain-und-reverse-proxy) |
| `newt` | Newt | verbindet den Server mit deinem Pangolin, ohne offene Ports; erreicht nur, was du freigibst, siehe [Pangolin (Newt)](#pangolin-newt) |
| `flaresolverr` | FlareSolverr | löst Cloudflare-Prüfungen für Indexer in Prowlarr; läuft im VPN, wenn Prowlarr dort läuft; braucht `audiobooks`, `movies` oder `series` |
| `qui` | qui | eine zweite Oberfläche für qBittorrent; braucht `audiobooks`, `movies` oder `series` |
| `backup` | Backrest | sichert alle Einstellungen jede Nacht von selbst, ohne etwas zu stoppen, siehe [Jede Nacht von selbst](#jede-nacht-von-selbst-backrest) |
| `unpackerr` | Unpackerr | entpackt Filme und Serien, die als RAR-Archiv im Torrent stecken; braucht `movies` oder `series` |
| `recyclarr` | Recyclarr | Qualitätsprofile der TRaSH-Guides für Radarr und Sonarr; unnötig, wenn Filmarr die Qualität regelt; braucht `movies` oder `series` |
| `homarr` | Homarr | Startseite mit Kacheln für alle Dienste |
| `dockhand` | Dockhand | Container im Browser ansehen, starten und stoppen, mit Logs; arbeitet mit Docker, siehe [Docker-Zugang](#docker-zugang) |
| `beszel` | Beszel-Agent | meldet CPU, RAM, Platten und Container dieses Servers an einen Beszel-Hub, der woanders läuft |
| `autoheal` | Autoheal | startet Container neu, deren Healthcheck fehlschlägt; arbeitet mit Docker |
| `watchtower` | Watchtower | lädt nachts neue Images und startet die Container damit neu, außer AudioARR, Filmarr, gluetun und denen, die mit Docker arbeiten; **darf Container anlegen**, siehe [Docker-Zugang](#docker-zugang) |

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
| Bazarr | 6767 | Mousehole | 5010 |
| Radarr 4K | 7879 | Sonarr 4K | 8990 |
| SearXNG | (nur intern) | FlareSolverr | (nur intern) |
| qui | 7476 | Homarr | 7575 |
| Backrest | 9898 | Recyclarr | 7982 |
| Dockhand | 3000 | Beszel-Agent | 45876 |
| Tdarr | 8265 | | |
| Newt, Unpackerr, Autoheal, Watchtower, Socket-Proxy | (keiner) | | |

Mit einer Domain kommen die Namen dazu (`jellyfin.media.example.com`, siehe
[Domain und Reverse Proxy](#6-domain-und-reverse-proxy)); `arr urls` zeigt beides.

**Server mit öffentlicher Adresse** (gemietet, nicht hinter einem Router): dort sind diese Ports aus
dem Internet erreichbar. `ufw` auf dem Server hält sie nicht zu, Docker leitet an ihm vorbei. Sperr
sie in der Firewall des Anbieters und lass nur offen, was hinein soll (80 und 443 für Caddy).

Alle Container hängen in einem Docker-Netz `arr_network` (Vorgabe `172.29.60.0/24`, in `.env`
unter `ARR_SUBNET` änderbar) und sind dort unter ihrem Namen erreichbar: AudioARR spricht Radarr
als `http://radarr:7878` an. Die Images kommen von den Projekten selbst oder von LinuxServer.io
(`:latest`); AudioARR und Filmarr von `ghcr.io/opa3/…` in der Version aus `.env` (bei der
Installation die neueste).

### Radarr und Sonarr für 4K

Wer Filme und Serien in zwei Fassungen hält (eine in 1080p, eine in 4K), braucht dafür zwei Radarr
und zwei Sonarr: jedes hat nur einen Satz Qualitätsprofile und Stammordner. `arr` nimmt sie als
eigene Pakete dazu, mit der Oberfläche (Taste `p`, Leertaste, Enter) oder so:

```bash
arr add movies4k       # Radarr 4K: :7879, Ordner /data/movies-4k, Einstellungen in config/radarr4k
arr add series4k       # Sonarr 4K: :8990, Ordner /data/tv-4k, Einstellungen in config/sonarr4k
```

Es ist dasselbe Image wie beim normalen Radarr beziehungsweise Sonarr, im selben Netz, unter dem
Namen `radarr4k` (`http://radarr4k:7878`) und `sonarr4k` (`http://sonarr4k:8989`). Beides bleibt
ausgeschaltet, bis du es dazunimmst. `arr connect` trägt dann ein, was sich eintragen lässt (siehe
[verbinden.md](verbinden.md)): den Stammordner `/data/movies-4k` (in Sonarr 4K `/data/tv-4k`), die
Download-Clients mit einer eigenen Kategorie (`radarr4k`, `sonarr4k`, damit die Downloads der
beiden nicht durcheinandergeraten), die Anwendung in Prowlarr und den Server in Seerr, dort als
**4K-Server** mit einem Qualitätsprofil, dessen Name nach 4K aussieht. In Jellyfin legt es die
Bibliotheken „Filme 4K“ und „Serien 4K“ an, wenn es dort auch das Konto angelegt hat. Von Hand bleibt:

- In Radarr 4K und Sonarr 4K das **Qualitätsprofil** für 4K einstellen.
- Prüfen, was `arr` in Seerr eingetragen hat (Profil und Ordner), bevor die ersten 4K-Anfragen
  kommen.

`arr connect` trägt die 4K-Instanzen **nicht** in AudioARR, Filmarr und Bazarr ein: Bazarr hat in
seinen Einstellungen nur Platz für ein Radarr und ein Sonarr, und die Apps kennen jeweils nur das
normale.

### Grafikkarte

Jellyfin und Tdarr können Videos mit der Grafikkarte (auch der im Prozessor) umrechnen statt auf
dem Prozessor: `sudo arr gpu on`, oder Taste `t` in der Oberfläche. Wie die Karte in einen
Proxmox-Container kommt und was bei NVIDIA dazugehört: [Grafikkarte und Tdarr](grafikkarte.md).

### Zusatzdienste

Alles hier gibt es nur, wenn du es dazunimmst (`arr add NAME`, `--packages …` bei der Installation
oder die Taste `p` in der Oberfläche). Bazarr für Untertitel gehört schon zu `movies` und `series`.

- **FlareSolverr** löst Cloudflare-Prüfungen für Indexer. Es läuft im VPN, wenn Prowlarr dort läuft
  (das Cookie gilt nur für die Adresse, von der es geholt wurde). `arr connect` trägt es in Prowlarr
  als Proxy mit dem Tag `flaresolverr` ein; von Hand bleibt, diesen Tag in Prowlarr den Indexern zu
  geben, die hinter Cloudflare sitzen. FlareSolverr ruft jede Seite ab, um die man es bittet, und
  kennt keine Anmeldung. Deshalb hat es **keinen Port auf dem Server**: nur die anderen Container
  erreichen es (`http://flaresolverr:8191`, im VPN `http://gluetun:8191`).
- **qui** (`:7476`) ist eine zweite Oberfläche für qBittorrent; qBittorrent selbst bleibt, wie es
  ist. Beim ersten Öffnen legt man sofort das Konto an. Als qBittorrent-Adresse `http://qbittorrent:8081`
  (im VPN `http://gluetun:8081`) und den Zugang aus `arr credentials`.
- **Unpackerr** entpackt, was Radarr und Sonarr als RAR-Archiv aus einem Torrent bekommen, und räumt
  danach wieder auf. Nötig ist es nur, wenn solche Torrents bei dir vorkommen: Radarr und Sonarr
  entpacken nichts und melden dann „No files found are eligible for import“. SABnzbd entpackt Usenet
  selbst, und Hörbücher brauchen es nicht. `arr connect` trägt Radarr und Sonarr (auch die für 4K) in
  `config/unpackerr/unpackerr.conf` ein; mehr ist nicht zu tun. Alles andere in der Datei gehört dir.
- **Recyclarr** (`:7982`) hält die Qualitätsprofile und Formate der
  [TRaSH-Guides](https://trash-guides.info) in Radarr und Sonarr aktuell. `arr connect` trägt beide
  ein und wählt ein deutsches Profil („[German] HD Bluray + WEB“, für 4K „[German] UHD Bluray + WEB“);
  englische stehen als Kommentar daneben, in `config/recyclarr/configs/radarr.yml` und `sonarr.yml`.
  Die beiden Dateien schreibt `arr` einmal, danach gehören sie dir. Abgeglichen wird nachts, sofort
  geht es mit `docker exec recyclarr recyclarr sync`. Das neue Profil gibst du deinen Filmen und
  Serien selbst, am bestehenden Bestand ändert Recyclarr nichts.
  **Mit Filmarr**: Regelt Filmarr die Qualität, brauchst du Recyclarr nicht. Beide nebeneinander gehen:
  Filmarr pflegt nur sein Profil „Filmarr“ und Recyclarr nur die Profile aus seinen Dateien. Trag
  „Filmarr“ dort nicht ein, und gib jedem Film nur eines von beiden.
- **Backrest** (`:9898`) sichert die Einstellungen, siehe
  [Jede Nacht von selbst](#jede-nacht-von-selbst-backrest).
- **Homarr** (`:7575`) ist die Startseite mit Kacheln. Beim ersten Öffnen das Konto anlegen; die
  Kacheln trägt man dort selbst ein (`arr urls` zeigt die Adressen). Der Schlüssel zum Verschlüsseln
  (`HOMARR_SECRET_KEY`) steht in `.env`; `arr` erzeugt ihn. Homarr bekommt keinen Docker-Zugang.
- **Beszel-Agent** meldet den Server an einen Beszel-Hub, **der Hub läuft woanders** (oder neben
  `arr` als eigener Dienst in `compose.custom.yaml`). Der Agent hört auf Port 45876 im
  Host-Netz. Beim Installieren fragt `arr` nach dem öffentlichen Schlüssel des Hubs
  (`BESZEL_KEY`, Hub → Add System); `BESZEL_HUB_URL` und `BESZEL_TOKEN` sind nur nötig, wenn der
  Agent sich beim Hub melden soll statt umgekehrt. Ohne Schlüssel startet er nicht.
- **Dockhand** (`:3000`) zeigt Container, Images, Netze und Logs im Browser und startet und stoppt
  Container. Von selbst hat es keine Anmeldung: `arr` richtet beim Installieren und bei
  `arr add dockhand` gleich eine ein (Benutzer „arr“, Passwort: `arr credentials`) und trägt den
  Server ein. Stacks und neue Container gehen erst mit `arr docker full dockhand`, siehe
  [Docker-Zugang](#docker-zugang). Den Port nicht ins Internet stellen.
- **Autoheal** startet Container neu, deren Healthcheck fehlschlägt. Es beobachtet nur Container
  mit dem Etikett `autoheal=true` (das setzt `arr`) und nur solche, die einen Healthcheck haben:
  AudioARR, Filmarr, Seerr und SearXNG haben einen, bei den anderen Images hängt es vom Image ab.
  gluetun lässt `arr` aus, es heilt sich selbst und ein Neustart würde die Dienste im Tunnel
  verwaisen.
- **Watchtower** lädt nachts (Vorgabe 4:17 Uhr, `WATCHTOWER_SCHEDULE` in `.env`) neue Images und
  startet die Container damit neu. `arr` benutzt die gepflegte Abspaltung
  `ghcr.io/nicholas-fedor/watchtower` (das Original läuft mit neuen Docker-Versionen nicht mehr
  zuverlässig) und setzt bei jedem Dienst ein Etikett: **ausgenommen sind AudioARR und Filmarr**
  (sie holt `arr update`, mit Sicherung und Rückweg), **gluetun** (die Dienste
  im Tunnel hängen an seinem Netz) **und die Dienste, die mit Docker arbeiten** (siehe unten). Eigene
  Dienste in `compose.custom.yaml` bleiben unberührt.

### Docker-Zugang

Wer den Docker-Socket (`/var/run/docker.sock`) hat, kann einen Container starten, der die ganze Platte
sieht, und damit den Server übernehmen. Nur lesend eingebunden hilft nicht: das schützt die Datei,
nicht vor Befehlen darüber. Deshalb bekommt ihn bei `arr` keiner der Dienste. Zwischen Docker und
ihnen steht der **Socket-Proxy** ([wollomatic/socket-proxy](https://github.com/wollomatic/socket-proxy)):
er lässt für jeden Dienst nur die Anfragen durch, die dieser braucht, und lehnt alles andere ab. Er
kommt von selbst dazu, sobald einer der vier installiert ist, hat keinen Port und kein Internet.

| Dienst | darf |
|---|---|
| Autoheal | Container auflisten und neu starten |
| Beszel-Agent | Container auflisten und messen |
| Dockhand | alles ansehen, Logs lesen, Container starten und stoppen |
| Watchtower | Images laden, Container löschen und neu anlegen |

`arr docker` zeigt das für deine Installation. Zwei Grenzen gibt es:

- **Watchtower muss Container anlegen dürfen**, und wer das darf, kann den Server übernehmen, auch
  durch den Socket-Proxy. Watchtower hat keinen Port und nimmt nichts entgegen, das Risiko ist ein
  verfälschtes Watchtower-Image. Wem das zu viel ist, der lässt es weg und aktualisiert mit
  `arr update`.
- **Dockhand mit Stacks**: `arr docker full dockhand` erlaubt ihm alles (`arr docker limited dockhand`
  nimmt es zurück). Danach hat jeder den Server, der in Dockhand hineinkommt. Auch ohne das sieht man
  in Dockhand die Einstellungen der Container und damit Zugangsdaten: das Passwort nicht weitergeben.

Neue Images holt Watchtower für die vier und den Socket-Proxy nicht von allein, das macht `arr update`.

### Was die Container dürfen

Kein Container läuft mit `privileged`. Alle geben die Sonderrechte ab, die Docker sonst mitgibt
(`cap_drop: ALL`), und kein Programm darin bekommt sie zurück (`no-new-privileges`). Was darüber hinaus
gilt:

| Dienste | laufen als |
|---|---|
| AudioARR, Filmarr, Unpackerr, Recyclarr, Caddy, Newt, Dockhand, Beszel-Agent, Autoheal, Watchtower | dein Benutzer (`PUID`), und außer ihren Ordnern ist alles nur lesbar |
| Audiobookshelf, Seerr, Mousehole, qui, Backrest | dein Benutzer (`PUID`) |
| SearXNG, FlareSolverr | der eigene Benutzer des Images |
| Radarr, Sonarr, Bazarr, Prowlarr, SABnzbd, qBittorrent, Jellyfin, Homarr | der Dienst selbst als dein Benutzer; ein kleiner Startdienst bleibt root, mit den sechs Rechten, die er braucht |
| gluetun | root im Container, mit den Rechten für den Tunnel |
| Socket-Proxy | root im Container ohne jedes Sonderrecht (der Socket gehört root) |

Braucht einer deiner Dienste mehr, steht das in `compose.custom.yaml` (`cap_add`), siehe
[Eigene Dienste](#8-eigene-dienste).

## 4. Befehle

| Befehl | Was er tut |
|---|---|
| `arr` oder `arr tui` | die Oberfläche im Terminal: Dienste mit Zustand, CPU und RAM, starten, stoppen, Logs, Pakete, siehe [unten](#die-oberfläche) |
| `arr install` | einrichten, siehe oben |
| `arr start [Dienst …]` | alle oder einzelne Dienste starten |
| `arr stop [Dienst …]` | stoppen |
| `arr restart [Dienst …]` | neu starten |
| `arr status` | zeigen, was läuft |
| `arr logs [-f] [--tail N] [Dienst …]` | Logs |
| `arr pull [Dienst …]` | neue Images laden, ohne etwas umzustellen |
| `arr update [--audioarr X.Y.Z] [--filmarr X.Y.Z]` | Images laden und neu starten, AudioARR und Filmarr auf die neueste Version; mit Versionsnummer bleiben sie auf dieser |
| `arr update audioarr\|filmarr …` | nur diese App, auf die neueste Version, mit Sicherung und Rückweg, siehe [unten](#audioarr-und-filmarr-aktualisieren) |
| `arr updater …` | der Update-Knopf in AudioARR und Filmarr: `status`, `on`, `off`, siehe [Per Knopf](#per-knopf-aus-der-app) |
| `arr add Paket\|Dienst …` | dazunehmen, starten |
| `arr remove Paket\|Dienst …` | wegnehmen; die Einstellungen in `config/` bleiben liegen. Einen Dienst muss es mindestens geben, alle zusammen entfernt `arr destroy` |
| `arr config …` | Einstellungen und Geheimnisse in `.env` zeigen, setzen, übernehmen, siehe [Einstellungen](#9-einstellungen-und-geheimnisse) |
| `arr vpn …` | das VPN betreiben: `status`, `check`, `start`, `stop`, `restart`, `logs`, `config`, `set`, `add`, `remove`, `providers`, siehe [VPN](#5-vpn-und-myanonamouse) |
| `arr proxy …` | Domain und Reverse Proxy: `status`, `setup`, `set`, `add`, `remove`, `snippet`, `check`, siehe [Domain und Reverse Proxy](#6-domain-und-reverse-proxy) |
| `arr docker …` | was Dockhand, Autoheal, Watchtower und der Beszel-Agent mit Docker dürfen: `status`, `full DIENST`, `limited DIENST`, siehe [Docker-Zugang](#docker-zugang) |
| `arr newt …` | Pangolin-Verbindung: `status`, `allow DIENST`, `deny DIENST`, siehe [Pangolin (Newt)](#pangolin-newt) |
| `arr gpu …` | Videos mit der Grafikkarte umrechnen: `status`, `on [intel\|amd\|nvidia]`, `off`, siehe [Grafikkarte und Tdarr](grafikkarte.md) |
| `arr pair …` | zwei Server mit denselben Diensten, fällt einer aus, übernimmt der andere: `setup`, `join`, `status`, `switch`, `code`, `leave`, siehe [Zwei Server](zwei-server.md) |
| `arr custom …` | eigene Dienste: `list`, `edit`, `example`, siehe [eigene Dienste](#8-eigene-dienste) |
| `arr connect [Dienst …] [--in Dienst] [--list]` | die Dienste ineinander und in AudioARR und Filmarr eintragen: alles, einzelne oder X nur in Y; `--list` zeigt Stand und Adressen, siehe [verbinden.md](verbinden.md) |
| `arr credentials [--show-keys]` | die Zugänge, die `arr` angelegt hat |
| `arr urls`, `arr services`, `arr packages` | Listen |
| `arr backup ORDNER [--hot] [--move]` | alles, was `arr` und die Dienste eingestellt haben, als `.tar.gz` sichern; `--move` für den Umzug: danach bleibt hier alles gestoppt |
| `arr restore SICHERUNG` | eine Sicherung zurückspielen, hier oder auf einem neuen Server: die Datei von `arr backup` oder den Ordner, in den Backrest sichert, siehe [Umziehen](#auf-einen-neuen-server-umziehen) |
| `arr backrest [status]` | wie es um die nächtlichen Sicherungen steht; `accept` nimmt eine neue Platte an, siehe [Jede Nacht von selbst](#jede-nacht-von-selbst-backrest) |
| `arr check-vpn` | wie `arr vpn check` |
| `arr destroy [Dienst …]` | Container und Netz entfernen; Einstellungen und Medien bleiben |
| `arr self-update` | `arr` selbst aktualisieren (`git pull`) |

Mit `-y` beantwortet `arr` Rückfragen mit „ja“; das gilt auch für `update`, `remove` und
`destroy`, die sonst nachfragen. Jeder Befehl nimmt `--home ORDNER` für eine andere Installation.

### Die Oberfläche

`arr` ohne Befehl (oder `arr tui`) öffnet in einem Terminal eine Übersicht, wie man sie von
Konsolen-Programmen kennt. Ohne Terminal oder ohne Installation zeigt `arr` wie bisher die Hilfe.

```
 arr  11 von 13 Diensten laufen   CPU 30 % von 400 %   RAM 3,2 GB von 15,7 GB

   Dienst          Zustand             CPU        RAM            Adresse
 ● AudioARR        läuft             0,8 %     213 MB  █         http://192.168.1.20:8585
 ● Audiobookshelf  läuft             1,3 %     267 MB  ██        http://192.168.1.20:13378
 ● Radarr 4K       läuft             0,9 %     174 MB  █         http://192.168.1.20:7879
 ● Jellyfin        läuft             7,4 %     1,2 GB  ████████  http://192.168.1.20:8096
 ○ SABnzbd         gestoppt              –          –            http://192.168.1.20:8080

 Jellyfin: Filme und Serien ansehen
 ↑↓ wählen   Enter Menü   s Start   x Stopp   r Neustart   l Logs   v VPN   c Verbindungen   p Pakete und 4K   n NAS   d Domain und Proxy   b Sichern   z Zwei Server   a Alle   q Ende
```

- **CPU** ist, wie bei `docker stats`, Prozent **eines** Kerns: ein Container, der vier Kerne
  auslastet, zeigt 400 %. In der Kopfzeile steht die Summe und, was alle Kerne zusammen wären.
  **RAM** ist der belegte Arbeitsspeicher; der Balken vergleicht die Dienste untereinander (der
  größte ist voll). Die Werte kommen alle paar Sekunden neu; `o` sortiert nach RAM, dann nach CPU,
  dann wieder in der Reihenfolge von `arr`.
- **Zustand**: *läuft*, *startet* (der Dienst prüft sich noch), *nicht gesund* (seine Prüfung
  schlägt fehl; `l` zeigt das Log), *startet neu* (er stürzt immer wieder ab), *gestoppt* und
  *nicht angelegt* (es gibt noch keinen Container: `s` legt ihn an).
- `s`, `x`, `r` starten, stoppen und starten neu, was gerade markiert ist; `Enter` öffnet dasselbe
  als Menü (Zahlen wählen auch). Die Aktion läuft im Hintergrund, die Zeile unter der Liste sagt, was
  gerade passiert und wie es ausging. Fehlt für das VPN noch etwas, steht das dort, und nichts wird
  gestartet. gluetun nimmt die Dienste in seinem Tunnel mit: ohne gluetun haben sie kein Netz.
- `a` öffnet das Menü für **alle** Dienste (starten, neu starten, stoppen); stoppen und neu starten
  fragen vorher nach.
- `l` zeigt das Log (die letzten 300 Zeilen, es liest mit; Pfeile halten es an, `f` schaltet das
  Mitlesen, `q` geht zurück).
- `v` ist das **VPN**. Ist es eingerichtet, zeigt die Liste eine Spalte „VPN“: *ja* heißt, der Dienst
  geht durch den Tunnel, *nein*, er könnte, tut es aber nicht. `v` (oder im Menü von `Enter`
  „Ins VPN nehmen“ / „Aus dem VPN nehmen“) nimmt den markierten Dienst hinein oder heraus, oder
  schickt alles durchs VPN, oder wieder nur die Downloader. Das startet gluetun und die Dienste im
  Tunnel neu, bei „alles“ fragt die Oberfläche vorher nach. Ist noch kein VPN da, bietet `v` an, es
  einzurichten (`arr add vpn`).
- `c` zeigt die **Verbindungen**: jede Verbindung zwischen den Diensten mit ihrem Stand (✓ eingetragen,
  · offen, ! geht noch nicht, ✎ von Hand), bei den offenen, was zu tun ist, darunter für jeden Dienst
  die Adresse, die du von Hand eintragen würdest (`radarr:7878`, im VPN `gluetun:8081`), und bei
  Newt die Ziele für Pangolin. Pfeile blättern, `r` liest neu, `Enter` verbindet alles, was offen
  ist (`arr connect` mitten in der Oberfläche), `q` geht zurück.
- `n` ist das **NAS**: einrichten, Zustand ansehen und prüfen, neu einbinden, ändern oder
  entfernen, also [`arr nas`](#die-medien-liegen-auf-einem-nas) aus der Oberfläche heraus. Dafür
  wechselt sie kurz ins normale Terminal; Enter bringt dich zurück. Einrichten, Einbinden und
  Entfernen brauchen root (`sudo arr`).
- `d` ist **Domain und Proxy**: ansehen, was gilt, oder neu einstellen, wer der Reverse Proxy ist
  (`arr proxy setup`: Caddy, ein Proxy unter seiner IP-Adresse, nur Newt oder keiner), siehe
  [Domain und Reverse Proxy](#6-domain-und-reverse-proxy). Auch dafür wechselt sie kurz ins normale
  Terminal.
- `b` ist **Sichern und Umzug**: jetzt sichern, für einen neuen Server einpacken oder eine Sicherung
  zurückspielen (`arr backup`, `arr restore`), siehe [Aktualisieren und
  Sichern](#10-aktualisieren-und-sichern). `arr` fragt im normalen Terminal nach dem Ordner oder der
  Datei.
- `z` ist **Zwei Server**: diesen Server zum ersten von zweien machen, danach ansehen, wer dran ist, und
  wechseln (`arr pair`), siehe [Zwei Server](zwei-server.md). Gehört der Server zu einem Paar, steht das
  auch immer unter der Kopfzeile.
- `p` zeigt die **Pakete**, auch Filme und Serien in 4K. Mit der **Leertaste** wählst du ein Paket
  an oder ab (`[x]` heißt: soll installiert sein; was sich ändert, steht dahinter: *kommt dazu*,
  *wird entfernt*), mit **Enter** übernimmst du alles auf einmal, `q` verwirft die Auswahl. Ein
  Paket, das ein anderes braucht (Serien in 4K braucht Serien), lässt sich erst anwählen, wenn das
  andere gewählt ist, und umgekehrt erst abwählen, wenn nichts mehr davon abhängt.

  Das Ergebnis ist `arr add` und `arr remove`, aber **die Oberfläche bleibt**: sie zeigt oben die
  Schritte mit Fortschritt (*Images laden 2 von 5*, *Dienste starten 3 von 5*), darunter, was `arr`
  und `docker compose` melden (mit den Pfeiltasten zum Blättern). Fragt `arr` etwas (der
  VPN-Anbieter, eine Domain, ein Zugangsschlüssel), steht die Frage unten; Enter nimmt den
  Vorschlag, bei Ja/Nein antworten `j` und `n`, Esc bricht ab. Geheimnisse erscheinen als Sterne.
  Am Ende bleibt das Bild stehen, damit man das Ergebnis und einen Fehler lesen kann; Enter geht
  zurück zur Liste.
- `q` (oder Strg+C) beendet; die Dienste laufen weiter. Die Oberfläche braucht mindestens 52 Spalten
  und 10 Zeilen, und das Python-Modul `curses` (bei Debian, Ubuntu, Fedora ist es dabei). Wo es
  fehlt, geht alles auch ohne: `arr status`, `arr start` und die übrigen Befehle.

## 5. VPN und MyAnonamouse

Mit dem Paket `vpn` läuft [gluetun](https://github.com/qdm12/gluetun) als Tunnel. Welche Dienste
durch ihn gehen, wählst du: Vorgabe sind qBittorrent, Prowlarr (und Mousehole, wenn es dabei ist),
du kannst aber jeden Dienst einzeln hineinnehmen oder **alles** durchs VPN schicken (siehe
[Was durchs VPN geht](#was-durchs-vpn-geht)). Was im Tunnel ist, hängt im Netz des Containers
(`network_mode: service:gluetun`): geht der Tunnel aus, hat es keine Verbindung, und es gibt
nichts, das an ihm vorbei ins Netz geht. Die Ports veröffentlicht gluetun, deshalb bleiben die
Adressen von außen gleich. Die anderen Dienste erreichen einen Dienst im Tunnel als
`gluetun:<Port>`, zum Beispiel `gluetun:8081` und `gluetun:9696`; `arr connect` trägt das richtig ein.

```bash
sudo ./install.sh -y --packages audiobooks,vpn --vpn-provider protonvpn \
     --media-dir /srv/media
```

### Was durchs VPN geht

Jeder Dienst von `arr` kann durch den Tunnel, nur gluetun selbst und Caddy nicht (Caddy braucht die
Ports 80 und 443 des Servers). Gewählt wird bei der Installation und später jederzeit:

| Wo | Wie |
|---|---|
| `arr install` im Terminal | nach der Frage nach dem VPN: **1** die Downloader (Vorschlag), **2** alles, was es kann, **3** selbst auswählen (Nummern aus einer Liste) |
| `arr install` ohne Terminal | `--vpn-services all` oder `--vpn-services radarr,sonarr,qbittorrent`; ohne die Angabe die Downloader. `--vpn-services` schaltet `--vpn` mit ein |
| `arr vpn add radarr jellyfin` | diese Dienste ins VPN nehmen und übernehmen |
| `arr vpn remove radarr` | aus dem VPN nehmen. War „alles“ eingestellt, bleibt der Rest drin |
| `arr vpn set --services all` | alles, was es kann (auch was später dazukommt); mit einer Liste statt `all` genau diese |
| `arr vpn set --services qbittorrent,prowlarr,mousehole` | wieder nur die Downloader |
| in der Oberfläche | `v`, siehe [Die Oberfläche](#die-oberfläche) |
| `arr add vpn` | fragt im Terminal dieselbe Frage |

`--no-apply` schreibt nur und startet nichts; `arr config apply` übernimmt später. `arr vpn config`
und `arr config` zeigen, wer im Tunnel ist.

Bevor qBittorrent das VPN verlässt (`arr vpn remove`, `arr vpn set --services`, `arr remove vpn` oder
`v` in der Oberfläche), sagt `arr`, dass es danach mit deiner eigenen IP-Adresse weiterlädt, und
fragt nach. Ohne Terminal bricht es ab; mit `-y` geht es ohne Frage weiter.

Was dabei anders wird, und was du wissen solltest:

- **Adressen**: ein Dienst im Tunnel hat im Netz von `arr` keinen eigenen Namen mehr, die anderen
  erreichen ihn als `gluetun:<Port>` (Radarr als `gluetun:7878`). Hast du Radarr, Sonarr, Seerr,
  Prowlarr und andere schon untereinander verbunden, **stimmen deren Adressen danach nicht mehr**:
  `arr connect --force` trägt sie für AudioARR und Filmarr neu ein, in den anderen Diensten
  (Radarr → qBittorrent, Prowlarr → Radarr, Seerr → Radarr …) änderst du sie selbst; `arr connect`
  fasst dort nichts an, legt aber auch nichts doppelt an und sagt, was dort jetzt stehen müsste.
  Welche Adresse ein Dienst vom anderen aus braucht, zeigt `arr connect --list`. Von außen
  ändert sich nichts: gluetun veröffentlicht dieselben Ports, auch Caddy kennt die neuen Adressen
  (`arr proxy` schreibt sie selbst).
- **Zwei Dienste im Tunnel, ein Netz**: sie teilen sich eine Adresse und können deshalb nicht
  denselben Port belegen, und sie erreichen sich gegenseitig als `localhost:<Port>` (Radarr →
  qBittorrent als `localhost:8081`). Radarr 4K und Sonarr 4K hören im Tunnel auf 7879 und 8990
  statt 7878 und 8989 (`arr` stellt das mit `RADARR__SERVER__PORT` und `SONARR__SERVER__PORT` ein),
  SearXNG auf 8082 statt 8080 (SABnzbd hat 8080). Die Adresse für AudioARR ist dann
  `http://gluetun:8082`. Die Ports, die gluetun selbst braucht (8000, 8888), nimmt kein Dienst.
- **Das Neustarten**: wer ins VPN geht oder es verlässt, ändert, wo sein Port veröffentlicht wird.
  `arr` stoppt dafür gluetun und alle Dienste im Tunnel und legt sie neu an, Docker gibt einen
  Port sonst nicht frei. Das dauert ein paar Sekunden pro Dienst; bei „alles“ also eine Weile.
- **Alles hinter einem Anbieter**: Jellyfin, Seerr und die Apps im Tunnel gehen mit der Adresse des
  VPN-Anbieters ins Netz. Dienste, die Anmeldungen mit Konto oder Herkunft prüfen (Keycloak,
  Seerr → Jellyfin-Konto), sehen auch aus dem Tunnel dieselben Server, nur die öffentliche Adresse
  ist eine andere. Für Dienste, die Adressen im LAN finden sollen (Jellyfin-Gerätesuche, DLNA), ist
  das Netz des Tunnels der falsche Ort; lass sie draußen.
- **`arr vpn check`** fragt aus jedem Dienst nach der Adresse. Dienste, deren Image weder `curl`
  noch `wget` hat (viele Apps), kann es nicht fragen; sie teilen sich aber das Netz von gluetun,
  und das zeigt `check` an. Es meldet das ohne Fehler, solange gluetun selbst ins Netz kommt.

### Welcher Anbieter, welche Zugangsdaten

Im Terminal zeigt `arr install` eine Liste der Anbieter (`arr vpn providers` zeigt sie auch
vorher) und fragt dann genau das, was dieser Anbieter braucht: bei Mullvad den WireGuard-Schlüssel
und die Adresse, bei NordVPN je nach Art den Schlüssel oder die Service-Zugangsdaten, bei AirVPN
drei Werte aus dem Config Generator. Über jeder Frage steht, wo man den Wert findet. Ohne Terminal
gibst du den Anbieter mit `--vpn-provider` (das schaltet `--vpn` gleich mit ein) und die Werte als
Umgebungsvariable mit.

| Anbieter (`--vpn-provider`) | WireGuard | OpenVPN | Port-Weiterleitung |
|---|---|---|---|
| `protonvpn` | Schlüssel | Benutzername, Passwort (nicht das Konto-Login) | ja |
| `mullvad` | Schlüssel, Adresse | gibt es nicht mehr (Mullvad hat es 2026 abgeschaltet) | nein |
| `nordvpn` | Schlüssel | Service-Zugangsdaten (nicht E-Mail und Passwort) | nein |
| `private internet access` (`pia`) | über „custom“ | Benutzername, Passwort | ja |
| `surfshark` | Schlüssel, Adresse | Benutzername, Passwort | nein |
| `windscribe` | Schlüssel, Adresse, Preshared Key | Benutzername, Passwort | nein |
| `ivpn` | Schlüssel, Adresse | Account-ID (dann ohne Passwort) oder E-Mail und Passwort | nein |
| `airvpn` | Schlüssel, Preshared Key, Adresse | braucht Zertifikate: nur WireGuard | nein |
| `fastestvpn` | Schlüssel, Adresse | Benutzername, Passwort | nein |
| `perfect privacy`, `privatevpn` | | Benutzername, Passwort | ja |
| `expressvpn`, `cyberghost`, `ipvanish`, `torguard`, `purevpn`, `vyprvpn`, `hidemyass`, `privado`, `slickvpn`, `giganews`, `vpn unlimited` | | Benutzername, Passwort | nein |
| `vpnsecure` | | das Passwort des Kontos | nein |
| `custom` | Server (IP, Port, öffentlicher Schlüssel), dein Schlüssel und deine Adresse | die `.ovpn`-Datei | nein |

Aus der Tabelle: wo es beide Arten gibt, empfiehlt `arr` WireGuard (schneller); mit `--vpn-type
openvpn` nimmst du die andere. Fragt man für eine Art, die der Anbieter nicht hat, sagt `arr` das.
Die Tabelle folgt der [gluetun-Wiki](https://github.com/qdm12/gluetun-wiki/tree/main/setup/providers);
dort steht auch, wo man bei jedem Anbieter die Werte holt (und was es an Filtern gibt).

**Ein Anbieter, den die Liste nicht kennt**, geht trotzdem, wenn gluetun ihn kennt: Name angeben,
`arr` fragt dann nach dem Üblichen (WireGuard-Schlüssel und -Adresse, oder Benutzer und Passwort).
**Ein eigener Server oder ein Anbieter ohne Eintrag** läuft als `custom`:

```bash
# WireGuard: die Werte aus der Konfigurationsdatei des Anbieters, als Umgebungsvariable
ARR_VPN_WIREGUARD_ENDPOINT_IP=203.0.113.9 ARR_VPN_WIREGUARD_PUBLIC_KEY=… \
ARR_VPN_WIREGUARD_PRIVATE_KEY=… ARR_VPN_WIREGUARD_ADDRESSES=10.8.0.2/32 \
  sudo -E ./install.sh -y --packages audiobooks --vpn-provider custom --vpn-type wireguard
# OpenVPN: die Datei (alles muss in ihr stehen, auch Zertifikate)
sudo ./install.sh -y --packages audiobooks --vpn-provider custom --vpn-type openvpn \
     --vpn-ovpn /pfad/zu/meinem-vpn.ovpn
```

`arr` kopiert die Datei nach `<Konfigurationsordner>/gluetun/custom.ovpn` (nur für den Besitzer
lesbar, denn sie enthält oft Schlüssel).

Die Zugangsdaten gehören nicht in die Befehlszeile (sie stünden in der Prozessliste). `arr` fragt im
Terminal danach (die Eingabe bleibt unsichtbar), oder du gibst sie als Umgebungsvariable mit,
`ARR_VPN_` und der Name der Variable von gluetun:

| Variable | Wofür |
|---|---|
| `ARR_WIREGUARD_KEY` (auch `ARR_VPN_WIREGUARD_PRIVATE_KEY`) | WireGuard: der private Schlüssel |
| `ARR_WIREGUARD_ADDRESSES` (auch `ARR_VPN_WIREGUARD_ADDRESSES`) | WireGuard: die Adresse, zum Beispiel `10.2.0.2/32` |
| `ARR_VPN_USER`, `ARR_VPN_PASSWORD` | OpenVPN: Benutzername und Passwort |
| `ARR_VPN_WIREGUARD_PRESHARED_KEY` und alle anderen | `ARR_VPN_` plus der Name bei gluetun, auch `ARR_VPN_OPENVPN_KEY_PASSPHRASE` und so weiter |
| `ARR_VPN_PROVIDER`, `ARR_VPN_TYPE` | statt `--vpn-provider` und `--vpn-type` |

Sie landen in `.env` (nur für den Besitzer lesbar), nie in `compose.yaml`.

**Anbieter wechseln** (`arr vpn set --provider mullvad`): `arr` entfernt die Zugangsdaten des alten
Anbieters aus `.env` und fragt die des neuen. Sonst ginge der Schlüssel von Proton an Mullvad.

### `arr vpn`: das VPN im Alltag

| Befehl | Was er tut |
|---|---|
| `arr vpn` oder `arr vpn status` | Zustand von gluetun und den Diensten im Tunnel, die Adresse im Tunnel, bei Port-Weiterleitung der weitergeleitete Port |
| `arr vpn check` | fragt eine „Wie ist meine Adresse“-Seite vom Server und aus jedem Dienst im Tunnel; meldet, wenn einer die echte Adresse des Servers zeigt, nicht läuft oder nicht ins Netz kommt. Endet dann mit Fehlercode 1, taugt also für ein Skript oder einen Cron-Job. Ebenso, wenn der Server seine eigene Adresse nicht herausfindet: ohne Vergleich sagt `arr` „Nicht prüfbar“ |
| `arr vpn start`, `stop`, `restart` | gluetun und die Dienste im Tunnel zusammen (beim Stoppen zuerst die Dienste) |
| `arr vpn logs [-f] [--tail N]` | das Log von gluetun |
| `arr vpn config` | die **aktuelle Einstellung von gluetun**: was in `arr.json` und `.env` steht (Anbieter, Art, Länder, Port-Weiterleitung, Dienste im Tunnel, HTTP-Proxy) und was im laufenden Container wirklich eingestellt ist; weichen beide ab, sagt es das und nennt `arr config apply`. Schlüssel und Passwörter zeigt es nie, nur „gesetzt“ oder „FEHLT“ |
| `arr vpn set …` | Einstellungen ändern und übernehmen (Container neu erstellen): `--provider`, `--type wireguard\|openvpn`, `--countries Germany,Netherlands`, `--port-forwarding on\|off`, `--ovpn DATEI` (Anbieter `custom`), `--services qbittorrent,prowlarr,mousehole` oder `--services all`; `--no-apply` schreibt nur |
| `arr vpn add Dienst …`, `arr vpn remove Dienst …` | einzelne Dienste ins VPN nehmen oder herausnehmen, siehe [Was durchs VPN geht](#was-durchs-vpn-geht); `--no-apply` schreibt nur |
| `arr vpn providers` | die Anbieter, die `arr` kennt, mit WireGuard/OpenVPN und Port-Weiterleitung (geht auch vor der Installation) |

Der Schlüssel selbst: `arr config set WIREGUARD_PRIVATE_KEY` (fragt ohne Echo; siehe
[Einstellungen](#9-einstellungen-und-geheimnisse)), danach `arr config apply`.

Port-Weiterleitung (für Torrents oft nützlich) schaltet `arr vpn set --port-forwarding on` ein, oder
die Frage bei der Installation (`--vpn-port-forwarding on`). `gluetun` kann sie bei Proton VPN,
Private Internet Access, Perfect Privacy und PrivateVPN; bei den anderen bleibt „on“ ohne Wirkung,
und `arr` sagt es. Für die Anbieter, bei denen nur bestimmte Server sie anbieten (Proton, PIA),
setzt `arr` `PORT_FORWARD_ONLY=on` mit, und bei Proton mit OpenVPN hängt es `+pmp` an den
Benutzernamen (bei Proton mit WireGuard muss „NAT-PMP“ beim Erzeugen der Konfiguration an sein).
`arr vpn status` zeigt dann den Port, den der Anbieter vergeben hat. Den Port in qBittorrent
einzutragen übernimmt `arr` nicht.

AudioARRs Anfragen an MyAnonamouse können durch denselben Tunnel gehen: gluetun hat einen
HTTP-Proxy, den die anderen Container unter `gluetun:8888` erreichen. Er verlangt eine Anmeldung, damit
nicht jeder Container im Netz über dein VPN ins Internet kommt. Die ganze Adresse mit Benutzer und
Passwort (`http://arr:…@gluetun:8888`) zeigt `arr credentials`; genau so trägst du sie in AudioARR ein
(der Weg über den Proxy ist von `arr` aus nicht ausprobiert).

### MyAnonamouse: Mousehole

MyAnonamouse (MAM) bindet eine Sitzung an die Adresse, von der du kommst. Wechselt die Adresse
(bei einem VPN jedes Mal, wenn der Tunnel neu aufgebaut wird), muss MAM die neue erfahren.
[Mousehole](https://hub.docker.com/r/tmmrtn/mousehole) macht das: es meldet die aktuelle Adresse in
einem festen Takt an MAM (Vorgabe alle 5 Minuten).

```bash
arr add mam        # bei der Installation: --packages audiobooks,vpn,mam
```

- Mousehole braucht das Paket `audiobooks`. Mit dem Paket `vpn` läuft es **im Tunnel**, so sieht MAM
  dieselbe Adresse wie bei qBittorrent. Ohne VPN hat es einen eigenen Port.
- Die Weboberfläche ist `http://<Server-IP>:5010`. Das Passwort (`MOUSEHOLE_AUTH_PASSWORD`) hat
  `arr` zufällig erzeugt und in `.env` geschrieben; `arr credentials` zeigt es.
- **Von Hand bleibt der MAM-Cookie**: bei MAM unter Preferences → Security eine neue Sitzung
  für die Adresse des Servers anlegen und den Cookie in der Mousehole-Oberfläche eintragen. `arr`
  kann das nicht für dich tun, der Cookie gehört zu deinem MAM-Konto.
- Mousehole lässt nur Anfragen zu, deren Hostname es kennt. `arr` trägt `localhost` und die IP des
  Servers ein (`MOUSEHOLE_ALLOWED_HOSTS` in `.env`). Rufst du es über einen Namen oder hinter einem
  Reverse-Proxy auf, kommt der Name dazu:
  ```bash
  arr config set MOUSEHOLE_ALLOWED_HOSTS "localhost,127.0.0.1,192.168.1.10,mousehole.example.org"
  arr config apply
  ```
- Die Dateien von Mousehole liegen in `config/mousehole/`.

## 6. Domain und Reverse Proxy

Mit einer Domain sind die Apps unter eigenen Namen mit HTTPS erreichbar (`jellyfin.media.example.com`
statt `http://192.168.1.10:8096`), auch von außen, ohne dass man sich Ports merken muss. Dafür steht
ein **Reverse Proxy** vor den Diensten: ein Programm, das den Namen aus der Adresse liest und die
Anfrage an den richtigen Dienst weiterreicht und das HTTPS macht. `arr` kann ihn selbst
mitinstallieren ([Caddy](https://caddyserver.com), holt die Zertifikate bei Let's Encrypt von allein)
oder dir sagen, was du in einen Proxy einträgst, den du schon hast.

**Wer der Proxy ist, stellst du ein**, bei der Installation und später jederzeit mit
`arr proxy setup` (fragt) oder `arr proxy set`:

| Proxy | Einstellen mit | Wem AudioARR und Filmarr glauben |
|---|---|---|
| Caddy von `arr` | `--mode caddy` | nur dem Container `caddy` |
| ein eigener unter seiner IP-Adresse | `--ip 192.168.1.5` | nur dieser Adresse |
| nur Newt (Pangolin) | `--mode newt` | nur dem Container `newt` |
| keiner | `--mode none` | niemandem |

„Glauben“ heißt: Hinter einem Proxy sieht eine App nur ihn. Er schreibt darum dazu, wer der Besucher
ist (`X-Forwarded-For`) und dass er über HTTPS kam (`X-Forwarded-Proto`). Das kann jeder andere auch
schreiben; AudioARR und Filmarr nehmen es deshalb nur von dem Proxy an, der hier eingestellt ist.
**Gesperrt wird damit nichts:** Im eigenen Netz bleiben die Dienste unter ihren Ports erreichbar
(`http://192.168.1.10:8585`), nur gilt dort, was die Verbindung selbst sagt.

`arr install` fragt danach, wenn du es nicht schon mit `--domain` gesagt hast:

```
Sollen die Apps auch über eine Domain erreichbar sein (zum Beispiel mit HTTPS)?
  Ja: den Namen oder die Adresse nennen, zum Beispiel media.example.com. …
Domain (Enter: keine): https://media.example.com/

Wer macht den Zugriff von außen (Reverse Proxy)?
  1) Caddy von arr (Zertifikate von Let's Encrypt, alles automatisch)
  2) Ein Proxy, den es schon gibt (nginx, Traefik, Nginx Proxy Manager …), unter
     seiner IP-Adresse: arr sagt, was dort einzutragen ist
  3) Keiner. Die Domain wird nur gemerkt
Nummer [1]:
```

Mit dem Paket `newt` gibt es dazu „Nur Newt (Pangolin), kein anderer Proxy“, und das ist dann der
Vorschlag. Bei einem eigenen Proxy (2) fragt `arr` nach seiner IP-Adresse.

Eine ganze Adresse wie `https://media.example.com/start` ist recht; `arr` macht den Namen daraus
(`media.example.com`). Eine IP-Adresse, ein Port und `*.…` gehen hier nicht: Zertifikate gibt es nur
für Namen, und `arr` bildet die Namen der Dienste selbst. **Enter bei der Domain: kein Proxy** (mit
dem Paket `newt`: Newt), alles bleibt wie ohne diesen Abschnitt. Sind auf dem Server die Ports 80 und 443 schon belegt, schlägt
`arr` den eigenen Proxy (2) vor, denn Caddy von `arr` braucht beide.

Ohne Fragen:

```bash
sudo ./install.sh -y --packages audiobooks,movies,requests \
     --domain media.example.com --proxy caddy --proxy-email du@example.com
```

`--proxy` ist `caddy`, `external`, `newt` oder `none`. Ohne `--proxy` ist es `external`, wenn
`--proxy-ip` dabei ist, sonst `newt`, wenn das Paket `newt` dabei ist, sonst `caddy`, wenn es eine
Domain gibt. `--proxy-ip` ist die Adresse eines eigenen Proxys, `--proxy-tls` ist `auto`,
`internal` oder `off` (unten). Als Umgebungsvariablen gehen `ARR_DOMAIN`, `ARR_PROXY`,
`ARR_PROXY_IP`, `ARR_PROXY_TLS` und `ARR_PROXY_EMAIL`.

### Welche Namen es gibt

Jeder Dienst bekommt `<dienst>.<domain>`: bei `media.example.com` also `jellyfin.media.example.com`,
`seerr.…`, `audiobookshelf.…`, `audioarr.…`, `filmarr.…`. Ein anderer Name geht pro Dienst:
`arr proxy set --host jellyfin=kino.example.org`.

**Angeboten wird nur, was für Leute gedacht ist**: Jellyfin, Seerr, Audiobookshelf, AudioARR und
Filmarr. **Radarr, Sonarr, Prowlarr, Bazarr, qBittorrent, SABnzbd und Mousehole bleiben draußen**,
mit Absicht: Das sind Verwaltungswerkzeuge, und viele lassen sich so einstellen, dass sie Zugriffe
aus dem „lokalen Netz“ ohne Anmeldung zulassen. Über den Proxy kommt aber jeder Besucher aus dem
lokalen Netz des Servers an, wer die Adresse kennt, wäre also ohne Anmeldung drin. Willst du so einen
Dienst trotzdem von außen haben, sagst du es ausdrücklich (`arr proxy add radarr`, `arr` fragt nach
und warnt) und siehst dort zuerst nach, dass die Anmeldung für alle gilt (in Radarr, Sonarr und
Prowlarr: Settings → General → Authentication Required: „Enabled“, so ist es
[nach `arr connect`](#die-anmeldungen-der-verwaltungswerkzeuge)). Besser: nicht freigeben und per VPN
(WireGuard) ins Heimnetz gehen.

Kommt später ein Dienst für Leute dazu (`arr add requests`), wird er mit angeboten.

### Erst einrichten, dann öffnen

**Jellyfin, Audiobookshelf und Seerr** machen den zum Admin, der sie zuerst öffnet. Unter einem
öffentlichen Namen könnte das jeder sein. Deshalb kommt `arr connect` allen zuvor und legt den Admin
an, bei einer neuen Installation von selbst (siehe
[Die Konten](#die-konten-in-jellyfin-audiobookshelf-und-seerr)).

**Caddy von `arr`** hält ihre Namen bis dahin geschlossen: Wer sie aufruft, sieht nur „noch nicht
eingerichtet“. `arr connect` öffnet sie im selben Lauf. In **deinen eigenen Proxy** und in
**Pangolin** trägst du sie erst danach ein; `arr proxy` nennt die, die noch nicht eingerichtet sind.
AudioARR und Filmarr brauchen das nicht, sie verlangen bei der Einrichtung einen Code aus ihrem Log.

Willst du einen der drei lieber selbst einrichten, installiere mit `--no-connect` und öffne ihn im
eigenen Netz unter der Adresse des Servers (`arr urls`, zum Beispiel `http://192.168.1.10:8096`). Bei
einem gemieteten Server geht das über einen SSH-Tunnel: `ssh -L 8096:127.0.0.1:8096 du@server`, dann
`http://localhost:8096`. Danach `arr connect`: es lässt dein Konto, wie es ist.

### Caddy von arr

Das Paket `proxy` fügt den Container `caddy` hinzu (Ports 80, 443 TCP und 443 UDP für HTTP/3).
`arr` schreibt seine Caddyfile selbst: `config/caddy/etc/Caddyfile`, bei jedem Lauf neu, also dort
nichts ändern. Eigene Seiten für Caddy kommen als `*.caddy`-Dateien in `config/caddy/etc/custom/`,
die werden mit eingelesen und von `arr` nie angefasst. Die Zertifikate liegen in
`config/caddy/data` und bleiben bei einem neuen Container erhalten. Ändert sich die Auswahl,
lädt `arr` die Caddyfile ohne Unterbrechung neu.

Damit Let's Encrypt ein Zertifikat gibt, braucht es zwei Dinge außerhalb von `arr`:

1. **DNS:** jeder Name muss auf deinen Server zeigen. Ein Eintrag `*.media.example.com` (A, bei IPv6
   AAAA) auf die öffentliche Adresse deckt alle ab; oder je einen pro Dienst. `arr proxy check`
   schaut nach, ob die Namen auf diesen Server zeigen.
2. **Router:** die Ports 80 und 443 (443 auch als UDP) aus dem Internet an den Server
   weiterleiten. Let's Encrypt prüft darüber, dass dir der Name gehört.

`--proxy-email` ist die Adresse, an die Let's Encrypt schreibt, wenn ein Zertifikat ausläuft (kein
Muss, aber empfohlen).

Zertifikate (`--proxy-tls`, später `arr proxy set --tls …`):

| Wert | Was |
|---|---|
| `auto` | Zertifikate von Let's Encrypt. Browser vertrauen ihnen sofort. Braucht Internet, DNS und die Ports von oben |
| `internal` | Caddys eigene Zertifizierungsstelle, für ein Netz ohne Internet (eigene Namen im Heimnetz). Browser warnen, bis du `config/caddy/data/caddy/pki/authorities/local/root.crt` auf den Geräten installierst |
| `off` | kein HTTPS, nur http. Nur im eigenen Netz oder hinter einem anderen Proxy, der HTTPS macht |

### Ein eigener Proxy

Nenne `arr` die IP-Adresse, unter der dein Proxy läuft:

```bash
arr proxy set --ip 192.168.1.5        # ein Proxy auf einem anderen Rechner
arr proxy set --ip 127.0.0.1          # er läuft auf diesem Server, auch in einem Container
arr proxy set --mode external --ip 192.168.1.5    # statt Caddy oder Newt
```

- Gemeint ist die Adresse, **von der aus der Proxy die Dienste aufruft** (IPv4), nicht die
  öffentliche. Mehrere gehen mit Komma. Ein ganzes Netz (`192.168.1.0/24`) geht auch, dann gilt aber
  jeder Rechner darin als der Proxy, und `arr` warnt.
- `127.0.0.1` steht für „dieser Server“: `arr` übersetzt es in die Adresse, unter der die Container
  den Server sehen (die erste aus `ARR_SUBNET`, `172.29.60.1`). Von dort kommt auch ein Proxy, der
  hier in einem eigenen Container läuft, etwa der Nginx Proxy Manager. Dann gilt aber alles, was auf
  diesem Server läuft, als der Proxy.
- Ruft der Proxy auf diesem Server die Dienste unter der Adresse des Servers im Netz auf
  (`192.168.1.10:8585`), nimm diese; `127.0.0.1` ist dann mit dabei.
- Eine Domain braucht es dafür nicht. Mit Domain nennt `arr` auch die Namen und was einzutragen ist.
- `arr proxy set --ip ""` nimmt die Adresse wieder weg.

`arr` schreibt nichts für diesen Proxy, aber es sagt dir genau, was dort einzutragen ist (dafür die
Domain nennen: `arr proxy set --domain media.example.com`):

```bash
arr proxy snippet            # Tabelle: Name -> Adresse
arr proxy snippet nginx      # ein server-Block je Name (mit WebSocket)
arr proxy snippet caddy      # ein Block je Name für einen vorhandenen Caddy
arr proxy snippet nginx --target 192.168.1.10   # läuft der Proxy auf einem anderen Rechner
```

Der Proxy erreicht die Dienste auf den Ports, die `arr urls` nennt (`127.0.0.1:8096`, wenn er auf
demselben Server läuft). HTTPS, Zertifikate und DNS sind dann deine Sache; für nginx zum Beispiel
`certbot --nginx -d jellyfin.media.example.com`.

### Nur Newt

Kommen die Besucher über [Pangolin](#pangolin-newt), ist Newt der Proxy. Mit dem Paket `newt` stellt
`arr install` das von selbst so ein, `arr add newt` auch, wenn es noch keinen Proxy gibt. Bei einer
Installation, in der Newt schon läuft:

```bash
arr proxy set --mode newt
```

Dann glauben AudioARR und Filmarr nur dem Container von Newt. Er hat dafür in seinem Netz eine feste
Adresse (die letzte aus `ARR_NEWT_SUBNET`, vorgegeben `172.29.61.254`). Was Newt erreichen darf,
bestimmst du mit `arr newt allow` und `arr newt deny`, die Namen legst du in Pangolin an;
`arr proxy add`, `remove` und `snippet` gibt es darum hier nicht. Die Domain ist ein Angebot: Mit
`arr proxy set --domain media.example.com` zeigen `arr proxy` und `arr urls` die Namen, und
`arr proxy check` schaut nach, ob es DNS-Einträge dafür gibt.

Newt kann auch neben einem anderen Proxy laufen (`--mode caddy` oder `--ip …`). Dann glauben die
Apps nur dem anderen, und Besucher über Newt erscheinen unter der Adresse von Newt.

### `arr proxy` im Alltag

| Befehl | Was er tut |
|---|---|
| `arr proxy` | zeigt Domain, Proxy, Zertifikate, alle Namen, wem die Apps glauben und was bei ihnen noch einzustellen ist |
| `arr proxy setup` | fragt, wer der Proxy ist, nach seiner Adresse und der Domain (in der Oberfläche: `d`) |
| `arr proxy set --domain D --mode caddy\|external\|newt\|none` | Domain und Proxy ändern (auch nachträglich einrichten) |
| `arr proxy set --ip ADRESSE` | die Adresse eines eigenen Proxys; gibt es noch keinen Proxy, wird er damit eingestellt |
| `arr proxy set --tls auto\|internal\|off --email ADRESSE` | Zertifikate und die Adresse für Let's Encrypt |
| `arr proxy set --host DIENST=NAME` | einem Dienst einen anderen Namen geben |
| `arr proxy add DIENST …` | noch einen Dienst anbieten (Verwaltungswerkzeuge nur nach Rückfrage, mit `-y` ohne) |
| `arr proxy remove DIENST …` | einen Dienst nicht mehr anbieten |
| `arr proxy snippet [nginx\|caddy]` | was ein eigener Proxy braucht |
| `arr proxy check` | zeigt, auf welche Adresse die Namen zeigen, und ob es dieser Server ist |

`set`, `add` und `remove` schreiben die Dateien neu und übernehmen es sofort; `--no-apply` schreibt
nur (`arr config apply` übernimmt). Domain und Adresse stehen in `.env` (`ARR_DOMAIN`,
`ARR_PROXY_IP`), und `arr config set ARR_DOMAIN …` geht auch. `ARR_PROXY_TRUSTED`, `ARR_CADDY_IP`
und `ARR_NEWT_IP` darin rechnet `arr` bei jedem Lauf selbst aus. `arr urls` zeigt die Namen unter den Adressen mit IP.
Was `arr` angeboten hat, steht in `arr.json` (`proxy_services`, `proxy_hosts`).

### Was in den Apps noch zu tun ist

- **Jellyfin:** Dashboard → Netzwerk → „Bekannte Proxys“: die Adresse eintragen, die `arr proxy`
  nennt (Caddy `172.29.60.254`, Newt `172.29.61.254`, sonst die deines Proxys), sonst sieht Jellyfin
  nur die Adresse des Proxys und nicht die der Besucher.
- **Seerr:** Einstellungen → Allgemein: die Anwendungs-URL eintragen und die Proxy-Unterstützung
  einschalten.
- **Audiobookshelf, AudioARR, Filmarr:** Melden sie sich über Keycloak (OpenID) an, muss die neue
  Adresse dort als gültige Rückkehr-Adresse des Clients stehen. Welchem Proxy AudioARR und Filmarr
  glauben, stellt `arr` selbst ein (`FORWARDED_ALLOW_IPS` in der Compose-Datei).
- **Mousehole:** Wird es angeboten, trägt `arr` seinen Namen in `MOUSEHOLE_ALLOWED_HOSTS` ein.

Ausprobiert ist das mit echten Containern (Caddy, Newt, ein Proxy auf dem Server), auch vor Diensten
im VPN, aber **noch nicht mit einem echten Zertifikat und einem echten Namen** und ohne echtes
Pangolin.

### Pangolin (Newt)

[Pangolin](https://github.com/fosrl/pangolin) macht Dienste von außen erreichbar, **ohne dass auf
dem Server Ports offen sind**: Pangolin läuft auf einem Server im Netz (eigener oder
Pangolin Cloud), und **Newt** auf deinem Server baut die Verbindung dorthin auf. Pangolin sagt Newt
dann „öffne eine Verbindung zu `jellyfin:8096`“, und Newt tut es. Was Newt erreichen kann, kann also
auch jeder erreichen, der dein Pangolin-Konto oder das Newt-Secret hat. Darum hält `arr` es klein:

- Newt läuft in einem **eigenen Docker-Netz `arr_newt`** und in keinem anderen.
- In dieses Netz kommen **nur die Dienste, die du freigibst**. Vorgabe: die Dienste für Leute
  (Jellyfin, Seerr, Audiobookshelf, AudioARR, Filmarr, soweit installiert). Radarr, Sonarr,
  Prowlarr, qBittorrent, Dockhand und Co. sind für Newt nicht erreichbar, bis du sie freigibst.
- Newt bekommt **keinen Docker-Zugang, kein Host-Netz, keine Rechte und keine Ports**
  (`cap_drop: ALL`, `no-new-privileges`).

```bash
sudo ./install.sh -y --packages movies,requests,newt \
     --newt-endpoint https://pangolin.example.com --newt-id ABC123 \
     --newt-services jellyfin,seerr            # das Secret: ARR_NEWT_SECRET in der Umgebung
```

`arr install` fragt nach der Adresse von Pangolin (Vorgabe `https://app.pangolin.net`), der **ID**
und dem **Secret** der Site (in Pangolin: Sites → Site anlegen → Newt) und danach, was Newt
erreichen darf. Das Secret kommt nie in die Befehlszeile: Eingabe ohne Anzeige oder `ARR_NEWT_SECRET` in
der Umgebung; `arr` schreibt es in `.env` (`0600`), dort ändert es `arr config set NEWT_SECRET`.
Nachträglich:

| Befehl | Was er tut |
|---|---|
| `arr newt` oder `arr newt status` | Adresse von Pangolin, ID, ob Newt läuft, die Dienste mit der Adresse für Pangolin (`http://jellyfin:8096`), was nicht erreichbar ist, Warnungen |
| `arr newt allow DIENST …` | einen Dienst freigeben (Verwaltungswerkzeuge nur nach Rückfrage, mit `-y` ohne) |
| `arr newt deny DIENST …` | die Freigabe zurücknehmen |

`allow` und `deny` schreiben die Dateien neu und übernehmen es sofort; `--no-apply` schreibt nur.
Soll AudioARR und Filmarr nur Newt sagen dürfen, wer der Besucher ist: siehe [Nur Newt](#nur-newt).
Dienste, die später mit `arr add` kommen und für Leute gedacht sind, werden mit freigegeben.

In Pangolin legst du dann pro Dienst eine **Ressource** an: Ziel ist die Site mit diesem Newt,
Methode `http`, als Adresse und Port die Zeile aus `arr newt status`. Der Port ist der im
Container, nicht der auf dem Server veröffentlichte. **Anmeldung für die Ressource einschalten**
(Pangolin hat eine eigene), vor allem bei Verwaltungswerkzeugen: viele Dienste lassen Zugriffe aus
dem „lokalen Netz“ ohne Anmeldung zu, und für sie kommt Newt aus dem lokalen Netz.

**Dienste im VPN-Tunnel:** gibst du einen Dienst frei, der im VPN läuft, tritt gluetun dem Netz
`arr_newt` bei, und Newt erreicht ihn unter `gluetun:<Port>`. Weil sich alle Dienste im Tunnel eine
Adresse teilen, erreicht Newt dann **alles**, was im Tunnel läuft. `arr newt status` warnt davor;
besser den Dienst aus dem Tunnel nehmen (`arr vpn remove NAME`).

**Was `arr_newt` nicht verhindert:** Newt darf ins Internet, ins Heimnetz und an die Ports, die der
Server selbst veröffentlicht (über die Adresse des Docker-Hosts). Dasselbe gilt für jeden anderen
Container. Das zu sperren ist eine Regel in der Firewall des Servers; `arr` schreibt keine. Läuft der
Server als VM oder Container unter Proxmox, setzt du sie dort: Proxmox selbst (Port 8006 und 22), Router
und NAS sollte er nur erreichen, wo er es braucht.

**Zwei Server?** Pangolin nimmt für eine Ressource zwei Ziele und merkt selbst, welcher Server gerade
antwortet, siehe [Zwei Server](zwei-server.md#pangolin).

Nicht probiert ist die Verbindung selbst, mit einem echten Pangolin ([Entwicklung](entwicklung.md)).

## 7. Nach der Installation: was von Hand bleibt

`arr` richtet die Dienste ein und **verbindet sie**: `arr connect` legt die ersten Konten und die
Bibliotheken an, trägt Download-Clients, Prowlarr, Bazarr, Seerr und FlareSolverr in Radarr, Sonarr
und einander ein und, wenn sie dabei sind, alle in AudioARR und Filmarr (siehe
[verbinden.md](verbinden.md)). Von Hand bleiben die Indexer, die Qualitätsprofile und die Benutzer für
andere Leute.

### Die Konten in Jellyfin, Audiobookshelf und Seerr

Diese drei fragen beim ersten Öffnen nach einem Admin. `arr connect` nimmt dir das ab; bei der
Installation passiert es von selbst:

| Dienst | Konto | Bibliotheken |
|---|---|---|
| Jellyfin | „admin“ | „Filme“ (`/data/movies`), „Serien“ (`/data/tv`), mit den 4K-Paketen „Filme 4K“ und „Serien 4K“. Titel und Beschreibungen auf Deutsch, von TheMovieDb |
| Audiobookshelf | „admin“ | „Hörbücher“ (`/data/books`), mit AudioARR auch „E-Books“ (`/data/ebooks`). Angaben zu den Büchern von Audible Deutschland |
| Seerr | der „admin“ aus Jellyfin, mit demselben Passwort (bei der Anmeldung Jellyfin wählen) | alle aus Jellyfin |

- **Die Passwörter** sind zufällig, jedes ein eigenes: `arr credentials` zeigt sie. Am Fernseher musst
  du das von Jellyfin nicht tippen: dort „Quick Connect“ wählen und den Code im Browser eingeben (in
  Jellyfin oben rechts im Benutzermenü).
- **Ändern** kannst du Namen und Passwort jederzeit. `arr` und die anderen Dienste arbeiten mit
  API-Schlüsseln (in Jellyfin und Audiobookshelf heißt er „arr“, den bitte nicht löschen); nur zeigt
  `arr credentials` dann noch das alte Passwort.
- **Für die Familie** legst du in Jellyfin (Dashboard → Benutzer) und Audiobookshelf (Einstellungen →
  Benutzer) eigene Konten an. Wer eins in Jellyfin hat, kann sich damit auch in Seerr anmelden.
- **Was du selbst eingerichtet hast, bleibt.** Hat der Dienst schon einen Admin, legt `arr` dort
  keinen an und lässt deine Bibliotheken in Ruhe. Nur wenn noch gar keine da ist und `arr` einen
  API-Schlüssel hat, legt es seine an.
- **Eine Bibliothek, die du löschst**, kommt nicht von selbst wieder. Neu anlegen:
  `arr connect jellyfin --force`. Nimmst du später ein Paket dazu (`arr add movies4k`), legt der
  nächste `arr connect` die fehlende Bibliothek an und zeigt sie auch Seerr.
- **E-Books** liest man in Audiobookshelf im Browser oder in der App. Ob sich Leute welche wünschen
  dürfen, schaltest du in AudioARR ein (Einstellungen → Wunsch-Portal); den Ordner trägt `arr` dort
  ein, sobald Audiobookshelf eine Bibliothek dafür hat.

### Die Anmeldungen der Verwaltungswerkzeuge

Radarr, Sonarr, Prowlarr, Bazarr und SABnzbd lassen von sich aus **jeden im Netz** auf ihre Seite,
und dort steht auch ihr API-Key. `arr connect` richtet deshalb in jedem von ihnen eine Anmeldung ein,
wenn dort noch keine ist: Benutzer **„arr“**, ein eigenes zufälliges Passwort pro Dienst. Bei der
Installation passiert das von selbst, `arr credentials` zeigt die Passwörter.

- Eine Anmeldung, die du selbst eingestellt hast, bleibt, wie sie ist.
- Benutzer und Passwort kannst du im Dienst jederzeit ändern. `arr` und die anderen Dienste brauchen
  sie nicht, sie arbeiten mit dem API-Key; nur zeigt `arr credentials` dann noch das alte Passwort.
- Schaltest du die Anmeldung wieder aus, sagt `arr connect` es dir, richtet sie aber nicht von sich
  aus neu ein. Das geht mit `arr connect radarr --force`.
- Bei einer Installation, die es schon gab, bevor `arr` das konnte, und nach `arr add` richtet sie der
  nächste `arr connect` ein.
- Dockhand hat keinen API-Key: es bekommt die Anmeldung schon bei `arr add`.

### Die Schritte

In dieser Reihenfolge geht es am glattesten (die Schritte zu AudioARR und Filmarr sind nur für die,
die sie installiert haben):

1. **Jellyfin** (`:8096`), **Audiobookshelf** (`:13378`), **Seerr** (`:5055`): fertig eingerichtet,
   anmelden mit den Zugängen aus `arr credentials`. In Seerr prüfen, ob dir das Qualitätsprofil gefällt,
   das `arr` für Anfragen eingetragen hat (Einstellungen → Dienste). Hast du einen davon
   [selbst eingerichtet](#wenn-du-einen-dienst-selbst-eingerichtet-hast), fehlt noch ein Schritt.
2. **Prowlarr** (`:9696`): **Indexer eintragen.** Das ist deine Sache. Radarr und Sonarr trägt
   `arr connect` als Apps ein (Prowlarr gibt die Indexer dann weiter); hast du FlareSolverr, bekommt
   jeder Indexer, der hinter Cloudflare sitzt, in Prowlarr den Tag `flaresolverr`.
3. **qBittorrent**: `arr` legt beim ersten Start den Zugang „arr“ mit zufälligem Passwort an und
   setzt den Download-Ordner auf `/data/downloads/torrents` (`arr credentials` zeigt das Passwort).
   In Radarr und Sonarr trägt `arr connect` es als Download-Client ein, mit den Kategorien `radarr`
   und `tv-sonarr` (4K: `radarr4k`, `sonarr4k`). AudioARR nimmt die Kategorie `audioarr`; die
   Kategorien nicht mischen. Mit `usenet` macht `arr connect` dasselbe für **SABnzbd** (`:8080`):
   es lädt nach `/data/downloads/usenet/…` und bekommt die Kategorien; du meldest dich nur an
   (`arr credentials`), gehst den Assistenten von SABnzbd durch und trägst deinen Usenet-Server ein.
4. **Radarr, Sonarr**: die Stammordner `/data/movies` und `/data/tv` (4K: `/data/movies-4k`,
   `/data/tv-4k`) trägt `arr connect` ein, wenn noch keiner da ist. Das **Qualitätsprofil** stellst
   du selbst ein, siehe auch [Radarr und Sonarr für 4K](#radarr-und-sonarr-für-4k).
5. **qui, Homarr**: beim ersten Öffnen ein Konto anlegen und qBittorrent beziehungsweise die
   Dienste eintragen. Die Adressen dafür zeigt `arr connect --list` (und in der Oberfläche `c`),
   zum Beispiel `qbittorrent:8081` oder, im VPN, `gluetun:8081`.
6. **Anmeldung** in AudioARR und Filmarr (zum Beispiel Keycloak) stellst du in deren Einstellungen
   ein. Das ist nicht Sache von `arr`.

Immer wenn ein Dienst einen neuen Schlüssel bekommen hat oder neu dazugekommen ist, `arr connect`
noch einmal laufen lassen (oder nur für einen Dienst: `arr connect seerr`): es ergänzt, was fehlt,
und ändert nichts, was schon eingetragen ist.

Die neuen Funktionen von AudioARR und Filmarr (Gesamtübersicht, KI, Qualitätsregeln …) sind dort
ab Werk aus. `arr` schaltet keine davon ein.

### Wenn du einen Dienst selbst eingerichtet hast

`arr` kennt dann das Passwort nicht und braucht von dir einen Schlüssel oder einen Klick:

- **Jellyfin**: unter Dashboard → API-Schlüssel einen Schlüssel „Filmarr“ anlegen, danach
  `arr connect`; es liest ihn aus Jellyfins Datenbank. Bibliotheken gehören auf `/data/movies` und
  `/data/tv`.
- **Seerr**: im Browser mit Jellyfin verbinden (Adresse `http://jellyfin:8096`; im VPN die, die
  `arr connect --list` nennt), danach `arr connect seerr` für Radarr und Sonarr.
- **Audiobookshelf** mit AudioARR: eine Bibliothek vom Typ „Hörbücher“ auf `/data/books`, dann unter
  Einstellungen → API-Schlüssel einen des Admin-Kontos holen (in älteren Versionen das Token beim
  Benutzer) und `arr connect --abs-token`; es fragt danach (ein Skript übergibt ihn als
  `ARR_ABS_TOKEN`).

## 8. Eigene Dienste

Alles, was `arr` nicht kennt, kommt in `compose.custom.yaml`. Die Datei ist deine; `arr` legt sie
einmal an und ändert sie nie. Dienste darin sind im selben Netz und erreichen die Dienste von
`arr` unter ihrem Namen:

```yaml
services:
  homepage:
    image: ghcr.io/gethomepage/homepage:latest
    container_name: homepage
    restart: unless-stopped
    environment:
      HOMEPAGE_ALLOWED_HOSTS: "192.168.1.10:3001"   # womit du es öffnest
    volumes:
      - "${CONFIG_ROOT}/homepage:/app/config"
    ports:
      - "3001:3000"
```

| Befehl | Was er tut |
|---|---|
| `arr custom` oder `arr custom list` | die eigenen Dienste und ob sie laufen |
| `arr custom edit` | die Datei im Editor öffnen (`$VISUAL`, `$EDITOR`, sonst nano oder vim) und danach von Docker Compose prüfen lassen |
| `arr custom example [einfach\|medien\|tunnel]` | Beispiele zum Einfügen: ein einfacher Dienst, einer mit dem Medienordner, einer im VPN-Tunnel |

`arr start`, `arr stop`, `arr restart`, `arr logs` und `arr status` nehmen diese Dienste mit, und
auch ihre Namen gehen als Argument (`arr start homepage`). Einen eigenen Dienst im Tunnel laufen
zu lassen geht mit `network_mode: "service:gluetun"` und einem Port bei `gluetun`, das Beispiel
`tunnel` zeigt es. Er stoppt und startet dann mit gluetun, wie die anderen Dienste im Tunnel. Einen
Dienst von `arr`, auf den sich die Datei bezieht, nimmt `arr remove` nicht weg, bevor du ihn dort
herausgenommen hast.

## 9. Einstellungen und Geheimnisse

Alles, was du einstellen kannst, steht an **einem** Ort: in `.env`. `compose.yaml` bekommt davon
nur Platzhalter wie `${PUID}`, nie die Werte; Geheimnisse (VPN-Schlüssel, Passwörter, Tokens)
stehen also nirgends sonst und sind nur für den Besitzer lesbar (`0600`). `arr config` ist die
Bedienung dafür:

| Befehl | Was er tut |
|---|---|
| `arr config` | Überblick: Ordner, Pakete, Dienste (auch eigene), Medienordner, VPN |
| `arr config list [--show-secrets]` | alle Werte aus `.env`; Geheimnisse zeigt es als `<gesetzt>`, den Wert nur mit `--show-secrets` |
| `arr config get NAME` | ein Wert |
| `arr config set NAME WERT` | einen Wert setzen. `arr` prüft vorher, was sich prüfen lässt (Zahlen für `PUID`, `on`/`off` bei `VPN_PORT_FORWARDING`, Versionen, das Netz) |
| `arr config set NAME` | ein **Geheimnis** setzen: `arr` fragt ohne Echo. Ohne Terminal: `echo "$WERT" \| arr config set NAME -` |
| `arr config unset NAME` | einen Wert entfernen. Braucht ihn ein Dienst, trägt der nächste `arr config apply` die Vorgabe wieder ein. `MEDIA_ROOT`, `PUID` und `PGID` haben keine, die lassen sich nur ändern |
| `arr config apply` | `compose.yaml` neu schreiben, prüfen und die Container neu erstellen, deren Einstellungen sich geändert haben |
| `arr config regenerate` | nur die Dateien neu schreiben und prüfen, ohne etwas zu starten |

Als Geheimnis gilt jeder Name mit `KEY`, `PASSWORD`, `SECRET` oder `TOKEN`, dazu `OPENVPN_USER` und
`ARR_NOTIFY_URL` (die Adresse für [Nachrichten](zwei-server.md#nachrichten) bei zwei Servern).
Für sie lehnt `arr` den Wert in der Befehlszeile ab, weil er dort in der Prozessliste und im Verlauf
der Shell stünde. Ein Beispiel für den Ablauf:

```bash
arr config set MOUSEHOLE_AUTH_PASSWORD     # fragt ohne Echo
arr config set PUID 1001                   # keine Geheimnisse: Wert gleich dahinter
arr config apply
```

**Ein anderer Benutzer** (`PUID`, `PGID`): die Einstellungen der Dienste gibt `arr config apply` mit an
ihn weiter. Was schon im Medienordner liegt, fasst `arr` nicht an, es kann viel sein und auf einem
NAS liegen. Damit die Dienste es weiter umbenennen und löschen können, vorher
`sudo chown -R 1001:1001 /srv/media`; `arr config set` nennt den Befehl mit deinen Werten.

Von Hand in `.env` zu schreiben geht weiterhin (`arr config regenerate` behält, was darin steht,
auch eigene Zeilen und Verweise auf andere Werte wie `${MEDIA_ROOT}/mehr`).

## 10. Aktualisieren und Sichern

**Die Dienste von Drittanbietern** (Radarr, Jellyfin …) laufen auf `:latest`: `arr update` lädt
neue Images und startet neu. `arr pull` lädt nur vor, ohne etwas zu ändern.

### AudioARR und Filmarr aktualisieren

`sudo arr update` bringt auch diese beiden auf ihr neuestes Release; `arr` selbst braucht dafür nichts
Neues. In `.env` steht trotzdem immer eine Versionsnummer, damit `arr` weiß, wohin es zurück kann. Was
neu ist, steht im Änderungsprotokoll der App. Nur eine App:

```bash
sudo arr update audioarr
```

`arr` geht dabei so vor, dass eine schlechte Version nichts kostet:

1. Es fragt GitHub, welche Versionen veröffentlicht sind, und lädt das Image. Die alte Version läuft
   solange weiter.
2. Es stoppt nur diese App und kopiert ihre Einstellungen samt Datenbank nach
   `/opt/arr/updater/audioarr/backups`. Reicht der Platz dafür nicht, fängt es gar nicht erst an.
3. Es startet die neue Version und wartet bis zu fünf Minuten, bis sie sich gesund meldet.
4. Stürzt sie ab oder meldet sie sich nicht, kommen die alte Version **und** die Einstellungen von
   vorher zurück. Das Log der gescheiterten Version liegt in `/opt/arr/updater/audioarr/`.

Alle anderen Dienste laufen weiter. Die letzten drei Kopien bleiben liegen. Fällt mittendrin der Strom
aus, bringt `sudo arr updater run` die App wieder in Ordnung; ist der Knopf eingeschaltet, geschieht
das nach dem Neustart von selbst.

### Auf einer Version bleiben oder zurückgehen

```bash
sudo arr update --audioarr 0.19.0
```

(ebenso `--filmarr`). Die App kommt auf diese Version und **bleibt** dort: `arr update` rührt sie nicht
mehr an, bis du `sudo arr update audioarr` eingibst oder in der App auf „Jetzt aktualisieren“ drückst.
Dasselbe tut `arr config set AUDIOARR_VERSION 0.19.0` (danach `arr config apply`). Auf diesem Weg gibt
es keine Sicherung und keinen automatischen Rückweg, deshalb vorher `arr backup`. Eine ältere Version
kommt nicht immer mit der Datenbank einer neueren zurecht; die Kopien von vor den letzten Updates
liegen in `/opt/arr/updater/<App>/backups`.

### Per Knopf aus der App

Auf Wunsch stößt ein Admin das Update in AudioARR oder Filmarr selbst an, unter **System → Updates**
mit „Jetzt aktualisieren“. Einschalten, einmal auf dem Server:

```bash
sudo arr updater on
```

Es ist aus, bis du es einschaltest, und geht nur hier, nicht aus der App. `arr updater` zeigt, ob es
läuft und wie das letzte Update ausging, `sudo arr updater off` nimmt alles zurück. Den Knopf kennen
AudioARR ab 0.17.0 und Filmarr ab 0.8.0; ältere Versionen holt `sudo arr update audioarr`.

Die Apps sind oft aus dem Internet erreichbar, und wer Docker steuert, dem gehört der Server. Darum
bekommen sie **keinen Docker-Zugang**, und `arr` öffnet keinen Port:

- Die App legt nur eine kleine Datei in einen Ordner: „Bitte bring mich auf Version 0.17.0.“
- Ein systemd-Dienst (`arr-updater`) sieht die Datei und startet `arr` als root. `arr` prüft selbst bei
  GitHub, ob es diese Version gibt und ob sie neuer ist als die laufende. Image, Ordner und Befehle
  kommen von `arr`, nie aus der Datei.
- Wie weit es ist, schreibt `arr` in einen zweiten Ordner, den die App nur lesen darf.

Selbst eine übernommene App kann darüber also nur eines: sich auf eine veröffentlichte neuere Version
bringen. In den Apps dürfen nur angemeldete Admins drücken, ein API-Key genügt nicht. Fragt eine App
ständig, fragt `arr` für sie höchstens zehnmal in der Stunde bei GitHub nach und merkt sich die Antwort.

Weil dieser Dienst als root läuft, darf niemand sonst ändern, was er ausführt. `arr updater` prüft das
für den Programmordner von `arr`, für `.env`, `arr.json`, `compose.yaml`, `compose.custom.yaml` und die
Ordner darüber. Gehört etwas davon einem anderen Benutzer, nennt es die Stelle und den Befehl, der es
behebt.

Steht das Image in `compose.custom.yaml` anders fest, lässt `arr` es in Ruhe und sagt das in der App.
Ohne systemd (`arr updater on` sagt es) ruft ein eigener Zeitplan `arr updater run` als root auf.

### Sichern

`arr backup /srv/backups` stoppt, was läuft, auch deine eigenen Dienste (damit die Datenbanken ruhig sind), packt
`/opt/arr` ohne Jellyfins Zwischenspeicher in ein `.tar.gz` und startet genau das wieder. `--hot`
sichert, ohne zu stoppen. Liegen die Einstellungen der Dienste nicht unter `/opt/arr` (`CONFIG_ROOT`
in `.env`), kommen sie mit hinein, im Archiv unter `arr-config/`. Die Medien sichert das nicht.
Das ist der Weg für einen Umzug und vor einem großen Update. Regelmäßig und ohne Pause sichert
[Backrest](#jede-nacht-von-selbst-backrest).

**Die Sicherung enthält Passwörter und API-Keys.** Nur ihr Besitzer kann sie lesen, solange das
Laufwerk Dateirechte kennt. Eine SMB-Freigabe kennt sie nicht: dort liest die Datei, wer auf die
Freigabe kommt. `arr` sagt es dann; besser an einen anderen Ort sichern.

**Nicht in den Medienordner.** Dort dürfen die Dienste schreiben, ein übernommener könnte die Datei also
austauschen, und `arr` spielt sie später als root zurück. `arr` warnt davor.

**Die Prüfsumme.** Nach dem Sichern nennt `arr` eine Prüfsumme (SHA-256) der Datei. Wer sie woanders
aufhebt, kann später sicher sein, dass niemand die Datei geändert hat: `sudo arr restore DATEI --sha256
PRÜFSUMME` spielt sonst nichts zurück. Das lohnt sich, wenn die Sicherung auf einem NAS oder einer
Platte liegt, an die auch andere kommen.

**Zurückspielen** auf demselben Server, zum Beispiel nach einem Update, das schiefging:

```bash
sudo arr restore /srv/backups/arr-backup-2026-01-31-040000.tar.gz
```

`arr` zeigt, was in der Sicherung ist und wohin es kommt, und fragt. Dann packt es sie daneben aus,
stoppt die Dienste, tauscht beides aus und startet wieder. Geht dabei etwas schief, liegt der alte
Stand wieder da und läuft. Was vorher da war, bleibt auch sonst liegen (`/opt/arr/.arr-before-…`),
bis du es löschst; den Befehl dafür nennt `arr` am Ende. Was zu diesem Server gehört, bleibt, wie es
ist: Medienordner, NAS, Benutzer und der Ordner mit den Einstellungen. `--dry-run` zeigt nur, was
geschähe, `--no-start` lässt alles gestoppt.

**Was `arr` dabei nachfragt.** Spiel nur eigene Sicherungen zurück: darin stehen Dienste, die danach auf
deinem Server laufen. Das meiste schreibt `arr` neu, zwei Dinge kommen aus der Datei:

- **Deine eigenen Dienste** (`compose.custom.yaml`). Bekommt einer davon mehr als ein gewöhnlicher
  Container, zum Beispiel einen Ordner des Servers außerhalb von Medien und Einstellungen, den
  Docker-Socket oder `privileged`, zählt `arr` das auf und fragt, ob es von dir ist. Bei Nein, und
  immer mit `-y`, starten deine eigenen Dienste nicht: die Datei liegt dann als
  `compose.custom.yaml.aus-sicherung` daneben, und `arr` nennt den Befehl, der sie wieder einsetzt.
- **Links**, die aus der Sicherung hinausführen, etwa weil du einen Ordner auf eine andere Platte
  gelegt hast. `arr` zeigt sie und fragt; ohne ein Ja stellt es nichts wieder her.

Ist die Datei mit den eigenen Diensten dieselbe wie die auf dem Server, fragt `arr` nicht.

### Jede Nacht von selbst: Backrest

```bash
sudo arr add backup        # fragt nach dem Ordner für die Sicherungen
```

[Backrest](https://github.com/garethgeorge/backrest) ist eine Oberfläche für
[restic](https://restic.net): verschlüsselte Sicherungen, bei denen nur Platz kostet, was sich geändert
hat. `arr` richtet es fertig ein:

- **Jede Nacht um 03:30** kommen die Einstellungen aller Dienste in die Sicherung, dazu `.env`, die
  Passwörter, `compose.custom.yaml` und die Zugangsdaten des NAS. Aufgehoben werden 7 Tage, 4 Wochen
  und 6 Monate; einmal im Monat prüft Backrest seine Sicherungen.
- **Nichts wird gestoppt.** Eine Datenbank, die man kopiert, während ein Dienst hineinschreibt, wäre in
  der Sicherung kaputt. Deshalb macht `arr` vorher eine Kopie: SQLite schreibt jede Datenbank so
  heraus, wie sie in einem Augenblick war, alles andere wird nur kopiert, wenn es sich geändert hat.
  Backrest sichert diese Kopie. Sie liegt in `/opt/arr/backrest` und braucht ungefähr so viel Platz wie
  die Einstellungen ohne Bilder und Zwischenspeicher.
- **Backrest hat keinen Docker-Zugang und läuft nicht als root.** Es bittet nur um eine neue Kopie, und
  ein systemd-Dienst (`arr-backrest`) macht sie.

**Wohin?** `arr` fragt nach dem Ordner (Vorschlag `/srv/backup`; ohne Fragen: `--backup-dir ORDNER`).
Nimm eine andere Platte oder das NAS: stirbt die Platte mit den Einstellungen, wären die Sicherungen
sonst mit weg. Später ändern: `arr config set BACKUP_ROOT /mnt/usb/backup`, dann `arr config apply`.
Die alten Sicherungen bleiben, wo sie waren, und am neuen Ort fängt Backrest mit demselben Schlüssel neu
an.

`arr` merkt sich die Platte. Ist sie nicht eingehängt, sichert Backrest nichts, statt still in den leeren
Ordner darunter zu schreiben. Nach dem Tausch der Platte: `sudo arr backrest accept`.

**Den Schlüssel aufheben.** `arr credentials` zeigt den Zugang zur Oberfläche und den **Schlüssel der
Sicherungen**. Leg ihn auch woanders ab, zum Beispiel im Passwort-Manager: ohne ihn kann niemand die
Sicherungen lesen, auch du nicht.

**Wie steht es?** `sudo arr backrest` sagt, wann zuletzt gesichert wurde und was nicht stimmt. Alles
andere machst du in der Oberfläche (`http://SERVER:9898`):

- *Noch ein Ziel*, zum Beispiel außer Haus: „Repository hinzufügen“. Es geht alles, was restic kann (ein anderer
  Server über SFTP, S3, Backblaze B2, Azure, Google Cloud) und was
  [rclone](https://rclone.org) kann (Google Drive, OneDrive, Dropbox, WebDAV und viele mehr; dessen
  Einstellung legst du als `config/backrest/.config/rclone/rclone.conf` ab). Dann mit „Plan
  hinzufügen“ einen Plan dafür, mit dem Pfad `/arr/settings` und denselben beiden Hooks wie im Plan
  „arr“: der erste holt vor dem Sichern die frische Kopie, der zweite meldet, was darin fehlt.
- *Mehr sichern*: deine Medien siehst du dort unter `/media` (nur lesend). Leg für Hörbücher oder
  Familienvideos einen eigenen Plan an.
- *Meldungen*, wenn etwas schiefgeht: im Plan mit „Hook hinzufügen“, über Discord, Gotify, Slack, Telegram,
  Healthchecks oder einem eigenen Aufruf.
- *Einzelne Dateien zurückholen*: im Plan die Sicherung öffnen, „Snapshot-Browser“, an der Datei oder
  dem Ordner auf Wiederherstellen. Als Ziel ein neuer Name unter `/backups/restored/`, zum Beispiel
  `/backups/restored/radarr`. Auf dem Server liegt es dann im Ordner `restored` neben den Sicherungen.

Plan, Zeiten und Aufbewahrung kannst du ändern; `arr` schreibt die Einstellungen von Backrest nur beim
ersten Mal.

**Alles zurückspielen**, auf demselben oder auf einem neuen Server:

```bash
sudo arr restore /mnt/usb/backup
```

`arr` zeigt die letzten Sicherungen zur Auswahl (`--snapshot latest` nimmt die neueste) und geht dann
vor wie bei einer Datei von `arr backup`. Auf einem neuen Server fragt es nach dem Schlüssel; ein
Skript übergibt ihn als `ARR_BACKUP_KEY`. Dort geht auch der Einzeiler: `curl -fsSL
https://raw.githubusercontent.com/Opa3/arr/main/get.sh | sudo bash -s -- --restore /mnt/usb/backup`.
Vorher den alten Server ausschalten oder dort `arr stop`: beide zugleich kämen sich in die Quere.

Ohne `arr` kommt man auch heran, es sind gewöhnliche restic-Sicherungen: `restic -r
/mnt/usb/backup/arr restore latest --target ORDNER`. Aus so einem Ordner spielt `arr restore ORDNER`
alles zurück; das ist auch der Weg, wenn die Sicherung in der Cloud liegt.

**Ohne systemd** hört niemand auf Backrest. `arr backrest` nennt dann den Befehl, den ein Zeitplan
(cron) jede Minute als root aufrufen muss.

### Auf einen neuen Server umziehen

Ein Befehl auf dem alten Server packt alles ein, einer auf dem neuen stellt es wieder her: dieselben
Dienste mit ihren Einstellungen, Benutzern, API-Keys, laufenden Torrents, deinen eigenen Diensten aus
`compose.custom.yaml` und den Zugangsdaten des NAS. (Sollen beide Server bleiben und einer für den
anderen einspringen: [Zwei Server](zwei-server.md).)

**1. Auf dem alten Server:**

```bash
sudo arr backup /home/alex --move
```

Mit `--move` bleiben die Dienste danach gestoppt, auch nach einem Neustart. Das ist wichtig: liefen
beide Server zugleich, kämen sich dieselben Torrents, der VPN-Zugang und der Tunnel von Pangolin in die
Quere. Am Ende stehen die Befehle für den neuen Server zum Kopieren da, mit der
[Prüfsumme](#sichern) der Datei. (Doch hier bleiben: `arr start`.)

**2. Die Medien** sind nicht in der Sicherung. Drei Wege:

- Sie liegen auf einem **NAS**: `arr` bindet es auf dem neuen Server genauso ein. Bei NFS vorher am NAS
  die Adresse des neuen Servers zulassen.
- Die **Festplatte** zieht mit um: am selben Ort einhängen wie vorher (oder den neuen Ort mit
  `--media-dir` nennen).
- **Kopieren**, auf dem neuen Server: `sudo rsync -aH --numeric-ids --info=progress2
  alex@192.168.1.20:/srv/media/ /srv/media/`. Das `-H` erhält die Hardlinks: ohne es lägen Downloads und
  Bibliothek doppelt auf der Platte. Das dauert; man kann es vorher schon einmal laufen lassen, während
  der alte Server noch läuft, und nach `--move` noch einmal für den Rest.

**3. Auf dem neuen Server** (Docker und `arr` kommen dabei mit):

```bash
scp alex@192.168.1.20:/home/alex/arr-backup-2026-01-31-040000.tar.gz .
curl -fsSL https://raw.githubusercontent.com/Opa3/arr/main/get.sh | sudo bash -s -- --restore arr-backup-2026-01-31-040000.tar.gz --sha256 PRÜFSUMME
```

Ist `arr` dort schon da: `sudo arr restore DATEI --sha256 PRÜFSUMME`. Hast du
[eigene Dienste](#8-eigene-dienste) mit besonderen Rechten, fragt `arr` danach (siehe
[Sichern](#sichern)). Gibt es den alten Server nicht mehr, nimmst du statt
der Datei den Ordner, in den [Backrest](#jede-nacht-von-selbst-backrest) gesichert hat. `arr` zeigt, was es wohin legt, bindet das NAS ein,
packt aus, lädt die Images und startet. Ein paar Dinge kannst du ändern:

| Option | Bedeutung |
|---|---|
| `--home ORDNER` | ein anderer Ordner für `arr` (Vorgabe: derselbe wie vorher, sonst wird gefragt) |
| `--media-dir ORDNER` | die Medien liegen hier woanders |
| `--config-dir ORDNER` | die Einstellungen der Dienste woanders ablegen, zum Beispiel auf einer SSD |
| `--nas ADRESSE` | ein anderes NAS einbinden, mit denselben Optionen wie bei [`arr install`](#die-medien-liegen-auf-einem-nas) |
| `--user NAME` | die Dateien einem anderen Benutzer geben (Vorgabe: dieselbe Benutzer-ID) |
| `--sha256 PRÜFSUMME` | nur weitermachen, wenn die Datei genau die ist, die `arr backup` geschrieben hat |
| `--dry-run` | nur zeigen, was es täte |
| `--no-start` | nur auspacken |
| `--snapshot KENNUNG` | bei Backrest: welche Sicherung (`latest`: die neueste) |

**Fehlen die Medien noch, startet `arr` nichts.** Radarr, Jellyfin und die anderen hielten in einem
leeren Ordner alles für gelöscht. Nach dem Kopieren: `sudo arr start`.

**4. Was außerhalb von `arr` liegt**, nennt `restore` am Ende: DNS und Portfreigaben, die Zieladresse in
einem eigenen Proxy, das System im Hub von Beszel, und jede Einstellung der Dienste, in der noch die
Adresse des alten Servers steht. War der [Update-Knopf](#per-knopf-aus-der-app)
der Apps an, braucht der neue Server ihn noch einmal: `sudo arr updater on`. Pangolin braucht nichts:
Newt meldet sich vom neuen Server. Nicht
dabei ist, was deine eigenen Dienste außerhalb von `/opt/arr` ablegen (andere Ordner, Docker-Volumes);
`arr backup` zählt es auf. Auf MyAnonamouse kann die Sitzung an der Adresse hängen: läuft Mousehole
ohne VPN, gilt der Cookie auf dem neuen Anschluss vielleicht nicht mehr.

Läuft alles, auf dem alten Server `arr destroy` (entfernt nur die Container), und die Sicherung
löschen: sie enthält alle Passwörter.

**Ältere Sicherungen** (`arr` bis 0.4.0) spielt `arr restore` genauso ein. Es fehlt ihnen, wie das NAS
eingebunden war: bei SMB fragt `arr` nach Benutzer und Passwort.

**arr selbst** aktualisierst du mit `arr self-update` (ein `git pull`), oder mit `get.sh` noch einmal. Die neue Version schreibt
`compose.yaml` beim nächsten Lauf neu; deine `.env` und `compose.custom.yaml` bleiben. Bei [zwei
Servern](zwei-server.md) auf beiden.

## 11. arr neben YAMS oder mit einem vorhandenen System

**Vorhandenes YAMS (oder ein anderes System) behalten und nur die Schlüssel eintragen** (für
Leute mit AudioARR und Filmarr): beide Apps laufen schon, die anderen Dienste liegen in einem
YAMS-Ordner. Dann liest
`arr connect` direkt aus dessen Konfigurationsordnern:

```bash
arr connect --config-root /opt/yams/config --host-ip 192.168.1.20
```

Die Adressen der Dienste sind dann `http://<Server-IP>:<Port>` (`--address host`), weil AudioARR
und Filmarr nicht im selben Docker-Netz hängen müssen. Ist ein Dienst anders erreichbar (zum
Beispiel qBittorrent hinter gluetun), gibt `--url qbittorrent=http://gluetun:8081` die Adresse vor.
Mehr dazu, auch zu den Schlüsseln pro Dienst, in [verbinden.md](verbinden.md).

**YAMS durch arr ersetzen:** nicht vorgesehen und nicht ausprobiert. Beide wollen dieselben Ports
(Radarr 7878 und so weiter), und `arr` legt Medienordner und Konfigurationen neu an. Wer es
versuchen will, stoppt YAMS ganz, setzt `CONFIG_ROOT` in `.env` auf den Konfigurationsordner von
YAMS und sichert vorher beides.

## 12. Fehlersuche

| Was | Woran es liegt, was hilft |
|---|---|
| `arr` meldet „Die Oberfläche braucht ein Terminal“ oder „Dieses Python hat kein curses“ | die Oberfläche läuft nur in einem Terminal (nicht in einem Skript oder über eine Pipe) und braucht das Python-Modul `curses`; ohne beides gehen alle anderen Befehle weiter (`arr status`). Bei Debian und Ubuntu gehört `curses` zu `libpython3-stdlib`. |
| In der Oberfläche fehlen Umlaute oder Symbole, oder alles steht schief | das Terminal sagt nicht, dass es UTF-8 spricht (`locale` zeigt `LANG` und `LC_ALL`; `export LANG=C.UTF-8` hilft). Ohne UTF-8 schreibt die Oberfläche „ae“ statt „ä“ und einfache Zeichen statt der Symbole. |
| „Docker ist nicht bereit“ | `docker info` als dieser Benutzer probieren; als root starten oder den Benutzer in die Gruppe `docker` aufnehmen und neu anmelden. Docker aus snap geht nicht. |
| „Diese Ports sind schon belegt“ | läuft noch YAMS oder ein anderer Dienst auf 7878, 8081 …? Erst stoppen. `ss -ltnp` zeigt, wer den Port hat. Bei 80 und 443 läuft meist schon ein Proxy: `arr proxy set --mode external --ip 127.0.0.1` statt Caddy von `arr`. |
| Docker meldet „Pool overlaps with other one on this address space“ | ein anderes Netz auf dem Server benutzt schon die Adressen von `arr`. Andere nehmen: `arr config set ARR_SUBNET 172.29.70.0/24` oder, für das Netz von Newt, `arr config set ARR_NEWT_SUBNET 172.29.71.0/24`, danach `arr config apply`. |
| AudioARR oder Filmarr zeigen für alle Besucher dieselbe Adresse, oder „http“, obwohl der Proxy HTTPS macht | sie glauben deinem Proxy nicht. `arr proxy` zeigt, wem sie glauben; die Adresse ändert `arr proxy set --ip ADRESSE`, siehe [Domain und Reverse Proxy](#6-domain-und-reverse-proxy). |
| Caddy bekommt kein Zertifikat (`arr logs caddy`: „challenge failed“, „no valid A records“) | der Name zeigt nicht auf den Server (`arr proxy check`) oder die Ports 80 und 443 kommen aus dem Internet nicht an (Router, Firewall, Anbieter, der 80 sperrt). Let's Encrypt begrenzt Fehlversuche, nach einigen Fehlern erst die Ursache beheben. Im reinen Heimnetz: `arr proxy set --tls internal`. |
| Der Browser warnt vor dem Zertifikat | bei `--tls internal` normal: das Stammzertifikat aus `config/caddy/data/caddy/pki/authorities/local/root.crt` auf dem Gerät installieren. |
| Die Seite lädt über den Namen, aber die App zeigt falsche Adressen oder meldet „Bad Gateway“ | die App läuft noch nicht (`arr status`), oder sie braucht die neue Adresse bei sich: Jellyfin „Bekannte Proxys“, Seerr Anwendungs-URL, Keycloak-Rückkehr-Adresse, siehe [Domain und Reverse Proxy](#6-domain-und-reverse-proxy). |
| AudioARR oder Filmarr lassen sich nicht laden (`denied`, `unauthorized`) | eine Anmeldung ist nicht nötig; meist liegt noch eine alte, abgelaufene auf dem Server: `docker logout ghcr.io`, dann `arr start`. Hilft das nicht, ist das Image (noch) nicht öffentlich: mit Zugang `docker login ghcr.io`. |
| „Im Log von audioarr steht kein setup code“ | der Container läuft noch nicht oder das Log ist schon lang. `docker logs audioarr \| grep 'setup code'`; sonst den Admin in der Weboberfläche anlegen, einen API-Key erzeugen und `arr connect --audioarr-key` (fragt danach). |
| „… hat schon einen Admin, und arr kennt keinen gültigen API-Key“ | Admin hast du selbst angelegt: in der App unter Einstellungen → Anmeldung → „API-Key erzeugen“, dann `arr connect --audioarr-key` (oder `--filmarr-key`): es fragt nach dem Key. Hat `arr` den Admin angelegt, macht `arr connect --rotate-keys` einen neuen Key. |
| Verbindung eingetragen, aber der Test meldet „Hostname verification failed“ (SABnzbd) | SABnzbd kennt den Namen `sabnzbd` nicht. `arr connect` trägt ihn in `host_whitelist` ein; sonst von Hand: SABnzbd → Config → Special → `host_whitelist`. |
| qBittorrent: „kein vorläufiges Passwort im Log“ | qBittorrent ist schon eingerichtet. Mit deinem Zugang: `arr connect --qbittorrent-user NAME --qbittorrent-password`, nach dem Passwort fragt es. |
| Ein Dienst fehlt bei `arr connect` mit „kein ApiKey“ | der Dienst hat seine Datei noch nicht geschrieben (erster Start nicht fertig). Warten, dann `arr connect`. |
| „Seerr: noch nicht eingerichtet“ | Seerr nimmt Einträge erst an, wenn es mit Jellyfin verbunden ist. Hat `arr` das Konto in Jellyfin angelegt, macht es das selbst: `arr connect seerr`. Sonst `http://<Server-IP>:5055` öffnen, einrichten, dann `arr connect seerr`. |
| Jellyfin „antwortet noch nicht“ | es startet noch (`arr status`); beim ersten Mal kann das auf einem kleinen Server dauern. Danach `arr connect`. |
| „jemand anders richtet den Dienst gerade ein“ | in Jellyfin hat schon jemand einen Benutzer angelegt und den Assistenten nicht beendet. Dort zu Ende führen, dann `arr connect jellyfin`. Warst das nicht du: der Dienst war für andere erreichbar, bevor er eingerichtet war. Dann `arr stop jellyfin`, `config/jellyfin` leeren, `arr start`, `arr connect`. |
| „Jellyfin nimmt das Passwort, das arr dort gesetzt hat, nicht mehr“ | du hast es geändert, bevor Seerr eingerichtet war. Seerr einmal von Hand mit Jellyfin verbinden (die Adresse steht in der Meldung), dann `arr connect seerr`. |
| Unter dem Namen steht „Dieser Dienst ist noch nicht eingerichtet“ | Jellyfin, Audiobookshelf oder Seerr hat noch keinen Admin, oder `arr` weiß es noch nicht: `arr connect` macht beides. Siehe [Erst einrichten, dann öffnen](#erst-einrichten-dann-öffnen). |
| `arr connect` soll nur zeigen, was es täte | `--dry-run`. Schon Eingetragenes überschreibt nur `--force`, und das nur in AudioARR und Filmarr; was es in den anderen Diensten dazu einträgt, steht in [verbinden.md](verbinden.md#sicherheit-und-wiederholbarkeit). |
| `arr connect` meldet eine Verbindung als „offen“ (`!`) | der eine Dienst läuft noch nicht oder hat noch keinen API-Key (nie gestartet, startet gerade). `arr connect --list` sagt bei jeder, warum; wenn der Dienst soweit ist, `arr connect` noch einmal. |
| `arr connect` meldet Prowlarr → Radarr als Fehler, obwohl Prowlarr im VPN läuft | Prowlarr bekommt für einen Dienst außerhalb des VPN die Adresse des Servers im Docker-Netz (`172.29.60.1:7878`). Sperrt sie eine Firewall auf dem Server (zum Beispiel `ufw`), nimm den Namen: `arr connect radarr --in prowlarr --url radarr=http://radarr:7878`. Das braucht gluetun ab 3.41 (`arr update`). |
| Ich will wissen, welche Adresse ich von Hand eintragen muss | `arr connect --list` (in der Oberfläche `c`): für jeden Dienst `Name:Port`, im VPN `gluetun:Port`. |
| compose.yaml sieht falsch aus | sie wird bei jedem Lauf neu geschrieben, Änderungen darin gehen verloren. Werte gehören in `.env`, eigene Container in `compose.custom.yaml`, danach `arr config regenerate`. |
| `arr` sagt, in `/opt/arr` sei nichts eingerichtet, obwohl es läuft | du hast bei der Installation einen anderen Ordner gewählt und `/etc/arr/home` fehlt oder ist nicht lesbar (zum Beispiel anderer Benutzer). `arr --home /dein/ordner status`, oder `export ARR_HOME=/dein/ordner`. |
| `arr vpn check` meldet „geht mit der echten Adresse des Servers ins Netz“ | der Dienst läuft nicht im Tunnel: `arr vpn config` zeigt unter „Im Tunnel“, wer drin ist; `arr vpn add <Dienst>` nimmt ihn hinein. Danach `arr vpn check` noch einmal. |
| Ein Dienst, den ich ins VPN genommen habe, ist für die anderen nicht mehr erreichbar | im Tunnel heißt er `gluetun:<Port>`, nicht mehr `radarr:7878`. In den Diensten, die ihn benutzen, die Adresse ändern; für AudioARR und Filmarr `arr connect --force`. Siehe [Was durchs VPN geht](#was-durchs-vpn-geht). |
| Die Dienste im VPN antworten nicht mehr, obwohl gluetun läuft | gluetun wurde allein neu gestartet (abgestürzt, `docker restart gluetun`), sie hängen noch an seinem alten Netz: `arr vpn restart` startet alle zusammen neu. |
| `arr vpn config` meldet „Das laufende gluetun weicht ab“ | `.env` oder `arr.json` wurden geändert, der Container nicht neu erstellt: `arr config apply`. |
| gluetun kommt nicht hoch (`unhealthy`) | `arr vpn logs`: meistens stimmen Anbieter, Schlüssel oder Adresse nicht. `arr config set WIREGUARD_PRIVATE_KEY`, `arr vpn set --provider …`, dann `arr config apply`. |
| Mousehole lässt sich im Browser nicht öffnen oder sagt, der Host sei nicht erlaubt | der Name oder die IP, mit der du es aufrufst, steht nicht in `MOUSEHOLE_ALLOWED_HOSTS`: `arr config set MOUSEHOLE_ALLOWED_HOSTS "localhost,…"`, `arr config apply`. Das Passwort zeigt `arr credentials`. |
| Mousehole meldet, MAM kenne die Sitzung nicht | der MAM-Cookie fehlt oder gehört zu einer anderen Adresse: bei MAM eine neue Sitzung für die Adresse im Tunnel anlegen (`arr vpn status` zeigt sie) und den Cookie in Mousehole eintragen. |
| Newt meldet sich nicht bei Pangolin (`arr logs newt`) | ID oder Secret stimmen nicht (`arr config set NEWT_SECRET`, dann `arr config apply`), oder die Adresse von Pangolin (`PANGOLIN_ENDPOINT`) ist falsch. Newt braucht nur ausgehende Verbindungen. |
| Pangolin zeigt eine Ressource, aber die Seite lädt nicht | der Dienst ist für Newt nicht freigegeben (`arr newt status` zeigt, was Newt erreicht), oder in Pangolin steht der Port von der Serverseite statt des Ports im Container (Zeile aus `arr newt status` nehmen). |
| Autoheal startet nichts neu, obwohl ein Dienst hängt | Autoheal sieht nur Container mit Healthcheck. `docker inspect --format '{{.State.Health.Status}}' NAME` zeigt, ob der Container einen hat; ohne Healthcheck bleibt er unberührt. |
| Dockhand, qui oder Homarr lassen jeden herein | qui und Homarr sind offen, bis das erste Konto angelegt ist: gleich tun. Für Dockhand richtet `arr connect dockhand` eine Anmeldung ein. Die Ports nicht ins Internet stellen. |
| Dockhand zeigt keine Container | es fehlt die Umgebung: in Dockhand unter Settings → Environments eine anlegen, Verbindung „Direct“, Host `socket-proxy`, Port `2375`, HTTP. |
| Dockhand meldet „Forbidden“ | das lässt der Socket-Proxy nicht durch. Mehr erlauben: `arr docker full dockhand`, vorher [Docker-Zugang](#docker-zugang) lesen. |
| Ein Container meldet „Operation not permitted“ | ihm fehlt vielleicht ein Recht, das `arr` weggenommen hat. Zum Prüfen in `compose.custom.yaml` für diesen Dienst `cap_add: [CHOWN, DAC_OVERRIDE]` setzen und das bitte melden. |
| Der Knopf „Jetzt aktualisieren“ fehlt in AudioARR oder Filmarr | es gibt gerade keine neuere Version, der Update-Hinweis ist aus (Einstellungen der App), die App ist älter als 0.17.0 (AudioARR) oder 0.8.0 (Filmarr), oder `sudo arr updater on` fehlt noch. `arr updater` zeigt den Stand. |
| Die App meldet, `arr` habe sich nicht gerührt | der systemd-Dienst läuft nicht: `sudo arr updater` sagt es, `sudo arr updater on` legt ihn neu an, `journalctl -u arr-updater` zeigt, was er zuletzt gesagt hat. |
| Ein Update ging schief | in der App unter System → Updates und mit `sudo arr updater` steht der Grund. Die alte Version läuft wieder; das ganze Log der neuen liegt in `/opt/arr/updater/<App>/<Version>.log`. |
| `arr self-update` scheitert beim Holen | Netz und lokale Änderungen im Ordner von `arr` prüfen. Nur bei einer eigenen privaten Kopie: `GITHUB_TOKEN` (Leserecht) in der Umgebung. |
| „Das NAS ließ sich nicht einbinden“ | die Meldung darunter nennt die wahrscheinliche Ursache. Bei NFS meist: die Adresse des Servers ist am NAS nicht zugelassen („access denied by server“) oder der Pfad stimmt nicht (`showmount -e <NAS>` zeigt die Pfade); bei SMB: Benutzer oder Passwort, oder die SMB-Version (`--nas-options vers=3.0`, bei alten Geräten `vers=2.1`). |
| „Das NAS ist nicht eingebunden … Die Dienste würden sonst in einen leeren Ordner schreiben“ | der Medienordner fehlt (NAS aus beim Hochfahren, Netz weg). `sudo arr nas mount`, danach `arr restart`. `arr nas status` zeigt, was fehlt. |
| Nach einem Neustart läuft nichts, `systemctl status docker` meldet „dependency failed“ | Docker wartet auf das NAS (der Vorschlag des Assistenten) und es kam nicht. `sudo arr nas mount` bindet ein und startet Docker. Soll Docker nicht mehr warten: `arr nas setup --nas-docker-wait no` mit denselben Angaben noch einmal. |
| `arr nas check`: „Schreiben klappt nicht“ | am NAS darf `PUID:PGID` nicht schreiben. NFS: Rechte der Freigabe und Besitzer des Ordners (und „root squash“, `arr` legt die Ordner dann als `PUID:PGID` an). SMB: der Benutzer in den Zugangsdaten braucht Schreibrecht auf die Freigabe. |
| `arr nas check`: „Hardlinks gehen hier nicht“ | bei SMB normal. Importe kopieren dann; die Dateien liegen doppelt, bis die Downloads nicht mehr geseedet werden. NFS wäre die Lösung. |
| Eingebunden, aber in Jellyfin ist die Bibliothek leer | die Container haben den Ordner gesehen, bevor das NAS dort eingebunden war: `arr restart`. |
| Nichts geht, weil `.env` kaputt ist | `arr config regenerate` meldet, was fehlt. Eine Sicherung davon liegt in jeder `arr backup`-Datei; `sudo arr restore DATEI` spielt alles zurück, auch über eine kaputte Installation. |
| „Dieser Server gehört zu einem Paar und ist gerade nicht dran“ | die Dienste laufen auf dem anderen der [zwei Server](zwei-server.md), und nur dort lässt sich etwas ändern. `arr pair status` zeigt, wer dran ist, `sudo arr pair switch` wechselt. |
| Docker meldet „bind source path does not exist: /run/arr-pair/active“ | das ist die Sperre der [zwei Server](zwei-server.md): dieser ist gerade nicht dran, oder sein Wächter läuft nicht (`arr pair status`). Von Hand starten geht dann absichtlich nicht. |
| `arr restore` meldet „keine vollständige Sicherung“ | die Datei wurde beim Kopieren abgeschnitten. `ls -l` muss auf beiden Servern dieselbe Größe zeigen; noch einmal kopieren. Ausgepackt ist dann noch nichts. |
| Nach dem Umzug ist alles da, aber es startet nicht: „Die Medien sind noch nicht da“ | der Medienordner ist leer oder am falschen Ort. Festplatte einhängen oder kopieren, dann `sudo arr start`. |

Hilft das nicht: `arr logs <Dienst>` und `arr status` zeigen mehr, und die Ausgabe von
`docker compose -f /opt/arr/compose.yaml config` zeigt, was Docker daraus macht.
