"""The watcher of a pair: it runs on both servers all the time and decides who runs the services.

**The lead.** Who has it signs ``lease`` on the NAS anew every ``BEAT`` seconds. The other server
looks at it, by its own clock: nobody has to agree on the time. If it did not change for
``PATIENCE`` and the NAS could be read all the while, the other server takes the lead. To take it
means to make the file ``claim-<term>``, and the NAS lets only one of them make it.

**Letting go.** If the server that has the lead cannot sign for ``LIMIT``, it must assume that the
other one is about to take over, and stops its services. ``LIMIT`` and the time to stop are well
below ``PATIENCE``, so the services never run twice. If the NAS itself is gone, both stand still,
and the one that had the lead goes on when it is back.

**Old things.** Somebody (or a snapshot of the NAS) may put the folder back to how it was. So a term
never goes down, and a signature only counts if the one before it was still there. That is no
protection against somebody who shows each server something else at the right moment: whoever may
write in the folder can make both run. The services cannot, they do not see it (``gate.py``).

**Nothing by itself.** Docker cannot start the containers without the gate (``gate.py``), and only
this file opens it.

The work that takes time (stop, start, copy, bring in) is done by processes of their own
(``pairjobs.py``), one at a time, so that nothing holds up the next signature. ``Watch`` only
decides, and gets everything it touches handed in, so that the tests can play both servers.
"""

from __future__ import annotations

import contextlib
import time
import traceback
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Protocol, Set, Tuple

from arrcli import __version__, gate, pair, paircopy
from arrcli.pair import HELD, LEASE, RELEASED, WISH, Box, BoxError, Local, Member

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
GIVE_UP = 240
"""A server whose Docker does not answer for this long hands over."""
NO_DOCKER = "Docker antwortet nicht."
"""What a job says then (``pairjobs.py``)."""

ACTIVE, STANDBY, OFF = "active", "standby", "off"
"""``OFF``: this server does not know yet if it may, or has just lost the NAS."""
BRINGING, STARTING, RUNNING, HANDING = "bringing", "starting", "running", "handing"
"""What an active server is busy with."""

LEAD_FILE = "lead.json"
RUN_FILE = "watch.json"
FEW = 8
"""So many files are read of those whose names anybody could have made up."""


@dataclass
class Lead:
    """What this server must not forget, whatever happens to it (``lead.json``)."""

    term: int = 0
    """The highest one it knows of; its own one while it is active."""
    behind: bool = True
    """Another server had the lead since the services ran here, or only a part of a copy has come
    in: before they start here again, all of the newest one has to."""
    why: str = ""
    """Why this server took over, until the person knows."""
    wishes: List[str] = field(default_factory=list)
    """Those of this term that had their answer."""
    run: int = 0
    """Goes up whenever the watcher starts."""

    @classmethod
    def of(cls, local: Local) -> Lead:
        raw = local.load(LEAD_FILE)
        return cls(**{key: raw[key] for key in cls.__dataclass_fields__ if key in raw})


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

    def __init__(self, file: str, since: float, new: bool = False) -> None:
        self.file = file
        self.record: Dict[str, Any] = {}
        self.since = since
        self.new = new
        """It came while we were here."""
        self.last: Tuple[int, int] = (0, 0)
        self.seen: Optional[float] = None
        """When it last wrote something new."""

    def take(self, record: Dict[str, Any], now: float) -> None:
        number = (record["run"], record["beat"])
        if number <= self.last:
            return
        # What was there when we came may be a day old: only something newer says that it is alive.
        if self.record or self.new:
            self.seen = now
        self.last, self.record = number, record

    def left(self, now: float) -> None:
        """Its file is gone. If it comes back, there is something new in it."""
        self.record, self.seen, self.since, self.new = {}, None, now, True

    def fresh(self, now: float) -> bool:
        return self.seen is not None and now - self.seen < FRESH

    def silent(self, now: float) -> bool:
        return now - (self.since if self.seen is None else self.seen) > SILENT


