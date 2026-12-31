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
  firstrun.py            ob Jellyfin, Audiobookshelf und Seerr antworten und schon einen Admin haben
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
  dockercli.py           `arr docker`: was die Dienste mit Docker dürfen
  safeupdate.py          eine App aktualisieren: Kopie, neue Version, warten, sonst zurück
  systemd.py             Aufträge aus einem Container: Datei annehmen, Dienst, der auf sie wartet
  updater.py             der Update-Knopf der Apps: Auftrag und Stand als Dateien
  updatercli.py          `arr updater`: ein, aus, Stand
  backup.py              eine Sicherung schreiben, lesen, auspacken und an ihren Platz tauschen
  backupcli.py           `arr backup`, `arr restore`: Fragen, Docker, was auf einem neuen Server anders ist
  foreign.py             was eine Sicherung außer arr mitbringt: eigene Dienste mit mehr Rechten, Links
  gate.py                zwei Server: die Sperre vor den Containern, und was nur zu diesem Server gehört
  pair.py                zwei Server: ihr gemeinsamer Ordner auf dem NAS, Schlüssel und Unterschrift
  pairbox.py             die Zugriffe darauf, als eigenes kleines Programm mit Zeitgrenze
  pairwatch.py           der Wächter: entscheidet, wer dran ist (fasst selbst nichts an)
  pairservice.py         der Wächter als Dienst von systemd
  pairjobs.py            was er tun lässt: anhalten, starten, kopieren, einspielen
  paircopy.py            die Kopie der Einstellungen: in Stücken, verschlüsselt, nur Änderungen
  paircli.py             `arr pair`
  notify.py              Nachrichten an ntfy oder Discord
  snapshot.py            was zu einer Kopie der Einstellungen gehört; Datenbanken im Betrieb lesen
  mirror.py              einen Ordner auf dem Stand der Einstellungen halten (nur was sich änderte)
  backrest.py            Backrest: erste Einstellung, Platte, Auftrag und Antwort als Dateien
  backrestcli.py         `arr backrest`: Stand, Kopie, neue Platte
  restic.py              für `arr restore` eine Sicherung aus einem restic-Repository holen
  bcrypt.py              der Hash für das Passwort von Backrest (Python hat keinen)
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
  connect/setup.py       Ersteinrichtung von Jellyfin, Audiobookshelf und Seerr: Konto, Bibliotheken
  connect/written.py     Radarr und Sonarr in den Dateien von Unpackerr und Recyclarr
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
- **Was aus einem Container kommt, ist nur Text von einem Fremden.** Dateien der Dienste liest
  `files.read` (keine Links, nur gewöhnliche Dateien, mit Größengrenze), Antworten `Http` (mit Grenze für
  Größe und Zeit, keine Weiterleitung zu einem anderen Server). `ui.tidy` nimmt Steuerzeichen heraus,
  bevor etwas ins Terminal kommt; wer etwas ausgibt, nimmt dafür `ctx.console`.
- **Eine Sicherung kann jemand geändert haben.** `foreign.strange` vergleicht, was Docker Compose mit und
  ohne `compose.custom.yaml` versteht, und meldet alles, was nicht in `HARMLESS` steht, auch Schlüssel,
  die es noch nicht kennt. Schreibt `compose.py` Neues, betrifft das die Liste nicht: verglichen wird nur,
  was dazukommt.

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

Dann ist in `arr` nichts zu tun. Die Installation fragt GitHub nach dem neuesten Release
(`prepare.newest_version`), `arr update` holt es (`safeupdate.py`), und in `.env` steht die Nummer, die
läuft. Wer eine Version nennt, hält die App dort fest (`State.fixed` in `arr.json`).
`versions.FALLBACK` gilt nur, wenn GitHub bei einer Installation nicht antwortet, und muss nicht
gepflegt werden.

