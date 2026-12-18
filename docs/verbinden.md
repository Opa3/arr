# Die Dienste mit AudioARR und Filmarr verbinden

Dieser Teil gilt nur, wenn die Pakete `audioarr` und `filmarr` installiert sind (oder wenn die beiden
Apps schon anderswo laufen, siehe unten). Ohne sie gibt es nichts zu verbinden: `arr connect` sagt
das und tut nichts.

`arr connect` liest die API-Keys der Dienste dort, wo sie sie selbst hinschreiben, und trägt sie in
AudioARR und Filmarr ein. Du tippst keinen Schlüssel ab und musst keinen in einer Weboberfläche
suchen. `arr install` ruft es am Ende selbst auf; später laufen lassen kannst du es jederzeit, zum
Beispiel wenn du einen Dienst neu eingerichtet hast.

```bash
arr connect                    # eine Installation von arr: alles, was da ist
arr connect --dry-run          # nur zeigen, was es täte
arr connect --only filmarr     # nur eine der beiden Apps
```

## Wo die Schlüssel stehen

| Dienst | Datei im Konfigurationsordner | Was gelesen wird |
|---|---|---|
| Radarr, Sonarr, Prowlarr | `config.xml` | `<ApiKey>`, `<Port>`, `<UrlBase>` |
| SABnzbd | `sabnzbd.ini` | `[misc]` `api_key`, `port`, `url_base` |
| Bazarr | `config/config.yaml` (älter: `config/config.ini`) | `auth: apikey`, `general: port`, `base_url` |
| Seerr | `settings.json` | `main.apiKey` (erst nach der Einrichtung von Seerr da) |
| Jellyfin | `data/jellyfin.db` (SQLite, nur lesend) | ein API-Schlüssel mit dem Namen „arr“ oder „Filmarr“, sonst der neueste |
| qBittorrent | – | hat keinen lesbaren Schlüssel: Benutzer und Passwort, siehe unten |
| Audiobookshelf | – | den API-Schlüssel gibst du mit `--abs-token` oder `ARR_ABS_TOKEN` |

Die Dateien werden nur gelesen, nie geändert. Fehlt eine Datei oder steht kein Schlüssel darin (ein
Dienst, der noch nie gestartet war, Seerr vor der Einrichtung), steht im Ergebnis, warum, und
dieser Dienst wird übersprungen; der Rest läuft weiter. Erfunden wird nie ein Schlüssel.

Der Konfigurationsordner ist bei einer Installation von `arr` `/opt/arr/config/<dienst>`. Bei
einem fremden System sagst du ihn mit `--config-root`, und weicht ein einzelner Dienst ab,
mit `--dir radarr=/pfad/zu/radarr`.

## Was eingetragen wird

**Filmarr** (Einstellungen → Verbindungen): Seerr, Radarr, Sonarr, Jellyfin, Bazarr, Prowlarr,
SABnzbd, und qBittorrent, wenn Benutzer und Passwort bekannt sind. Jede Verbindung wird gleich
getestet; das Ergebnis steht in der Ausgabe.

**AudioARR** (Einstellungen → Verbindungen): Prowlarr, SABnzbd, qBittorrent und Audiobookshelf mit
Bibliothek (die, die `/data/books` zeigt; sind es mehrere und keine passt eindeutig, sagt `arr`
das und lässt die Wahl dir).

**Die beiden Apps untereinander**: AudioARR bekommt Adresse und Schlüssel von Filmarr und
umgekehrt, wenn beide laufen. Die geteilte Gesamtübersicht und andere Funktionen, die in den Apps
ab Werk ausgeschaltet sind, lässt `arr` aus; das schaltest du selbst in den Einstellungen ein.

**Adressen**: bei einer Installation von `arr` ist es der Containername mit dem Port im Container
(`http://radarr:7878`, `http://sonarr:8989` …), hinter dem VPN `http://gluetun:<Port>`, etwa
`http://gluetun:8081` für qBittorrent und `http://gluetun:9696` für Prowlarr. Welche Dienste im VPN
laufen, steht in `arr vpn config`; wechselt einer, ändert sich seine Adresse, dann `arr connect
--force`. Hat ein Dienst eine URL-Basis (`/radarr`), wird sie angehängt. Mit
`--url radarr=https://radarr.example.org` gibst du eine andere Adresse vor.

## Der erste Start der Apps

