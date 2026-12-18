from __future__ import annotations

import itertools
import os
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from arrcli import compose, envfile
from arrcli.catalog import PACKAGES, SERVICES
from arrcli.config import ENV_SECTIONS, State

from conftest import needs_compose

VPN_ENV = {
    "VPN_SERVICE_PROVIDER": "protonvpn",
    "WIREGUARD_PRIVATE_KEY": "not-a-real-key",
    "OPENVPN_USER": "vpn-user-test",
    "OPENVPN_PASSWORD": "vpn-password-test",
    "SEARXNG_SECRET": "0" * 64,
    "MOUSEHOLE_AUTH_PASSWORD": "mousehole-password-test",
}
BASE_ENV = {
    "PUID": "1000",
    "PGID": "1000",
    "TZ": "Europe/Berlin",
    "MEDIA_ROOT": "/srv/media",
    "CONFIG_ROOT": "/opt/arr/config",
    "ARR_SUBNET": "172.29.60.0/24",
    "AUDIOARR_VERSION": "0.14.0",
    "FILMARR_VERSION": "0.5.0",
    "MOUSEHOLE_ALLOWED_HOSTS": "localhost,192.168.1.10",
}


def _state(packages: List[str], **kw: object) -> State:
    return State(packages=packages, **kw)  # type: ignore[arg-type]


def test_same_choice_gives_the_same_text() -> None:
    state = _state(["audiobooks", "movies", "vpn"])
    assert compose.render(state) == compose.render(_state(["audiobooks", "movies", "vpn"]))


def test_no_secret_value_is_written_into_the_file() -> None:
    text = compose.render(_state(["audiobooks", "vpn", "websearch"]))
    for value in VPN_ENV.values():
        assert value not in text
    assert "${WIREGUARD_PRIVATE_KEY:?" in text
    assert "${SEARXNG_SECRET:?" in text


def test_every_service_has_a_block() -> None:
    state = _state(list(PACKAGES))
    text = compose.render(state)
    for name in state.services():
        assert f"\n  {name}:\n" in text


def test_container_names_match_service_names() -> None:
    text = compose.render(_state(["movies", "series"]))
    for name in _state(["movies", "series"]).services():
        assert f'container_name: "{name}"' in text


def test_without_vpn_services_publish_their_own_ports() -> None:
    text = compose.render(_state(["audiobooks"]))
    assert "network_mode" not in text
    assert '"8081:8081"' in text and '"9696:9696"' in text
    assert "gluetun" not in text


def test_with_vpn_qbittorrent_and_prowlarr_share_the_tunnel() -> None:
    state = _state(["audiobooks", "movies", "vpn"])
    text = compose.render(state)
    assert text.count('network_mode: "service:gluetun"') == 2
    assert sorted(state.tunnelled()) == ["prowlarr", "qbittorrent"]
    gluetun = text.split("\n  gluetun:\n", 1)[1].split("\n\n", 1)[0]
    for port in ('"8081:8081"', '"9696:9696"', '"6881:6881"', '"6881:6881/udp"'):
        assert port in gluetun
    # Tunnelled services publish nothing themselves (their ports live on gluetun).
    qbit = text.split("\n  qbittorrent:\n", 1)[1].split("\n\n", 1)[0]
    assert "ports:" not in qbit and "networks:" not in qbit
    assert "service_healthy" in qbit


def test_tunnelled_services_must_be_installed() -> None:
    # Only Prowlarr is installed (no qBittorrent): only it goes into the tunnel.
    state = _state([], services_on=["prowlarr", "gluetun"])
    assert state.tunnelled() == ["prowlarr"]
    state = _state(["audiobooks"], vpn_services=["qbittorrent", "radarr"])
    assert state.tunnelled() == []  # no gluetun
    state = _state(["audiobooks", "vpn", "proxy"], vpn_services=["qbittorrent", "caddy"])
    assert state.tunnelled() == ["qbittorrent"]  # the proxy cannot be tunnelled
    state = _state(["audiobooks", "vpn"], vpn_services=["qbittorrent", "audioarr"])
    assert state.tunnelled() == ["qbittorrent"]  # audioarr is not installed


def _block(text: str, name: str) -> str:
    return text.split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]


def _everything() -> State:
    return _state(list(PACKAGES), vpn_all=True)


