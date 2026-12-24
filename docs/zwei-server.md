# Zwei Server: fällt einer aus, übernimmt der andere

Mit `arr pair` haben zwei Server dieselben Dienste mit denselben Einstellungen. Die Medien liegen auf
einem NAS, das beide erreichen. Die Dienste laufen immer nur auf **einem** der beiden, dem aktiven. Fällt
er aus, übernimmt der andere von selbst, nach etwa vier Minuten.

```
   aus dem Internet: Pangolin ──┬── Server 1   aktiv: hier laufen die Dienste
                                └── Server 2   bereit: hat Einstellungen und Images schon da

   beide im Heimnetz ───────────── NAS         Medien, Kopie der Einstellungen, „wer ist dran“
```

Warum nicht beide zugleich? Radarr, Jellyfin und die anderen führen ihre Datenbank jeder für sich. Zwei
Radarr an derselben Bibliothek laden alles doppelt und löschen sich gegenseitig die Dateien. Deshalb
achtet `arr` vor allem darauf, dass nie beide Server die Dienste laufen lassen.

[Was du brauchst](#was-du-brauchst) · [Einrichten](#einrichten) · [Was danach anders ist](#was-danach-anders-ist) ·
[Was geschieht, wenn …](#was-geschieht-wenn-) · [Was verloren gehen kann](#was-verloren-gehen-kann) ·
[Pangolin](#pangolin) · [Nachrichten](#nachrichten) · [Befehle](#befehle) ·
[Wenn etwas klemmt](#wenn-etwas-klemmt)

## Was du brauchst

- **Ein NAS als drittes Gerät** mit den Medien und den Downloads, das beide Server erreichen, siehe [Die
  Medien liegen auf einem NAS](anleitung.md#die-medien-liegen-auf-einem-nas). Liegen die Medien auf einem
  der Server, wären sie mit ihm weg, und `arr` richtet kein Paar ein.
- **Zwei Linux-Server** mit systemd und Docker, am besten gleich gebaut (beide mit Intel oder AMD, oder beide
  mit ARM). Der zweite braucht Platz für die Einstellungen der Dienste und die Images. Es dürfen auch zwei
  VMs sein, aber nicht auf demselben Rechner: der fiele als Ganzes aus.
- **Dieselbe Benutzer- und Gruppen-ID** (`PUID`, `PGID`) auf beiden, sonst passen die Rechte auf dem NAS
  nicht. Den Benutzer selbst muss es auf dem zweiten nicht geben.
- Das Programm `openssl`. Es ist fast immer schon da.
- Mit Pangolin: **eine zweite Site**, siehe [unten](#pangolin).

## Einrichten

**1. Auf dem Server, der schon alles hat:**

```bash
sudo arr pair setup
```

`arr` sagt, was es tun wird, und fragt. Danach starten die Dienste einmal neu, und am Ende stehen die
Befehle für den zweiten Server da, mit den Angaben zu deinem NAS, und der **Kopplungscode**. Er
entschlüsselt die Kopien, und in denen stehen alle Passwörter: behandle ihn wie eines. `sudo arr pair
code` zeigt beides noch einmal.

**2. Auf dem zweiten Server.** Dort darf `arr` noch nicht eingerichtet sein. Die erste Zeile holt `arr`
(und Docker, wenn es fehlt), die zweite macht ihn zum zweiten Server:

```bash
curl -fsSL https://raw.githubusercontent.com/Opa3/arr/main/get.sh | sudo bash -s -- --no-install
sudo arr pair join --puid 1000 --pgid 1000 --nas nfs://192.168.1.10/volume1/media --media-dir /srv/media
```

`arr` bindet das NAS ein, fragt nach dem Code (bei SMB auch nach dem Passwort fürs NAS, mit Pangolin nach
der eigenen Site), holt Einstellungen und Images und hält sich dann bereit. Ist das NAS dort schon
eingebunden, genügt `--media-dir`.

**3. Ausprobieren**, auf einem der beiden:

```bash
sudo arr pair switch
```

Die Dienste ziehen zum anderen Server, sind dabei meist unter einer Minute weg, und nichts geht verloren.
`arr pair status` zeigt jederzeit, wer dran ist und wie alt die letzte Kopie ist, ebenso die Taste `z` in
der [Oberfläche](anleitung.md#die-oberfläche).

Ohne Fragen, für ein Skript: `-y` vor `pair`, der Code in der Umgebungsvariable `ARR_PAIR_CODE`, das
Passwort fürs NAS in `ARR_NAS_PASSWORD`, die Site in `ARR_NEWT_ID` und `ARR_NEWT_SECRET`.

## Was danach anders ist

- **Ändern, aktualisieren, dazunehmen: immer auf dem aktiven Server.** Der andere bekommt es mit der
  nächsten Kopie, auch neue Images, und zwar genau dieselben; die alten räumt er selbst weg. Dort lehnt
  `arr` solche Befehle ab und sagt, wer dran ist.
- **Docker startet dort nichts mehr von selbst.** Das macht der Wächter `arr-pair`, ein systemd-Dienst, und
  nur auf dem Server, der dran ist. Auch `docker start` von Hand geht auf dem anderen nicht: so kann nach
  einem Stromausfall nichts doppelt laufen.
- **Was du stoppst, bleibt gestoppt**, auch nach einer Übernahme.
- **Auch Dockhand, der Beszel-Agent, Watchtower und Backrest laufen nur auf dem aktiven Server** und sehen
  den anderen nicht.
- **`arr self-update` auf beiden.** Der Wächter lädt dabei den neuen Stand, die Dienste laufen weiter.
- **Die Platten des NAS schlafen nicht mehr**, solange der aktive Server läuft: er schreibt dort alle 30
  Sekunden ein Lebenszeichen. Bleibt auf dem NAS kein Platz mehr, kann er das vielleicht nicht; dann halten
  die Dienste an, bis wieder Platz ist. Lass etwas frei.
- **Im Heimnetz ändert sich nach einer Übernahme die Adresse** der Dienste: es ist die des anderen Servers.
  Wer über einen Namen kommt, der auf Pangolin zeigt, merkt davon nichts. Zeigt eine Portfreigabe im Router
  auf den einen Server (Caddy von `arr`), musst du sie nach einer Übernahme umstellen.
- `arr destroy`, ein anderes NAS, ein anderer Medienordner und andere `PUID` und `PGID` gehen erst wieder,
  wenn das Paar aufgelöst ist (`sudo arr pair leave`).

## Was geschieht, wenn …

| Fall | Was `arr` tut |
|---|---|
| Der aktive Server fällt aus (Strom, Absturz, Netz) | Nach drei Minuten ohne Lebenszeichen übernimmt der andere, holt die letzte Kopie und startet die Dienste. |
| Er kommt zurück | Er sieht, dass der andere dran ist, startet nichts und hält sich bereit. Zurück geht es nur mit `sudo arr pair switch`, nie von selbst. |
| Er startet nur neu und ist in weniger als drei Minuten wieder da | Es wechselt nichts, die Dienste laufen dort weiter. Dauert es länger, übernimmt der andere. Wer das nicht will: vorher `sudo arr pair switch`. |
| Das NAS ist weg (Neustart, Update) | Nach 90 Sekunden halten die Dienste an, und niemand übernimmt. Ist es wieder da, geht es nach wenigen Sekunden auf demselben Server weiter. |
| Nur der aktive Server erreicht das NAS nicht mehr | Er hält die Dienste nach 90 Sekunden an, der andere übernimmt nach drei Minuten. |
| Docker auf dem aktiven Server antwortet nicht mehr | Er gibt nach etwa zehn Minuten ab. Hängt Docker nur, laufen die Dienste bis dahin weiter. |
| Ein einzelner Dienst startet nicht | Die übrigen laufen, und du bekommst eine Nachricht. Gewechselt wird deswegen nicht. |
| Der Wächter auf dem aktiven Server startet nicht mehr | systemd hält die Dienste nach etwa 90 Sekunden an, der andere übernimmt nach drei Minuten. |
| Der zweite Server fällt aus | Die Dienste laufen weiter. Nach zehn Minuten kommt eine Nachricht: solange übernimmt niemand. |
| Überall ist der Strom weg | Danach macht der Server weiter, der zuletzt dran war. Kommt er nicht wieder, übernimmt der andere. |
| Die Server sehen einander nicht, aber beide das NAS | Nichts. Sie verständigen sich nur über das NAS. |

## Was verloren gehen kann

- **Bei `arr pair switch`: nichts.** Die Dienste halten an, dann kommt die letzte Kopie, dann startet der
  andere.
- **Bei einem Ausfall: was sich seit der letzten Kopie geändert hat**, also höchstens etwa fünf Minuten an
  Einstellungen, neuen Wünschen und Hörpositionen. Filme, Serien und Hörbücher liegen auf dem NAS und sind
  davon nicht betroffen.
- **Downloads, die nach der letzten Kopie dazukamen**, liegen auf dem NAS, aber die Programme kennen sie
  nicht. `sudo arr pair status` zählt sie nach einer Übernahme auf. In Radarr und Sonarr holt sie der
  „Manuelle Import“.
- **Was der ausgefallene Server als Letztes wusste**, wirft `arr` nicht weg: kommt er zurück, legt es
  alles, was es ersetzt, nach `/opt/arr/.arr-pair/before-…`. Dort liegt immer nur das vom letzten Mal.

**Es ist keine Sicherung.** Löschst du etwas aus Versehen oder macht ein Update eine Datenbank kaputt, steht
das fünf Minuten später auch in der Kopie. Auf dem NAS liegen nur die letzte Kopie und die davor. Sichere
also weiter, von Hand mit [`arr backup`](anleitung.md#sichern) auf dem aktiven Server oder jede Nacht mit
[Backrest](anleitung.md#jede-nacht-von-selbst-backrest). Backrest sichert immer dort, wo die Dienste gerade
laufen. Liegt sein Ordner (`BACKUP_ROOT`) auf dem NAS oder sein Ziel in der Cloud, geht es nach einer
Übernahme am selben Ort weiter. Mit einem Ordner auf dem Server selbst beginnen die Sicherungen auf dem
anderen von vorn; `arr pair status` weist darauf hin.

## Pangolin

[Pangolin](anleitung.md#pangolin-newt) kann für eine Ressource mehrere Ziele haben und nimmt nur die, die
antworten. Damit merkt von außen niemand etwas vom Wechsel.

1. **Eine zweite Site anlegen:** in Pangolin unter Sites eine neue Site mit Newt. Beide Server brauchen ihren
   eigenen Zugang; mit demselben würden sie sich gegenseitig hinauswerfen.
2. **ID und Secret dem zweiten Server geben:** `arr pair join` fragt danach. Später geht es dort mit
   `sudo arr config set NEWT_ID` und `sudo arr config set NEWT_SECRET`. Diese beiden bleiben auf jedem Server,
   wie sie sind; alles andere wird abgeglichen.
3. **Jeder Ressource ein zweites Ziel geben:** dieselbe Adresse und derselbe Port wie beim ersten
   (`jellyfin`, `8096`; `arr newt status` zeigt sie), aber auf der neuen Site.
4. **Bei beiden Zielen den Health Check einschalten**, damit Pangolin nur den Server nimmt, auf dem der
   Dienst wirklich läuft ([Anleitung von Pangolin](https://docs.pangolin.net/manage/resources/public/healthchecks-failover)):

   | Dienst | Methode und Pfad |
   |---|---|
   | Jellyfin | `GET /health` |
   | Audiobookshelf | `GET /healthcheck` |
   | Seerr | `GET /api/v1/status` |
   | AudioARR, Filmarr | `GET /healthz` |

Dass die Site des Servers, der sich bereithält, in Pangolin offline ist, ist richtig so: Newt läuft dort
erst nach einer Übernahme.

## Nachrichten

Auf Wunsch schreibt `arr` dir aufs Handy, wenn ein Server übernimmt, die Dienste anhalten oder der zweite
Server fehlt. Einmal auf dem aktiven Server:

```bash
sudo arr config set ARR_NOTIFY_URL
```

Es fragt nach der Adresse: ein Thema bei [ntfy](https://ntfy.sh) (`https://ntfy.sh/arr-x7k2p9`, oder dein
eigener ntfy-Server) oder ein Webhook von Discord. Bei ntfy.sh kann mitlesen, wer das Thema errät: nimm
etwas Zufälliges. In den Nachrichten stehen die Namen deiner Server und der Dienste, keine Titel und keine
Zugänge. Die letzten zeigt auch `sudo arr pair status`.

## Befehle

| Befehl | Was er tut |
|---|---|
| `sudo arr pair setup [--name NAME]` | diesen Server zum ersten von zweien machen |
| `sudo arr pair join …` | auf dem zweiten: dazukommen, mit dem Befehl, den `setup` nennt |
| `arr pair status` | wer dran ist, ob der andere bereit ist, wie alt die Kopien sind, was klemmt (mit `sudo` auch die letzten Nachrichten) |
| `sudo arr pair switch` | jetzt wechseln, von einem der beiden aus |
| `sudo arr pair code` | den Kopplungscode und die Befehle für den zweiten Server noch einmal zeigen |
| `sudo arr pair leave` | auflösen: zuerst auf dem Server, der sich bereithält, dann auf dem aktiven. Der läuft danach allein weiter, wie vorher |

## Wenn etwas klemmt

`arr pair status` nennt meist schon den Grund. Was der Wächter getan hat, zeigt `journalctl -u arr-pair`.

| Was | Was hilft |
|---|---|
| „Der Wächter läuft nicht“ | `sudo systemctl restart arr-pair`. Ohne ihn starten keine Dienste, und nach drei Minuten übernimmt der andere Server. |
| „… meldet sich nicht“ | Der andere Server ist aus, erreicht das NAS nicht, oder sein Wächter läuft nicht. Dort `arr pair status`. |
| „Auf dem NAS fehlt der Marker, wer dran ist“ | Im Ordner `.arr-pair` bei den Medien hat jemand etwas gelöscht, oder das NAS hat dort einen alten Stand zurückgeholt. Läuft der aktive Server, schreibt er den Marker nach ein paar Sekunden neu. Sonst: `sudo arr pair leave` auf beiden, `sudo arr start` auf dem mit dem neueren Stand, dann von vorn mit `setup` und `join`. |
| „… .arr-pair ist nicht da. Ist das NAS eingebunden?“ | Das NAS fehlt (`arr nas status`), es ist ein anderes, oder jemand hat den ganzen Ordner gelöscht. Die Dienste halten dann an, und niemand übernimmt. Ist der Ordner weg, hilft nur: auflösen und von vorn, wie in der Zeile darüber. |
| „Auf dem NAS setzt etwas den Marker immer wieder zurück“ | Ein Programm (ein Abgleich, eine Wiederherstellung) schreibt alte Dateien nach `.arr-pair`, oder jemand tut es mit Absicht. So lange stehen die Dienste. Nimm den Ordner davon aus. |
| „Die neueste Kopie ließ sich nicht nehmen“ | Sie fehlt auf dem NAS oder ist beschädigt. `arr` nimmt dann die davor, aber nie eine ältere als die, die der Server schon hat, und der aktive macht von selbst wieder eine ganze. Kommt die Meldung bei einer Übernahme, fehlt, was seit der genommenen Kopie geschah. |
| „Nicht alles ließ sich kopieren: … (1 Datei)“ | Welche, steht auf dem aktiven Server in `journalctl -u arr-pair`. Meist ist es eine Datenbank, die beschädigt ist: sieh in dem Dienst nach, oder hol sie aus einer [Sicherung](anleitung.md#sichern). In der Kopie bleibt so lange der Stand davor. |
| „Das neue arr startet nicht“ | `arr self-update` hat etwas geholt, das hier nicht läuft. Die Dienste laufen weiter, aber es kommen keine neuen Kopien. Sobald es eine Korrektur gibt: noch einmal `sudo arr self-update`. Den anderen Server so lange nicht aktualisieren. |
| Der zweite Server ist kaputt oder neu aufgesetzt | Den neuen mit `sudo arr pair join …` dazunehmen (`sudo arr pair code` auf dem aktiven nennt den Befehl). `arr` fragt, ob er den alten ersetzen soll. Oder ohne ihn weiter: `sudo arr pair leave` auf dem aktiven. |
| „Auf diesem Server benutzt schon etwas anderes: Port …“ | Auf dem zweiten Server läuft noch etwas auf einem Port der Dienste. Abschalten, sonst fehlt dieser Dienst nach einer Übernahme. |
| „Die Adressen 172.29.60.0/24 hat auf diesem Server schon das Docker-Netz …“ | Ein anderes Docker-Netz auf dem zweiten Server benutzt die Adressen von `arr`. Entweder dort ändern, oder auf dem aktiven Server andere wählen: `sudo arr config set ARR_SUBNET 172.29.70.0/24` (die Meldung nennt den Namen), dann `sudo arr config apply`. Sonst startet dort nach einer Übernahme nichts. |
| „… braucht /dev/dri, das gibt es auf diesem Server nicht“ | Du gibst einem Dienst in `compose.custom.yaml` ein Gerät, das nur der eine Server hat. Nach einer Übernahme startet dieser Dienst dort nicht, die anderen schon. |
| „Newt hat hier keine eigene Site“ | ID und Secret der zweiten Site fehlen, siehe [Pangolin](#pangolin). |
| „Dort läuft arr …, hier …“ | `sudo arr self-update` auf beiden Servern. |
| „Zu wenig Platz für die Kopie“ | Auf dem zweiten Server ist die Platte voll. |

## Wie es funktioniert

- Der aktive Server erneuert alle 30 Sekunden einen Marker auf dem NAS (`.arr-pair/lease`). Der andere sieht
  alle 10 Sekunden nach. Ändert sich der Marker drei Minuten lang nicht, **obwohl das NAS antwortet**,
  übernimmt er. Dass nur einer der beiden gewinnen kann, entscheidet das NAS: wer dort zuerst eine
  bestimmte Datei anlegt.
- Kann der aktive Server 90 Sekunden lang nicht schreiben, muss er annehmen, dass der andere gleich
  übernimmt, und hält die Dienste an. Er wartet also nie auf den anderen, und der andere nie auf ihn.
- Alle Container hängen an einem leeren Ordner in `/run`, den nur der Wächter anlegt. Fehlt er, weigert
  sich Docker, sie zu starten, auch nach einem Neustart.
- Die Kopie enthält den Ordner von `arr` und die Einstellungen der Dienste, ohne Logs und Zwischenspeicher.
  Datenbanken kopiert SQLite selbst, im laufenden Betrieb. Übertragen wird nur, was sich geändert hat, und
  alles ist verschlüsselt und unterschrieben (AES-256, HMAC-SHA256): wer auf die Freigabe kommt, kann nichts
  davon lesen, und was er ändert, nimmt `arr` nicht an.
- Die Dienste sehen den Ordner `.arr-pair` nicht, obwohl er bei den Medien liegt: in ihren Containern ist an der
  Stelle ein leerer. Wer einen Dienst kapert, kommt also nicht an das, womit sich die Server verständigen.
- Der zweite Server spielt jede Stunde die neueste Kopie bei sich ein und lädt die Images dazu. So ist bei
  einer Übernahme fast alles schon da, und was nicht ginge, fällt vorher auf.

**Wo die Grenzen sind.** In zwei Fällen können die Dienste doch auf beiden laufen:

- **Der aktive Server hängt als Ganzes**, sein Wächter steht, aber die Container laufen noch. Hängt nur der
  Wächter, startet systemd ihn neu, und er hält als Erstes die Dienste an; startet er nicht mehr, tut es systemd
  selbst. Ist auch systemd stehen geblieben, hält sie niemand an, bis der Server neu startet. Dasselbe gilt,
  wenn ein Dienst beim Verlust des NAS so in einem Zugriff feststeckt, dass Docker ihn nicht beenden kann. Ganz
  ausschließen ließe sich das nur mit einer Steckdose, die der andere Server abschaltet.
- **Jemand spielt am NAS selbst.** Wer im Ordner `.arr-pair` schreiben darf, kann zwar nichts lesen und nichts
  fälschen, aber löschen und Altes zurücklegen. Damit kann er die Dienste anhalten lassen, eine Übernahme
  erzwingen und mit einiger Mühe beide Server laufen lassen. Gib die Freigabe also nur den beiden Servern und
  Leuten, denen du traust.

Vor den Diensten versteckt `arr` diesen Ordner. Das geht nicht, wenn das NAS root nicht in den Medienordner lässt
(`setup` und `join` sagen es dann), und nicht bei einem eigenen Dienst, der das NAS auf einem anderen Weg
einbindet, zum Beispiel mit einem Volume für `nfs` oder `cifs`.

Was davon mit echten Diensten ausprobiert ist und was nicht, steht in
[Entwicklung](entwicklung.md#was-gegen-echte-dienste-lief).
