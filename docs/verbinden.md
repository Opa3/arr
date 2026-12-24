# Die Dienste miteinander und mit AudioARR und Filmarr verbinden

`arr connect` richtet ein, was beim ersten Öffnen nach einem Konto fragt (Jellyfin, Audiobookshelf,
Seerr), und verbindet dann zweierlei, und zwar ohne dass du einen Schlüssel abtippst oder in einer
Weboberfläche suchst:

1. **Die Dienste untereinander**: Download-Clients und Prowlarr in Radarr und Sonarr, Radarr und
   Sonarr in Prowlarr, Bazarr, Seerr, Unpackerr und Recyclarr, FlareSolverr als Indexer-Proxy in
   Prowlarr.
2. **Die Dienste in AudioARR und Filmarr**, wenn diese installiert sind (oder woanders laufen,
   siehe unten).

`arr install` ruft es am Ende selbst auf, sobald es etwas zu verbinden gibt. Später laufen lassen
kannst du es jederzeit, zum Beispiel wenn du einen Dienst neu eingerichtet oder hinzugefügt hast;
was schon eingetragen ist, bleibt, wie es ist.

## Aufruf: alles, ein Dienst, oder X nur in Y

```bash
arr connect                          # alles, was es gibt
arr connect radarr                   # jede Verbindung, an der Radarr beteiligt ist
arr connect qbittorrent radarr       # nur die Verbindung zwischen diesen beiden
arr connect qbittorrent --in radarr  # qBittorrent nur in Radarr eintragen, nirgends sonst
arr connect --in prowlarr            # alles, was in Prowlarr eingetragen wird
arr connect --list                   # nur zeigen: jede Verbindung mit Stand und die Adressen
arr connect --dry-run                # nur zeigen, was es täte (Trockenlauf)
arr connect --only filmarr           # von den Apps nur Filmarr
```

Die Regel für die Namen: **kein Name** heißt alles; **ein Name** heißt jede Verbindung, an der der
Dienst beteiligt ist; **mehrere Namen** heißen nur die Verbindungen zwischen ihnen. `--in Y` heißt
„nur in Y eintragen“, und zusammen mit Namen: nur diese Dienste, nur in Y. Die Namen sind die der
Dienste (`arr services`), also `radarr`, `radarr4k`, `qbittorrent`, `sabnzbd`, `prowlarr`,
`bazarr`, `seerr`, `flaresolverr`, `unpackerr`, `recyclarr`, `audioarr`, `filmarr` …; einen, den es nicht gibt, lehnt `arr`
ab. Gibt es zu einer Auswahl keine Verbindung, sagt es das.

## Was verbunden wird

| Verbindung | Was `arr` einträgt |
|---|---|
| Anmeldung in Radarr, Sonarr (auch 4K), Prowlarr, Bazarr, SABnzbd | Benutzer „arr“ mit einem zufälligen Passwort (`arr credentials`) – nur bei einer Installation von `arr` und nur, wo es noch keine Anmeldung gibt |
| Konto in Jellyfin, Audiobookshelf | Admin „admin“ mit einem zufälligen Passwort (`arr credentials`), Sprache Deutsch, und ein API-Schlüssel „arr“ – nur bei einer Installation von `arr` und nur, wenn der Dienst noch nicht eingerichtet ist |
| Bibliotheken in Jellyfin, Audiobookshelf | `/data/movies`, `/data/tv`, `/data/movies-4k`, `/data/tv-4k`, `/data/books`, `/data/ebooks`, je nachdem, was installiert ist. In einem Dienst mit deinem Konto nur, wenn er noch gar keine hat |
| Jellyfin in Seerr | Anmeldung mit dem Admin von Jellyfin, alle Bibliotheken eingeschaltet, Adresse von Jellyfin für den Browser – nur, wenn `arr` das Konto in Jellyfin angelegt hat |
| Stammordner in Radarr, Sonarr (auch 4K) | `/data/movies`, `/data/tv`, `/data/movies-4k`, `/data/tv-4k` – nur, wenn der Dienst noch keinen Stammordner hat (mit `--force` auch neben einem anderen) |
| qBittorrent, SABnzbd in Radarr, Sonarr | Download-Client mit Adresse und Zugang, Kategorie `radarr`, `tv-sonarr`, `radarr4k`, `sonarr4k`. Fehlt die Kategorie in SABnzbd, legt `arr` sie dort an |
| Radarr, Sonarr in Prowlarr | als Anwendung mit Adresse und Schlüssel, Indexer werden vollständig weitergegeben |
| FlareSolverr in Prowlarr | als Indexer-Proxy mit dem Tag `flaresolverr`; nur Indexer mit diesem Tag gehen darüber |
| Radarr, Sonarr in Bazarr | Anbindung eingeschaltet, mit Adresse und Schlüssel |
| Radarr, Sonarr in Seerr | Server mit Qualitätsprofil und Stammordner; das zweite Radarr oder Sonarr als 4K-Server |
| Radarr, Sonarr (auch 4K) in Unpackerr | Adresse und Schlüssel in `unpackerr.conf`, dazu der Ordner der Torrents – nur bei einer Installation von `arr` |
| Radarr, Sonarr (auch 4K) in Recyclarr | Adresse und Schlüssel in `secrets.yml`, beim ersten Mal auch ein Profil in `configs/` – nur bei einer Installation von `arr` |
| Dienste in AudioARR, Filmarr | siehe unten |

