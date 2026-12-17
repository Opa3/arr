from __future__ import annotations

import builtins
import getpass
import stat
from pathlib import Path
from typing import Dict, List

import pytest

from arrcli import compose, install, prepare, providers
from arrcli.config import Home, State, is_secret
from arrcli.context import Context
from arrcli.docker import Docker
from arrcli.ui import Console, UserError

# --- the catalog -------------------------------------------------------------------------------


def test_every_provider_offers_a_vpn_type_and_a_title() -> None:
    for provider in providers.PROVIDERS.values():
        assert provider.types(), provider.key
        assert provider.title
        assert provider.key == provider.key.lower()


def test_the_gluetun_names_are_the_keys() -> None:
    # These are the values gluetun accepts for VPN_SERVICE_PROVIDER (gluetun-wiki, setup/providers).
    for key in (
        "protonvpn",
        "mullvad",
        "nordvpn",
        "private internet access",
        "surfshark",
        "windscribe",
        "ivpn",
        "airvpn",
        "perfect privacy",
        "vpn unlimited",
        "vpnsecure",
        "custom",
    ):
        assert key in providers.PROVIDERS


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("protonvpn", "protonvpn"),
        ("Proton VPN", "protonvpn"),
        ("proton", "protonvpn"),
        ("PIA", "private internet access"),
        ("Private Internet Access", "private internet access"),
        ("privateinternetaccess", "private internet access"),
        ("nord", "nordvpn"),
        ("Perfect Privacy", "perfect privacy"),
        ("vpnunlimited", "vpn unlimited"),
        ("VPNsecure", "vpnsecure"),
        ("custom", "custom"),
        ("  Mullvad ", "mullvad"),
    ],
)
def test_providers_are_found_by_name_title_and_short_name(text: str, key: str) -> None:
    found = providers.find(text)
    assert found is not None and found.key == key


def test_an_unknown_provider_is_not_found_and_gets_the_usual_login() -> None:
    assert providers.find("somevpn") is None
    assert [f.env for f in providers.fields_for("somevpn", "wireguard")] == [
        "WIREGUARD_PRIVATE_KEY",
        "WIREGUARD_ADDRESSES",
    ]
    assert [f.env for f in providers.fields_for("somevpn", "openvpn")] == [
        "OPENVPN_USER",
        "OPENVPN_PASSWORD",
    ]
    assert providers.types_for("somevpn") == ["wireguard", "openvpn"]


def test_names_and_aliases_belong_to_one_provider() -> None:
    seen: Dict[str, str] = {}
    for provider in providers.PROVIDERS.values():
        for name in (provider.key, provider.title, *provider.aliases):
            squeezed = name.lower().replace(" ", "")
            assert seen.setdefault(squeezed, provider.key) == provider.key, name


@pytest.mark.parametrize(
    ("key", "vpn_type", "required"),
    [
        ("protonvpn", "wireguard", ["WIREGUARD_PRIVATE_KEY"]),
        ("protonvpn", "openvpn", ["OPENVPN_USER", "OPENVPN_PASSWORD"]),
        ("mullvad", "wireguard", ["WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES"]),
        ("nordvpn", "wireguard", ["WIREGUARD_PRIVATE_KEY"]),
        ("nordvpn", "openvpn", ["OPENVPN_USER", "OPENVPN_PASSWORD"]),
        ("private internet access", "openvpn", ["OPENVPN_USER", "OPENVPN_PASSWORD"]),
        ("surfshark", "wireguard", ["WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES"]),
        (
            "windscribe",
            "wireguard",
            ["WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES", "WIREGUARD_PRESHARED_KEY"],
        ),
        ("ivpn", "openvpn", ["OPENVPN_USER"]),  # the password only without an account ID
        (
            "airvpn",
            "wireguard",
            ["WIREGUARD_PRIVATE_KEY", "WIREGUARD_PRESHARED_KEY", "WIREGUARD_ADDRESSES"],
        ),
        ("vpnsecure", "openvpn", ["OPENVPN_KEY_PASSPHRASE"]),
        (
            "custom",
            "wireguard",
            [
                "WIREGUARD_ENDPOINT_IP",
                "WIREGUARD_ENDPOINT_PORT",
                "WIREGUARD_PUBLIC_KEY",
                "WIREGUARD_PRIVATE_KEY",
                "WIREGUARD_ADDRESSES",
            ],
        ),
        ("custom", "openvpn", ["OPENVPN_CUSTOM_CONFIG"]),
    ],
)
def test_what_each_provider_needs(key: str, vpn_type: str, required: List[str]) -> None:
    fields = providers.fields_for(key, vpn_type)
    assert [f.env for f in fields if f.required] == required


