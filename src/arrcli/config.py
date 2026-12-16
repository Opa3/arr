"""The installation folder: ``arr.json`` (what was chosen), ``.env`` (values and secrets),
``compose.yaml`` (generated), ``compose.custom.yaml`` (the person's own services)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List

from arrcli import envfile
from arrcli.catalog import GLUETUN, Selection
from arrcli.ui import UserError

DEFAULT_HOME = "/opt/arr"
STATE_VERSION = 1

# Order and headings of ``.env``.
ENV_SECTIONS = [
    ("Who owns the files, time zone, folders, network", [
        "PUID", "PGID", "TZ", "MEDIA_ROOT", "CONFIG_ROOT", "ARR_SUBNET"]),
    ("Versions of the apps (arr update --audioarr X.Y.Z --filmarr X.Y.Z)", [
        "AUDIOARR_VERSION", "FILMARR_VERSION"]),
    ("VPN (gluetun, https://github.com/qdm12/gluetun-wiki)", [
        "VPN_SERVICE_PROVIDER", "VPN_TYPE", "OPENVPN_USER", "OPENVPN_PASSWORD",
        "WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES", "SERVER_COUNTRIES",
        "VPN_PORT_FORWARDING"]),
    ("Web search for AudioARR", ["SEARXNG_SECRET"]),
]  # fmt: skip

DEFAULT_SUBNET = "172.29.60.0/24"


@dataclass
class State:
    version: int = STATE_VERSION
    packages: List[str] = field(default_factory=list)
    services_on: List[str] = field(default_factory=list)
    services_off: List[str] = field(default_factory=list)
    vpn_type: str = "wireguard"
    """``wireguard`` or ``openvpn``: decides which variables the compose file passes on."""
    vpn_services: List[str] = field(default_factory=lambda: ["qbittorrent", "prowlarr"])
    """Services that run inside the tunnel (only used while gluetun is on)."""
    vpn_port_forwarding: bool = False

    def selection(self) -> Selection:
        return Selection(list(self.packages), list(self.services_on), list(self.services_off))

    def services(self) -> List[str]:
        return self.selection().services()

    @property
    def vpn_enabled(self) -> bool:
        return GLUETUN in self.services()

    def tunnelled(self) -> List[str]:
        """The services that really run in the tunnel: chosen, installed, able to."""
        if not self.vpn_enabled:
            return []
        from arrcli.catalog import SERVICES

        installed = self.services()
        return [n for n in self.vpn_services if n in installed and SERVICES[n].vpn_capable]


class Home:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @classmethod
    def locate(cls, override: str = "") -> Home:
        return cls(Path(override or os.environ.get("ARR_HOME") or DEFAULT_HOME))

    @property
    def compose_file(self) -> Path:
        return self.path / "compose.yaml"

    @property
    def custom_file(self) -> Path:
        return self.path / "compose.custom.yaml"

    @property
    def env_file(self) -> Path:
        return self.path / ".env"

    @property
    def state_file(self) -> Path:
        return self.path / "arr.json"

    @property
    def secrets_file(self) -> Path:
        return self.path / ".arr-secrets.json"

    @property
    def config_root(self) -> Path:
        return Path(self.env().get("CONFIG_ROOT") or self.path / "config")

    def installed(self) -> bool:
        return self.state_file.exists()

    def require_installed(self) -> None:
        if not self.installed():
            raise UserError(
                f"In {self.path} ist arr nicht eingerichtet. Mit `arr install` anfangen "
                "(oder mit --home / ARR_HOME den richtigen Ordner nennen)."
            )

    # --- state ----------------------------------------------------------------------------

    def load_state(self) -> State:
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return State()
        except json.JSONDecodeError as error:
            raise UserError(f"{self.state_file} ist kein gültiges JSON: {error}") from None
        known = {k: v for k, v in raw.items() if k in State.__dataclass_fields__}
        return State(**known)

    def save_state(self, state: State) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(asdict(state), indent=2) + "\n", encoding="utf-8")

    # --- .env -----------------------------------------------------------------------------

    def env(self) -> Dict[str, str]:
        return envfile.read(self.env_file)

    def save_env(self, values: Dict[str, str]) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        envfile.write(self.env_file, envfile.render(values, ENV_SECTIONS))

    # --- secrets arr created itself --------------------------------------------------------

    def secrets(self) -> Dict[str, Any]:
        try:
            return json.loads(self.secrets_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save_secrets(self, data: Dict[str, Any]) -> None:
        envfile.write(self.secrets_file, json.dumps(data, indent=2) + "\n")