Ist AudioARR oder Filmarr zum ersten Mal gestartet, wartet es auf die Einrichtung: im Log steht ein
`setup code`. `arr connect` nimmt ihn, legt den Admin-Zugang **„admin“** mit einem zufälligen
Passwort an, erzeugt einen API-Key und speichert beides in `/opt/arr/.arr-secrets.json` (nur für
den Besitzer lesbar). Das Passwort zeigt `arr credentials`, den Key `arr credentials --show-keys`.
Ändere das Passwort danach in der App; mit Keycloak (OIDC) meldest du dich ohnehin dort an.

Hast du den Admin schon selbst angelegt, kennt `arr` keinen Schlüssel und sagt das. Dann in der App
unter Einstellungen → Anmeldung → „API-Key erzeugen“ einen holen und übergeben:

```bash
arr connect --audioarr-key <Key> --filmarr-key <Key>     # oder ARR_AUDIOARR_KEY, ARR_FILMARR_KEY
```

Der Key wird nicht in `arr` gespeichert, wenn du ihn so übergibst. Die Befehlszeile ist in der
Prozessliste sichtbar; auf einem Server mit mehreren Benutzern lieber die Umgebungsvariablen nehmen.

## qBittorrent und SABnzbd

**qBittorrent** zeigt bei einem frischen Start ein vorläufiges Passwort im Log. Bei einer
Installation von `arr` nimmt `arr connect` es, legt den Zugang „arr“ mit zufälligem Passwort an,
setzt den Download-Ordner auf `/data/downloads/torrents` und speichert den Zugang. Ist qBittorrent
schon eingerichtet (kein vorläufiges Passwort mehr im Log), gibst du ihn selbst:
`--qbittorrent-user` und `--qbittorrent-password` (oder `ARR_QBITTORRENT_USER` und
`ARR_QBITTORRENT_PASSWORD`).

**SABnzbd** antwortet auf Namen, die es nicht kennt, mit „Hostname verification failed“. Die Apps
sprechen es als `sabnzbd` an, also trägt `arr connect` bei einer Installation von `arr` diesen Namen
in die `host_whitelist` ein. Klappt das nicht, steht im Ergebnis, wo du es
von Hand einträgst.

## Ein vorhandenes System verbinden (zum Beispiel YAMS)

```bash
arr connect --config-root /opt/yams/config --host-ip 192.168.1.20
```

`arr` schaut in den Ordner, nimmt jeden Dienst, den es dort findet (Unterordner `radarr`, `sonarr`,
`prowlarr` …), und trägt ihn mit `http://<host-ip>:<Port>` ein. Voraussetzung: AudioARR und Filmarr
sind erreichbar (`--audioarr-url`, `--filmarr-url`, Vorgabe `http://127.0.0.1:8585` und `:8586`) und
die Ports der Dienste sind auf dem Server veröffentlicht. `arr` legt dann nur
`/opt/arr/.arr-secrets.json` an (anderen Ort mit `--home`).

Ist qBittorrent in einem VPN-Container, gib die Adresse vor, unter der die Apps ihn erreichen:
`--url qbittorrent=http://gluetun:8081`, oder wo sonst.

## Sicherheit und Wiederholbarkeit

- Schlüssel und Passwörter erscheinen **nie** in der Ausgabe, in Fehlermeldungen oder in Logs von
  `arr`. Was `arr` selbst erzeugt, liegt in `.arr-secrets.json` (`0600`).
- Schon Eingetragenes bleibt: war eine Verbindung oder ein Abschnitt in den Apps schon gesetzt,
  überspringt `arr` ihn. Nur `--force` überschreibt, `--rotate-keys` erzeugt einen neuen API-Key
  für eine App, deren Admin `arr` angelegt hat (der alte gilt dann nicht mehr).
- `--dry-run` liest und plant, legt aber keinen Zugang an und ändert nichts.
- Die Apps verraten gespeicherte Geheimnisse nie zurück; ob eine Verbindung „schon eingetragen“ ist,
  erkennt `arr` am Haken „gesetzt“ in deren Einstellungen, nicht am Wert.
- Beim Kontakt mit den Apps benutzt `arr` nur deren dokumentierte HTTP-Schnittstelle, wie sie auch
  die Weboberfläche nutzt.

## Was nicht dazugehört

Radarr 4K und Sonarr 4K (die Pakete `movies4k` und `series4k`) trägt `arr connect` nirgends ein:
Filmarr kennt je ein Radarr und ein Sonarr, und das ist das normale.

`arr connect` verbindet **die Apps mit den Diensten**. Die Dienste untereinander (Radarr und Sonarr
mit Prowlarr und qBittorrent, Seerr mit Jellyfin, Stammordner, Indexer) bleiben deine Sache; die
Reihenfolge steht in der [Anleitung](anleitung.md#7-nach-der-installation-was-von-hand-bleibt).