Die Schnittstellen, die `arr` benutzt (`/api/v1/auth/*`, `/api/v1/settings/*`, `/api/v1/connections`),
sind in den Anleitungen der Apps beschrieben. Ändern sie sich, passt `connect/apps.py` und
`connect/wire.py` an und `tests/fakes.py` mit, und zwar **bevor** das Release der App erscheint: neue
Installationen bekommen es sofort.

## Der Update-Knopf der Apps

AudioARR und Filmarr reden mit `arr` nur über zwei Ordner (`updater.py`), nie über Docker oder einen
Port. Beide Seiten kennen dieses Protokoll; ändert es sich, steigt `PROTOCOL`, und die Apps müssen mit.

Die App schreibt `/arr/inbox/request.json` (erst unter anderem Namen, dann umbenannt):

```json
{"protocol": 1, "id": "3f1c…", "action": "update", "version": "0.17.0"}
```

`arr` nimmt die Datei heraus und schreibt `/arr/status/status.json`:

```json
{"protocol": 1, "arr": "0.5.0", "job": {"app": "audioarr", "id": "3f1c…", "old": "0.16.0",
 "new": "0.17.0", "state": "running", "step": "pull", "code": "", "detail": "",
 "started_at": "2026-01-31T10:00:00Z", "finished_at": ""}}
```

- `state`: `running`, `done`, `failed` (die alte Version lief weiter), `rolled_back` (die neue lief
  nicht, die alte läuft wieder), `broken` (beide laufen nicht).
- `step`: die Schlüssel von `safeupdate.STEP_WORDS`. `code`: die von `safeupdate.WORDS`. Die Apps
  übersetzen beide; ein neuer muss auch dort dazu.
- `job` ist `null`, solange es noch keinen Auftrag gab. Gibt es die Datei nicht, zeigt die App keinen
  Knopf.

Der Ordner `inbox` gehört dem Benutzer der Dienste, also einer App, die übernommen sein kann. Darum
folgt `take_request` dort keinem Link, wartet auf keine Pipe, liest höchstens 4 KB und nimmt aus der
Datei nur Kennung und Versionsnummer.

`updater/journal.json` gibt es nur, während ein Update läuft. Liegt sie nach einem Abbruch noch da,
startet systemd den Dienst, und `recover` räumt auf. Wer sonst Dienste stoppt oder ihre Ordner kopiert,
nimmt `safeupdate.undisturbed`, damit kein Update dazwischenkommt. `arr restore` nimmt nur
`safeupdate.alone`: ein abgebrochenes Update kann der Grund sein, zurückzugehen, und das Journal geht
mit dem alten Stand beiseite.

`ARR_GITHUB_API` und `ARR_SYSTEMD_DIR` stellen für Versuche GitHub und den Ordner der systemd-Dienste
um.

## Backrest und die Kopie der Einstellungen

Backrest läuft als `PUID`, ohne Docker-Zugang, und sieht die Einstellungen nie dort, wo die Dienste
schreiben. Es sichert `backrest/settings` (im Container `/arr/settings`), und vor jeder Sicherung läuft
in ihm `copy.sh` als „Hook“:

1. `copy.sh` legt eine Nummer nach `/arr/inbox/request`.
2. systemd (`arr-backrest.path`) startet `arr backrest run`. Das liest höchstens die Nummer, sonst nichts
   (`systemd.take`), und bringt die Kopie auf den neuesten Stand (`mirror.refresh`).
3. `arr` schreibt `/arr/status/answer`: `<Nummer> running|done|failed <Grund>`. Bei `failed`, ohne
   Antwort oder ohne die Platte bricht der Hook ab, und es gibt keine Sicherung (`ON_ERROR_FATAL`).
4. Nach der Sicherung zeigt `check.sh`, was `arr` nicht sauber kopieren konnte (`status/problems`).

Der Ordner `settings` ist aufgebaut wie ein Archiv von `arr backup`, mit `arr-backup.json` als letzter
Datei: fehlt sie, ist die Kopie nicht fertig. Weil alles darin `PUID` gehört, steht der wahre Besitzer
unter `owners` in dieser Datei; `backup._Folder` liest den Ordner wie ein Archiv und setzt ihn wieder.
Bilder sind Hardlinks und keine Kopien.

