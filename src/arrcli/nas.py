"""A NAS share as the media folder: how it is addressed, written to ``/etc/fstab``, mounted and
checked.

Everything that touches the host (commands, system files, the network) goes through ``System``, so
tests replace one class. Nothing here asks questions: that is ``nascli``.

The rules this module keeps:

- The password lives in one file (``/etc/arr/nas.credentials``, mode 0600 from the first byte),
  never in ``/etc/fstab`` (everybody can read that), never on a command line.
- ``/etc/fstab`` gets one block between two marker lines. Everything outside it stays as it was.
  The block is written only after a test mount worked, so a wrong address cannot leave a broken
  entry behind.
- The entry says ``nofail``: a NAS that is off must not stop the server from booting.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import unquote

from arrcli.ui import UserError

NFS = "nfs"
SMB = "smb"
EXTERN = "extern"
"""Mounted by the person (or handed through by Proxmox): arr only watches it."""

PROTOCOL_TITLES = {NFS: "NFS", SMB: "SMB", EXTERN: "von außen eingebunden"}
PORTS = {NFS: 2049, SMB: 445}
FSTYPES = {NFS: "nfs", SMB: "cifs"}
HELPERS = {NFS: "mount.nfs", SMB: "mount.cifs"}

NETWORK_FSTYPES = {
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "ceph", "glusterfs",
    "fuse.glusterfs", "fuse.sshfs", "fuse.rclone", "virtiofs",
}  # fmt: skip
"""File systems that live on another machine (or are handed in by the host of a VM or container).
SQLite databases do not belong on them: the configuration of the services stays local."""

CREDENTIALS_NAME = "nas.credentials"
DOCKER_DROPIN = Path("docker.service.d") / "arr-nas.conf"
BEGIN = "# >>> arr nas (von arr verwaltet, ändern mit `arr nas`) >>>"
END = "# <<< arr nas <<<"
BASE_OPTIONS = ["_netdev", "nofail", "x-systemd.mount-timeout=30"]
"""``_netdev``: after the network, ``nofail``: boot goes on without the NAS, and a mount that
hangs gives up after 30 seconds."""
SMB_MODES = ["file_mode=0664", "dir_mode=0775"]

HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
MOUNT_PATH = re.compile(r"^/[A-Za-z0-9._/@+-]+$")
OPTION = re.compile(r"^[A-Za-z0-9_.=:/@+-]+$")
SECRET_OPTIONS = {"password", "pass", "credentials", "cred", "username", "user", "domain"}


# --- the address -----------------------------------------------------------------------------


@dataclass
class Address:
    protocol: str
    host: str
    path: str
    """NFS: the export (``/volume1/media``). SMB: the share, with a folder in it if you like
    (``media`` or ``media/filme``)."""


ADDRESS_HELP = (
    "Zum Beispiel nfs://192.168.1.10/volume1/media (NFS) oder smb://nas/medien (SMB); "
    "auch 192.168.1.10:/volume1/media und //nas/medien gehen."
)


def parse_address(text: str) -> Address:
    """``nfs://host/export``, ``smb://host/share[/folder]``, ``host:/export``, ``//host/share``
    or ``\\\\host\\share``."""
    raw = text.strip()
    lower = raw.lower()
    if lower.startswith("nfs://"):
        protocol, rest = NFS, raw[len("nfs://") :]
    elif lower.startswith(("smb://", "cifs://")):
        protocol, rest = SMB, raw.split("://", 1)[1]
    elif raw.startswith("\\\\"):
        protocol, rest = SMB, raw[2:].replace("\\", "/")
    elif raw.startswith("//"):
        protocol, rest = SMB, raw[2:]
    elif "://" not in raw and re.match(r"^[^/\s:]+:/", raw):
        protocol = NFS
        host, _, path = raw.partition(":")
        rest = host + path
    else:
        raise UserError(f"„{raw}“ ist keine Adresse, die arr kennt. {ADDRESS_HELP}")
    host, _, path = unquote(rest).partition("/")
    if not HOST.match(host):
        raise UserError(
            f"„{host}“ ist kein Name und keine IPv4-Adresse. (IPv6-Adressen bitte über einen "
            f"Namen angeben.) {ADDRESS_HELP}"
        )
    if protocol == NFS:
        path = "/" + path.strip("/")
        if path == "/":
            raise UserError(
                f"Bei NFS fehlt der Pfad der Freigabe (zum Beispiel {host}:/volume1/media)."
            )
    else:
        path = path.strip("/")
        if not path:
            raise UserError(f"Bei SMB fehlt der Name der Freigabe (zum Beispiel //{host}/medien).")
    if any(ord(ch) < 32 for ch in path) or ".." in path.split("/"):
        raise UserError(f"Der Pfad „{path}“ ist nicht erlaubt.")
    return Address(protocol, host, path)


def check_mount_path(text: str) -> str:
    """A folder to mount at: absolute, simple characters (it ends up in unit files and in
    compose), no trailing slash."""
    path = text.strip().rstrip("/") or "/"
    if not MOUNT_PATH.match(path) or ".." in path.split("/"):
        raise UserError(
            f"„{text}“ geht nicht als Ordner zum Einbinden: ein vollständiger Pfad mit /, ohne "
            "Leerzeichen und Sonderzeichen (zum Beispiel /srv/media)."
        )
    if path in ("/", "/boot", "/etc", "/usr", "/var", "/home", "/root", "/opt", "/srv"):
        raise UserError(f"{path} ist zu allgemein: ein Unterordner wie /srv/media ist besser.")
    return path


@dataclass
class Plan:
    """What is to be mounted. The password is only here and in ``nas.credentials``."""

    protocol: str
    host: str = ""
    path: str = ""
    mount: str = "/srv/media"
    user: str = ""
    password: str = field(default="", repr=False)
    domain: str = ""
    options: str = ""
    """Extra mount options of the person (``vers=2.1``), comma separated."""
    docker_wait: bool = True
    """Docker starts only after the NAS is there (a drop-in for ``docker.service``)."""

    @property
    def source(self) -> str:
        if self.protocol == NFS:
            return f"{self.host}:{self.path}"
        if self.protocol == SMB:
            return f"//{self.host}/{self.path}"
        return ""

    def state_entry(self, source: str = "") -> Dict[str, str]:
        """What ``arr.json`` remembers: no login."""
        return {"protocol": self.protocol, "source": self.source or source, "mount": self.mount}


def extra_options(text: str) -> List[str]:
    """The person's own mount options, checked: simple names, no login."""
    found: List[str] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if not OPTION.match(part):
            raise UserError(f"Die Mount-Option „{part}“ enthält ein ungültiges Zeichen.")
        if part.split("=", 1)[0].lower() in SECRET_OPTIONS:
            raise UserError(
                "Zugangsdaten gehören nicht in die Mount-Optionen: arr legt sie in eine Datei "
                f"({CREDENTIALS_NAME}); Benutzer mit --nas-user, Passwort mit ARR_NAS_PASSWORD."
            )
        found.append(part)
    return found