def test_with_everything_in_the_tunnel_only_gluetun_and_caddy_keep_their_network() -> None:
    state = _everything()
    text = compose.render(state)
    assert set(state.services()) - set(state.tunnelled()) == {"gluetun", "caddy"}
    for name in state.tunnelled():
        block = _block(text, name)
        assert 'network_mode: "service:gluetun"' in block, name
        assert "ports:" not in block and "networks:" not in block, name
        assert "service_healthy" in block, name
    for name in ("gluetun", "caddy"):
        assert "arr_network" in _block(text, name)


def test_gluetun_publishes_the_port_of_every_service_in_the_tunnel() -> None:
    text = compose.render(_everything())
    gluetun = _block(text, "gluetun")
    for port in ('"7878:7878"', '"8989:8989"', '"13378:80"', '"8585:8585"', '"8096:8096"',
                 '"5055:5055"', '"6767:6767"', '"8080:8080"', '"6881:6881/udp"'):  # fmt: skip
        assert port in gluetun, port
    assert "searxng" not in gluetun  # it publishes nothing, the others call it gluetun:8082


def test_two_radarrs_in_one_tunnel_listen_on_different_ports() -> None:
    state = _state(["movies", "movies4k", "series", "series4k", "vpn"], vpn_all=True)
    text = compose.render(state)
    radarr, radarr4k = _block(text, "radarr"), _block(text, "radarr4k")
    assert "RADARR__SERVER__PORT" not in radarr
    assert 'RADARR__SERVER__PORT: "7879"' in radarr4k
    assert 'SONARR__SERVER__PORT: "8990"' in _block(text, "sonarr4k")
    gluetun = _block(text, "gluetun")
    assert '"7878:7878"' in gluetun and '"7879:7879"' in gluetun  # not 7879:7878
    assert '"8989:8989"' in gluetun and '"8990:8990"' in gluetun


def test_a_4k_radarr_outside_the_tunnel_keeps_its_old_port() -> None:
    text = compose.render(_state(["movies", "movies4k", "vpn"]))
    block = _block(text, "radarr4k")
    assert '"7879:7878"' in block and "RADARR__SERVER__PORT" not in block


def test_searxng_in_the_tunnel_listens_on_its_own_port() -> None:
    state = _state(["audiobooks", "audioarr", "usenet", "websearch", "vpn"], vpn_all=True)
    text = compose.render(state)
    searxng = _block(text, "searxng")
    assert 'GRANIAN_PORT: "8082"' in searxng and "127.0.0.1:8082/healthz" in searxng
    assert 'network_mode: "service:gluetun"' in searxng and "networks:" not in searxng
    assert '"8080:8080"' in _block(text, "gluetun")  # SABnzbd keeps 8080


def test_searxng_outside_the_tunnel_is_unchanged() -> None:
    text = compose.render(_state(["audiobooks", "audioarr", "websearch", "vpn"]))
    searxng = _block(text, "searxng")
    assert "GRANIAN_PORT" not in searxng and "127.0.0.1:8080/healthz" in searxng
    assert "arr_network" in searxng and "network_mode" not in searxng


def test_mousehole_is_tunnelled_with_the_vpn_and_has_its_own_ports_without() -> None:
    text = compose.render(_state(["audiobooks", "vpn", "mam"]))
    block = text.split("\n  mousehole:\n", 1)[1].split("\n\n", 1)[0]
    assert 'network_mode: "service:gluetun"' in block and "ports:" not in block
    gluetun = text.split("\n  gluetun:\n", 1)[1].split("\n\n", 1)[0]
    assert '"5010:5010"' in gluetun
    plain = compose.render(_state(["audiobooks", "mam"]))
    block = plain.split("\n  mousehole:\n", 1)[1].split("\n\n", 1)[0]
    assert '"5010:5010"' in block and "network_mode" not in block


def test_mousehole_reads_its_password_from_the_env_file() -> None:
    text = compose.render(_state(["audiobooks", "mam"]))
    assert "${MOUSEHOLE_AUTH_PASSWORD:?" in text
    assert "mousehole-password-test" not in text
    assert "MOUSEHOLE_STATE_DIR_PATH" in text


def test_the_mam_package_needs_audiobooks() -> None:
    assert _state(["movies", "mam"]).selection().problems()
    assert not _state(["audiobooks", "mam"]).selection().problems()


