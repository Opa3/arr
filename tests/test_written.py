"""Radarr and Sonarr in the files of Unpackerr and Recyclarr."""

# ruff: noqa: F811  (the fixtures of the other test files are used here by their names)
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

from arrcli.catalog import SERVICES
from arrcli.connect import written
from arrcli.connect.written import DONE, OTHER, THERE
from test_cli import Calls, calls, home, install, run  # noqa: F401  (fixtures)
from test_links import KEYS, _states, make  # noqa: F401  (fixtures)

URL, KEY = "http://radarr:7878", "0123456789abcdef0123456789abcdef"


def unpackerr(folder: Path, name: str = "radarr", **kw: Any) -> str:
    given = {"url": URL, "key": KEY, "force": False, "dry": False, **kw}
    return written.unpackerr(folder, name, **given)


def recyclarr(folder: Path, name: str = "radarr", **kw: Any) -> str:
    given = {"url": URL, "key": KEY, "force": False, "dry": False, **kw}
    return written.recyclarr(folder, name, **given)


def conf(folder: Path) -> str:
    return (folder / "unpackerr.conf").read_text()


# --- Unpackerr -----------------------------------------------------------------------------------


def test_unpackerr_gets_both(tmp_path: Path) -> None:
    written.start_unpackerr(tmp_path)
    assert unpackerr(tmp_path) == DONE and unpackerr(tmp_path) == THERE
    assert unpackerr(tmp_path, "sonarr4k", url="http://sonarr4k:8989") == DONE
    text = conf(tmp_path)
    assert text.startswith(written.UNPACKERR_START)
    assert text.endswith(
        f'[radarr.radarr]\nurl = "{URL}"\napi_key = "{KEY}"\npaths = ["/data/downloads/torrents"]\n'
        f'\n[sonarr.sonarr4k]\nurl = "http://sonarr4k:8989"\napi_key = "{KEY}"\n'
        'paths = ["/data/downloads/torrents"]\n'
    )
    assert stat.S_IMODE((tmp_path / "unpackerr.conf").stat().st_mode) == 0o600


def test_the_first_file_is_written_once(tmp_path: Path) -> None:
    (tmp_path / "unpackerr.conf").write_text("mine")
    written.start_unpackerr(tmp_path)
    assert conf(tmp_path) == "mine"


OWN = f"""\
debug = true
#[radarr.radarr]
#url = "http://old"

[radarr.mine]  # by hand
  url = "http://192.168.1.9:7878/"
  api_key = "another"

[[sonarr]]
  url = "http://x"

["radarr"."radarr"]
  api_key = 'old-key'
  timeout = "20s"
  url = '{URL}/'

[folders]
  interval = "1s"
"""


def test_what_the_person_wrote_stays(tmp_path: Path) -> None:
    (tmp_path / "unpackerr.conf").write_text(OWN)
    assert unpackerr(tmp_path) == OTHER and conf(tmp_path) == OWN
    assert unpackerr(tmp_path, force=True, dry=True) == DONE and conf(tmp_path) == OWN
    assert unpackerr(tmp_path, force=True) == DONE and unpackerr(tmp_path) == THERE
    text = conf(tmp_path)
    assert "old-key" not in text and text.count(f'url = "{URL}"') == 1
    for line in ('timeout = "20s"', 'api_key = "another"', "[folders]", '#url = "http://old"'):
        assert line in text
    assert text.index(KEY) < text.index("[folders]")


def test_the_same_radarr_under_another_name_is_not_entered_twice(tmp_path: Path) -> None:
    (tmp_path / "unpackerr.conf").write_text(f'[radarr.films]\nurl = "{URL}"\napi_key = "{KEY}"\n')
    assert unpackerr(tmp_path) == THERE
    assert unpackerr(tmp_path, "radarr4k", url="http://radarr4k:7878") == DONE


def test_no_link_is_followed(tmp_path: Path) -> None:
    """The services write in this folder too, and arr is root."""
    outside, folder = tmp_path / "outside", tmp_path / "unpackerr"
    folder.mkdir()
    outside.write_text("root's own")
    (folder / "unpackerr.conf").symlink_to(outside)
    with pytest.raises(OSError):
        unpackerr(folder)
    written.start_unpackerr(folder)
    assert outside.read_text() == "root's own"
    (folder / "unpackerr.conf").unlink()
    os.mkfifo(folder / "unpackerr.conf")
    with pytest.raises(OSError):  # and nobody waits for a pipe
        unpackerr(folder)


