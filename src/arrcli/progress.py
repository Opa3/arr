"""A change that runs in the background while the screen stays up (``arr`` without a command).

Adding or removing packages is ``arr add`` / ``arr remove``: they write files, pull images, start
containers and sometimes ask something (the VPN provider, a domain, the login for ghcr.io). Here
they run in a thread with two stand-ins, so that nothing is printed over the screen:

* ``TuiConsole`` takes what the command says (lines for the log) and hands what it asks to the
  screen, which asks the person and gives the answer back.
* ``Run`` is the ``Sink`` of the docker object: it reads the lines ``docker compose`` prints and
  counts them, so the screen can show *Images laden 2 von 5*.

No curses in here: ``tui.py`` draws it, the tests read it.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from arrcli.ui import Console, UserError

# --- what docker compose says ---------------------------------------------------------------------

STATUS = (
    "Pulling|Pulled|Creating|Created|Recreate|Recreated|Starting|Started|Running|Healthy|"
    "Stopping|Stopped|Removing|Removed|Restarting|Restarted"
)
EVENT = re.compile(rf"^\W*(?:(Image|Container|Network|Volume|Service)\s+)?(\S+)\s+({STATUS})\s*$")
"""``Image ghcr.io/x/y:latest Pulled``, ``Container sonarr Started``; older versions print the
service name alone (`` ⠿ sonarr Pulled``), with a spinner in front."""

DONE: Dict[str, Tuple[str, ...]] = {
    "pull": ("Pulled",),
    "up": ("Started", "Running", "Healthy"),
    "stop": ("Stopped",),
    "rm": ("Removed",),
    "restart": ("Started", "Restarted"),
    "down": ("Stopped", "Removed"),
}
"""Which word ends a thing, per ``docker compose`` command: a container that is ``Created`` is not
yet started."""

KINDS: Dict[str, Tuple[str, ...]] = {
    "pull": ("Image", "Service", ""),
    "up": ("Container", ""),
    "stop": ("Container", ""),
    "rm": ("Container", ""),
    "restart": ("Container", ""),
    "down": ("Container", ""),
}
"""What is counted per command (``up`` also prints the network, which is not a service)."""

TITLES = {
    "pull": "Images laden",
    "up": "Dienste starten",
    "stop": "Dienste anhalten",
    "rm": "Container entfernen",
    "restart": "Dienst neu starten",
    "exec": "Proxy neu laden",
    "down": "Dienste abbauen",
}

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


@dataclass
class Step:
    """One part of the change, with how far it is. ``total`` is 0 while nothing is known."""

    title: str
    command: str = ""
    state: str = "running"  # running, done, failed
    things: Dict[str, bool] = field(default_factory=dict)  # name -> done

    @property
    def total(self) -> int:
        return len(self.things)

    @property
    def done(self) -> int:
        return sum(1 for finished in self.things.values() if finished)

    def see(self, kind: str, name: str, status: str) -> None:
        """One event of docker: count the thing if this command counts it."""
        if self.command not in DONE or kind not in KINDS[self.command]:
            return
        self.things[name] = self.things.get(name, False) or status in DONE[self.command]


@dataclass
class Question:
    """Something the command asked; the screen answers it. ``kind`` is ``ask`` (a line of text),
    ``confirm`` (yes or no) or ``many`` (several of ``options``)."""

    kind: str
    text: str
    default: Any = ""
    secret: bool = False
    options: List[Tuple[str, str, str]] = field(default_factory=list)
    answer: Any = None
    cancelled: bool = False
    event: threading.Event = field(default_factory=threading.Event)

    @property
    def open(self) -> bool:
        return not self.event.is_set()


class Run:
    """What a change in the background is doing: the log, the steps, the open question."""

    def __init__(self) -> None:
        self.lines: List[Tuple[str, str]] = []
        """``(kind, text)`` for every line: say, head, ok, warn, fail, dim, docker."""
        self.steps: List[Step] = [Step("Vorbereiten")]
        self.question: Optional[Question] = None
        self.stopped = False
        self.finished = False

    # --- the log -------------------------------------------------------------------------------

    def log(self, kind: str, text: str) -> None:
        for line in text.splitlines() or [""]:
            self.lines.append((kind, line))

    # --- the docker side (a ``Sink``) ----------------------------------------------------------

    def begin(self, args: List[str]) -> None:
        command = args[0] if args else ""
        self._close("done")
        self.steps.append(Step(TITLES.get(command, f"docker compose {command}".strip()), command))

    def line(self, text: str) -> None:
        text = _ANSI.sub("", text).rstrip()
        if not text:
            return
        self.lines.append(("docker", text))
        found = EVENT.match(text)
        if found and self.steps:
            kind, name, status = found.group(1) or "", found.group(2), found.group(3)
            self.steps[-1].see(kind, name, status)

    def end(self, ok: bool) -> None:
        self._close("done" if ok else "failed")

    # --- the end -------------------------------------------------------------------------------

    def _close(self, state: str) -> None:
        """The running step is over. One that went well has everything done, whatever lines
        docker printed for it."""
        if self.steps and self.steps[-1].state == "running":
            step = self.steps[-1]
            step.state = state
            if state == "done":
                step.things = dict.fromkeys(step.things, True)

    def finish(self, ok: bool, text: str) -> None:
        self._close("done" if ok else "failed")
        if not ok and text:
            self.log("fail", text)
        self.finished = True

    # --- questions to the person ---------------------------------------------------------------

    def ask(self, question: Question) -> Any:
        """Called from the thread of the command: wait until the screen has the answer."""
        self.question = question
        while not question.event.wait(0.2):
            if self.stopped:
                question.cancelled = True
                break
        self.question = None
        if question.cancelled:
            raise UserError("Abgebrochen.")
        return question.answer

    def waiting(self) -> Optional[Question]:
        """The question the screen has to answer now, if any."""
        question = self.question
        return question if question is not None and question.open else None

    def answer(self, question: Question, value: Any) -> None:
        question.answer = value
        question.event.set()

    def cancel(self, question: Question) -> None:
        question.cancelled = True
        question.event.set()

    def stop(self) -> None:
        """The person leaves (Ctrl+C): a command that waits for an answer gives up."""
        self.stopped = True


class TuiConsole(Console):
    """The console of a command that runs inside the screen."""

    def __init__(self, run: Run) -> None:
        super().__init__(assume_yes=False, interactive=True)
        self.run = run

    def say(self, text: str = "") -> None:
        self.run.log("say", text)

    def head(self, text: str) -> None:
        self.run.log("head", text)

    def ok(self, text: str) -> None:
        self.run.log("ok", text)

    def warn(self, text: str) -> None:
        self.run.log("warn", text)

    def fail(self, text: str) -> None:
        self.run.log("fail", text)

    def dim(self, text: str) -> None:
        self.run.log("dim", text)

    def ask(self, question: str, default: str = "", secret: bool = False) -> str:
        answer = self.run.ask(Question("ask", question, default, secret))
        return str(answer).strip() or default

    def confirm(self, question: str, default: bool = True) -> bool:
        return bool(self.run.ask(Question("confirm", question, default)))

    def choose_many(self, question: str, options: List[tuple], defaults: List[str]) -> List[str]:
        return list(self.run.ask(Question("many", question, list(defaults), options=list(options))))
