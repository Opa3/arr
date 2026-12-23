# Entwicklung

Für alle, die an `arr` selbst arbeiten. Wer es nur benutzen will, braucht [die Anleitung](anleitung.md).

## Aufbau

```
bin/arr                  Einstieg (stellt src/ in den Suchpfad, ruft arrcli.cli.main)
get.sh                   holt arr (git clone/pull) und ruft install.sh: der Einzeiler
install.sh               richtet den Befehl `arr` ein und ruft `arr install`
src/arrcli/
  catalog.py             Dienste (Image, Port, Ordner …) und Pakete: die einzige Liste
  providers.py           VPN-Anbieter und ihre Zugangsdaten: die einzige Liste dafür
  proxy.py               Domain, Namen der Dienste, Caddyfile, Vorlagen für einen eigenen Proxy
  compose.py             erzeugt compose.yaml aus der Auswahl (schreibt, flickt nie)
  firstrun.py            ob Jellyfin, Audiobookshelf und Seerr schon einen Admin haben
  config.py              Ordner der Installation, arr.json, .env, .arr-secrets.json
  envfile.py             .env lesen und schreiben (Anführungszeichen, Rechte 0600)
  files.py               Ordner und Dateien, die root dort anlegt, wo andere schreiben dürfen
  prepare.py             Ordner, Besitzer, Zeitzone, Standardwerte für .env
  install.py, commands.py, cli.py   die Befehle
  vpn.py                 `arr vpn`: Zustand, Prüfung, Start/Stopp, Einstellung von gluetun
  proxycli.py            `arr proxy`: Domain und Proxy ansehen und ändern
  nas.py                 NAS als Medienordner: Adresse, fstab-Block, Mount-Optionen, mountinfo,
                         Prüfungen, Wächter; alles am Rechner läuft über `System`
  nascli.py              `arr nas` und die Fragen des Assistenten (auch aus `arr install`)
  newt.py                Pangolin-Newt: was es erreichen darf (reine Funktionen), Warnungen, Fragen
  newtcli.py             `arr newt`: ansehen, freigeben, zurücknehmen
  custom.py              `arr custom`: eigene Dienste in compose.custom.yaml
  tui.py                 die Oberfläche (`arr` ohne Befehl): curses, Menüs, Logs, Pakete
  progress.py            Paket-Änderung im Hintergrund: Fortschritt, Log, Fragen an die Oberfläche
  monitor.py             was die Oberfläche anzeigt: docker ps/stats lesen, Zahlen, Sortierung
  docker.py              alles, was `docker` aufruft (eine Klasse, in Tests ersetzbar)
  http.py                kleiner JSON-Client auf urllib; maskiert Schlüssel in Fehlern
  connect/keys.py        API-Keys und Ports aus den Dateien der Dienste lesen
  connect/apps.py        AudioARR und Filmarr: Ersteinrichtung, API-Key
  connect/wire.py        in die Apps eintragen, die Apps verknüpfen; Optionen, Bericht, Adressen
  connect/links.py       die Verbindungen der Dienste untereinander (Tabelle und Handler)
  connect/logins.py      eine Anmeldung einrichten, wo ein Dienst jeden hineinlässt
  connect/servarr.py     Radarr, Sonarr, Prowlarr: Einträge anlegen über das Schema des Dienstes
  connect/overview.py    `arr connect --list` und die Ansicht der Oberfläche: Stand und Adressen
  connect/managed.py     qBittorrent-Zugang; Hostliste, Ordner und Kategorien von SABnzbd
tests/                   pytest; fakes.py hat Nachbauten von AudioARR/Filmarr/Diensten
```

Regeln, die der Aufbau durchsetzt:

- **Nur Standardbibliothek**, Python 3.9 oder neuer. `arr` läuft auf einem nackten Server.
- **`compose.yaml` wird erzeugt**, nie bearbeitet: dieselbe Auswahl ergibt denselben Text. Werte
  der Person (Pfade, Versionen, Geheimnisse) stehen in `.env` und werden als `${NAME}` eingesetzt,
  nie in die Datei geschrieben.
