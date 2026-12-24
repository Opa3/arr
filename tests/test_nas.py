"""The NAS assistant: addresses, the fstab block, mounting (with a fake host), the checks, the guard
against starting containers while the NAS is missing, and the way ``arr install`` uses it."""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from arrcli import nas, nascli
from arrcli.cli import main
from arrcli.config import Home, State
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.nas import EXTERN, NFS, SMB, Plan, Result
from arrcli.ui import Console, UserError

PASSWORD = "s3cret,pass word"


class FakeSystem(nas.System):
    """A host where nothing real happens: ``mount`` only writes a line into a fake mountinfo."""

    def __init__(self, tmp: Path, root: bool = True) -> None:
        super().__init__()
        self.fstab = tmp / "etc" / "fstab"
        self.etc = tmp / "etc" / "arr"
        self.systemd = tmp / "etc" / "systemd" / "system"
        self.mountinfo = tmp / "mountinfo"
        self.os_release = tmp / "os-release"
        self.fstab.parent.mkdir(parents=True, exist_ok=True)
        self.mountinfo.write_text("1 0 8:1 / / rw - ext4 /dev/sda1 rw\n", encoding="utf-8")
        self.os_release.write_text("ID=debian\n", encoding="utf-8")
        self.root = root
        self.helpers = {"mount.nfs", "mount.cifs", "systemctl", "showmount", "smbclient", "dnf"}
        self.calls: List[List[str]] = []
        self.envs: List[Optional[Dict[str, str]]] = []
        self.mount_result = Result(0)
        self.unreachable = ""
        self.kind = ""
        self.listing: Dict[str, str] = {}

    def is_root(self) -> bool:
        return self.root

    def which(self, name: str) -> str:
        return f"/usr/sbin/{name}" if name in self.helpers else ""

    def connect(self, host: str, port: int, timeout: float = 4.0) -> str:
        self.calls.append(["connect", host, str(port)])
        return self.unreachable

    def container(self) -> str:
        return self.kind

    def add_mount(self, target: str, fstype: str, source: str) -> None:
        with self.mountinfo.open("a", encoding="utf-8") as handle:
            handle.write(f"99 1 0:99 / {target} rw - {fstype} {source} rw\n")

    def run(self, args, *, env=None, timeout=60, user=None, group=None):  # type: ignore[override]
        args = list(args)
        self.calls.append(args)
        self.envs.append(env)
        name = args[0]
        if name == "mount":
            if self.mount_result.rc == 0:
                table = Path(args[2]).read_text() if args[1] == "-T" else self.fstab.read_text()
                for line in table.splitlines():
                    fields = line.split()
                    if len(fields) >= 3 and fields[1] == args[-1]:
                        fstype = "nfs4" if fields[2] == "nfs" else fields[2]
                        self.add_mount(fields[1], fstype, fields[0])
            return self.mount_result
        if name == "umount":
            kept = [x for x in self.mountinfo.read_text().splitlines() if f" {args[1]} " not in x]
            self.mountinfo.write_text("\n".join(kept) + "\n", encoding="utf-8")
            return Result(0)
        if name in ("apt-get", "pacman", "dnf", "zypper"):
            self.helpers |= {"mount.nfs", "mount.cifs"}
            return Result(0)
        if name in ("systemctl", "showmount", "smbclient"):
            return Result(0, self.listing.get(name, ""))
        return super().run(args, env=env, timeout=timeout)  # the check really writes a file


@pytest.fixture
def system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeSystem:
    fake = FakeSystem(tmp_path)
    monkeypatch.setattr(nascli, "system_for", lambda: fake)
    return fake


@pytest.fixture
def mount(tmp_path: Path) -> str:
    return str(tmp_path / "srv" / "media")