Wie jede Verbindung entsteht: `arr` sieht zuerst nach, ob sie schon da ist, und lässt sie dann in
Ruhe. Radarr, Sonarr und Prowlarr fragt es nach ihrem eigenen Formular für den jeweiligen Typ und
füllt es aus; die Dienste prüfen die Verbindung dabei selbst, und ihre Fehlermeldung steht in der
Ausgabe, wenn etwas nicht geht. Zwei Zustände sind keine Fehler: **offen** („!“), wenn ein Dienst
noch nicht erreichbar ist oder noch keinen Schlüssel hat (er lief noch nie, er startet
gerade); dann reicht ein weiterer Lauf von `arr connect`, wenn er soweit ist.

Unpackerr und Recyclarr haben für ihre Einstellungen keine Schnittstelle, nur Dateien. `arr` ergänzt dort,
was fehlt, lässt den Rest, wie er ist, und startet den Dienst neu. Steht Radarr oder Sonarr schon mit
einer anderen Adresse oder einem anderen Schlüssel darin, sagt es das; `--force` erneuert den Eintrag.

Radarr 4K und Sonarr 4K kommen in den Stammordner, die Download-Clients (eigene Kategorie), Prowlarr,
Seerr (als 4K-Server), Unpackerr und Recyclarr. Filmarr, Bazarr und AudioARR kennen nur je ein Radarr und ein Sonarr.

## Was von Hand bleibt, und welche Adresse du dafür brauchst

Manches kann `arr` nicht für dich tun, weil es dazu dein Konto bräuchte: qBittorrent in qui
eintragen, die Dienste in Homarr, und Jellyfin in Seerr, wenn du Jellyfin selbst eingerichtet hast. Wo
du etwas von Hand eintragen willst, brauchst du die Adresse, unter der **der eine Dienst den
anderen** erreicht. Nicht `localhost`, nicht die Adresse des Servers im Heimnetz: Docker-Container
sprechen sich mit dem Namen des Containers und dem Port im Container an, und mit dem VPN (gluetun)
ändert sich das:

| Wer ruft | Wen | Adresse |
|---|---|---|
| ein Dienst außerhalb des VPN | einen außerhalb | `radarr:7878` (Name und Port im Container) |
| ein Dienst außerhalb | einen im VPN | `gluetun:8081` (gluetun veröffentlicht die Ports des Tunnels) |
| ein Dienst im VPN | einen im VPN | `localhost:8191` (beide teilen sich das Netz von gluetun) |
| ein Dienst im VPN | einen außerhalb | der Server im Docker-Netz, `172.29.60.1:7878` (die erste Adresse von `ARR_SUBNET`, dazu der Port, den der Server veröffentlicht), mit gluetun ab 3.41 auch der Name, `radarr:7878` |

In der letzten Zeile trägt `arr` die Adresse des Servers ein, die geht mit jedem gluetun. Sperrt sie
eine Firewall auf dem Server (zum Beispiel `ufw`), steht im Ergebnis, welche `arr` genommen hat; dann
nimm den Namen: `arr connect radarr prowlarr --url radarr=http://radarr:7878`. FlareSolverr hat
keinen Port auf dem Server und bekommt deshalb immer seinen Namen.

```bash
arr connect --list
```

zeigt jede Verbindung mit ihrem Stand (✓ eingetragen, · offen, ! geht noch nicht, ✎ von Hand), bei
den offenen und den von Hand zu machenden auch, was zu tun ist, und darunter für jeden Dienst mit
Weboberfläche die Adresse:

```
Dienst        Von anderen Containern   Vom Server aus
Radarr        radarr:7878              http://192.168.1.10:7878
Sonarr        sonarr:8989              http://192.168.1.10:8989
qBittorrent   gluetun:8081  (im VPN)   http://192.168.1.10:8081
```

