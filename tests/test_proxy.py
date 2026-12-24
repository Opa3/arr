from __future__ import annotations

from pathlib import Path
from typing import Dict, List

import pytest

from arrcli import compose, proxy
from arrcli.catalog import PACKAGES, SERVICES
from arrcli.config import Home, State
from arrcli.ui import UserError

ENV = {"ARR_DOMAIN": "media.example.com", "CONFIG_ROOT": "/opt/arr/config"}


def _state(packages: List[str], **kw: object) -> State:
    return State(packages=packages, **kw)  # type: ignore[arg-type]


def _caddy_state(extra: List[str] = (), **kw: object) -> State:  # type: ignore[assignment]
    state = _state(
        ["audiobooks", "movies", "requests", "audioarr", "filmarr", "proxy", *extra], **kw
    )
    state.proxy_services = proxy.default_services(state)
    return state


# --- names -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("media.example.com", "media.example.com"),
        ("https://Media.Example.com/", "media.example.com"),
        ("http://media.example.com/some/path?x=1#top", "media.example.com"),
        ("  MEDIA.example.com.  ", "media.example.com"),
        ("medien.bücher.example.com", "medien.xn--bcher-kva.example.com"),
        ("home.arpa", "home.arpa"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_normalize_host_makes_a_name_of_what_was_typed(typed: str, expected: str) -> None:
    assert proxy.normalize_host(typed) == expected


@pytest.mark.parametrize(
    ("typed", "word"),
    [
        ("203.0.113.5", "IP-Adresse"),
        ("http://192.168.1.10/", "IP-Adresse"),
        ("[2001:db8::1]", "IP-Adresse"),
        ("media.example.com:8443", "Port"),
        ("https://user@media.example.com", "Benutzernamen"),
        ("*.example.com", "Stern"),
        ("localhost", "kein gültiger Name"),
        ("not a name.com", "kein gültiger Name"),
        ("a..b.com", "kein gültiger Name"),
        ("-bad.example.com", "kein gültiger Name"),
    ],
)
def test_normalize_host_refuses_what_cannot_get_a_certificate(typed: str, word: str) -> None:
    with pytest.raises(UserError) as error:
        proxy.normalize_host(typed)
    assert word in str(error.value)


def test_email_must_look_like_one() -> None:
    assert proxy.check_email(" me@example.com ") == "me@example.com"
    assert proxy.check_email("") == ""
    for bad in ("me", "me@", "me@example", "a b@example.com", "me@{x}.com"):
        with pytest.raises(UserError):
            proxy.check_email(bad)


# --- what is offered -------------------------------------------------------------------------


def test_only_the_services_made_for_people_are_offered_by_default() -> None:
    state = _caddy_state(["usenet"])
    assert state.proxy == "caddy"
    assert sorted(state.exposed()) == ["audioarr", "audiobookshelf", "filmarr", "jellyfin", "seerr"]
    for admin in ("radarr", "sonarr", "prowlarr", "qbittorrent", "bazarr", "sabnzbd"):
        assert admin not in state.exposed()
    assert not any(SERVICES[n].public for n in ("radarr", "qbittorrent", "mousehole", "caddy"))


def test_nothing_is_offered_without_a_proxy() -> None:
    state = _state(["audiobooks", "movies"])
    state.proxy_services = proxy.default_services(state)
    assert state.proxy == "none" and state.exposed() == []
    assert proxy.entries(state, ENV) == []


def test_an_own_proxy_offers_the_same_services() -> None:
    state = _state(["audiobooks", "movies"], proxy_external=True)
    state.proxy_services = proxy.default_services(state)
    assert state.proxy == "external"
    assert set(state.exposed()) == {"audiobookshelf", "jellyfin"}


def test_names_are_service_dot_domain_unless_chosen_otherwise() -> None:
    state = _caddy_state(proxy_hosts={"jellyfin": "kino.example.org"})
    found = {entry.name: entry.host for entry in proxy.entries(state, ENV)}
    assert found["jellyfin"] == "kino.example.org"
    assert found["seerr"] == "seerr.media.example.com"


def test_a_service_in_the_tunnel_is_reached_through_gluetun() -> None:
    state = _caddy_state(["vpn"])
    state.proxy_services.append("qbittorrent")
    found = {entry.name: entry for entry in proxy.entries(state, ENV)}
    assert found["qbittorrent"].upstream == "gluetun:8081"
    assert found["qbittorrent"].public is False
    assert found["jellyfin"].upstream == "jellyfin:8096"
    assert found["audiobookshelf"].upstream == "audiobookshelf:80"  # inside the container
    assert found["audiobookshelf"].published == 13378  # on the server


def test_a_service_that_is_not_installed_is_not_offered() -> None:
    state = _caddy_state()
    state.proxy_services.append("radarr")
    state.packages.remove("movies")
    state.packages.remove("filmarr")
    assert "radarr" not in state.exposed() and "jellyfin" not in state.exposed()


def test_new_services_made_for_people_join_when_there_is_a_proxy() -> None:
    state = _caddy_state()
    assert proxy.offer_new(state, ["audiobookshelf", "radarr"]) == []  # already there / admin
    state.proxy_services.remove("jellyfin")
    assert proxy.offer_new(state, ["jellyfin", "radarr"]) == ["jellyfin"]
    plain = _state(["audiobooks"])
    assert proxy.offer_new(plain, ["audiobookshelf"]) == []


# --- the Caddyfile ---------------------------------------------------------------------------


def test_caddyfile_has_a_block_for_each_offered_service() -> None:
    text = proxy.render_caddyfile(_caddy_state(), ENV)
    assert "jellyfin.media.example.com {\n\treverse_proxy jellyfin:8096\n}" in text
    assert "audioarr.media.example.com {\n\treverse_proxy audioarr:8585\n}" in text
    assert "radarr" not in text
    assert text.endswith("import custom/*.caddy\n")
    assert "{\n\temail" not in text  # no global options without a reason


def test_caddyfile_is_the_same_every_time() -> None:
    assert proxy.render_caddyfile(_caddy_state(), ENV) == proxy.render_caddyfile(
        _caddy_state(), ENV
    )


def test_caddyfile_passes_on_the_email_for_lets_encrypt() -> None:
    text = proxy.render_caddyfile(_caddy_state(), {**ENV, "ARR_PROXY_EMAIL": "me@example.com"})
    assert "{\n\temail me@example.com\n}\n" in text


def test_caddyfile_for_a_network_without_internet_uses_the_own_authority() -> None:
    env = {**ENV, "ARR_PROXY_TLS": "internal", "ARR_PROXY_EMAIL": "me@example.com"}
    text = proxy.render_caddyfile(_caddy_state(), env)
    assert "\tlocal_certs\n" in text and "email" not in text


def test_caddyfile_without_tls_serves_plain_http() -> None:
    text = proxy.render_caddyfile(_caddy_state(), {**ENV, "ARR_PROXY_TLS": "off"})
    assert "\tauto_https off\n" in text
    assert "http://jellyfin.media.example.com {" in text
    assert "\nhttps://" not in text


def test_an_unknown_kind_of_certificate_counts_as_auto() -> None:
    assert proxy.tls_mode({"ARR_PROXY_TLS": "nonsense"}) == "auto"
    assert proxy.tls_mode({}) == "auto"


def test_caddyfile_marks_admin_tools() -> None:
    state = _caddy_state()
    state.proxy_services.append("radarr")
    text = proxy.render_caddyfile(state, ENV)
    assert "# Radarr (Admin-Werkzeug" in text and "reverse_proxy radarr:7878" in text


def test_write_caddyfile_tells_whether_it_changed(tmp_path: Path) -> None:
    home = Home(tmp_path / "arr")
    env = {**ENV, "CONFIG_ROOT": str(tmp_path / "config")}
    state = _caddy_state()
    assert proxy.write_caddyfile(home, state, env) is True
    target = tmp_path / "config" / "caddy" / "etc" / "Caddyfile"
    assert target.read_text() == proxy.render_caddyfile(state, env)
    assert (tmp_path / "config" / "caddy" / "etc" / "custom").is_dir()
    assert proxy.write_caddyfile(home, state, env) is False
    state.proxy_hosts["jellyfin"] = "kino.example.org"
    assert proxy.write_caddyfile(home, state, env) is True


def test_no_caddyfile_without_the_caddy_of_arr(tmp_path: Path) -> None:
    home = Home(tmp_path / "arr")
    env = {**ENV, "CONFIG_ROOT": str(tmp_path / "config")}
    state = _state(["audiobooks"], proxy_external=True)
    assert proxy.write_caddyfile(home, state, env) is False
    assert not (tmp_path / "config").exists()


# --- a proxy of your own ---------------------------------------------------------------------


def _external() -> State:
    state = _state(["audiobooks", "movies", "audioarr"], proxy_external=True)
    state.proxy_services = proxy.default_services(state)
    return state


def test_snippet_table_lists_name_and_address() -> None:
    text = proxy.snippet(_external(), ENV, "table", "127.0.0.1")
    assert "jellyfin.media.example.com" in text and "http://127.0.0.1:8096" in text
    assert "http://127.0.0.1:13378" in text  # Audiobookshelf: the port on the server


def test_snippet_nginx_has_a_server_block_with_websockets() -> None:
    text = proxy.snippet(_external(), ENV, "nginx", "192.168.1.10")
    assert "server_name jellyfin.media.example.com;" in text
    assert "proxy_pass http://192.168.1.10:8096;" in text
    assert "$connection_upgrade" in text and "map $http_upgrade" in text
    assert text.count("server {") == 3


def test_snippet_caddy_is_a_site_block() -> None:
    text = proxy.snippet(_external(), ENV, "caddy", "127.0.0.1")
    assert "jellyfin.media.example.com {\n\treverse_proxy 127.0.0.1:8096\n}" in text


def test_snippet_is_empty_without_anything_offered() -> None:
    state = _state(["audiobooks"], proxy_external=True)
    assert proxy.snippet(state, ENV, "nginx", "127.0.0.1").count("server {") == 0
    assert proxy.snippet(state, ENV, "table", "127.0.0.1") == ""


# --- advice ----------------------------------------------------------------------------------


def test_warning_for_an_admin_tool_without_login() -> None:
    state = _caddy_state()
    assert proxy.warnings(state, ENV) == []
    state.proxy_services += ["radarr", "prowlarr"]
    text = " ".join(proxy.warnings(state, ENV))
    assert (
        "Radarr, Prowlarr sind Verwaltungswerkzeuge" in text and "Authentication Required" in text
    )


def test_warning_for_plain_http() -> None:
    assert "Klartext" in " ".join(proxy.warnings(_caddy_state(), {**ENV, "ARR_PROXY_TLS": "off"}))


def test_hints_say_what_to_do_outside_arr() -> None:
    text = " ".join(proxy.hints(_caddy_state(), ENV))
    assert "DNS" in text and "80 und 443" in text and "Jellyfin" in text
    internal = " ".join(proxy.hints(_caddy_state(), {**ENV, "ARR_PROXY_TLS": "internal"}))
    assert "root.crt" in internal and "80 und 443" not in internal
    own = " ".join(proxy.hints(_external(), ENV))
    assert "arr proxy snippet" in own


def test_mousehole_answers_to_its_public_name() -> None:
    state = _caddy_state(["mam"])
    assert proxy.mousehole_hosts(state, ENV, "localhost,10.0.0.5") == "localhost,10.0.0.5"
    state.proxy_services.append("mousehole")
    assert (
        proxy.mousehole_hosts(state, ENV, "localhost,10.0.0.5")
        == "localhost,10.0.0.5,mousehole.media.example.com"
    )
    once = proxy.mousehole_hosts(state, ENV, "localhost,mousehole.media.example.com")
    assert once == "localhost,mousehole.media.example.com"


# --- compose ---------------------------------------------------------------------------------


def test_compose_runs_caddy_with_the_ports_and_folders_it_needs() -> None:
    text = compose.render(_caddy_state())
    block = text.split("\n  caddy:\n", 1)[1].split("\n\n", 1)[0]
    assert '"docker.io/library/caddy:2"' in block
    for port in ('"80:80"', '"443:443"', '"443:443/udp"'):
        assert port in block
    for volume in (
        "${CONFIG_ROOT}/caddy/etc:/etc/caddy",
        "${CONFIG_ROOT}/caddy/data:/data",
        "${CONFIG_ROOT}/caddy/state:/config",
    ):
        assert volume in block
    assert "arr_network" in block


def test_compose_has_no_caddy_without_the_package() -> None:
    assert "caddy" not in compose.render(_state(["audiobooks"]))
    assert "caddy" not in compose.render(_state(["audiobooks"], proxy_external=True))


def test_the_package_proxy_is_known() -> None:
    assert PACKAGES["proxy"].services == ("caddy",)
    assert State(packages=["proxy"]).services() == ["caddy"]


def test_state_without_proxy_fields_loads_as_before(tmp_path: Path) -> None:
    home = Home(tmp_path)
    (tmp_path / "arr.json").write_text('{"version": 2, "packages": ["audiobooks"]}')
    state = home.load_state()
    assert state.proxy == "none" and state.proxy_services == [] and state.proxy_hosts == {}


# --- whom the apps believe -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("192.168.1.5", "192.168.1.5"),
        (" 192.168.1.5 , 192.168.1.6;192.168.1.5", "192.168.1.5,192.168.1.6"),
        ("192.168.1.77/24", "192.168.1.0/24"),
        ("192.168.1.5/32", "192.168.1.5"),
        ("localhost", "127.0.0.1"),
        ("127.0.1.1", "127.0.0.1"),
        ("192.168.1.10", "127.0.0.1,192.168.1.10"),  # this server
        ("", ""),
    ],
)
def test_the_address_of_a_proxy_is_kept_in_one_form(typed: str, expected: str) -> None:
    assert proxy.normalize_addresses(typed, own=["192.168.1.10"]) == expected


