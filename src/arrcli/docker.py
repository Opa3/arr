"""Everything that runs ``docker``. One class, so tests can replace it as a whole."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Protocol, Tuple

from arrcli import files, gate, nas
from arrcli.catalog import NEWT, SERVICES, SOCKET_PROXY
from arrcli.compose import NETWORK, PROJECT
from arrcli.config import Home, config_folders, owner_of
from arrcli.ui import UserError


class Sink(Protocol):
    """Takes the output of a ``docker compose`` command instead of the terminal."""

    def begin(self, args: List[str]) -> None:
        """A command starts: ``args`` are its arguments after ``docker compose``."""

    def line(self, text: str) -> None:
        """One line of its output."""

    def end(self, ok: bool) -> None:
        """The command is over: ``ok`` if it exited with 0."""


class Docker:
    def __init__(self, home: Home, sink: Optional[Sink] = None) -> None:
        self.home = home
        self.sink = sink
        """Where the output of ``compose`` goes instead of the terminal: the screen of ``arr``
        reads it to show how far a command is."""
        self._read_before: Tuple[List[bytes], Dict[str, List[Tuple[str, str]]]] = ([], {})
        """The files of compose, and what ``_binds`` found in them."""

    def with_sink(self, sink: Sink) -> Docker:
        """The same docker, but its ``compose`` output goes to ``sink``."""
        return Docker(self.home, sink)

    # --- checks -----------------------------------------------------------------------------

    @staticmethod
    def problems() -> List[str]:
        """What stops docker from working here, in words for the person; empty if nothing."""
        if shutil.which("docker") is None:
            return ["Docker ist nicht installiert (https://docs.docker.com/engine/install/)."]
        found: List[str] = []
        compose = subprocess.run(
            ["docker", "compose", "version"], capture_output=True, text=True, check=False
        )
        if compose.returncode != 0:
            found.append("Das Docker-Plugin „compose“ fehlt (Paket docker-compose-plugin).")
        info = subprocess.run(["docker", "info"], capture_output=True, text=True, check=False)
        if info.returncode != 0:
            error = (info.stderr or "").lower()
            if "permission denied" in error:
                found.append(
                    "Docker verweigert den Zugriff. Als root starten oder den Benutzer in die "
                    "Gruppe docker aufnehmen (und neu anmelden)."
                )
            else:
                found.append(
                    "Der Docker-Dienst antwortet nicht (läuft er? `systemctl status docker`)."
                )
        if shutil.which("docker") == "/snap/bin/docker":
            found.append("Docker kommt aus snap. Bitte das offizielle Docker installieren.")
        return found

    # --- compose ----------------------------------------------------------------------------

    def _base(self) -> List[str]:
        """``docker compose`` with the file of arr, without the person's own."""
        return [
            "docker", "compose",
            "--project-directory", str(self.home.path),
            "-f", str(self.home.compose_file),
        ]  # fmt: skip

    def _with_own(self) -> List[str]:
        own = self.home.custom_file
        return self._base() + (["-f", str(own)] if own.exists() else [])

    def base(self) -> List[str]:
        cmd = self._with_own()
        if gate.paired(self.home.path) and self._write_override():
            cmd += ["-f", str(self.home.path / gate.OVERRIDE)]
        return cmd

    def _write_override(self, starting: bool = False) -> bool:
        """The file that puts every service behind the gate of a pair, the person's own ones too.
        False if it is out of date and this user may not write it: they can look then, but not
        start anything (``compose``)."""
        file = self.home.path / gate.OVERRIDE
        try:
            services = self._binds()
        except UserError:
            if starting:  # one that is not in there would start again by itself
                raise
            return file.exists()
        if starting and os.geteuid() == 0:
            sources = {source for mounts in services.values() for source, _ in mounts}
            gate.hide(self.home.env().get("MEDIA_ROOT", ""), sorted(sources))
        text = gate.override(services)
        with contextlib.suppress(OSError):
            if file.read_text(encoding="utf-8") == text:
                return True
        try:
            files.replace(file, text.encode("utf-8"))
        except OSError:
            return False
        return True

    def _binds(self) -> Dict[str, List[Tuple[str, str]]]:
        """Every service in the files, also one with a ``profile``, and what it mounts of this
        server: ``("/mnt/nas", "/data")``. ``UserError`` if compose cannot say it."""
        names = (self.home.compose_file, self.home.custom_file, self.home.env_file)
        text = [name.read_bytes() if name.exists() else b"" for name in names]
        if text != self._read_before[0]:
            ask = ["--profile", "*", "config", "--format", "json"]
            try:
                config = dict(json.loads(self._read([*self._with_own(), *ask])))
            except ValueError:
                raise UserError("Docker Compose sagt nicht, was in den Dateien steht.") from None
            self._read_before = (text, _binds_of(config))
        return self._read_before[1]

    STARTING = ("up", "start", "restart", "create", "run")
    """The compose commands that make containers run: not while the NAS is missing."""
    CREATING = ("up", "create", "run")
    """The compose commands that make containers, and with them the network."""

    def compose(self, *args: str, capture: bool = False, check: bool = True) -> str:
        """Run ``docker compose …``. With ``capture`` the output is returned, else it is shown
        (or, with a ``sink``, handed to it line by line)."""
        if args and args[0] in self.STARTING:
            gate.require_open(self.home.path)
            nas.require_mounted(nas.System(), self.home.load_state().nas)
            if gate.paired(self.home.path) and not self._write_override(starting=True):
                raise UserError("Bei zwei Servern darf das nur root: sudo arr …")
        if args and args[0] in self.CREATING:
            self._make_network()
            self._settle_owners(args[1:], capture)
        if args and args[0] == "up":
            self._renew_cut_off(args[1:])
        cmd = self.base() + list(args)
        if self.sink is not None and not capture:
            return self._stream(cmd, args, check)
        result = subprocess.run(
            cmd, capture_output=capture, text=True, check=False, cwd=str(self.home.path)
        )
        if check and result.returncode != 0:
            detail = (result.stderr or "").strip() if capture else ""
            raise UserError(
                f"`docker compose {' '.join(args)}` ist fehlgeschlagen (Code {result.returncode})."
                + (f"\n{detail}" if detail else "")
            )
        return result.stdout if capture else ""

    def _make_network(self) -> None:
        """Own services (``compose.custom.yaml``) join the network of arr as an ``external`` one,
        and compose looks for those before it makes its own: on a new server, or after ``arr
        destroy``, nothing at all would start. So the network comes first. Compose makes it itself
        (with its own labels) from the file of arr alone, for a service scaled to 0: that takes no
        image and leaves no container."""
        if not self.home.custom_services():
            return
        state = self.home.load_state()
        inside = [*state.tunnelled(), NEWT, SOCKET_PROXY]  # these have another network
        inside += [n for n in state.services() if not SERVICES[n].needs_internet]
        names = [n for n in state.services() if n not in inside and not SERVICES[n].network_mode]
        if not names or self._network_exists():
            return
        cmd = [
            *self._base(), "up", "--no-start", "--pull", "never", "--scale", f"{names[0]}=0",
            names[0],
        ]  # fmt: skip
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=False, cwd=str(self.home.path)
        )
        if result.returncode != 0:
            detail = (result.stderr or "").strip()
            raise UserError(f"Docker konnte das Netz {NETWORK} nicht anlegen.\n{detail}")

    def _settle_owners(self, args: Tuple[str, ...], capture: bool) -> None:
        """After another ``PUID`` or ``PGID`` the settings of the services have to change hands.
        Most images do that when they start. A service that takes its user from compose
        (``drop_ids``) cannot, it is the new user right away and could not write any more; and
        Jellyfin forgets its database. For those (of the ones ``args`` names, else all) arr does
        it. The same for what a service wrote when arr still ran it as root (``was_root``)."""
        state = self.home.load_state()
        named = [a for a in args if not a.startswith("-")] or state.services()
        chosen = [SERVICES[n] for n in state.services() if n in named]
        names = [svc.name for svc in chosen if svc.drop_ids or svc.keeps_owner]
        if not names or os.geteuid() != 0:
            return
        owner = owner_of(self.home.env())
        root = self.home.config_root
        wrong = {
            name: [
                folder
                for folder in config_folders(name, root)
                if files.wrong_owner(folder, owner, SERVICES[name].was_root)
            ]
            for name in names
        }
        if not any(wrong.values()):
            return
        services = self._config().get("services") or {}

        def runs_as(name: str) -> str:
            service = services.get(name) or {}
            numbers = service.get("environment") or {}
            return service.get("user") or f"{numbers.get('PUID')}:{numbers.get('PGID')}"

        # Another user in compose.custom.yaml is the choice of the person.
        moving = [n for n in names if wrong[n] and runs_as(n) == f"{owner[0]}:{owner[1]}"]
        if moving:
            self.compose("stop", *moving, capture=capture)
        for name in moving:
            for folder in wrong[name]:
                files.hand_over(folder, owner, SERVICES[name].was_root)

    def _renew_cut_off(self, args: Tuple[str, ...]) -> None:
        """A container that could not start once, because its port was in use for example, has lost
        its network for good. The next time Docker (seen with 29.1) starts it without any, and says
        that all is well. So such a one (of the ones ``args`` names, else all) is made anew."""
        named = [a for a in args if not a.startswith("-")]
        known = [*self.home.load_state().services(), *self.home.custom_services()]
        label = '{{index .Config.Labels "com.docker.compose.service"}}'
        form = label + "|{{len .NetworkSettings.Networks}}|{{.HostConfig.NetworkMode}}"
        try:
            found = self.project_containers()
            text = self._read(["docker", "inspect", "--format", form, *found]) if found else ""
        except UserError:
            return  # the command that comes now will say it, too
        lost = []
        for line in text.splitlines():
            name, networks, mode = (line.split("|") + ["", ""])[:3]
            # In the network of another container (gluetun) it never has one of its own.
            if networks == "0" and not mode.startswith("container:") and name in (named or known):
                lost.append(name)
        if lost:
            again = ["up", "--no-start", "--no-deps", "--force-recreate", *lost]
            subprocess.run(
                [*self.base(), *again], capture_output=True, check=False, cwd=str(self.home.path)
            )

    @staticmethod
    def _network_exists() -> bool:
        result = subprocess.run(
            ["docker", "network", "inspect", NETWORK], capture_output=True, check=False
        )
        return result.returncode == 0

    def _stream(self, cmd: List[str], args: Tuple[str, ...], check: bool) -> str:
        """``compose`` with the output going to the sink as it comes. Compose prints plain lines
        (``Image … Pulling``, ``Container … Started``) when it is not on a terminal, and that is
        what the screen counts to tell how far it is."""
        sink = self.sink
        assert sink is not None
        sink.begin(list(args))
        tail: Deque[str] = deque(maxlen=8)
        try:
            process = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", cwd=str(self.home.path),
            )  # fmt: skip
        except OSError as error:
            raise UserError(
                f"`docker compose {' '.join(args)}` ließ sich nicht starten: {error}"
            ) from None
        assert process.stdout is not None
        with process.stdout:
            for raw in process.stdout:
                for part in re.split(r"[\r\n]+", raw):
                    text = part.rstrip()
                    if text:
                        tail.append(text)
                        sink.line(text)
        code = process.wait()
        sink.end(code == 0)
        if check and code != 0:
            detail = "\n".join(tail)
            raise UserError(
                f"`docker compose {' '.join(args)}` ist fehlgeschlagen (Code {code})."
                + (f"\n{detail}" if detail else "")
            )
        return ""

    def sharing_network(self, name: str) -> List[str]:
        """The services that live in the network of the container ``name`` (``network_mode:
        "service:gluetun"``), the person's own ones too. Empty if compose cannot say."""
        services = self._config().get("services") or {}
        modes = (f"service:{name}", f"container:{name}")
        return [n for n, service in services.items() if service.get("network_mode") in modes]

    def _config(self) -> Dict[str, Any]:
        """What compose makes of all files together; empty if it cannot read them."""
        out = self.compose("config", "--format", "json", capture=True, check=False)
        try:
            return dict(json.loads(out))
        except ValueError:
            return {}

    def without_and_with_own(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """What compose makes of the file of arr alone, and of it together with
        ``compose.custom.yaml``. ``UserError`` if it cannot read them."""
        both = []
        for command in (self._base(), self._with_own()):
            out = self._read([*command, "config", "--format", "json"])
            try:
                both.append(dict(json.loads(out)))
            except ValueError:
                raise UserError("Docker Compose sagt nicht, was in den Dateien steht.") from None
        return both[0], both[1]

    def mounts(self, names: List[str]) -> List[Tuple[str, str]]:
        """What these services mount: ``("bind", "/srv/x")`` and ``("volume", "arr_data")``."""
        config = self._config()
        services, volumes = config.get("services") or {}, config.get("volumes") or {}
        found: List[Tuple[str, str]] = []
        for name in names:
            for mount in (services.get(name) or {}).get("volumes") or []:
                kind, source = mount.get("type", ""), mount.get("source", "")
                if kind == "volume" and source:
                    source = (volumes.get(source) or {}).get("name") or source
                if kind in ("bind", "volume") and source and (kind, source) not in found:
                    found.append((kind, source))
        return found

    def devices(self) -> List[Tuple[str, str]]:
        """The devices of this server that services want: ``("jellyfin", "/dev/dri")``."""
        found = []
        for name, service in (self._config().get("services") or {}).items():
            for device in service.get("devices") or []:
                source = device.get("source", "") if isinstance(device, dict) else str(device)
                path = source.split(":", 1)[0]
                if path.startswith("/"):
                    found.append((name, path))
        return found

    def gateways(self) -> List[str]:
        """The addresses this server has in docker's networks (empty if docker does not say)."""
        try:
            names = self._read(["docker", "network", "ls", "--quiet"]).split()
            form = "{{range .IPAM.Config}}{{.Gateway}} {{end}}"
            command = ["docker", "network", "inspect", "--format", form, *names]
            return self._read(command).split() if names else []
        except UserError:
            return []

    def other_networks(self) -> List[Tuple[str, str]]:
        """The networks of this server that do not belong to arr: ``("other_default",
        "172.18.0.0/16")``. Empty if docker does not say."""
        form = '{{.Name}}|{{index .Labels "com.docker.compose.project"}}|{{range .IPAM.Config}}'
        try:
            names = self._read(["docker", "network", "ls", "--quiet"]).split()
            command = ["docker", "network", "inspect", "--format", form + "{{.Subnet}} {{end}}"]
            lines = self._read([*command, *names]).splitlines() if names else []
        except UserError:
            return []
        found = [line.split("|") for line in lines if line.count("|") == 2]
        return [(name, net) for name, project, nets in found if project != PROJECT
                for net in nets.split()]  # fmt: skip

    def down(self) -> None:
        """Remove the containers and the network. If the files of arr are broken, compose still
        finds them by the name of the project (from a folder without a compose file)."""
        try:
            self.compose("down")
        except UserError:
            done = subprocess.run(
                ["docker", "compose", "--project-name", PROJECT, "down"], check=False, cwd="/"
            )
            if done.returncode != 0:
                raise

    def validate(self) -> Optional[str]:
        """``docker compose config`` on the generated files: None if fine, else the error."""
        cmd = self.base() + ["config", "--quiet"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return None if result.returncode == 0 else (result.stderr or "").strip()

    # --- containers -------------------------------------------------------------------------

    def logs(self, container: str, tail: int = 400) -> str:
        result = subprocess.run(
            ["docker", "logs", "--tail", str(tail), container],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        return (result.stdout or "") + (result.stderr or "")

    def running(self) -> List[str]:
        """Names of the containers of this project that are running."""
        out = self.compose("ps", "--format", "{{.Name}}", "--status", "running", capture=True)
        return [line.strip() for line in out.splitlines() if line.strip()]

    def running_services(self) -> List[str]:
        """The services of this project that run now, the person's own ones too."""
        out = self.compose("ps", "--services", "--status", "running", capture=True)
        return [line.strip() for line in out.splitlines() if line.strip()]

    def ps_text(self) -> str:
        """One line per container of this project, stopped ones too:
        ``service|state|status|container`` (state and status as ``docker ps`` prints them:
        ``exited|Exited (0) 2 hours ago``, ``running|Up 3 hours (healthy)``). An own service
        without a ``container_name`` runs as ``arr-<service>-1``. Raises ``UserError`` if docker
        does not answer."""
        service = '{{.Label "com.docker.compose.service"}}'
        return self._read(
            ["docker", "ps", "--all", "--filter", f"label=com.docker.compose.project={PROJECT}",
             "--format", service + "|{{.State}}|{{.Status}}|{{.Names}}"],
        )  # fmt: skip

    def stats_text(self) -> str:
        """One line per running container (all projects): ``name|cpu|memory`` as ``docker stats``
        prints them. It samples for about a second, so it is slow: ask from a thread."""
        return self._read(
            ["docker", "stats", "--no-stream",
             "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}"],
        )  # fmt: skip

    @staticmethod
    def _read(command: List[str]) -> str:
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, check=False, timeout=30
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise UserError(f"Docker antwortet nicht ({error.__class__.__name__}).") from None
        if result.returncode != 0:
            detail = (result.stderr or "").strip().splitlines()
            raise UserError(
                f"Docker: {detail[-1] if detail else 'Fehler ' + str(result.returncode)}"
            )
        return result.stdout

    def container_state(self, name: str) -> Optional[Tuple[str, str]]:
        """``(state, health)`` of a container, for example ``("running", "healthy")``; the
        health is empty if the image has no check. ``None`` if there is no such container."""
        result = subprocess.run(
            [
                "docker", "inspect", "--format",
                "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}", name,
            ],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        if result.returncode != 0:
            return None
        state, _, health = result.stdout.strip().partition("|")
        return state, health

    def container_env(self, name: str) -> Dict[str, str]:
        """The environment a container really runs with (empty if there is none)."""
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{json .Config.Env}}", name],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        if result.returncode != 0:
            return {}
        try:
            items = json.loads(result.stdout)
        except ValueError:
            return {}
        values: Dict[str, str] = {}
        for item in items or []:
            key, _, value = str(item).partition("=")
            values[key] = value
        return values

    def project_containers(self, running: bool = False, form: str = "{{.ID}}") -> List[str]:
        """The ids of the containers of arr, also when its files are broken."""
        return self._read(
            ["docker", "ps", "--format", form, *([] if running else ["--all"]),
             "--filter", f"label=com.docker.compose.project={PROJECT}"]
        ).split()  # fmt: skip

    def halt(self, seconds: int = 20) -> None:
        """Stop everything of arr, whatever its files say, and do not leave before it is so: what
        does not stop in time is killed."""
        for command in (["stop", "-t", str(seconds)], ["kill"]):
            found = self.project_containers(running=True)
            if not found:
                return
            with contextlib.suppress(subprocess.TimeoutExpired):
                subprocess.run(["docker", *command, *found], capture_output=True, check=False,
                               timeout=seconds + 20)  # fmt: skip
        left = self.project_containers(running=True, form="{{.Names}}")
        if left:
            raise UserError(f"Lässt sich nicht anhalten: {', '.join(sorted(left))}.")

    def images(self) -> Dict[str, str]:
        """The images the containers of arr really run: ``name: name@sha256:…``. Empty text for one
        that was built here, it has no such address."""
        containers = self.project_containers()
        if not containers:
            return {}
        form = "{{.Config.Image}} {{.Image}}"
        out = self._read(["docker", "inspect", "--format", form, *containers])
        used = dict(line.split() for line in out.splitlines() if len(line.split()) == 2)
        return {name: self.digest_of(image) for name, image in used.items()}

    def digest_of(self, image: str) -> Optional[str]:
        """The address of exactly this image in a registry: ``""`` if it has none, ``None`` if there
        is no such image here."""
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        if result.returncode != 0:
            return None
        found = json.loads(result.stdout or "null") or []
        return str(found[0]) if found else ""

    def bring_image(self, name: str, address: str) -> None:
        """The image ``name`` as another server has it: exactly the one behind ``address``."""
        for command in (["pull", "--quiet", address or name], ["tag", address, name]):
            if not address and command[0] == "tag":
                return
            done = subprocess.run(["docker", *command], capture_output=True, text=True, check=False)
            if done.returncode != 0:
                lines = (done.stderr or "").strip().splitlines()
                raise UserError(f"Image {name}: {lines[-1] if lines else 'ging nicht'}")

    def drop_image(self, image: str) -> bool:
        """Remove an image: ``name:tag``, or the ``name@sha256:…`` of one that lost its name to a
        newer one. ``False`` if a container still has it."""
        digest = image.partition("@")[2]
        for what in filter(None, (image, digest)):  # it depends on how Docker keeps its images
            shown = subprocess.run(
                ["docker", "image", "inspect", "--format", "{{json .RepoTags}}", what],
                capture_output=True, text=True, check=False,
            )  # fmt: skip
            if shown.returncode != 0:
                continue
            if digest and [
                tag for tag in json.loads(shown.stdout or "null") or [] if "@" not in tag
            ]:
                return True  # somebody wants it under another name
            command = ["docker", "image", "rm", what]
            done = subprocess.run(command, capture_output=True, text=True, check=False)
            return done.returncode == 0
        return True  # it is gone already

    def exec(self, container: str, *command: str) -> str:
        result = subprocess.run(
            ["docker", "exec", container, *command],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        return (result.stdout or "").strip()

    def restarts(self, name: str) -> int:
        """How often Docker had to start this container again since it was made."""
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{.RestartCount}}", name],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        text = result.stdout.strip()
        return int(text) if result.returncode == 0 and text.isdigit() else 0

    def service_image(self, name: str) -> str:
        """The image compose takes for a service, with all files and ``.env`` read; empty if it
        cannot say."""
        service = (self._config().get("services") or {}).get(name) or {}
        return str(service.get("image") or "")

    def pull(self, image: str) -> str:
        """Load an image. "" if it is there now, else what Docker says."""
        result = subprocess.run(
            ["docker", "pull", "--quiet", image], capture_output=True, text=True, check=False
        )
        if result.returncode == 0:
            return ""
        return (result.stderr or "").strip() or f"docker pull Code {result.returncode}"

    def image_absent(self, image: str) -> bool:
        """True if the registry says that it has no such image (yet)."""
        result = subprocess.run(
            ["docker", "manifest", "inspect", image], capture_output=True, text=True, check=False
        )
        text = (result.stderr or "").lower()
        return result.returncode != 0 and any(
            words in text for words in ("manifest unknown", "no such manifest")
        )

    def pull_denied(self, image: str) -> bool:
        """True if the registry refuses this image: an outdated login, or it is not public."""
        result = subprocess.run(
            ["docker", "manifest", "inspect", image], capture_output=True, text=True, check=False
        )
        text = (result.stderr or "").lower()
        return result.returncode != 0 and any(
            word in text for word in ("unauthorized", "denied", "authentication")
        )


def _binds_of(config: Dict[str, Any]) -> Dict[str, List[Tuple[str, str]]]:
    """From what ``compose config`` says (it writes ``$$`` for a ``$``). A volume can be a folder of
    this server, too (``driver_opts`` with ``o: bind``)."""
    volumes = config.get("volumes") or {}
    found: Dict[str, List[Tuple[str, str]]] = {}
    for name, service in (config.get("services") or {}).items():
        found[name] = []
        for mount in service.get("volumes") or []:
            kind, source = mount.get("type", ""), mount.get("source", "")
            if kind == "volume":
                how = (volumes.get(source) or {}).get("driver_opts") or {}
                source = how.get("device", "") if "bind" in how.get("o", "").split(",") else ""
            if kind in ("bind", "volume") and source:
                target = mount.get("target", "")
                found[name].append((source.replace("$$", "$"), target.replace("$$", "$")))
    return found
