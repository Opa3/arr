"""``arr backup --move`` and ``arr restore``: what is in an archive, how it gets into place (or does
not), another server with other folders and addresses, and the NAS."""

# ruff: noqa: F811  (the fixtures of the other test files are used here by their names)
from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import tarfile
from pathlib import Path
from typing import Callable, Dict, List, Tuple

import pytest

from arrcli import backup, backupcli, envfile, nascli, prepare, safeupdate, updater
from arrcli.backup import Exchange, Manifest
from arrcli.cli import main
from arrcli.config import Home
from arrcli.docker import Docker
from arrcli.nas import EXTERN, NFS, SMB, Result
from arrcli.ui import Console, UserError
from test_cli import COMMON, Calls, calls, card, home, install, installed, run, state  # noqa: F401
from test_nas import PASSWORD, FakeSystem, system  # noqa: F401

OLD, NEW = "192.168.1.20", "192.168.1.30"


# --- the archive ---------------------------------------------------------------------------------


def archive(file: Path, *members: Tuple[object, ...]) -> Path:
    """An archive with exactly these members: ``(name, content)``, a folder without content, or
    ``(name, kind, target)`` for links and devices."""
    with tarfile.open(file, "w:gz") as tar:
        for name, *rest in members:
            info = tarfile.TarInfo(str(name))
            if not rest:
                info.type, info.mode = tarfile.DIRTYPE, 0o755
            elif len(rest) == 2:
                info.type, info.linkname = rest  # type: ignore[assignment]
            else:
                info.size = len(str(rest[0]).encode())
            tar.addfile(info, io.BytesIO(str(rest[0]).encode()) if len(rest) == 1 else None)
    return file


def put(file: Path, tmp_path: Path, manifest: Manifest = Manifest()) -> Path:  # noqa: B008
    stage = tmp_path / "stage"
    stage.mkdir()
    backup.unpack(file, manifest, stage, None)
    return stage


