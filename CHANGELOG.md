# Änderungen

Das Format folgt [Keep a Changelog](https://keepachangelog.com/de/1.1.0/).

## [Unveröffentlicht]

## [0.8.0] - 2026-12-31

AudioARR und Filmarr folgen ab jetzt ihrem neuesten Release.

### Geändert

- AudioARR und Filmarr: `arr` nimmt jetzt immer ihr neuestes Release. Eine neue Installation fragt
  GitHub danach, und `sudo arr update` bringt beide dorthin, mit Sicherung der Einstellungen und zurück
  zur alten Version, wenn die neue nicht läuft. Für ein Release der Apps braucht es kein neues `arr`
  mehr. Wer eine Version nennt (`arr update --audioarr X.Y.Z`), bleibt auf ihr, bis
  `arr update audioarr` sie wieder löst. Wer schon vorher eine Version von Hand gesetzt hat und dort
  bleiben will, nennt sie nach `arr self-update` noch einmal; sonst bringt `arr update` die neueste.

## [0.7.1] - 2026-12-31

Neue Installationen starten mit AudioARR 0.19.0 und Filmarr 0.10.0.

### Geändert

- Die festen Versionen, mit denen eine neue Installation startet. Wer `arr` schon nutzt, holt die
  neuen Versionen mit `sudo arr update audioarr` und `sudo arr update filmarr`.

## [0.7.0] - 2026-12-31

Grafikkarte für Jellyfin und Tdarr. Neue Installationen starten mit AudioARR 0.18.1 und Filmarr 0.9.0.

### Neu

- **Grafikkarte**: `sudo arr gpu on` gibt Jellyfin und Tdarr die Grafikkarte, auch die im Prozessor
  (Intel, AMD, NVIDIA), und stellt Jellyfin darauf um, wenn `arr` dort das Konto angelegt hat.
  `arr install` fragt danach (`--gpu`), in der Oberfläche ist es die Taste `t`. Auf einem Server ohne
  die Karte (Umzug, zweiter Server) starten die Dienste ohne sie. Alles dazu:
  [Grafikkarte und Tdarr](docs/grafikkarte.md).
- **Tdarr** als Paket (`arr add tdarr`): rechnet Filme und Serien im Hintergrund in ein kleineres
  Format um, mit Anmeldung ab dem ersten Start. `arr connect` trägt es in Filmarr ein (ab Filmarr
  0.9.0), das damit große Filme und Serien verkleinern kann.

## [0.6.0] - 2026-12-24

Zwei Server, einer springt ein. Neue Installationen starten mit AudioARR 0.18.0 und Filmarr 0.8.1.

### Neu

- **Zwei Server, einer springt ein**: mit `arr pair` haben zwei Server dieselben Dienste und
  Einstellungen, die Medien liegen auf einem NAS. Die Dienste laufen immer nur auf einem. Fällt er aus,
  übernimmt der andere von selbst, nach etwa vier Minuten. Alles dazu: [Zwei Server](docs/zwei-server.md).
  - `sudo arr pair setup` auf dem Server, der alles hat, `sudo arr pair join` auf dem zweiten. Danach
    kommen Änderungen und Images von selbst mit.
  - `sudo arr pair switch` wechselt auf Wunsch, zum Beispiel vor einem Update des Servers. Dabei geht
    nichts verloren; bei einem Ausfall höchstens, was in den letzten fünf Minuten geschah.
  - Die Einstellungen kommen alle fünf Minuten verschlüsselt aufs NAS, nur was sich geändert hat, ohne
    die Dienste anzuhalten.
  - Damit die Dienste nicht auf beiden laufen, hält ein Server seine an, sobald er das NAS nicht mehr
    erreicht, und Docker startet dort nichts mehr von selbst, auch nicht nach einem Stromausfall.
  - Mit Pangolin merkt von außen niemand etwas: jede Ressource bekommt ein zweites Ziel.
  - Auf Wunsch eine Nachricht aufs Handy (ntfy) oder an Discord: `sudo arr config set ARR_NOTIFY_URL`.
  - In der Oberfläche: Taste `z`.

### Geändert

- Datenbanken der Dienste werden beim Sichern strenger geprüft.

### Behoben

- Ein Dienst, der einmal nicht starten konnte, weil sein Port belegt war, lief beim nächsten Start ohne
  Netz, und Docker meldete trotzdem Erfolg. `arr` legt so einen Container jetzt neu an.

## [0.5.0] - 2026-12-24

Neue Installationen starten mit AudioARR 0.17.0 und Filmarr 0.8.0.

### Neu

- **AudioARR und Filmarr per Knopf aktualisieren** (freiwillig, aus): `sudo arr updater on`, danach
  gibt es in den Apps unter System → Updates „Jetzt aktualisieren“ (ab AudioARR 0.17.0 und Filmarr
  0.8.0). Die Apps bekommen dafür keinen Docker-Zugang: sie legen einen Auftrag in einen Ordner, `arr`
  prüft ihn und führt ihn aus.
- **`arr update audioarr`** (oder `filmarr`) aktualisiert nur diese App, auf Wunsch auf eine bestimmte
  Version: Image laden, Einstellungen kopieren, neue Version starten. Läuft sie nicht, kommen die alte
  Version und die Einstellungen von vorher zurück.
- **Jellyfin, Audiobookshelf und Seerr richten sich selbst ein**: `arr connect` (und damit jede neue
  Installation) legt in Jellyfin und Audiobookshelf den Admin „admin“ mit einem zufälligen Passwort an
  (`arr credentials` zeigt es), dazu die Bibliotheken für Filme, Serien, 4K, Hörbücher und E-Books, und
  einen API-Schlüssel für die anderen Dienste. Seerr bekommt das Konto und die Bibliotheken von
  Jellyfin. Mit einer Domain gehen die Namen der drei im selben Lauf auf. Wer einen Dienst schon
  eingerichtet hat, behält Konto und Bibliotheken; `arr connect --dry-run` zeigt vorher, was geschähe.
- Mit AudioARR gibt es im Medienordner einen Ordner `ebooks`; `arr connect` trägt ihn in AudioARR ein.
  Eingeschaltet werden E-Books damit nicht.
- **Auf einen neuen Server umziehen**: `sudo arr backup ORDNER --move` packt alles ein, `sudo arr restore
  DATEI` stellt es auf dem neuen Server wieder her, mit Einstellungen, Zugängen, API-Keys und laufenden
  Torrents. Ist dort noch kein `arr`: `get.sh … --restore DATEI` holt Docker, `arr` und die Sicherung in
  einem Zug.
  - `--move` lässt die Dienste auf dem alten Server gestoppt und nennt die Befehle für den neuen.
  - Ein NAS, das `arr` einbindet, kommt mit (Adresse, Optionen und Zugangsdaten).
  - Andere Ordner, ein anderer Benutzer oder ein anderes NAS: `--home`, `--media-dir`, `--config-dir`,
    `--user`, `--nas`. `--dry-run` zeigt nur, was geschähe.
  - Solange die Medien auf dem neuen Server fehlen, startet nichts: die Dienste hielten sonst alles für
    gelöscht.
  - Am Ende steht, was noch auf den alten Server zeigt (DNS, eigener Proxy, Adressen in den Einstellungen
    der Dienste).
- **Sicherungen, die von selbst laufen**: das Paket `backup` (`sudo arr add backup`) bringt
  [Backrest](https://github.com/garethgeorge/backrest) mit. Es sichert jede Nacht die Einstellungen
  aller Dienste, verschlüsselt und ohne etwas zu stoppen, auf eine andere Platte oder ein NAS; weitere
  Ziele (SFTP, S3, Backblaze, über rclone auch Google Drive oder OneDrive) und eigene Pläne, zum
  Beispiel für Medien, stellt man in der Oberfläche ein.
  - Datenbanken sind in der Sicherung heil, obwohl die Dienste weiterlaufen: `arr` macht vorher eine
    Kopie mit SQLite selbst.
  - Backrest bekommt keinen Docker-Zugang und läuft nicht als root.
  - Ist die Platte mit den Sicherungen nicht eingehängt, sichert es nichts, statt den Ordner darunter zu
    füllen. `sudo arr backrest` zeigt, wie es steht.
  - `sudo arr restore ORDNER` spielt daraus alles zurück, auch auf einem neuen Server. Der Schlüssel steht
    in `arr credentials`; er gehört auch an einen anderen Ort.
- Das Paket **`unpackerr`** entpackt Filme und Serien, die als RAR-Archiv im Torrent stecken.
- Das Paket **`recyclarr`** hält die Qualitätsprofile der TRaSH-Guides in Radarr und Sonarr aktuell, von
  Anfang an mit einem deutschen Profil. Wer die Qualität in Filmarr regelt, braucht es nicht.
- `arr connect` trägt Radarr und Sonarr in Unpackerr und Recyclarr ein.
- **Eine Sicherung zurückspielen** auf demselben Server geht mit demselben Befehl, auch wenn die
  Installation kaputt ist. Der Stand von vorher bleibt daneben liegen; geht etwas schief, kommt er
  zurück.
- In der Oberfläche: Taste `b` (Sichern und Umzug).
- **Socket-Proxy vor Docker**: Dockhand, Autoheal, Watchtower und der Beszel-Agent bekommen den
  Docker-Socket nicht mehr. Sie fragen einen Socket-Proxy, der für jeden nur durchlässt, was er braucht;
  er kommt von selbst dazu. `arr docker` zeigt, wer was darf. Watchtower muss weiter Container anlegen
  dürfen und bleibt damit der Dienst, dem man vertrauen muss.
- **Dockhand bekommt gleich eine Anmeldung** (Benutzer „arr“, Passwort: `arr credentials`), bei der
  Installation und bei `arr add dockhand`. Vorher war es offen, bis man sie selbst einschaltete.
- **Prüfsumme für Sicherungen**: `arr backup` nennt sie, `arr restore DATEI --sha256 …` nimmt nur genau
  diese Datei. Die Befehle für den neuen Server enthalten sie schon.

### Geändert

- **Die Container geben alle Rechte ab, die sie nicht brauchen** (`cap_drop: ALL`,
  `no-new-privileges`). AudioARR, Filmarr, Caddy, Newt, Dockhand, qui, Beszel-Agent, Autoheal und
  Watchtower laufen gar nicht mehr als root, ihre Dateien übergibt `arr` beim nächsten Start. Bei den
  meisten von ihnen ist außerdem alles außer ihren Ordnern nur lesbar. Das gilt nach dem nächsten
  `arr update`; an den Einstellungen der Dienste ändert sich nichts.
- **Dockhand sieht an, startet und stoppt**, legt aber keine Container und Stacks mehr an. Wer das
  braucht: `arr docker full dockhand`. Wer Dockhand schon eingerichtet hat, trägt dort einmal die neue
  Umgebung ein: Settings → Environments, „Direct“, Host `socket-proxy`, Port `2375`, HTTP.
- **Der HTTP-Proxy von gluetun verlangt eine Anmeldung.** Wer ihn in AudioARR für MyAnonamouse eingetragen
  hat, trägt dort einmal die neue Adresse ein; `arr credentials` zeigt sie. Das gilt nach dem nächsten
  `arr update`.
- **`arr restore` fragt nach**, wenn deine eigenen Dienste (`compose.custom.yaml`) in der Sicherung mehr
  Rechte bekommen als ein gewöhnlicher Container oder wenn Links aus der Sicherung hinausführen. Mit `-y`
  starten solche Dienste nicht; `arr` nennt den Befehl, der sie einsetzt.
- `arr backup` warnt, wenn die Sicherung in den Medienordner oder zu den Einstellungen der Dienste kommt:
  dort dürfen die Dienste schreiben.
- `arr updater` meldet auch, wenn andere Benutzer `.env`, `compose.custom.yaml` oder einen Ordner darüber
  ändern dürfen, und nennt den Befehl dagegen.
- `arr install` nennt am Ende nur noch, was wirklich von Hand bleibt.
- `arr backup` fragt nach dem Ordner, wenn keiner angegeben ist, und sagt, was deine eigenen Dienste
  außerhalb von `arr` ablegen und deshalb nicht in der Sicherung ist.
- `arr` geht vorsichtiger mit dem um, was die Dienste in ihre Dateien schreiben und antworten: Grenzen für
  Größe und Zeit, keine Weiterleitung zu einem anderen Server, keine Steuerzeichen im Terminal.

## [0.4.0] - 2026-12-23

Neue Installationen starten mit AudioARR 0.16.0 und Filmarr 0.7.0.

### Neu

- **Anmeldungen für die Verwaltungswerkzeuge**: Radarr, Sonarr, Prowlarr, Bazarr und SABnzbd ließen
  bis dahin jeden im Netz hinein. `arr connect` (und damit jede neue Installation) richtet dort den
  Benutzer „arr“ mit einem zufälligen Passwort ein, wo es noch keine Anmeldung gibt; `arr credentials`
  zeigt die Passwörter. Eigene Anmeldungen bleiben. Vorhandene Installationen: einmal `arr connect`
  laufen lassen.
- **Einstellbar, wer der Reverse Proxy ist**: Caddy von `arr`, ein eigener Proxy unter seiner
  **IP-Adresse**, **nur Newt** (Pangolin) oder keiner. AudioARR und Filmarr glauben danach nur noch
  diesem Proxy, wer der Besucher ist und dass er über HTTPS kam (`X-Forwarded-For`,
  `X-Forwarded-Proto`); bisher glaubten sie keinem.
  - Bei der Installation fragt `arr install` danach; ohne Frage `--proxy caddy|external|newt|none` und
    `--proxy-ip 192.168.1.5` (oder `ARR_PROXY_IP`). Mit dem Paket `newt` ist Newt der Vorschlag.
  - Danach: `arr proxy setup` (fragt), `arr proxy set --ip 192.168.1.5`, `arr proxy set --mode newt`,
    in der Oberfläche die Taste `d`. `127.0.0.1` steht für einen Proxy auf diesem Server.
  - Ein eigener Proxy braucht keine Domain mehr, seine Adresse reicht.
  - `arr proxy` zeigt, wem die Apps glauben, und nennt die genaue Adresse für „Bekannte Proxys“ in
    Jellyfin. Caddy und Newt haben dafür feste Adressen (`172.29.60.254`, `172.29.61.254`).

### Geändert

- **Jellyfin, Audiobookshelf und Seerr** sind unter ihrer Domain erst erreichbar, wenn sie
  eingerichtet sind: wer sie zuerst öffnet, wird dort Admin. Caddy von `arr` hält ihre Namen bis dahin
  zu, `arr connect` öffnet sie. Für einen eigenen Proxy und Pangolin sagt `arr proxy`, was noch nicht
  eingerichtet ist. Namen, die schon offen sind, bleiben es, wenn der Dienst eingerichtet ist.
- **FlareSolverr** hat keinen Port mehr auf dem Server (bisher 8191): es ruft ohne Anmeldung jede
  Seite ab, um die man es bittet. Die anderen Container erreichen es weiter unter
  `http://flaresolverr:8191`, im VPN unter `http://gluetun:8191`. Vorhandene Installationen: mit dem
  nächsten `arr update`. Lief Prowlarr im VPN und FlareSolverr nicht, danach einmal `arr connect`:
  es sagt, welche Adresse in Prowlarr einzutragen ist.
- `arr install` wartet vor dem Verbinden, bis die Dienste antworten, statt fest 15 Sekunden.
- Legt `arr` als root etwas im Medienordner oder bei den Einstellungen der Dienste an, folgt es dort
  nur noch Links, die root gehören: der Benutzer der Dienste kann root nicht mehr woandershin
  schicken. In neuen Installationen gehört `config/` selbst root, die Ordner darin wie bisher
  `PUID:PGID`.
- Das Docker-Netz von Newt heißt `arr_newt` statt `arr_edge` und hat einen festen Adressbereich
  (`ARR_NEWT_SUBNET`). Der Wechsel passiert beim nächsten `arr update`; das alte, leere Netz bleibt
  liegen: `docker network rm arr_edge`. Läuft Newt schon, danach einmal `arr proxy set --mode newt`,
  wenn AudioARR und Filmarr ihm glauben sollen. Darf Newt an einen Dienst im VPN, danach einmal
  `arr vpn restart`.
- `arr connect` nimmt **Geheimnisse nicht mehr auf der Befehlszeile** (sie stünden in der
  Prozessliste und im Verlauf der Shell). `--abs-token`, `--audioarr-key`, `--filmarr-key` und
  `--qbittorrent-password` heißen jetzt „frag mich danach“. Skripte setzen wie bisher `ARR_ABS_TOKEN`,
  `ARR_AUDIOARR_KEY`, `ARR_FILMARR_KEY` und `ARR_QBITTORRENT_PASSWORD`.
- **Watchtower** holt für die Dienste mit Docker-Zugang (Dockhand, Beszel-Agent, Autoheal und
  Watchtower selbst) nachts keine neuen Images mehr: ein schlechtes hätte am nächsten Morgen den ganzen
  Server. `arr update` lädt sie weiter.
- Bevor qBittorrent das VPN verlässt, sagt `arr`, dass es danach mit der eigenen IP-Adresse
  weiterlädt, und fragt nach: bei `arr remove vpn`, `arr vpn remove`, `arr vpn set --services` und in
  der Oberfläche.

### Behoben

- **qBittorrent wird wieder eingerichtet**: ab Version 5.2 beantwortet es eine Anmeldung ohne Inhalt,
  und `arr connect` hielt das für eine Absage. Zugang, Download-Ordner und die Einträge in Radarr,
  Sonarr, AudioARR und Filmarr fehlten deshalb.
- **Usenet**: SABnzbd lud in seinen Konfigurationsordner, wo Radarr, Sonarr und AudioARR nicht
  hinsehen; `arr connect` stellt jetzt die Ordner unter `/data/downloads/usenet` ein. Die Kategorien
  für Radarr und Sonarr legt es in SABnzbd an, ohne sie nahmen beide SABnzbd nicht als
  Download-Client an. Vorhandene Installationen: einmal `arr connect` laufen lassen.
- Jellyfins API-Key wird gefunden: das Image, das `arr` benutzt, legt die Datenbank einen Ordner
  tiefer ab. Filmarr bekam Jellyfin deshalb nie eingetragen.
- Ein frisch gestartetes Seerr ist kein Fehler mehr in `arr connect` (`HTTP 403`), sondern „noch nicht
  eingerichtet“.
- `arr update` lädt eine geänderte Caddyfile auch in den laufenden Caddy.
- Anleitung zu FlareSolverr: den Proxy und den Tag in Prowlarr legt `arr connect` an. Und ein Dienst
  im VPN findet die anderen inzwischen auch beim Namen (gluetun ab 3.41).
- `arr remove` brach ab, wenn ein Dienst aus dem VPN dabei war oder das VPN selbst (`no such
  service`); die alten Container liefen weiter.
- `arr restart gluetun`, `arr stop gluetun`, `arr start gluetun` und `arr destroy gluetun` nehmen die
  Dienste im VPN mit. Bisher hingen sie danach an einem toten Netz und waren nicht erreichbar.
  `arr vpn restart` und `arr vpn add | remove` denken jetzt auch an eigene Dienste im VPN.
- **Eigene Dienste** in `compose.custom.yaml`:
  - Nach `arr destroy`, auf einem neuen Server oder nach `docker network prune` startete mit ihnen
    gar nichts mehr (`network arr_network declared as external, but could not be found`).
  - `arr backup` ließ sie gestoppt zurück. Es startet jetzt genau das wieder, was vorher lief.
  - `arr custom` und die Oberfläche zeigten einen laufenden Dienst ohne `container_name` als „nicht
    angelegt“.
  - Einen Dienst, auf den sich die Datei bezieht, entfernt `arr remove` nicht mehr: danach nahm
    Docker Compose die Dateien nicht mehr an.
  - Das Beispiel Homepage lief so nicht (`HOMEPAGE_ALLOWED_HOSTS` fehlte, Port 3000 gehört Dockhand).
- `arr backup` nimmt die Einstellungen der Dienste auch dann mit, wenn sie nicht unter `/opt/arr`
  liegen (`CONFIG_ROOT`); bisher fehlten sie ohne ein Wort. Es sagt, wenn andere die Sicherung lesen
  können (SMB-Freigabe), wirft eine halbe Sicherung weg und packt ältere nicht mit ein. Die Anleitung
  sagt jetzt, wie man eine zurückspielt.
- Wechselt ein Dienst ins VPN oder hinaus, erreichen ihn die anderen unter einer anderen Adresse. Das
  sagt `arr` jetzt auch nach `arr add vpn`, `arr remove vpn` und `arr vpn set`, und was dann zu tun ist
  (`arr connect --force`). `arr connect` nennt eine veraltete Adresse auch in Bazarr und die von
  Jellyfin in Seerr.
- `arr install` hielt Ports noch eine Minute lang für belegt, nachdem der Dienst davor gestoppt war
  (YAMS, `arr destroy`), und ohne root immer auch 80 und 443.
- `arr vpn check` sagte „geht über das VPN“, auch wenn es die Adresse des Servers nicht kannte und
  nichts vergleichen konnte. Jetzt meldet es das als „Nicht prüfbar“, mit Fehlercode 1.
- **Ein anderer Benutzer** (`arr config set PUID`, `PGID`): Audiobookshelf, Seerr, Mousehole und
  Jellyfin konnten danach ihre eigenen Einstellungen nicht mehr schreiben. `arr config apply` gibt sie
  ihm jetzt mit; für den Medienordner nennt `arr` den Befehl.
- `arr config set VPN_PORT_FORWARDING on` richtet mit ein, was der Anbieter dafür braucht
  (`PORT_FORWARD_ONLY`, bei Proton mit OpenVPN `+pmp`), wie `arr vpn set --port-forwarding on`.
- Fehlt in `.env` ein Wert, trägt `arr` die Vorgabe wieder ein oder sagt, was fehlt; bisher brachen
  viele Befehle mit einer Python-Meldung ab. `PUID`, `PGID` und `MEDIA_ROOT` lässt sich
  `arr config unset` nicht mehr nehmen.
- Ein Wert, der mit `\` endet (ein Passwort zum Beispiel), machte `.env` für Docker Compose
  unlesbar. Eigene Zeilen mit `${…}` darin behalten ihre Bedeutung, wenn `arr` die Datei neu schreibt.
- Den letzten Dienst nehmen `arr remove` und `arr install --without` nicht mehr weg: danach ging kein
  Befehl mehr.
- Der NAS-Assistent zeigt NFS-Freigaben mit Leerzeichen im Namen ganz und lässt Namen mit
  Steuerzeichen aus.
- Anleitung zu Dockhand: ein Konto anzulegen schützt nicht, die Anmeldung muss unter Settings →
  Authentication eingeschaltet werden.
- `arr proxy set --mode …` kommt auch damit zurecht, dass Caddy einzeln dazukam (`arr add caddy`)
  oder einzeln entfernt wurde (`arr remove caddy`).

## [0.3.0] - 2026-12-22

Neue Installationen starten mit AudioARR 0.15.0 und Filmarr 0.6.0.

### Neu

- **Pakete in der Oberfläche**: Taste `p` zeigt die Pakete. Die **Leertaste** wählt ein Paket an
  oder ab (dahinter steht, was sich ändert: *kommt dazu*, *wird entfernt*), **Enter** übernimmt
  alles auf einmal, `q` verwirft. Vorher nahm Enter ein Paket sofort dazu oder weg.
  - Die Oberfläche **bleibt** dabei, statt das Terminal an `docker compose` abzugeben: oben die
    Schritte mit Fortschritt (*Images laden 2 von 5*, *Dienste starten 3 von 5*), darunter das Log
    zum Blättern, am Ende bleibt das Ergebnis stehen (Enter geht zurück).
  - Fragen von `arr` (VPN-Anbieter, Domain, Ja/Nein, Auswahllisten) kommen am unteren Rand der
    Oberfläche; Esc bricht ab, Geheimnisse erscheinen als Sterne.
  - Ein Paket, das ein anderes braucht, lässt sich nur anwählen, wenn das andere gewählt ist.
- **NAS in der Oberfläche**: Taste `n` richtet ein NAS ein, zeigt seinen Zustand, prüft es, bindet
  es neu ein oder nimmt es wieder heraus (wie `arr nas`).
- **Ein NAS als Medienordner**: `arr nas` ist ein Assistent, der eine Freigabe (NFS oder SMB) auf
  dem Server einbindet, zum Beispiel unter `/srv/media`. `arr install` fragt „Liegen die Medien auf
  einem NAS?“ (ohne Frage: `--nas nfs://192.168.1.10/volume1/media` oder `--nas smb://nas/medien`,
  dazu `--nas-user`, `--nas-options`, `--nas-docker-wait`; das SMB-Passwort nur über
  `ARR_NAS_PASSWORD`).
  - Er fragt Protokoll, Adresse (und prüft, ob das NAS antwortet), listet die Freigaben des NAS
    (`showmount`, `smbclient`, wenn da) und installiert auf Wunsch `nfs-common` / `cifs-utils`.
  - Er bindet **zur Probe** ein, mit genau den Optionen der späteren fstab-Zeile, und schreibt erst
    danach einen Block in `/etc/fstab` (`nofail`, `_netdev`; Sicherung `/etc/fstab.arr-backup`).
    Das SMB-Passwort liegt in `/etc/arr/nas.credentials` (`0600`), nie in fstab.
  - Auf Wunsch lässt er Docker erst nach dem NAS starten (`docker.service.d/arr-nas.conf`).
  - Danach prüft er, ob `PUID:PGID` schreiben kann, ob Hardlinks gehen und dass die Einstellungen
    der Dienste lokal bleiben (`arr nas check`, auch ohne Assistent nutzbar).
  - `arr nas status | check | mount | remove` für den Alltag.
  - **Solange das NAS fehlt, startet `arr` keine Container** (`start`, `restart`, `update`, `add`,
    Oberfläche, `arr vpn`, `arr proxy`): sie würden in einen leeren Ordner schreiben.
  - Wird das NAS von außen eingebunden (zum Beispiel vom Proxmox-Host in einen LXC-Container), wählt
    man „Ist schon eingebunden“: `arr` prüft den Ordner und wacht darüber.
- Ordner legt `arr` auf einer Freigabe, auf der root nicht schreiben darf („root squash“), als
  `PUID:PGID` an; einen Besitzer, den das NAS nicht setzen lässt, meldet es als Hinweis statt mit
  einem Fehler.
- **Welche Dienste durchs VPN laufen, ist wählbar**: bisher nur qBittorrent, Prowlarr und
  Mousehole, jetzt jeder Dienst außer gluetun und Caddy, bis hin zu allen auf einmal.
  - Bei der Installation: mit VPN fragt `arr install` jetzt, ob nur die Downloader (der Vorschlag),
    alles oder eine eigene Auswahl durchs VPN gehen soll; ohne Frage mit `--vpn-services all` oder
    `--vpn-services qbittorrent,prowlarr,radarr` (schaltet das VPN mit ein).
  - Danach: `arr vpn add NAME …`, `arr vpn remove NAME …` und `arr vpn set --services all`. Ist
    „alles“ gewählt, laufen später dazugenommene Dienste ebenfalls im VPN. `arr add vpn` fragt nach
    der Auswahl.
  - In der Oberfläche: eine Spalte „VPN“ (ja/nein), `v` öffnet das VPN-Menü (einzelne Dienste,
    alles, nur die Downloader), und im Menü eines Dienstes steht „Ins VPN nehmen“ / „Aus dem VPN
    nehmen“.
  - Wechselt ein Dienst, stoppt `arr` die betroffenen Container zuerst und startet sie neu, weil
    Docker einen Port nicht an zwei Container vergibt.
  - Dienste im Tunnel teilen sich eine Adresse: Radarr 4K (7879), Sonarr 4K (8990) und SearXNG
    (8082) weichen deshalb auf eigene Ports aus. Für Apps und Caddy ist ein Dienst im Tunnel unter
    `gluetun:<Port>` zu erreichen; nach einem Wechsel `arr connect --force` (für die Apps; in
    Radarr, Sonarr und Prowlarr bleibt der Eintrag, wie er ist: dort die Adresse ändern).
  - `arr vpn check` fragt auch gluetuns eigene Adresse und meldet einen Dienst ohne `curl` und
    `wget` nur noch als Hinweis, wenn gluetun eine Adresse hat.

- **`arr connect` verbindet jetzt auch die Dienste untereinander**, nicht nur die beiden Apps:
  - Stammordner in Radarr und Sonarr (auch 4K), qBittorrent und SABnzbd als Download-Client in
    Radarr und Sonarr (mit Kategorie), Radarr und Sonarr als Anwendung in Prowlarr, FlareSolverr als
    Indexer-Proxy in Prowlarr (mit Tag), Radarr und Sonarr in Bazarr und in Seerr (die zweiten
    Instanzen als 4K-Server). Ohne dass du einen Schlüssel abtippst; Vorhandenes bleibt, Doppeltes
    entsteht nicht, auch nicht, wenn ein Dienst inzwischen im VPN läuft.
  - Alle oder einzelne: `arr connect` (alles), `arr connect radarr` (alles, woran Radarr beteiligt
    ist), `arr connect qbittorrent radarr` (nur zwischen diesen), `arr connect qbittorrent --in
    radarr` (X nur in Y), `arr connect --list` (nur zeigen: jede Verbindung mit Stand, und die
    Adressen).
  - Was `arr` nicht kann (qBittorrent in qui, Jellyfin in Seerr, die Dienste in Homarr), steht in
    `arr connect --list` mit der Adresse, die du von Hand einträgst: `radarr:7878`, im VPN
    `gluetun:8081`. Dasselbe in der Oberfläche unter der Taste `c`, mit den Zielen für Pangolin.
  - Die Adresse hängt davon ab, wer ruft: von außen in den Tunnel `gluetun:<Port>`, zwischen zwei
    Diensten im Tunnel `localhost:<Port>`, aus dem Tunnel nach außen der Server im Docker-Netz
    (die erste Adresse von `ARR_SUBNET`), weil ein Dienst im Tunnel andere nicht beim Namen findet.
  - `arr install` verbindet am Ende selbst, sobald es zwei Dienste gibt, die zusammengehören.
    Dienste, die noch nicht antworten oder noch keinen Schlüssel haben, bleiben „offen“ (kein
    Fehler); ein späterer Lauf holt sie nach.

- **Newt für Pangolin** (Paket `newt`): verbindet den Server mit deinem Pangolin, ohne offene
  Ports, und erreicht **nur, was du freigibst**.
  - Newt läuft in einem eigenen Docker-Netz `arr_edge` und in keinem anderen, ohne Docker-Zugang,
    ohne Host-Netz, ohne Ports, mit `cap_drop: ALL`. Nur die freigegebenen Dienste hängen in diesem
    Netz; vorgegeben sind die Dienste für Leute (Jellyfin, Seerr, Audiobookshelf, AudioARR,
    Filmarr). Radarr, Sonarr, qBittorrent & Co. bleiben unsichtbar, bis du sie freigibst.
  - `arr install` fragt nach Adresse von Pangolin, ID und Secret der Site (das Secret ohne Echo,
    nie in der Befehlszeile) und was Newt erreichen darf (`--newt-services`, `--newt-endpoint`,
    `--newt-id`). Danach: `arr newt status | allow | deny`. Verwaltungswerkzeuge geben nur nach
    Rückfrage frei, Dienste im VPN-Tunnel warnen (gluetun tritt dem Netz bei, Newt erreicht dann
    alles im Tunnel).
  - Nicht verhindert: ausgehende Verbindungen von Newt ins Internet, ins Heimnetz und an die Ports
    des Servers selbst; das ist eine Regel der Firewall.
- **Neue Dienste**, alle nur auf Wunsch (`arr add NAME`): `flaresolverr` (Cloudflare-Prüfung für
  Prowlarr, läuft im selben Tunnel wie Prowlarr), `qui` (zweite Oberfläche für qBittorrent),
  `homarr` (Startseite), `dockhand` (Container im Browser verwalten), `beszel` (Agent für einen
  Beszel-Hub, fragt nach dem Schlüssel des Hubs), `autoheal` (startet Container mit
  fehlgeschlagenem Healthcheck neu) und `watchtower` (lädt nachts neue Images; ausgenommen sind
  AudioARR, Filmarr und gluetun). Bazarr gehörte schon zu `movies` und `series`.
  - Dockhand, Autoheal, Watchtower und der Beszel-Agent bekommen den **Docker-Socket**, wer ihn hat,
    kann den Server übernehmen. `arr` sagt das beim Installieren und Dazunehmen und fragt nach.
  - Dienste können jetzt Werte verlangen, die `arr` bei der Installation erfragt oder aus der
    Umgebung nimmt (`ARR_<NAME>`); fehlt etwas, startet `arr` den Dienst nicht und sagt, was fehlt.
  - Sind Autoheal oder Watchtower installiert, bekommt jeder Dienst von `arr` das Etikett dafür, wo
    es sinnvoll ist; Container, die `arr` nicht kennt, bleiben unberührt.

Noch nicht an einem echten Docker probiert: geprüft sind die erzeugten Dateien
(`docker compose config`) und die Reihenfolge der Befehle, nicht der Wechsel eines Dienstes in
den Tunnel und zurück an einem laufenden gluetun (`docs/entwicklung.md`). Ebenso nicht probiert:
Newt gegen ein echtes Pangolin und die neuen Dienste als echte Container, und die Verbindungen der
Dienste untereinander: gebaut gegen die veröffentlichte Schnittstelle von Radarr, Sonarr, Prowlarr,
Bazarr und Seerr und mit Attrappen getestet, nicht gegen echte Dienste (`docs/entwicklung.md`).

Noch an keinem echten NAS probiert: geprüft sind Adressen, fstab-Block, die Befehle in ihrer
Reihenfolge (mit einem nachgebauten Rechner), ein echtes `mount -T` mit `tmpfs` als Ersatz und die
Zeilen mit `systemd-fstab-generator` (`docs/entwicklung.md`).

### Geändert

- **AudioARR und Filmarr brauchen keine Anmeldung mehr.** `arr` fragt nicht mehr nach einem
  GitHub-Namen und Token, `ARR_GHCR_USER` und `ARR_GHCR_TOKEN` werden nicht mehr gelesen.
  Verweigert `ghcr.io` ein Image trotzdem, sagt `arr`, was hilft. Wer früher angemeldet war,
  entfernt die alte Anmeldung mit `docker logout ghcr.io` (läuft ihr Token ab, lehnt `ghcr.io`
  sonst auch öffentliche Images ab); den Token kann man danach bei GitHub löschen.
- `get.sh` fragt nicht mehr nach einem GitHub-Token. Eine eigene private Kopie geht weiter über
  `GITHUB_TOKEN`.

## [0.2.0] - 2026-12-17

### Neu

- **Die Oberfläche**: `arr` ohne Befehl (oder `arr tui`) öffnet in einem Terminal eine Übersicht
  aller Dienste mit Zustand, CPU und RAM (Balken, Summe in der Kopfzeile, Sortierung nach RAM oder
  CPU). Dienste starten, stoppen und neu starten mit `s`, `x`, `r` oder per Menü, alle auf einmal
  mit `a`, Logs lesen mit `l`, Pakete dazunehmen oder wegnehmen mit `p`. Sie nutzt `curses` aus
  der Standardbibliothek, `arr` braucht also weiterhin nichts außer Python. Ohne Terminal oder
  ohne Installation zeigt `arr` wie bisher die Hilfe.
- Die Pakete `movies4k` und `series4k`: ein zweites Radarr und ein zweites Sonarr nur für 4K
  (Radarr 4K auf Port 7879, Sonarr 4K auf 8990, eigene Ordner `movies-4k` und `tv-4k`, eigener
  Konfigurationsordner). `arr add movies4k` nimmt sie dazu und sagt, was in den Diensten noch
  einzustellen ist (Stammordner, Download-Kategorie, Prowlarr, Seerr als „4K Server“). `arr connect`
  trägt sie nicht in AudioARR und Filmarr ein.

Noch nicht an einem echten Docker probiert: die Oberfläche lief in einem Pseudo-Terminal gegen ein
erfundenes `docker` (`docs/entwicklung.md`).

## [0.1.0] - 2026-12-17

Die erste Version. Gebaut und getestet gegen Nachbauten der Dienste und `docker compose config`;
noch nicht an einem echten Server probiert (siehe `docs/entwicklung.md`).

### Neu

- `arr install`: Pakete wählen (`audiobooks`, `movies`, `series`, `audioarr`, `filmarr`, `requests`,
  `usenet`, `vpn`, `mam`, `websearch`, `proxy`), `compose.yaml` und `.env` erzeugen, Ordner anlegen,
  starten.
- Befehle `start`, `stop`, `restart`, `status`, `logs`, `pull`, `update`, `add`, `remove`, `config`,
  `backup`, `check-vpn`, `destroy`, `urls`, `services`, `packages`, `credentials`, `self-update`.
- `arr connect`: API-Keys von Radarr, Sonarr, Prowlarr, SABnzbd, Bazarr, Seerr und Jellyfin aus den
  Konfigurationsdateien lesen und in AudioARR und Filmarr eintragen; Ersteinrichtung der beiden
  Apps; die Apps untereinander verbinden. Auch für ein vorhandenes System wie YAMS.
- `install.sh` richtet den Befehl `arr` ein und installiert auf Wunsch Docker.
- VPN über gluetun für qBittorrent und Prowlarr.
- `get.sh`: ein Befehl, der `arr` holt und die Einrichtung startet (`curl … | sudo bash`); holt
  auch ein privates Repository mit `GITHUB_TOKEN`.
- `arr install` fragt nach dem Ordner von `arr` und dem Medienordner (mit Vorschlägen, Hinweis zum
  freien Platz und einer Zusammenfassung vor dem Schreiben); ein anderer Ordner als `/opt/arr` wird
  in `/etc/arr/home` gemerkt. Die Anmeldung bei `ghcr.io` fragt GitHub-Name und Token (ohne Echo)
  oder liest `ARR_GHCR_USER` und `ARR_GHCR_TOKEN`.
- `arr vpn status | check | start | stop | restart | logs | config | set`; `arr vpn config` zeigt
  die Einstellung von gluetun und vergleicht sie mit dem laufenden Container.
- `arr config list | get | set | unset | apply`: Einstellungen und Geheimnisse zentral in `.env`;
  Geheimnisse werden ohne Echo oder über die Standardeingabe gesetzt und nie angezeigt.
- Paket `mam` mit [Mousehole](https://hub.docker.com/r/tmmrtn/mousehole) für MyAnonamouse, im VPN-Tunnel.
- `arr custom list | edit | example`: eigene Dienste in `compose.custom.yaml`; `arr start` & Co.
  kennen ihre Namen.
- `arr self-update` nutzt `GITHUB_TOKEN` für ein privates Repository.

- `install.sh` erkennt das Betriebssystem und installiert Docker mit dem Compose-Plugin, wo es
  fehlt: Debian, Ubuntu, Raspberry Pi OS, Linux Mint und Verwandte, Fedora, RHEL, CentOS, Rocky und
  AlmaLinux mit dem offiziellen Skript von get.docker.com, Arch Linux und openSUSE aus den Paketen
  der Distribution; für alles andere nennt es Dockers Anleitung. Python und git kommen von `apt`,
  `dnf`, `yum`, `pacman` oder `zypper`; ein neueres `python3.x` neben einem zu alten `python3`
  wird genommen. `--dry-run` zeigt nur, was getan würde. Podman wird als „nicht Docker“ erkannt.

- VPN-Anbieter: `arr` kennt jetzt 24 Anbieter von gluetun (Proton VPN, Mullvad, NordVPN, PIA,
  Surfshark, Windscribe, IVPN, AirVPN und weitere) samt ihren Zugangsdaten. `arr install` zeigt eine
  Liste und fragt genau das, was der gewählte Anbieter braucht (zum Beispiel bei Mullvad Schlüssel
  und Adresse, bei Windscribe dazu den Preshared Key), mit dem Hinweis, wo man es findet. Anbieter
  `custom`: eigener WireGuard-Server oder eigene `.ovpn`-Datei (`--vpn-ovpn`). Ein Anbieter, der
  nicht in der Liste steht, geht weiter. `arr vpn providers` listet sie. Beim Wechsel des
  Anbieters (`arr vpn set --provider`) werden die Zugangsdaten des alten entfernt. Port-Weiterleitung
  gibt es für Proton VPN, PIA, Perfect Privacy und PrivateVPN (`--vpn-port-forwarding`), samt
  `PORT_FORWARD_ONLY` und dem `+pmp` bei Proton mit OpenVPN. `arr start` und `arr vpn start` prüfen
  vorher, ob die Zugangsdaten zum Anbieter passen.

- Domain und Reverse Proxy: `arr install` fragt, ob die Apps über eine Domain erreichbar sein sollen
  (`--domain`; eine ganze Adresse wie `https://media.example.com/` wird zum Namen), und wer der
  Proxy ist (`--proxy caddy|external|none`). Das Paket `proxy` installiert Caddy mit Zertifikaten
  von Let's Encrypt (`--proxy-tls auto|internal|off`, `--proxy-email`); `arr` schreibt die
  Caddyfile selbst, eigene Seiten kommen als `*.caddy` in `config/caddy/etc/custom/`. Angeboten
  werden `<dienst>.<domain>` für Jellyfin, Seerr, Audiobookshelf, AudioARR und Filmarr;
  Verwaltungswerkzeuge nur nach ausdrücklichem `arr proxy add` mit Warnung. Wer schon einen Proxy
  hat, wählt `external`: `arr proxy snippet nginx|caddy` sagt, was einzutragen ist. Neu:
  `arr proxy status | set | add | remove | snippet | check` (`check` prüft die DNS-Einträge),
  `ARR_DOMAIN`, `ARR_PROXY_TLS` und `ARR_PROXY_EMAIL` in `.env`, die Namen in `arr urls` und in
  der Abschlussmeldung, Port 80 und 443 in der Prüfung auf belegte Ports, Mousehole kennt seinen
  Namen in `MOUSEHOLE_ALLOWED_HOSTS`. Ein neuer Dienst für Leute (`arr add requests`) wird mit
  angeboten, und eine Änderung lädt die Caddyfile ohne Unterbrechung neu.

### Geändert

- AudioARR und Filmarr sind Pakete für sich (`audioarr`, `filmarr`). Ihre Images sind privat; die
  Pakete `audiobooks`, `movies` und `series` laufen ohne sie und ohne Anmeldung bei `ghcr.io`.
  `websearch` braucht jetzt `audioarr`. Eine `arr.json` aus der Zeit davor wird beim Lesen
  ergänzt, damit nichts verschwindet. `arr connect` sagt, wenn keine der beiden Apps da ist,
  dass es nichts zu verbinden gibt.
- `arr install` ohne Terminal braucht den VPN-Anbieter ausdrücklich (`--vpn-provider` oder
  `ARR_VPN_PROVIDER`); vorher nahm es stillschweigend `protonvpn`. `--vpn-provider` schaltet
  `--vpn` mit ein. In `compose.yaml` ist nur noch der WireGuard-Schlüssel Pflicht; ob die
  OpenVPN-Zugangsdaten reichen, prüft `arr` selbst (manche Anbieter brauchen keinen Benutzer oder
  kein Passwort).
- Fehlt die Zeitzone auf dem Server, nimmt `arr` UTC (vorher Europe/Berlin).
- Die Abschlussmeldung von `arr install` und `arr remove` nennt nur, was zur Auswahl passt;
  `arr remove` nennt bei Abhängigkeiten, was mit entfernt werden muss.
- CI läuft nur auf GitHub-Runnern (ein öffentliches Repository darf keinen eigenen Runner für
  Pull Requests von Fremden benutzen).
- Neue Installationen starten mit AudioARR 0.14.0 und Filmarr 0.5.0 (vorher 0.13.0 und 0.4.0).