def test_providers_that_cannot_do_a_type_say_so() -> None:
    assert providers.types_for("mullvad") == ["wireguard"]  # Mullvad dropped OpenVPN in 2026
    assert providers.types_for("private internet access") == ["openvpn"]
    assert providers.types_for("expressvpn") == ["openvpn"]
    assert providers.types_for("airvpn") == ["wireguard"]
    assert providers.types_for("nordvpn") == ["wireguard", "openvpn"]


def test_port_forwarding_is_offered_where_gluetun_can_do_it() -> None:
    can = {p.key for p in providers.PROVIDERS.values() if p.port_forwarding}
    assert can == {"protonvpn", "private internet access", "perfect privacy", "privatevpn"}


def test_every_field_reaches_gluetun_and_hidden_means_secret() -> None:
    passed = (
        set(compose.OPENVPN_VARIABLES)
        | set(compose.WIREGUARD_VARIABLES)
        | {"WIREGUARD_PRIVATE_KEY"}
    )
    for provider in providers.PROVIDERS.values():
        for fields in (provider.wireguard, provider.openvpn):
            for field in fields or ():
                assert field.env in passed, f"{provider.key}: {field.env} is not in compose.yaml"
                if field.env != "OPENVPN_USER":  # a user name is asked for with echo
                    assert field.hidden == is_secret(field.env), field.env


def test_the_server_public_key_is_not_a_secret() -> None:
    assert not is_secret("WIREGUARD_PUBLIC_KEY")
    assert is_secret("WIREGUARD_PRIVATE_KEY") and is_secret("WIREGUARD_PRESHARED_KEY")
    assert is_secret("OPENVPN_KEY_PASSPHRASE") and is_secret("OPENVPN_PASSWORD")
    assert not is_secret("OPENVPN_CUSTOM_CONFIG")


# --- what prepare checks -----------------------------------------------------------------------


def _vpn(vpn_type: str = "wireguard") -> State:
    return State(packages=["audiobooks", "vpn"], vpn_type=vpn_type)


def test_vpn_missing_follows_the_provider() -> None:
    state = _vpn()
    assert prepare.vpn_missing(state, {"VPN_SERVICE_PROVIDER": "mullvad"}) == [
        "WIREGUARD_PRIVATE_KEY",
        "WIREGUARD_ADDRESSES",
    ]
    assert prepare.vpn_missing(
        state,
        {"VPN_SERVICE_PROVIDER": "mullvad", "WIREGUARD_PRIVATE_KEY": "k"},
    ) == ["WIREGUARD_ADDRESSES"]
    assert (
        prepare.vpn_missing(
            state, {"VPN_SERVICE_PROVIDER": "protonvpn", "WIREGUARD_PRIVATE_KEY": "k"}
        )
        == []
    )


def test_vpn_problem_names_a_type_the_provider_does_not_have() -> None:
    problem = prepare.vpn_problem(
        _vpn("openvpn"), {"VPN_SERVICE_PROVIDER": "mullvad", "OPENVPN_USER": "u"}
    )
    assert "Mullvad kennt kein openvpn" in problem and "arr vpn set --type wireguard" in problem
    assert prepare.vpn_problem(State(packages=["audiobooks"]), {}) == ""
    ok = {
        "VPN_SERVICE_PROVIDER": "mullvad",
        "WIREGUARD_PRIVATE_KEY": "k",
        "WIREGUARD_ADDRESSES": "a",
    }
    assert prepare.vpn_problem(_vpn(), ok) == ""
    assert "WIREGUARD_ADDRESSES" in prepare.vpn_problem(_vpn(), {**ok, "WIREGUARD_ADDRESSES": ""})


# --- asking ------------------------------------------------------------------------------------


