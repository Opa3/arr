from __future__ import annotations

import json
from pathlib import Path

import pytest

from arrcli.catalog import DEFAULT_TUNNEL
from arrcli.config import DEFAULT_HOME, Home, State, is_secret


@pytest.mark.parametrize(
    "name",
    ["WIREGUARD_PRIVATE_KEY", "OPENVPN_PASSWORD", "OPENVPN_USER", "SEARXNG_SECRET",
     "MOUSEHOLE_AUTH_PASSWORD", "MY_API_TOKEN", "arr_something_key"],
)  # fmt: skip
def test_secrets_are_recognised(name: str) -> None:
    assert is_secret(name)


@pytest.mark.parametrize(
    "name",
    ["PUID", "TZ", "MEDIA_ROOT", "VPN_SERVICE_PROVIDER", "WIREGUARD_ADDRESSES",
     "MOUSEHOLE_ALLOWED_HOSTS", "AUDIOARR_VERSION"],
)  # fmt: skip
def test_plain_settings_are_not_secrets(name: str) -> None:
    assert not is_secret(name)


def test_the_home_folder_defaults_to_opt_arr() -> None:
    assert str(Home.locate("").path) == DEFAULT_HOME


def test_the_home_folder_order_is_flag_then_environment_then_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Home.pointer_file().write_text(f"{tmp_path / 'from-pointer'}\n", encoding="utf-8")
    assert Home.locate("").path == tmp_path / "from-pointer"
    monkeypatch.setenv("ARR_HOME", str(tmp_path / "from-env"))
    assert Home.locate("").path == tmp_path / "from-env"
    assert Home.locate(str(tmp_path / "from-flag")).path == tmp_path / "from-flag"


def test_a_home_other_than_the_default_is_remembered(tmp_path: Path) -> None:
    assert Home(tmp_path / "mine").remember() == ""
    assert Home.locate("").path == tmp_path / "mine"


def test_the_default_home_leaves_no_pointer() -> None:
    assert Home(Path(DEFAULT_HOME)).remember() == ""
    assert not Home.pointer_file().exists()


def test_a_pointer_that_cannot_be_written_is_a_warning_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("ARR_HOME_FILE", str(blocker / "home"))
    warning = Home(tmp_path / "mine").remember()
    assert "--home" in warning and str(tmp_path / "mine") in warning


def test_custom_services_are_the_keys_below_services(tmp_path: Path) -> None:
    home = Home(tmp_path)
    assert home.custom_services() == []  # no file
    home.custom_file.write_text(
        "# my own\n"
        "name: arr\n"
        "services:\n"
        "  # a comment\n"
        "  whoami:\n"
        "    image: traefik/whoami\n"
        "    labels:\n"
        "      a: b\n"
        '  "dozzle": # trailing comment\n'
        "    image: amir20/dozzle\n"
        "  gluetun:\n"
        "    ports:\n"
        '      - "8123:8123"\n'
        "networks:\n"
        "  arr_network:\n"
        "    external: true\n",
        encoding="utf-8",
    )
    assert home.custom_services() == ["whoami", "dozzle", "gluetun"]


def test_an_empty_services_map_has_no_custom_services(tmp_path: Path) -> None:
    home = Home(tmp_path)
    home.custom_file.write_text("services: {}\nnetworks:\n  x:\n    y: z\n", encoding="utf-8")
    assert home.custom_services() == []


def test_an_old_installation_keeps_its_apps(tmp_path: Path) -> None:
    # Before version 2 the packages audiobooks, movies and series brought AudioARR and Filmarr
    # along. Reading such an arr.json must not make them disappear on the next `arr config apply`.
    home = Home(tmp_path)
    home.state_file.write_text(
        json.dumps({"version": 1, "packages": ["audiobooks", "series", "vpn"]}), encoding="utf-8"
    )
    state = home.load_state()
    assert state.version == 2
    assert state.packages == ["audiobooks", "series", "vpn", "audioarr", "filmarr"]
    assert "audioarr" in state.services() and "filmarr" in state.services()
    assert not state.selection().problems()


def test_a_new_installation_is_not_changed_when_read(tmp_path: Path) -> None:
    home = Home(tmp_path)
    home.save_state(State(packages=["audiobooks", "movies"]))
    state = home.load_state()
    assert state.packages == ["audiobooks", "movies"]
    assert "audioarr" not in state.services() and "filmarr" not in state.services()


# --- what runs in the VPN tunnel -------------------------------------------------------------


def _vpn_state(**kw: object) -> State:
    return State(packages=["audiobooks", "movies", "vpn"], **kw)  # type: ignore[arg-type]


def test_by_default_the_downloaders_are_in_the_tunnel() -> None:
    state = _vpn_state()
    assert state.vpn_all is False
    assert state.tunnelled() == ["qbittorrent", "prowlarr"]  # Mousehole is not installed


def test_everything_means_every_installed_service_that_can() -> None:
    state = _vpn_state(vpn_all=True)
    assert "gluetun" not in state.tunnelled()
    assert set(state.tunnelled()) == set(state.services()) - {"gluetun"}
    assert (
        State(packages=["audiobooks", "vpn", "proxy"], vpn_all=True).tunnelled().count("caddy") == 0
    )


def test_nothing_is_in_the_tunnel_without_the_vpn() -> None:
    assert State(packages=["audiobooks"], vpn_all=True).tunnelled() == []


def test_adding_and_removing_one_service() -> None:
    state = _vpn_state()
    state.tunnel_add(["radarr", "qbittorrent", "radarr"])
    assert state.vpn_services == [
        "qbittorrent", "prowlarr", "mousehole", "flaresolverr", "radarr"
    ]  # fmt: skip
    state.tunnel_remove(["prowlarr"])
    assert state.tunnelled() == ["qbittorrent", "radarr"]


def test_removing_one_from_everything_keeps_the_rest_in() -> None:
    state = _vpn_state(vpn_all=True)
    state.tunnel_remove(["jellyfin"])
    assert state.vpn_all is False
    assert "jellyfin" not in state.tunnelled()
    assert {"radarr", "qbittorrent", "bazarr"} <= set(state.tunnelled())
    state.tunnel_add(["jellyfin"])
    assert "jellyfin" in state.tunnelled()


def test_adding_or_removing_nothing_changes_nothing() -> None:
    state = _vpn_state(vpn_all=True)
    state.tunnel_remove([])
    state.tunnel_add([])
    assert state.vpn_all is True


def test_adding_to_everything_changes_nothing() -> None:
    state = _vpn_state(vpn_all=True)
    state.tunnel_add(["radarr"])
    assert state.vpn_all is True and state.vpn_services == list(DEFAULT_TUNNEL)


def test_set_tunnel_replaces_the_choice() -> None:
    state = _vpn_state(vpn_all=True)
    state.set_tunnel(["radarr", "radarr", "bazarr"])
    assert state.vpn_all is False and state.tunnelled() == ["radarr", "bazarr"]
    state.set_tunnel([], everything=True)
    assert state.vpn_all is True


def test_the_choice_survives_the_file_and_an_old_file_means_not_everything(
    tmp_path: Path,
) -> None:
    home = Home(tmp_path)
    home.save_state(_vpn_state(vpn_all=True))
    assert home.load_state().vpn_all is True
    old = json.loads(home.state_file.read_text(encoding="utf-8"))
    del old["vpn_all"]  # an arr.json from before the choice existed
    home.state_file.write_text(json.dumps(old), encoding="utf-8")
    assert home.load_state().vpn_all is False
