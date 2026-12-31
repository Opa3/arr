from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest

from arrcli.connect import wire
from arrcli.connect.keys import Found
from arrcli.http import Http

from fakes import FakeApp, RouteServer

KEYS = {"radarr": "radarr-secret-1", "sonarr": "sonarr-secret-2", "prowlarr": "prowlarr-secret-3"}


class Store:
    """An in-memory stand-in for ``.arr-secrets.json``."""

    def __init__(self) -> None:
        self.data: Dict[str, Any] = {}

    def secret_store(self) -> wire.SecretStore:
        return wire.SecretStore(lambda: self.data, self.data.update)


def _xml(key: str, port: int, base: str = "") -> str:
    return f"<Config><ApiKey>{key}</ApiKey><Port>{port}</Port><UrlBase>{base}</UrlBase></Config>"


@pytest.fixture
def config_root(tmp_path: Path) -> Path:
    for name, port in (("radarr", 7878), ("sonarr", 8989), ("prowlarr", 9696)):
        folder = tmp_path / "config" / name
        folder.mkdir(parents=True)
        (folder / "config.xml").write_text(_xml(KEYS[name], port), encoding="utf-8")
    return tmp_path / "config"


@pytest.fixture
def apps() -> Iterator[Dict[str, FakeApp]]:
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        yield {"audioarr": audioarr, "filmarr": filmarr}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("arrcli.connect.apps.time.sleep", lambda _s: None)


def _options(config_root: Path, apps: Dict[str, FakeApp], **kw: Any) -> wire.Options:
    base: Dict[str, Any] = dict(
        config_root=config_root,
        installed=["audioarr", "filmarr", "radarr", "sonarr", "prowlarr"],
        audioarr_url=apps["audioarr"].url,
        filmarr_url=apps["filmarr"].url,
    )
    base.update(kw)
    return wire.Options(**base)


def _logs(apps: Dict[str, FakeApp]):
    def get(container: str) -> str:
        return f"starting\nsetup code: {apps[container].setup_code}\nready\n"

    return get


def _run(options: wire.Options, store: Store, apps: Dict[str, FakeApp]) -> wire.Report:
    return wire.run(options, store.secret_store(), _logs(apps), ["audioarr", "filmarr"])


def _levels(report: wire.Report, level: str) -> List[str]:
    return [line.text for line in report.lines if line.level == level]