def test_openvpn_variables_replace_wireguard() -> None:
    text = compose.render(_state(["audiobooks", "vpn"], vpn_type="openvpn"))
    assert "OPENVPN_USER" in text and "WIREGUARD_PRIVATE_KEY" not in text
    text = compose.render(_state(["audiobooks", "vpn"]))
    assert "WIREGUARD_PRIVATE_KEY" in text and "OPENVPN_USER" not in text


def test_images_that_cannot_drop_ids_run_as_user() -> None:
    text = compose.render(_state(["audiobooks", "movies", "requests"]))
    seerr = text.split("\n  seerr:\n", 1)[1].split("\n\n", 1)[0]
    assert 'user: "${PUID}:${PGID}"' in seerr and "init: true" in seerr
    assert "PUID:" not in seerr.replace('user: "${PUID}:${PGID}"', "")
    radarr = text.split("\n  radarr:\n", 1)[1].split("\n\n", 1)[0]
    assert 'PUID: "${PUID}"' in radarr and "user:" not in radarr


def test_media_is_one_mount_for_everything() -> None:
    text = compose.render(_state(["movies"]))
    for name in ("radarr", "qbittorrent"):
        block = text.split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]
        assert '"${MEDIA_ROOT}:/data"' in block
    # Nothing outside the media folder gets it.
    prowlarr = text.split("\n  prowlarr:\n", 1)[1].split("\n\n", 1)[0]
    assert "MEDIA_ROOT" not in prowlarr


def test_searxng_brings_its_own_settings() -> None:
    text = compose.render(_state(["audiobooks", "websearch"]))
    assert "\nconfigs:\n  searxng_settings:" in text
    assert "limiter: false" in text and "- json" in text
    assert "searxng" not in compose.render(_state(["audiobooks"]))


def test_custom_template_joins_the_network() -> None:
    assert "name: arr_network" in compose.CUSTOM_TEMPLATE
    assert "external: true" in compose.CUSTOM_TEMPLATE


def _compose_config(
    directory: Path, state: State, extra: Optional[Dict[str, str]] = None, quiet: bool = True
) -> subprocess.CompletedProcess:
    env = dict(BASE_ENV)
    env.update(VPN_ENV)
    env.update(extra or {})
    env["CONFIG_ROOT"] = str(directory / "config")
    (directory / "compose.yaml").write_text(compose.render(state), encoding="utf-8")
    (directory / "compose.custom.yaml").write_text(compose.CUSTOM_TEMPLATE, encoding="utf-8")
    envfile.write(directory / ".env", envfile.render(env, ENV_SECTIONS))
    command = [
        "docker", "compose", "--project-directory", str(directory),
        "-f", str(directory / "compose.yaml"),
        "-f", str(directory / "compose.custom.yaml"),
        "config", *(["--quiet"] if quiet else []),
    ]  # fmt: skip
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "COMPOSE_ANSI": "never"},
    )


def _combinations() -> List[List[str]]:
    media = ["audiobooks", "movies", "series"]
    extras = ["requests", "usenet", "vpn", "websearch", "proxy"]
    combos: List[List[str]] = []
    for size in range(1, len(media) + 1):
        for picked in itertools.combinations(media, size):
            apps = (["audioarr"] if "audiobooks" in picked else []) + (
                ["filmarr"] if {"movies", "series"} & set(picked) else []
            )
            combos.append(list(picked))
            combos.append(list(picked) + apps)
            combos.append(list(picked) + apps + extras)
            if "audiobooks" in picked:
                combos.append(list(picked) + apps + extras + ["mam"])
            four_k = [f"{kind}4k" for kind in ("movies", "series") if kind in picked]
            if four_k:
                combos.append(list(picked) + apps + four_k)
    combos.append(["audiobooks", "vpn"])
    combos.append(["audiobooks", "mam"])
    combos.append(["audiobooks", "vpn", "mam"])
    combos.append(["movies", "requests", "usenet"])
    combos.append(["audiobooks", "audioarr", "proxy"])
    return combos


@needs_compose
@pytest.mark.parametrize("packages", _combinations(), ids=lambda p: "+".join(p))
def test_docker_compose_accepts_every_combination(tmp_path: Path, packages: List[str]) -> None:
    result = _compose_config(tmp_path, _state(packages))
    assert result.returncode == 0, result.stderr


@needs_compose
@pytest.mark.parametrize("packages", _combinations(), ids=lambda p: "+".join(p))
def test_docker_compose_accepts_everything_in_the_tunnel(
    tmp_path: Path, packages: List[str]
) -> None:
    result = _compose_config(tmp_path, _state(sorted({*packages, "vpn"}), vpn_all=True))
    assert result.returncode == 0, result.stderr


