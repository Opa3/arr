"""The first setup of Jellyfin, Audiobookshelf and Seerr by `arr connect`: account, libraries, API
key. The stand-ins answer as the real services did when arr was tried with them."""

from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

from arrcli.connect import links, setup, wire
from arrcli.connect.keys import discover

from fakes import FakeAudiobookshelf, FakeJellyfin, FakeSeerr, FakeServarr

FOLDERS = ["/data/movies", "/data/tv", "/data/movies-4k", "/data/tv-4k"]
EVERYTHING = ["radarr", "sonarr", "audioarr", "jellyfin", "audiobookshelf", "seerr"]


class House:
    """A fresh installation: the services run and nobody has opened them yet."""

    def __init__(self, root: Path, stack: ExitStack) -> None:
        self.root = root
        self.jellyfin = FakeJellyfin(root / "jellyfin/data/data/jellyfin.db", FOLDERS)
        self.audiobookshelf = FakeAudiobookshelf()
        self.seerr = FakeSeerr("seerr-key", self.jellyfin)
        self.seerr.initialized = False
        self.radarr = FakeServarr("radarr", "radarr-key")
        for server in (self.jellyfin, self.audiobookshelf, self.seerr, self.radarr):
            stack.enter_context(server)
        self.installed = list(EVERYTHING)
        self.saved: Dict[str, Any] = {}
        (root / "radarr").mkdir(parents=True)
        (root / "radarr/config.xml").write_text(
            "<Config><ApiKey>radarr-key</ApiKey><Port>7878</Port></Config>"
        )

    def options(self, **kw: Any) -> wire.Options:
        # Seerr has a key in its file from the start, and says there whether it is set up
        (self.root / "seerr").mkdir(exist_ok=True)
        (self.root / "seerr/settings.json").write_text(
            json.dumps(
                {
                    "main": {"apiKey": "seerr-key"},
                    "public": {"initialized": self.seerr.initialized},
                }
            )
        )
        servers = ("jellyfin", "audiobookshelf", "seerr", "radarr")
        base: Dict[str, Any] = {
            "config_root": self.root,
            "installed": self.installed,
            "logins": True,
            "host_ip": "192.168.1.20",
            "reach": {name: getattr(self, name).url for name in servers},
            "abs_token": self.saved.get("audiobookshelf", {}).get("api_key", ""),
        }
        return wire.Options(**{**base, **kw})

    def connect(self, **kw: Any) -> Dict[str, str]:
        """``{"jellyfin Konto": "done", "radarr→seerr": "done"}``; the texts are in
        ``self.said``."""
        options = self.options(**kw)
        found = discover(options.config_root, ["radarr", "jellyfin", "seerr"], {})
        report = wire.Report()
        store = wire.SecretStore(lambda: self.saved, self.saved.update)
        store.drop = lambda name: self.saved.pop(name, None)  # type: ignore[method-assign]
        links.run(options, found, report, store)
        self.said = "\n".join(line.text for line in report.lines)
        states = {}
        for line in report.lines:
            if line.link:
                source, target, what = line.link
                name = f"{target} {what}" if source in ("", "jellyfin") else f"{source}→{target}"
                states[name] = line.state
        return states

    def writes(self) -> List[str]:
        """What arr changed in the services since the last time this was asked."""
        out = []
        for server in (self.jellyfin, self.audiobookshelf, self.seerr):
            out += [f"{m} {p}" for m, p, _body in server.requests if m != "GET"]
            server.requests.clear()
        return out


@pytest.fixture
def house(tmp_path: Path) -> Iterator[House]:
    with ExitStack() as stack:
        yield House(tmp_path / "config", stack)


SETUP = [
    "jellyfin Konto",
    "jellyfin Bibliotheken",
    "audiobookshelf Konto",
    "audiobookshelf Bibliotheken",
    "seerr Anmeldung",
]


# --- a new installation ------------------------------------------------------------------------