`config.json` von Backrest schreibt `arr` nur, wenn es keine gibt. Ein neues Format hebt Backrest selbst
an; `_SCHEMA` ist die Fassung, die `arr` schreibt. Der Schlüssel des Repositorys steht in
`.arr-secrets.json` und bleibt auch nach `arr remove backup`.

Die Platte erkennt `arr` an einem leeren Ordner `.arr-disk-<Nummer>` darauf. Fangen die Sicherungen neu an
(anderer `BACKUP_ROOT`, neue Platte), nimmt `arr` in `config.json` die `guid` des alten Repositorys heraus:
nur dann legt Backrest ein neues an, sonst schlüge jede Sicherung fehl (`backrest._new_place`).

## Zwei Server

Was `arr pair` tut und was es verspricht, steht in [Zwei Server](zwei-server.md). Auf beiden Servern läuft
derselbe Wächter (`arr-pair.service`); sie reden nur über den Ordner `.arr-pair` auf dem NAS. Regeln:

- **Nie auf beiden, im Zweifel auf keinem.** Wer so lange nicht unterschreiben kann (`LIMIT`), dass der
  andere gleich übernimmt (`PATIENCE`), hält an, ohne zu fragen. Wer an diesen Zeiten dreht, lässt Platz fürs
  Anhalten dazwischen. Jeder misst mit seiner eigenen Uhr (`pair.clock`), die Uhrzeiten der beiden werden nie
  verglichen.
- **Wer übernimmt, entscheidet das NAS**: `claim-<Nummer>` lässt sich nur einmal anlegen (`O_EXCL`).
- **Nur der Wächter öffnet die Sperre.** `Docker.compose` hängt bei einem Paar `compose.pair.yaml` an: jeder
  Dienst, auch jeder eigene, bekommt den Ordner `/run/arr-pair/active` mit `create_host_path: false`. Docker
  weigert sich, einen Container zu starten, dessen Ordner fehlt, auch bei `restart: unless-stopped`.
- **Der Wächter wartet auf nichts.** Was dauern kann, ist ein Auftrag in einem eigenen Prozess
  (`arr pair job …`, `pairjobs.py`), den er jederzeit beenden darf und der danach noch einmal laufen kann.
  Auch jeder Griff aufs NAS ist ein Prozess, als `PUID:PGID` und mit Zeitgrenze (`pairbox.py`).
- **Was jeder Server für sich hat**, steht an zwei Stellen: `gate.OWN` (Werte in der `.env`) und
  `snapshot.wanted` (Dateien im Ordner von `arr`). Alles andere kommt mit der Kopie, auch was ein neuer
  Befehl dort ablegt.
- **Eine Zeit lang haben beide verschiedene Versionen von `arr`**, denn `arr self-update` läuft erst auf dem einen.
  In die Dateien auf dem NAS kommt also nur etwas dazu, und wer sie liest, kommt ohne das Neue aus.
- **Ein neuer Befehl, der etwas ändert oder startet**, ruft zuerst `gate.require_open`. Was einem Paar den
  Boden wegzieht (anderes NAS, anderer Benutzer), ruft `gate.require_single`.
- **Was auf dem NAS liegt, kann jeder ändern, der auf die Freigabe darf.** Darum ist alles unterschrieben
  (`pair.Seal`), nichts zählt vor der Unterschrift, auch kein Name einer Datei, und nichts wird ohne Grenze
  gelesen. Ob jemand etwas Altes zurückgelegt hat, sagt keine Unterschrift. Also gilt nur, was neuer ist als das,
  was schon da war (Nummer der Führung, Lebenszeichen, Kopie), und die eigene Unterschrift erst, wenn sie beim
  nächsten Mal noch dasteht (`Watch.sure`). Wer jedem Server im richtigen Moment etwas anderes zeigt, bringt
  trotzdem beide zum Laufen. Dagegen hülfe nur, den anderen direkt zu fragen, und das gibt es nicht.
