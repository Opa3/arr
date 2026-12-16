from __future__ import annotations

import json
import stat
import tarfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest

from arrcli import envfile
from arrcli.cli import main
from arrcli.docker import Docker

from fakes import FakeApp

COMMON = ["--puid", "1000", "--pgid", "1000", "--tz", "Europe/Berlin"]


class Calls:
    """What the fake Docker was asked to do."""

    def __init__(self) -> None:
        self.compose: List[Tuple[str, ...]] = []
        self.logs_text = ""
        self.running: Optional[List[str]] = None  # None: everything the installation has


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    seen = Calls()

    def compose(self: Docker, *args: str, capture: bool = False, check: bool = True) -> str:
        seen.compose.append(args)
        return ""

    monkeypatch.setattr(Docker, "problems", staticmethod(lambda: []))
    monkeypatch.setattr(Docker, "compose", compose)
    monkeypatch.setattr(Docker, "validate", lambda self: None)
    monkeypatch.setattr(Docker, "logs", lambda self, container, tail=400: seen.logs_text)
    monkeypatch.setattr(
        Docker,
        "running",
        lambda self: (
            seen.running if seen.running is not None else self.home.load_state().services()
        ),
    )
    monkeypatch.setattr(Docker, "login_needed", lambda self, image: False)
    monkeypatch.setattr("arrcli.connect.apps.time.sleep", lambda _s: None)
    monkeypatch.setattr("arrcli.commands.time.sleep", lambda _s: None)
    monkeypatch.setattr("arrcli.install.time.sleep", lambda _s: None)
    monkeypatch.delenv("ARR_HOME", raising=False)
    return seen


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path / "arr"


def run(home: Path, *args: str) -> int:
    return main(["--home", str(home), *args])


def install(home: Path, tmp_path: Path, packages: str = "audiobooks,movies", *more: str) -> int:
    return run(
        home, "-y", "install", "--packages", packages, "--no-start",
        "--media-dir", str(tmp_path / "media"), *COMMON, *more,
    )  # fmt: skip


def state(home: Path) -> Dict[str, Any]:
    return json.loads((home / "arr.json").read_text(encoding="utf-8"))


# --- the plain commands ------------------------------------------------------------------------


def test_help_is_german_and_lists_the_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    for word in ("install", "start", "stop", "update", "pull", "connect", "backup", "Beispiele"):
        assert word in out


def test_no_command_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "Befehl" in capsys.readouterr().out


def test_packages_and_services_list(capsys: pytest.CaptureFixture[str], home: Path) -> None:
    assert run(home, "packages") == 0
    out = capsys.readouterr().out
    assert "audiobooks" in out and "movies" in out and "vpn" in out
    assert run(home, "services") == 0
    out = capsys.readouterr().out
    assert "radarr" in out and ":7878" in out and "audiobookshelf" in out


def test_version(capsys: pytest.CaptureFixture[str], home: Path) -> None:
    assert run(home, "version") == 0
    assert capsys.readouterr().out.startswith("arr ")


def test_commands_need_an_installation(
    capsys: pytest.CaptureFixture[str], home: Path, calls: Calls
) -> None:
    for command in ("start", "stop", "status", "pull", "update", "urls", "config"):
        assert run(home, command) == 1
    assert "nicht eingerichtet" in capsys.readouterr().err
    assert calls.compose == []


# --- install -----------------------------------------------------------------------------------


def test_install_writes_everything_without_starting(
    home: Path, tmp_path: Path, calls: Calls
) -> None:
    assert install(home, tmp_path) == 0

    assert state(home)["packages"] == ["audiobooks", "movies"]
    env = envfile.read(home / ".env")
    assert env["MEDIA_ROOT"] == str(tmp_path / "media")
    assert env["CONFIG_ROOT"] == str(home / "config")
    assert env["TZ"] == "Europe/Berlin" and env["PUID"] == "1000"
    assert (home / "compose.yaml").read_text().count("container_name") == 8
    assert (home / "compose.custom.yaml").exists()
    for sub in ("books", "movies", "tv", "downloads/torrents"):
        assert (tmp_path / "media" / sub).is_dir()
    for sub in ("radarr", "audioarr", "audiobookshelf/config", "audiobookshelf/metadata"):
        assert (home / "config" / sub).is_dir(), sub
    assert calls.compose == []  # nothing started, nothing pulled