Dasselbe steht in der Oberfläche (`arr` ohne Befehl) unter der Taste **c**: oben die Verbindungen,
darunter die Adressen, bei Newt auch die Ziele für Pangolin. Mit Enter verbindet die Ansicht alles,
was noch offen ist, mit `r` liest sie neu. Sie fragt die Dienste dafür im Hintergrund; das kann ein
paar Sekunden dauern, wenn einer nicht antwortet.

Ein Dienst, der in den VPN-Tunnel wandert (oder wieder heraus), ändert seine Adresse
(`radarr:7878` wird zu `gluetun:7878`, in der Sicht eines Dienstes im Tunnel zu `localhost:7878`). Was schon in einem anderen Dienst eingetragen ist, ändert
`arr` nicht: `arr connect` sagt dann „schon eingetragen (dort steht radarr:7878, jetzt wäre es
gluetun:7878)“ und legt nichts doppelt an. Die Adresse änderst du dann im Dienst selbst (in
Prowlarr unter Einstellungen → Apps, in Radarr unter Einstellungen → Download-Clients). Liegen zwei
Dienste mit gleichem Port im Tunnel (Radarr und Radarr 4K), hört der zweite auf einem anderen
(`gluetun:7879`); die Tabelle zeigt es.

## Wo die Schlüssel stehen

| Dienst | Datei im Konfigurationsordner | Was gelesen wird |
|---|---|---|
| Radarr, Sonarr, Prowlarr | `config.xml` | `<ApiKey>`, `<Port>`, `<UrlBase>` |
| SABnzbd | `sabnzbd.ini` | `[misc]` `api_key`, `port`, `url_base` |
| Bazarr | `config/config.yaml` (älter: `config/config.ini`) | `auth: apikey`, `general: port`, `base_url` |
| Seerr | `settings.json` | `main.apiKey`; er gilt erst, wenn Seerr eingerichtet ist (`public.initialized`) |
| Jellyfin | `data/data/jellyfin.db`, beim Image von Jellyfin selbst `data/jellyfin.db` (SQLite, nur lesend) | ein API-Schlüssel mit dem Namen „arr“ oder „Filmarr“, sonst der neueste |
| qBittorrent | – | hat keinen lesbaren Schlüssel: Benutzer und Passwort, siehe unten |
| Audiobookshelf | – | der Schlüssel, den `arr` dort angelegt hat (`.arr-secrets.json`). Bei deinem eigenen Konto fragt `arr connect --abs-token` danach (oder `ARR_ABS_TOKEN`) |

Die Dateien werden nur gelesen, nie geändert. Fehlt eine Datei oder steht kein Schlüssel darin (ein
Dienst, der noch nie gestartet war, Seerr vor der Einrichtung), steht im Ergebnis, warum, und
dieser Dienst wird übersprungen; der Rest läuft weiter. Einen neuen Schlüssel legt `arr` nur in
Diensten an, deren Konto es selbst angelegt hat.

Der Konfigurationsordner ist bei einer Installation von `arr` `/opt/arr/config/<dienst>`. Bei
einem fremden System sagst du ihn mit `--config-root`, und weicht ein einzelner Dienst ab,
mit `--dir radarr=/pfad/zu/radarr`.

## Was eingetragen wird

**Filmarr** (Einstellungen → Verbindungen): Seerr, Radarr, Sonarr, Jellyfin, Bazarr, Prowlarr,
SABnzbd, und qBittorrent, wenn Benutzer und Passwort bekannt sind. Jede Verbindung wird gleich
getestet; das Ergebnis steht in der Ausgabe.