@pytest.fixture
def quiet_ctx(tmp_path: Path) -> Context:
    home = Home(tmp_path / "arr")
    return Context(home, Console(assume_yes=True), Docker(home))


@pytest.fixture
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.startswith("ARR_VPN_") or name in ("ARR_WIREGUARD_KEY", "ARR_WIREGUARD_ADDRESSES"):
            monkeypatch.delenv(name)


def _env(tmp_path: Path) -> Dict[str, str]:
    return {"CONFIG_ROOT": str(tmp_path / "config")}


def test_ask_vpn_takes_what_the_provider_needs_from_the_environment(
    quiet_ctx: Context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_environment: None
) -> None:
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "key-from-env-1")
    monkeypatch.setenv("ARR_VPN_WIREGUARD_ADDRESSES", "10.64.0.2/32")  # the long name works too
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(quiet_ctx, state, env, "Mullvad", "")
    assert env["VPN_SERVICE_PROVIDER"] == "mullvad" and state.vpn_type == "wireguard"
    assert env["WIREGUARD_PRIVATE_KEY"] == "key-from-env-1"
    assert env["WIREGUARD_ADDRESSES"] == "10.64.0.2/32"
    assert env["VPN_PORT_FORWARDING"] == "off"


def test_ask_vpn_picks_the_only_type_a_provider_has(
    quiet_ctx: Context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_environment: None
) -> None:
    monkeypatch.setenv("ARR_VPN_USER", "p1234567")
    monkeypatch.setenv("ARR_VPN_PASSWORD", "pw-from-env-1")
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(quiet_ctx, state, env, "pia", "")
    assert state.vpn_type == "openvpn" and env["VPN_SERVICE_PROVIDER"] == "private internet access"
    assert env["OPENVPN_USER"] == "p1234567" and env["OPENVPN_PASSWORD"] == "pw-from-env-1"


def test_ask_vpn_refuses_a_type_the_provider_does_not_have(
    quiet_ctx: Context, tmp_path: Path, clean_environment: None
) -> None:
    with pytest.raises(UserError) as error:
        install.ask_vpn(quiet_ctx, _vpn(), _env(tmp_path), "mullvad", "openvpn")
    assert "kennt kein openvpn" in str(error.value) and "OpenVPN abgeschaltet" in str(error.value)


def test_ask_vpn_without_a_terminal_names_what_to_hand_over(
    quiet_ctx: Context, tmp_path: Path, clean_environment: None
) -> None:
    with pytest.raises(UserError) as error:
        install.ask_vpn(quiet_ctx, _vpn(), _env(tmp_path), "windscribe", "wireguard")
    text = str(error.value)
    assert "ARR_WIREGUARD_KEY" in text and "ARR_WIREGUARD_ADDRESSES" in text
    assert "ARR_VPN_WIREGUARD_PRESHARED_KEY" in text


def test_ask_vpn_without_a_provider_and_without_a_terminal_asks_for_the_flag(
    quiet_ctx: Context, tmp_path: Path, clean_environment: None
) -> None:
    with pytest.raises(UserError) as error:
        install.ask_vpn(quiet_ctx, _vpn(), _env(tmp_path), "", "")
    assert "--vpn-provider" in str(error.value)


def test_ask_vpn_does_not_write_empty_optional_values(
    quiet_ctx: Context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_environment: None
) -> None:
    monkeypatch.setenv("ARR_VPN_USER", "someone@example.com")
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(quiet_ctx, state, env, "ivpn", "openvpn")  # an account ID needs no password
    assert env["OPENVPN_USER"] == "someone@example.com" and "OPENVPN_PASSWORD" not in env


def test_custom_wireguard_asks_for_the_endpoint_and_defaults_the_port(
    quiet_ctx: Context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_environment: None
) -> None:
    for name, value in {
        "WIREGUARD_ENDPOINT_IP": "203.0.113.9",
        "WIREGUARD_PUBLIC_KEY": "server-public-key-1",
        "WIREGUARD_PRIVATE_KEY": "my-private-key-1",
        "WIREGUARD_ADDRESSES": "10.8.0.2/32",
    }.items():
        monkeypatch.setenv(f"ARR_VPN_{name}", value)
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(quiet_ctx, state, env, "custom", "wireguard")
    assert env["WIREGUARD_ENDPOINT_IP"] == "203.0.113.9"
    assert env["WIREGUARD_ENDPOINT_PORT"] == "51820"
    assert "WIREGUARD_PRESHARED_KEY" not in env