def test_nobody_has_to_open_anything(house: House) -> None:
    states = house.connect()
    assert {name: states[name] for name in SETUP} == dict.fromkeys(SETUP, "done"), house.said

    jellyfin, shelf, seerr = house.jellyfin, house.audiobookshelf, house.seerr
    for name, server in (("jellyfin", jellyfin), ("audiobookshelf", shelf)):
        saved = house.saved[name]
        assert (server.user, server.password) == (saved["user"], saved["password"]), name
        assert saved["user"] == "admin" and len(saved["password"]) >= 20, name
        assert saved["password"] not in house.said and saved["api_key"] not in house.said, name
    assert house.saved["jellyfin"]["password"] != house.saved["audiobookshelf"]["password"]
    assert jellyfin.set_up and jellyfin.configuration["PreferredMetadataLanguage"] == "de"
    assert jellyfin.tokens == [], "arr logs out again and keeps only its key"
    assert [k["AppName"] for k in jellyfin.keys] == ["arr"]
    assert [
        (lib["Name"], lib["CollectionType"], lib["Locations"]) for lib in jellyfin.libraries
    ] == [
        ("Filme", "movies", ["/data/movies"]),
        ("Serien", "tvshows", ["/data/tv"]),
    ]
    assert jellyfin.scans, "what is in the folders already shows up"
    assert shelf.settings["language"] == "de"
    assert [
        (lib["name"], lib["folders"], lib["mediaType"], lib["provider"]) for lib in shelf.libraries
    ] == [
        ("Hörbücher", [{"fullPath": "/data/books"}], "book", "audible.de"),
        ("E-Books", [{"fullPath": "/data/ebooks"}], "book", "audible.de"),
    ]
    assert shelf.scans == ["lib-1", "lib-2"]
    assert seerr.initialized and seerr.admin == "admin" and seerr.main["locale"] == "de"
    assert {n: lib["enabled"] for n, lib in seerr.libraries.items()} == {
        "Filme": True, "Serien": True,
    }  # fmt: skip
    assert seerr.jellyfin["ip"] == "jellyfin" and seerr.synced == 1
    assert seerr.jellyfin["externalHostname"] == "http://192.168.1.20:8096"


def test_the_same_run_goes_on_with_the_new_keys(house: House) -> None:
    """Radarr goes into Seerr, and the apps get the keys of Jellyfin and Audiobookshelf."""
    options = house.options()
    found = discover(options.config_root, ["radarr", "jellyfin", "seerr"], {})
    assert not found["jellyfin"].ok and not found["seerr"].ok
    store = wire.SecretStore(lambda: house.saved, house.saved.update)
    report = wire.Report()
    links.run(options, found, report, store)
    assert [row["name"] for row in house.seerr.servers["radarr"]] == ["Radarr"]
    assert found["jellyfin"].ok and found["jellyfin"].api_key == "jellyfin-key-1"
    assert options.abs_token == "abs-key-1"


def test_the_second_run_changes_nothing(house: House) -> None:
    house.connect()
    before = json.dumps(house.saved)
    assert house.writes()
    states = house.connect()
    assert {name: states[name] for name in SETUP} == dict.fromkeys(SETUP, "already"), house.said
    assert house.writes() == [] and json.dumps(house.saved) == before


def test_seasons_and_episodes_get_a_source_too(house: House) -> None:
    """Jellyfin's own page leaves TheMovieDb off for them, and they stay without a title."""
    house.connect()
    series = house.jellyfin.libraries[1]["LibraryOptions"]
    assert series["EnableRealtimeMonitor"] is True
    assert {o["Type"]: o["MetadataFetchers"] for o in series["TypeOptions"]} == {
        "Series": ["TheMovieDb"], "Season": ["TheMovieDb"], "Episode": ["TheMovieDb"],
    }  # fmt: skip
    assert series["TypeOptions"][0]["ImageFetchers"] == ["TheMovieDb", "Screen Grabber"]
    assert series["TypeOptions"][0]["SimilarItemProviders"] == []


def test_seerr_sends_people_to_the_public_name_of_jellyfin(house: House) -> None:
    house.connect(browser={"jellyfin": "https://jellyfin.example.com"})
    assert house.seerr.jellyfin["externalHostname"] == "https://jellyfin.example.com"


