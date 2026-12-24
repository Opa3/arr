"""Newt (Pangolin): what it may reach, as pure functions; the commands are in test_cli.py."""

from __future__ import annotations

from typing import List

import pytest

from arrcli import commands, compose, install, newt, proxy
from arrcli.config import State
from arrcli.ui import Console, UserError


def _state(packages: List[str], **kw: object) -> State:
    return State(packages=packages, **kw)  # type: ignore[arg-type]


def test_newt_reaches_nothing_without_newt() -> None:
    state = _state(["audiobooks", "audioarr"], newt_services=["audioarr"])
    assert state.newt_reach() == [] and newt.targets(state) == []


def test_newt_reaches_only_what_is_installed_and_let_in_and_has_a_web_interface() -> None:
    state = _state(
        ["audiobooks", "audioarr", "newt"],
        newt_services=["audioarr", "radarr", "newt", "searxng", "audiobookshelf"],
    )
    assert state.newt_reach() == ["audioarr", "audiobookshelf"]  # radarr is not installed


def test_by_default_newt_may_reach_the_services_for_people() -> None:
    state = _state(["audiobooks", "movies", "series", "requests", "audioarr", "filmarr", "newt"])
    assert newt.default_services(state) == [
        "audioarr", "filmarr", "audiobookshelf", "jellyfin", "seerr",
    ]  # fmt: skip


def test_a_target_has_the_port_inside_the_container_not_the_published_one() -> None:
    state = _state(["audiobooks", "newt"], newt_services=["audiobookshelf"])
    (target,) = newt.targets(state)
    assert target.url == "http://audiobookshelf:80" and target.public and not target.tunnel


def test_a_target_in_the_tunnel_is_reached_at_gluetun() -> None:
    state = _state(["audiobooks", "vpn", "newt"], newt_services=["qbittorrent", "audiobookshelf"])
    urls = {t.name: t.url for t in newt.targets(state)}
    assert urls == {
        "audiobookshelf": "http://audiobookshelf:80",
        "qbittorrent": "http://gluetun:8081",
    }
    assert state.edge_through_gluetun()


def test_the_warnings_name_admin_tools_and_the_tunnel() -> None:
    plain = _state(["audiobooks", "audioarr", "newt"], newt_services=["audioarr"])
    assert newt.warnings(plain) == []
    state = _state(["audiobooks", "vpn", "newt"], newt_services=["qbittorrent", "audiobookshelf"])
    texts = newt.warnings(state)
    assert len(texts) == 2
    assert "qBittorrent ist ein Verwaltungswerkzeug" in texts[0]
    assert "Audiobookshelf" not in texts[0] and "teilen sich eine Adresse" in texts[1]


def test_offer_new_only_lets_in_what_is_for_people_and_only_with_newt() -> None:
    state = _state(["audiobooks", "movies", "audioarr", "newt"])
    assert newt.offer_new(state, ["audioarr", "radarr", "jellyfin", "sonarr"]) == [
        "audioarr", "jellyfin",
    ]  # fmt: skip
    assert state.newt_services == ["audioarr", "jellyfin"]
    assert newt.offer_new(state, ["audioarr"]) == []  # not twice
    assert newt.offer_new(_state(["audiobooks"]), ["audiobookshelf"]) == []


def test_check_names() -> None:
    state = _state(["audiobooks", "newt"])
    assert newt.check_names(state, ["audiobookshelf", "qbittorrent"]) == [
        "audiobookshelf", "qbittorrent",
    ]  # fmt: skip
    for wrong in ("radarr", "nonsense", "newt", "gluetun"):
        with pytest.raises(UserError):
            newt.check_names(state, [wrong])


def test_not_reached_lists_what_could_be_let_in() -> None:
    state = _state(["audiobooks", "audioarr", "newt"], newt_services=["audioarr"])
    assert newt.not_reached(state) == ["audiobookshelf", "prowlarr", "qbittorrent"]


class Scripted(Console):
    """A console that answers the question of ``choose_many`` like a person at a terminal."""

    def __init__(self, picked: List[str]) -> None:
        super().__init__(assume_yes=False, interactive=True)
        self.picked = picked
        self.asked: List[str] = []

    def choose_many(self, question, options, defaults):  # type: ignore[no-untyped-def]
        self.asked.append(question)
        self.defaults = defaults
        self.options = [key for key, _title, _text in options]
        return self.picked


def test_the_install_question_offers_the_services_for_people_first() -> None:
    state = _state(["audiobooks", "movies", "audioarr", "newt"])
    console = Scripted(["jellyfin", "radarr"])
    newt.choose_services(console, state)
    assert console.defaults == ["audioarr", "audiobookshelf", "jellyfin"]
    assert "radarr" in console.options and "newt" not in console.options
    assert state.newt_services == ["jellyfin", "radarr"]


def test_without_a_terminal_newt_gets_the_default_and_an_option_wins() -> None:
    state = _state(["audiobooks", "audioarr", "newt"])
    newt.choose_services(Console(assume_yes=True), state)
    assert state.newt_services == ["audioarr", "audiobookshelf"]
    newt.choose_services(Console(assume_yes=True), state, "qbittorrent, prowlarr")
    assert state.newt_services == ["qbittorrent", "prowlarr"]


