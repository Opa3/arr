from __future__ import annotations

import pytest

from arrcli.catalog import (
    CADDY,
    DEFAULT_TUNNEL,
    GLUETUN,
    GLUETUN_PORTS,
    NEWT,
    PACKAGES,
    SERVICES,
    Selection,
    all_settings,
    docker_access,
    resolve_package_names,
    tunnel_capable,
)
from arrcli.config import is_secret
from arrcli.install import NOT_IN_TUNNEL


def test_every_package_service_exists() -> None:
    for package in PACKAGES.values():
        for name in package.services:
            assert name in SERVICES, f"{package.name} names unknown service {name}"


def test_package_dependencies_exist() -> None:
    for package in PACKAGES.values():
        for needed in package.needs_one_of:
            assert needed in PACKAGES


def test_container_name_is_the_service_name() -> None:
    # Everything else (http://radarr:7878) relies on it.
    for name, service in SERVICES.items():
        assert service.name == name


def test_audiobooks_package_content() -> None:
    selection = Selection(["audiobooks"])
    assert selection.services() == ["audiobookshelf", "prowlarr", "qbittorrent"]
    both = Selection(["audiobooks", "audioarr"])
    assert both.services() == ["audioarr", "audiobookshelf", "prowlarr", "qbittorrent"]


def test_only_the_app_packages_need_a_login_to_a_private_registry() -> None:
    # Anyone can install every package but `audioarr` and `filmarr` without an account.
    for name, package in PACKAGES.items():
        private = [s for s in package.services if SERVICES[s].private_image]
        assert bool(private) == (name in ("audioarr", "filmarr")), name


def test_the_apps_need_their_media_packages() -> None:
    assert Selection(["audioarr"]).problems()
    assert Selection(["audiobooks", "filmarr"]).problems()
    assert not Selection(["audiobooks", "audioarr"]).problems()
    assert not Selection(["series", "filmarr"]).problems()


def test_shared_services_appear_once() -> None:
    selection = Selection(["movies", "series"])
    names = selection.services()
    assert len(names) == len(set(names))
    assert {"radarr", "sonarr", "jellyfin", "bazarr"} <= set(names)
    assert "filmarr" not in names


def test_services_off_and_on() -> None:
    selection = Selection(["movies"], services_on=["sabnzbd"], services_off=["bazarr"])
    names = selection.services()
    assert "sabnzbd" in names
    assert "bazarr" not in names


def test_order_is_stable() -> None:
    first = Selection(["series", "audiobooks", "movies"]).services()
    second = Selection(["movies", "series", "audiobooks"]).services()
    assert first == second


def test_requests_need_movies_or_series() -> None:
    assert Selection(["requests"]).problems()
    assert not Selection(["requests", "series"]).problems()
    assert not Selection(["requests", "movies"]).problems()


def test_websearch_needs_audioarr() -> None:
    assert Selection(["websearch", "movies"]).problems()
    assert Selection(["websearch", "audiobooks"]).problems()
    assert not Selection(["websearch", "audiobooks", "audioarr"]).problems()


def test_resolve_orders_and_dedups() -> None:
    assert resolve_package_names(["Movies", " audiobooks", "movies", ""]) == [
        "audiobooks",
        "movies",
    ]


def test_resolve_unknown_package() -> None:
    with pytest.raises(KeyError):
        resolve_package_names(["audiobooks", "nonsense"])


NEVER_IN_THE_TUNNEL = {
    GLUETUN, CADDY, NEWT, "autoheal", "watchtower", "dockhand", "beszel-agent",
}  # fmt: skip


def test_every_service_but_the_tunnel_the_proxy_and_the_server_tools_may_be_tunnelled() -> None:
    capable = {n for n, s in SERVICES.items() if s.vpn_capable}
    assert capable == set(SERVICES) - NEVER_IN_THE_TUNNEL
    assert set(tunnel_capable()) == capable
    assert set(DEFAULT_TUNNEL) <= capable


def test_the_person_is_told_why_a_service_cannot_go_into_the_tunnel() -> None:
    assert set(NOT_IN_TUNNEL) == NEVER_IN_THE_TUNNEL


def test_services_in_one_tunnel_never_share_a_port() -> None:
    """They share one address: two on the same port cannot start, and gluetun's own are taken."""
    seen: dict[int, str] = {}
    for name in tunnel_capable():
        service = SERVICES[name]
        ports = [service.port_in(True)] + [
            int(extra.split(":")[1].split("/")[0]) for extra in service.extra_ports
        ]
        for port in {p for p in ports if p}:
            assert port not in GLUETUN_PORTS, f"{name} would take a port of gluetun"
            assert port not in seen, f"{name} and {seen[port]} both listen on {port} in the tunnel"
            seen[port] = name


def test_a_service_with_a_tunnel_port_is_told_to_listen_there() -> None:
    moved = {n: s for n, s in SERVICES.items() if s.tunnel_port}
    assert set(moved) == {"radarr4k", "sonarr4k", "searxng"}
    for service in moved.values():
        assert [value for _key, value in service.tunnel_env] == [str(service.tunnel_port)]
    assert SERVICES["qbittorrent"].port_in(True) == SERVICES["qbittorrent"].port_in(False)