def test_fresh_install_sets_everything_up(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    store = Store()
    report = _run(_options(config_root, apps), store, apps)

    assert not report.failed, [(line.level, line.text) for line in report.lines]
    for name in ("audioarr", "filmarr"):
        assert apps[name].admin is not None and apps[name].admin[0] == "admin"
        assert store.data[name]["api_key"] == apps[name].api_key
        assert store.data[name]["admin_password"] == apps[name].admin[1]

    kinds = {c["kind"]: c for c in apps["filmarr"].connections}
    assert set(kinds) == {"radarr", "sonarr", "prowlarr"}
    assert kinds["radarr"]["base_url"] == "http://radarr:7878"
    assert kinds["radarr"]["api_key"] == KEYS["radarr"]

    assert apps["audioarr"].settings["prowlarr"] == {
        "url": "http://prowlarr:9696",
        "api_key": KEYS["prowlarr"],
    }
    # The apps know each other, with their container names.
    assert apps["audioarr"].settings["filmarr"] == {
        "url": "http://filmarr:8586",
        "api_key": apps["filmarr"].api_key,
    }
    assert apps["filmarr"].settings["audioarr"] == {
        "url": "http://audioarr:8585",
        "api_key": apps["audioarr"].api_key,
    }


def test_nothing_secret_appears_in_the_report(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    store = Store()
    report = _run(_options(config_root, apps), store, apps)
    text = "\n".join(line.text for line in report.lines)
    secrets = list(KEYS.values()) + [apps[n].api_key for n in apps]
    secrets += [store.data[n]["admin_password"] for n in apps]
    for secret in secrets:
        assert secret not in text


def test_second_run_changes_nothing(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    store = Store()
    _run(_options(config_root, apps), store, apps)
    keys_before = {n: apps[n].keys_made for n in apps}
    writes_before = {n: [r for r in apps[n].requests if r[0] in ("POST", "PATCH")] for n in apps}

    report = _run(_options(config_root, apps), store, apps)

    assert not report.failed
    assert {n: apps[n].keys_made for n in apps} == keys_before
    for name in apps:
        later = [r for r in apps[name].requests if r[0] in ("POST", "PATCH")]
        assert later == writes_before[name]  # no write at all
    assert _levels(report, "skip")
    assert not _levels(report, "ok")[len(KEYS) :]  # only the "key found" lines


def test_existing_entries_are_not_overwritten(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    store = Store()
    _run(_options(config_root, apps), store, apps)
    apps["filmarr"].connections[0]["base_url"] = "http://changed-by-hand:1"
    apps["audioarr"].settings["prowlarr"]["url"] = "http://changed-by-hand:2"
    _run(_options(config_root, apps), store, apps)
    assert apps["filmarr"].connections[0]["base_url"] == "http://changed-by-hand:1"
    assert apps["audioarr"].settings["prowlarr"]["url"] == "http://changed-by-hand:2"


def test_force_overwrites(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    store = Store()
    _run(_options(config_root, apps), store, apps)
    apps["filmarr"].connections[0]["base_url"] = "http://changed-by-hand:1"
    apps["audioarr"].settings["prowlarr"]["url"] = "http://changed-by-hand:2"
    _run(_options(config_root, apps, force=True), store, apps)
    assert apps["filmarr"].connections[0]["base_url"].startswith("http://radarr")
    assert apps["audioarr"].settings["prowlarr"]["url"] == "http://prowlarr:9696"
    assert len(apps["filmarr"].connections) == 3  # patched, not duplicated


def test_dry_run_changes_nothing(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    store = Store()
    report = _run(_options(config_root, apps, dry_run=True), store, apps)
    for name in apps:
        assert apps[name].admin is None
        assert not [r for r in apps[name].requests if r[0] in ("POST", "PATCH", "PUT")]
    assert store.data == {}
    assert any("Trockenlauf" in line.text for line in report.lines)


def test_dry_run_with_known_keys_plans_the_entries(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    store = Store()
    _run(_options(config_root, apps), store, apps)
    apps["filmarr"].connections.clear()
    count = len(apps["filmarr"].requests)
    report = _run(_options(config_root, apps, dry_run=True), store, apps)
    assert apps["filmarr"].connections == []
    new = [r for r in apps["filmarr"].requests[count:] if r[0] in ("POST", "PATCH")]
    assert new == []
    assert any("würde http://radarr:7878 eintragen" in line.text for line in report.lines)


def test_app_with_admin_and_unknown_key_asks_for_a_key(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    apps["audioarr"].admin = ("someone", "secret")
    apps["audioarr"].api_key = "the-real-key"
    report = _run(_options(config_root, apps), Store(), apps)
    failures = _levels(report, "fail")
    assert len(failures) == 1
    assert "AudioARR" in failures[0] and "ARR_AUDIOARR_KEY" in failures[0]
    # Filmarr was still set up.
    assert apps["filmarr"].admin is not None


def test_given_key_is_used(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    apps["audioarr"].admin = ("someone", "secret")
    apps["audioarr"].api_key = "the-real-key"
    options = _options(config_root, apps, keys={"audioarr": "the-real-key"})
    report = _run(options, Store(), apps)
    assert not report.failed
    assert apps["audioarr"].settings["prowlarr"]["api_key"] == KEYS["prowlarr"]


def test_wrong_given_key_warns_and_fails_cleanly(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    apps["audioarr"].admin = ("someone", "secret")
    apps["audioarr"].api_key = "the-real-key"
    options = _options(config_root, apps, keys={"audioarr": "stale-key"})
    report = _run(options, Store(), apps)
    assert any("gilt nicht" in text for text in _levels(report, "warn"))
    assert _levels(report, "fail")


def test_rotate_keys_uses_the_saved_admin(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    store = Store()
    _run(_options(config_root, apps), store, apps)
    first = store.data["filmarr"]["api_key"]
    apps["filmarr"].api_key = "changed-elsewhere"  # the saved key stops working
    report = _run(_options(config_root, apps, rotate_keys=True), store, apps)
    assert not report.failed
    assert store.data["filmarr"]["api_key"] not in (first, "changed-elsewhere")
    assert store.data["filmarr"]["api_key"] == apps["filmarr"].api_key


def test_missing_setup_code_is_reported(
    config_root: Path, apps: Dict[str, FakeApp], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wire, "wait_for_setup_code", lambda *_a, **_k: "")
    report = _run(_options(config_root, apps), Store(), apps)
    assert any("setup code" in text for text in _levels(report, "fail"))
    assert apps["audioarr"].admin is None


def test_app_that_is_down_is_skipped(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    options = _options(config_root, apps, filmarr_url="http://127.0.0.1:9")
    report = _run(options, Store(), apps)
    assert any("Filmarr antwortet" in text for text in _levels(report, "warn"))
    assert apps["audioarr"].admin is not None
    assert "filmarr" not in apps["audioarr"].settings  # no link to a missing app


def test_service_without_a_key_is_skipped_with_the_reason(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    (config_root / "sonarr" / "config.xml").write_text("<Config/>", encoding="utf-8")
    report = _run(_options(config_root, apps), Store(), apps)
    assert any("Sonarr" in t and "ApiKey" in t for t in _levels(report, "skip"))
    assert {c["kind"] for c in apps["filmarr"].connections} == {"radarr", "prowlarr"}


def test_uninstalled_services_are_left_alone(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    options = _options(config_root, apps, installed=["audioarr", "filmarr", "radarr"])
    _run(options, Store(), apps)
    assert {c["kind"] for c in apps["filmarr"].connections} == {"radarr"}
    assert "prowlarr" not in apps["audioarr"].settings


def test_tunnelled_services_are_reached_through_gluetun(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    options = _options(config_root, apps, tunnelled=["prowlarr"])
    _run(options, Store(), apps)
    assert apps["audioarr"].settings["prowlarr"]["url"] == "http://gluetun:9696"
    kinds = {c["kind"]: c for c in apps["filmarr"].connections}
    assert kinds["prowlarr"]["base_url"] == "http://gluetun:9696"
    assert kinds["radarr"]["base_url"] == "http://radarr:7878"


def test_qbittorrent_needs_a_login(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    options = _options(
        config_root, apps, installed=["audioarr", "filmarr", "radarr", "qbittorrent"],
        tunnelled=["qbittorrent"],
    )  # fmt: skip
    store = Store()
    report = _run(options, store, apps)
    skipped = _levels(report, "skip")
    assert sum("qBittorrent: Benutzer und Passwort fehlen" in text for text in skipped) == 2
    assert "qbittorrent" not in apps["audioarr"].settings

    options.qbittorrent_user, options.qbittorrent_password = "arr", "pw-qbit"
    report = _run(options, store, apps)
    row = next(c for c in apps["filmarr"].connections if c["kind"] == "qbittorrent")
    assert row["base_url"] == "http://gluetun:8081"
    assert (row["username"], row["password"]) == ("arr", "pw-qbit")
    assert apps["audioarr"].settings["qbittorrent"]["url"] == "http://gluetun:8081"
    assert "pw-qbit" not in "\n".join(line.text for line in report.lines)


def test_failed_connection_test_is_a_warning_not_a_failure(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    apps["filmarr"].test_ok = False
    apps["audioarr"].test_ok = False
    report = _run(_options(config_root, apps), Store(), apps)
    assert not report.failed
    assert any("Test sagt" in text for text in _levels(report, "warn"))
    assert apps["filmarr"].connections  # entered anyway


def test_audiobookshelf_token_picks_the_library(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    apps["audioarr"].libraries = [
        {"id": "lib-podcasts", "name": "Podcasts", "media_type": "podcast", "folders": ["/data/p"]},
        {"id": "lib-books", "name": "Hörbücher", "media_type": "book", "folders": ["/data/books"]},
        {"id": "lib-other", "name": "Other", "media_type": "book", "folders": ["/data/other"]},
    ]
    options = _options(
        config_root, apps, installed=["audioarr", "audiobookshelf"], abs_token="abs-token-x"
    )
    report = _run(options, Store(), apps)
    assert apps["audioarr"].settings["audiobookshelf"]["url"] == "http://audiobookshelf:80"
    assert apps["audioarr"].settings["audiobookshelf"]["library_id"] == "lib-books"
    assert "abs-token-x" not in "\n".join(line.text for line in report.lines)


def test_audiobookshelf_without_a_clear_library_asks_the_person(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    apps["audioarr"].libraries = [
        {"id": "a", "name": "A", "media_type": "book", "folders": ["/x"]},
        {"id": "b", "name": "B", "media_type": "book", "folders": ["/y"]},
    ]
    options = _options(
        config_root, apps, installed=["audioarr", "audiobookshelf"], abs_token="abs-token-x"
    )
    report = _run(options, Store(), apps)
    assert "library_id" not in apps["audioarr"].settings["audiobookshelf"]
    assert any("keine eindeutige Bibliothek" in t for t in _levels(report, "warn"))


def test_audiobookshelf_without_a_token_is_explained(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    options = _options(config_root, apps, installed=["audioarr", "audiobookshelf"])
    report = _run(options, Store(), apps)
    assert any("API-Schlüssel fehlt" in t for t in _levels(report, "skip"))


def test_an_audioarr_without_ebooks_is_left_alone(config_root: Path) -> None:
    """Before 0.16 it has no such settings: nothing to say, and no failure."""
    options, report = wire.Options(config_root, ["audioarr"], logins=True), wire.Report()
    with RouteServer({}) as old:
        wire._ebook_folder(Http(old.url), options, report)
    assert report.lines == []


# --- addresses ---------------------------------------------------------------------------------


def test_service_url_modes() -> None:
    found = Found("radarr", api_key="k", port=7878, url_base="/radarr")
    container = wire.Options(Path("."), [], address_mode="container")
    assert wire.service_url("radarr", found, container) == "http://radarr:7878/radarr"
    tunnelled = wire.Options(Path("."), [], tunnelled=["prowlarr"])
    assert wire.service_url("prowlarr", Found("prowlarr", port=9696), tunnelled) == (
        "http://gluetun:9696"
    )
    host = wire.Options(Path("."), [], address_mode="host", host_ip="10.0.0.5")
    assert wire.service_url("radarr", found, host) == "http://10.0.0.5:7878/radarr"
    # Audiobookshelf listens on 80 but is published on 13378.
    assert wire.service_url("audiobookshelf", Found("audiobookshelf", port=80), host) == (
        "http://10.0.0.5:13378"
    )


def test_audiobookshelf_in_the_tunnel_is_reached_through_gluetun(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    apps["audioarr"].libraries = [
        {"id": "lib-books", "name": "Hörbücher", "media_type": "book", "folders": ["/data/books"]},
    ]
    options = _options(
        config_root, apps, installed=["audioarr", "audiobookshelf"],
        tunnelled=["audiobookshelf"], abs_token="abs-token",
    )  # fmt: skip
    _run(options, Store(), apps)
    assert apps["audioarr"].settings["audiobookshelf"]["url"] == "http://gluetun:80"


def test_explicit_address_wins() -> None:
    options = wire.Options(Path("."), [], urls={"radarr": "https://radarr.example.org/"})
    found = Found("radarr", api_key="k", port=7878)
    assert wire.service_url("radarr", found, options) == "https://radarr.example.org"


def test_adopt_mode_uses_host_addresses(config_root: Path, apps: Dict[str, FakeApp]) -> None:
    options = _options(config_root, apps, address_mode="host", host_ip="192.168.1.20")
    _run(options, Store(), apps)
    kinds = {c["kind"]: c for c in apps["filmarr"].connections}
    assert kinds["radarr"]["base_url"] == "http://192.168.1.20:7878"
    assert apps["audioarr"].settings["prowlarr"]["url"] == "http://192.168.1.20:9696"
    # The two apps still reach each other by container name only when arr runs them;
    # the links use the *inner* addresses given in the options.
    assert apps["filmarr"].settings["audioarr"]["url"] == options.audioarr_inner


def test_link_apps_needs_both() -> None:
    report = wire.Report()
    wire.link_apps(None, None, {}, wire.Options(Path("."), []), report)
    assert report.lines == []


def _unused(_value: Optional[object] = None) -> None:  # keep the import list honest
    return None


# --- Tdarr ---------------------------------------------------------------------------------------


def _with_tdarr(config_root: Path, apps: Dict[str, FakeApp], **kw: Any) -> wire.Options:
    installed = ["filmarr", "radarr", "tdarr"]
    return _options(config_root, apps, installed=installed, tdarr_api_key="tapi_secret", **kw)


def test_filmarr_learns_about_tdarr_with_the_key_of_the_installation(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    store = Store()
    options = _with_tdarr(config_root, apps)
    report = wire.run(options, store.secret_store(), _logs(apps), ["filmarr"])
    rows = {c["kind"]: c for c in apps["filmarr"].connections}
    assert rows["tdarr"]["base_url"] == "http://tdarr:8266"
    assert rows["tdarr"]["api_key"] == "tapi_secret"
    assert "tapi_secret" not in "\n".join(line.text for line in report.lines)


def test_tdarr_in_the_tunnel_is_entered_at_gluetun(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    options = _with_tdarr(config_root, apps, tunnelled=["tdarr"])
    wire.run(options, Store().secret_store(), _logs(apps), ["filmarr"])
    rows = {c["kind"]: c for c in apps["filmarr"].connections}
    assert rows["tdarr"]["base_url"] == "http://gluetun:8266"


def test_a_filmarr_that_does_not_know_tdarr_yet_is_no_failure(
    config_root: Path, apps: Dict[str, FakeApp]
) -> None:
    apps["filmarr"].unknown_kinds = {"tdarr"}
    options = _with_tdarr(config_root, apps)
    report = wire.run(options, Store().secret_store(), _logs(apps), ["filmarr"])
    assert not report.failed, [line.text for line in report.lines]
    assert any("arr update filmarr" in line.text for line in report.lines)
    assert [c["kind"] for c in apps["filmarr"].connections] == ["radarr"]