def test_somebody_else_does_not_get_our_passwords(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: List[Dict[str, str]] = []

    def run(_args: List[str], env: Dict[str, str], **_how: object) -> object:
        seen.append(env)
        return argparse.Namespace(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("ARR_NAS_PASSWORD", "geheim")
    monkeypatch.setattr("arrcli.nas.subprocess.run", run)
    nas.System().run(["true"], user=1000, group=1000)
    assert set(seen[0]) == {"PATH"}


def ctx_for(tmp_path: Path, yes: bool = True, interactive: bool = False) -> Context:
    home = Home(tmp_path / "arr")
    return Context(home, Console(assume_yes=yes, interactive=interactive), Docker(home))


def setup_args(**more: object) -> argparse.Namespace:
    return nascli.args(action="setup", **more)


# --- addresses ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "protocol", "host", "path"),
    [
        ("nfs://192.168.1.10/volume1/media", NFS, "192.168.1.10", "/volume1/media"),
        ("192.168.1.10:/volume1/media/", NFS, "192.168.1.10", "/volume1/media"),
        ("smb://nas/medien", SMB, "nas", "medien"),
        ("//nas.local/medien/filme", SMB, "nas.local", "medien/filme"),
        ("\\\\nas\\medien", SMB, "nas", "medien"),
        ("cifs://nas/My%20Media", SMB, "nas", "My Media"),
    ],
)
def test_addresses_in_every_common_form(text: str, protocol: str, host: str, path: str) -> None:
    address = nas.parse_address(text)
    assert (address.protocol, address.host, address.path) == (protocol, host, path)


@pytest.mark.parametrize(
    "text",
    ["", "nas", "nfs://nas", "nfs://nas/", "smb://nas", "smb://nas/", "nfs://a b/x", "//nas/../x",
     "nfs://[::1]/x", "http://nas/x"],
)  # fmt: skip
def test_wrong_addresses_are_refused_with_a_hint(text: str) -> None:
    with pytest.raises(UserError, match=r"nfs://|smb://|Pfad|Freigabe|Name"):
        nas.parse_address(text)


def test_mount_folders_are_simple_paths() -> None:
    assert nas.check_mount_path("/srv/media/") == "/srv/media"
    for bad in ("srv/media", "/srv/my media", "/srv/../etc", "/", "/etc", "/srv/a;b"):
        with pytest.raises(UserError):
            nas.check_mount_path(bad)


def test_a_plan_does_not_show_its_password() -> None:
    plan = Plan(SMB, "nas", "medien", user="alex", password=PASSWORD)
    assert PASSWORD not in repr(plan)
    assert PASSWORD not in json.dumps(plan.state_entry())
    assert plan.source == "//nas/medien"
    assert Plan(NFS, "nas", "/vol/media").source == "nas:/vol/media"


# --- options and the fstab line ----------------------------------------------------------------


def test_nfs_line_waits_for_the_network_and_never_stops_the_boot() -> None:
    plan = Plan(NFS, "nas", "/volume1/media", mount="/srv/media")
    options = nas.mount_options(plan, Path("/etc/arr/nas.credentials"), 1000, 1000)
    assert options == ["_netdev", "nofail", "x-systemd.mount-timeout=30"]
    assert nas.fstab_line(plan, options) == (
        "nas:/volume1/media /srv/media nfs _netdev,nofail,x-systemd.mount-timeout=30 0 0"
    )


def test_smb_line_has_the_login_in_a_file_and_the_owner_of_the_services() -> None:
    plan = Plan(SMB, "nas", "My Media", mount="/srv/media", user="alex", password=PASSWORD)
    options = nas.mount_options(plan, Path("/etc/arr/nas.credentials"), 1001, 1002)
    line = nas.fstab_line(plan, options)
    assert line.startswith(
        "//nas/My\\040Media /srv/media cifs credentials=/etc/arr/nas.credentials,"
    )
    for wanted in ("uid=1001", "gid=1002", "forceuid", "forcegid", "file_mode=0664", "nofail"):
        assert wanted in options
    assert PASSWORD not in line and "alex" not in line


def test_a_guest_share_has_no_credentials_file() -> None:
    plan = Plan(SMB, "nas", "public", mount="/srv/media")
    options = nas.mount_options(plan, Path("/etc/arr/nas.credentials"), 1000, 1000)
    assert "guest" in options and not any(o.startswith("credentials") for o in options)


def test_own_options_are_added_but_never_a_password() -> None:
    plan = Plan(SMB, "nas", "m", user="u", options="vers=2.1, noserverino")
    options = nas.mount_options(plan, Path("/x"), 1, 1)
    assert "vers=2.1" in options and "noserverino" in options
    for bad in ("password=abc", "user=me", "credentials=/x", "a b", "vers=3.0;rm"):
        with pytest.raises(UserError):
            nas.extra_options(bad)


# --- the block in /etc/fstab -------------------------------------------------------------------

OLD = "UUID=1234 / ext4 defaults 0 1\n# my swap\n/swapfile none swap sw 0 0\n"


def test_the_block_is_added_replaced_and_removed_without_touching_the_rest() -> None:
    first = nas.fstab_with_block(OLD, "nas:/a /srv/media nfs nofail 0 0")
    assert first.startswith(OLD) and nas.fstab_block_of(first) == "nas:/a /srv/media nfs nofail 0 0"
    second = nas.fstab_with_block(first, "nas:/b /srv/media nfs nofail 0 0")
    assert second.count(nas.BEGIN) == 1 and "nas:/a" not in second and "nas:/b" in second
    assert second.startswith(OLD)
    assert nas.fstab_without_block(second) == OLD
    assert nas.fstab_without_block(OLD) == OLD
    assert nas.fstab_block_of(OLD) is None


def test_the_block_works_in_an_empty_file() -> None:
    text = nas.fstab_with_block("", "x /m nfs nofail 0 0")
    assert text == f"{nas.BEGIN}\nx /m nfs nofail 0 0\n{nas.END}\n"
    assert nas.fstab_without_block(text) == ""


def test_an_entry_of_your_own_for_the_same_folder_is_found() -> None:
    mine = OLD + "nas:/old /srv/media nfs defaults 0 0\n"
    assert nas.other_entry_for(mine, "/srv/media") == "nas:/old /srv/media nfs defaults 0 0"
    assert nas.other_entry_for(mine, "/srv/other") is None
    assert nas.other_entry_for(mine + "# nas:/old /srv/x nfs defaults 0 0\n", "/srv/x") is None
    inside = nas.fstab_with_block(OLD, "nas:/a /srv/media nfs nofail 0 0")
    assert nas.other_entry_for(inside, "/srv/media") is None  # arr's own block is not "another"


# --- what is mounted ---------------------------------------------------------------------------

MOUNTINFO = r"""
22 28 0:21 / /proc rw,relatime shared:12 - proc proc rw
28 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw,errors=remount-ro
40 28 0:35 / /srv/media rw,relatime shared:30 - nfs4 192.168.1.10:/volume1/media rw,vers=4.2
41 40 0:36 / /srv/media/with\040space rw - tmpfs tmpfs rw
42 28 0:37 / /mnt/share rw - cifs //nas/medien rw,vers=3.1.1
"""


def test_mountinfo_is_read_and_the_deepest_mount_wins() -> None:
    mounts = nas.parse_mountinfo(MOUNTINFO)
    here = nas.mount_of("/srv/media/movies/x.mkv", mounts)
    assert here is not None and here.fstype == "nfs4" and here.network
    assert here.source == "192.168.1.10:/volume1/media"
    assert nas.mount_of("/srv/media/with space/a", mounts).fstype == "tmpfs"  # type: ignore[union-attr]
    assert nas.mount_of("/srv/mediafoo", mounts).mountpoint == "/"  # type: ignore[union-attr]
    assert nas.mount_of("/opt/arr", mounts).network is False  # type: ignore[union-attr]
    assert nas.mount_of("/mnt/share", mounts).fstype == "cifs"  # type: ignore[union-attr]
    assert "lokal (ext4" in nas.mount_of("/opt", mounts).describe()  # type: ignore[union-attr]


def test_sizes_are_written_the_way_a_person_reads_them() -> None:
    assert nas.size_text(3.2e12) == "3.2 TB"
    assert nas.size_text(850e9) == "850 GB"
    assert nas.size_text(8.4e9) == "8.4 GB"
    assert nas.size_text(12e6) == "12.0 MB"
    assert nas.size_text(12) == "12 B"


# --- what went wrong ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "protocol", "word"),
    [
        ("mount error(13): Permission denied", SMB, "Passwort"),
        ("mount.nfs: access denied by server while mounting nas:/x", NFS, "NFS-Rechten"),
        ("mount.nfs: mounting nas:/x failed, reason given by server: No such file or directory",
         NFS, "Pfad"),
        ("mount error(112): Host is down", SMB, "nicht erreichbar"),
        ("mount error(95): Operation not supported", SMB, "vers=3.0"),
        ("mount: wrong fs type, bad option; for several filesystems (e.g. nfs, cifs) "
         "you might need a /sbin/mount.<type> helper program", NFS, "Programm"),
        ("mount error: cifs filesystem not supported by the system", SMB, "modprobe cifs"),
        ("mount: only root can do that", NFS, "sudo"),
    ],
)  # fmt: skip
def test_mount_errors_come_with_a_cause_and_a_fix(text: str, protocol: str, word: str) -> None:
    assert word in " ".join(nas.explain_mount_error(text, protocol))