- **Kein Dienst sieht diesen Ordner.** `gate.override` legt in jedem Container, der den Medienordner oder einen
  darüber einhängt, die leere Sperre über `.arr-pair`. Wer was einhängt, sagt `docker compose config`. Fehlt der
  Ordner beim Start, legt Docker ihn an, und zwar auf dem Server selbst, wenn das NAS gerade nicht eingebunden
  ist: darum glaubt `pair.Box` ihm nur, solange das NAS vor und nach dem Zugriff eingebunden ist.
- **Ordner der Dienste sind fremder Boden**: was dort als root oder als `PUID` auf dem Server selbst arbeitet, folgt
  keinem Link, geht von Ordner zu Ordner (`paircopy.Tree`) und sieht nach, ob noch dieselbe Datei gemeint ist
  (`snapshot._COPY`). Und Namen von Dateien gehören ins Journal, nicht in eine Nachricht (`pairjobs.MORE`).
- **Startet der Wächter nicht mehr**, hält systemd die Dienste an, mit einer Zeile Shell ohne `arr` und ohne Python
  (`pairservice._last_resort`). Sie richtet sich nach dem Alter von `/run/arr-pair/watch.json`: das ist immer die
  Zeit der letzten Unterschrift.

`test_pairwatch.py` spielt beide Wächter gegen ein erfundenes NAS mit einer eigenen Uhr durch, auch
Stunden voller Pech (`test_whatever_happens_never_both`): wer an `pairwatch.py` arbeitet, lässt das einmal mit
ein paar hundert Startwerten laufen. `test_pair.py` spielt die Befehle und Aufträge mit zwei Ordnern und
einem erfundenen Docker, `test_pair_strangers.py` jemanden, der auf die Freigabe oder in den Ordner eines
Dienstes schreiben darf (einiges davon nur als root). `ARR_PAIR_RUN` verlegt `/run/arr-pair`.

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

- **Docker**: `Service(docker=DockerAccess(…))` nennt die Anfragen, die ein Dienst stellen darf (Methode
  und Pfad als regulärer Ausdruck, der ganze Pfad muss passen). Den Socket bekommt nur der
  Socket-Proxy; die Liste steht als Etikett an dem Container, der fragt (`compose._access_labels`), und
  der Proxy erkennt ihn an seiner Adresse in `arr_socket`. Ein Dienst im Netz des Servers
  (Beszel-Agent) hat dort keine: seine Liste steht am Proxy selbst und gilt für die Adresse des
  Servers. `owns_server=True`, wenn sich mit der Liste der Server übernehmen lässt (Container anlegen).
  Was ein Dienst wirklich fragt, zeigt der Proxy mit `-loglevel=DEBUG`.
- **Rechte**: `compose._rights` nimmt jedem Container alle Sonderrechte; `Service.caps` gibt einzelne
  zurück, `drop_ids` lässt ihn als `PUID:PGID` laufen, `read_only` macht sein Dateisystem fest. Ein
  neuer Dienst bekommt nur, womit er nachweislich läuft: erst ohne alles starten, dann das Fehlende
  dazu. Lief er früher als root, `was_root=True`: `arr` übergibt dann seine Dateien.
- **Werte, die ein Dienst verlangt**: `Setting(...)` an `Service.settings` (Name in `.env`, Frage,
  Hinweis, versteckt, Pflicht, Vorgabe, `option` für ein Argument von `arr install`). Geheimnisse
  (`hidden=True`) nur ohne Echo, über `ARR_<NAME>` oder `arr config set`, nie als Argument.
  Pflichtwerte stehen in der Compose-Datei als `${NAME:?…}`, `arr start` und `arr config apply`
  prüfen sie vorher (`install.check_settings`).
