# Entwicklung

Für alle, die an `arr` selbst arbeiten. Wer es nur benutzen will, braucht [die Anleitung](anleitung.md).

## Aufbau

```
bin/arr                  Einstieg (stellt src/ in den Suchpfad, ruft arrcli.cli.main)
install.sh               richtet den Befehl `arr` ein und ruft `arr install`
src/arrcli/
  catalog.py             Dienste (Image, Port, Ordner …) und Pakete: die einzige Liste
  compose.py             erzeugt compose.yaml aus der Auswahl (schreibt, flickt nie)
  config.py              Ordner der Installation, arr.json, .env, .arr-secrets.json
  envfile.py             .env lesen und schreiben (Anführungszeichen, Rechte 0600)
  prepare.py             Ordner, Besitzer, Zeitzone, Standardwerte für .env
  install.py, commands.py, cli.py   die Befehle
  docker.py              alles, was `docker` aufruft (eine Klasse, in Tests ersetzbar)
  http.py                kleiner JSON-Client auf urllib; maskiert Schlüssel in Fehlern
  connect/keys.py        API-Keys und Ports aus den Dateien der Dienste lesen
  connect/apps.py        AudioARR und Filmarr: Ersteinrichtung, API-Key
  connect/wire.py        in die Apps eintragen, die Apps verknüpfen
  connect/managed.py     qBittorrent-Zugang und SABnzbd-Hostliste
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

## Prüfen

```bash
pip install -e '.[dev]'          # pytest, ruff, shellcheck-py
ruff check src tests && ruff format --check src tests
shellcheck -x install.sh
pytest
```

oder alles wie in CI, ohne etwas zu installieren:

```bash
docker build --target check .
docker build --target check --build-arg PYTHON_IMAGE=python:3.9-slim .    # ältestes Python
```

Die Tests rufen `docker compose config` für jede sinnvolle Paket-Kombination auf (ohne Docker-Dienst;
sie werden übersprungen, wenn `docker compose` fehlt) und sprechen mit Nachbauten von AudioARR und
Filmarr (`tests/fakes.py`), die der Dokumentation der Apps folgen: Ersteinrichtung mit `setup code`,
API-Key mit CSRF, Einstellungen, Verbindungen.

CI (`.github/workflows/ci.yml`) baut dasselbe `Dockerfile` für Python 3.9 und 3.13. Auf GitHub-
Runnern ab Werk; mit der Repository-Variable `CI_RUNS_ON` auf einem eigenen Runner.

## Wenn AudioARR oder Filmarr ein neues Release bekommt

Die Versionen stehen in `src/arrcli/versions.py` (Vorgabe für neue Installationen) und in
`.env` jeder Installation (`arr update --audioarr X.Y.Z --filmarr X.Y.Z`). Nach einem Release der
Apps `versions.py` anheben, im `CHANGELOG.md` vermerken. Die Schnittstellen, die `arr` benutzt
(`/api/v1/auth/*`, `/api/v1/settings/*`, `/api/v1/connections`), sind in den Anleitungen der Apps
beschrieben; ändern sie sich, passt `connect/apps.py` und `connect/wire.py` an und `tests/fakes.py`
mit.

## Einen Dienst dazunehmen

1. `Service(...)` in `catalog.py` eintragen (Image, Port, ob er `/data` braucht, ob er PUID/PGID
   kennt, ob er hinter das VPN darf) und einem Paket zuordnen.
2. Braucht er Ordner im Medienordner: `MEDIA_DIRS` in `prepare.py`.
3. Steht sein API-Key in einer Datei: einen Leser in `connect/keys.py` und in `READERS`; wohin er
   in den Apps gehört, steht in `connect/wire.py` (`FILMARR_KINDS`, `AUDIOARR_KEYED`).
4. `pytest` laufen lassen: `test_compose.py` prüft alle Kombinationen mit `docker compose config`.

## Was bisher nicht gegen echte Dienste lief

Gebaut und getestet ist gegen Nachbauten und `docker compose config`. Noch nicht an einem echten
Server probiert (Probebetrieb):

- das Starten der echten Container und die Anmeldung bei `ghcr.io`
- die Ersteinrichtung von AudioARR und Filmarr über `arr connect` an den echten Apps
- Jellyfins Datenbank als Quelle für den API-Schlüssel (Tabelle `ApiKeys` aus der Dokumentation und
  den Quellen, nicht an mehreren Versionen geprüft)
- der qBittorrent-Zugang aus dem vorläufigen Passwort und die `host_whitelist` von SABnzbd
- gluetun mit einem echten Anbieter, auch der HTTP-Proxy für AudioARR
- SearXNG mit eingebetteter Konfiguration (`configs:` braucht Docker Compose ab 2.23.1)

Nicht gebaut, bewusst: die Verknüpfung der Dienste untereinander (Radarr und Sonarr mit Prowlarr und
qBittorrent, Stammordner), der Einrichtungsassistent von Jellyfin, Audiobookshelfs Root-Konto und
Bibliothek, Keycloak.
