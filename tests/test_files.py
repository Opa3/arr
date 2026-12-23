"""What root makes where others may write: no link leads it somewhere else."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from arrcli import files, prepare, proxy
from arrcli.config import Home, State
from arrcli.install import place_vpn_config
from arrcli.ui import UserError

USER = 4242
"""Somebody who is not root: the user the services run as."""

as_root = pytest.mark.skipif(os.geteuid() != 0, reason="only root can give files away")


def owner(path: Path) -> tuple:
    info = path.lstat()
    return info.st_uid, info.st_gid


def link(path: Path, target: Path, uid: int) -> None:
    path.symlink_to(target)
    os.chown(path, uid, uid, follow_symlinks=False)


@pytest.fixture
def theirs(tmp_path: Path) -> Path:
    """A folder that belongs to the user."""
    folder = tmp_path / "media"
    folder.mkdir()
    os.chown(folder, USER, USER)
    return folder


def test_make_folder_reports_only_what_it_created(tmp_path: Path) -> None:
    (tmp_path / "exists").mkdir()
    created = files.make_folder(tmp_path / "exists" / "a" / "b")
    assert created == [tmp_path / "exists" / "a", tmp_path / "exists" / "a" / "b"]
    assert files.make_folder(tmp_path / "exists") == []


def test_a_file_in_the_way_is_an_error(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    for path in (tmp_path / "file", tmp_path / "file" / "sub"):
        with pytest.raises(NotADirectoryError):
            files.make_folder(path)


@as_root
def test_the_new_folders_go_to_the_user(tmp_path: Path) -> None:
    files.make_folder(tmp_path / "media" / "downloads" / "torrents", (USER, USER))
    for name in ("media", "media/downloads", "media/downloads/torrents"):
        assert owner(tmp_path / name) == (USER, USER)


@as_root
def test_what_is_above_the_settings_of_a_service_stays_with_root(tmp_path: Path) -> None:
    config = tmp_path / "config"
    created, warning = prepare.create_folders([], [config / "radarr", config / "a" / "b"], 7, 8)
    assert created == [config, config / "radarr", config / "a", config / "a" / "b"]
    assert owner(config) == owner(config / "a") == (0, 0) and warning is None
    assert owner(config / "radarr") == owner(config / "a" / "b") == (7, 8)


@as_root
def test_a_folder_swapped_for_a_link_is_not_given_away(
    theirs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = tmp_path / "etc"
    secret.mkdir()
    really = os.mkdir

    def mkdir_and_swap(name: str, mode: int = 0o777, *, dir_fd: int = -1) -> None:
        really(name, mode, dir_fd=dir_fd)
        os.rename(theirs / name, theirs / "away")
        link(theirs / name, secret, USER)

    monkeypatch.setattr(os, "mkdir", mkdir_and_swap)
    with pytest.raises(NotADirectoryError):
        files.make_folder(theirs / "movies", (USER, USER))
    assert owner(secret) == (0, 0)


@as_root
def test_a_link_of_the_user_does_not_lead_root(theirs: Path, tmp_path: Path) -> None:
    secret = tmp_path / "etc"
    secret.mkdir()
    link(theirs / "downloads", secret, USER)
    with pytest.raises(PermissionError, match=r"downloads.*gehört nicht root"):
        files.make_folder(theirs / "downloads" / "torrents", (USER, USER))
    with pytest.raises(UserError, match="gehört nicht root"):  # nor may the user write there
        prepare.create_folders([theirs / "downloads" / "torrents"], [], USER, USER)
    assert list(secret.iterdir()) == []


@as_root
def test_a_link_of_the_user_to_a_folder_of_the_user_works(theirs: Path, tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    for above in tmp_path.parents:  # pytest keeps its folders to root
        if above != Path("/") and not above.stat().st_mode & stat.S_IXOTH:
            above.chmod(above.stat().st_mode | stat.S_IXOTH)
    disk = tmp_path / "disk"
    disk.mkdir()
    os.chown(disk, USER, USER)
    link(theirs / "downloads", disk, USER)
    target = theirs / "downloads" / "torrents"
    assert prepare.create_folders([target], [], USER, USER) == ([target], None)
    assert owner(disk / "torrents") == (USER, USER)


@as_root
def test_links_of_root_are_followed(theirs: Path, tmp_path: Path) -> None:
    (tmp_path / "a").symlink_to("b")
    (tmp_path / "b").symlink_to(theirs)  # one after the other, relative and absolute
    files.make_folder(tmp_path / "a" / "movies", (USER, USER))
    assert owner(theirs / "movies") == (USER, USER)
    (tmp_path / "up").symlink_to("a/../media")
    files.make_folder(tmp_path / "up" / "tv", (USER, USER))
    assert owner(theirs / "tv") == (USER, USER)


@as_root
def test_links_in_a_circle_end(tmp_path: Path) -> None:
    (tmp_path / "x").symlink_to("y")
    (tmp_path / "y").symlink_to("x")
    with pytest.raises(OSError, match="symbolic links"):
        files.open_folder(tmp_path / "x")


def test_replace_puts_a_new_file_in_place_of_a_link(tmp_path: Path) -> None:
    victim = tmp_path / "passwd"
    victim.write_text("root")
    folder = tmp_path / "etc"
    folder.mkdir()
    (folder / "Caddyfile").symlink_to(victim)
    files.replace(folder / "Caddyfile", b"new", 0o600)
    assert victim.read_text() == "root" and not (folder / "Caddyfile").is_symlink()
    assert (folder / "Caddyfile").read_bytes() == b"new"
    assert (folder / "Caddyfile").stat().st_mode & 0o777 == 0o600
    assert [p.name for p in folder.iterdir()] == ["Caddyfile"]


def test_a_failed_replace_leaves_nothing_behind(tmp_path: Path) -> None:
    (tmp_path / "taken").mkdir()
    with pytest.raises(IsADirectoryError):
        files.replace(tmp_path / "taken", b"x")
    assert [p.name for p in tmp_path.iterdir()] == ["taken"]


def test_planted_links_do_not_get_the_files_of_caddy_and_gluetun(tmp_path: Path) -> None:
    victim = tmp_path / "passwd"
    victim.write_text("root")
    home = Home(tmp_path / "arr")
    env = {"CONFIG_ROOT": str(home.path / "config"), "ARR_DOMAIN": "media.example.com"}
    for name in ("caddy/etc/Caddyfile", "gluetun/custom.ovpn"):
        path = home.path / "config" / name
        path.parent.mkdir(parents=True)
        path.symlink_to(victim)
    state = State(packages=["movies", "proxy"])
    assert proxy.write_caddyfile(home, state, env) is True
    (tmp_path / "mine.ovpn").write_text("client\n")
    place_vpn_config(home, env, str(tmp_path / "mine.ovpn"))
    assert victim.read_text() == "root"
    written = home.path / "config" / "gluetun" / "custom.ovpn"
    assert written.read_text() == "client\n" and written.stat().st_mode & 0o777 == 0o600


@as_root
def test_a_caddy_folder_behind_a_link_of_the_user_is_refused(tmp_path: Path) -> None:
    home = Home(tmp_path / "arr")
    (home.path / "config").mkdir(parents=True)
    (tmp_path / "etc").mkdir()
    link(home.path / "config" / "caddy", tmp_path / "etc", USER)
    with pytest.raises(UserError, match=r"Caddyfile.*gehört nicht root.*chown -h"):
        proxy.write_caddyfile(home, State(packages=["proxy", "movies"]), {})
    assert list((tmp_path / "etc").iterdir()) == []
