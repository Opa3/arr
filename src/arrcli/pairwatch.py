"""The watcher of a pair: it runs on both servers all the time and decides who runs the services.

**The lead.** Who has it signs ``lease`` on the NAS anew every ``BEAT`` seconds. The other server
looks at it, by its own clock: nobody has to agree on the time. If it did not change for
``PATIENCE`` and the NAS could be read all the while, the other server takes the lead. To take it
means to make the file ``claim-<term>``, and the NAS lets only one of them make it.

**Letting go.** If the server that has the lead cannot sign for ``LIMIT``, it must assume that the
other one is about to take over, and stops its services. ``LIMIT`` and the time to stop are well
below ``PATIENCE``, so the services never run twice. If the NAS itself is gone, both stand still,
and the one that had the lead goes on when it is back.

**Nothing by itself.** Docker cannot start the containers without the gate (``gate.py``), and only
this file opens it.

The work that takes time (stop, start, copy, bring in) is done by processes of their own
(``pairjobs.py``), one at a time, so that nothing holds up the next signature. ``Watch`` only
decides, and gets everything it touches handed in, so that the tests can play both servers.
"""

from __future__ import annotations

import contextlib
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, NamedTuple, Optional, Protocol

from arrcli import __version__, gate, pair, paircopy
from arrcli.pair import HELD, LEASE, RELEASED, WISH, Box, BoxError, Local, Member, Seal

TICK = 2
BEAT = 30
"""Seconds between two signatures of the lead."""
LOOK = 10
"""How often the other server looks."""
RETRY = 5
LIMIT = 90
"""Without a signature for this long the services are stopped."""
PATIENCE = 180
"""Without a new signature for this long the other server takes over."""
COPY = 300
PRACTICE = 3600
"""How often the other server brings a copy in, long before it needs it: then the takeover has
little left to do, and what does not work shows up early."""
FRESH = 120
"""A server that wrote within this time is there."""
SILENT = 600
MOUNT = 60
"""How often the NAS is mounted again while it is away."""

ACTIVE, STANDBY, OFF = "active", "standby", "off"
"""``OFF``: this server does not know yet if it may, or has just lost the NAS."""
BRINGING, STARTING, RUNNING, HANDING = "bringing", "starting", "running", "handing"
"""What an active server is busy with."""

LEAD_FILE = "lead.json"
RUN_FILE = "watch.json"


class Done(NamedTuple):
    name: str
    ok: bool
    text: str


class Work(Protocol):
    """Runs one job at a time (``pairjobs.py``)."""

    running: str
    """Its name, empty if there is none."""

    def start(self, name: str, *args: str) -> None: ...

    def finished(self) -> Optional[Done]:
        """The job that ended since the last question."""

    def kill(self) -> None:
        """End the job that runs now."""

    def tell(self, title: str, text: str) -> None:
        """A message to the person, if they want any."""


class Peer:
    """What is known of the other server."""

    def __init__(self) -> None:
        self.file = ""
        self.raw: Optional[bytes] = None
        self.record: Dict[str, Any] = {}
        self.seen: Optional[float] = None
        """When it last wrote something new."""

    def take(self, raw: Optional[bytes], seal: Seal, now: float) -> None:
        if raw == self.raw:
            return
        record = seal.read(self.file, raw)
        if record:
            # What was there when we came may be a day old: only a change says that it is alive.
            self.seen = now if self.raw is not None else self.seen
            self.raw, self.record = raw, record

    def fresh(self, now: float) -> bool:
        return self.seen is not None and now - self.seen < FRESH