@pytest.mark.parametrize(
    "installed, wanted",
    [
        (["jellyfin", "radarr"], ["Filme"]),
        (["jellyfin", "sonarr", "sonarr4k"], ["Serien", "Serien 4K"]),
        (["jellyfin"], []),
        (["audiobookshelf"], ["Hörbücher"]),
        (["audiobookshelf", "audioarr"], ["Hörbücher", "E-Books"]),
    ],
)
def test_only_folders_that_something_fills_get_a_library(
    installed: List[str], wanted: List[str]
) -> None:
    assert [lib.title for lib in setup.libraries_for(installed[0], installed)] == wanted


# --- not yet, or not to the end ----------------------------------------------------------------


def test_a_dry_run_says_what_would_happen_and_touches_nothing(house: House) -> None:
    states = house.connect(dry_run=True)
    assert {name: states[name] for name in SETUP} == dict.fromkeys(SETUP, "todo"), house.said
    assert states["radarr→seerr"] == "todo", "it comes after the setup, nothing is in its way"
    assert "Filme (/data/movies), Serien (/data/tv)" in house.said
    assert house.writes() == [] and house.saved == {}


def test_a_jellyfin_that_still_starts_waits_for_the_next_run(house: House) -> None:
    house.jellyfin.starting = True
    states = house.connect()
    assert states["jellyfin Konto"] == "blocked" and "antwortet noch nicht" in house.said
    assert states["jellyfin Bibliotheken"] == states["seerr Anmeldung"] == "blocked"
    assert states["audiobookshelf Bibliotheken"] == "done"
    assert "jellyfin" not in house.saved
    house.jellyfin.starting = False
    states = house.connect()
    assert states["jellyfin Bibliotheken"] == states["seerr Anmeldung"] == "done", house.said


@pytest.mark.parametrize("wizard_done", [False, True])
def test_a_run_that_broke_off_goes_on(house: House, wizard_done: bool) -> None:
    """The services know the password, and arr had no time for the key."""
    for name in ("jellyfin", "audiobookshelf"):
        house.saved[name] = {"user": "admin", "password": "from-the-first-run", "pending": True}
    house.jellyfin.asked_for_user = True
    house.jellyfin.user, house.jellyfin.password = "admin", "from-the-first-run"
    house.jellyfin.set_up = wizard_done
    house.audiobookshelf.person("admin", "from-the-first-run")
    states = house.connect()
    assert {name: states[name] for name in SETUP} == dict.fromkeys(SETUP, "done"), house.said
    assert house.jellyfin.set_up
    for name in ("jellyfin", "audiobookshelf"):
        assert house.saved[name]["password"] == "from-the-first-run"
        assert house.saved[name]["pending"] is False