**AudioARR** (Einstellungen → Verbindungen): Prowlarr, SABnzbd, qBittorrent und Audiobookshelf mit
Bibliothek (die, die `/data/books` zeigt; sind es mehrere und keine passt eindeutig, sagt `arr`
das und lässt die Wahl dir). Dazu den Ordner für E-Books (`/data/ebooks`), wenn
Audiobookshelf eine Bibliothek dafür hat und in AudioARR noch keiner steht; eingeschaltet werden
E-Books damit nicht.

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
arr connect --audioarr-key --filmarr-key     # fragt nach beiden, ohne sie anzuzeigen
```

Der Key wird nicht in `arr` gespeichert, wenn du ihn so übergibst. Hinter die Option gehört er
nicht, das lehnt `arr` ab: dort sähe ihn jeder auf dem Server in der Prozessliste. Ein Skript setzt
`ARR_AUDIOARR_KEY` und `ARR_FILMARR_KEY` in der Umgebung oder schickt die Werte über die
Standardeingabe, einen pro Zeile. Dasselbe gilt für `--qbittorrent-password` und `--abs-token`.

## qBittorrent und SABnzbd

**qBittorrent** zeigt bei einem frischen Start ein vorläufiges Passwort im Log. Bei einer
Installation von `arr` nimmt `arr connect` es, legt den Zugang „arr“ mit zufälligem Passwort an,
setzt den Download-Ordner auf `/data/downloads/torrents` und speichert den Zugang. Ist qBittorrent
schon eingerichtet (kein vorläufiges Passwort mehr im Log), gibst du ihn selbst: mit
`arr connect --qbittorrent-user NAME --qbittorrent-password` fragt es nach dem Passwort (oder
`ARR_QBITTORRENT_USER` und `ARR_QBITTORRENT_PASSWORD` in der Umgebung).

Die Anmeldungen von Radarr, Sonarr, Prowlarr, Bazarr und SABnzbd richtet `arr connect` ebenfalls ein,
wo noch jeder im Netz hineinkommt, siehe
[Die Anmeldungen der Verwaltungswerkzeuge](anleitung.md#die-anmeldungen-der-verwaltungswerkzeuge). In
einem vorhandenen System, das `arr` nicht eingerichtet hat (`--config-root`), lässt es sie in Ruhe.

**SABnzbd** antwortet auf Namen, die es nicht kennt, mit „Hostname verification failed“. Die Apps
sprechen es als `sabnzbd` an, also trägt `arr connect` bei einer Installation von `arr` diesen Namen
in die `host_whitelist` ein. Klappt das nicht, steht im Ergebnis, wo du es
von Hand einträgst.

Von sich aus lädt SABnzbd in seinen eigenen Konfigurationsordner, den die anderen Dienste nicht
sehen. Bei einer Installation von `arr` stellt `arr connect` deshalb die Ordner auf
`/data/downloads/usenet/incomplete` und `/data/downloads/usenet/complete`. Ordner, die du selbst
gewählt hast, bleiben. Mit Downloads in der Warteschlange nimmt SABnzbd den ersten Ordner nicht an;
dann, wenn sie leer ist, noch einmal `arr connect sabnzbd`.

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
  überspringt `arr` ihn. Nur `--force` überschreibt, und nur Einträge in AudioARR und Filmarr; was
  in Radarr, Sonarr, Prowlarr, Bazarr und Seerr eingetragen ist, ändert `arr` nie. Dort trägt
  `--force` nur etwas dazu ein: den Stammordner von `arr` neben deinem, die Anmeldung von `arr`,
  wenn du sie ausgeschaltet hattest, und in Jellyfin und Audiobookshelf die Bibliotheken von `arr`,
  die dort fehlen. Willst du das nicht überall, nenne den Dienst:
  `arr connect --force filmarr`.
- `--rotate-keys` erzeugt einen neuen API-Key für eine App, deren Admin `arr` angelegt hat (der alte
  gilt dann nicht mehr).
- Ein Konto legt `arr` nur in einem Dienst an, der noch keins hat, und das Passwort steht in
  `.arr-secrets.json`, bevor der Dienst es bekommt: bricht der Lauf ab, macht der nächste dort weiter.
- `--dry-run` liest und plant, legt aber keinen Zugang an und ändert nichts.
- Die Apps verraten gespeicherte Geheimnisse nie zurück; ob eine Verbindung „schon eingetragen“ ist,
  erkennt `arr` am Haken „gesetzt“ in deren Einstellungen, nicht am Wert.
- Beim Kontakt mit den Apps benutzt `arr` nur deren dokumentierte HTTP-Schnittstelle, wie sie auch
  die Weboberfläche nutzt.

## Was nicht dazugehört

`arr connect` trägt nichts in Dienste ein, deren Anmeldung nur ein Mensch machen kann, und es
legt keine Indexer in Prowlarr an: welche du nutzt, und mit welchem Konto, ist deine Sache. Die
Reihenfolge für das, was bleibt, steht in der
[Anleitung](anleitung.md#7-nach-der-installation-was-von-hand-bleibt).

## Womit es geprüft ist

Alles auf dieser Seite, auch Konten und Bibliotheken, ist im Dezember 2026 mit den echten Diensten
gelaufen, mit und ohne VPN: Radarr 7.0, Sonarr 4.0, Prowlarr 3.2, Bazarr 1.6, Jellyfin 12.4, Seerr 3.5, SABnzbd 5.2,
qBittorrent 5.3, Audiobookshelf 3.0, AudioARR 0.16.0 und Filmarr 0.7.0. Nicht probiert sind andere
Versionen, das echte FlareSolverr (nur ein Nachbau an seiner Adresse) und ein Download vom Suchen bis in
die Bibliothek. Fehlt ein Feld in einer anderen Version, steht es als „Felder, die es nicht gibt“ in
der Ausgabe, und was sich nicht eintragen lässt, zeigt `arr connect --list` als offen. Meld dich, wenn
ein Typ in deiner Version abweicht.