- **Ein Dienst, eine Zeile in `catalog.py`.** Alles andere (Compose, Ordner, Adressen,
  `arr services`) liest dort.
- **Keine Geheimnisse in Ausgaben.** `Http(..., secrets=[…])` maskiert sie in Fehlern; Schlüssel
  kommen nie in Logs, Berichte oder Tests (die Tests benutzen erfundene).
- **`.env`, `.arr-secrets.json` und Sicherungen sind `0600`** vom ersten Byte an.
- **Root arbeitet im Medienordner und unter `CONFIG_ROOT` nur über `files.py`.** Dort schreibt auch
  der Benutzer der Dienste; ein `mkdir`, `chown` oder `write_text` über den Pfad folgte einem Link,
  den er im passenden Moment dorthin legt.

## Prüfen

```bash
pip install -e '.[dev]'          # pytest, ruff, shellcheck-py
ruff check src tests && ruff format --check src tests
shellcheck -x install.sh get.sh
pytest
```

oder alles wie in CI, ohne etwas zu installieren:

```bash
docker build --target check .
docker build --target check --build-arg PYTHON_IMAGE=python:3.9-slim .    # ältestes Python
```

Die Oberfläche (`tui.py`) kennt curses nur in `CursesScreen`; alles andere spricht mit einem
kleinen `Screen` (Text setzen, Taste lesen). `test_tui.py` ersetzt ihn durch ein Raster aus Zeichen
und prüft, was auf dem Schirm steht und welche `docker compose`-Befehle laufen (immer mit
`capture=True`: Ausgabe mitten in der Oberfläche würde sie zerstören). `test_tui_terminal.py` startet
sie in einem Pseudo-Terminal gegen ein erfundenes `docker`; das sind die einzigen Tests, die die
curses-Aufrufe selbst ausführen (sie werden übersprungen, wo es kein `curses`, kein Terminfo für
`xterm` oder keine Pseudo-Terminals gibt). Ein Dienst mit Container-Aktionen im Hintergrund muss
seine Ausgabe immer abfangen.

Pakete dazunehmen und wegnehmen ist die Ausnahme: `arr add` und `arr remove` laufen in einem Thread
(`Change` in `tui.py`) mit einer eigenen Konsole und einem Docker, dessen Ausgabe nicht ins Terminal
geht (`progress.py`). `TuiConsole` schreibt, was der Befehl sagt, in ein Log und reicht Fragen
(`ask`, `confirm`, `choose_many`) an die Oberfläche weiter, die sie am unteren Rand stellt.
`Docker(home, sink)` liest die Zeilen von `docker compose` (ohne Terminal sind es einfache Zeilen
wie `Image … Pulled` und `Container … Started`), und `Run` zählt sie pro Befehl: daraus wird
„Images laden 2 von 5“. Wer in `commands.py` oder `install.py` Ausgabe oder Fragen für `add` und
`remove` ändert, nimmt `ctx.console` und `ctx.docker.compose`, nie `print` oder `input`. Wer an der Oberfläche arbeitet, sieht sie sich am besten in `tmux`
an (`tmux new -d -x 100 -y 30 …`, dann `tmux capture-pane -p`) mit einem erfundenen `docker` im `PATH`.

`install.sh` testen die Tests mit `--dry-run` gegen erfundene Systeme: `ARR_OS_RELEASE` zeigt auf
eine selbstgeschriebene os-release-Datei, `ARR_KERNEL` setzt den Kernel, ein eigener `PATH` mit nur
den erlaubten Programmen bestimmt, was „installiert“ ist. Es wird nie etwas installiert.