def test_an_error_keeps_the_password_for_the_next_run(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    from arrcli.http import HttpError

    def broken(self: setup.Jellyfin, user: str, password: str) -> str:
        raise HttpError(500, "POST /Auth/Keys: 500")

    with monkeypatch.context() as patch:
        patch.setattr(setup.Jellyfin, "new_key", broken)
        assert house.connect()["jellyfin Konto"] == "fail"
    assert house.saved["jellyfin"]["pending"] is True
    first = house.saved["jellyfin"]["password"]
    assert house.connect()["jellyfin Konto"] == "done", house.said
    assert house.jellyfin.password == first


# --- somebody else was there -------------------------------------------------------------------


def test_somebody_in_the_middle_of_the_setup_is_left_alone(house: House) -> None:
    house.jellyfin.asked_for_user = True
    house.jellyfin.user, house.jellyfin.password = "alex", "mine"
    states = house.connect()
    assert states["jellyfin Konto"] == "blocked" and "jemand anders richtet" in house.said
    assert not house.jellyfin.set_up and house.jellyfin.user == "alex"
    assert "jellyfin" not in house.saved, "a password that does not fit is not kept"
    assert "noch das Konto in Jellyfin" in house.said


def test_a_service_that_a_person_set_up_stays_theirs(house: House) -> None:
    house.jellyfin.person("alex", "mine")
    house.audiobookshelf.person("alex", "mine")
    states = house.connect()
    assert states["jellyfin Konto"] == states["audiobookshelf Konto"] == "already"
    assert states["jellyfin Bibliotheken"] == states["audiobookshelf Bibliotheken"] == "already"
    assert states["seerr Anmeldung"] == "manual", "arr does not know the password"
    assert "http://jellyfin:8096" in house.said
    assert house.writes() == [] and not {"jellyfin", "audiobookshelf"} & set(house.saved)


def test_with_a_key_of_the_person_only_an_empty_service_gets_libraries(house: House) -> None:
    house.jellyfin.person("alex", "mine")
    house.jellyfin.make_key("Filmarr")
    assert house.connect()["jellyfin Bibliotheken"] == "done"
    del house.jellyfin.libraries[1]
    house.saved.clear()
    assert house.connect()["jellyfin Bibliotheken"] == "already"
    assert "Serien (/data/tv) gibt es dort nicht" in house.said
    assert [lib["Name"] for lib in house.jellyfin.libraries] == ["Filme"]


def test_a_library_above_the_folder_is_enough(house: House) -> None:
    house.jellyfin.person("alex", "mine")
    house.jellyfin.make_key("Filmarr")
    house.jellyfin.libraries.append({"Name": "Alles", "Locations": ["/data/"]})
    assert house.connect()["jellyfin Bibliotheken"] == "already"
    assert "sind da" in house.said and len(house.jellyfin.libraries) == 1


def test_a_library_that_somebody_removed_comes_back_only_on_demand(house: House) -> None:
    house.connect()
    house.jellyfin.libraries.clear()
    assert house.connect()["jellyfin Bibliotheken"] == "already"
    assert "arr connect jellyfin --force" in house.said and house.jellyfin.libraries == []
    assert house.connect(force=True)["jellyfin Bibliotheken"] == "done"
    assert [lib["Name"] for lib in house.jellyfin.libraries] == ["Filme", "Serien"]


def test_a_service_added_later_gets_its_library_and_seerr_looks_into_it(house: House) -> None:
    house.connect()
    house.seerr.libraries["Serien"]["enabled"] = False  # the person does not want this one there
    house.installed.append("radarr4k")
    states = house.connect()
    assert states["jellyfin Bibliotheken"] == states["seerr Anmeldung"] == "done"
    assert [lib["Name"] for lib in house.jellyfin.libraries] == ["Filme", "Serien", "Filme 4K"]
    assert {n: lib["enabled"] for n, lib in house.seerr.libraries.items()} == {
        "Filme": True, "Serien": False, "Filme 4K": True,
    }  # fmt: skip


def test_seerr_after_somebody_changed_the_password_in_jellyfin(house: House) -> None:
    house.installed.remove("seerr")
    house.connect()
    house.installed.append("seerr")
    house.jellyfin.password = "changed-by-the-person"
    states = house.connect()
    assert states["seerr Anmeldung"] == "blocked" and not house.seerr.initialized
    assert "nicht mehr" in house.said and "http://jellyfin:8096" in house.said


def test_seerr_with_another_media_server_is_left_to_the_person(house: House) -> None:
    house.seerr.kind = 1  # Plex
    assert house.connect()["seerr Anmeldung"] == "manual"
    assert not house.seerr.initialized


def test_a_seerr_setup_that_broke_off_goes_on(house: House) -> None:
    """It takes the address of Jellyfin only once."""
    house.installed.remove("seerr")
    house.connect()
    house.installed.append("seerr")
    house.seerr.kind = 2
    assert house.connect()["seerr Anmeldung"] == "done", house.said
    assert house.seerr.initialized


def test_a_system_that_arr_did_not_install_is_not_set_up(house: House) -> None:
    """``arr connect`` for somebody else's stack: no logins, no accounts."""
    states = house.connect(logins=False)
    assert not {n for n in SETUP if n != "seerr Anmeldung"} & set(states)
    assert states.get("seerr Anmeldung") in (None, "manual")
    assert house.writes() == [] and house.saved == {}


# --- the graphics card ---------------------------------------------------------------------

VAINFO = """\
vainfo: Supported profile and entrypoints
      VAProfileMPEG2Main              : VAEntrypointVLD
      VAProfileH264Main               : VAEntrypointVLD
      VAProfileH264High               : VAEntrypointEncSliceLP
      VAProfileHEVCMain               : VAEntrypointVLD
      VAProfileHEVCMain10             : VAEntrypointVLD
      VAProfileVP8Version0_3          : VAEntrypointEncSlice
      VAProfileVP9Profile0            : VAEntrypointVLD
      VAProfileVP9Profile2            : VAEntrypointVLD
      VAProfileAV1Profile0            : VAEntrypointVLD
"""


def _card(kind: str = "intel", vainfo: str = VAINFO, **kw: Any) -> Dict[str, Any]:
    device = "/dev/dri/renderD128"
    return {"gpu": kind, "gpu_device": device, "vainfo": lambda _device: vainfo, **kw}


def test_jellyfin_converts_on_the_card_from_its_first_setup_on(house: House) -> None:
    assert house.connect(**_card())["jellyfin Grafikkarte"] == "done", house.said
    set_up = house.jellyfin.encoding
    assert set_up["HardwareAccelerationType"] == "qsv"
    assert set_up["VaapiDevice"] == set_up["QsvDevice"] == "/dev/dri/renderD128"
    assert set_up["EnableHardwareEncoding"] and set_up["EnableVppTonemapping"]
    # What the card can read (VP8 it can only write).
    assert set_up["HardwareDecodingCodecs"] == ["h264", "hevc", "mpeg2video", "vp9", "av1"]
    assert set_up["EnableDecodingColorDepth10Hevc"] and set_up["EnableDecodingColorDepth10Vp9"]
    assert set_up["EncodingThreadCount"] == -1  # everything else stays
    assert house.connect(**_card())["jellyfin Grafikkarte"] == "already", house.said


def test_what_a_person_chose_for_the_card_stays_theirs(house: House) -> None:
    house.jellyfin.encoding["HardwareAccelerationType"] = "vaapi"
    assert house.connect(**_card())["jellyfin Grafikkarte"] == "already", house.said
    assert house.jellyfin.encoding["HardwareAccelerationType"] == "vaapi"
    assert house.connect(**_card(force=True))["jellyfin Grafikkarte"] == "done", house.said
    assert house.jellyfin.encoding["HardwareAccelerationType"] == "qsv"


def test_an_amd_card_goes_through_vaapi(house: House) -> None:
    house.connect(**_card("amd"))
    assert house.jellyfin.encoding["HardwareAccelerationType"] == "vaapi"
    assert not house.jellyfin.encoding["EnableVppTonemapping"]


def test_an_nvidia_card_goes_through_nvenc(house: House) -> None:
    house.connect(**_card("nvidia", vainfo=""))
    set_up = house.jellyfin.encoding
    assert set_up["HardwareAccelerationType"] == "nvenc" and set_up["EnableTonemapping"]
    assert set_up["HardwareDecodingCodecs"] == ["h264", "hevc", "mpeg2video", "vc1"]


def test_a_card_that_cannot_be_asked_keeps_jellyfins_formats(house: House) -> None:
    assert house.connect(**_card(vainfo=""))["jellyfin Grafikkarte"] == "done", house.said
    assert house.jellyfin.encoding["HardwareDecodingCodecs"] == ["h264", "vc1"]
    assert "Formate" in house.said


def test_without_a_card_jellyfin_is_not_asked_about_one(house: House) -> None:
    assert "jellyfin Grafikkarte" not in house.connect()


def test_a_dry_run_leaves_the_card_alone(house: House) -> None:
    states = house.connect(dry_run=True, **_card())
    assert states["jellyfin Grafikkarte"] == "todo", house.said
    assert house.jellyfin.encoding["HardwareAccelerationType"] == "none"


def test_a_jellyfin_that_a_person_set_up_is_told_where_to_switch_it_on(house: House) -> None:
    house.jellyfin.person("sam", "their-own-password")
    states = house.connect(**_card())
    assert states["jellyfin Grafikkarte"] == "manual", house.said
    assert "Hardwarebeschleunigung" in house.said