def test_custom_openvpn_copies_the_file_with_private_rights(
    quiet_ctx: Context, tmp_path: Path, clean_environment: None
) -> None:
    source = tmp_path / "my.ovpn"
    source.write_text("client\nremote vpn.example.net 1194\n", encoding="utf-8")
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(quiet_ctx, state, env, "custom", "openvpn", ovpn_file=str(source))
    target = tmp_path / "config" / "gluetun" / "custom.ovpn"
    assert target.read_text(encoding="utf-8") == source.read_text(encoding="utf-8")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert env["OPENVPN_CUSTOM_CONFIG"] == "/gluetun/custom.ovpn"
    assert "OPENVPN_USER" not in env  # optional: the file may carry its own login


def test_custom_openvpn_without_a_file_is_missing_it(
    quiet_ctx: Context, tmp_path: Path, clean_environment: None
) -> None:
    with pytest.raises(UserError) as error:
        install.ask_vpn(quiet_ctx, _vpn(), _env(tmp_path), "custom", "openvpn")
    assert "OPENVPN_CUSTOM_CONFIG" in str(error.value)
    with pytest.raises(UserError) as error:
        install.ask_vpn(
            quiet_ctx, _vpn(), _env(tmp_path), "custom", "openvpn", ovpn_file=str(tmp_path / "no")
        )
    assert "gibt es nicht" in str(error.value)


def test_switching_the_provider_drops_the_old_login(
    quiet_ctx: Context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_environment: None
) -> None:
    state = _vpn()
    env = {
        **_env(tmp_path),
        "VPN_SERVICE_PROVIDER": "protonvpn",
        "WIREGUARD_PRIVATE_KEY": "proton-key-1",
        "SERVER_COUNTRIES": "Germany",
    }
    with pytest.raises(UserError) as error:
        install.ask_vpn(quiet_ctx, state, env, "mullvad", "")
    assert "WIREGUARD_PRIVATE_KEY" in str(error.value)  # the Proton key is not reused
    assert env["SERVER_COUNTRIES"] == "Germany"  # what is not a login stays
    monkeypatch.setenv("ARR_WIREGUARD_KEY", "mullvad-key-1")
    monkeypatch.setenv("ARR_WIREGUARD_ADDRESSES", "10.64.0.2/32")
    install.ask_vpn(quiet_ctx, state, env, "mullvad", "")
    assert env["WIREGUARD_PRIVATE_KEY"] == "mullvad-key-1"


def test_the_same_provider_keeps_its_login(
    quiet_ctx: Context, tmp_path: Path, clean_environment: None
) -> None:
    env = {
        **_env(tmp_path),
        "VPN_SERVICE_PROVIDER": "mullvad",
        "WIREGUARD_PRIVATE_KEY": "kept-key-1",
        "WIREGUARD_ADDRESSES": "10.64.0.2/32",
    }
    install.ask_vpn(quiet_ctx, _vpn(), env, "Mullvad", "")
    assert env["WIREGUARD_PRIVATE_KEY"] == "kept-key-1"


# --- port forwarding ---------------------------------------------------------------------------


def test_proton_port_forwarding_picks_the_servers_and_marks_the_openvpn_user(
    quiet_ctx: Context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_environment: None
) -> None:
    monkeypatch.setenv("ARR_VPN_USER", "proton-openvpn-user")
    monkeypatch.setenv("ARR_VPN_PASSWORD", "proton-pw-1")
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(quiet_ctx, state, env, "protonvpn", "openvpn", port_forwarding="on")
    assert env["VPN_PORT_FORWARDING"] == "on" and env["PORT_FORWARD_ONLY"] == "on"
    assert env["OPENVPN_USER"] == "proton-openvpn-user+pmp"
    # switched off again: the marker and the filter go
    env["VPN_PORT_FORWARDING"] = "off"
    install.sync_port_forwarding(state, env)
    assert env["OPENVPN_USER"] == "proton-openvpn-user" and "PORT_FORWARD_ONLY" not in env