Die Tests rufen `docker compose config` für jede sinnvolle Paket-Kombination auf (ohne Docker-Dienst;
sie werden übersprungen, wenn `docker compose` fehlt; die Tests von `get.sh` brauchen `git` und
laufen gegen ein lokales Repository) und sprechen mit Nachbauten von AudioARR und
Filmarr (`tests/fakes.py`), die der Dokumentation der Apps folgen: Ersteinrichtung mit `setup code`,
API-Key mit CSRF, Einstellungen, Verbindungen.

CI (`.github/workflows/ci.yml`) baut dasselbe `Dockerfile` für Python 3.9 und 3.13, auf
GitHub-Runnern. Ein eigener Runner ist bewusst nicht vorgesehen: das Repository ist öffentlich, und
ein eigener Runner dürfte keinen Code aus Pull Requests von Fremden ausführen.

## Wenn AudioARR oder Filmarr ein neues Release bekommt

Die Versionen stehen in `src/arrcli/versions.py` (Vorgabe für neue Installationen) und in
`.env` jeder Installation (`arr update --audioarr X.Y.Z --filmarr X.Y.Z`). Nach einem Release der
Apps `versions.py` anheben, im `CHANGELOG.md` vermerken. Die Schnittstellen, die `arr` benutzt
(`/api/v1/auth/*`, `/api/v1/settings/*`, `/api/v1/connections`), sind in den Anleitungen der Apps
beschrieben; ändern sie sich, passt `connect/apps.py` und `connect/wire.py` an und `tests/fakes.py`
mit.

## Einen VPN-Anbieter dazunehmen

Ein `Provider(...)` in `providers.py`: der Name, den gluetun für `VPN_SERVICE_PROVIDER` erwartet,
dazu je Art (WireGuard, OpenVPN) die Felder, die der Anbieter verlangt (siehe die Seite des
Anbieters in der gluetun-Wiki). Braucht er eine Variable, die noch nicht in `compose.py`
(`WIREGUARD_VARIABLES`, `OPENVPN_VARIABLES`) und `ENV_SECTIONS` steht, dort eintragen;
`test_providers.py` merkt, wenn ein Feld nicht bis gluetun kommt.

## Einen Dienst für Leute anbieten

Ein Dienst, den die Reverse-Proxy-Auswahl von Anfang an anbieten soll (Jellyfin, Seerr, …), bekommt
in `catalog.py` `public=True`; alle anderen mit Weboberfläche gibt es nur nach `arr proxy add`. Die
Caddyfile entsteht in `proxy.render_caddyfile` aus Auswahl und `.env` und wird bei jedem
`write_all` neu geschrieben. Wer sie ändert, prüft sie mit dem echten Caddy:
`caddy validate --config Caddyfile --adapter caddyfile` (die Tests tun das nicht, sie vergleichen
Text); im Sandkasten ließ er sich mit `go install github.com/caddyserver/caddy/v2/cmd/caddy@latest`
bauen.

## Einen Dienst dazunehmen

1. `Service(...)` in `catalog.py` eintragen (Image, Port, ob er `/data` braucht, ob er PUID/PGID
   kennt) und einem Paket zuordnen. Hinter das VPN darf jeder Dienst außer gluetun und Caddy
   (`vpn_capable=False`). Zwei Dienste im Tunnel teilen sich eine Adresse und damit die Ports: hat
   der neue den Port eines anderen, bekommt er `tunnel_port` und in `tunnel_env` die Einstellung,
   die ihn dorthin verlegt (so bei den 4K-Instanzen und SearXNG). `test_catalog.py` prüft, dass
   keine zwei Dienste im Tunnel denselben Port belegen.
2. Braucht er Ordner im Medienordner: `MEDIA_DIRS` in `prepare.py`.
3. Steht sein API-Key in einer Datei: einen Leser in `connect/keys.py` und in `READERS`; wohin er
   in den Apps gehört, steht in `connect/wire.py` (`FILMARR_KINDS`, `AUDIOARR_KEYED`).
4. `pytest` laufen lassen: `test_compose.py` prüft alle Kombinationen mit `docker compose config`.

