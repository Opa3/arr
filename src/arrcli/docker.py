"""Everything that runs ``docker``. One class, so tests can replace it as a whole."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections import deque
from typing import Deque, Dict, List, Optional, Protocol, Tuple

from arrcli import nas
from arrcli.compose import PROJECT
from arrcli.config import Home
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

    def base(self) -> List[str]:
        cmd = [
            "docker", "compose",
            "--project-directory", str(self.home.path),
            "-f", str(self.home.compose_file),
        ]  # fmt: skip
        if self.home.custom_file.exists():
            cmd += ["-f", str(self.home.custom_file)]
        return cmd

    STARTING = ("up", "start", "restart", "create", "run")
    """The compose commands that make containers run: not while the NAS is missing."""

    def compose(self, *args: str, capture: bool = False, check: bool = True) -> str:
        """Run ``docker compose …``. With ``capture`` the output is returned, else it is shown
        (or, with a ``sink``, handed to it line by line)."""
        if args and args[0] in self.STARTING:
            nas.require_mounted(nas.System(), self.home.load_state().nas)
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

    def ps_text(self) -> str:
        """One line per container of this project, stopped ones too: ``name|state|status`` (what
        ``docker ps`` prints: ``exited|Exited (0) 2 hours ago``, ``running|Up 3 hours (healthy)``).
        Raises ``UserError`` if docker does not answer."""
        return self._read(
            ["docker", "ps", "--all", "--filter", f"label=com.docker.compose.project={PROJECT}",
             "--format", "{{.Names}}|{{.State}}|{{.Status}}"],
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

    def login(self, registry: str, user: str, token: str) -> str:
        """``docker login``; the token goes in through stdin, never onto a command line.
        Returns "" or the reason it failed."""
        result = subprocess.run(
            ["docker", "login", registry, "-u", user, "--password-stdin"],
            input=token, capture_output=True, text=True, check=False,
        )  # fmt: skip
        if result.returncode == 0:
            return ""
        return (result.stderr or result.stdout or "Anmeldung fehlgeschlagen").strip()[:300]

    def exec(self, container: str, *command: str) -> str:
        result = subprocess.run(
            ["docker", "exec", container, *command],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        return (result.stdout or "").strip()

    def login_needed(self, image: str) -> bool:
        """True if pulling a private image fails because there is no login."""
        result = subprocess.run(
            ["docker", "manifest", "inspect", image], capture_output=True, text=True, check=False
        )
        text = (result.stderr or "").lower()
        return result.returncode != 0 and any(
            word in text for word in ("unauthorized", "denied", "authentication")
        )
