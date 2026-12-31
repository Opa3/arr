# Grafikkarte und Tdarr: Videos umrechnen

Kann ein Gerät eine Datei nicht abspielen (Format, Ton, Auflösung oder eine zu langsame Leitung),
rechnet Jellyfin sie beim Ansehen um. Auf dem Prozessor kostet das viel Leistung, und das Bild
ruckelt. Eine Grafikkarte, auch die im Prozessor eingebaute (Intel Quick Sync, AMD), macht das
nebenbei.

```sh
sudo arr gpu          # was der Server hat und was arr nutzt
sudo arr gpu on       # einschalten (auch: on intel | amd | nvidia)
sudo arr gpu off      # wieder auf dem Prozessor
```

In der Oberfläche ist es die Taste `t`. `arr install` fragt danach, wenn es eine Karte findet; ohne
Terminal entscheidet `--gpu auto|intel|amd|nvidia|none` (ohne die Angabe bleibt sie aus).

## 1. Sieht der Server die Karte?

```sh
ls -l /dev/dri        # es muss renderD128 (oder höher) dabei sein
```

Bei Intel und AMD bringt Linux den Treiber selbst mit. Fehlt `/dev/dri` in einem Proxmox-Container
oder einer virtuellen Maschine, muss die Karte erst durchgereicht werden.

### Proxmox: LXC-Container

Die Karte bleibt beim Proxmox-Server, der Container darf sie mitbenutzen.

1. Im Container die Nummer der Gruppe `render` nachsehen: `getent group render` (die Zahl in der
   dritten Spalte, zum Beispiel `993`).
2. In der Proxmox-Oberfläche (ab 8.2, als `root`): den Container wählen, **Resources → Add →
   Device Passthrough**, als *Device Path* `/dev/dri/renderD128` und als *GID in CT* die Zahl aus
   Schritt 1. Auf der Kommandozeile des Proxmox-Servers geht dasselbe mit
   `pct set <Nummer des Containers> -dev0 /dev/dri/renderD128,gid=<Zahl>`.
3. Den Container neu starten, dann im Container `ls -l /dev/dri`.

### Proxmox: virtuelle Maschine

Eine VM bekommt die Karte nur ganz, mit
[PCI Passthrough](https://pve.proxmox.com/wiki/PCI(e)_Passthrough); der Proxmox-Server selbst hat
sie dann nicht mehr. Für die Grafik im Prozessor ist ein LXC-Container der einfachere Weg.

### NVIDIA

Auf dem Server braucht es den Treiber von NVIDIA (`nvidia-smi` zeigt die Karte) und das
[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
Danach:

```sh
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

## 2. Einschalten

`sudo arr gpu on`. Jellyfin und Tdarr bekommen die Karte und starten dafür neu, also am besten,
wenn niemand schaut.

Hat `arr` das Konto in Jellyfin angelegt, stellt es Jellyfin auch um: Intel auf QuickSync (QSV),
AMD auf VA-API, NVIDIA auf NVENC, mit den Formaten, die die Karte lesen kann. Bei einem eigenen
Konto machst du das selbst: **Dashboard → Wiedergabe → Transkodierung → Hardwarebeschleunigung**.

## 3. Prüfen

```sh
docker exec jellyfin /usr/lib/jellyfin-ffmpeg/vainfo --display drm --device /dev/dri/renderD128  # Intel, AMD
docker exec jellyfin nvidia-smi                                                                  # NVIDIA
```

Dann etwas abspielen, das umgerechnet werden muss (in den Einstellungen des Players eine niedrigere
Qualität wählen). Im Dashboard von Jellyfin steht dann „Transkodieren“, und der Prozessor bleibt
ruhig.

## Tdarr: Dateien vorab umrechnen

`sudo arr add tdarr` (oder `--packages …,tdarr` bei der Installation). Tdarr rechnet Filme und
Serien im Hintergrund in ein kleineres Format um: sie brauchen weniger Platz, und beim Ansehen muss
weniger umgerechnet werden.

- Oberfläche: `http://<Server>:8265`, Benutzer `admin`, Passwort aus `sudo arr credentials`.
- Die Filme liegen dort unter `/data/movies`, die Serien unter `/data/tv`, Zwischendateien unter
  `/temp` (auf dem Server: `transcode` im Medienordner).
- **Mit Filmarr (ab 0.9.0):** `sudo arr connect filmarr` trägt Tdarr dort ein. Was umgerechnet wird,
  stellst du in Filmarr unter **Einstellungen → Verkleinern** ein, von Haus aus ist es aus. Filmarr
  legt seine Bibliotheken in Tdarr selbst an; eigene auf dieselben Ordner legst du dann nicht an.
  Alles dazu: [Verkleinern](https://github.com/Opa3/Filmarr/blob/main/docs/verkleinern.md).
- **Ohne Filmarr** tut Tdarr nichts, bis du dort Bibliotheken und Abläufe anlegst.
- Ein ersetztes Original lässt sich nicht zurückholen: erst an ein paar Dateien ausprobieren.
- Es arbeitet an einer Datei auf der Grafikkarte und an einer auf dem Prozessor, ohne Karte nur an
  einer auf dem Prozessor.

Anders haben willst? Das steht in `compose.custom.yaml`, die `arr` nie ändert (danach
`sudo arr config apply`):

```yaml
services:
  tdarr:
    environment:
      transcodecpuWorkers: "0"          # nur die Grafikkarte
    volumes:
      - /mnt/schnell/tdarr:/temp        # Zwischendateien auf eine andere Platte
```

## Umzug und zwei Server

Zieht die Installation auf einen Server ohne diese Karte um (`arr restore`, oder der andere Server
eines Paars übernimmt), starten Jellyfin und Tdarr dort ohne sie, und `arr` sagt es. Jellyfin rechnet
dann erst wieder um, wenn es umgestellt ist: `sudo arr gpu off`. Zurück auf dem Server mit der
Karte: `sudo arr gpu on`. Bei zwei Servern merkt sich jeder seine eigene Wahl, Jellyfins Einstellung
kommt aber mit der Kopie vom anderen; am einfachsten ist es, wenn beide dieselbe Art Karte haben.

## Ohne `arr` eingerichtet?

In einer eigenen `compose.yaml` (oder der Datei für eigene Ergänzungen, bei YAMS
`docker-compose.custom.yaml`) reicht bei Intel und AMD für Jellyfin:

```yaml
services:
  jellyfin:
    devices:
      - /dev/dri:/dev/dri
```

Danach die Container neu anlegen und in Jellyfin die Hardwarebeschleunigung wie oben einstellen.