@pytest.mark.skipif(os.geteuid() != 0, reason="only root gives files away")
def test_the_files_belong_to_whom_the_folder_does(tmp_path: Path) -> None:
    os.chown(tmp_path, 1000, 1001)
    written.start_unpackerr(tmp_path)
    recyclarr(tmp_path)
    for path in tmp_path.rglob("*"):
        assert (path.stat().st_uid, path.stat().st_gid) == (1000, 1001), path


# --- Recyclarr -----------------------------------------------------------------------------------


def test_recyclarr_gets_the_login_and_a_first_profile(tmp_path: Path) -> None:
    assert recyclarr(tmp_path) == DONE and recyclarr(tmp_path) == THERE
    secrets = tmp_path / "secrets.yml"
    assert secrets.read_text() == f'radarr_base_url: "{URL}"\nradarr_api_key: "{KEY}"\n'
    assert stat.S_IMODE(secrets.stat().st_mode) == 0o600
    lines = (tmp_path / "configs" / "radarr.yml").read_text().splitlines()
    active = [line.split("#")[0].rstrip() for line in lines]
    assert [line for line in active if line] == [
        "radarr:",
        "  radarr:",
        "    quality_profiles:",
        "      - trash_id: 2b90e905c99490edc7c7a5787443748b",
    ]


def test_recyclarr_has_a_profile_for_each_of_the_four() -> None:
    for name in ("radarr", "sonarr", "radarr4k", "sonarr4k"):
        text = written._config(name)
        assert f"\n{name[:6]}:\n  {name}:" in text and "\n      - trash_id: " in text
        assert name in SERVICES


def test_the_profiles_are_the_persons_after_the_first_time(tmp_path: Path) -> None:
    recyclarr(tmp_path)
    own = tmp_path / "configs" / "radarr.yml"
    own.unlink()  # not wanted
    (tmp_path / "secrets.yml").write_text(
        f'mine: 1\nradarr_base_url: {URL}\nradarr_api_key: "old"\n'
    )
    assert recyclarr(tmp_path) == OTHER
    assert recyclarr(tmp_path, force=True) == DONE and recyclarr(tmp_path) == THERE
    assert not own.exists()
    assert (tmp_path / "secrets.yml").read_text() == (
        f'mine: 1\nradarr_base_url: "{URL}"\nradarr_api_key: "{KEY}"\n'
    )


def test_no_profile_beside_a_configuration_of_the_persons_own(tmp_path: Path) -> None:
    (tmp_path / "recyclarr.yml").write_text("radarr: {}")
    assert recyclarr(tmp_path) == DONE
    assert not (tmp_path / "configs").exists()


def test_a_dry_run_writes_nothing(tmp_path: Path) -> None:
    assert recyclarr(tmp_path, dry=True) == DONE and unpackerr(tmp_path, dry=True) == DONE
    assert list(tmp_path.iterdir()) == []


# --- arr connect ---------------------------------------------------------------------------------


def test_connect_enters_radarr_and_sonarr(make: Any, tmp_path: Path) -> None:
    stack = make(["radarr", "sonarr", "unpackerr", "recyclarr"])
    stack.start("radarr")
    stack.start("sonarr")
    report = stack.run(logins=True)
    states = _states(report)
    for target in ("unpackerr", "recyclarr"):
        assert states[f"radarr→{target}"] == states[f"sonarr→{target}"] == "done"
    assert KEYS["sonarr"] in conf(tmp_path / "config" / "unpackerr")
    assert "http://sonarr:8989" in (tmp_path / "config" / "recyclarr" / "secrets.yml").read_text()
    again = _states(stack.run(logins=True))
    assert again["radarr→unpackerr"] == again["sonarr→recyclarr"] == "already"


def test_connect_leaves_other_installations_alone(make: Any, tmp_path: Path) -> None:
    """In an installation of another program its files are not arr's to write."""
    stack = make(["radarr", "unpackerr"])
    stack.start("radarr")
    assert "radarr→unpackerr" not in _states(stack.run())
    assert list((tmp_path / "config" / "unpackerr").iterdir()) == []


def test_connect_says_when_the_file_cannot_be_read(make: Any, tmp_path: Path) -> None:
    stack = make(["radarr", "unpackerr"])
    stack.start("radarr")
    (tmp_path / "config" / "unpackerr" / "unpackerr.conf").write_bytes(b"\xff\xfe")
    assert _states(stack.run(logins=True))["radarr→unpackerr"] == "fail"


def test_an_installation_has_the_file_of_unpackerr_from_the_start(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "movies,unpackerr,recyclarr") == 0
    assert conf(home / "config" / "unpackerr") == written.UNPACKERR_START
    capsys.readouterr()
    assert run(home, "credentials") == 0
    assert "recyclarr: Benutzer arr  Passwort " in capsys.readouterr().out
