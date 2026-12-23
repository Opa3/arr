from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from arrcli.connect import keys

RADARR_XML = """<?xml version="1.0" encoding="utf-8"?>
<Config>
  <BindAddress>*</BindAddress>
  <Port>7878</Port>
  <UrlBase>/radarr/</UrlBase>
  <ApiKey>radarr-test-key</ApiKey>
</Config>
"""

SAB_INI = """__version__ = 19
[misc]
host_whitelist = abc,
api_key = sab-test-key
port = 8080
url_base = /sab
[servers]
[[news.example.com]]
api_key = not-this-one
[ concerning ]
"""

BAZARR_YAML = """general:
  ip: 0.0.0.0
  port: 6767
  base_url: /bazarr
auth:
  type: null
  apikey: bazarr-test-key
sonarr:
  apikey: not-this-one
"""

BAZARR_INI = """[general]
port = 6767
base_url =

[auth]
apikey = bazarr-ini-key
"""


def test_radarr_xml(tmp_path: Path) -> None:
    path = tmp_path / "config.xml"
    path.write_text(RADARR_XML, encoding="utf-8")
    found = keys.read_arr_xml("radarr", path)
    assert found.ok
    assert (found.api_key, found.port, found.url_base) == ("radarr-test-key", 7878, "/radarr")


def test_xml_without_key(tmp_path: Path) -> None:
    path = tmp_path / "config.xml"
    path.write_text("<Config><Port>1</Port></Config>", encoding="utf-8")
    found = keys.read_arr_xml("radarr", path)
    assert not found.ok
    assert "ApiKey" in found.problem


def test_xml_broken_and_missing(tmp_path: Path) -> None:
    broken = tmp_path / "config.xml"
    broken.write_text("<Config><ApiKey>", encoding="utf-8")
    assert "nicht lesbar" in keys.read_arr_xml("radarr", broken).problem
    assert "nicht lesbar" in keys.read_arr_xml("radarr", tmp_path / "gone.xml").problem


def test_sabnzbd_reads_misc_only(tmp_path: Path) -> None:
    path = tmp_path / "sabnzbd.ini"
    path.write_text(SAB_INI, encoding="utf-8")
    found = keys.read_sabnzbd("sabnzbd", path)
    assert (found.api_key, found.port, found.url_base) == ("sab-test-key", 8080, "/sab")


def test_bazarr_yaml(tmp_path: Path) -> None:
    path = tmp_path / "config" / "config.yaml"
    path.parent.mkdir()
    path.write_text(BAZARR_YAML, encoding="utf-8")
    found = keys.read_bazarr("bazarr", path)
    assert (found.api_key, found.port, found.url_base) == ("bazarr-test-key", 6767, "/bazarr")


def test_bazarr_falls_back_to_ini(tmp_path: Path) -> None:
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "config.ini").write_text(BAZARR_INI, encoding="utf-8")
    found = keys.read_bazarr("bazarr", folder / "config.yaml")
    assert found.api_key == "bazarr-ini-key"
    assert found.url_base == ""


def test_bazarr_nothing_there(tmp_path: Path) -> None:
    assert "nicht gefunden" in keys.read_bazarr("bazarr", tmp_path / "config.yaml").problem


def test_seerr_json(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"main": {"apiKey": "seerr-test-key"}}', encoding="utf-8")
    assert keys.read_seerr("seerr", path).api_key == "seerr-test-key"
    done = '{"main": {"apiKey": "seerr-test-key"}, "public": {"initialized": %s}}'
    path.write_text(done % "true", encoding="utf-8")
    assert keys.read_seerr("seerr", path).api_key == "seerr-test-key"
    path.write_text(done % "false", encoding="utf-8")  # it has a key from the start, but refuses it
    assert "noch nicht eingerichtet" in keys.read_seerr("seerr", path).problem
    path.write_text('{"main": {}}', encoding="utf-8")
    assert "noch nicht eingerichtet" in keys.read_seerr("seerr", path).problem
    path.write_text("{nope", encoding="utf-8")
    assert "nicht lesbar" in keys.read_seerr("seerr", path).problem


def _jellyfin_db(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE ApiKeys (Name TEXT, AccessToken TEXT, DateCreated TEXT)")
        db.executemany("INSERT INTO ApiKeys VALUES (?, ?, ?)", rows)


def test_jellyfin_prefers_a_key_made_for_arr(tmp_path: Path) -> None:
    path = tmp_path / "data" / "jellyfin.db"
    _jellyfin_db(
        path,
        [
            ("Jellyseerr", "newest", "2026-12-03"),
            ("Filmarr", "for-filmarr", "2026-12-01"),
            ("Other", "oldest", "2026-11-01"),
        ],
    )
    assert keys.read_jellyfin("jellyfin", path).api_key == "for-filmarr"


def test_jellyfin_takes_newest_otherwise(tmp_path: Path) -> None:
    path = tmp_path / "data" / "jellyfin.db"
    _jellyfin_db(path, [("A", "old", "2026-01-01"), ("B", "new", "2026-02-01")])
    assert keys.read_jellyfin("jellyfin", path).api_key == "new"


def test_jellyfin_without_keys_or_database(tmp_path: Path) -> None:
    path = tmp_path / "data" / "jellyfin.db"
    _jellyfin_db(path, [])
    assert "noch keinen API-Key" in keys.read_jellyfin("jellyfin", path).problem
    assert "nicht gefunden" in keys.read_jellyfin("jellyfin", tmp_path / "x.db").problem


@pytest.mark.parametrize("place", ["data/data", "data"])
def test_jellyfin_database_is_found_in_both_images(tmp_path: Path, place: str) -> None:
    """linuxserver/jellyfin, which arr installs, keeps it one folder deeper than Jellyfin's own."""
    _jellyfin_db(tmp_path / "jellyfin" / place / "jellyfin.db", [("arr", "the-key", "2026-12-01")])
    found = keys.discover(tmp_path, ["jellyfin"])["jellyfin"]
    assert found.ok and found.api_key == "the-key"


def test_jellyfin_other_schema_is_reported_not_raised(tmp_path: Path) -> None:
    path = tmp_path / "data" / "jellyfin.db"
    path.parent.mkdir()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE Other (x TEXT)")
    assert "nicht lesbar" in keys.read_jellyfin("jellyfin", path).problem


def test_discover_uses_folders_and_default_ports(tmp_path: Path) -> None:
    (tmp_path / "radarr").mkdir()
    (tmp_path / "radarr" / "config.xml").write_text(
        "<Config><ApiKey>k1</ApiKey></Config>", encoding="utf-8"
    )
    elsewhere = tmp_path / "somewhere"
    elsewhere.mkdir()
    (elsewhere / "config.xml").write_text("<Config><ApiKey>k2</ApiKey></Config>", encoding="utf-8")
    found = keys.discover(tmp_path, ["radarr", "sonarr", "qbittorrent"], {"sonarr": elsewhere})
    assert set(found) == {"radarr", "sonarr"}  # qBittorrent has no reader
    assert found["radarr"].api_key == "k1" and found["radarr"].port == 7878
    assert found["sonarr"].api_key == "k2" and found["sonarr"].port == 8989