def test_port_forwarding_on_for_a_provider_without_it_is_only_a_warning(
    quiet_ctx: Context,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    clean_environment: None,
) -> None:
    monkeypatch.setenv("ARR_VPN_USER", "u")
    monkeypatch.setenv("ARR_VPN_PASSWORD", "p")
    env = _env(tmp_path)
    install.ask_vpn(quiet_ctx, _vpn(), env, "expressvpn", "", port_forwarding="on")
    assert "leitet bei expressvpn keine Ports weiter" in capsys.readouterr().out
    assert "PORT_FORWARD_ONLY" not in env


# --- asking with a terminal --------------------------------------------------------------------


class Typed:
    """Answers for ``input`` and ``getpass`` in the order they are asked."""

    def __init__(self, visible: List[str], hidden: List[str]) -> None:
        self.visible = list(visible)
        self.hidden = list(hidden)
        self.questions: List[str] = []

    def input(self, prompt: str = "") -> str:
        self.questions.append(prompt)
        return self.visible.pop(0)

    def getpass(self, prompt: str = "") -> str:
        self.questions.append(prompt)
        return self.hidden.pop(0)


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch):
    def make(visible: List[str], hidden: List[str]) -> Typed:
        typed = Typed(visible, hidden)
        monkeypatch.setattr(builtins, "input", typed.input)
        monkeypatch.setattr(getpass, "getpass", typed.getpass)
        return typed

    return make


def _terminal_ctx(tmp_path: Path) -> Context:
    home = Home(tmp_path / "arr")
    return Context(home, Console(interactive=True), Docker(home))


def test_the_provider_is_picked_by_number_and_only_its_values_are_asked(
    tmp_path: Path, terminal, clean_environment: None, capsys: pytest.CaptureFixture[str]
) -> None:
    number = list(providers.PROVIDERS).index("mullvad") + 1
    typed = terminal(visible=[str(number), "10.64.222.21/32"], hidden=["mullvad-private-key-1"])
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(_terminal_ctx(tmp_path), state, env, "", "")
    out = capsys.readouterr().out
    assert "Welcher VPN-Anbieter?" in out and "Mullvad" in out and "Proton VPN" in out
    assert env["VPN_SERVICE_PROVIDER"] == "mullvad"
    assert env["WIREGUARD_PRIVATE_KEY"] == "mullvad-private-key-1"
    assert env["WIREGUARD_ADDRESSES"] == "10.64.222.21/32"
    assert not typed.visible and not typed.hidden  # nothing else was asked
    assert "mullvad-private-key-1" not in out  # the key was typed without echo and not printed


def test_a_provider_with_two_types_asks_which_one(
    tmp_path: Path, terminal, clean_environment: None
) -> None:
    typed = terminal(visible=["nordvpn", "typo", "openvpn", "nord-service-user"], hidden=["pw-1"])
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(_terminal_ctx(tmp_path), state, env, "", "")
    assert state.vpn_type == "openvpn"
    assert env["OPENVPN_USER"] == "nord-service-user" and env["OPENVPN_PASSWORD"] == "pw-1"
    assert any("Verbindungsart" in question for question in typed.questions)


def test_a_provider_that_is_not_in_the_list_needs_a_yes(
    tmp_path: Path, terminal, clean_environment: None
) -> None:
    terminal(visible=["someVPN", "n", "mullvad", "10.0.0.2/32"], hidden=["k-1"])
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(_terminal_ctx(tmp_path), state, env, "", "")
    assert env["VPN_SERVICE_PROVIDER"] == "mullvad"  # "no" went back to the question


def test_port_forwarding_is_asked_where_it_exists(
    tmp_path: Path, terminal, clean_environment: None
) -> None:
    terminal(visible=["protonvpn", "wireguard", "j"], hidden=["proton-key-1"])
    state, env = _vpn(), _env(tmp_path)
    install.ask_vpn(_terminal_ctx(tmp_path), state, env, "", "")
    assert env["VPN_PORT_FORWARDING"] == "on" and env["PORT_FORWARD_ONLY"] == "on"