- **Etiketten**: `auto_update=False` nimmt einen Dienst aus Watchtower, `autoheal=False` aus Autoheal
  (gluetun, AudioARR, Filmarr der Socket-Proxy und alles mit `docker` für Watchtower). Ein neuer Dienst bekommt
  beides, sofern er nichts anderes sagt.
- **Newt**: `State.newt_services` (was freigegeben ist), `State.newt_reach()` (dazu gluetun, wenn ein
  Dienst im Tunnel freigegeben ist). `compose._networks` hängt nur diese Dienste an `arr_newt`;
  Newt selbst hängt nur dort. Ein neuer Dienst mit `public=True` wird von `newt.offer_new` freigegeben.
  Ein Dienst mit `network_mode: host` (Beszel-Agent) bekommt weder Ports noch Netze, einer mit
  `needs_internet=False` (Autoheal) nur `arr_socket`.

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
   `FakeBazarr`, `FakeSeerr`, für die Ersteinrichtung `FakeJellyfin`, `FakeAudiobookshelf`): angelegt, zweiter Lauf ändert nichts, Trockenlauf legt nichts an,
   Dienst nicht erreichbar ist „blocked“.

## Die Ersteinrichtung von Jellyfin, Audiobookshelf und Seerr

`connect/setup.py` geht den Weg, den sonst der Einrichtungsassistent im Browser geht, über dieselbe
HTTP-Schnittstelle; was wann geschieht, steht in `connect/links.py` (`account`, `libraries`,
`seerr_setup`). Die Regeln:

- Das Passwort steht mit `pending` in `.arr-secrets.json`, **bevor** der Dienst es bekommt. Bricht der
  Lauf ab, macht der nächste damit weiter; `arr credentials` zeigt solche Einträge nicht.
- Nur ein Dienst, der sich als nicht eingerichtet meldet, bekommt ein Konto. Passt das gemerkte
  Passwort nicht (401), war jemand anders da, und `arr` hält sich heraus.
- `libraries` in `.arr-secrets.json` sind die Ordner, für die `arr` schon eine Bibliothek angelegt hat:
  eine, die dort steht und im Dienst fehlt, hat jemand gelöscht.
- Im Trockenlauf stehen Dienste, deren Konto erst käme, in `Options.planned`: was auf ihren API-Key
  wartet, ist dann „offen“, nicht „geht noch nicht“.

Was an den echten Diensten auffiel (Jellyfin 12.4, Audiobookshelf 3.0, Seerr 3.5):

- Jellyfin: `GET /Startup/User` legt den Benutzer erst an, den `POST /Startup/User` umbenennt; das
  Passwort nimmt es nur einmal (danach 403). Der API-Key gilt als `Authorization: MediaBrowser
  Token="…"`, nicht als `X-Emby-Token`. Während es startet, antwortet kurz ein Ersatzserver.
- Eine Bibliothek ohne `TypeOptions` bekäme für Staffeln und Folgen keine Quelle und bliebe ohne Titel.
- Audiobookshelf: `POST /init` geht genau einmal, danach 500.
- Seerr: die Adresse von Jellyfin nimmt es nur bei der ersten Anmeldung (danach 500); die Bibliotheken
  kommen über `POST /settings/jellyfin/library/sync` und sind erst einmal ausgeschaltet.

## Was gegen echte Dienste lief

Im Dezember 2026 einmal von Hand durchgespielt, vor 0.4.0: die echten Images in einem eigenen Docker
(29.10, Compose 5.8) auf einem Testrechner. Die Container hatten dabei kein Internet.

- `arr install` und `arr connect` mit Radarr 7.0, Sonarr 4.0, Prowlarr 3.2, Bazarr 1.6, Jellyfin 12.4,
  Seerr 3.5, SABnzbd 5.2, qBittorrent 5.3, Audiobookshelf 3.0, SearXNG und Mousehole 0.6, auch mit den
  4K-Instanzen: jeder API-Key gefunden, jede Verbindung eingetragen und vom Dienst selbst geprüft