class Watch:
    def __init__(
        self,
        member: Member,
        local: Local,
        box: Box,
        work: Work,
        address: str = "",
        clock: Callable[[], float] = pair.clock,
        say: Callable[[str], None] = print,
    ) -> None:
        self.member, self.local, self.box, self.work = member, local, box, work
        self.address, self.clock, self.say = address, clock, say
        self.seal = member.seal
        now = clock()
        self.role = OFF
        self.phase = ""
        self.term = int(local.load(LEAD_FILE).get("term", 0))
        """The highest term this server knows of; its own one while it is active."""
        self.lease: Optional[Dict[str, Any]] = None
        self.lease_raw: Optional[bytes] = None
        self.signed = now
        """When the lead was signed the last time (when that began)."""
        self.watched: Any = None
        self.watched_since: Optional[float] = None
        """Since when the lease of the other server is as it is; ``None``: the NAS was away."""
        self.beat_number = 0
        self.next_beat = now
        self.next_copy = now
        self.next_practice = now
        self.next_try = now
        """Not before this a job that failed is tried again."""
        self.next_mount = now
        self.waited = 0
        """How often a wish to change over was seen while the other server was silent."""
        self.must_stop = False
        """The services have to be stopped. Nothing else happens here before that worked."""
        self.failures = 0
        self.not_before = now
        """Not before this the lead is taken (after a takeover that did not work)."""
        self.give_to = ""
        """The services are stopped and copied, and this server gets the lead."""
        self.newest = ""
        self.names: Dict[str, int] = {}
        self.peer = Peer()
        self.trouble = ""
        """What the NAS or the lead is about."""
        self.problem = ""
        """What the last job could not do."""
        self.problem_since: Optional[float] = None
        self.told: Dict[str, bool] = {}
        self.why = ""
        self._go_on()

    # --- start and end ----------------------------------------------------------------------

    def _go_on(self) -> None:
        """This watcher may just have been restarted while the services run."""
        before = _load_run()
        good = (
            gate.is_open()
            and before.get("term") == self.term
            and 0 <= self.clock() - float(before.get("signed", 0)) < LIMIT
        )
        if good:
            self.role, self.phase = ACTIVE, before.get("phase") or RUNNING
            if self.phase == HANDING:
                self.phase = STARTING
            self.signed = float(before["signed"])
            return
        self._stop()

    def leave(self) -> None:
        """The watcher is being ended (the server shuts down, or somebody stopped it): without it
        nobody signs, so the services may not go on."""
        self._stop()

    def _stop(self) -> None:
        """From now on nothing may start, and what runs is stopped."""
        gate.close_gate()
        self.work.kill()
        self.must_stop = True
        self.work.start("stop")

    # --- one round --------------------------------------------------------------------------

    def tick(self) -> None:
        done = self.work.finished()
        if done:
            self._finished(done)
        self._fence()  # before the beat: a server that was asleep may be too late to go on
        if self.clock() >= self.next_beat:
            self._beat()
            self._fence()
        self._next_job()
        self._look_after_peer()
        self.publish()

    def _beat(self) -> None:
        now = self.clock()
        try:
            if self.role == ACTIVE:
                self._sign(now)
            else:
                self._look(now)
        except BoxError as error:
            if self.role != ACTIVE and not self.trouble:
                self.next_mount = now  # an active one has it mounted, and waits for it
            if self.trouble != str(error):
                self.say(str(error))
            self.trouble = str(error)
            self.watched_since = None  # what was not seen cannot count as silence
            self.next_beat = self.clock() + RETRY
            return
        self.trouble = ""
        self.next_beat = now + (BEAT if self.role == ACTIVE else LOOK)
        if self.phase in (BRINGING, HANDING):
            self.next_beat = now + LOOK

    def _me(self) -> bytes:
        """The file that tells the other server how this one is."""
        self.beat_number += 1
        copy = self.local.load("copy.json")
        return self.seal.sign(pair.server_file(self.member.id), {
            "id": self.member.id, "name": self.member.name, "address": self.address,
            "arr": __version__, "role": self.role, "phase": self.phase,
            "copy": copy.get("name", ""), "made": copy.get("made", 0), "problem": self.problem,
            "beat": self.beat_number, "time": time.time(),
        })  # fmt: skip

    def _ask(self, **ask: Any) -> Dict[str, Any]:
        """One call to the NAS, with what goes along every time."""
        read = [*ask.pop("read", []), WISH, *([self.peer.file] if self.peer.file else [])]
        write = {pair.server_file(self.member.id): self._me(), **ask.pop("write", {})}
        answer = self.box.exchange(read=read, write=write, list=True, **ask)
        now = self.clock()
        self.names = answer["list"]
        others = [n for n in self.names if re.match(r"^server-[0-9a-f]{8}$", n)]
        others = [n for n in others if n != pair.server_file(self.member.id)]
        if self.peer.file in others:
            self.peer.take(answer["read"][self.peer.file], self.seal, now)
        elif others:  # a first one, or a new one in its place
            self.peer = Peer()
            self.peer.file = others[0]
            self.next_beat = now
        indexes = paircopy.newest(self.names)
        self.newest = indexes[0] if indexes else ""
        return answer

    # --- having the lead --------------------------------------------------------------------

    def _lease(self, term: int, state: str = HELD, to: str = "") -> bytes:
        return self.seal.sign(LEASE, {
            "term": term, "server": self.member.id, "name": self.member.name, "state": state,
            "to": to, "beat": self.beat_number,
        })  # fmt: skip

    def _sign(self, now: float) -> None:
        for _ in range(2):
            new = self._lease(self.term, RELEASED if self.give_to else HELD, self.give_to)
            swap = {"name": LEASE, "expect": self.lease_raw, "data": new}
            answer = self._ask(swap=swap)
            if answer["swapped"]:
                break
            found = self.seal.read(LEASE, answer["found"])
            if found and (found["term"], found["server"] != self.member.id) > (self.term, False):
                self._lost(found, answer["found"])
                return
            self.lease_raw = answer["found"]  # ours, from before a restart, or none at all
        else:
            raise BoxError("Der Marker auf dem NAS ließ sich nicht erneuern.")
        self.lease_raw, self.signed = new, now
        if self.give_to:
            self._given()
            return
        if answer["read"][WISH] is not None and self.phase == RUNNING:
            self._read_wish(answer["read"][WISH])

    def _lost(self, lease: Dict[str, Any], raw: Optional[bytes]) -> None:
        self.say(f"{lease['name']} hat übernommen. Die Dienste hier halten an.")
        self._let_go(STANDBY)
        self._see(lease, raw, self.clock())
        self.work.tell(
            f"{lease['name']} hat die Dienste",
            f"{self.member.name} hält seine an: der andere Server hat inzwischen übernommen.",
        )

    def too_late(self) -> bool:
        return self.clock() - self.signed > LIMIT

    def _fence(self) -> None:
        """Without a signature for too long the services may not go on: the other server cannot
        tell this one from a dead one, and is about to take over."""
        if self.role != ACTIVE or not self.too_late():
            return
        self.say(f"Seit {LIMIT} Sekunden kein Lebenszeichen auf dem NAS. Die Dienste halten an.")
        self._let_go(OFF)
        self.next_beat = self.clock()
        self.told["fence"] = True
        self.work.tell(
            f"Dienste auf {self.member.name} angehalten",
            "Das NAS war nicht zu erreichen. Sobald es wieder da ist, geht es von selbst weiter.",
        )

    def _let_go(self, role: str) -> None:
        self._stop()
        self.role, self.phase, self.give_to = role, "", ""
        self.watched = self.watched_since = None
        self.failures = 0

    def _read_wish(self, raw: bytes) -> None:
        wish = self.seal.read(WISH, raw)
        if wish and wish.get("term") == self.term and wish.get("to") != self.member.id:
            if self.peer.fresh(self.clock()):
                self._hand_over()
            else:  # it may have started just now: look once or twice more
                self.waited += 1
                if self.waited < 4:
                    return
                self.say("Wechseln geht nicht: der andere Server meldet sich nicht.")
        self.waited = 0
        self.box.exchange(delete=[WISH])

    def _hand_over(self) -> None:
        self.say(f"Wechsel zu {self.peer.record['name']}: Dienste anhalten, letzte Kopie machen.")
        self.phase = HANDING
        gate.close_gate()
        self.work.kill()
        self.work.start("final")

    def _given(self) -> None:
        self.say("Der andere Server ist dran.")
        self.role, self.phase, self.give_to = STANDBY, "", ""
        self.watched = self.watched_since = None
        with contextlib.suppress(BoxError):
            self.box.exchange(delete=[WISH])

    # --- not having the lead ----------------------------------------------------------------

    def _see(self, lease: Dict[str, Any], raw: Optional[bytes], now: float) -> None:
        self.lease, self.lease_raw = lease, raw
        sight = (raw, pair.highest_claim(self.names))
        if sight != self.watched or self.watched_since is None:
            self.watched, self.watched_since = sight, now
        if lease["term"] > self.term:
            self.term = lease["term"]
            self.local.save(LEAD_FILE, {"term": self.term})

    def _look(self, now: float) -> None:
        answer = self._ask(read=[LEASE])
        lease = self.seal.read(LEASE, answer["read"][LEASE])
        if lease is None:
            # Not silence: somebody deleted it, or this is another folder. Who is active writes it
            # again. Nobody takes over because something is missing.
            self.watched_since = None
            raise BoxError("Auf dem NAS fehlt der Marker, wer dran ist, oder er ist beschädigt.")
        self._see(lease, answer["read"][LEASE], now)
        mine = lease["server"] == self.member.id
        self.role = OFF if mine and lease["state"] == HELD else STANDBY
        why = self._may_take(lease, mine, now)
        if why is not None and now >= self.not_before and not self.must_stop:
            self._take(lease, mine, why, now)

    def _may_take(self, lease: Dict[str, Any], mine: bool, now: float) -> Optional[str]:
        """Why this server may take the lead, ``None`` if it may not."""
        assert self.watched_since is not None
        if pair.highest_claim(self.names) <= lease["term"]:
            if mine and lease["state"] == HELD:
                return ""
            if lease["state"] == RELEASED and lease["to"] == self.member.id:
                return "Gewechselt per Befehl"
        if now - self.watched_since >= PATIENCE:
            return f"{lease['name']} hat sich {PATIENCE // 60} Minuten nicht gemeldet"
        return None

    def _take(self, lease: Dict[str, Any], mine: bool, why: str, now: float) -> None:
        term = max(lease["term"], pair.highest_claim(self.names)) + 1
        new = self._lease(term)
        name = pair.claim_file(term)
        claim = self.seal.sign(name, {"server": self.member.id})
        old = [n for n in self.names if n.startswith("claim-") and n < pair.claim_file(term - 2)]
        answer = self.box.exchange(
            create={"name": name, "data": claim, "then": {LEASE: new}}, delete=old
        )
        if not answer["created"]:
            self.watched_since = None  # the other one was faster
            return
        self.work.kill()
        self.term, self.lease_raw, self.signed = term, new, now
        self.local.save(LEAD_FILE, {"term": term})
        self.role, self.phase = ACTIVE, STARTING if mine else BRINGING
        self.why, self.failures, self.next_try = why, 0, now
        self.say("Die Dienste laufen wieder an." if mine else f"Dieser Server übernimmt. {why}.")

    # --- jobs -------------------------------------------------------------------------------

    def _next_job(self) -> None:
        now = self.clock()
        if self.work.running or now < self.next_try:
            return
        if self.must_stop:
            self.work.start("stop")
        elif self.trouble and self.role != ACTIVE:
            if now >= self.next_mount:
                self.next_mount = now + MOUNT
                self.work.start("mount")
        elif self.role == ACTIVE and self.phase == BRINGING:
            self.work.start("bring")
        elif self.role == ACTIVE and self.phase == STARTING:
            gate.open_gate()
            self.work.start("start", *(["taken"] if self.why else []))
        elif self.role == ACTIVE and self.phase == RUNNING and now >= self.next_copy:
            self.next_copy = now + COPY
            self.work.start("copy")
        elif self.role == STANDBY and self.newest and now >= self.next_practice:
            copy = self.local.load("copy.json")
            if copy.get("name") != self.newest or self.problem:
                self.next_practice = now + PRACTICE
                self.work.start("practice")

    def _finished(self, done: Done) -> None:
        now = self.clock()
        if done.name != "mount":  # what is wrong there stands in ``trouble``
            self._note(done)
        if done.name == "mount":
            if done.ok:
                self.next_beat = now
            return
        if done.name == "stop":
            self.must_stop = not done.ok
            if self.must_stop:
                self.next_try = now + RETRY
            return
        if done.name in ("bring", "start") and self.role == ACTIVE:
            if done.ok:
                self.failures = 0
                if done.name == "bring":
                    self.phase = STARTING
                else:
                    self._runs(now, done.text)
                return
            self.failures += 1
            self.next_try = now + 30
            if self.failures == 3 and done.name == "bring":
                self.say("Übernehmen geht nicht. Dieser Server gibt wieder ab.")
                self.not_before = now + 2 * SILENT
                self.give_to = str(self.peer.record.get("id", "")) or "nobody"
                self.next_beat = now
            if self.failures == 3:
                self.work.tell(f"{self.member.name} kann nicht übernehmen", done.text)
        elif done.name == "final" and self.phase == HANDING:
            if done.ok:
                self.give_to = str(self.peer.record["id"])
            else:
                self.say("Der Wechsel ging nicht. Hier geht es weiter.")
                self.phase, self.why = STARTING, ""
            self.next_beat = now
        elif done.name == "practice" and not done.ok:
            self.next_practice = now + COPY
        elif done.name == "copy" and not done.ok:
            self.next_copy = now + 60

    def _note(self, done: Done) -> None:
        """Remember what went wrong until the same work goes well."""
        if not done.ok:
            if self.problem != done.text:
                self.say(f"{done.name}: {done.text}")
            self.problem = done.text
            self.problem_since = self.problem_since or self.clock()
        elif done.name != "stop":
            self.problem, self.problem_since = done.text, None
            self.told.pop("problem", None)

    def _runs(self, now: float, text: str) -> None:
        self.phase = RUNNING
        self.next_copy = self.next_beat = now  # the other server may know at once
        if self.why:
            self.work.tell(
                f"{self.member.name} hat übernommen",
                f"{self.why}. Alles läuft jetzt auf {self.member.name}. {text}".strip(),
            )
        elif self.told.pop("fence", False):
            self.work.tell(f"Dienste auf {self.member.name} laufen wieder", "Das NAS ist da.")
        self.why = ""

    # --- the other server -------------------------------------------------------------------

    def _look_after_peer(self) -> None:
        """Say so (once) when there is nobody left who could take over."""
        now = self.clock()
        if self.problem_since and now - self.problem_since > 1800 and not self.told.get("problem"):
            self.told["problem"] = True
            self.work.tell(f"arr auf {self.member.name}: es klemmt", self.problem)
        if self.role != ACTIVE or not self.peer.record or self.trouble:
            return
        name = self.peer.record["name"]
        silent = self.peer.seen is None or now - self.peer.seen > SILENT
        if silent and not self.told.get("peer") and self.peer.seen is not None:
            self.told["peer"] = True
            self.work.tell(f"{name} meldet sich nicht", f"Fällt jetzt auch {self.member.name} aus, "
                           "übernimmt niemand.")  # fmt: skip
        elif not silent and self.told.pop("peer", False):
            self.work.tell(f"{name} ist wieder da", "Er kann wieder übernehmen.")

    # --- for everybody on this server -------------------------------------------------------

    def publish(self) -> None:
        now = self.clock()
        peer = self.peer
        age = None if peer.seen is None else now - peer.seen
        pair.save_status({
            "at": now, "name": self.member.name, "id": self.member.id, "term": self.term,
            "role": self.role, "phase": self.phase, "job": self.work.running, "why": self.why,
            "trouble": self.trouble, "problem": self.problem, "newest": self.newest,
            "quiet": now - self.watched_since if self.watched_since is not None else None,
            "holder": (self.lease or {}).get("name", "") if self.role != ACTIVE else "",
            "copy": self.local.load("copy.json"),
            "peer": {**peer.record, "age": age, "fresh": peer.fresh(now)} if peer.record else {},
        })  # fmt: skip
        if self.role == ACTIVE:
            _save_run({"term": self.term, "signed": self.signed, "phase": self.phase})


def _run_file() -> Path:
    return gate.run_folder() / RUN_FILE


def _load_run() -> Dict[str, Any]:
    return pair.load_json(_run_file())


def _save_run(data: Dict[str, Any]) -> None:
    pair.save_json(_run_file(), data)


def begin(term: int) -> None:
    """For ``arr pair setup``: the services run here already, and the watcher that is about to
    start goes on from there."""
    gate.open_gate()
    _save_run({"term": term, "signed": pair.clock(), "phase": STARTING})
