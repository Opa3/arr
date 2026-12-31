"""The installation folder: ``arr.json`` (what was chosen), ``.env`` (values and secrets),
``compose.yaml`` (generated), ``compose.custom.yaml`` (the person's own services)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from arrcli import envfile, gate
from arrcli.catalog import (
    CADDY,
    DEFAULT_TUNNEL,
    EVERYTHING,
    GLUETUN,
    NEWT,
    SERVICES,
    DockerAccess,
    Selection,
)
from arrcli.ui import UserError

DEFAULT_HOME = "/opt/arr"
HOME_POINTER = "/etc/arr/home"
"""``arr install`` writes the folder here when it is not the default, so later commands find it
without ``--home``. ``ARR_HOME_FILE`` names another file (tests)."""
STATE_VERSION = 2
"""2: AudioARR and Filmarr are packages of their own (before, ``audiobooks`` and ``movies``
brought them along)."""

# Order and headings of ``.env``.
ENV_SECTIONS = [
    ("Who owns the files, time zone, folders, network", [
        "PUID", "PGID", "TZ", "MEDIA_ROOT", "CONFIG_ROOT", "ARR_SUBNET"]),
    ("Versions that run (arr update brings the newest, arr update --audioarr X.Y.Z holds one)", [
        "AUDIOARR_VERSION", "FILMARR_VERSION"]),
    ("VPN (gluetun, https://github.com/qdm12/gluetun-wiki)", [
        "VPN_SERVICE_PROVIDER", "OPENVPN_USER", "OPENVPN_PASSWORD", "OPENVPN_KEY_PASSPHRASE",
        "OPENVPN_CUSTOM_CONFIG", "WIREGUARD_PRIVATE_KEY", "WIREGUARD_ADDRESSES",
        "WIREGUARD_PRESHARED_KEY", "WIREGUARD_PUBLIC_KEY", "WIREGUARD_ENDPOINT_IP",
        "WIREGUARD_ENDPOINT_PORT", "SERVER_COUNTRIES", "VPN_PORT_FORWARDING",
        "PORT_FORWARD_ONLY", "VPN_PROXY_PASSWORD"]),
    ("Web search for AudioARR", ["SEARXNG_SECRET"]),
    ("MyAnonamouse (Mousehole): addresses it answers to, login of its web page", [
        "MOUSEHOLE_ALLOWED_HOSTS", "MOUSEHOLE_AUTH_PASSWORD"]),
    ("Domain and reverse proxy (arr proxy): base name, certificates, e-mail for Let's Encrypt, "
     "address of a proxy of your own", [
        "ARR_DOMAIN", "ARR_PROXY_TLS", "ARR_PROXY_EMAIL", "ARR_PROXY_IP"]),
    ("Pangolin (Newt): address of your Pangolin, ID and secret of the site, network of Newt "
     "(arr newt)", [
        "PANGOLIN_ENDPOINT", "NEWT_ID", "NEWT_SECRET", "ARR_NEWT_SUBNET"]),
    ("Network of the socket proxy (arr docker)", ["ARR_SOCKET_SUBNET"]),
    ("Worked out by arr on every run, do not edit: whom the apps believe, fixed addresses", [
        "ARR_PROXY_TRUSTED", "ARR_CADDY_IP", "ARR_NEWT_IP", "ARR_SOCKET_IP",
        "ARR_SOCKET_GATEWAY"]),
    ("Backups (Backrest): the folder they go to, best on another drive or a NAS", [
        "BACKUP_ROOT"]),
    ("Tdarr: login of its web page (user admin), key of its interface", [
        "TDARR_PASSWORD", "TDARR_API_KEY"]),
    ("Recyclarr: login of its web page (user arr), key of its interface", [
        "RECYCLARR_PASSWORD", "RECYCLARR_KEY"]),
    ("Beszel agent: public key of the hub, and if the agent calls the hub its address, token", [
        "BESZEL_KEY", "BESZEL_HUB_URL", "BESZEL_TOKEN"]),
    ("Homarr: key that protects the logins it stores", ["HOMARR_SECRET_KEY"]),
    ("Watchtower: when it looks for new images (cron with seconds in front)", [
        "WATCHTOWER_SCHEDULE"]),
    ("Messages of a pair of servers (arr pair): address of an ntfy topic or a Discord webhook", [
        "ARR_NOTIFY_URL"]),
]  # fmt: skip

# Values that must not appear on a command line or in output: the words below in a name, plus
# a few names that hold a login without saying so.
SECRET_WORDS = ("KEY", "PASSWORD", "SECRET", "TOKEN")
SECRET_NAMES = {"OPENVPN_USER", "ARR_NOTIFY_URL"}
PUBLIC_NAMES = {"WIREGUARD_PUBLIC_KEY", "BESZEL_KEY"}
"""Names with KEY in them that are not secret: the public keys of a VPN server and of a Beszel
hub."""


def is_secret(name: str) -> bool:
    upper = name.upper()
    if upper in PUBLIC_NAMES:
        return False
    return upper in SECRET_NAMES or any(word in upper for word in SECRET_WORDS)


DEFAULT_SUBNET = "172.29.60.0/24"


@dataclass
class State:
    version: int = STATE_VERSION
    packages: List[str] = field(default_factory=list)
    services_on: List[str] = field(default_factory=list)
    services_off: List[str] = field(default_factory=list)
    vpn_type: str = "wireguard"
    """``wireguard`` or ``openvpn``: decides which variables the compose file passes on."""
    vpn_services: List[str] = field(default_factory=lambda: list(DEFAULT_TUNNEL))
    """Services that run inside the tunnel (only used while gluetun is on)."""
    vpn_all: bool = False
    """Everything that can runs in the tunnel, also what is added later; ``vpn_services`` is
    then not used."""
    vpn_port_forwarding: bool = False
    proxy_external: bool = False
    """The person runs a reverse proxy of their own; arr only says what to enter there. (With
    Caddy from arr this stays False: the package ``proxy`` says it.)"""
    proxy_newt: bool = False
    """Visitors come through Newt (Pangolin) and nothing else: the apps believe only its
    container."""
    proxy_services: List[str] = field(default_factory=list)
    """Services that are offered under their own name (``<service>.<domain>``)."""
    proxy_hosts: Dict[str, str] = field(default_factory=dict)
    """Names that differ from ``<service>.<domain>``."""
    proxy_waiting: List[str] = field(default_factory=list)
    """Offered services that nobody has set up yet (``firstrun.py``): Caddy keeps their names
    closed until then."""
    nas: Dict[str, str] = field(default_factory=dict)
    """The media folder is a NAS share (``arr nas``): ``protocol`` (nfs, smb or extern),
    ``source`` and ``mount``, never a login. While it is set, arr starts no container unless
    ``mount`` is really mounted (they would write into an empty local folder)."""
    newt_services: List[str] = field(default_factory=list)
    """Services that Newt may reach: they join the network ``arr_newt``, Newt is in nothing
    else."""
    docker_full: List[str] = field(default_factory=list)
    """Services that may ask Docker for everything instead of what ``catalog.py`` lists for them
    (``arr docker full``): a choice of the person, who gives them the server with it."""
    updater: bool = False
    """AudioARR and Filmarr may ask arr for their own update (``arr updater on``)."""
    fixed: List[str] = field(default_factory=list)
    """Apps (AudioARR, Filmarr) whose version the person has named: ``arr update`` leaves them
    there. All others follow the newest release."""
    gpu: str = ""
    """``intel``, ``amd`` or ``nvidia``: Jellyfin and Tdarr get the graphics card (``arr gpu``);
    empty: they convert on the processor."""

    def selection(self) -> Selection:
        return Selection(list(self.packages), list(self.services_on), list(self.services_off))

    def services(self) -> List[str]:
        return self.selection().services()

    def docker_access_of(self, name: str) -> Optional[DockerAccess]:
        """What a service may ask Docker. ``None``: nothing."""
        access = SERVICES[name].docker
        return EVERYTHING if access and name in self.docker_full else access

    def can_take_server(self, names: List[str]) -> List[str]:
        """Those of the services with which one can take over the server through Docker."""
        found = [(n, self.docker_access_of(n)) for n in names]
        return [n for n, access in found if access and access.owns_server]

    @property
    def vpn_enabled(self) -> bool:
        return GLUETUN in self.services()

    def tunnelled(self) -> List[str]:
        """The services that really run in the tunnel: chosen, installed, able to."""
        if not self.vpn_enabled:
            return []
        installed = self.services()
        chosen = installed if self.vpn_all else self.vpn_services
        return [n for n in chosen if n in installed and SERVICES[n].vpn_capable]

    def set_tunnel(self, names: List[str], everything: bool = False) -> None:
        """Choose what runs in the tunnel: the names, or everything that can."""
        self.vpn_all = everything
        if not everything:
            self.vpn_services = list(dict.fromkeys(names))

    def tunnel_add(self, names: List[str]) -> None:
        if self.vpn_all:
            return  # everything is in already
        self.vpn_services += [n for n in dict.fromkeys(names) if n not in self.vpn_services]

    def tunnel_remove(self, names: List[str]) -> None:
        if not names:
            return
        if self.vpn_all:  # from "everything" to "everything but these"
            self.vpn_services = self.tunnelled()
            self.vpn_all = False
        self.vpn_services = [n for n in self.vpn_services if n not in names]

    @property
    def newt(self) -> bool:
        return NEWT in self.services()

    def newt_reach(self) -> List[str]:
        """What Newt can really reach: installed, let in, with a web interface (none without
        Newt)."""
        if not self.newt:
            return []
        allowed = self.newt_services
        return [n for n in self.services() if n in allowed and SERVICES[n].published_port]

    def edge_through_gluetun(self) -> bool:
        """A service that Newt may reach runs in the tunnel: gluetun has to join ``arr_newt``,
        and with it Newt reaches everything else in the tunnel too (one address for all)."""
        return bool(set(self.newt_reach()) & set(self.tunnelled()))

    @property
    def proxy(self) -> str:
        """``caddy`` (arr runs it), ``external`` (the person's own proxy), ``newt`` (only
        Pangolin's Newt) or ``none``."""
        if CADDY in self.services():
            return "caddy"
        if self.proxy_external:
            return "external"
        return "newt" if self.proxy_newt and self.newt else "none"

    def exposed(self) -> List[str]:
        """The installed services that are offered under their own name (none without a proxy).
        Behind Newt these are the ones it may reach: ``arr newt allow`` decides, not a second
        list."""
        if self.proxy == "none":
            return []
        if self.proxy == "newt":
            return self.newt_reach()
        installed = self.services()
        return [n for n in installed if n in self.proxy_services and SERVICES[n].published_port]


def state_from(raw: Dict[str, Any]) -> State:
    """The content of ``arr.json``, brought up to date if an older arr wrote it."""
    state = State(**{k: v for k, v in raw.items() if k in State.__dataclass_fields__})
    if state.version < 2:  # an installation from before AudioARR and Filmarr were packages
        wanted = {"audiobooks": "audioarr", "movies": "filmarr", "series": "filmarr"}
        for package, app in wanted.items():
            if package in state.packages and app not in state.packages:
                state.packages.append(app)
        state.version = STATE_VERSION
    return state


def owner_of(env: Dict[str, str]) -> Tuple[int, int]:
    """The user the services run as, from ``.env``."""
    for key in ("PUID", "PGID"):
        if not env.get(key, "").isdigit():
            raise UserError(
                f"In .env fehlt {key} (eine Zahl: die Benutzer- oder Gruppen-ID, der die Dateien "
                f"gehören). Eintragen: arr config set {key} 1000"
            )
    return int(env["PUID"]), int(env["PGID"])


def config_folders(name: str, config_root: Path) -> List[Path]:
    """The folders below ``CONFIG_ROOT`` that this service gets."""
    svc = SERVICES[name]
    found = [config_root / (svc.config_host or name)] if svc.config_path else []
    if name == "audiobookshelf":
        found.append(config_root / "audiobookshelf" / "metadata")
    if name == "tdarr":
        found += [config_root / "tdarr" / "configs", config_root / "tdarr" / "logs"]
    if name == CADDY:  # its certificates; the Caddyfile next to them is written by arr
        found += [config_root / CADDY / "data", config_root / CADDY / "state"]
    return found


class Home:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.bringing_in = False
        """``arr pair`` writes here what the other server of the pair has. Nobody else may, while
        that one runs the services (``gate.py``): the next copy would undo it."""

    def _may_write(self) -> None:
        if not self.bringing_in:
            gate.require_open(self.path)

    @classmethod
    def locate(cls, override: str = "") -> Home:
        """``--home``, else ``$ARR_HOME``, else the folder ``arr install`` remembered, else
        ``/opt/arr``."""
        chosen = override or os.environ.get("ARR_HOME") or ""
        if not chosen:
            try:
                chosen = cls.pointer_file().read_text(encoding="utf-8").strip()
            except OSError:
                chosen = ""
        return cls(Path(chosen or DEFAULT_HOME))

    @staticmethod
    def pointer_file() -> Path:
        return Path(os.environ.get("ARR_HOME_FILE") or HOME_POINTER)

    def remember(self) -> str:
        """Write the pointer file if this is not the default folder. Returns "" or a warning."""
        if str(self.path) == DEFAULT_HOME:
            return ""
        pointer = self.pointer_file()
        try:
            pointer.parent.mkdir(parents=True, exist_ok=True)
            pointer.write_text(f"{self.path}\n", encoding="utf-8")
        except OSError as error:
            return (
                f"Der Ordner {self.path} ließ sich nicht in {pointer} merken ({error}). Ohne das "
                f"brauchen alle Befehle --home {self.path} oder ARR_HOME."
            )
        return ""

    def custom_services(self) -> List[str]:
        """Names of the services in ``compose.custom.yaml``: the keys below ``services:``. A
        small reader, as the tool has no YAML library."""
        try:
            lines = self.custom_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        names: List[str] = []
        inside = False
        indent = -1
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if not line.startswith((" ", "\t")):
                inside = stripped.split("#", 1)[0].strip() == "services:"
                indent = -1
                continue
            if not inside:
                continue
            width = len(line) - len(line.lstrip())
            if indent < 0:
                indent = width
            match = re.match(r"""^["']?([A-Za-z0-9][A-Za-z0-9_.-]*)["']?:\s*(#.*)?$""", stripped)
            if width == indent and match:
                names.append(match.group(1))
        return names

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
        return state_from(raw)

    def save_state(self, state: State) -> None:
        self._may_write()
        self.path.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(asdict(state), indent=2) + "\n", encoding="utf-8")

    # --- .env -----------------------------------------------------------------------------

    def env(self) -> Dict[str, str]:
        return envfile.read(self.env_file)

    def save_env(self, values: Dict[str, str]) -> None:
        before = envfile.read_raw(self.env_file)
        old = self.env()
        if {k for k in {*values, *old} if values.get(k) != old.get(k)} - set(gate.OWN):
            self._may_write()
        self.path.mkdir(parents=True, exist_ok=True)
        envfile.write(self.env_file, envfile.render(values, ENV_SECTIONS, before))

    # --- secrets arr created itself --------------------------------------------------------

    def secrets(self) -> Dict[str, Any]:
        try:
            return json.loads(self.secrets_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save_secrets(self, data: Dict[str, Any]) -> None:
        self._may_write()
        envfile.write(self.secrets_file, json.dumps(data, indent=2) + "\n")