## Das NAS

`nas.py` kennt `mount` nur über die Klasse `System` (Befehle, Dateien des Rechners, Netz); die Tests
ersetzen sie durch `FakeSystem` (`tests/test_nas.py`), das nur eine Zeile in eine erfundene
mountinfo schreibt. Die Pfade lassen sich mit `ARR_FSTAB`, `ARR_NAS_DIR`, `ARR_SYSTEMD_DIR`,
`ARR_MOUNTINFO` und `ARR_OS_RELEASE` verlegen. Regeln:

- Das Passwort steht nur in `nas.credentials` (`0600` vom ersten Byte), nie in fstab, in `arr.json`,
  in einer Befehlszeile oder in `repr(Plan)`. `smbclient` bekommt es über `PASSWD`.
- Der fstab-Block wird erst geschrieben, nachdem ein Probe-Einbinden (`mount -T <Datei> <Ordner>`,
  mit genau der Zeile des Blocks) klappte.
- `State.nas` (`arr.json`) lässt `Docker.compose` das Starten (`up`, `start`, `restart`, `create`,
  `run`) verweigern, solange der Ordner nicht in `/proc/self/mountinfo` steht: an einer Stelle,
  damit weder die Oberfläche noch `arr vpn` oder `arr proxy` daran vorbeikommen.
- `prepare.create_folders` legt Ordner, die root nicht anlegen darf (NFS „root squash“), als
  `PUID:PGID` an und meldet einen Besitzer, den das NAS nicht setzen lässt, als Hinweis.

Im Sandkasten ließ sich der Ablauf gegen ein echtes `mount -T`, `/proc/self/mountinfo` und den
Probe-Schreiber als `PUID` fahren, wenn ein vorgeschaltetes `mount` die Zeile als `tmpfs`
einbindet; die Zeilen des fstab-Blocks und die Docker-Ergänzung hat der echte
`systemd-fstab-generator` und `systemd-analyze verify` gelesen. Einen NFS- oder SMB-Server gab es
dort nicht (dem Kernel fehlen die Clients).

## Dienste mit Docker-Zugang, Werten und Newt

- **Docker-Socket**: `Service(docker_socket="rw"|"ro")`. `docker_access(...)` in `catalog.py` liefert
  die Dienste, `arr install` und `arr add` warnen und fragen. Wer ihn bekommt, steht in der Anleitung
  (Zusatzdienste).
- **Werte, die ein Dienst verlangt**: `Setting(...)` an `Service.settings` (Name in `.env`, Frage,
  Hinweis, versteckt, Pflicht, Vorgabe, `option` für ein Argument von `arr install`). Geheimnisse
  (`hidden=True`) nur ohne Echo, über `ARR_<NAME>` oder `arr config set`, nie als Argument.
  Pflichtwerte stehen in der Compose-Datei als `${NAME:?…}`, `arr start` und `arr config apply`
  prüfen sie vorher (`install.check_settings`).
- **Etiketten**: `auto_update=False` nimmt einen Dienst aus Watchtower, `autoheal=False` aus Autoheal
  (gluetun, AudioARR, Filmarr und alles mit `docker_socket` für Watchtower). Ein neuer Dienst bekommt
  beides, sofern er nichts anderes sagt.
- **Newt**: `State.newt_services` (was freigegeben ist), `State.newt_reach()` (dazu gluetun, wenn ein
  Dienst im Tunnel freigegeben ist). `compose._networks` hängt nur diese Dienste an `arr_newt`;
  Newt selbst hängt nur dort. Ein neuer Dienst mit `public=True` wird von `newt.offer_new` freigegeben.
  Ein Dienst mit `network_mode: host|none` (Beszel-Agent, Autoheal) bekommt weder Ports noch Netze.

## Wer der Proxy ist