def test_not_permitted_is_explained_with_and_without_a_container() -> None:
    plain = " ".join(nas.explain_mount_error("mount.nfs: Operation not permitted", NFS, ""))
    assert "nicht erlaubt" in plain and "Proxmox" not in plain
    boxed = " ".join(nas.explain_mount_error("mount.nfs: Operation not permitted", NFS, "lxc"))
    assert "Proxmox" in boxed and "(lxc)" in boxed


def test_inside_a_container_the_hint_points_to_the_host() -> None:
    hints = nas.explain_mount_error("mount.nfs: Operation not permitted", NFS, "lxc")
    assert any("Proxmox" in h and "pct set" in h for h in hints)
    plain = nas.explain_mount_error("mount error(13): Permission denied", SMB, "")
    assert not any("Proxmox" in h for h in plain)


# --- listing the NAS's shares ------------------------------------------------------------------


def test_nfs_exports_are_read_from_showmount(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    fake.listing["showmount"] = "/volume1/media 192.168.1.0/24\n/volume1/backup *\n"
    assert nas.list_nfs_exports(fake, "nas") == ["/volume1/media", "/volume1/backup"]
    fake.helpers.discard("showmount")
    assert nas.list_nfs_exports(fake, "nas") == []


def test_an_nfs_path_may_have_spaces(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    fake.listing["showmount"] = "/volume1/My Media 192.168.1.0/24\n/volume1/tv       (everyone)\n"
    assert nas.list_nfs_exports(fake, "nas") == ["/volume1/My Media", "/volume1/tv"]
    assert nas.parse_address("nfs://nas/volume1/My Media").path == "/volume1/My Media"


def test_names_with_control_characters_do_not_reach_the_terminal(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    evil = "a\x1b]52;c;Y3VybA==\x07\x1b[2K"
    fake.listing["showmount"] = f"/volume1/media *\n/{evil} *\n"
    fake.listing["smbclient"] = f"Disk|{evil}|x\nDisk|Müsik und mehr|\n"
    assert nas.list_nfs_exports(fake, "nas") == ["/volume1/media"]
    assert nas.list_smb_shares(fake, "nas", "", "") == ["Müsik und mehr"]


def test_smb_shares_are_listed_with_the_password_in_the_environment(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    fake.listing["smbclient"] = "Disk|medien|Filme\nDisk|IPC$|\nIPC|IPC$|x\nDisk|backup|\n"
    assert nas.list_smb_shares(fake, "nas", "alex", PASSWORD) == ["medien", "backup"]
    command, env = fake.calls[-1], fake.envs[-1]
    assert PASSWORD not in " ".join(command) and env is not None and env["PASSWD"] == PASSWORD
    nas.list_smb_shares(fake, "nas", "", "")
    assert "-N" in fake.calls[-1]


# --- the checks --------------------------------------------------------------------------------


def test_the_checks_write_as_a_file_and_link_it(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    media = tmp_path / "media"
    (media / "movies").mkdir(parents=True)
    fake.add_mount(str(media), "nfs4", "nas:/media")
    checks = nas.run_checks(fake, str(media), str(tmp_path / "config"), os.getuid(), os.getgid())
    text = "\n".join(c.text for c in checks)
    assert all(c.ok is not False for c in checks), text
    assert "liegt auf dem NAS" in text and "Hardlinks gehen" in text
    assert not list(media.glob(".arr-check-*"))  # nothing is left behind


def test_the_checks_name_the_problem_when_writing_fails(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    media = tmp_path / "media"
    media.mkdir()
    media.chmod(0o500)
    if os.geteuid() == 0:
        pytest.skip("root can write anywhere")
    checks = nas.run_checks(fake, str(media), str(tmp_path / "config"), 1000, 1000)
    failed = [c for c in checks if c.ok is False]
    assert failed and "Benutzer 1000:1000" in failed[0].text
    media.chmod(0o700)


def test_without_hardlinks_the_check_says_what_that_means(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSystem(tmp_path)
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setattr(
        nas,
        "probe",
        lambda *a: {"as": "1:1", "write": "ok", "link": "fail:Operation not supported"},
    )
    checks = nas.run_checks(fake, str(media), str(tmp_path / "config"), 1, 1)
    note = next(c for c in checks if "Hardlinks" in c.text)
    assert note.ok is None and "kopieren" in note.text


def test_the_settings_must_not_live_on_the_nas(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    media, config = tmp_path / "media", tmp_path / "config"
    media.mkdir()
    config.mkdir()
    fake.add_mount(str(media), "nfs4", "nas:/media")
    fake.add_mount(str(config), "cifs", "//nas/config")
    checks = nas.run_checks(fake, str(media), str(config), os.getuid(), os.getgid())
    assert any(c.ok is False and "SQLite" in c.text for c in checks)


def test_downloads_and_media_on_two_drives_are_a_problem(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    media = tmp_path / "media"
    (media / "movies").mkdir(parents=True)
    (media / "downloads").symlink_to("/dev/shm")  # another file system
    checks = nas.run_checks(fake, str(media), str(tmp_path / "c"), os.getuid(), os.getgid())
    assert any(c.ok is False and "verschiedenen Laufwerken" in c.text for c in checks)


# --- the guard ---------------------------------------------------------------------------------


def test_the_guard_lets_things_start_only_with_the_nas_there(tmp_path: Path) -> None:
    fake = FakeSystem(tmp_path)
    entry = {"protocol": NFS, "source": "nas:/media", "mount": "/srv/media"}
    nas.require_mounted(fake, {})  # no NAS configured: nothing to guard
    with pytest.raises(UserError, match=r"nicht eingebunden.*arr nas mount"):
        nas.require_mounted(fake, entry)
    fake.add_mount("/srv/media", "nfs4", "nas:/media")
    nas.require_mounted(fake, entry)
    with pytest.raises(UserError, match="Host"):
        nas.require_mounted(fake, {"protocol": EXTERN, "source": "", "mount": "/srv/other"})


def test_docker_compose_will_not_start_containers_without_the_nas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text("1 0 8:1 / / rw - ext4 /dev/sda1 rw\n", encoding="utf-8")
    monkeypatch.setenv("ARR_MOUNTINFO", str(mountinfo))
    home = Home(tmp_path / "arr")
    home.save_state(
        State(packages=["audiobooks"], nas={"protocol": NFS, "source": "n:/m", "mount": "/srv/m"})
    )
    home.save_env({"PUID": "1000", "PGID": "1000"})
    ran: List[List[str]] = []
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    docker = Docker(home)
    for word in ("up", "start", "restart"):
        with pytest.raises(UserError, match="NAS ist nicht eingebunden"):
            docker.compose(word, "-d")
    assert ran == []
    docker.compose("stop")  # stopping and looking is always allowed
    docker.compose("ps")
    assert len(ran) == 2
    mountinfo.write_text(mountinfo.read_text() + "5 1 0:5 / /srv/m rw - nfs4 n:/m rw\n")
    docker.compose("up", "-d")
    assert ran[-1][-2:] == ["up", "-d"]


# --- the assistant: setup ----------------------------------------------------------------------


def test_nfs_setup_mounts_first_then_writes_fstab_and_the_docker_wait(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    ctx = ctx_for(tmp_path)
    code = nascli.cmd_nas(
        ctx, setup_args(nas="nfs://192.168.1.10/volume1/media", mount=mount, puid=1000, pgid=1000)
    )
    assert code == 0
    line = f"192.168.1.10:/volume1/media {mount} nfs _netdev,nofail,x-systemd.mount-timeout=30 0 0"
    assert nas.fstab_block_of(system.fstab.read_text()) == line
    assert system.dropin.read_text().endswith(f"RequiresMountsFor={mount}\n")
    assert ["systemctl", "daemon-reload"] in system.calls
    # the test mount reads a file of its own: /etc/fstab was written only afterwards
    mounting = next(c for c in system.calls if c[0] == "mount")
    assert mounting[1] == "-T" and mounting[3] == mount
    assert system.calls.index(mounting) < system.calls.index(["systemctl", "daemon-reload"])
    assert nas.is_mounted(system, mount)
    assert not system.credentials.exists()  # NFS has no login


def test_smb_setup_keeps_the_password_out_of_fstab_and_off_every_command_line(
    tmp_path: Path, system: FakeSystem, mount: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_NAS_PASSWORD", PASSWORD)
    code = nascli.cmd_nas(
        ctx_for(tmp_path),
        setup_args(nas="smb://nas/medien", mount=mount, nas_user="alex", puid=1001, pgid=1002),
    )
    assert code == 0
    creds = system.credentials
    assert creds.read_text() == f"username=alex\npassword={PASSWORD}\n"
    assert stat.S_IMODE(creds.stat().st_mode) == 0o600
    fstab = system.fstab.read_text()
    assert PASSWORD not in fstab and f"credentials={creds}" in fstab and "uid=1001" in fstab
    assert all(PASSWORD not in " ".join(call) for call in system.calls)


def test_a_smb_login_without_a_password_needs_one(
    tmp_path: Path, system: FakeSystem, mount: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ARR_NAS_PASSWORD", raising=False)
    with pytest.raises(UserError, match="ARR_NAS_PASSWORD"):
        nascli.cmd_nas(
            ctx_for(tmp_path), setup_args(nas="smb://nas/m", mount=mount, nas_user="alex")
        )


def test_a_failed_mount_changes_nothing_and_says_why(
    tmp_path: Path, system: FakeSystem, mount: str, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setenv("ARR_NAS_PASSWORD", PASSWORD)
    system.fstab.write_text(OLD, encoding="utf-8")
    system.mount_result = Result(32, "", "mount error(13): Permission denied")
    with pytest.raises(UserError, match="nichts geändert"):
        nascli.cmd_nas(
            ctx_for(tmp_path),
            setup_args(nas="smb://nas/medien", mount=mount, nas_user="alex", puid=1, pgid=1),
        )
    assert system.fstab.read_text() == OLD
    assert not system.credentials.exists()  # the login of a failed try is not kept
    assert not system.dropin.exists()
    err = capsys.readouterr()
    assert "Benutzername oder Passwort" in err.out and PASSWORD not in err.out + err.err


def test_a_failed_try_gives_the_old_login_back(
    tmp_path: Path, system: FakeSystem, mount: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_NAS_PASSWORD", "old-pass")
    args = dict(nas="smb://nas/medien", mount=mount, nas_user="alex", puid=1, pgid=1)
    nascli.cmd_nas(ctx_for(tmp_path), setup_args(**args))
    old = system.credentials.read_text()
    system.run(["umount", mount])
    monkeypatch.setenv("ARR_NAS_PASSWORD", "new-wrong-pass")
    system.mount_result = Result(32, "", "mount error(13): Permission denied")
    with pytest.raises(UserError):
        nascli.cmd_nas(ctx_for(tmp_path), setup_args(**args))
    assert system.credentials.read_text() == old
    assert stat.S_IMODE(system.credentials.stat().st_mode) == 0o600


def test_switching_to_a_share_without_a_login_removes_the_old_login(
    tmp_path: Path, system: FakeSystem, mount: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ARR_NAS_PASSWORD", PASSWORD)
    nascli.cmd_nas(
        ctx_for(tmp_path),
        setup_args(nas="smb://nas/medien", mount=mount, nas_user="alex", puid=1, pgid=1),
    )
    assert system.credentials.exists()
    system.run(["umount", mount])
    nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="nfs://nas/media", mount=mount))
    assert not system.credentials.exists()


def test_an_unreachable_nas_is_reported_before_anything_is_tried(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    system.unreachable = "nas antwortet nicht (aus, falsche Adresse oder eine Firewall dazwischen)."
    with pytest.raises(UserError, match="antwortet nicht"):
        nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="nfs://nas/media", mount=mount))
    assert not any(c[0] == "mount" for c in system.calls)


def test_an_entry_of_your_own_in_fstab_is_never_overwritten(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    mine = OLD + f"nas:/old {mount} nfs defaults 0 0\n"
    system.fstab.write_text(mine, encoding="utf-8")
    with pytest.raises(UserError, match="schon ein Eintrag"):
        nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="nfs://nas/media", mount=mount))
    assert system.fstab.read_text() == mine


def test_something_else_already_mounted_there_is_not_covered_up(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    system.add_mount(mount, "ext4", "/dev/sdb1")
    with pytest.raises(UserError, match="schon etwas anderes"):
        nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="nfs://nas/media", mount=mount))
    assert not any(c[0] == "mount" for c in system.calls)


def test_files_in_the_folder_are_only_covered_up_if_you_say_so(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    Path(mount).mkdir(parents=True)
    (Path(mount) / "old.mkv").write_text("x")
    with pytest.raises(UserError, match="Abgebrochen"):
        nascli.cmd_nas(ctx_for(tmp_path, yes=False), setup_args(nas="nfs://nas/media", mount=mount))
    assert (Path(mount) / "old.mkv").exists() and not system.fstab.exists()
    assert nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="nfs://nas/media", mount=mount)) == 0


def test_mounting_needs_root(tmp_path: Path, system: FakeSystem, mount: str) -> None:
    system.root = False
    with pytest.raises(UserError, match="sudo arr nas"):
        nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="nfs://nas/media", mount=mount))


def test_a_missing_helper_program_is_installed_after_asking(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    system.helpers.discard("mount.nfs")
    assert nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="nfs://nas/media", mount=mount)) == 0
    assert ["apt-get", "install", "-y", "nfs-common"] in system.calls


@pytest.mark.parametrize(
    ("family", "command"),
    [
        ("ID=arch", ["pacman", "-S", "--noconfirm", "cifs-utils"]),
        ("ID=fedora", ["dnf", "install", "-y", "cifs-utils"]),
        (
            "ID=opensuse-leap\nID_LIKE=suse",
            ["zypper", "--non-interactive", "install", "cifs-utils"],
        ),
        ("ID=ubuntu\nID_LIKE=debian", ["apt-get", "install", "-y", "cifs-utils"]),
    ],
)
def test_the_helper_comes_from_the_package_manager_of_the_distribution(
    tmp_path: Path, system: FakeSystem, mount: str, family: str, command: List[str]
) -> None:
    system.helpers.discard("mount.cifs")
    system.os_release.write_text(family + "\n", encoding="utf-8")
    nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="smb://nas/media", mount=mount))
    assert command in system.calls


def test_an_unknown_distribution_gets_a_plain_message(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    system.helpers.discard("mount.nfs")
    system.os_release.write_text("ID=nixos\n", encoding="utf-8")
    with pytest.raises(UserError, match=r"mount\.nfs"):
        nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas="nfs://nas/media", mount=mount))


def test_without_a_terminal_and_without_flags_the_assistant_says_what_to_pass(
    tmp_path: Path, system: FakeSystem
) -> None:
    with pytest.raises(UserError, match="--nas ADRESSE"):
        nascli.cmd_nas(ctx_for(tmp_path), setup_args())


def test_docker_wait_can_be_switched_off_and_the_old_dropin_goes(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    args = dict(nas="nfs://nas/media", mount=mount)
    nascli.cmd_nas(ctx_for(tmp_path), setup_args(**args))
    assert system.dropin.exists()
    nascli.cmd_nas(ctx_for(tmp_path), setup_args(nas_docker_wait="no", **args))
    assert not system.dropin.exists()
    assert nas.fstab_block_of(system.fstab.read_text()) is not None  # the second run: same block
    assert system.fstab.read_text().count(nas.BEGIN) == 1


def test_a_second_run_with_the_same_nas_does_not_mount_again(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    args = dict(nas="nfs://nas/media", mount=mount)
    nascli.cmd_nas(ctx_for(tmp_path), setup_args(**args))
    mounts_before = [c for c in system.calls if c[0] == "mount"]
    nascli.cmd_nas(ctx_for(tmp_path), setup_args(**args))
    assert [c for c in system.calls if c[0] == "mount"] == mounts_before
    assert (system.fstab.parent / "fstab.arr-backup").exists()


def test_a_nas_that_is_mounted_from_outside_is_only_watched(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    ctx = ctx_for(tmp_path)
    plan = Plan(EXTERN, mount=mount)
    with pytest.raises(UserError, match="nichts eingebunden"):
        nascli.apply(ctx, system, plan, 1000, 1000)
    system.add_mount(mount, "9p", "host-share")
    Path(mount).mkdir(parents=True, exist_ok=True)
    nascli.apply(ctx, system, plan, 1000, 1000)
    assert not system.fstab.exists() and not any(c[0] == "mount" for c in system.calls)


# --- the assistant: asking ---------------------------------------------------------------------


@pytest.fixture
def typed(monkeypatch: pytest.MonkeyPatch):
    """Answer the questions of the assistant in order; passwords come from a second list."""

    def start(answers: List[str], secrets: Optional[List[str]] = None) -> List[str]:
        words, hidden, prompts = iter(answers), iter(secrets or []), []

        def fake_input(prompt: str = "") -> str:
            prompts.append(prompt)
            return next(words)

        monkeypatch.setattr("builtins.input", fake_input)
        monkeypatch.setattr("getpass.getpass", lambda prompt="": next(hidden))
        return prompts

    return start


def test_the_assistant_asks_protocol_address_share_and_folder(
    tmp_path: Path, system: FakeSystem, mount: str, typed, capsys: pytest.CaptureFixture[str]
) -> None:
    system.listing["showmount"] = "/volume1/backup *\n/volume1/media *\n"
    prompts = typed(
        [
            "1",  # NFS
            "192.168.1.10",  # address
            "2",  # the second export
            mount,  # where
            "j",  # Docker waits
            "j",  # go
        ]
    )
    code = nascli.cmd_nas(
        ctx_for(tmp_path, yes=False, interactive=True), setup_args(puid=1, pgid=1)
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "1) /volume1/backup" in out and "2) /volume1/media" in out
    assert "Das passiert" in out and "ein Block von arr" in out
    assert ["connect", "192.168.1.10", "2049"] in system.calls
    assert any("Adresse des NAS" in p for p in prompts)
    assert nas.fstab_block_of(system.fstab.read_text()).startswith("192.168.1.10:/volume1/media")  # type: ignore[union-attr]


def test_the_assistant_asks_the_smb_login_and_lists_the_shares_with_it(
    tmp_path: Path, system: FakeSystem, mount: str, typed
) -> None:
    system.listing["smbclient"] = "Disk|medien|\nDisk|fotos|\n"
    typed(["2", "nas", "alex", "1", mount, "j", "j"], secrets=[PASSWORD])
    code = nascli.cmd_nas(
        ctx_for(tmp_path, yes=False, interactive=True), setup_args(puid=1, pgid=1)
    )
    assert code == 0
    assert system.credentials.read_text() == f"username=alex\npassword={PASSWORD}\n"
    smb = next(c for c in system.calls if c[0] == "smbclient")
    assert PASSWORD not in " ".join(smb) and "-U" in smb


def test_an_unreachable_address_can_be_corrected(
    tmp_path: Path, system: FakeSystem, mount: str, typed
) -> None:
    system.unreachable = "weg"
    typed(["1", "typo", "n", "nas", "/vol/media", mount, "j", "j"])
    # NFS. A name that does not answer, "do not go on with it". Another name; it also fails
    # (the fake answers the same), so go on with it anyway: the assistant never forbids.
    original = system.connect
    system.connect = lambda host, port, timeout=4.0: (  # type: ignore[method-assign]
        "weg" if host == "typo" else original(host, port, timeout)
    )
    system.unreachable = ""
    code = nascli.cmd_nas(
        ctx_for(tmp_path, yes=False, interactive=True), setup_args(puid=1, pgid=1)
    )
    assert code == 0 and "nas:/vol/media" in system.fstab.read_text()
    assert ["connect", "nas", "2049"] in system.calls


def test_the_assistant_can_be_cancelled_at_the_summary(
    tmp_path: Path, system: FakeSystem, mount: str, typed
) -> None:
    typed(["1", "nas", "/vol/media", mount, "j", "n"])
    code = nascli.cmd_nas(
        ctx_for(tmp_path, yes=False, interactive=True), setup_args(puid=1, pgid=1)
    )
    assert code == 1 and not system.fstab.exists()
    assert not any(c[0] == "mount" for c in system.calls)


# --- status, check, mount, remove --------------------------------------------------------------


def configured(tmp_path: Path, system: FakeSystem, mount: str) -> Context:
    ctx = ctx_for(tmp_path)
    nascli.cmd_nas(ctx, setup_args(nas="nfs://nas/media", mount=mount, puid=1, pgid=1))
    return ctx


def test_status_shows_the_state_and_fails_when_the_nas_is_gone(
    tmp_path: Path, system: FakeSystem, mount: str, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = configured(tmp_path, system, mount)
    capsys.readouterr()
    assert nascli.cmd_nas(ctx, nascli.args(action="status")) == 0
    out = capsys.readouterr().out
    assert "Eingebunden." in out and "nfs4 nas:/media" in out and "Docker wartet:  ja" in out
    system.run(["umount", mount])
    assert nascli.cmd_nas(ctx, nascli.args(action="status")) == 1
    assert "NICHT eingebunden" in capsys.readouterr().err


def test_arr_nas_without_an_action_is_status_or_the_assistant(
    tmp_path: Path, system: FakeSystem, mount: str, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = ctx_for(tmp_path)
    # nothing set up and no terminal: the assistant would have to ask, so it says what to pass
    with pytest.raises(UserError, match="--nas"):
        nascli.cmd_nas(ctx, nascli.args())
    configured(tmp_path, system, mount)
    capsys.readouterr()
    assert nascli.cmd_nas(ctx, nascli.args()) == 0  # set up: it shows the state
    assert "Eingebunden." in capsys.readouterr().out


def test_mount_again_mounts_and_starts_docker_that_waited(
    tmp_path: Path, system: FakeSystem, mount: str
) -> None:
    ctx = configured(tmp_path, system, mount)
    system.run(["umount", mount])
    system.calls.clear()
    assert nascli.cmd_nas(ctx, nascli.args(action="mount")) == 0
    assert ["mount", mount] in system.calls and nas.is_mounted(system, mount)
    assert ["systemctl", "start", "docker"] in system.calls  # its fake answer is not "active"


def test_a_failing_remount_explains_itself(
    tmp_path: Path, system: FakeSystem, mount: str, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = configured(tmp_path, system, mount)
    system.run(["umount", mount])
    system.mount_result = Result(32, "", "mount.nfs: Connection timed out")
    assert nascli.cmd_nas(ctx, nascli.args(action="mount")) == 1
    assert "nicht erreichbar" in capsys.readouterr().out


def test_remove_takes_everything_arr_added_and_nothing_else(
    tmp_path: Path, system: FakeSystem, mount: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    system.fstab.write_text(OLD, encoding="utf-8")
    monkeypatch.setenv("ARR_NAS_PASSWORD", PASSWORD)
    ctx = ctx_for(tmp_path)
    nascli.cmd_nas(ctx, setup_args(nas="smb://nas/m", mount=mount, nas_user="e", puid=1, pgid=1))
    assert system.credentials.exists() and system.dropin.exists()
    assert nascli.cmd_nas(ctx, nascli.args(action="remove")) == 0
    assert system.fstab.read_text() == OLD
    assert not system.credentials.exists() and not system.dropin.exists()
    assert not nas.is_mounted(system, mount)
    with pytest.raises(UserError, match="nichts zu entfernen"):
        nascli.cmd_nas(ctx, nascli.args(action="remove"))


def test_remove_refuses_while_services_run(
    tmp_path: Path, system: FakeSystem, mount: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = ctx_for(tmp_path)
    ctx.home.save_state(State(packages=["audiobooks"]))
    ctx.home.save_env({"MEDIA_ROOT": mount, "CONFIG_ROOT": str(tmp_path / "c"), "PUID": "1",
                       "PGID": "1", "TZ": "UTC"})  # fmt: skip
    nascli.cmd_nas(ctx, setup_args(nas="nfs://nas/media", mount=mount))
    monkeypatch.setattr(Docker, "running", lambda self: ["radarr"])
    with pytest.raises(UserError, match="arr stop"):
        nascli.cmd_nas(ctx, nascli.args(action="remove"))
    assert nas.fstab_block_of(system.fstab.read_text()) is not None


def test_check_runs_the_checks_for_the_media_folder(
    tmp_path: Path, system: FakeSystem, mount: str, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = configured(tmp_path, system, mount)
    capsys.readouterr()
    assert nascli.cmd_nas(ctx, nascli.args(action="check", puid=os.getuid(), pgid=os.getgid())) == 0
    out = capsys.readouterr().out
    assert "Schreiben und Lesen klappt" in out and "Hardlinks gehen" in out


# --- setup on an installed arr -----------------------------------------------------------------


def installed(tmp_path: Path, mount: str, running: Optional[List[str]] = None) -> Context:
    ctx = ctx_for(tmp_path)
    ctx.home.save_state(State(packages=["audiobooks"]))
    ctx.home.save_env(
        {"MEDIA_ROOT": mount, "CONFIG_ROOT": str(tmp_path / "config"), "PUID": str(os.getuid()),
         "PGID": str(os.getgid()), "TZ": "UTC"}
    )  # fmt: skip
    return ctx


@pytest.fixture
def docker_calls(monkeypatch: pytest.MonkeyPatch) -> List[tuple]:
    seen: List[tuple] = []
    monkeypatch.setattr(
        Docker, "compose", lambda self, *a, capture=False, check=True: seen.append(a) or ""
    )
    monkeypatch.setattr(Docker, "validate", lambda self: None)
    monkeypatch.setattr(Docker, "running", lambda self: ["radarr"])
    return seen


def test_setup_on_an_installed_arr_remembers_the_nas_and_restarts_the_services(
    tmp_path: Path, system: FakeSystem, mount: str, docker_calls: List[tuple]
) -> None:
    ctx = installed(tmp_path, mount)
    code = nascli.cmd_nas(ctx, setup_args(nas="nfs://nas/media", mount=mount))
    assert code == 0
    saved = ctx.home.load_state().nas
    assert saved == {"protocol": NFS, "source": "nas:/media", "mount": mount}
    assert "password" not in json.dumps(saved)
    assert ("stop",) in docker_calls and ("up", "-d") in docker_calls  # they see the NAS only now
    assert (Path(mount) / "books").is_dir()  # the folders of the services, on the NAS


def test_a_new_media_folder_is_written_to_env_and_the_old_media_are_mentioned(
    tmp_path: Path, system: FakeSystem, mount: str, docker_calls: List[tuple],
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    ctx = installed(tmp_path, str(tmp_path / "old-media"))
    other = str(tmp_path / "srv" / "nas")
    assert nascli.cmd_nas(ctx, setup_args(nas="nfs://nas/media", mount=other)) == 0
    assert ctx.home.env()["MEDIA_ROOT"] == other
    out = capsys.readouterr().out
    assert "rsync -a" in out and "old-media" in out


def test_setup_before_install_says_how_to_go_on(
    tmp_path: Path, system: FakeSystem, mount: str, capsys: pytest.CaptureFixture[str]
) -> None:
    ctx = ctx_for(tmp_path)
    assert nascli.cmd_nas(ctx, setup_args(nas="nfs://nas/media", mount=mount, puid=1, pgid=1)) == 0
    assert f"arr install --media-dir {mount}" in capsys.readouterr().out
    assert not ctx.home.installed()


# --- arr install -------------------------------------------------------------------------------


@pytest.fixture
def quiet_docker(monkeypatch: pytest.MonkeyPatch) -> List[tuple]:
    seen: List[tuple] = []
    monkeypatch.setattr(Docker, "problems", staticmethod(lambda: []))
    monkeypatch.setattr(Docker, "validate", lambda self: None)
    monkeypatch.setattr(
        Docker, "compose", lambda self, *a, capture=False, check=True: seen.append(a) or ""
    )
    return seen


COMMON = ["--puid", str(os.getuid()), "--pgid", str(os.getgid()), "--tz", "Europe/Berlin"]


def test_install_with_a_nas_mounts_it_and_remembers_it(
    tmp_path: Path, system: FakeSystem, mount: str, quiet_docker: List[tuple]
) -> None:
    home = tmp_path / "arr"
    code = main(
        ["--home", str(home), "-y", "install", "--packages", "audiobooks", "--no-start",
         "--nas", "nfs://192.168.1.10/volume1/media", "--media-dir", mount, *COMMON]
    )  # fmt: skip
    assert code == 0
    assert json.loads((home / "arr.json").read_text())["nas"] == {
        "protocol": NFS, "source": "192.168.1.10:/volume1/media", "mount": mount,
    }  # fmt: skip
    assert f"MEDIA_ROOT={mount}" in (home / ".env").read_text()
    assert nas.fstab_block_of(system.fstab.read_text()) is not None
    assert (Path(mount) / "books").is_dir()
    assert "password" not in (home / "arr.json").read_text().lower()


def test_install_with_a_nas_that_does_not_work_writes_no_files(
    tmp_path: Path, system: FakeSystem, mount: str, quiet_docker: List[tuple]
) -> None:
    system.mount_result = Result(32, "", "mount.nfs: access denied by server")
    home = tmp_path / "arr"
    code = main(
        ["--home", str(home), "-y", "install", "--packages", "audiobooks", "--no-start",
         "--nas", "nfs://nas/media", "--media-dir", mount, *COMMON]
    )  # fmt: skip
    assert code == 1 and not (home / "arr.json").exists()


def test_install_asks_whether_the_media_are_on_a_nas_only_without_media_dir(
    tmp_path: Path, system: FakeSystem, mount: str, quiet_docker: List[tuple], typed,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(
        "arrcli.cli.Console",
        lambda assume_yes=False: Console(assume_yes=assume_yes, interactive=True),
    )
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    prompts = typed(["n", "j", "1", "nas", "/vol/media", mount, "j", "", "j"])
    # VPN? no. NAS? yes. NFS. address. export. folder. Docker waits. Domain? none. Confirm.
    home = tmp_path / "arr"
    code = main(["--home", str(home), "install", "--packages", "audiobooks", "--no-start", *COMMON])
    assert code == 0
    assert any("NAS (Netzwerkfreigabe)" in p for p in prompts)
    assert not any("Wo liegen die Medien" in p for p in prompts)  # the NAS question replaced it
    assert "NAS:         nas:/vol/media (NFS)" in capsys.readouterr().out
    assert json.loads((home / "arr.json").read_text())["nas"]["mount"] == mount


def test_install_with_media_dir_does_not_ask_about_a_nas(
    tmp_path: Path, system: FakeSystem, mount: str, quiet_docker: List[tuple], typed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(
        "arrcli.cli.Console",
        lambda assume_yes=False: Console(assume_yes=assume_yes, interactive=True),
    )
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    prompts = typed(["n", "", "j"])
    code = main(
        ["--home", str(tmp_path / "arr"), "install", "--packages", "audiobooks", "--no-start",
         "--media-dir", mount, *COMMON]
    )  # fmt: skip
    assert code == 0 and not any("NAS" in p for p in prompts)


# --- folders on a NAS --------------------------------------------------------------------------


def test_folders_whose_owner_cannot_be_set_give_a_hint_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from arrcli import prepare

    def refuse(folder: int, uid: int, gid: int) -> None:
        raise PermissionError("squashed")

    monkeypatch.setattr(os, "fchown", refuse)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    created, warning = prepare.create_folders([tmp_path / "m" / "movies"], [], 4242, 4242)
    assert tmp_path / "m" / "movies" in created
    assert warning is not None and "arr nas check" in warning


def test_a_nas_that_does_not_let_root_write_gets_the_folders_made_as_the_services_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from arrcli import prepare

    asked: List[str] = []

    really = os.mkdir

    def deny(name: str, mode: int = 0o777, *, dir_fd: int = -1) -> None:
        raise PermissionError("root squashed")

    def as_user(cmd: List[str], **kw: object) -> subprocess.CompletedProcess:
        asked.append(f"{cmd[-1]} as {kw['user']}:{kw['group']}")
        really(target.parent)
        really(target)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "mkdir", deny)
    monkeypatch.setattr(subprocess, "run", as_user)
    target = tmp_path / "nas" / "movies"
    created, _ = prepare.create_folders([target], [], 1000, 1000)
    monkeypatch.undo()
    assert asked == [f"{target} as 1000:1000"] and target in created


# --- the screen and the help -------------------------------------------------------------------


def test_the_help_lists_arr_nas(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "arr nas" in capsys.readouterr().out