- AudioARR 0.16.0 und Filmarr 0.7.0, aus ihrem Quelltext gebaut (AudioARR ohne ffmpeg):
  Einrichtungscode, Admin-Zugang, API-Key und „Einrichtung prüfen“ in beiden Apps
- die Ersteinrichtung von Jellyfin, Audiobookshelf und Seerr: neu, im VPN, mit Caddy davor, nach einem
  abgebrochenen Lauf, während Jellyfin noch startet, mit später dazugenommenem 4K und in Diensten, die
  jemand von Hand eingerichtet hatte; Jellyfin und Audiobookshelf fanden danach neue Dateien von selbst
- die Anmeldungen, die `arr` einrichtet: ohne Passwort kommt niemand hinein, mit dem aus
  `arr credentials` schon
- gluetun 3.41 mit einem eigenen OpenVPN-Server daneben: einzelne Dienste und alles im Tunnel, hinein
  und hinaus (`arr vpn add | remove`, `arr add vpn`, `arr remove vpn`), `arr restart | stop | start |
  destroy gluetun`, eigene Dienste im Tunnel, Caddy und Newts Netz vor Diensten im Tunnel
- Caddy ohne TLS: die Namen öffnen, wenn ein Dienst eingerichtet ist (`caddy reload` im laufenden
  Container)
- Pakete dazunehmen und entfernen, `arr update` auf eine andere Version der Apps, ein anderer
  Benutzer (`PUID`, `PGID`)
- der Umzug auf einen zweiten Server (ein zweiter Docker-Dienst in einem eigenen Netz, mit eigener
  Adresse): `arr backup --move`, `install.sh --restore` in andere Ordner, danach dieselben Anmeldungen,
  API-Keys, Verbindungen und Torrents; auf dem alten Server bleibt nach einem Neustart von Docker alles
  gestoppt. Dazu `arr restore` auf demselben Server, mit einer Sicherung von 0.4.0, über kaputte Dateien
  hinweg, und zurück zum alten Stand, wenn ein Port belegt ist
- der Umstieg einer Installation von 0.3.0: `arr self-update`, `arr update`, `arr connect`
- die Oberfläche in `tmux`, und `get.sh` gegen das echte GitHub
- Watchtower, Autoheal, Dockhand und Newt (mit `cap_drop: ALL`) starten und laufen

Die Rechte der Container und der Socket-Proxy danach, nach 0.4.0:

- eine neue Installation mit allen Diensten, eine ganz im VPN (OpenVPN) und der Umstieg einer von 0.4.0
  mit Caddy, Beszel-Agent und Dockhand: alles läuft und verbindet sich mit den Rechten aus dem Katalog
- Autoheal startet einen kranken Container neu, Watchtower erneuert einen, Dockhand zeigt Container und
  Logs, startet und stoppt; Anlegen und Löschen lehnt der Socket-Proxy ab
- nicht probiert, weil es ihre Images nur auf ghcr.io gibt: Homarr und qui; dazu WireGuard und ein
  Beszel-Hub

Der Update-Knopf danach, nach 0.4.0: AudioARR und Filmarr aus ihrem Quelltext mit erfundenen
Versionsnummern, eine eigene Registry unter dem Namen `ghcr.io`, ein Nachbau der Release-Liste von
GitHub (`ARR_GITHUB_API`) und systemd 252 in einem Container, der `arr` und den Docker-Socket hat:

- `arr updater on`, ein Klick im Browser, das Update in beiden Apps, auch beide zugleich (`arr` nimmt
  eins nach dem anderen)
- eine Version, die beim Start die Einstellungen löscht und abstürzt, und eine, die läuft und nie
  antwortet: die alte kommt mit ihren Einstellungen zurück
- `arr` mitten im Update hart beendet, an zufälligen Stellen: systemd startet es wieder, und App,
  `.env` und die Meldung in der App passen danach zusammen