`State.proxy` ist `none`, `caddy`, `newt` oder `external`. Daraus rechnet `proxy.sync_addresses` bei
jedem `install.write_all` drei Werte in `.env` aus, die niemand von Hand setzt: `ARR_CADDY_IP` und
`ARR_NEWT_IP` (die letzte Adresse ihres Netzes; Docker vergibt von vorn) und `ARR_PROXY_TRUSTED`.
AudioARR und Filmarr bekommen ihn als `FORWARDED_ALLOW_IPS`, das liest ihr `uvicorn`.

- Eine feste Adresse geht nur in einem Netz mit eingetragenem Bereich, deshalb hat auch `arr_newt`
  einen (`ARR_NEWT_SUBNET`, vorgegeben das Netz nach `ARR_SUBNET`).
- Der Name `arr_newt` steht mit Absicht im Alphabet hinter `arr_network`: Hängt ein Container an
  beiden, nimmt Docker das erste nach dem Namen für den Weg nach draußen. Bis 0.3.0 hieß das Netz
  `arr_edge` und hatte keinen Bereich; ein vorhandenes Netz bekommt keinen mehr dazu.
- Ein Proxy auf dem Server selbst, auch in einem fremden Container, kommt über den veröffentlichten
  Port und erscheint im Container als erste Adresse von `ARR_SUBNET`. `127.0.0.1` in `ARR_PROXY_IP`
  steht dafür.

Ausprobiert mit einem echten Docker 29, dem echten Caddy und Newt und `uvicorn` als Attrappe für
AudioARR: in jeder Einstellung wird nur der gewählte Proxy geglaubt, auch nach dem Wechsel von 0.3.0.

## Eine Verbindung zwischen Diensten dazunehmen

Eine Verbindung heißt „`source` wird in `target` eingetragen“ (`Link` in `connect/links.py`).

1. Ein `Link(quelle, ziel, "Was", "handler")` in `_service_links()`; bei einer Anmeldung, die nur
   ein Mensch machen kann, in `MANUAL` (`kind="manual"`) und die Zeilen in `manual_lines`.
2. Ein Handler `def handler(net: Net, link: Link)` in derselben Datei und in `HANDLERS`: zuerst
   nachsehen, ob es die Verbindung schon gibt (`net.say(link, "already", …)`; auch unter einer
   anderen Adresse, damit nichts doppelt entsteht), dann bei `net.options.dry_run` nur `"todo"`
   melden, sonst anlegen und `"done"`. Fehlt ein Schlüssel oder antwortet der Dienst nicht, ist
   das `net.blocked(…)`, kein Fehler; ein HTTP-Fehler ist `net.error(…)`.
3. Adressen kommen aus `net.inner(name, caller)` und `net.hostport(name, caller)`, nie aus einem
   festen Text: wer ruft, bestimmt die Adresse (`localhost` zwischen zwei Diensten im Tunnel,
   `gluetun` von außen in den Tunnel, der Server im Docker-Netz aus dem Tunnel nach außen). `caller`
   ist beim Eintragen von X in Y fast immer Y.
4. Radarr, Sonarr und Prowlarr legt man über ihr Schema an (`Servarr.template`, `fill`): nicht
   Felder raten, sondern die des Dienstes ausfüllen.
5. Test in `tests/test_links.py` gegen die Attrappen in `tests/fakes.py` (`FakeServarr`,
   `FakeBazarr`, `FakeSeerr`): angelegt, zweiter Lauf ändert nichts, Trockenlauf legt nichts an,
   Dienst nicht erreichbar ist „blocked“.

## Was bisher nicht gegen echte Dienste lief

Gebaut und getestet ist gegen Nachbauten und `docker compose config`. Noch nicht an einem echten
Server probiert (Probebetrieb):

- das Starten der echten Container und das Laden der Images von AudioARR und Filmarr ohne
  Anmeldung (geht erst, wenn die Pakete auf `ghcr.io` öffentlich sind)
