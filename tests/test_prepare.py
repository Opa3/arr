from __future__ import annotations

import os
from pathlib import Path

import pytest

from arrcli import prepare
from arrcli.config import DEFAULT_SUBNET, Home, State
from arrcli.ui import UserError


def test_default_env_keeps_what_is_there(tmp_path: Path) -> None:
    state = State(packages=["audiobooks"])
    env = prepare.default_env(
        state, Home(tmp_path), {"TZ": "UTC", "MY": "x"}, "/srv/media", 1001, 1002, "Europe/Berlin"
    )
    assert env["TZ"] == "UTC" and env["MY"] == "x"
    assert (env["PUID"], env["PGID"]) == ("1001", "1002")
    assert env["ARR_SUBNET"] == DEFAULT_SUBNET
    assert env["CONFIG_ROOT"] == str(tmp_path / "config")
    assert "SEARXNG_SECRET" not in env and "VPN_PORT_FORWARDING" not in env


def test_versions_of_the_apps_are_only_written_for_installed_apps(tmp_path: Path) -> None:
    plain = prepare.default_env(
        State(packages=["audiobooks"]), Home(tmp_path), {}, "/m", 1, 1, "UTC"
    )
    assert "AUDIOARR_VERSION" not in plain and "FILMARR_VERSION" not in plain
    both = State(packages=["audiobooks", "movies", "audioarr", "filmarr"])
    env = prepare.default_env(both, Home(tmp_path), {}, "/m", 1, 1, "UTC")
    assert env["AUDIOARR_VERSION"] and env["FILMARR_VERSION"]


def test_default_env_makes_secrets_only_once(tmp_path: Path) -> None:
    state = State(packages=["audiobooks", "websearch"])
    first = prepare.default_env(state, Home(tmp_path), {}, "/m", 1, 1, "UTC")
    assert len(first["SEARXNG_SECRET"]) == 64
    again = prepare.default_env(state, Home(tmp_path), first, "/m", 1, 1, "UTC")
    assert again["SEARXNG_SECRET"] == first["SEARXNG_SECRET"]


def test_mousehole_gets_a_password_once_and_the_hosts_it_may_be_reached_by(tmp_path: Path) -> None:
    state = State(packages=["audiobooks", "mam"])
    first = prepare.default_env(state, Home(tmp_path), {}, "/m", 1, 1, "UTC")
    assert len(first["MOUSEHOLE_AUTH_PASSWORD"]) >= 20
    hosts = first["MOUSEHOLE_ALLOWED_HOSTS"].split(",")
    assert hosts[:3] == ["localhost", "127.0.0.1", "[::1]"] and len(hosts) == 4
    mine = dict(first, MOUSEHOLE_ALLOWED_HOSTS="localhost,arr.example.org")
    again = prepare.default_env(state, Home(tmp_path), mine, "/m", 1, 1, "UTC")
    assert again["MOUSEHOLE_AUTH_PASSWORD"] == first["MOUSEHOLE_AUTH_PASSWORD"]
    assert again["MOUSEHOLE_ALLOWED_HOSTS"] == "localhost,arr.example.org"  # hand edits stay
    plain = prepare.default_env(
        State(packages=["audiobooks"]), Home(tmp_path), {}, "/m", 1, 1, "UTC"
    )
    assert "MOUSEHOLE_AUTH_PASSWORD" not in plain


def test_vpn_missing_depends_on_the_vpn_type() -> None:
    wire = State(packages=["audiobooks", "vpn"])
    assert prepare.vpn_missing(wire, {}) == ["VPN_SERVICE_PROVIDER", "WIREGUARD_PRIVATE_KEY"]
    complete = {"VPN_SERVICE_PROVIDER": "x", "WIREGUARD_PRIVATE_KEY": "y"}
    assert prepare.vpn_missing(wire, complete) == []
    ovpn = State(packages=["audiobooks", "vpn"], vpn_type="openvpn")
    assert "OPENVPN_USER" in prepare.vpn_missing(ovpn, {"VPN_SERVICE_PROVIDER": "x"})
    assert prepare.vpn_missing(State(packages=["audiobooks"]), {}) == []


def test_folders_follow_the_services(tmp_path: Path) -> None:
    media, config = prepare.folders(
        State(packages=["movies", "usenet", "vpn"]), tmp_path / "m", tmp_path / "c"
    )
    names = {p.relative_to(tmp_path / "m").as_posix() for p in media}
    assert {"movies", "tv", "downloads/torrents", "downloads/usenet/complete"} <= names
    assert "books" not in names
    assert tmp_path / "c" / "radarr" in config and tmp_path / "c" / "gluetun" in config
    assert tmp_path / "c" / "searxng" not in config


def test_audiobookshelf_gets_config_and_metadata_folders(tmp_path: Path) -> None:
    _media, config = prepare.folders(State(packages=["audiobooks"]), tmp_path / "m", tmp_path / "c")
    assert tmp_path / "c" / "audiobookshelf" / "config" in config
    assert tmp_path / "c" / "audiobookshelf" / "metadata" in config


def test_make_reports_only_what_it_created(tmp_path: Path) -> None:
    (tmp_path / "exists").mkdir()
    created = prepare._make(tmp_path / "exists" / "a" / "b")
    assert created == [tmp_path / "exists" / "a", tmp_path / "exists" / "a" / "b"]
    assert prepare._make(tmp_path / "exists") == []


def test_create_folders_never_touches_existing_ones(tmp_path: Path) -> None:
    keep = tmp_path / "media"
    keep.mkdir()
    (keep / "file.txt").write_text("x")
    keep.chmod(0o700)
    created, _warning = prepare.create_folders(
        [keep / "movies"], [tmp_path / "cfg" / "radarr"], os.getuid(), os.getgid()
    )
    assert keep / "movies" in created and keep not in created
    assert keep.stat().st_mode & 0o777 == 0o700
    assert (keep / "file.txt").read_text() == "x"


def test_create_folders_explains_a_blocked_path(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(UserError, match="lässt sich nicht anlegen"):
        prepare.create_folders([blocker / "sub"], [], 0, 0)


def test_unknown_user_is_an_error() -> None:
    with pytest.raises(UserError, match="gibt es nicht"):
        prepare.detect_owner("no-such-user-for-arr-tests")


def test_timezone_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert prepare.detect_timezone() == "Asia/Tokyo"


def test_a_4k_instance_gets_its_own_media_and_config_folders(tmp_path: Path) -> None:
    media, config = prepare.folders(
        State(packages=["movies", "series", "movies4k", "series4k"]), tmp_path / "m", tmp_path / "c"
    )
    names = {p.relative_to(tmp_path / "m").as_posix() for p in media}
    assert {"movies", "movies-4k", "tv", "tv-4k"} <= names
    assert tmp_path / "c" / "radarr4k" in config and tmp_path / "c" / "sonarr4k" in config