@pytest.mark.parametrize(
    "typed", ["*", "0.0.0.0/0", "10.0.0.0/7", "proxy.example.com", "192.168.1.5:80", "fd00::5"]
)
def test_neither_everyone_nor_a_name_can_be_the_proxy(typed: str) -> None:
    with pytest.raises(UserError):
        proxy.normalize_addresses(typed)


@pytest.mark.parametrize("text", ["", "172.29.60.0/29", "fd00::/64", "arr"])
def test_a_docker_network_needs_room(text: str) -> None:
    with pytest.raises(UserError):
        proxy.check_subnet(text)


def _synced(state: State, **env: str) -> Dict[str, str]:
    proxy.sync_addresses(state, env)
    return env


def test_exactly_the_chosen_proxy_is_believed() -> None:
    everything = ["audiobooks", "movies", "audioarr", "filmarr", "newt"]
    assert _synced(_state(["audiobooks", "audioarr"])) == {}
    newt = {"ARR_NEWT_SUBNET": "172.29.61.0/24", "ARR_NEWT_IP": "172.29.61.254"}
    assert _synced(_state(everything)) == newt  # it runs, but nobody said that it is the proxy
    only_newt = _synced(_state(everything, proxy_newt=True))
    assert only_newt == {**newt, "ARR_PROXY_TRUSTED": "172.29.61.254"}
    caddy = _synced(_state([*everything, "proxy"], proxy_newt=True))
    assert caddy["ARR_PROXY_TRUSTED"] == caddy["ARR_CADDY_IP"] == "172.29.60.254"
    own = _state(everything, proxy_external=True)
    assert _synced(own, ARR_PROXY_IP="192.168.1.5")["ARR_PROXY_TRUSTED"] == "192.168.1.5"
    assert "ARR_PROXY_TRUSTED" not in _synced(own)  # its address is not known yet