- das NAS: ein echtes Einbinden per NFS und SMB (`mount.nfs`, `mount.cifs`) an einem echten NAS, die
  Meldungen, auf die `explain_mount_error` zielt (aus den Handbüchern und Beispielen, nicht an
  Geräten geprüft), die Auflistung der Freigaben mit `showmount` und `smbclient`, Hardlinks und
  Besitzer über SMB mit `forceuid`, die Reihenfolge beim Hochfahren mit `docker.service` und
  `RequiresMountsFor=`, ein LXC-Container
- die Ersteinrichtung von AudioARR und Filmarr über `arr connect` an den echten Apps
- Jellyfins Datenbank als Quelle für den API-Schlüssel (Tabelle `ApiKeys` aus der Dokumentation und
  den Quellen, nicht an mehreren Versionen geprüft)
- der qBittorrent-Zugang aus dem vorläufigen Passwort und in SABnzbd die `host_whitelist`, die
  Ordner und die Kategorien (gebaut nach den Quellen von qBittorrent 5.2 und 5.3 und SABnzbd 5.2; die
  Nachbauten in `tests/fakes.py` antworten so)
- gluetun mit einem echten Anbieter, auch der HTTP-Proxy für AudioARR, der weitergeleitete Port
  (`arr vpn status` liest ihn aus `/tmp/gluetun/forwarded_port`, nicht an einer echten gluetun-
  Version geprüft) und die Umgebung des laufenden Containers in `arr vpn config`
- Mousehole: das Image `tmmrtn/mousehole`, sein Zustandsordner (`MOUSEHOLE_STATE_DIR_PATH`, hier
  `/var/lib/mousehole`), der Lauf als `PUID:PGID`, die Anmeldung mit `MOUSEHOLE_AUTH_PASSWORD`, die
  Liste `MOUSEHOLE_ALLOWED_HOSTS` und der Lauf im Tunnel. Die Angaben stammen aus der Beschreibung
  des Images auf Docker Hub, nicht aus einem Lauf
- die Installation von Docker auf echten Systemen: das Skript von get.docker.com ist bekannt,
  aber von `install.sh` nur im Trockenlauf geprüft; die Pakete für Arch (`docker`,
  `docker-compose`) und openSUSE (`docker`, `docker-compose`) stammen aus den Paketlisten der
  Distributionen, nicht aus einem Lauf