def test_secret_files_are_private(home: Path, tmp_path: Path, calls: Calls) -> None:
    install(home, tmp_path)
    assert stat.S_IMODE((home / ".env").stat().st_mode) == 0o600


def test_install_twice_is_refused(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path) == 0
    before = (home / ".env").read_text()
    assert install(home, tmp_path) == 1
    assert "schon eingerichtet" in capsys.readouterr().err
    assert (home / ".env").read_text() == before


def test_install_rejects_nonsense(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert install(home, tmp_path, "audiobooks,nonsense") == 1
    assert "nonsense" in capsys.readouterr().err
    assert not (home / "arr.json").exists()
    assert install(home, tmp_path, "requests") == 1  # needs movies or series
    assert "braucht" in capsys.readouterr().err
    assert install(home, tmp_path, "movies", "--without", "plex") == 1
    assert not (home / "arr.json").exists()


def test_install_without_a_choice_asks_for_one(
    home: Path, tmp_path: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(home, "-y", "install", "--no-start", "--media-dir", str(tmp_path / "m")) == 1
    assert "Kein Paket" in capsys.readouterr().err


def test_install_without_docker_says_what_is_missing(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr(Docker, "problems", staticmethod(lambda: ["Docker ist nicht installiert."]))
    assert install(home, tmp_path) == 1
    err = capsys.readouterr().err
    assert "Docker ist nicht installiert" in err and "nicht bereit" in err
    assert not home.exists()


def test_without_removes_a_service(home: Path, tmp_path: Path, calls: Calls) -> None:
    assert install(home, tmp_path, "movies", "--without", "bazarr") == 0
    assert "bazarr" not in (home / "compose.yaml").read_text()
    assert state(home)["services_off"] == ["bazarr"]


def test_vpn_install_needs_a_key_and_keeps_it_out_of_compose(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.delenv("ARR_WIREGUARD_KEY", raising=False)
    assert install(home, tmp_path, "audiobooks", "--vpn", "--vpn-provider", "protonvpn") == 1
    assert "ARR_WIREGUARD_KEY" in capsys.readouterr().err

    home_2 = home.parent / "arr2"
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "wg-key-with $dollar and space")
    assert install(home_2, tmp_path, "audiobooks", "--vpn", "--vpn-provider", "protonvpn") == 0
    env = envfile.read(home_2 / ".env")
    assert env["WIREGUARD_PRIVATE_KEY"] == "wg-key-with $dollar and space"
    assert env["VPN_SERVICE_PROVIDER"] == "protonvpn"
    assert "wg-key-with" not in (home_2 / "compose.yaml").read_text()
    assert stat.S_IMODE((home_2 / ".env").stat().st_mode) == 0o600
    assert "gluetun" in state(home_2)["packages"] or "vpn" in state(home_2)["packages"]


def test_searxng_secret_is_generated(home: Path, tmp_path: Path, calls: Calls) -> None:
    assert install(home, tmp_path, "audiobooks,websearch") == 0
    assert len(envfile.read(home / ".env")["SEARXNG_SECRET"]) == 64


def test_install_with_start_pulls_and_starts(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [])
    calls.running = [
        "audiobookshelf",
        "prowlarr",
        "qbittorrent",
        "audioarr",  # everything running at once
    ]
    code = run(
        home, "-y", "install", "--packages", "audiobooks", "--no-connect",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    assert code == 0
    assert calls.compose[0][0] == "pull" and calls.compose[1][:2] == ("up", "-d")


def test_install_refuses_busy_ports(
    home: Path, tmp_path: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.commands._ports_in_use", lambda ports: [8081])
    code = run(
        home, "-y", "install", "--packages", "audiobooks",
        "--media-dir", str(tmp_path / "media"), *COMMON,
    )  # fmt: skip
    assert code == 1
    assert "8081" in capsys.readouterr().err
    assert calls.compose == []


# --- start, stop, ... --------------------------------------------------------------------------


@pytest.fixture
def installed(home: Path, tmp_path: Path, calls: Calls) -> Path:
    assert install(home, tmp_path) == 0
    calls.compose.clear()
    return home


def test_start_stop_pull_logs_pass_through(installed: Path, calls: Calls) -> None:
    calls.running = [
        "audiobookshelf",
        "audioarr",
        "radarr",
        "jellyfin",
        "bazarr",
        "filmarr",
        "prowlarr",
        "qbittorrent",
    ]
    assert run(installed, "start") == 0
    assert run(installed, "stop", "radarr") == 0
    assert run(installed, "pull", "radarr", "sonarr") == 1  # sonarr is not installed
    assert run(installed, "logs", "--tail", "5", "radarr") == 0
    assert run(installed, "status") == 0
    assert calls.compose == [
        ("up", "-d"),
        ("stop", "radarr"),
        ("logs", "--tail", "5", "radarr"),
        ("ps", "--all"),
    ]


def test_start_reports_containers_that_do_not_come_up(
    installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.setattr("arrcli.install.time.monotonic", iter(range(0, 10_000, 100)).__next__)
    calls.running = ["radarr"]
    assert run(installed, "start") == 1
    assert "Noch nicht gestartet" in capsys.readouterr().out


def test_destroy_asks_first(installed: Path, calls: Calls) -> None:
    assert run(installed, "destroy") == 1  # no terminal, no -y: the default is "no"
    assert calls.compose == []
    assert run(installed, "-y", "destroy") == 0
    assert calls.compose == [("down",)]


def test_urls(installed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(installed, "urls", "--host", "10.0.0.5") == 0
    out = capsys.readouterr().out
    assert "http://10.0.0.5:7878" in out and "http://10.0.0.5:13378" in out


# --- update ------------------------------------------------------------------------------------


def test_update_sets_versions_and_restarts(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "update", "--audioarr", "0.14.0", "--filmarr", "0.5.1") == 0
    env = envfile.read(installed / ".env")
    assert (env["AUDIOARR_VERSION"], env["FILMARR_VERSION"]) == ("0.14.0", "0.5.1")
    assert calls.compose[:2] == [("pull",), ("up", "-d")]


def test_update_rejects_odd_versions(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "-y", "update", "--audioarr", "latest; rm -rf /") == 1
    assert "keine Version" in capsys.readouterr().err
    assert "latest" not in (installed / ".env").read_text()


def test_update_needs_a_yes(installed: Path, calls: Calls) -> None:
    assert run(installed, "update") == 1
    assert calls.compose == []


# --- add, remove, config -----------------------------------------------------------------------


def test_add_a_package(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "add", "series") == 0
    assert "sonarr" in (installed / "compose.yaml").read_text()
    assert (installed / "config" / "sonarr").is_dir()
    assert state(installed)["packages"] == ["audiobooks", "movies", "series"]
    assert calls.compose[0] == ("pull", "sonarr")
    assert ("up", "-d") in calls.compose


def test_add_something_that_is_there_does_nothing(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "add", "movies") == 0
    assert calls.compose == []


def test_add_a_single_service(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "add", "sabnzbd") == 0
    assert state(installed)["services_on"] == ["sabnzbd"]
    assert "sabnzbd" in (installed / "compose.yaml").read_text()


def test_add_vpn_asks_for_the_key(
    installed: Path, calls: Calls, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    monkeypatch.delenv("ARR_WIREGUARD_KEY", raising=False)
    assert run(installed, "-y", "add", "vpn") == 1
    assert "ARR_WIREGUARD_KEY" in capsys.readouterr().err
    assert "vpn" not in state(installed)["packages"]  # nothing half-written


def test_add_refuses_a_package_that_cannot_work(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "-y", "remove", "movies") == 0
    calls.compose.clear()
    assert run(installed, "-y", "add", "requests") == 1  # needs movies or series
    assert "braucht" in capsys.readouterr().err
    assert "requests" not in state(installed)["packages"]
    assert calls.compose == []


def test_remove_a_service_and_a_package(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "remove", "bazarr") == 0
    assert "bazarr" not in (installed / "compose.yaml").read_text()
    assert state(installed)["services_off"] == ["bazarr"]
    assert calls.compose[-1] == ("up", "-d", "--remove-orphans")
    assert (installed / "config" / "bazarr").is_dir()  # settings stay

    assert run(installed, "-y", "remove", "movies") == 0
    text = (installed / "compose.yaml").read_text()
    assert "radarr" not in text and "filmarr" not in text
    assert "audioarr" in text and "qbittorrent" in text  # still needed by audiobooks


def test_remove_asks_first(installed: Path, calls: Calls) -> None:
    assert run(installed, "remove", "movies") == 1
    assert calls.compose == []
    assert "radarr" in (installed / "compose.yaml").read_text()


def test_remove_shared_services_does_nothing(installed: Path, calls: Calls) -> None:
    assert run(installed, "-y", "remove", "audiobooks") == 0
    text = (installed / "compose.yaml").read_text()
    assert "audioarr" not in text and "prowlarr" in text  # movies still wants prowlarr


def test_custom_compose_is_never_touched(installed: Path, calls: Calls) -> None:
    custom = installed / "compose.custom.yaml"
    custom.write_text("# mine\nservices: {}\n", encoding="utf-8")
    run(installed, "-y", "add", "series")
    run(installed, "-y", "remove", "series")
    run(installed, "config", "regenerate")
    assert custom.read_text(encoding="utf-8") == "# mine\nservices: {}\n"


def test_regenerate_keeps_hand_edits_to_env(installed: Path, calls: Calls) -> None:
    text = (installed / ".env").read_text() + "MY_OWN_SETTING=keep\n"
    (installed / ".env").write_text(text, encoding="utf-8")
    (installed / "compose.yaml").write_text("garbage", encoding="utf-8")
    assert run(installed, "config", "regenerate") == 0
    assert "garbage" not in (installed / "compose.yaml").read_text()
    assert envfile.read(installed / ".env")["MY_OWN_SETTING"] == "keep"


def test_config_show(installed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(installed, "config") == 0
    out = capsys.readouterr().out
    assert "audiobooks, movies" in out and "Europe/Berlin" in out


# --- backup ------------------------------------------------------------------------------------


def test_backup_is_private_and_skips_caches(installed: Path, tmp_path: Path, calls: Calls) -> None:
    cache = installed / "config" / "jellyfin" / "cache"
    cache.mkdir(parents=True)
    (cache / "big.bin").write_text("x")
    target = tmp_path / "backups"
    target.mkdir()
    assert run(installed, "backup", str(target)) == 0
    archive = next(target.glob("arr-backup-*.tar.gz"))
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert "arr/.env" in names and "arr/arr.json" in names
    assert not any("jellyfin/cache" in n for n in names)
    # Stopped before, started after.
    assert calls.compose[0] == ("stop",) and calls.compose[-1][:2] == ("up", "-d")


def test_backup_into_a_missing_folder(
    installed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "backup", str(tmp_path / "nope")) == 1
    assert "kein Ordner" in capsys.readouterr().err


# --- credentials and connect -------------------------------------------------------------------


def test_credentials_show_passwords_but_keys_only_on_request(
    installed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(installed, "credentials") == 0
    assert "keine Zugänge" in capsys.readouterr().out
    (installed / ".arr-secrets.json").write_text(
        json.dumps({"filmarr": {"admin_user": "admin", "admin_password": "pw-1", "api_key": "k-1"}})
    )
    run(installed, "credentials")
    out = capsys.readouterr().out
    assert "pw-1" in out and "k-1" not in out
    run(installed, "credentials", "--show-keys")
    assert "k-1" in capsys.readouterr().out


def test_connect_needs_a_place_to_look(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(home, "connect") == 1
    assert "--config-root" in capsys.readouterr().err
    assert run(home, "connect", "--config-root", str(home / "nope")) == 1


@pytest.fixture
def yams(tmp_path: Path) -> Path:
    root = tmp_path / "yams" / "config"
    for name, port in (("radarr", 7878), ("prowlarr", 9696)):
        (root / name).mkdir(parents=True)
        (root / name / "config.xml").write_text(
            f"<Config><ApiKey>{name}-key</ApiKey><Port>{port}</Port></Config>", encoding="utf-8"
        )
    (root / "sabnzbd").mkdir()
    (root / "sabnzbd" / "sabnzbd.ini").write_text("[misc]\napi_key = sab-key\nport = 8080\n")
    return root


def test_connect_adopts_an_existing_setup(
    home: Path, yams: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            home, "connect", "--config-root", str(yams), "--host-ip", "10.10.70.100",
            "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
        )  # fmt: skip
        assert code == 0, capsys.readouterr()
        kinds = {c["kind"]: c["base_url"] for c in filmarr.connections}
        assert kinds == {
            "radarr": "http://10.10.70.100:7878",
            "prowlarr": "http://10.10.70.100:9696",
            "sabnzbd": "http://10.10.70.100:8080",
        }
        assert audioarr.settings["prowlarr"]["url"] == "http://10.10.70.100:9696"
        out = capsys.readouterr()
        for secret in ("radarr-key", "prowlarr-key", "sab-key", audioarr.api_key, filmarr.api_key):
            assert secret not in out.out + out.err
    # What arr made up is saved, private, and shown by `arr credentials`.
    secrets = json.loads((home / ".arr-secrets.json").read_text())
    assert secrets["audioarr"]["admin_user"] == "admin"
    assert stat.S_IMODE((home / ".arr-secrets.json").stat().st_mode) == 0o600


def test_connect_only_one_app(home: Path, yams: Path, calls: Calls) -> None:
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            home, "connect", "--config-root", str(yams), "--only", "filmarr",
            "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
        )  # fmt: skip
        assert code == 0
        assert audioarr.admin is None and filmarr.admin is not None


def test_connect_url_and_dir_options_are_checked(
    home: Path, yams: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(home, "connect", "--config-root", str(yams), "--url", "radarr") == 1
    assert "dienst=wert" in capsys.readouterr().err
    assert run(home, "connect", "--config-root", str(yams), "--url", "plex=http://x") == 1


def test_connect_dry_run_writes_nothing(home: Path, yams: Path, calls: Calls) -> None:
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            home, "connect", "--config-root", str(yams), "--dry-run",
            "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
        )  # fmt: skip
        assert code == 0
        assert audioarr.admin is None and filmarr.admin is None
    assert not (home / ".arr-secrets.json").exists()


def test_connect_managed_install_uses_container_names(
    installed: Path, calls: Calls, capsys: pytest.CaptureFixture[str]
) -> None:
    # arr's own install: keys come from <home>/config/<service>/config.xml.
    for name, port in (("radarr", 7878), ("prowlarr", 9696)):
        folder = installed / "config" / name
        (folder / "config.xml").write_text(
            f"<Config><ApiKey>{name}-key</ApiKey><Port>{port}</Port></Config>", encoding="utf-8"
        )
    calls.logs_text = "setup code: SETUP-1234\n"
    with FakeApp("audioarr") as audioarr, FakeApp("filmarr") as filmarr:
        code = run(
            installed, "connect", "--audioarr-url", audioarr.url, "--filmarr-url", filmarr.url,
            "--qbittorrent-user", "arr", "--qbittorrent-password", "pw",
        )  # fmt: skip
        assert code == 0, capsys.readouterr()
        kinds = {c["kind"]: c["base_url"] for c in filmarr.connections}
        assert kinds["radarr"] == "http://radarr:7878"
        assert kinds["qbittorrent"] == "http://qbittorrent:8081"
        assert audioarr.settings["qbittorrent"]["url"] == "http://qbittorrent:8081"


def _names(items: Iterator[Any]) -> List[str]:  # keeps typing imports used
    return [str(i) for i in items]
