"""The watcher of a pair as a service of systemd (``arr-pair.service``): it runs ``pairwatch.Watch``
in a loop and gives it a pair of hands (``Jobs``).

What if the watcher itself fails? The unit is started again whatever happens, and a watcher that
starts looks how old its last signature is: too old, and the first thing it does is to stop the
services. The same if it hangs: systemd misses its sign of life and ends it. And if it cannot start
any more, systemd stops the services with a line of shell (``_last_resort``).
"""

from __future__ import annotations

import contextlib
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

from arrcli import gate, pair, pairjobs, pairwatch, systemd
from arrcli.compose import PROJECT
from arrcli.config import Home
from arrcli.pair import Local
from arrcli.pairwatch import Done, Watch
from arrcli.ui import UserError

UNIT = "arr-pair.service"
LIMITS = {"stop": 150, "start": 1800, "copy": 6 * 3600, "final": 1200, "bring": 1800,
          "practice": 6 * 3600, "mount": 240}  # fmt: skip
"""A job that takes longer than this (seconds) hangs. The first copy may bring many GB of pictures
to a slow NAS, and it begins anew if it is cut off."""
RESULT = "job.json"
LOG = "job.log"
OURS = ("NOTIFY_SOCKET", "WATCHDOG_PID", "WATCHDOG_USEC")
"""With these systemd talks to the watcher, and to nobody it starts."""
EVENTS = "events.json"
"""The last messages, for ``arr pair status``."""


# --- jobs --------------------------------------------------------------------------------------


class Jobs:
    """``pairwatch.Work``: one process at a time."""

    def __init__(self, home: Home) -> None:
        self.home = home
        self.running = ""
        self._process: Optional[subprocess.Popen[bytes]] = None
        self._since = 0.0
        self._others: List[subprocess.Popen[bytes]] = []
        """Killed ones and messages: nobody waits for them, but they are to be buried."""

    def _launch(self, *args: str, output: Any) -> subprocess.Popen[bytes]:
        env = {name: value for name, value in os.environ.items() if name not in OURS}
        return subprocess.Popen(
            [sys.executable, str(systemd.program()), "--home", str(self.home.path), "--yes",
             "pair", "job", *args],
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, env=env,
            start_new_session=True,
        )  # fmt: skip

    def start(self, name: str, *args: str) -> None:
        assert not self.running, f"{name}: {self.running} runs"
        (gate.run_folder() / RESULT).unlink(missing_ok=True)
        with open(gate.run_folder() / LOG, "wb") as log:
            self._process = self._launch(name, *args, output=log)
        self.running, self._since = name, pair.clock()

    def finished(self) -> Optional[Done]:
        self._others = [one for one in self._others if one.poll() is None]
        if not self._process:
            return None
        name, code = self.running, self._process.poll()
        if code is None:
            if pair.clock() - self._since < LIMITS[name]:
                return None
            self.kill()
            return Done(name, False, "Das hat zu lange gedauert und wurde abgebrochen.")
        self.running, self._process = "", None
        lines = self._lines()
        for line in lines:
            print(f"  {name}: {line}", flush=True)
        result = pair.load_json(gate.run_folder() / RESULT)
        if code == 0 and result.get("ok"):
            return Done(name, True, str(result["text"]))
        last = lines[-1] if lines else f"Code {code}"
        return Done(name, False, str(result.get("text") or last))

    @staticmethod
    def _lines() -> List[str]:
        with contextlib.suppress(OSError):
            text = (gate.run_folder() / LOG).read_text(encoding="utf-8", errors="replace")
            return [line for line in text.splitlines() if line.strip()][-200:]
        return []

    def kill(self) -> None:
        if self._process:
            with contextlib.suppress(OSError):
                os.killpg(self._process.pid, signal.SIGKILL)
            self._others.append(self._process)
        self.running, self._process = "", None

    def tell(self, title: str, text: str) -> None:
        print(f"{title}. {text}", flush=True)
        local = Local(self.home)
        events = [*local.load(EVENTS).get("events", []), [time.time(), title, text]]
        with contextlib.suppress(OSError):
            local.save(EVENTS, {"events": events[-20:]})
        if self.home.env().get("ARR_NOTIFY_URL"):
            self._others.append(self._launch("tell", title, text, output=None))


def answer(ok: bool, text: str) -> None:
    """What a job has to say in the end (``arr pair job``)."""
    pair.save_json(gate.run_folder() / RESULT, {"ok": ok, "text": text})


# --- the loop ------------------------------------------------------------------------------------


def notify(text: str) -> None:
    """Tell systemd something (``sd_notify``)."""
    address = os.environ.get("NOTIFY_SOCKET", "")
    if not address:
        return
    with (
        contextlib.suppress(OSError),
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as to,
    ):
        to.sendto(text.encode(), "\0" + address[1:] if address.startswith("@") else address)


WORDS = {pairwatch.ACTIVE: "aktiv", pairwatch.STANDBY: "bereit", pairwatch.OFF: "wartet"}