class Watch:
    def __init__(
        self,
        member: Member,
        local: Local,
        box: Box,
        work: Work,
        clock: Callable[[], float] = pair.clock,
        say: Callable[[str], None] = print,
    ) -> None:
        self.member, self.local, self.box, self.work = member, local, box, work
        self.clock, self.say = clock, say
        self.seal = member.seal
        now = self.began = clock()
        self.role = OFF
        self.phase = ""
        self.lead = Lead.of(local)
        with contextlib.suppress(OSError):  # whatever happens, the services need their watcher
            # Also by the clock: should the file get lost, the number still goes up.
            self._remember(run=max(self.lead.run + 1, int(time.time())))
        self.lease: Optional[Dict[str, Any]] = None
        self.lease_raw: Optional[bytes] = None
        self.signed = now
        """When the lead was signed the last time (when that began)."""
        self.sure = True
        """What this server wrote last as the marker was still there the next time."""
        self.tried = 0
        """The term that somebody else had won already."""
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
        self.docker_gone: Optional[float] = None
        """Since when."""
        self.give_to = ""
        """The services are stopped and copied, and this server gets the lead."""
        self.give_why = ""
        self.brought = ""
        """What there is to say about the copy that this server took over with."""
        self.newest = ""
        """The newest copy that the marker told of."""
        self.names: Dict[str, int] = {}
        self.names_first: Optional[Set[str]] = None
        """What was there when we came."""
        self.sees = ""
        """The other server, if it is there. It reads that this one knows of it."""
        self.peer = Peer("", now)
        self.peers: Dict[str, Peer] = {}
        """More than one if somebody put the file of an earlier one back."""
        self.strangers: Dict[str, int] = {}
        """Files that look like that of a server and are none, and how often each was read."""
        self.trouble = ""
        """What the NAS or the lead is about."""
        self.problem = ""
        """What the last job could not do."""
        self.problem_since: Optional[float] = None
        self.told: Dict[str, bool] = {}
        self.why = self.lead.why
        self._go_on()

    @property
    def term(self) -> int:
        return self.lead.term

    def _remember(self, **what: Any) -> None:
        lead = replace(self.lead, **what)
        if lead != self.lead:
            self.local.save(LEAD_FILE, asdict(lead))
            self.lead = lead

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
        self._let_go(OFF)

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
        except Exception as error:
            text = str(error)
            if not isinstance(error, BoxError):
                # A mistake of arr is no better than a NAS that is gone: this server could not sign.
                self.say(traceback.format_exc())
                text = f"Fehler im Wächter ({error.__class__.__name__}: {error})."
            if self.role != ACTIVE and not self.trouble:
                self.next_mount = now  # an active one has it mounted, and waits for it
            if self.trouble != text:
                self.say(text)
            self.trouble = text
            self.watched_since = None  # what was not seen cannot count as silence
            self.next_beat = self.clock() + RETRY
            return
        self.trouble = ""
        calm = self.phase not in (BRINGING, HANDING) and self.sees
        self.next_beat = now + (BEAT if self.role == ACTIVE and calm else LOOK)
        if self.role == ACTIVE and not self.sure:
            self.next_beat = now + RETRY

    def _me(self) -> bytes:
        """The file that tells the other server how this one is."""
        self.beat_number += 1
        self.sees = self.peer.record["id"] if self.peer.fresh(self.clock()) else ""
        copy = self.local.load("copy.json")
        return self.seal.sign(pair.server_file(self.member.id), {
            "id": self.member.id, "name": self.member.name, "arr": __version__,
            "role": self.role, "phase": self.phase,
            "copy": copy.get("name", ""), "made": copy.get("made", 0),
            "problem": self.problem[:1000], "sees": self.sees,
            "run": self.lead.run, "beat": self.beat_number,
        })  # fmt: skip

    def _ask(self, **ask: Any) -> Dict[str, Any]:
        """One call to the NAS, with what goes along every time."""
        servers = self._servers()
        read = [*ask.pop("read", []), WISH, *servers]
        write = {pair.server_file(self.member.id): self._me(), **ask.pop("write", {})}
        answer = self.box.exchange(read=read, write=write, list=True, **ask)
        self.names = answer["list"]
        if self.names_first is None:
            self.names_first = set(self.names)
        self._hear({name: answer["read"][name] for name in servers}, self.names_first)
        return answer

    def _servers(self) -> List[str]:
        """The files of the other server: one, unless somebody has made up more of them."""
        own = pair.server_file(self.member.id)
        found = [name for name in pair.server_files(self.names) if name != own]
        return sorted(found, key=lambda n: (n not in self.peers, self.strangers.get(n, 0)))[:FEW]

    def _hear(self, files: Dict[str, Optional[bytes]], first: Set[str]) -> None:
        now = self.clock()
        for name, raw in files.items():
            record = self.seal.read(name, raw)
            if record is None:
                self.strangers[name] = self.strangers.get(name, 0) + 1
                continue
            self.peers.setdefault(name, Peer(name, now, name not in first)).take(record, now)
        for peer in self.peers.values():
            if peer.record and peer.file not in self.names:
                peer.left(now)
        there = [peer for peer in self.peers.values() if peer.record]
        peer = max(there, key=lambda one: (one.seen or 0, one.last), default=Peer("", now))
        if peer.file != self.peer.file:  # the first one, a new one in its place, or it left
            self.peer = peer
            self.told.pop("peer", None)

    # --- having the lead --------------------------------------------------------------------

    def _lease(self, term: int) -> bytes:
        copy = self.local.load("copy.json").get("name", "")
        return self.seal.sign(LEASE, {
            "term": term, "server": self.member.id, "name": self.member.name,
            "state": RELEASED if self.give_to else HELD, "to": self.give_to,
            "why": self.give_why if self.give_to else "",
            "copy": max(self.newest, copy, key=paircopy.number),
            "run": self.lead.run, "beat": self.beat_number,
        })  # fmt: skip

    def _swap(self) -> Tuple[Dict[str, Any], bytes]:
        new = self._lease(self.term)
        return self._ask(swap={"name": LEASE, "expect": self.lease_raw, "data": new}), new

    def _sign(self, now: float) -> None:
        answer, new = self._swap()
        still = answer["swapped"]
        if not still:
            found = self.seal.read(LEASE, answer["found"])
            if found and (found["term"], found["server"] != self.member.id) > (self.term, False):
                self._lost(found, answer["found"])
                return
            # Not the one this server wrote last. It may have started anew since, or the answer got
            # lost, or somebody has put the folder back to how it was. Then the other server may
            # not have seen a thing of this one: so it writes anew, but that only counts as a
            # signature once it is still there the next time.
            self.lease_raw = answer["found"]
            answer, new = self._swap()
            if not answer["swapped"]:
                raise BoxError("Der Marker auf dem NAS ließ sich nicht erneuern.")
        self.lease_raw = new
        if self.give_to:
            self._given()
            return
        before, self.sure = self.sure, still
        if still:
            self.signed = now
        elif not before:
            raise BoxError("Auf dem NAS setzt etwas den Marker immer wieder zurück.")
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
        name = self.member.name
        why = self.trouble or f"{name} selbst stand eine Weile still."
        self.work.tell(
            f"Dienste auf {name} angehalten",
            f"{why} Ist das vorbei, laufen sie von selbst weiter.",
        )

    def _let_go(self, role: str) -> None:
        self._stop()
        self._not_active(role)

    def _read_wish(self, raw: bytes) -> None:
        wish = self.seal.read(WISH, raw) or {}
        number = wish.get("id", "")
        for_the_other = wish.get("term") == self.term and wish.get("to") != self.member.id
        if for_the_other and number not in self.lead.wishes:
            there = self.peer.fresh(self.clock())
            self.waited += 1
            if not there and self.waited < 4:  # it may have started just now: look again
                return
            self._remember(wishes=[*self.lead.wishes, number])  # somebody could put it back
            if there:
                self._hand_over("Gewechselt per Befehl")
            else:
                self.say("Wechseln geht nicht: der andere Server meldet sich nicht.")
        self.waited = 0
        self.box.exchange(delete=[WISH])

    def _hand_over(self, why: str) -> None:
        self.say(f"Wechsel zu {self.peer.record['name']}: Dienste anhalten, letzte Kopie machen.")
        self.phase, self.give_why = HANDING, why
        gate.close_gate()
        self.work.kill()
        self.work.start("final")

    def _given(self) -> None:
        self.say("Der andere Server ist dran.")
        self._not_active(STANDBY)
        with contextlib.suppress(BoxError):
            self.box.exchange(delete=[WISH])

    def _not_active(self, role: str) -> None:
        self.role, self.phase, self.give_to = role, "", ""
        self.watched = self.watched_since = self.docker_gone = None
        self.failures = 0

    # --- not having the lead ----------------------------------------------------------------

    def _see(
        self, lease: Dict[str, Any], raw: Optional[bytes], now: float, claimed: int = 0
    ) -> None:
        self.lease, self.lease_raw = lease, raw
        if (raw, claimed) != self.watched or self.watched_since is None:
            self.watched, self.watched_since = (raw, claimed), now
        self.newest = max(self.newest, lease.get("copy", ""), key=paircopy.number)
        if lease["term"] > self.term:
            self._remember(term=lease["term"], wishes=[])
        if lease["server"] != self.member.id:
            self._remember(behind=True)

    def _claimed(self, term: int) -> int:
        """The next term, if a server has won it already and there is no marker of it yet. 0 if
        not: a name alone says nothing."""
        above = [pair.claim_file(one) for one in pair.claims(self.names) if one > term][:FEW]
        found = self.box.exchange(read=above)["read"] if above else {}
        return max(pair.claims(n for n in found if self.seal.read(n, found[n])), default=0)

    def _look(self, now: float) -> None:
        answer = self._ask(read=[LEASE])
        lease = self.seal.read(LEASE, answer["read"][LEASE])
        if lease is None or lease["term"] < self.term:
            # Not silence: somebody deleted it or put an old one there, or this is another folder.
            # Who is active writes it again. Nobody takes over because something is missing.
            self.watched_since = None
            raise BoxError("Auf dem NAS fehlt der Marker, wer dran ist, oder er ist beschädigt.")
        claimed = self._claimed(lease["term"])
        self._see(lease, answer["read"][LEASE], now, claimed)
        mine = lease["server"] == self.member.id and lease["state"] == HELD
        self.role = OFF if mine else STANDBY
        why = self._may_take(lease, claimed, mine, now)
        if why is not None and now >= self.not_before and not self.must_stop:
            self._take(max(claimed, self.term), why, now)

    def _may_take(
        self, lease: Dict[str, Any], claimed: int, mine: bool, now: float
    ) -> Optional[str]:  # fmt: skip
        """Why this server may take the lead, ``None`` if it may not."""
        assert self.watched_since is not None
        if not claimed:
            if mine:
                return ""
            if lease["state"] == RELEASED and lease["to"] == self.member.id:
                return str(lease["why"])
        if now - self.watched_since >= PATIENCE:
            return f"{lease['name']} hat sich {PATIENCE // 60} Minuten nicht gemeldet"
        return None

    def _take(self, last: int, why: str, now: float) -> None:
        """Win the term after ``last``."""
        if self.lead.behind:
            # On the disk before it happens: the answer may get lost, or this server its power. The
            # next time the marker has its name on it, as if the services had always run here.
            self._remember(why=why or self.lead.why or "Eine Übernahme war unterbrochen")
        term = max(last, self.tried) + 1
        new = self._lease(term)
        name = pair.claim_file(term)
        claim = self.seal.sign(name, {"server": self.member.id})
        old = [pair.claim_file(one) for one in pair.claims(self.names) if one < term - 2]
        answer = self.box.exchange(
            create={"name": name, "data": claim, "then": {LEASE: new}}, delete=old
        )
        if not answer["created"]:
            # The other one was faster. Or there is only a file with that name: then nothing will
            # come of it, and the next time this server goes past it.
            self.tried, self.watched_since = term, None
            return
        self.work.kill()
        self._remember(term=term, wishes=[])
        self.lease, self.lease_raw, self.signed, self.sure = None, new, now, False
        self.role, self.phase = ACTIVE, BRINGING if self.lead.behind else STARTING
        self.why, self.failures, self.next_try = self.lead.why, 0, now
        self.say(f"Dieser Server übernimmt. {self.why}." if self.why
                 else "Die Dienste laufen wieder an.")  # fmt: skip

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
            self.work.start("bring", self.newest)
        elif self.role == ACTIVE and self.phase == STARTING and self.sure:
            gate.open_gate()
            self.work.start("start", *(["taken"] if self.why else []))
        elif self.role == ACTIVE and self.phase == RUNNING and now >= self.next_copy:
            self.next_copy = now + COPY
            self.work.start("copy")
        elif self.role == STANDBY and self.newest and now >= self.next_practice:
            here = self.local.load("copy.json").get("name", "")
            if paircopy.number(here) < paircopy.number(self.newest) or self.problem:
                self.next_practice = now + PRACTICE
                self._remember(behind=True)  # until it is through, half of it may be missing
                self.work.start("practice", self.newest)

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
        if self.role == ACTIVE:
            self._without_docker(done, now)
        if done.name in ("bring", "start") and self.role == ACTIVE and self.phase != HANDING:
            if done.ok:
                if done.name == "bring":
                    with contextlib.suppress(OSError):  # at worst it is brought in once more
                        self._remember(behind=False)
                    self.phase, self.failures, self.brought = STARTING, 0, done.text
                else:
                    self._runs(now, f"{self.brought} {done.text}".strip())
                return
            self.failures += 1
            self.next_try = now + 30
            if self.failures == 3:
                self._three_times(done, now)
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
        elif done.name == "copy":
            self.next_beat = now  # the marker tells which copy is the newest

    def _three_times(self, done: Done, now: float) -> None:
        """What did not work three times will not work now."""
        name = self.member.name
        if done.name == "bring":
            self.say("Übernehmen geht nicht. Dieser Server gibt wieder ab.")
            self.work.tell(f"{name} kann nicht übernehmen", done.text)
            self.not_before = now + 2 * SILENT
            self.give_to = str(self.peer.record.get("id", "")) or "nobody"
            self.give_why = f"{name} konnte nicht übernehmen"
            self.next_beat = now
        elif done.text == NO_DOCKER:
            self._tell_of_docker()
        else:  # everything that can run does (``pairjobs.start``)
            why = f"{self.why}. " if self.why else ""
            self.work.tell(f"Auf {name} läuft nicht alles", why + done.text)
            self.why = ""
            self._runs(now, "")

    def _without_docker(self, done: Done, now: float) -> None:
        """This server lives, but its services do not. The other one can do better."""
        name = self.member.name
        if done.text != NO_DOCKER:
            self.docker_gone = None
            if self.phase == RUNNING and self.told.pop("docker", False):
                self.work.tell(f"Docker auf {name} antwortet wieder", "Die Kopien gehen weiter.")
        elif self.docker_gone is None:
            self.docker_gone = now
        elif now - self.docker_gone >= GIVE_UP and self.phase != HANDING:
            if self._peer_can(now):
                self._hand_over(f"Docker auf {name} antwortet nicht")
            else:
                self._tell_of_docker()

    def _tell_of_docker(self) -> None:
        """Once: if it is so on both servers, the lead goes to and fro."""
        if not self.told.get("docker"):
            self.told["docker"] = True
            self.work.tell(
                f"Docker auf {self.member.name} antwortet nicht",
                "Dort startet nichts, und es gibt keine neuen Kopien. Nachsehen: "
                "sudo systemctl status docker",
            )

    def _peer_can(self, now: float) -> bool:
        """Is the other server there, and does Docker answer to it?"""
        return self.peer.fresh(now) and self.peer.record.get("problem") != NO_DOCKER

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
        self.phase, self.failures = RUNNING, 0
        stood = [self.told.pop(what, False) for what in ("fence", "docker")]
        self.next_copy = self.next_beat = now  # the other server may know at once
        if self.why:
            self.work.tell(
                f"{self.member.name} hat übernommen",
                f"{self.why}. Die Dienste laufen jetzt auf {self.member.name}. {text}".strip(),
            )
        elif any(stood):
            self.work.tell(f"Dienste auf {self.member.name} laufen wieder", "Alles wie vorher.")
        self.why = self.brought = ""
        with contextlib.suppress(OSError):  # at worst it is told once more
            self._remember(why="")

    # --- the other server -------------------------------------------------------------------

    def _look_after_peer(self) -> None:
        """Say so (once) when there is nobody left who could take over."""
        now = self.clock()
        if self.problem_since and now - self.problem_since > 1800 and not self.told.get("problem"):
            self.told["problem"] = True
            self.work.tell(f"arr auf {self.member.name}: es klemmt", self.problem)
        if self.role != ACTIVE or not self.peer.record or self.trouble:
            return
        name, silent = self.peer.record["name"], self.peer.silent(now)
        if silent and not self.told.get("peer"):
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
            "at": now, "up": now - self.began,
            "name": self.member.name, "id": self.member.id, "term": self.term,
            "role": self.role, "phase": self.phase, "job": self.work.running, "why": self.why,
            "trouble": self.trouble, "problem": self.problem, "newest": self.newest,
            "quiet": now - self.watched_since if self.watched_since is not None else None,
            "holder": (self.lease or {}).get("name", "") if self.role != ACTIVE else "",
            "copy": self.local.load("copy.json"),
            "peer": {**peer.record, "age": age, "fresh": peer.fresh(now)} if peer.record else {},
        })  # fmt: skip
        if self.role == ACTIVE:
            run = {"term": self.term, "signed": self.signed, "phase": self.phase}
            _save_run(run, now - self.signed)


def _run_file() -> Path:
    return gate.run_folder() / RUN_FILE


def _load_run() -> Dict[str, Any]:
    return pair.load_json(_run_file())


def _save_run(data: Dict[str, Any], age: float = 0) -> None:
    """The time of the file is the one of the last signature: a shell can read that much
    (``pairservice._last_resort``)."""
    pair.save_json(_run_file(), data, age)


def begin(term: int) -> None:
    """For ``arr pair setup``: the services run here already, and the watcher that is about to
    start goes on from there."""
    gate.open_gate()
    _save_run({"term": term, "signed": pair.clock(), "phase": STARTING})
