"""The VPN providers gluetun knows and what each one needs to log in.

gluetun reads the login from environment variables, and which ones differ from provider to
provider: Mullvad wants a WireGuard key and an address, NordVPN a key *or* service credentials,
AirVPN a key plus a preshared key, a provider of your own a whole endpoint. This module is the one
list of that. ``arr install`` asks for exactly what the chosen provider needs, ``arr vpn`` shows it,
and ``prepare.vpn_missing`` checks it. The facts come from the gluetun wiki
(https://github.com/qdm12/gluetun-wiki/tree/main/setup/providers); a provider that is not in the
list still works, it is asked for the usual login (WireGuard key, or user and password).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

WIREGUARD = "wireguard"
OPENVPN = "openvpn"
CUSTOM = "custom"
CUSTOM_OVPN_NAME = "custom.ovpn"
"""Where arr puts the OpenVPN file of a provider of your own: ``<config>/gluetun/custom.ovpn``,
seen from inside the container as ``/gluetun/custom.ovpn``."""
CUSTOM_OVPN_IN_CONTAINER = f"/gluetun/{CUSTOM_OVPN_NAME}"

# Names of the older environment variables for the same values (``ARR_VPN_<NAME>`` works for all).
LEGACY_ENV = {
    "OPENVPN_USER": "ARR_VPN_USER",
    "OPENVPN_PASSWORD": "ARR_VPN_PASSWORD",
    "WIREGUARD_PRIVATE_KEY": "ARR_WIREGUARD_KEY",
    "WIREGUARD_ADDRESSES": "ARR_WIREGUARD_ADDRESSES",
}


@dataclass(frozen=True)
class Field:
    """One value of the login."""

    env: str
    """The gluetun variable, and the name in ``.env``."""
    label: str
    """What the question says."""
    hidden: bool = False
    """Typed without echo."""
    required: bool = True
    hint: str = ""
    """Where to find it; shown above the question."""
    default: str = ""
    kind: str = "text"
    """``file``: a file on this server that arr copies into the folder of gluetun."""

    @property
    def argument_envs(self) -> List[str]:
        """The environment variables that hand this value to ``arr install`` without a terminal:
        the older name where there is one, and ``ARR_VPN_<NAME>``."""
        names = [f"ARR_VPN_{self.env}"]
        if self.env in LEGACY_ENV:
            names.insert(0, LEGACY_ENV[self.env])
        return names

    @property
    def argument_env(self) -> str:
        return self.argument_envs[0]


@dataclass(frozen=True)
class Provider:
    key: str
    """The value of ``VPN_SERVICE_PROVIDER``."""
    title: str
    wireguard: Optional[Tuple[Field, ...]] = None
    """What WireGuard needs; ``None``: not supported."""
    openvpn: Optional[Tuple[Field, ...]] = None
    port_forwarding: bool = False
    """gluetun can ask the provider for an open port (``VPN_PORT_FORWARDING=on``)."""
    port_forward_only: bool = False
    """Port forwarding needs servers that offer it: ``PORT_FORWARD_ONLY=on`` picks only those."""
    note: str = ""
    aliases: Tuple[str, ...] = ()

    def types(self) -> List[str]:
        """The VPN types this provider supports, the better one first."""
        found = []
        if self.wireguard is not None:
            found.append(WIREGUARD)
        if self.openvpn is not None:
            found.append(OPENVPN)
        return found

    def fields(self, vpn_type: str) -> Tuple[Field, ...]:
        chosen = self.wireguard if vpn_type == WIREGUARD else self.openvpn
        return chosen or ()


# --- the values --------------------------------------------------------------------------------

WG_KEY = Field(
    "WIREGUARD_PRIVATE_KEY",
    "WireGuard Private Key",
    hidden=True,
    hint="32 Byte in Base64, steht als „PrivateKey“ in der Konfigurationsdatei des Anbieters.",
)
WG_ADDRESS = Field(
    "WIREGUARD_ADDRESSES",
    "WireGuard-Adresse, nur die IPv4 (zum Beispiel 10.64.222.21/32)",
    hint="Steht als „Address“ in der Konfigurationsdatei des Anbieters.",
)
WG_PRESHARED = Field(
    "WIREGUARD_PRESHARED_KEY",
    "WireGuard Preshared Key",
    hidden=True,
    hint="Steht als „PresharedKey“ in der Konfigurationsdatei des Anbieters.",
)
OVPN_USER = Field("OPENVPN_USER", "VPN-Benutzername")
OVPN_PASSWORD = Field("OPENVPN_PASSWORD", "VPN-Passwort", hidden=True)


def _user_password(user_hint: str = "") -> Tuple[Field, ...]:
    user = Field("OPENVPN_USER", "VPN-Benutzername", hint=user_hint)
    return (user, OVPN_PASSWORD)


_MANUAL = "Nicht das Konto-Login, sondern die Zugangsdaten für die manuelle Einrichtung."

PROVIDERS: Dict[str, Provider] = {
    p.key: p
    for p in (
        Provider(
            "protonvpn",
            "Proton VPN",
            wireguard=(
                Field(
                    "WIREGUARD_PRIVATE_KEY",
                    "WireGuard Private Key",
                    hidden=True,
                    hint="https://account.proton.me/u/0/vpn/WireGuard: Konfiguration erzeugen, "
                    "den Wert „PrivateKey“ kopieren. Für Port-Weiterleitung dort „NAT-PMP“ "
                    "einschalten.",
                ),
            ),
            openvpn=_user_password(
                "Der OpenVPN-Benutzername, nicht das Konto-Login "
                "(https://account.proton.me/u/0/vpn/OpenVpn)."
            ),
            port_forwarding=True,
            port_forward_only=True,
            aliases=("proton", "proton vpn"),
        ),
        Provider(
            "mullvad",
            "Mullvad",
            wireguard=(
                Field(
                    "WIREGUARD_PRIVATE_KEY",
                    "WireGuard Private Key",
                    hidden=True,
                    hint="https://mullvad.net/en/account/wireguard-config: Konfiguration "
                    "erzeugen und „PrivateKey“ kopieren (der Schlüssel auf der Seite „Devices“ "
                    "ist ein anderer).",
                ),
                Field(
                    "WIREGUARD_ADDRESSES",
                    "WireGuard-Adresse, nur die IPv4 (zum Beispiel 10.64.222.21/32)",
                    hint="Steht als „Address“ in derselben Konfigurationsdatei.",
                ),
            ),
            note="Mullvad hat OpenVPN abgeschaltet: nur WireGuard.",
        ),
        Provider(
            "nordvpn",
            "NordVPN",
            wireguard=(
                Field(
                    "WIREGUARD_PRIVATE_KEY",
                    "WireGuard Private Key",
                    hidden=True,
                    hint="Im NordVPN-Konto unter „Manuelle Einrichtung“ erzeugen.",
                ),
            ),
            openvpn=_user_password(
                "Die Service-Zugangsdaten (my.nordaccount.com, Manuelle Einrichtung), "
                "nicht E-Mail und Passwort."
            ),
            aliases=("nord",),
        ),
        Provider(
            "private internet access",
            "Private Internet Access (PIA)",
            openvpn=_user_password("Das Konto-Login von PIA (meist p1234567)."),
            port_forwarding=True,
            port_forward_only=True,
            note="gluetun kann bei PIA nur OpenVPN selbst; WireGuard geht über „custom“.",
            aliases=("pia", "private internet access (pia)", "privateinternetaccess"),
        ),
        Provider(
            "surfshark",
            "Surfshark",
            wireguard=(
                Field(
                    "WIREGUARD_PRIVATE_KEY",
                    "WireGuard Private Key",
                    hidden=True,
                    hint="Im Surfshark-Konto: VPN, Manuelle Einrichtung, Desktop oder Mobil, "
                    "WireGuard, „Neues Schlüsselpaar erzeugen“.",
                ),
                WG_ADDRESS,
            ),
            openvpn=_user_password("Surfshark: VPN, Manuelle Einrichtung, Zugangsdaten."),
        ),
        Provider(
            "windscribe",
            "Windscribe",
            wireguard=(WG_KEY, WG_ADDRESS, WG_PRESHARED),
            openvpn=_user_password(
                "Benutzername und Passwort stehen in einer erzeugten OpenVPN-Konfiguration "
                "(windscribe.com/getconfig/openvpn)."
            ),
            note="Bei „Build a Plan“ mit SERVER_REGIONS die Regionen nennen "
            "(arr config set SERVER_REGIONS Sweden,Italy).",
        ),
        Provider(
            "ivpn",
            "IVPN",
            wireguard=(WG_KEY, WG_ADDRESS),
            openvpn=(
                Field(
                    "OPENVPN_USER",
                    "Account-ID (i-… oder ivpn-…) oder E-Mail-Adresse",
                ),
                Field(
                    "OPENVPN_PASSWORD",
                    "Passwort (nur nötig, wenn oben nicht die Account-ID steht)",
                    hidden=True,
                    required=False,
                ),
            ),
        ),
        Provider(
            "airvpn",
            "AirVPN",
            wireguard=(
                WG_KEY,
                Field(
                    "WIREGUARD_PRESHARED_KEY",
                    "WireGuard Preshared Key",
                    hidden=True,
                    hint="Alle drei Werte erzeugt der Config Generator im AirVPN-Konto.",
                ),
                WG_ADDRESS,
            ),
            note="Nur WireGuard (OpenVPN braucht bei AirVPN Zertifikate).",
        ),
        Provider(
            "fastestvpn",
            "FastestVPN",
            wireguard=(WG_KEY, WG_ADDRESS),
            openvpn=_user_password(),
            note="Die WireGuard-Konfiguration gibt der Support von FastestVPN heraus.",
        ),
        Provider("expressvpn", "ExpressVPN", openvpn=_user_password(_MANUAL)),
        Provider("cyberghost", "CyberGhost", openvpn=_user_password(_MANUAL)),
        Provider("ipvanish", "IPVanish", openvpn=_user_password()),
        Provider("torguard", "TorGuard", openvpn=_user_password()),
        Provider("purevpn", "PureVPN", openvpn=_user_password(_MANUAL)),
        Provider(
            "perfect privacy",
            "Perfect Privacy",
            openvpn=_user_password(),
            port_forwarding=True,
            aliases=("perfectprivacy",),
        ),
        Provider(
            "privatevpn",
            "PrivateVPN",
            openvpn=_user_password(
                "Das Konto-Login von PrivateVPN, nicht das „Proxy login“ der Weboberfläche."
            ),
            port_forwarding=True,
        ),
        Provider("vyprvpn", "VyprVPN", openvpn=_user_password()),
        Provider("hidemyass", "HideMyAss", openvpn=_user_password(), aliases=("hma",)),
        Provider("privado", "Privado", openvpn=_user_password()),
        Provider("slickvpn", "SlickVPN", openvpn=_user_password()),
        Provider("giganews", "Giganews", openvpn=_user_password()),
        Provider(
            "vpn unlimited",
            "VPN Unlimited",
            openvpn=_user_password(),
            aliases=("vpnunlimited",),
        ),
        Provider(
            "vpnsecure",
            "VPNsecure",
            openvpn=(
                Field(
                    "OPENVPN_KEY_PASSPHRASE",
                    "Passwort des VPNsecure-Kontos",
                    hidden=True,
                ),
            ),
            aliases=("vpnsecure.me", "vpn secure"),
        ),
        Provider(
            CUSTOM,
            "Eigene Konfiguration (anderer Anbieter, eigener Server, FritzBox …)",
            wireguard=(
                Field(
                    "WIREGUARD_ENDPOINT_IP",
                    "IP-Adresse des Servers (keine Domain)",
                    hint="Aus der WireGuard-Konfiguration: der Teil vor dem Doppelpunkt bei "
                    "„Endpoint“.",
                ),
                Field(
                    "WIREGUARD_ENDPOINT_PORT",
                    "Port des Servers",
                    default="51820",
                ),
                Field(
                    "WIREGUARD_PUBLIC_KEY",
                    "Öffentlicher Schlüssel des Servers",
                    hint="In der Konfiguration unter [Peer] als „PublicKey“.",
                ),
                Field(
                    "WIREGUARD_PRIVATE_KEY",
                    "Dein privater Schlüssel",
                    hidden=True,
                    hint="In der Konfiguration unter [Interface] als „PrivateKey“.",
                ),
                Field("WIREGUARD_ADDRESSES", "Deine Adresse im VPN (zum Beispiel 10.64.222.21/32)"),
                Field(
                    "WIREGUARD_PRESHARED_KEY",
                    "Preshared Key (meist leer lassen)",
                    hidden=True,
                    required=False,
                ),
            ),
            openvpn=(
                Field(
                    "OPENVPN_CUSTOM_CONFIG",
                    "Pfad der .ovpn-Datei auf diesem Server",
                    hint="arr kopiert sie nach <Konfigurationsordner>/gluetun/custom.ovpn.",
                    default=CUSTOM_OVPN_IN_CONTAINER,
                    kind="file",
                ),
                Field(
                    "OPENVPN_USER",
                    "VPN-Benutzername (leer, wenn die Datei keinen verlangt)",
                    required=False,
                ),
                Field(
                    "OPENVPN_PASSWORD",
                    "VPN-Passwort (leer, wenn die Datei keines verlangt)",
                    hidden=True,
                    required=False,
                ),
            ),
            aliases=("eigene", "own"),
        ),
    )
}

# What a provider that is not in the list is asked for.
GENERIC_WIREGUARD: Tuple[Field, ...] = (
    WG_KEY,
    Field(
        "WIREGUARD_ADDRESSES",
        "WireGuard-Adresse (zum Beispiel 10.2.0.2/32; bei manchen Anbietern leer lassen)",
        required=False,
    ),
)
GENERIC_OPENVPN: Tuple[Field, ...] = (OVPN_USER, OVPN_PASSWORD)


def find(text: str) -> Optional[Provider]:
    """A provider by its gluetun name, its title or a short name; ``None`` if it is not listed."""
    wanted = " ".join(text.lower().split())
    squeezed = wanted.replace(" ", "")
    for provider in PROVIDERS.values():
        names = [provider.key, provider.title, *provider.aliases]
        for name in names:
            low = " ".join(name.lower().split())
            if wanted == low or squeezed == low.replace(" ", ""):
                return provider
    return None


def types_for(provider_key: str) -> List[str]:
    """The VPN types for a provider key; both for one that is not listed."""
    provider = find(provider_key) if provider_key else None
    return provider.types() if provider else [WIREGUARD, OPENVPN]


def fields_for(provider_key: str, vpn_type: str) -> Tuple[Field, ...]:
    """What to ask for with this provider and VPN type."""
    provider = find(provider_key) if provider_key else None
    if provider:
        return provider.fields(vpn_type)
    return GENERIC_WIREGUARD if vpn_type == WIREGUARD else GENERIC_OPENVPN


def all_field_names() -> List[str]:
    """Every variable that holds a login of some provider (to clear them when switching)."""
    names: List[str] = []
    for provider in PROVIDERS.values():
        for fields in (provider.wireguard, provider.openvpn):
            for field in fields or ():
                if field.env not in names:
                    names.append(field.env)
    return names


def argument_env_names(provider_key: str, vpn_type: str) -> List[str]:
    """The environment variables that hand the required values to ``arr install``."""
    return [f.argument_env for f in fields_for(provider_key, vpn_type) if f.required]