Backrest, Unpackerr und Recyclarr danach, nach 0.4.0, mit den echten Images, Radarr, Sonarr, Prowlarr,
Bazarr, Jellyfin und qBittorrent und mit den Rechten aus dem Katalog (`cap_drop: ALL`, `PUID`):

- eine Sicherung, während ein Programm 10 000 Zeilen in der Sekunde in eine SQLite-Datei schreibt: alle
  Datenbanken in der Sicherung bestehen `PRAGMA integrity_check`, und keine Transaktion ist halb darin.
  Danach `restic check` und `prune` aus Backrest
- `arr restore` aus dem Ordner der Sicherungen in eine andere Installation: dieselben Zugänge, alle
  Verbindungen stehen, und Backrest sichert dort in dasselbe Repository weiter
- der Auftrag über systemd 252, auch zwei gleich nacheinander, und dass Backrest wartet, wenn die Antwort
  erst nach einer Minute kommt
- eine kaputte Datenbank (steht als Fehler neben der Sicherung), eine fehlende Platte und ein leerer
  `CONFIG_ROOT` (keine Sicherung)
- ein anderer `BACKUP_ROOT` und eine leere Platte an der alten Stelle (`arr backrest accept`): Backrest
  fängt dort neu an
- einen Ordner in der Oberfläche von Backrest zurückholen
- Unpackerr entpackt ein RAR-Archiv aus einem fertigen Torrent, den Radarr in seiner Warteschlange hat
- Recyclarr legt mit den Dateien von `arr` die Profile an; neben Filmarrs Profil „Filmarr“ ändert keiner
  der beiden, was der andere eingetragen hat (Filmarr aus seinem Quelltext)

Zwei Server (`arr pair`) danach, nach 0.4.0 und in den wichtigsten Punkten noch einmal nach 0.5.0: zwei
Server und ein NAS als drei Container mit systemd 255, jeder mit eigener Adresse und eigenem Docker 29.1
(einer mit der neuen Ablage für Images, einer mit der alten), die Medien über SSHFS, eine eigene Registry,
und 16 Dienste mit den echten Images, darunter Jellyfin, Seerr, Audiobookshelf, qBittorrent, SABnzbd,
Backrest, Dockhand und der Socket-Proxy (AudioARR und Filmarr aus ihrem Quelltext):

- `setup` und `join`: der zweite Server lädt genau dieselben Images
- `switch`, hin und zurück: je nach Dienst 25 bis 50 Sekunden Pause, beim ersten Mal etwas mehr, weil die
  Container dort erst entstehen. Danach sind Anmeldungen, Hör- und Filmpositionen, Benutzer, Torrents (ohne
  neue Prüfung), API-Keys und alle Verbindungen da
- ein harter Ausfall: nach 3 Minuten und 23 Sekunden sind alle Dienste auf dem anderen gestartet. Es fehlt,
  was nach der letzten Kopie kam, und Backrest sichert im selben Repository weiter
- das NAS weg, für beide und nur für den aktiven, auch mitten im Betrieb ausgehängt (`umount -l`); alles
  stromlos und danach ein Start ohne Netz; ein sauberer Neustart; ein belegter Port; Docker neu gestartet,
  ganz weg und hängend (`kill -STOP`), auch wenn dazu das NAS fehlt
- ein Wächter, der nicht mehr startet: nach 95 Sekunden hat systemd die Dienste angehalten, nach 3 Minuten
  und 41 Sekunden laufen alle auf dem anderen
- ein Update von AudioARR, Filmarr und Radarr und ein anderes `ARR_SUBNET`: beides kommt mit
- ein neuer zweiter Server anstelle eines kaputten, `leave` auf beiden, die Nachricht (an einen Nachbau von
  ntfy)
- 60 000 kleine Dateien in den Einstellungen: eine Kopie, in der sich nichts geändert hat, kostet 5 Sekunden
  Rechenzeit und bringt 6,5 MB aufs NAS (das Verzeichnis der Dateien)