- Caddy mit einem echten Namen und echtem Zertifikat (Let's Encrypt). Geprüft ist nur, dass die
  erzeugte Caddyfile für `auto`, `internal` und `off` mit dem echten `caddy validate` gültig ist,
  mit und ohne Dateien in `custom/`. Dass ein Dienst im Tunnel (`gluetun:8081`) für Caddy
  erreichbar ist (Firewall von gluetun), ist nicht probiert; ebenso `caddy reload` im laufenden
  Container und die Hinweise für Jellyfin und Seerr (aus der Dokumentation, nicht aus einem Lauf)
- `get.sh` gegen das echte GitHub (die Tests laufen gegen ein lokales Repository und einen
  nachgebauten `git`)
- die Meldung von `ghcr.io`, wenn es ein Image verweigert: `arr` erkennt sie an „denied“,
  „unauthorized“ oder „authentication“ in der Ausgabe von `docker manifest inspect`
- die Merkdatei `/etc/arr/home` auf einem echten System (nicht schreibbar, anderer Benutzer)
- SearXNG mit eingebetteter Konfiguration (`configs:` braucht Docker Compose ab 2.23.1)
- die Oberfläche gegen ein echtes Docker: sie lief nur in einem Pseudo-Terminal (und in `tmux`)
  gegen ein erfundenes `docker`. Nicht gesehen: die echte Ausgabe von `docker ps` und
  `docker stats` auf einem Server (Formate nach der Dokumentation von Docker), das Verhalten bei
  vielen Containern, andere Terminals (Mac-Terminal, Windows Terminal über SSH, PuTTY) und
  Farben dort
- die beiden 4K-Instanzen (`radarr4k`, `sonarr4k`) als echte Container; `docker compose config`
  nimmt die Datei an, gestartet wurden sie nicht
- die Wahl, welche Dienste im VPN laufen (`--vpn-services`, `arr vpn add | remove | set --services`,
  `v` in der Oberfläche): geprüft sind die erzeugten Dateien (`docker compose config` für alle
  Kombinationen, auch alles im Tunnel) und die Reihenfolge der Befehle (erst stoppen, dann
  starten). Nicht probiert gegen ein echtes Docker: dass ein Dienst beim Wechsel seinen Port
  freigibt und gluetun ihn übernimmt (oder umgekehrt), alle Dienste im Tunnel mit einem echten
  Anbieter, die Ports der 4K-Instanzen (7879/8990) und von SearXNG (8082) im Tunnel
  (`RADARR__SERVER__PORT`, `SONARR__SERVER__PORT`, `GRANIAN_PORT` aus den Dokumentationen), und
  dass die Apps die Dienste unter `gluetun:<Port>` erreichen

- Newt gegen ein echtes Pangolin (Verbindung mit ID und Secret, `cap_drop: ALL` und `no-new-privileges`
  beim Image `fosrl/newt`, Newt ohne `NET_ADMIN` im Userspace-Modus laut Dokumentation, nicht
  gelaufen), dass Newt `gluetun:<Port>` durch gluetuns Firewall erreicht und dass gluetun dem Netz
  `arr_newt` beitreten und es verlassen kann, ohne die Dienste im Tunnel zu verlieren (`arr newt
  allow|deny` stoppt sie dafür vorher)
- die neuen Dienste als echte Container: Dockhand (Socket als `PUID:PGID`), Beszel-Agent (Schlüssel,
  Host-Netz), qui, Homarr (`SECRET_ENCRYPTION_KEY`), FlareSolverr im Tunnel von Prowlarr,
  Watchtower (die Abspaltung `nicholas-fedor/watchtower` mit Etiketten und mit Containern, die am
  Netz von gluetun hängen) und Autoheal (wirkt nur bei Containern mit Healthcheck)
- die Image-Namen und Umgebungsvariablen der neuen Dienste stammen aus deren Dokumentation, nicht
  aus einem Lauf

- die Verbindungen der Dienste untereinander (`connect/links.py`): gebaut gegen die
  veröffentlichten OpenAPI-Beschreibungen von Radarr, Sonarr und Prowlarr (v3 und v1: Schema holen,
  Felder nach Namen füllen, anlegen), die Einstellungen von Bazarr (`POST /api/system/settings`,
  Formularfelder `settings-<bereich>-<name>`) und die Server-Schnittstelle von Seerr
  (`/api/v1/settings/radarr` und `sonarr`). Getestet gegen Attrappen, die deren Antworten
  nachsprechen; nicht gegen echte Dienste in mehreren Versionen. Offen: ob jede Version die Felder
  `useSsl`, `urlBase`, `movieCategory`/`tvCategory` und `syncLevel` unter diesem Namen führt (fehlt
  eins, steht es in der Ausgabe) und welches Qualitätsprofil Seerr bekommt (nach dem Namen
  gewählt, sonst das erste)
- die Adresse, unter der ein Dienst im VPN-Tunnel einen außerhalb erreicht: `arr` nimmt die erste
  Adresse von `ARR_SUBNET` (den Server im Docker-Netz) mit dem Port, den der Server veröffentlicht,
  weil ein Dienst im Netz von gluetun andere nicht beim Namen findet. Das folgt aus den Regeln von
  Docker und gluetuns `FIREWALL_OUTBOUND_SUBNETS`, nicht aus einem Lauf; ob Prowlarr im Tunnel
  Radarr so erreicht, ist der erste Punkt für den Probebetrieb

Nicht gebaut, bewusst: der Einrichtungsassistent von Jellyfin, Audiobookshelfs Root-Konto und
Bibliothek, Indexer in Prowlarr, Keycloak.