# --- the add-on notes ----------------------------------------------------------------------


def test_peer_url_by_where_both_services_run() -> None:
    plain = _state(["audiobooks", "qui"])
    assert commands.peer_url(plain, "qui", "qbittorrent") == "http://qbittorrent:8081"
    both = _state(["audiobooks", "qui", "vpn"], vpn_services=["qbittorrent", "qui"])
    assert commands.peer_url(both, "qui", "qbittorrent") == "http://localhost:8081"
    target_only = _state(["audiobooks", "qui", "vpn"])
    assert commands.peer_url(target_only, "qui", "qbittorrent") == "http://gluetun:8081"
    source_only = _state(["audiobooks", "qui", "vpn"], vpn_services=["qui"])
    assert commands.peer_url(source_only, "qui", "qbittorrent") == "http://qbittorrent:8081"


def test_notes_say_what_stays_to_do_by_hand() -> None:
    state = _state(
        ["audiobooks", "flaresolverr", "qui", "homarr", "dockhand", "beszel", "autoheal",
         "watchtower", "newt", "vpn"],
    )  # fmt: skip
    text = "\n".join(commands.notes_extras(state, "192.0.2.10"))
    assert "http://localhost:8191" in text  # Prowlarr and FlareSolverr are both in the tunnel
    assert "http://gluetun:8081" in text and "http://192.0.2.10:7476" in text
    assert "Konto" in text and "http://192.0.2.10:3000" in text and "arr docker full" in text
    assert "45876" in text and "04:17" in text and "Healthcheck" in text and "arr newt" in text


def test_notes_for_a_single_service_name_only_that_service() -> None:
    state = _state(["audiobooks", "homarr", "dockhand"])
    notes = commands.notes_extras(state, "192.0.2.10", ["homarr", "radarr"])
    assert len(notes) == 1 and notes[0].startswith("Homarr")
    assert commands.notes_extras(state, "192.0.2.10", []) == []


def test_flaresolverr_outside_the_tunnel_of_prowlarr_is_called_out() -> None:
    state = _state(["audiobooks", "flaresolverr", "vpn"], vpn_services=["prowlarr"])
    how, why = commands.notes_extras(state, "192.0.2.10", ["flaresolverr"])
    assert "http://flaresolverr:8191" in how  # gluetun finds the names in the Docker network
    assert "verschiedenen Adressen" in why and "arr vpn add flaresolverr" in why
    assert "arr vpn remove prowlarr" in why
    other = _state(["audiobooks", "flaresolverr", "vpn"], vpn_services=["flaresolverr"])
    how, why = commands.notes_extras(other, "192.0.2.10", ["flaresolverr"])
    assert "http://gluetun:8191" in how
    assert "arr vpn add prowlarr" in why and "arr vpn remove flaresolverr" in why


def test_qui_in_the_tunnel_gets_an_address_of_qbittorrent_outside() -> None:
    state = _state(["audiobooks", "qui", "vpn"], vpn_services=["qui"])
    (note,) = commands.notes_extras(state, "192.0.2.10", ["qui"])
    assert note.endswith("eintragen: http://qbittorrent:8081")


def test_flaresolverr_can_be_reached_by_the_other_containers_only() -> None:
    """It fetches any page for anybody who asks, without a login: no port on the server, no name
    behind a proxy, no target for Newt."""
    for packages in (["audiobooks", "flaresolverr", "newt"], ["audiobooks", "flaresolverr", "vpn"]):
        state = _state(packages)
        state.newt_services = state.proxy_services = ["flaresolverr", "audiobookshelf"]
        assert "8191" not in compose.render(state)
        assert 8191 not in commands._published_ports(state)
        assert "8191" not in "\n".join(commands._url_lines(state, "192.0.2.10"))
        assert "flaresolverr" not in state.newt_reach() + newt.not_reached(state)
        assert not proxy.exposable("flaresolverr")
    state = _state(["audiobooks", "flaresolverr", "newt"])
    with pytest.raises(UserError, match="keine Weboberfläche"):
        newt.check_names(state, ["flaresolverr"])


def test_the_beszel_agent_listens_on_the_host() -> None:
    assert commands.BESZEL_PORT in commands._published_ports(_state(["audiobooks", "beszel"]))
    assert commands.BESZEL_PORT not in commands._published_ports(_state(["audiobooks"]))


# --- settings ------------------------------------------------------------------------------


def test_a_setting_that_is_not_a_url_is_refused_and_a_url_loses_its_slash() -> None:
    from arrcli.catalog import all_settings

    endpoint = all_settings()["PANGOLIN_ENDPOINT"]
    for wrong in ("pangolin.example.com", "ftp://pangolin.example.com", "https://", "https://a b"):
        with pytest.raises(UserError):
            install.check_setting(endpoint, wrong)
    assert install.check_setting(endpoint, "https://pangolin.example.com/") == (
        "https://pangolin.example.com"
    )
    with pytest.raises(UserError):
        install.check_setting(endpoint, "https://pangolin.example.com\nNEWT_ID=x")
    assert install.check_known_setting("SOMETHING_ELSE", " as is ") == " as is "