def test_everything_comes_back_as_it_was(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "config" / "radarr").mkdir(parents=True)
    secret = source / ".env"
    secret.write_text("KEY=x\n")
    secret.chmod(0o600)
    database = source / "config" / "radarr" / "radarr.db"
    database.write_bytes(os.urandom(100_000))
    database.chmod(0o640)
    os.utime(database, (1_600_000_000, 1_600_000_000))
    os.link(database, source / "config" / "radarr" / "same.db")
    (source / "config" / "radarr" / "link").symlink_to("/etc/hostname")
    (source / "config" / "radarr").chmod(0o750)
    file = tmp_path / "a.tar.gz"
    assert backup.write(file, [(source, "arr")], Manifest())

    stage = tmp_path / "stage"
    stage.mkdir()
    owner = (source.stat().st_uid, source.stat().st_gid)
    failed, tops = backup.unpack(file, Manifest(), stage, None)

    assert failed == 0 and tops == {stage: (*owner, stat.S_IMODE(source.stat().st_mode))}
    folder = stage / "config" / "radarr"
    assert (folder / "radarr.db").read_bytes() == database.read_bytes()
    assert (folder / "radarr.db").stat().st_mtime == 1_600_000_000
    assert stat.S_IMODE((folder / "radarr.db").stat().st_mode) == 0o640
    assert stat.S_IMODE((stage / ".env").stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o750
    assert (folder / "same.db").samefile(folder / "radarr.db")
    assert os.readlink(folder / "link") == "/etc/hostname"


@pytest.mark.skipif(os.geteuid() != 0, reason="only root gives files away")
def test_files_belong_to_the_user_of_this_server(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    for name, owner in (("mine", 1000), ("roots", 0), ("other", 70)):
        (source / name).write_text(name)
        os.chown(source / name, owner, owner)
    os.chown(source, 1000, 1000)
    file = tmp_path / "a.tar.gz"
    backup.write(file, [(source, "arr")], Manifest())
    stage = tmp_path / "stage"
    stage.mkdir()
    _failed, tops = backup.unpack(file, Manifest(), stage, None, {1000: 1001}, {1000: 1002})
    owners = {p.name: (p.stat().st_uid, p.stat().st_gid) for p in stage.iterdir()}
    assert owners == {"mine": (1001, 1002), "roots": (0, 0), "other": (70, 70)}
    assert tops[stage][:2] == (1001, 1002)


@pytest.mark.parametrize(
    "members",
    [
        [("arr",), ("arr/../../evil", "x")],
        [("/etc/evil", "x")],
        [("arr",), ("arr//evil", "x")],
        [("evil", "x")],
        [("arr",), ("arr/link", tarfile.SYMTYPE, "../outside"), ("arr/link/evil", "x")],
        [("arr",), ("arr/link", tarfile.SYMTYPE, "../outside"), ("arr/link", "x")],
        [("arr",), ("arr/link", tarfile.SYMTYPE, "../outside"), ("arr/link",)],
        [("arr",), ("arr/x", tarfile.LNKTYPE, "../outside/file")],
        [("arr",), ("arr/x", tarfile.LNKTYPE, "/etc/passwd")],
        [("arr",), ("arr/missing/evil", "x")],
    ],
)
def test_nothing_gets_out_of_the_folder(tmp_path: Path, members: List[Tuple[object, ...]]) -> None:
    """The archive may have come a long way, and root unpacks it."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("mine")
    file = archive(tmp_path / "a.tar.gz", *members)
    with pytest.raises(UserError):
        put(file, tmp_path)
    assert [p.name for p in outside.iterdir()] == ["file"]
    assert (outside / "file").read_text() == "mine"
    assert not (tmp_path / "evil").exists()


def test_devices_are_not_made(tmp_path: Path) -> None:
    file = archive(tmp_path / "a.tar.gz", ("arr",), ("arr/disk", tarfile.BLKTYPE, ""))
    assert list(put(file, tmp_path).iterdir()) == []


STATE = json.dumps({"version": 2, "packages": ["audiobooks"]})


def test_a_copy_that_was_cut_off_is_noticed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / ".env").write_text("PUID=1000\n")
    (source / "arr.json").write_text(STATE)
    (source / "big").write_bytes(os.urandom(300_000))
    file = tmp_path / "a.tar.gz"
    backup.write(file, [(source, "arr")], Manifest())
    whole = file.read_bytes()
    for size in (len(whole) - 4, len(whole) // 2):  # only the checksum is missing; half of it
        file.write_bytes(whole[:size])
        with pytest.raises(UserError, match="keine vollständige Sicherung"):
            put(file, tmp_path)
        shutil.rmtree(tmp_path / "stage")
    file.write_text("no archive")
    with pytest.raises(UserError, match="keine vollständige Sicherung"):
        backup.read(file)


def test_other_archives_are_refused(tmp_path: Path) -> None:
    with pytest.raises(UserError, match=r"arr/\.env, arr/arr\.json fehlt"):
        backup.read(archive(tmp_path / "a.tar.gz", ("photos",), ("photos/a.jpg", "x")))
    newer = json.dumps({"format": 99, "arr": "9.0.0"})
    file = archive(
        tmp_path / "b.tar.gz",
        ("arr-backup.json", newer), ("arr",), ("arr/.env", ""), ("arr/arr.json", STATE),
    )  # fmt: skip
    with pytest.raises(UserError, match=r"neueren arr \(9\.0\.0\)"):
        backup.read(file)


def test_archives_of_older_versions(tmp_path: Path) -> None:
    """They have no manifest: what one has to know is in ``.env`` and in the names."""

    def older(config_root: str, *more: Tuple[object, ...]) -> Manifest:
        env = f"MEDIA_ROOT=/srv/media\nCONFIG_ROOT={config_root}\n"
        members = [("arr",), ("arr/.env", env), ("arr/arr.json", STATE), *more]
        return backup.read(archive(tmp_path / "a.tar.gz", *members)).manifest

    plain = older("/opt/arr/config", ("arr/config",))
    assert (plain.format, plain.home, plain.config) == (0, "/opt/arr", "config")
    moved = older("/srv/arr/config", ("arr/config",))
    assert (moved.home, moved.config) == ("/srv/arr", "config")
    assert older("/mnt/ssd/settings", ("arr-config",)).config == ""
    with pytest.raises(UserError, match="fehlen die Einstellungen der Dienste"):
        older("/mnt/ssd/settings")


# --- into place ----------------------------------------------------------------------------------


def test_the_new_content_takes_the_place_of_the_old(tmp_path: Path) -> None:
    folder = tmp_path / "arr"
    (folder / "config").mkdir(parents=True)
    (folder / "config" / "old").write_text("old")
    (folder / "arr-backup-2026-01-01-000000.tar.gz").write_text("a backup")
    exchange = Exchange(folder, "now", replace=True)
    exchange.open()
    (exchange.stage / "config").mkdir()
    (exchange.stage / "config" / "new").write_text("new")
    exchange.swap()
    exchange.close()
    assert sorted(p.name for p in folder.iterdir()) == [
        ".arr-before-now",
        "arr-backup-2026-01-01-000000.tar.gz",
        "config",
    ]
    assert [p.name for p in (folder / "config").iterdir()] == ["new"]
    assert (exchange.kept / "config" / "old").read_text() == "old"


def test_undo_brings_the_old_content_back(tmp_path: Path) -> None:
    folder = tmp_path / "arr"
    (folder / "config").mkdir(parents=True)
    (folder / ".env").write_text("old")
    exchange = Exchange(folder, "now", replace=True)
    exchange.open()
    (exchange.stage / ".env").write_text("new")
    exchange.swap()
    assert (folder / ".env").read_text() == "new" and not (folder / "config").exists()
    exchange.undo()
    exchange.close()
    assert sorted(p.name for p in folder.iterdir()) == [".env", "config"]
    assert (folder / ".env").read_text() == "old"


def test_a_folder_that_was_made_for_nothing_goes_again(tmp_path: Path) -> None:
    exchange = Exchange(tmp_path / "a" / "b", "now", replace=False)
    exchange.open()
    exchange.close()
    assert list(tmp_path.iterdir()) == []


def test_what_is_in_the_way_is_not_overwritten(tmp_path: Path) -> None:
    folder = tmp_path / "arr"
    (folder / "config").mkdir(parents=True)
    (folder / "config" / "mine").write_text("mine")
    exchange = Exchange(folder, "now", replace=False)
    exchange.open()
    for name in ("config", "other"):
        (exchange.stage / name).mkdir()
    with pytest.raises(UserError, match="gibt es schon"):
        exchange.swap()
    exchange.close()
    assert [p.name for p in folder.iterdir()] == ["config"]
    assert (folder / "config" / "mine").read_text() == "mine"


@pytest.mark.parametrize(
    ("address", "text", "there"),
    [
        ("192.168.1.2", "http://192.168.1.2:8080/x", True),
        ("192.168.1.2", "192.168.1.2:8989:8989", True),
        ("192.168.1.2", "It is 192.168.1.2.", True),
        ("192.168.1.2", "192.168.1.20", False),
        ("192.168.1.2", "192.168.1.2.5", False),
        ("192.168.1.2", "1192.168.1.2", False),
        ("fd00::1", "http://[fd00::1]:80", True),
        ("fd00::1", "fd00::12", False),
        ("fd00::1", "fd00::1:2", False),
    ],
)
def test_an_address_is_found_as_a_whole(address: str, text: str, there: bool) -> None:
    assert bool(backup.address_pattern([address]).search(text.encode())) == there


# --- packing for a move --------------------------------------------------------------------------


@pytest.fixture
def old(monkeypatch: pytest.MonkeyPatch, installed: Path, tmp_path: Path) -> Path:
    """The old server: with books, a database, and an address of its own."""
    at(monkeypatch, OLD)
    (tmp_path / "media" / "books" / "A Book").mkdir(parents=True)
    (installed / "config" / "radarr").mkdir(exist_ok=True)
    (installed / "config" / "radarr" / "radarr.db").write_text("database")
    return installed


def at(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    """This server has that address."""
    monkeypatch.setattr(prepare, "own_addresses", lambda: [address, "172.17.0.1"])
    monkeypatch.setattr(Docker, "gateways", lambda self: ["172.17.0.1"])


def change(home: Path, **values: str) -> None:
    """As if the person had changed ``.env``."""
    file = home / ".env"
    text = file.read_text()
    for key, value in values.items():
        text = re.sub(rf"(?m)^{key}=.*\n", "", text) + f"{key}={value}\n"
    file.write_text(text)


def pack(home: Path, tmp_path: Path, *more: str) -> Path:
    target = tmp_path / "backups"
    target.mkdir(exist_ok=True)
    assert run(home, "-y", "backup", str(target), *more) == 0
    return max(target.glob("arr-backup-*.tar.gz"))


def test_a_move_leaves_the_services_stopped_and_says_how_to_go_on(
    old: Path,
    tmp_path: Path,
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SUDO_USER", raising=False)
    file = pack(old, tmp_path, "--move")
    assert calls.compose == [("stop",)]
    out = capsys.readouterr().out
    assert f"scp root@{OLD}:{file} ." in out
    assert f"sudo bash -s -- --restore {file.name}" in out
    media = f"{tmp_path}/media/"
    assert re.search(rf"rsync -aH .* root@{OLD}:{media} {media}", out)
    manifest = backup.read(file).manifest
    assert manifest.moved and manifest.home == str(old) and manifest.config == "config"
    assert manifest.addresses == [OLD] and manifest.media == ["books"]


def test_the_manifest_comes_first_and_has_no_secrets(old: Path, tmp_path: Path) -> None:
    file = pack(old, tmp_path)
    with tarfile.open(file) as tar:
        first = tar.next()
        assert first is not None and first.name == backup.MANIFEST
        text = tar.extractfile(first).read().decode()  # type: ignore[union-attr]
    values = [v for k, v in envfile.read(old / ".env").items() if "PASSWORD" in k or "SECRET" in k]
    secrets = [v for v in values if v] + list(json.loads(read_secrets(old)).values())
    assert not [s for s in secrets if isinstance(s, str) and s in text]
    assert not json.loads(text)["moved"]


def read_secrets(home: Path) -> str:
    file = home / ".arr-secrets.json"
    return file.read_text() if file.exists() else "{}"


def test_a_move_that_cannot_be_packed_starts_everything_again(
    old: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*a: object, **kw: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "add", full)
    assert run(old, "-y", "backup", str(tmp_path), "--move") == 1
    assert calls.compose[0] == ("stop",) and calls.compose[-1][0] == "start"


def test_backup_refuses_what_makes_no_sense(
    old: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(old, "-y", "backup", str(tmp_path), "--move", "--hot") == 1
    assert run(old, "-y", "backup") == 1
    assert "arr backup ORDNER" in capsys.readouterr().err
    assert calls.compose == []


def test_what_own_services_keep_elsewhere_is_named(
    old: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    (old / "compose.custom.yaml").write_text("services:\n  whoami:\n    image: example\n")
    calls.mounts = [
        ("bind", "/srv/whoami"),
        ("bind", str(old / "config" / "whoami")),
        ("bind", str(tmp_path / "media" / "books")),
        ("bind", "/etc/localtime"),
        ("bind", "/var/run/docker.sock"),
        ("volume", "arr_whoami"),
    ]
    file = pack(old, tmp_path)
    assert backup.read(file).manifest.left_out == ["/srv/whoami", "Volume arr_whoami"]
    assert "/srv/whoami, Volume arr_whoami" in capsys.readouterr().out


# --- the new server ------------------------------------------------------------------------------


@pytest.fixture
def new(
    old: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, calls: Calls
) -> Callable[..., Tuple[int, Path]]:
    """Move to another server: pack, forget the old one, restore into other folders."""
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])

    def move(*more: str, packed: Tuple[str, ...] = ("--move",)) -> Tuple[int, Path]:
        file = pack(old, tmp_path, *packed)
        shutil.move(str(old), str(tmp_path / "old-server"))
        at(monkeypatch, NEW)
        calls.compose.clear()
        target = tmp_path / "new" / "arr"
        return run(target, "-y", "restore", str(file), *more), target

    return move


def test_a_move_to_another_server(
    new: Callable[..., Tuple[int, Path]],
    tmp_path: Path,
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
) -> None:
    media = tmp_path / "new" / "media"
    (media / "books" / "A Book").mkdir(parents=True)
    code, home = new("--media-dir", str(media))
    assert code == 0, capsys.readouterr().err
    env = envfile.read(home / ".env")
    assert env["MEDIA_ROOT"] == str(media) and env["CONFIG_ROOT"] == str(home / "config")
    assert (home / "config" / "radarr" / "radarr.db").read_text() == "database"
    assert state(home) == state(tmp_path / "old-server")
    assert read_secrets(home) == read_secrets(tmp_path / "old-server")
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600
    assert (media / "movies").is_dir()
    assert calls.compose == [("pull", "--ignore-pull-failures"), ("up", "-d")]
    out = capsys.readouterr().out
    assert "So erreichst du alles" in out and f"http://{NEW}:7878" in out
    assert sorted(p.name for p in home.iterdir() if p.name.startswith(".arr-")) in (
        [],
        [".arr-secrets.json"],
    )
    assert Path(os.environ["ARR_HOME_FILE"]).read_text().strip() == str(home)


def test_nothing_starts_without_the_media(
    new: Callable[..., Tuple[int, Path]],
    tmp_path: Path,
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An empty folder looks like deleted films and books to the services."""
    code, home = new("--media-dir", str(tmp_path / "new" / "media"))
    captured = capsys.readouterr()
    assert code == 0 and calls.compose == []
    assert "Medien sind noch nicht da: books" in captured.out + captured.err
    assert f"BENUTZER@{OLD}:{tmp_path}/media/ {tmp_path}/new/media/" in captured.out
    assert (home / "config" / "radarr" / "radarr.db").exists()


def test_only_unpack(new: Callable[..., Tuple[int, Path]], tmp_path: Path, calls: Calls) -> None:
    code, home = new("--no-start")
    assert code == 0 and calls.compose == [] and (home / "arr.json").exists()


def test_a_dry_run_changes_nothing(
    new: Callable[..., Tuple[int, Path]],
    tmp_path: Path,
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, home = new("--dry-run")
    out = capsys.readouterr().out
    assert code == 0 and not home.parent.exists() and calls.compose == []
    assert "Trockenlauf" in out and str(home) in out


def test_the_first_start_fails_but_what_is_unpacked_stays(
    new: Callable[..., Tuple[int, Path]],
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def denied(self: Docker, image: str) -> bool:
        return True

    monkeypatch.setattr(Docker, "pull_denied", denied)
    code, home = new()
    captured = capsys.readouterr()
    assert code == 1 and (home / "arr.json").exists()
    assert "ghcr.io verweigert" in captured.err and "sudo arr start" in captured.out


def test_the_old_server_must_be_off(
    new: Callable[..., Tuple[int, Path]], calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backup without ``--move`` cannot say it: asked, and without a yes nothing starts."""
    asked: List[str] = []

    def answer(self: Console, question: str, default: bool = True) -> bool:
        asked.append(question)
        return "gestoppt" not in question

    monkeypatch.setattr(Console, "confirm", answer)
    code, home = new(packed=())
    assert code == 0 and calls.compose == [] and (home / "arr.json").exists()
    assert any("gestoppt" in question for question in asked)


def test_ports_that_are_taken_are_found_before_anything_is_unpacked(
    new: Callable[..., Tuple[int, Path]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [7878])
    code, home = new()
    assert code == 1 and not home.exists()
    assert "7878" in capsys.readouterr().err


def test_too_little_room(
    new: Callable[..., Tuple[int, Path]],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("arrcli.commands._free_space", lambda path: 10)
    code, home = new()
    assert code == 1 and not home.exists()
    assert "Zu wenig Platz" in capsys.readouterr().err


def test_a_damaged_copy_leaves_nothing_behind(
    old: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    (old / "config" / "radarr" / "big").write_bytes(os.urandom(500_000))
    file = pack(old, tmp_path, "--move")
    file.write_bytes(file.read_bytes()[:-50_000])
    calls.compose.clear()
    target = tmp_path / "new" / "arr"
    assert run(target, "-y", "restore", str(file)) == 1
    assert not (tmp_path / "new").exists() and calls.compose == []


def test_what_still_points_to_the_old_server_is_said(
    old: Path,
    new: Callable[..., Tuple[int, Path]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    (old / "config" / "radarr" / "config.xml").write_text(f"<Url>http://{OLD}:8080</Url>")
    (old / "config" / "radarr" / "other.xml").write_text(f"<Url>http://{OLD}0:8080</Url>")
    (old / "config" / "radarr" / "logs").mkdir()
    (old / "config" / "radarr" / "logs" / "a.json").write_text(OLD)
    custom = f"services:\n  whoami:\n    image: x\n    volumes: ['{old}/config/whoami:/data']\n"
    (old / "compose.custom.yaml").write_text(custom)
    change(old, MOUSEHOLE_ALLOWED_HOSTS=f"localhost,{OLD},mousehole.example.com")
    code, home = new()
    assert code == 0
    out = capsys.readouterr().out
    assert f"noch {OLD}: radarr/config.xml." in out
    assert "other.xml" not in out and "a.json" not in out
    assert f"In {home}/compose.custom.yaml steht noch {old}/config." in out
    hosts = envfile.read(home / ".env")["MOUSEHOLE_ALLOWED_HOSTS"]
    assert hosts == f"localhost,{NEW},mousehole.example.com"


def test_settings_that_are_kept_elsewhere(
    old: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    ssd = tmp_path / "ssd" / "settings"
    ssd.parent.mkdir()
    shutil.move(str(old / "config"), str(ssd))
    change(old, CONFIG_ROOT=str(ssd))
    file = pack(old, tmp_path, "--move")
    assert backup.read(file).manifest.config == ""

    for name, more, config in (
        ("a", ["--config-dir", str(tmp_path / "other")], tmp_path / "other"),
        ("b", ["--config-dir", str(tmp_path / "b" / "config")], tmp_path / "b" / "config"),
    ):
        home = tmp_path / name
        assert run(home, "-y", "restore", str(file), *more) == 0
        assert envfile.read(home / ".env")["CONFIG_ROOT"] == str(config)
        assert (config / "radarr" / "radarr.db").read_text() == "database"
        assert not list(home.glob(".arr-restore")) and not list(config.glob(".arr-restore"))
    assert run(tmp_path / "c", "-y", "restore", str(file), "--config-dir", str(tmp_path / "c")) == 1


def test_settings_that_move_out_of_the_folder_of_arr(
    new: Callable[..., Tuple[int, Path]], tmp_path: Path
) -> None:
    code, home = new("--config-dir", str(tmp_path / "ssd"))
    assert code == 0 and not (home / "config").exists()
    assert (tmp_path / "ssd" / "radarr" / "radarr.db").read_text() == "database"
    assert envfile.read(home / ".env")["CONFIG_ROOT"] == str(tmp_path / "ssd")


def test_restore_without_an_archive(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(home, "-y", "restore") == 1
    assert run(home, "-y", "restore", str(tmp_path / "nope.tar.gz")) == 1
    err = capsys.readouterr().err
    assert "arr restore DATEI" in err and "nope.tar.gz gibt es nicht" in err


# --- back on the same server ---------------------------------------------------------------------


def test_going_back_keeps_what_belongs_to_this_server(
    old: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    file = pack(old, tmp_path)
    change(old, MEDIA_ROOT=str(tmp_path / "media2"), TZ="UTC")
    (old / "config" / "radarr" / "radarr.db").write_text("broken")
    (old / "config" / "radarr" / "extra").write_text("extra")
    calls.compose.clear()
    assert run(old, "-y", "restore", str(file)) == 0
    assert calls.compose == [("down",), ("up", "-d")]  # no other images than the ones that are here
    env = envfile.read(old / ".env")
    assert env["MEDIA_ROOT"] == str(tmp_path / "media2") and env["TZ"] == "Europe/Berlin"
    assert (old / "config" / "radarr" / "radarr.db").read_text() == "database"
    assert not (old / "config" / "radarr" / "extra").exists()
    kept = next(old.glob(".arr-before-*"))
    assert (kept / "config" / "radarr" / "radarr.db").read_text() == "broken"
    assert f"sudo rm -r {kept}" in capsys.readouterr().out
    # The next backup does not take that along.
    shutil.rmtree(tmp_path / "backups")
    with tarfile.open(pack(old, tmp_path)) as tar:
        assert not [name for name in tar.getnames() if ".arr-before-" in name]


def test_if_going_back_fails_everything_is_as_before(
    old: Path,
    tmp_path: Path,
    calls: Calls,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = pack(old, tmp_path)
    (old / "config" / "radarr" / "radarr.db").write_text("now")
    before = {p.relative_to(old): p.read_bytes() for p in old.rglob("*") if p.is_file()}
    calls.compose.clear()
    calls.running = ["radarr"]
    compose = Docker.compose

    def fails(self: Docker, *args: str, **kw: bool) -> str:
        answer = compose(self, *args, **kw)
        if args == ("up", "-d"):
            raise UserError("docker compose up ist fehlgeschlagen")
        return answer

    monkeypatch.setattr(Docker, "compose", fails)
    assert run(old, "-y", "restore", str(file)) == 1
    assert calls.compose == [("down",), ("up", "-d"), ("down",), ("up", "-d", "radarr")]
    after = {p.relative_to(old): p.read_bytes() for p in old.rglob("*") if p.is_file()}
    assert after == before
    assert not list(old.glob(".arr-before-*")) and not list(old.glob(".arr-restore"))
    assert "alten Stand" in capsys.readouterr().out + capsys.readouterr().err


def test_a_broken_installation_can_be_replaced(old: Path, tmp_path: Path, calls: Calls) -> None:
    file = pack(old, tmp_path)
    (old / "arr.json").write_text("{ broken")
    assert run(old, "-y", "restore", str(file)) == 0
    assert state(old)["packages"] == ["audiobooks", "movies", "audioarr", "filmarr"]


def test_backups_in_the_folder_of_arr_stay_where_they_are(old: Path, calls: Calls) -> None:
    folder = old / "backups"
    folder.mkdir()
    assert run(old, "-y", "backup", str(folder)) == 0
    file = next(folder.glob("*.tar.gz"))
    assert run(old, "-y", "restore", str(file)) == 0
    assert file.exists()


# --- the update button ---------------------------------------------------------------------------


def with_button(home: Path) -> None:
    content = {**state(home), "updater": True}
    (home / "arr.json").write_text(json.dumps(content))


def test_no_backup_in_the_middle_of_an_update(
    old: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    with safeupdate.alone(Home(old), wait=False):
        assert run(old, "-y", "backup", str(tmp_path)) == 1
    safeupdate.journal_file(Home(old)).write_text("{}")  # cut off
    assert run(old, "-y", "backup", str(tmp_path)) == 1
    err = capsys.readouterr().err
    assert "schon ein Update" in err and "arr updater run" in err
    assert calls.compose == [] and not list(tmp_path.glob("arr-backup-*"))


def test_going_back_in_the_middle_of_an_update(old: Path, tmp_path: Path, calls: Calls) -> None:
    """Not while it runs. Was it cut off, going back may be the way out."""
    file = pack(old, tmp_path)
    calls.compose.clear()
    with safeupdate.alone(Home(old), wait=False):
        assert run(old, "-y", "restore", str(file)) == 1
    assert calls.compose == []
    journal = safeupdate.journal_file(Home(old))
    journal.write_text("{}")
    assert run(old, "-y", "restore", str(file)) == 0
    assert not journal.exists()


def test_the_button_has_to_be_switched_on_again(
    old: Path, new: Callable[..., Tuple[int, Path]], capsys: pytest.CaptureFixture[str]
) -> None:
    """The systemd unit is on the old server."""
    with_button(old)
    code, home = new("--no-start")
    assert code == 0 and state(home)["updater"] is True
    captured = capsys.readouterr()
    assert "sudo arr updater on" in captured.out + captured.err


@pytest.mark.parametrize("mine", [True, False])
def test_the_button_still_works_after_going_back(
    old: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], mine: bool,
) -> None:  # fmt: skip
    """Unless the unit belongs to another installation on this server."""
    monkeypatch.setenv("ARR_SYSTEMD_DIR", str(tmp_path))
    monkeypatch.setattr(updater.Systemd, "watching", lambda self: True)
    with_button(old)
    watched = Home(old if mine else tmp_path / "another")
    (tmp_path / "arr-updater.path").write_text(updater.path_unit(watched))
    assert run(old, "-y", "restore", str(pack(old, tmp_path))) == 0
    captured = capsys.readouterr()
    assert ("sudo arr updater on" in captured.out + captured.err) != mine


# --- the NAS comes along -------------------------------------------------------------------------


def on_nas(home: Path, tmp_path: Path, *args: str) -> str:
    """An installation with its media on a NAS."""
    mount = str(tmp_path / "srv" / "media")
    assert main([
        "--home", str(home), "-y", "install", "--packages", "audiobooks", "--no-start",
        "--media-dir", mount, *COMMON, *args,
    ]) == 0  # fmt: skip
    return mount


def another_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeSystem:
    (tmp_path / "server2").mkdir()
    fake = FakeSystem(tmp_path / "server2")
    monkeypatch.setattr(nascli, "system_for", lambda: fake)
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    return fake


def test_the_nas_is_mounted_on_the_new_server_with_its_login(
    home: Path,
    tmp_path: Path,
    system: FakeSystem,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ARR_NAS_PASSWORD", PASSWORD)
    mount = on_nas(
        home, tmp_path, "--nas", "smb://nas/media", "--nas-user", "alex",
        "--nas-options", "vers=2.1", "--nas-docker-wait", "no",
    )  # fmt: skip
    login = system.credentials.read_text()
    file = pack(home, tmp_path, "--move")
    assert "rsync" not in capsys.readouterr().out  # the media stay on the NAS
    monkeypatch.delenv("ARR_NAS_PASSWORD")

    there = another_server(tmp_path, monkeypatch)
    assert run(tmp_path / "new", "-y", "restore", str(file)) == 0
    assert there.credentials.read_text() == login and PASSWORD in login
    assert stat.S_IMODE(there.credentials.stat().st_mode) == 0o600
    line = there.fstab.read_text()
    assert "//nas/media" in line and mount in line and "vers=2.1" in line
    assert not there.dropin.exists()
    assert state(tmp_path / "new")["nas"] == state(home)["nas"]
    captured = capsys.readouterr()
    assert PASSWORD not in captured.out + captured.err
    assert not list((tmp_path / "new").rglob("nas.credentials"))


def test_without_the_nas_nothing_is_unpacked(
    home: Path,
    tmp_path: Path,
    system: FakeSystem,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    on_nas(home, tmp_path, "--nas", "nfs://nas/media")
    file = pack(home, tmp_path, "--move")
    assert "am NAS die Adresse des neuen Servers zulassen" in capsys.readouterr().out
    there = another_server(tmp_path, monkeypatch)
    there.mount_result = Result(32, "mount.nfs: access denied by server")
    assert run(tmp_path / "new", "-y", "restore", str(file)) == 1
    assert not (tmp_path / "new").exists()
    assert "Ausgepackt ist noch nichts" in capsys.readouterr().err
    # With a folder of this server instead it works, and arr does not watch for the NAS any more.
    media = tmp_path / "local"
    assert run(tmp_path / "new", "-y", "restore", str(file), "--media-dir", str(media)) == 0
    assert state(tmp_path / "new")["nas"] == {}


def test_a_nas_that_the_host_mounts_has_to_be_there(
    home: Path, tmp_path: Path, system: FakeSystem, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    mount = tmp_path / "srv" / "media"
    mount.mkdir(parents=True)
    system.add_mount(str(mount), "9p", "share")
    on_nas(home, tmp_path)
    content = state(home)
    content["nas"] = {"protocol": EXTERN, "source": "share", "mount": str(mount)}
    (home / "arr.json").write_text(json.dumps(content))
    file = pack(home, tmp_path, "--move")
    there = another_server(tmp_path, monkeypatch)
    assert run(tmp_path / "new", "-y", "restore", str(file)) == 1
    there.add_mount(str(mount), "9p", "share")
    assert run(tmp_path / "new", "-y", "restore", str(file)) == 0
    assert state(tmp_path / "new")["nas"]["protocol"] == EXTERN


def test_going_back_does_not_touch_the_mount(
    home: Path, tmp_path: Path, system: FakeSystem, calls: Calls
) -> None:
    on_nas(home, tmp_path, "--nas", "nfs://nas/media")
    file = pack(home, tmp_path)
    fstab, before = system.fstab.read_text(), len(system.calls)
    assert run(home, "-y", "restore", str(file)) == 0
    assert system.fstab.read_text() == fstab
    assert not [c for c in system.calls[before:] if c[0] == "mount"]
    assert state(home)["nas"]["protocol"] == NFS


def test_an_older_backup_does_not_have_the_login(
    ctx: object, system: FakeSystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Then it is asked for, like the assistant does (here: from the environment)."""
    monkeypatch.setenv("ARR_NAS_PASSWORD", PASSWORD)
    share: Dict[str, str] = {"protocol": SMB, "source": "//nas/media", "mount": "/srv/media"}
    arguments = backupcli.args(nas_user="alex")
    plan = nascli.plan_from_backup(ctx, arguments, share, {}, "")  # type: ignore[arg-type]
    assert (plan.host, plan.path, plan.user, plan.password) == ("nas", "media", "alex", PASSWORD)
    # A manifest that says there was none: a share for guests.
    plan = nascli.plan_from_backup(ctx, arguments, share, {"login": False}, "")  # type: ignore[arg-type]
    assert plan.user == ""


@pytest.mark.parametrize("there, expected", [("", ""), ("0x8086", "intel"), ("0x1002", "amd")])
def test_a_move_takes_the_graphics_card_only_as_far_as_the_new_server_has_one(
    new: Callable[..., Tuple[int, Path]], old: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], there: str, expected: str,
) -> None:  # fmt: skip
    """A device that is not there would keep Jellyfin from starting."""
    card(tmp_path / "old-card", monkeypatch)
    assert run(old, "gpu", "on", "--no-apply") == 0
    nothing = tmp_path / "no-card"
    monkeypatch.setattr("arrcli.gpu.DEV", nothing)
    monkeypatch.setattr("arrcli.gpu.DRM", nothing)
    if there:
        card(tmp_path / "new-card", monkeypatch, there)
    media = tmp_path / "new" / "media"
    (media / "books" / "A Book").mkdir(parents=True)
    capsys.readouterr()
    code, home = new("--media-dir", str(media))
    assert code == 0, capsys.readouterr().err
    assert state(home)["gpu"] == expected
    text = (home / "compose.yaml").read_text(encoding="utf-8")
    assert ("/dev/dri" in text) == bool(expected)
    said = capsys.readouterr()
    assert ("Intel-Grafik" in said.out + said.err) == (expected != "intel")