def test_private_images_are_the_two_apps() -> None:
    assert {n for n, s in SERVICES.items() if s.private_image} == {"audioarr", "filmarr"}


def test_no_two_services_publish_the_same_port() -> None:
    seen: dict[str, str] = {}
    for name, service in SERVICES.items():
        ports = [str(service.published_port)] if service.port else []
        ports += [p.split(":")[0] for p in service.extra_ports if not p.endswith("/udp")]
        for port in ports:
            assert port not in seen, f"{name} and {seen[port]} both publish {port}"
            seen[port] = name


def test_the_4k_packages_need_the_media_package_they_double() -> None:
    assert Selection(["movies4k"]).problems()
    assert Selection(["series", "movies4k"]).problems()
    assert not Selection(["movies", "movies4k"]).problems()
    assert Selection(["movies", "series4k"]).problems()
    assert not Selection(["series", "series4k"]).problems()
    assert Selection(["movies", "series", "movies4k", "series4k"]).services().count("radarr4k") == 1


def test_a_4k_instance_is_the_same_image_on_its_own_port_and_folders() -> None:
    for plain, second in (("radarr", "radarr4k"), ("sonarr", "sonarr4k")):
        a, b = SERVICES[plain], SERVICES[second]
        assert a.image == b.image and a.port == b.port  # the same program, inside
        assert b.published_port != a.published_port  # but another port on the host
        assert b.media and not b.config_file  # `arr connect` does not wire it


# --- the add-on services ---------------------------------------------------------------------


def test_the_add_on_packages_bring_their_service() -> None:
    for package, service in (
        ("newt", "newt"), ("flaresolverr", "flaresolverr"), ("qui", "qui"), ("homarr", "homarr"),
        ("dockhand", "dockhand"), ("beszel", "beszel-agent"), ("autoheal", "autoheal"),
        ("watchtower", "watchtower"),
    ):  # fmt: skip
        assert PACKAGES[package].services == (service,)
        assert PACKAGES[package].kind == "extra"
        assert service in Selection([package]).services()


def test_flaresolverr_and_qui_need_a_package_with_downloads() -> None:
    for name in ("flaresolverr", "qui"):
        assert Selection([name]).problems()
        assert not Selection([name, "audiobooks"]).problems()
        assert not Selection([name, "series"]).problems()
    for name in ("newt", "homarr", "dockhand", "beszel", "autoheal", "watchtower"):
        assert not Selection([name]).problems()  # they need nothing else


def test_bazarr_is_part_of_movies_and_series() -> None:
    assert "bazarr" in PACKAGES["movies"].services and "bazarr" in PACKAGES["series"].services


def test_only_four_services_get_the_docker_socket_and_only_one_of_them_read_only() -> None:
    with_socket = {n: s.docker_socket for n, s in SERVICES.items() if s.docker_socket}
    assert with_socket == {
        "dockhand": "rw", "autoheal": "rw", "watchtower": "rw", "beszel-agent": "ro",
    }  # fmt: skip
    assert docker_access(["radarr", "dockhand", "autoheal"]) == ["dockhand", "autoheal"]


def test_only_the_beszel_agent_and_autoheal_have_a_network_mode_of_their_own() -> None:
    assert {n: s.network_mode for n, s in SERVICES.items() if s.network_mode} == {
        "beszel-agent": "host", "autoheal": "none",
    }  # fmt: skip
    for service in SERVICES.values():
        if service.network_mode:
            assert not service.vpn_capable and not service.port


def test_watchtower_leaves_the_apps_and_the_tunnel_alone() -> None:
    assert {n for n, s in SERVICES.items() if not s.auto_update} == {"audioarr", "filmarr", GLUETUN}
    for name in ("audioarr", "filmarr"):
        assert "${" in SERVICES[name].image  # pinned: `arr update` moves it, not Watchtower


def test_autoheal_leaves_gluetun_and_itself_alone() -> None:
    assert {n for n, s in SERVICES.items() if not s.autoheal} == {GLUETUN, "autoheal"}


def test_flaresolverr_leaves_through_the_tunnel_of_prowlarr() -> None:
    assert "flaresolverr" in DEFAULT_TUNNEL  # a Cloudflare cookie is bound to the address


def test_a_secret_is_never_an_option_of_arr_install() -> None:
    names = [s.env for s in all_settings().values()]
    assert names == list(dict.fromkeys(names))
    for env, setting in all_settings().items():
        if is_secret(env):
            assert setting.hidden and not setting.option, env
        else:
            assert not setting.hidden, env


def test_every_setting_of_a_service_reaches_the_compose_file() -> None:
    from arrcli import compose
    from arrcli.config import State

    for name, service in SERVICES.items():
        if not service.settings:
            continue
        state = State(services_on=[name])
        text = compose.render(state)
        for setting in service.settings:
            assert "${" + setting.env in text, (name, setting.env)