class Loop:
    def __init__(self, home: Home) -> None:
        self.home = home
        self.asked = ""
        signal.signal(signal.SIGTERM, self._ask)
        signal.signal(signal.SIGINT, self._ask)
        signal.signal(signal.SIGHUP, self._ask)
        self.jobs = Jobs(home)
        self.watch = self._watch()

    def _ask(self, number: int, _frame: Any) -> None:
        self.asked = "again" if number == signal.SIGHUP and self.asked != "leave" else "leave"

    def _watch(self) -> Watch:
        local = Local(self.home)
        member = local.member()
        gate.run_folder().mkdir(parents=True, exist_ok=True)
        return Watch(member, local, pairjobs.box_of(member), self.jobs, say=_say)

    def run(self) -> None:
        notify("READY=1")
        while not self.asked:
            self.round()
            notify(f"WATCHDOG=1\nSTATUS={WORDS[self.watch.role]} {self.watch.trouble}".strip())
            time.sleep(pairwatch.TICK)
        if self.asked == "again":  # `arr self-update` brought new code: the services go on
            _say("Der Wächter startet mit dem neuen arr noch einmal.")
            self.jobs.kill()
            os.execv(sys.executable, [sys.executable, *sys.argv])
        self.leave()

    def round(self) -> None:
        """One mistake in here must not leave the services without a watcher."""
        try:
            self.watch.tick()
        except Exception:
            traceback.print_exc()
            if self.watch.role == pairwatch.ACTIVE and self.watch.too_late():
                self.watch.leave()

    def leave(self) -> None:
        """Without a watcher no service may run."""
        active = self.watch.role == pairwatch.ACTIVE
        _say("Der Wächter hört auf." + (" Die Dienste halten an." if active else ""))
        self.watch.leave()
        deadline = pair.clock() + 100
        while pair.clock() < deadline:
            notify("WATCHDOG=1\nSTATUS=hält die Dienste an")
            done = self.jobs.finished()
            if done and done.ok:
                break
            if done:
                _say(done.text)
                self.jobs.start("stop")
            time.sleep(0.5)
        pair.status_file().unlink(missing_ok=True)


def _say(text: str) -> None:
    print(text, flush=True)


# --- systemd -------------------------------------------------------------------------------------


def unit_file() -> Path:
    return systemd.Watch().folder / UNIT


def _last_resort() -> str:
    """Whenever the watcher has ended, for whatever reason, and without a line of arr or Python: if
    the last signature is too old, no service may run. Else a watcher that cannot start (arr is
    broken after an update of itself) would leave them running, and the other server takes over."""
    file, folder = gate.run_folder() / pairwatch.RUN_FILE, gate.gate()
    age = f"{pairwatch.LIMIT} seconds ago"
    return "; ".join([
        f'[ -z "$(find {shlex.quote(str(file))} -newermt "{age}" 2>/dev/null)" ] || exit 0',
        f"rmdir {shlex.quote(str(folder))} 2>/dev/null",
        f"docker ps --quiet --filter label=com.docker.compose.project={PROJECT} "
        "| xargs --no-run-if-empty docker stop -t 20",
    ])  # fmt: skip


def unit_text(home: Home) -> str:
    parts = (sys.executable, systemd.program(), "--home", home.path)
    command = " ".join(systemd.quoted(part) for part in parts)
    return "\n".join([
        "# Written by arr (arr pair), removed by `arr pair leave`.",
        "[Unit]",
        "Description=arr: watcher of a pair of servers",
        "Wants=network-online.target",
        "# After docker also means: when the server shuts down, this one goes first and stops the",
        "# services while docker still can.",
        "After=network-online.target remote-fs.target docker.service",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "Type=notify",
        f"ExecStart={command} pair watch",
        "ExecReload=/bin/kill -HUP $MAINPID",
        f"ExecStopPost=/bin/sh -c {systemd.quoted(_last_resort())}",
        "Restart=always",
        "RestartSec=5",
        "# It gives a sign every few seconds. Whoever hangs cannot stop the services in time.",
        "WatchdogSec=60",
        "TimeoutStopSec=120",
        "Environment=HOME=/root",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ])  # fmt: skip


def available() -> bool:
    return systemd.Watch.available()


def _systemctl(*args: str) -> str:
    """Empty, or what went wrong."""
    done = systemd.Watch._systemctl(*args)
    if done.returncode == 0:
        return ""
    return (done.stderr or "").strip() or f"systemctl {args[0]}: Code {done.returncode}"


def switch_on(home: Home) -> None:
    file = unit_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(unit_text(home), encoding="utf-8")
    file.chmod(0o644)
    for args in (("daemon-reload",), ("enable", UNIT), ("restart", UNIT)):
        problem = _systemctl(*args)
        if problem:
            raise UserError(f"systemd nimmt den Wächter nicht an: {problem}")


def switch_off() -> None:
    """End the watcher. It stops the services of this server before it goes."""
    file = unit_file()
    if not file.exists():
        return
    problem = _systemctl("disable", "--now", UNIT)
    if problem:
        raise UserError(f"Der Wächter lässt sich nicht beenden: {problem}")
    file.unlink()
    _systemctl("daemon-reload")


def new_code() -> None:
    """After ``arr self-update``. A watcher that runs is better than a newer one that does not."""
    if unit_file().exists() and available():
        source = str(Path(__file__).resolve().parents[1])
        code = f"import sys; sys.path.insert(0, {source!r}); import arrcli.paircli"
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=False, cwd="/"
        )
        if done.returncode != 0:
            last = (done.stderr.strip().splitlines() or ["?"])[-1]
            raise UserError(
                f"Das neue arr startet nicht ({last}). Die Dienste laufen weiter, aber der Wächter "
                "von arr pair kann bis zur nächsten Korrektur keine Kopien machen."
            )
        problem = _systemctl("reload-or-restart", UNIT)
        if problem:
            raise UserError(f"Der Wächter von arr pair läuft noch mit dem alten arr: {problem}")


def events(local: Local) -> List[List[Any]]:
    data: Dict[str, Any] = local.load(EVENTS)
    return list(data.get("events", []))