def test_a_proxy_on_this_server_is_the_gateway_for_the_containers() -> None:
    own = _state(["audiobooks", "audioarr"], proxy_external=True)
    env = _synced(own, ARR_PROXY_IP="127.0.0.1,192.168.1.10", ARR_SUBNET="10.9.8.0/24")
    assert env["ARR_PROXY_TRUSTED"] == "10.9.8.1,192.168.1.10"


def test_what_no_longer_applies_leaves_the_env() -> None:
    env = _synced(
        _state(["audiobooks", "audioarr"]), ARR_CADDY_IP="172.29.60.254",
        ARR_NEWT_IP="172.29.61.254", ARR_PROXY_TRUSTED="172.29.60.254",
    )  # fmt: skip
    assert env == {}


def test_the_network_of_newt_stays_clear_of_the_one_of_arr() -> None:
    newt = _state(["movies", "newt"])
    assert _synced(newt, ARR_SUBNET="172.29.61.0/24")["ARR_NEWT_SUBNET"] == "172.29.62.0/24"
    moved = _synced(newt, ARR_SUBNET="172.29.60.0/22", ARR_NEWT_SUBNET="172.29.61.0/24")
    assert moved["ARR_NEWT_SUBNET"] == "172.29.64.0/24"
    chosen = _synced(newt, ARR_NEWT_SUBNET="10.1.2.0/24")
    assert chosen["ARR_NEWT_IP"] == "10.1.2.254"
    last = _synced(newt, ARR_SUBNET="172.31.255.0/24")  # the next one would be public
    assert last["ARR_NEWT_SUBNET"] == "172.31.254.0/24"