def mount_options(plan: Plan, credentials: Path, puid: int, pgid: int) -> List[str]:
    """The options of the fstab line. SMB: the login from the file, and every file looks like it
    belongs to ``puid:pgid`` (that is who runs the services)."""
    options: List[str] = []
    if plan.protocol == SMB:
        options.append(f"credentials={credentials}" if plan.user else "guest")
        options += [f"uid={puid}", f"gid={pgid}", "forceuid", "forcegid", *SMB_MODES]
    options += BASE_OPTIONS
    options += [o for o in extra_options(plan.options) if o not in options]
    return options


def own_options(options: str) -> str:
    """What the person added themselves (``vers=2.1``) in the options of arr's fstab line."""
    arr = {"guest", "forceuid", "forcegid", *SMB_MODES, *BASE_OPTIONS}
    named = {"credentials", "uid", "gid"}
    parts = [part for part in options.split(",") if part]
    return ",".join(p for p in parts if p not in arr and p.split("=", 1)[0] not in named)


def login_text(plan: Plan) -> str:
    """The content of ``nas.credentials``."""
    text = f"username={plan.user}\npassword={plan.password}\n"
    return text + (f"domain={plan.domain}\n" if plan.domain else "")


def read_login(text: str) -> Dict[str, str]:
    """``username``, ``password`` and ``domain`` out of ``nas.credentials``."""
    return {
        key: value for key, eq, value in (line.partition("=") for line in text.splitlines()) if eq
    }


# --- /etc/fstab --------------------------------------------------------------------------------


def fstab_escape(text: str) -> str:
    return text.replace("\\", "\\134").replace(" ", "\\040").replace("\t", "\\011")