## Was noch nicht gegen echte Dienste lief

Gebaut nach Dokumentation und Quellen und mit Nachbauten getestet, aber nicht an der echten Sache
probiert:

- **ein Download vom Suchen bis in die Bibliothek**, ob Torrent oder Usenet
- das Laden der veröffentlichten Images von AudioARR und Filmarr, und die Meldung von `ghcr.io`, wenn
  es ein Image verweigert: `arr` erkennt sie an „denied“, „unauthorized“ oder „authentication“ in
  der Ausgabe von `docker manifest inspect`
- ältere Versionen der Dienste: probiert ist von jedem eine, die aktuelle. Offen ist, ob ältere die
  Felder `useSsl`, `urlBase`, `movieCategory`/`tvCategory` und `syncLevel` unter diesem Namen führen
  (fehlt eins, steht es in der Ausgabe). Ebenso ältere Versionen von Docker Compose (die Konfiguration
  von SearXNG steht in `configs:`, das braucht 2.23.1)
- gluetun mit einem echten Anbieter und mit WireGuard, der HTTP-Proxy für AudioARR, der weitergeleitete
  Port (`arr vpn status` liest ihn aus `/tmp/gluetun/forwarded_port`) und `arr vpn check` gegen die
  echten Auskunftsseiten
- Mousehole mit einem echten MAM-Cookie
- das NAS: ein echtes Einbinden per NFS und SMB (`mount.nfs`, `mount.cifs`) an einem echten NAS, die
  Meldungen, auf die `explain_mount_error` zielt (aus den Handbüchern und Beispielen, nicht an
  Geräten geprüft), die Auflistung der Freigaben mit `showmount` und `smbclient`, Hardlinks und
  Besitzer über SMB mit `forceuid`, die Reihenfolge beim Hochfahren mit `docker.service` und
  `RequiresMountsFor=`, ein LXC-Container; ebenso, dass `arr restore` es auf dem neuen Server einbindet
- zwei Server mit einem echten NAS über NFS oder SMB (auch dort muss sich `claim-…` nur einmal anlegen
  lassen), mit zwei echten Rechnern, denen jemand den Strom nimmt, und mit einem echten Pangolin mit zwei
  Zielen: seine Seite stammt aus der Anleitung, die Pfade für die Health Checks antworten
- die Installation von Docker auf echten Systemen: das Skript von get.docker.com ist bekannt,
  aber von `install.sh` nur im Trockenlauf geprüft; die Pakete für Arch (`docker`,
  `docker-compose`) und openSUSE (`docker`, `docker-compose`) stammen aus den Paketlisten der
  Distributionen, nicht aus einem Lauf
- Caddy mit einem echten Namen und echtem Zertifikat (Let's Encrypt). Geprüft ist, dass die
  erzeugte Caddyfile für `auto`, `internal` und `off` mit dem echten `caddy validate` gültig ist,
  mit und ohne Dateien in `custom/`
- Newt gegen ein echtes Pangolin (die Verbindung mit ID und Secret)
- qui, Homarr (`SECRET_ENCRYPTION_KEY`) und das echte FlareSolverr (probiert ist ein Nachbau an seiner
  Adresse), der Beszel-Agent mit einem echten Schlüssel und Hub, der nächtliche Lauf von Watchtower und
  Autoheal bei einem kranken Container
- Backrest mit einem Ziel im Netz (SFTP, S3, rclone), mit einem NAS als `BACKUP_ROOT` und über Wochen
  (Aufräumen nach dem Plan)
- die Merkdatei `/etc/arr/home` auf einem echten System (nicht schreibbar, anderer Benutzer)
- die Oberfläche bei vielen Containern und in anderen Terminals (Mac-Terminal, Windows Terminal über
  SSH, PuTTY), und die Farben dort

Nicht gebaut, bewusst: Indexer in Prowlarr, Benutzer für andere Leute, Keycloak.