def test_the_network_of_the_socket_proxy_stays_clear_of_the_others() -> None:
    env = _synced(_state(["movies", "autoheal"]))
    assert env == {
        "ARR_SOCKET_SUBNET": "172.29.62.0/24",
        "ARR_SOCKET_IP": "172.29.62.254",
        "ARR_SOCKET_GATEWAY": "172.29.62.1",
    }
    both = _synced(_state(["movies", "newt", "autoheal"]), ARR_NEWT_SUBNET="172.29.62.0/24")
    assert both["ARR_SOCKET_SUBNET"] == "172.29.63.0/24"  # somebody is there already
    moved = _synced(_state(["movies", "autoheal"]), ARR_SUBNET="172.29.62.0/24", **{
        "ARR_SOCKET_SUBNET": "172.29.62.0/24",
    })  # fmt: skip
    assert moved["ARR_SOCKET_SUBNET"] == "172.29.64.0/24"
    last = _synced(_state(["movies", "newt", "autoheal"]), ARR_SUBNET="172.31.255.0/24")
    assert last["ARR_NEWT_SUBNET"] == "172.31.254.0/24"
    assert last["ARR_SOCKET_SUBNET"] == "172.31.253.0/24"
    chosen = _synced(_state(["movies", "autoheal"]), ARR_SOCKET_SUBNET="10.1.2.0/24")
    assert chosen["ARR_SOCKET_IP"] == "10.1.2.254"


def test_an_own_proxy_works_without_a_domain_if_its_address_is_known() -> None:
    own = _state(["movies"], proxy_external=True)
    assert proxy.needs_domain(own, {}) and not proxy.needs_domain(own, {"ARR_PROXY_IP": "10.0.0.2"})
    assert proxy.needs_domain(_caddy_state(), {"ARR_PROXY_IP": "10.0.0.2"})
    assert not proxy.needs_domain(_state(["movies", "newt"], proxy_newt=True), {})


def test_a_whole_network_as_the_proxy_is_risky() -> None:
    own = _state(["movies", "filmarr"], proxy_external=True)
    env = {"ARR_DOMAIN": "media.example.com", "ARR_PROXY_IP": "192.168.1.0/24"}
    assert any("192.168.1.0/24" in text for text in proxy.warnings(own, env))
    assert proxy.warnings(own, {**env, "ARR_PROXY_IP": "192.168.1.5"}) == []


def test_only_audioarr_and_filmarr_are_told_whom_to_believe() -> None:
    text = compose.render(_caddy_state())
    assert text.count("FORWARDED_ALLOW_IPS") == 2
    assert 'ipv4_address: "${ARR_CADDY_IP:?' in text
