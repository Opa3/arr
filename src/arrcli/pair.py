"""Two servers with the same services: what both know, and what they tell each other.

They share one folder on the NAS, ``.arr-pair`` in the media folder (``Box``). In it:

- ``lease``: who has the lead. Whoever has it renews it all the time.
- ``claim-<term>``: only one server can make this file, so only one can win the lead of a term.
- ``wish``: "please change over".
- ``server-<id>``: how each server is.
- ``index-…`` and ``pack-…``: the copies of the settings (``paircopy.py``), encrypted.

Everybody who may write in the media folder could write there too, so everything is signed with the
key that only the two servers have (``Seal``), and no name counts without what is in the file. What
no signature can tell is whether somebody has put an old one back: so whatever is read here must be
newer than what was there before. In the folder of arr each server keeps ``.arr-pair`` (``Local``):
that key and who it is.

Nothing here decides anything or talks to docker: that is ``pairwatch.py``.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import IO, Any, Dict, Iterable, List, Optional, Tuple

from arrcli import envfile, files, gate, nas, pairbox
from arrcli.config import Home
from arrcli.ui import UserError

FORMAT = 1
SIZE = 1024
"""Signed records are filled up to a multiple of this."""
MOST = 256 * 1024 * 1024
"""Bytes of a file that is read as a whole. The list of a copy with a million files has 100 MB."""

LEASE = "lease"
WISH = "wish"

HELD = "held"
RELEASED = "released"


def clock() -> float:
    """Seconds that also pass while the server sleeps. (A server that was paused must notice.)"""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


# --- the key -------------------------------------------------------------------------------------

_CODE = re.compile(r"^ARR1([A-Z2-7]{52})([A-Z2-7]{4})$")


def code_of(key: bytes) -> str:
    """The key as a person copies it: groups of four, the last one tells if a sign is wrong."""
    text = base64.b32encode(key).decode("ascii").rstrip("=")
    whole = "ARR1" + text + _check(text)
    return "-".join(whole[i : i + 4] for i in range(0, len(whole), 4))


def _check(text: str) -> str:
    return base64.b32encode(hashlib.sha256(text.encode("ascii")).digest()).decode("ascii")[:4]


def key_of(code: str) -> bytes:
    found = _CODE.match(re.sub(r"[\s-]", "", code).upper())
    if not found or _check(found.group(1)) != found.group(2):
        raise UserError(
            "Das ist kein Kopplungscode, oder es fehlt ein Teil davon. Er beginnt mit ARR1 und "
            "steht auf dem ersten Server: sudo arr pair code"
        )
    return base64.b32decode(found.group(1) + "====")


class Seal:
    """Signs and encrypts with the key of the pair. The cipher is AES-256 from the program
    ``openssl`` (Python brings none), the signature is made over what it gives out."""

    def __init__(self, key: bytes) -> None:
        self._words = self._derive(key, b"content")
        self._sign = self._derive(key, b"signature")

    @staticmethod
    def _derive(key: bytes, purpose: bytes) -> bytes:
        return hmac.new(key, b"arr pair: " + purpose, hashlib.sha256).digest()

    def digest(self, name: str) -> hmac.HMAC:
        """Takes the content that belongs to ``name``: one file cannot stand in for another."""
        return hmac.new(self._sign, name.encode() + b"\0", hashlib.sha256)

    # --- small records everybody may read ----------------------------------------------------

    def sign(self, name: str, record: Dict[str, Any]) -> bytes:
        text = json.dumps(record, sort_keys=True).encode("ascii")
        # Always the same length: some network file systems remember for a while how long a file
        # was, and would give out only a part of a new one that is longer.
        text = text.ljust(-(-len(text) // SIZE) * SIZE)
        digest = self.digest(name)
        digest.update(text)
        return text + b"\n" + digest.hexdigest().encode("ascii") + b"\n"

    def read(self, name: str, data: Optional[bytes]) -> Optional[Dict[str, Any]]:
        """``None`` if there is no record, or none of this pair."""
        text, _, rest = (data or b"").partition(b"\n")
        digest = self.digest(name)
        digest.update(text)
        if not hmac.compare_digest(digest.hexdigest().encode("ascii"), rest.strip()):
            return None
        record = json.loads(text)
        return record if isinstance(record, dict) else None

    # --- content nobody else may read ---------------------------------------------------------

    @staticmethod
    def available() -> bool:
        return shutil.which("openssl") is not None

    def cipher(self, way: str, source: Any, target: Any) -> subprocess.Popen:
        """``openssl`` between two files or pipes; ``way`` is ``-e`` or ``-d``. It makes a new key
        for each file from ours and a random salt. Ours goes in through a pipe: a command line can
        be seen by everybody on the server."""
        out, into = os.pipe()
        try:
            os.write(into, self._words.hex().encode("ascii") + b"\n")
            return subprocess.Popen(
                ["openssl", "enc", way, "-aes-256-ctr", "-salt", "-pbkdf2", "-iter", "1",
                 "-md", "sha256", "-pass", f"fd:{out}"],
                stdin=source, stdout=target, stderr=subprocess.PIPE, pass_fds=[out],
            )  # fmt: skip
        except FileNotFoundError:
            raise UserError("Das Programm openssl fehlt: sudo apt install openssl") from None
        finally:
            os.close(out)
            os.close(into)

    def _through(self, way: str, data: bytes) -> bytes:
        process = self.cipher(way, subprocess.PIPE, subprocess.PIPE)
        out, error = process.communicate(data)
        if process.returncode != 0:
            raise UserError(f"openssl: {error.decode('utf-8', 'replace').strip()}")
        return out

    def close(self, name: str, data: bytes) -> bytes:
        hidden = self._through("-e", data)
        digest = self.digest(name)
        digest.update(hidden)
        return digest.digest() + hidden

    def open(self, name: str, data: bytes) -> bytes:
        digest = self.digest(name)
        digest.update(data[32:])
        if not hmac.compare_digest(digest.digest(), data[:32]):
            raise UserError(f"{name} ist beschädigt oder nicht von diesem Paar.")
        return self._through("-d", data[32:])


# --- the shared folder ---------------------------------------------------------------------------


class BoxError(UserError):
    """The NAS did not do what was asked, or did not answer in time."""


class NoBox(BoxError):
    """The media folder is there, the folder of the pair in it is not: most likely the NAS is not
    mounted."""


class Box:
    """The folder on the NAS. Each call is a process of its own (see ``pairbox.py``) that gets a
    time to answer; after that it is killed and nobody waits for it."""

    def __init__(
        self, folder: Path, owner: Optional[Tuple[int, int]] = None, mount: str = ""
    ) -> None:
        self.folder = folder
        self.owner = owner if os.geteuid() == 0 else None
        self.mount = os.path.normpath(mount) if mount else ""
        """Where the NAS is mounted, if arr knows. While it is not, there may be a folder of the
        same name on this server itself: Docker makes one if a container starts just then
        (``gate.override``). Whoever took that one for the NAS would go on with the lead."""

    @classmethod
    def of(cls, media: Path, owner: Tuple[int, int], mount: str = "") -> Box:
        return cls(media / gate.FOLDER, owner, mount)

    def exchange(self, timeout: float = 10, **ask: Any) -> Dict[str, Any]:
        """See ``pairbox.exchange``. Contents are ``bytes`` here."""
        answer = json.loads(self._run(["exchange"], json.dumps(_encode(ask)).encode(), timeout))
        if answer.get("found") is not None:
            answer["found"] = base64.b64decode(answer["found"])
        answer["read"] = {
            name: None if text is None else base64.b64decode(text)
            for name, text in answer.get("read", {}).items()
        }
        return answer

    def put(self, name: str, source: IO[bytes], size: int) -> None:
        self._run(["put", name], source, 60 + size / 500_000)

    def get(self, name: str, target: IO[bytes], size: int) -> None:
        self._run(["get", name, str(size)], b"", 60 + size / 500_000, target)

    def read(self, name: str, timeout: float = 120) -> bytes:
        return self._run(["get", name, str(MOST)], b"", timeout)

    def make(self) -> None:
        self._run(["make"], b"", 30)

    def drop(self) -> None:
        self._run(["drop"], b"", 300)

    def recent(self, since: float, subs: List[str]) -> List[str]:
        """What came into these folders of the media folder after ``since``."""
        args = ["recent", str(since), *subs]
        return list(json.loads(self._run(args, b"", 60, folder=self.folder.parent)))

    def _run(
        self, args: List[str], source: Any, timeout: float, target: Any = subprocess.PIPE,
        folder: Optional[Path] = None,
    ) -> bytes:  # fmt: skip
        before = self._mounted()
        code, out, error = helper([str(folder or self.folder), *args], source, timeout,
                                  target, self.owner)  # fmt: skip
        if code is None:
            raise BoxError(f"Das NAS antwortet nicht ({self.folder}).")
        if code == pairbox.MISSING:
            raise NoBox(f"{self.folder} ist nicht da. Ist das NAS eingebunden?")
        if self._mounted().device != before.device and before.fstype != "autofs":
            raise NoBox(f"{self.folder}: das NAS wurde gerade neu eingebunden.")
        if code == pairbox.FULL:
            raise BoxError("Auf dem NAS ist kein Platz mehr.")
        if code != 0:
            raise BoxError(f"{self.folder}: {error.strip() or f'Code {code}'}")
        return out

    def _mounted(self) -> nas.Mount:
        mounts = nas.System().mounts()
        if self.mount and not any(os.path.normpath(m.mountpoint) == self.mount for m in mounts):
            raise NoBox(f"In {self.mount} ist das NAS nicht eingebunden.")
        return nas.mount_of(str(self.folder), mounts) or nas.Mount("/", "", "")


def _encode(value: Any) -> Any:
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, dict):
        return {key: _encode(inner) for key, inner in value.items()}
    return value


FEW = 5
_hanging: List[Tuple[float, str, subprocess.Popen]] = []
"""Helpers that wait for a NAS that is gone: since when, and for which mount. Often nothing can end
them before it is back."""


def _device_of(folder: str) -> str:
    """On which mount it is. (Who asks the folder itself hangs as well.)"""
    mount = nas.mount_of(folder, nas.System().mounts())
    return mount.device if mount else ""


def _enough_hang(folder: str) -> bool:
    """The watcher looks at the NAS every few seconds, and an outage may last for days. So the more
    helpers hang already, the longer until the next one. Those of an older mount do not count: they
    hang for ever, and the new one may be fine."""
    _hanging[:] = [one for one in _hanging if one[2].poll() is None]
    if len(_hanging) < FEW:
        return False
    device = _device_of(folder)
    here = [since for since, where, _ in _hanging if where == device]
    return len(here) >= FEW and clock() - here[-1] < 60 * len(here)


def _leave_behind(process: subprocess.Popen, folder: str) -> None:
    with contextlib.suppress(OSError):
        os.killpg(process.pid, signal.SIGKILL)
    for pipe in (process.stdin, process.stdout, process.stderr):
        with contextlib.suppress(OSError):
            if pipe:
                pipe.close()
    _hanging.append((clock(), _device_of(folder), process))


def helper(
    args: List[str],
    source: Any,
    timeout: float,
    target: Any = subprocess.PIPE,
    owner: Optional[Tuple[int, int]] = None,
) -> Tuple[Optional[int], bytes, str]:
    """Run ``pairbox.py`` as this user, the folder is the first argument. The code is ``None`` if it
    took too long: whoever waits for a NAS that is gone cannot always be killed, so it is left
    behind."""
    if _enough_hang(args[0]):
        return None, b"", ""
    program = Path(pairbox.__file__).read_text(encoding="utf-8")
    extra: Dict[str, Any] = {}
    if owner is not None:
        extra = {"user": owner[0], "group": owner[1], "extra_groups": []}
    process = subprocess.Popen(
        [sys.executable, "-I", "-c", program, *args],
        stdin=subprocess.PIPE if isinstance(source, bytes) else source,
        stdout=target, stderr=subprocess.PIPE, cwd="/", start_new_session=True,
        env={"PATH": os.environ.get("PATH", "")},  # ours may hold the code of the pair
        **extra,
    )  # fmt: skip
    try:
        out, error = process.communicate(
            source if isinstance(source, bytes) else None, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        _leave_behind(process, args[0])
        return None, b"", ""
    return process.returncode, out or b"", (error or b"").decode("utf-8", "replace")


# --- what this server keeps ----------------------------------------------------------------------


@dataclass
class Member:
    """Who this server is in the pair (``pair.json``, only root may read it)."""

    id: str
    name: str
    key: str = field(repr=False)
    """The code, as the person copies it."""
    format: int = FORMAT
    own: Dict[str, str] = field(default_factory=dict)
    """The values of ``.env`` that are only for this server (``gate.OWN``)."""
    owner: List[int] = field(default_factory=lambda: [1000, 1000])
    """PUID and PGID: whom the files on the NAS belong to. The same on both servers."""
    nas: Dict[str, str] = field(default_factory=dict)
    """``State.nas`` of this server."""
    gpu: Optional[str] = None
    """``State.gpu`` as a person chose it on this server; ``None``: nobody did, it follows the
    other one as far as this server has such a card."""

    @property
    def seal(self) -> Seal:
        return Seal(key_of(self.key))


class Local:
    """The folder ``.arr-pair`` in the folder of arr."""

    def __init__(self, home: Home) -> None:
        self.folder = home.path / gate.FOLDER

    @property
    def member_file(self) -> Path:
        return self.folder / "pair.json"

    def make(self) -> None:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.folder.chmod(0o700)

    def member(self) -> Member:
        try:
            raw = json.loads(self.member_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise UserError(
                "Dieser Server gehört zu keinem Paar. Einrichten: sudo arr pair setup"
            ) from None
        except PermissionError:
            raise UserError("Das darf nur root: sudo arr pair …") from None
        return Member(**{k: v for k, v in raw.items() if k in Member.__dataclass_fields__})

    def save_member(self, member: Member) -> None:
        self.make()
        envfile.write(self.member_file, json.dumps(asdict(member), indent=2) + "\n")

    def load(self, name: str) -> Dict[str, Any]:
        return load_json(self.folder / name)

    def save(self, name: str, data: Dict[str, Any]) -> None:
        envfile.write(self.folder / name, json.dumps(data) + "\n")

    def drop(self) -> None:
        with contextlib.suppress(OSError):
            files.remove_folder(self.folder)


def new_id() -> str:
    return secrets.token_hex(4)


def server_file(server: str) -> str:
    return f"server-{server}"


def server_files(names: Iterable[str]) -> List[str]:
    return sorted(name for name in names if re.fullmatch(r"server-[0-9a-f]{8}", name))


def claim_file(term: int) -> str:
    return f"claim-{term:06d}"


def claims(names: Iterable[str]) -> List[int]:
    """The terms that files are named after. Anybody can make such a file: what is in it counts."""
    found = [re.fullmatch(r"claim-(\d{6,9})", name) for name in names]
    return sorted(int(one.group(1)) for one in found if one)


# --- the status everybody on this server may read -------------------------------------------------


def status_file() -> Path:
    return gate.run_folder() / "status.json"


def load_json(file: Path) -> Dict[str, Any]:
    """Empty if there is no such file, or only half of one."""
    try:
        return dict(json.loads(file.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


def save_json(file: Path, data: Dict[str, Any], age: float = 0) -> None:
    """For files without secrets: everybody may read them. ``age``: the file says that it is so many
    seconds old."""
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(file.name + ".new")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    temporary.chmod(0o644)
    if age:
        then = time.time() - age
        os.utime(temporary, (then, then))
    os.replace(temporary, file)


def save_status(data: Dict[str, Any]) -> None:
    """Written by the watcher every few seconds, read by ``arr pair status`` and the screen."""
    save_json(status_file(), data)


def load_status() -> Dict[str, Any]:
    """Empty if the watcher does not run (or has not written for a minute)."""
    data = load_json(status_file())
    return data if clock() - float(data.get("at", -1000)) < 60 else {}