@needs_compose
def test_docker_compose_accepts_a_chosen_few_in_the_tunnel(tmp_path: Path) -> None:
    state = _state(
        ["movies", "series", "movies4k", "vpn", "websearch", "audiobooks", "audioarr"],
        vpn_services=["radarr", "radarr4k", "jellyfin", "audioarr", "searxng", "qbittorrent"],
    )
    result = _compose_config(tmp_path, state)
    assert result.returncode == 0, result.stderr


@needs_compose
def test_docker_compose_accepts_openvpn(tmp_path: Path) -> None:
    result = _compose_config(tmp_path, _state(["audiobooks", "vpn"], vpn_type="openvpn"))
    assert result.returncode == 0, result.stderr


@needs_compose
def test_docker_compose_complains_about_a_missing_vpn_key(tmp_path: Path) -> None:
    state = _state(["audiobooks", "vpn"])
    (tmp_path / "compose.yaml").write_text(compose.render(state), encoding="utf-8")
    envfile.write(tmp_path / ".env", envfile.render(BASE_ENV, ENV_SECTIONS))
    result = subprocess.run(
        ["docker", "compose", "--project-directory", str(tmp_path), "config", "--quiet"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert result.returncode != 0
    assert "VPN_SERVICE_PROVIDER" in result.stderr


@needs_compose
def test_docker_compose_hands_a_custom_wireguard_login_to_gluetun(tmp_path: Path) -> None:
    extra = {
        "VPN_SERVICE_PROVIDER": "custom",
        "WIREGUARD_ENDPOINT_IP": "203.0.113.9",
        "WIREGUARD_ENDPOINT_PORT": "51820",
        "WIREGUARD_PUBLIC_KEY": "server-public-key-test",
        "WIREGUARD_ADDRESSES": "10.8.0.2/32",
        "WIREGUARD_PRESHARED_KEY": "preshared-key-test",
    }
    result = _compose_config(tmp_path, _state(["audiobooks", "vpn"]), extra, quiet=False)
    assert result.returncode == 0, result.stderr
    for name, value in extra.items():
        assert f'{name}: "{value}"' in result.stdout or f"{name}: {value}" in result.stdout, name


@needs_compose
def test_docker_compose_hands_a_custom_openvpn_file_to_gluetun(tmp_path: Path) -> None:
    extra = {"VPN_SERVICE_PROVIDER": "custom", "OPENVPN_CUSTOM_CONFIG": "/gluetun/custom.ovpn"}
    state = _state(["audiobooks", "vpn"], vpn_type="openvpn")
    result = _compose_config(tmp_path, state, extra, quiet=False)
    assert result.returncode == 0, result.stderr
    assert "OPENVPN_CUSTOM_CONFIG: /gluetun/custom.ovpn" in result.stdout


def test_unused_login_variables_are_passed_empty_so_gluetun_ignores_them() -> None:
    text = compose.render(_state(["audiobooks", "vpn"]))
    for name in compose.WIREGUARD_VARIABLES:
        assert f'"${{{name}:-}}"' in text
    assert '"${PORT_FORWARD_ONLY:-}"' in text
    text = compose.render(_state(["audiobooks", "vpn"], vpn_type="openvpn"))
    for name in compose.OPENVPN_VARIABLES:
        assert f'"${{{name}:-}}"' in text


def test_a_4k_instance_is_a_second_container_beside_the_first() -> None:
    text = compose.render(_state(["movies", "series", "movies4k", "series4k"]))
    radarr = text.split("\n  radarr:\n", 1)[1].split("\n\n", 1)[0]
    radarr4k = text.split("\n  radarr4k:\n", 1)[1].split("\n\n", 1)[0]
    assert '"7878:7878"' in radarr and '"7879:7878"' in radarr4k
    assert "${CONFIG_ROOT}/radarr4k:/config" in radarr4k and "radarr4k:/config" not in radarr
    assert 'container_name: "radarr4k"' in radarr4k and "${MEDIA_ROOT}:/data" in radarr4k
    assert '"8990:8989"' in text and "${CONFIG_ROOT}/sonarr4k:/config" in text


def test_every_service_is_covered_by_some_combination() -> None:
    covered = set()
    for packages in _combinations():
        covered.update(_state(packages).services())
    assert covered == set(SERVICES)