def fstab_unescape(text: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


def fstab_line(plan: Plan, options: Sequence[str]) -> str:
    return " ".join(
        [
            fstab_escape(plan.source),
            fstab_escape(plan.mount),
            FSTYPES[plan.protocol],
            ",".join(options),
            "0",
            "0",
        ]
    )


def fstab_block(line: str) -> str:
    return f"{BEGIN}\n{line}\n{END}\n"


def _block_span(text: str) -> Optional[range]:
    lines = text.splitlines()
    try:
        first = lines.index(BEGIN)
        last = lines.index(END, first)
    except ValueError:
        return None
    return range(first, last + 1)


def fstab_block_of(text: str) -> Optional[str]:
    """The line inside arr's block, or None if there is no block."""
    span = _block_span(text)
    if span is None:
        return None
    inside = [x for x in text.splitlines()[span.start + 1 : span.stop - 1] if x.strip()]
    return inside[0] if inside else ""


def fstab_with_block(text: str, line: str) -> str:
    """``text`` with arr's block set to ``line``: replaced where it is, else added at the end."""
    block = fstab_block(line)
    span = _block_span(text)
    if span is None:
        base = text if not text or text.endswith("\n") else text + "\n"
        return base + ("\n" if base else "") + block
    lines = text.splitlines()
    return "\n".join([*lines[: span.start], *block.splitlines(), *lines[span.stop :]]) + "\n"


def fstab_without_block(text: str) -> str:
    span = _block_span(text)
    if span is None:
        return text
    lines = text.splitlines()
    before = lines[: span.start]
    if before and not before[-1].strip():
        before.pop()  # the empty line arr put in front of its block
    kept = before + lines[span.stop :]
    return "\n".join(kept) + "\n" if kept else ""


def other_entry_for(text: str, mount: str) -> Optional[str]:
    """A line of ``/etc/fstab`` outside arr's block that mounts something at ``mount``."""
    span = _block_span(text)
    skip = set(span) if span else set()
    for number, line in enumerate(text.splitlines()):
        if number in skip:
            continue
        fields = line.split("#", 1)[0].split()
        if len(fields) >= 2 and fstab_unescape(fields[1]).rstrip("/") == mount.rstrip("/"):
            return line.strip()
    return None


# --- what is mounted ---------------------------------------------------------------------------


@dataclass
class Mount:
    mountpoint: str
    fstype: str
    source: str
    options: str = ""
    device: str = ""
    """``major:minor``. The same share mounted anew has another one."""

    @property
    def network(self) -> bool:
        return self.fstype in NETWORK_FSTYPES

    def describe(self) -> str:
        """``nfs4 nas:/media`` for a network share, ``lokal (ext4 /dev/sda1)`` for the rest."""
        what = f"{self.fstype} {self.source}".strip()
        return what if self.network else f"lokal ({what})"


def size_text(number: float) -> str:
    """``3.2 TB``, ``850 GB``: what a person reads."""
    for unit, size in (("TB", 1000**4), ("GB", 1000**3), ("MB", 1000**2)):
        if number >= size:
            value = number / size
            return f"{value:.1f} {unit}" if value < 100 else f"{value:.0f} {unit}"
    return f"{number:.0f} B"


def parse_mountinfo(text: str) -> List[Mount]:
    """``/proc/self/mountinfo``: ``id parent maj:min root mountpoint options [tags] - fstype
    source super-options``; spaces in paths are written ``\\040``."""
    mounts: List[Mount] = []
    for line in text.splitlines():
        head, separator, tail = line.partition(" - ")
        fields, rest = head.split(), tail.split()
        if not separator or len(fields) < 6 or len(rest) < 2:
            continue
        point, source = fstab_unescape(fields[4]), fstab_unescape(rest[1])
        mounts.append(Mount(point, rest[0], source, fields[5], fields[2]))
    return mounts


def mount_of(path: str, mounts: Sequence[Mount]) -> Optional[Mount]:
    """The mount a path lives on: the deepest mount point above it (the later one, if two sit on
    the same folder)."""
    path = os.path.normpath(path)
    best: Optional[Mount] = None
    for mount in mounts:
        point = mount.mountpoint.rstrip("/") or "/"
        inside = path == point or path.startswith(point.rstrip("/") + "/")
        if inside and (best is None or len(point) >= len(best.mountpoint.rstrip("/") or "/")):
            best = mount
    return best


# --- the host ----------------------------------------------------------------------------------


@dataclass
class Result:
    rc: int
    stdout: str = ""
    stderr: str = ""

    @property
    def text(self) -> str:
        return "\n".join(x for x in (self.stdout.strip(), self.stderr.strip()) if x)


class System:
    """Everything this module needs from the host. Paths can be moved (tests) with
    ``ARR_FSTAB``, ``ARR_NAS_DIR``, ``ARR_SYSTEMD_DIR``, ``ARR_MOUNTINFO``, ``ARR_OS_RELEASE``."""

    def __init__(self) -> None:
        self.fstab = Path(os.environ.get("ARR_FSTAB") or "/etc/fstab")
        self.etc = Path(os.environ.get("ARR_NAS_DIR") or "/etc/arr")
        self.systemd = Path(os.environ.get("ARR_SYSTEMD_DIR") or "/etc/systemd/system")
        self.mountinfo = Path(os.environ.get("ARR_MOUNTINFO") or "/proc/self/mountinfo")
        self.os_release = Path(os.environ.get("ARR_OS_RELEASE") or "/etc/os-release")

    @property
    def credentials(self) -> Path:
        return self.etc / CREDENTIALS_NAME

    @property
    def dropin(self) -> Path:
        return self.systemd / DOCKER_DROPIN

    def is_root(self) -> bool:
        return os.geteuid() == 0

    def which(self, name: str) -> str:
        """The path of a program, also from the folders root has in its PATH (``mount.nfs``
        lives in /sbin, which a normal user's PATH may not list)."""
        extra = os.pathsep.join(["/usr/sbin", "/sbin", "/usr/local/sbin"])
        return shutil.which(name, path=os.environ.get("PATH", "") + os.pathsep + extra) or ""

    def run(
        self,
        args: Sequence[str],
        *,
        env: Optional[Dict[str, str]] = None,
        timeout: int = 60,
        user: Optional[int] = None,
        group: Optional[int] = None,
    ) -> Result:
        """Run a command; never raises. ``user`` and ``group`` (numbers) run it as someone else
        (needs root). That one does not get our environment: there may be passwords in it."""
        extra: Dict[str, Any] = {}
        if user is not None:
            extra = {"user": user, "group": group, "extra_groups": []}
            env = env or {"PATH": os.environ.get("PATH", "")}
        try:
            done = subprocess.run(
                list(args), capture_output=True, text=True, check=False, timeout=timeout,
                env=env, **extra,
            )  # fmt: skip
        except FileNotFoundError:
            return Result(127, "", f"{args[0]}: nicht gefunden")
        except subprocess.TimeoutExpired:
            return Result(124, "", f"{args[0]}: keine Antwort nach {timeout} Sekunden")
        except OSError as error:
            return Result(126, "", f"{args[0]}: {error}")
        return Result(done.returncode, done.stdout or "", done.stderr or "")

    def connect(self, host: str, port: int, timeout: float = 4.0) -> str:
        """ "" if the port answers, else the reason in words."""
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return ""
        except socket.gaierror:
            return f"Den Namen „{host}“ kennt das Netz nicht (stimmt die Schreibweise?)."
        except ConnectionRefusedError:
            return f"{host} antwortet, aber auf Port {port} läuft nichts (Dienst am NAS aus?)."
        except (TimeoutError, socket.timeout):
            return f"{host} antwortet nicht (aus, falsche Adresse oder eine Firewall dazwischen)."
        except OSError as error:
            return f"{host}:{port} ist nicht erreichbar ({error.strerror or error})."

    def mounts(self) -> List[Mount]:
        try:
            return parse_mountinfo(self.mountinfo.read_text(encoding="utf-8"))
        except OSError:
            return []

    def container(self) -> str:
        """``lxc``, ``docker`` … if this host is a container, else ``""``."""
        try:
            kind = Path("/run/systemd/container").read_text(encoding="utf-8").strip()
        except OSError:
            kind = os.environ.get("CONTAINER", "")
        return kind

    def os_family(self) -> str:
        """``debian``, ``rpm``, ``arch``, ``suse`` or ``""``."""
        try:
            text = self.os_release.read_text(encoding="utf-8")
        except OSError:
            return ""
        values = {}
        for line in text.splitlines():
            key, _, value = line.partition("=")
            values[key] = value.strip().strip("\"'")
        ids = f" {values.get('ID', '')} {values.get('ID_LIKE', '')} ".lower()
        for family, words in (
            ("debian", (" debian ", " ubuntu ", " raspbian ")),
            ("rpm", (" rhel ", " fedora ", " centos ")),
            ("arch", (" arch ", " archlinux ")),
            ("suse", (" suse ", " opensuse ", " sles ")),
        ):
            if any(word in ids for word in words):
                return family
        return ""


# --- helper programs ---------------------------------------------------------------------------

PACKAGES = {
    ("debian", NFS): "nfs-common",
    ("rpm", NFS): "nfs-utils",
    ("arch", NFS): "nfs-utils",
    ("suse", NFS): "nfs-client",
    ("debian", SMB): "cifs-utils",
    ("rpm", SMB): "cifs-utils",
    ("arch", SMB): "cifs-utils",
    ("suse", SMB): "cifs-utils",
}
INSTALLERS = {
    "debian": ["apt-get", "install", "-y"],
    "rpm": ["dnf", "install", "-y"],
    "arch": ["pacman", "-S", "--noconfirm"],
    "suse": ["zypper", "--non-interactive", "install"],
}


def helper_package(system: System, protocol: str) -> str:
    return PACKAGES.get((system.os_family(), protocol), "")


def install_helper(system: System, protocol: str) -> str:
    """Install the package that has ``mount.nfs`` / ``mount.cifs``. Returns "" or the reason it
    did not work."""
    family = system.os_family()
    package = PACKAGES.get((family, protocol))
    if not package:
        return (
            "Diese Linux-Art kennt arr nicht; bitte das Paket für NFS beziehungsweise SMB selbst "
            "installieren."
        )
    command = list(INSTALLERS[family])
    if family == "rpm" and not system.which("dnf"):
        command[0] = "yum"
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    result = system.run([*command, package], env=env, timeout=600)
    if result.rc != 0:
        return result.text[-400:] or f"{command[0]} schlug fehl (Code {result.rc})."
    return ""


def _plain(names: List[str]) -> List[str]:
    """Without the names that carry control characters: whoever answers at that address chooses
    them, and they would go to the terminal of root."""
    return [name for name in names if name.isprintable()]


def list_nfs_exports(system: System, host: str) -> List[str]:
    """The exports the NAS offers (``showmount -e``); empty if it cannot say."""
    if not system.which("showmount"):
        return []
    result = system.run(["showmount", "--no-headers", "-e", host], timeout=15)
    if result.rc != 0:
        return []
    # The last column says who may mount it; the path before it may have spaces.
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    return _plain([line.rsplit(None, 1)[0] for line in lines])


def list_smb_shares(system: System, host: str, user: str, password: str) -> List[str]:
    """The shares the NAS offers (``smbclient -g -L``); the password goes in through the
    environment, not through the command line. Empty if it cannot say."""
    if not system.which("smbclient"):
        return []
    env = dict(os.environ, LANG="C", LC_ALL="C")
    command = ["smbclient", "-g", "-L", host]
    if user:
        command += ["-U", user]
        env["PASSWD"] = password
    else:
        command.append("-N")
    result = system.run(command, env=env, timeout=20)
    if result.rc != 0:
        return []
    shares = []
    for line in result.stdout.splitlines():
        kind, _, rest = line.partition("|")
        name = rest.split("|", 1)[0]
        if kind == "Disk" and name and not name.endswith("$"):
            shares.append(name)
    return _plain(shares)


# --- what went wrong ---------------------------------------------------------------------------

LXC_HINT = (
    "arr läuft hier in einem Container ({kind}). Dort darf meist nicht der Container selbst "
    "einbinden, sondern der Host: unter Proxmox das NAS auf dem Host einbinden und in den "
    "Container reichen (`pct set <ID> -mp0 /pfad/auf/dem/host,mp=/srv/media`), dann hier "
    "„Ist schon eingebunden“ wählen. (Bei einem unprivilegierten Container sind die Benutzer-IDs "
    "verschoben, Proxmox rechnet 100000 drauf.)"
)


def explain_mount_error(text: str, protocol: str, container: str = "") -> List[str]:
    """Hints for what a failed ``mount`` printed, most likely cause first."""
    low = text.lower()
    hints: List[str] = []
    in_container = container not in ("", "none")
    if any(w in low for w in ("not supported by the system", "no such device", "(19)")):
        hints.append(
            "Dem Kernel fehlt die Unterstützung für "
            + ("NFS" if protocol == NFS else "SMB")
            + f" (`sudo modprobe {'nfs' if protocol == NFS else 'cifs'}`)."
        )
    if any(w in low for w in ("helper program", "wrong fs type", "bad option; for several")):
        hints.append(
            "Es fehlt das Programm zum Einbinden (Paket "
            + ("nfs-common / nfs-utils" if protocol == NFS else "cifs-utils")
            + "). arr installiert es auf Wunsch: noch einmal `arr nas` starten."
        )
    if any(w in low for w in ("only root", "must be superuser")):
        hints.append("Dafür braucht es root: `sudo arr nas`.")
    elif any(w in low for w in ("not permitted", "(1)")):
        hints.append(
            "Das Einbinden ist hier nicht erlaubt: kein root, oder ein Container beziehungsweise "
            "ein Rechner, der das nicht zulässt."
        )
    if "access denied by server" in low:
        hints.append(
            "Das NAS lässt diesen Server nicht herein: in den NFS-Rechten der Freigabe die "
            "Adresse dieses Servers eintragen (am NAS, bei „NFS-Berechtigungen“ oder „Clients“)."
        )
    if "(13)" in low or "permission denied" in low:
        hints.append(
            "Benutzername oder Passwort stimmen nicht, oder dieser Benutzer darf die Freigabe "
            "nicht öffnen (am NAS die Rechte der Freigabe prüfen)."
            if protocol == SMB
            else "Das NAS verweigert den Zugriff: Rechte der NFS-Freigabe prüfen."
        )
    if "no such file or directory" in low or "(2)" in low or "bad network name" in low:
        hints.append(
            "Den Pfad beziehungsweise die Freigabe gibt es auf dem NAS nicht. Genau so schreiben "
            "wie am NAS (Groß- und Kleinschreibung zählt)."
        )
    if any(w in low for w in ("(95)", "operation not supported", "protocol not supported")):
        hints.append(
            "Das NAS spricht eine andere SMB-Version. Probieren: `--nas-options vers=3.0`, bei "
            "ganz alten Geräten vers=2.1."
        )
    if any(
        w in low
        for w in ("timed out", "(110)", "(111)", "(112)", "(113)", "no route", "unreachable",
                  "name or service not known", "could not resolve", "keine antwort")
    ):  # fmt: skip
        hints.append(
            "Das NAS ist nicht erreichbar (aus, falsche Adresse, Firewall). Prüfen: "
            "`ping <Adresse>`."
        )
    if in_container:
        hints.append(LXC_HINT.format(kind=container or "Container"))
    if not hints:
        hints.append("Mehr steht in `dmesg | tail` und in `journalctl -b -u docker`.")
    return hints


# --- checks ------------------------------------------------------------------------------------

PROBE = r"""
import errno, os, sys
root = sys.argv[1]
folder = os.path.join(root, ".arr-check-%d" % os.getpid())
a = os.path.join(folder, "a")
b = os.path.join(folder, "b")
try:
    os.mkdir(folder)
except OSError as error:
    print("write=fail:" + os.strerror(error.errno or 0))
    sys.exit(0)
try:
    with open(a, "w") as handle:
        handle.write("arr")
    with open(a) as handle:
        back = handle.read()
    print("write=ok" if back == "arr" else "write=fail:content differs")
    try:
        os.link(a, b)
        print("link=ok" if os.stat(a).st_nlink == 2 else "link=fail:no real link")
    except OSError as error:
        print("link=fail:" + os.strerror(error.errno or 0))
except OSError as error:
    print("write=fail:" + os.strerror(error.errno or 0))
finally:
    for name in (a, b):
        try:
            os.remove(name)
        except OSError:
            pass
    try:
        os.rmdir(folder)
    except OSError:
        pass
"""


@dataclass
class Check:
    ok: Optional[bool]
    """True: fine, False: a problem, None: a note."""
    text: str


def probe(system: System, folder: str, puid: int, pgid: int) -> Dict[str, str]:
    """Write a file, read it back and hard-link it in ``folder``, as ``puid:pgid`` (as the
    services do; only root can switch to that user). Returns ``write`` and ``link`` with ``ok`` or
    ``fail:<why>``, and ``as`` with who ran it."""
    switch = system.is_root()
    result = system.run(
        [sys.executable, "-I", "-c", PROBE, folder],
        user=puid if switch else None,
        group=pgid if switch else None,
        timeout=60,
    )
    found = {"as": f"{puid}:{pgid}" if switch else "dem aktuellen Benutzer"}
    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        if key in ("write", "link"):
            found[key] = value
    if "write" not in found:
        found["write"] = "fail:" + (result.text or "keine Antwort")[:200]
    return found


def run_checks(system: System, media: str, config_root: str, puid: int, pgid: int) -> List[Check]:
    """What a NAS as the media folder has to manage, one line each."""
    checks: List[Check] = []
    mounts = system.mounts()
    here = mount_of(media, mounts)
    if here is None:
        checks.append(Check(None, f"{media}: kein Eintrag in der Liste der Einbindungen."))
    elif here.network:
        checks.append(Check(True, f"{media} liegt auf dem NAS: {here.describe()}."))
    else:
        checks.append(Check(None, f"{media} liegt nicht auf einem NAS, sondern {here.describe()}."))
    if not os.path.isdir(media):
        checks.append(Check(False, f"{media} gibt es nicht."))
        return checks
    result = probe(system, media, puid, pgid)
    who = result["as"]
    if result["write"] == "ok":
        checks.append(Check(True, f"Schreiben und Lesen klappt (als {who})."))
    else:
        why = result["write"].split(":", 1)[-1]
        checks.append(
            Check(
                False,
                f"Schreiben als {who} klappt nicht ({why}). Am NAS muss der Benutzer {puid}:{pgid} "
                "auf diese Freigabe schreiben dürfen (bei NFS zählt die Benutzer-ID, bei SMB der "
                "Benutzer der Zugangsdaten).",
            )
        )
    if result.get("link") == "ok":
        checks.append(Check(True, "Hardlinks gehen: ein Import braucht keinen doppelten Platz."))
    elif result.get("link"):
        checks.append(
            Check(
                None,
                "Hardlinks gehen hier nicht: Importe kopieren dann die Dateien, bis die Downloads "
                "nicht mehr geseedet werden, liegt alles doppelt (bei SMB normal, bei NFS nicht).",
            )
        )
    try:
        free = shutil.disk_usage(media)
        checks.append(Check(None, f"Frei: {size_text(free.free)} von {size_text(free.total)}."))
    except OSError:
        pass
    config_mount = mount_of(config_root, mounts)
    if config_mount is not None and config_mount.network:
        checks.append(
            Check(
                False,
                f"Die Einstellungen der Dienste ({config_root}) liegen auch auf einem NAS. Ihre "
                "Datenbanken (SQLite) gehen auf Netzlaufwerken kaputt: CONFIG_ROOT auf ein "
                "lokales Laufwerk legen.",
            )
        )
    else:
        checks.append(
            Check(True, "Die Einstellungen der Dienste bleiben auf dem lokalen Laufwerk.")
        )
    devices = {}
    for sub in ("downloads", "movies", "tv", "books"):
        try:
            devices[sub] = os.stat(os.path.join(media, sub)).st_dev
        except OSError:
            continue
    if len(set(devices.values())) > 1:
        checks.append(
            Check(
                False,
                "Downloads und Medien liegen auf verschiedenen Laufwerken ("
                + ", ".join(devices)
                + "): Hardlinks gehen nur auf einem. Alles unter den Medienordner legen.",
            )
        )
    return checks


# --- the guard ---------------------------------------------------------------------------------


def is_mounted(system: System, mount: str) -> bool:
    point = os.path.normpath(mount)
    return any(os.path.normpath(m.mountpoint) == point for m in system.mounts())


def require_mounted(system: System, nas: Dict[str, str]) -> None:
    """Containers that start while the NAS is missing would see an empty folder and write into
    the local disk (or an app would think the library is gone): refuse to start them."""
    mount = nas.get("mount", "") if nas else ""
    if not mount or is_mounted(system, mount):
        return
    if nas.get("protocol") == EXTERN:
        raise UserError(
            f"Der Medienordner {mount} ist nicht eingebunden (das macht bei dir der Host oder "
            "etwas Eigenes). Die Dienste würden sonst in einen leeren Ordner schreiben. Erst "
            "einbinden, dann noch einmal."
        )
    raise UserError(
        f"Das NAS ist nicht eingebunden ({nas.get('source') or '?'} → {mount}). Die Dienste "
        "würden sonst in einen leeren Ordner schreiben. Einbinden: `sudo arr nas mount` "
        "(erreichbar? `arr nas status`)."
    )
