"""The links between the services: Radarr, Sonarr, Prowlarr, download clients, Bazarr, Seerr,
FlareSolverr. Every service is a stand-in that speaks the real HTTP API on a local port."""

from __future__ import annotations

import json
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest

from arrcli.connect import links, overview, wire
from arrcli.connect.keys import discover

from fakes import FakeBazarr, FakeSabnzbd, FakeSeerr, FakeServarr, FakeServer

KEYS = {
    "radarr": "radarr-key-1",
    "sonarr": "sonarr-key-2",
    "radarr4k": "radarr4k-key-3",
    "sonarr4k": "sonarr4k-key-4",
    "prowlarr": "prowlarr-key-5",
    "sabnzbd": "sab-key-6",
    "bazarr": "bazarr-key-7",
    "seerr": "seerr-key-8",
}
PORTS = {"radarr": 7878, "sonarr": 8989, "radarr4k": 7878, "sonarr4k": 8989, "prowlarr": 9696}


class Stack:
    """The config folders and the stand-ins for a set of installed services."""

    def __init__(self, root: Path, installed: List[str], tunnelled: Optional[List[str]] = None):
        self.root = root
        self.installed = installed
        self.servers: Dict[str, FakeServer] = {}
        self.tunnelled = tunnelled or []
        self.stack = ExitStack()
        for name in installed:
            self._config(name)

    def _config(self, name: str) -> None:
        folder = self.root / name
        folder.mkdir(parents=True, exist_ok=True)
        if name in PORTS:
            text = f"<Config><ApiKey>{KEYS[name]}</ApiKey><Port>{PORTS[name]}</Port></Config>"
            (folder / "config.xml").write_text(text, encoding="utf-8")
        elif name == "sabnzbd":
            (folder / "sabnzbd.ini").write_text(f"[misc]\napi_key = {KEYS[name]}\nport = 8080\n")
        elif name == "bazarr":
            (folder / "config").mkdir(exist_ok=True)
            (folder / "config" / "config.yaml").write_text(
                f"auth:\n  apikey: {KEYS[name]}\ngeneral:\n  port: 6767\n"
            )
        elif name == "seerr":
            settings = {"main": {"apiKey": KEYS[name]}, "public": {"initialized": True}}
            (folder / "settings.json").write_text(json.dumps(settings))

    def start(self, name: str) -> FakeServer:
        if name in ("radarr", "radarr4k"):
            server: FakeServer = FakeServarr("radarr", KEYS[name])
        elif name in ("sonarr", "sonarr4k"):
            server = FakeServarr("sonarr", KEYS[name])
        elif name == "prowlarr":
            server = FakeServarr("prowlarr", KEYS[name])
        elif name == "bazarr":
            server = FakeBazarr(KEYS[name])
        elif name == "sabnzbd":
            server = FakeSabnzbd(KEYS[name])
        else:
            server = FakeSeerr(KEYS[name])
        self.stack.enter_context(server)
        self.servers[name] = server
        for other in self.servers.values():  # Radarr and Sonarr test their SABnzbd
            if isinstance(other, FakeServarr):
                found = self.servers.get("sabnzbd")
                other.sabnzbd = found if isinstance(found, FakeSabnzbd) else None
        return server

    def options(self, **kw: Any) -> wire.Options:
        base: Dict[str, Any] = dict(
            config_root=self.root,
            installed=self.installed,
            tunnelled=self.tunnelled,
            qbittorrent_user="arr",
            qbittorrent_password="qb-pass-1",
            host_ip="192.168.1.20",
            reach={name: server.url for name, server in self.servers.items()},
        )
        base.update(kw)
        return wire.Options(**base)

    def run(self, **kw: Any) -> wire.Report:
        options = self.options(**kw)
        names = [n for n in options.installed if n not in ("audioarr", "filmarr")]
        found = discover(options.config_root, names, options.dirs)
        report = wire.Report()
        links.run(options, found, report)
        return report

    def servarr(self, name: str) -> FakeServarr:
        server = self.servers[name]
        assert isinstance(server, FakeServarr)
        return server


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Any]:
    stacks: List[Stack] = []

    def build(installed: List[str], tunnelled: Optional[List[str]] = None) -> Stack:
        stack = Stack(tmp_path / "config", installed, tunnelled)
        stacks.append(stack)
        return stack

    yield build
    for stack in stacks:
        stack.stack.close()


def _states(report: wire.Report) -> Dict[str, str]:
    """``"qbittorrent→radarr": "done"`` for every line about a link."""
    return {f"{line.link[0]}→{line.link[1]}": line.state for line in report.lines if line.link}


def _texts(report: wire.Report) -> str:
    return "\n".join(line.text for line in report.lines)


def _fields(row: Dict[str, Any]) -> Dict[str, Any]:
    return {f["name"]: f["value"] for f in row["fields"]}


# --- the table ---------------------------------------------------------------------------------


def test_every_link_has_a_handler_or_belongs_to_the_apps() -> None:
    for link in links.all_links():
        assert link.kind in links.HANDLERS or link.kind == "app", link


def test_the_table_covers_what_the_apps_already_did() -> None:
    pairs = {(x.source, x.target) for x in links.all_links() if x.kind == "app"}
    assert ("radarr", "filmarr") in pairs and ("prowlarr", "audioarr") in pairs
    assert ("filmarr", "audioarr") in pairs and ("audioarr", "filmarr") in pairs


def test_filter_one_name_takes_every_link_it_is_part_of() -> None:
    options = wire.Options(config_root=Path("."), installed=[], names=["radarr"])
    assert options.wants("qbittorrent", "radarr")
    assert options.wants("radarr", "prowlarr")
    assert options.wants("", "radarr")
    assert not options.wants("qbittorrent", "sonarr")


def test_filter_two_names_takes_only_the_links_between_them() -> None:
    options = wire.Options(config_root=Path("."), installed=[], names=["qbittorrent", "radarr"])
    assert options.wants("qbittorrent", "radarr")
    assert not options.wants("qbittorrent", "sonarr")
    assert not options.wants("", "radarr")  # the root folder is not between the two


def test_filter_in_enters_one_service_only_into_the_other() -> None:
    options = wire.Options(
        config_root=Path("."), installed=[], names=["qbittorrent"], into=["radarr"]
    )
    assert options.wants("qbittorrent", "radarr")
    assert not options.wants("qbittorrent", "sonarr")
    assert not options.wants("sabnzbd", "radarr")
    everything_into = wire.Options(config_root=Path("."), installed=[], into=["prowlarr"])
    assert everything_into.wants("radarr", "prowlarr") and not everything_into.wants("a", "radarr")


# --- Radarr and Sonarr -------------------------------------------------------------------------


def test_download_clients_are_entered_with_their_category(make: Any) -> None:
    stack = make(["radarr", "sonarr", "qbittorrent", "sabnzbd"])
    stack.start("radarr"), stack.start("sonarr"), stack.start("sabnzbd")
    report = stack.run()
    assert not report.failed, _texts(report)
    rows = {r["implementation"]: r for r in stack.servarr("radarr").items["downloadclient"]}
    qb = _fields(rows["QBittorrent"])
    assert (qb["host"], qb["port"], qb["movieCategory"]) == ("qbittorrent", 8081, "radarr")
    assert (qb["username"], qb["password"]) == ("arr", "qb-pass-1")
    assert _fields(rows["Sabnzbd"])["apiKey"] == KEYS["sabnzbd"]
    assert _fields(rows["Sabnzbd"])["host"] == "sabnzbd"
    sonarr = {r["implementation"]: r for r in stack.servarr("sonarr").items["downloadclient"]}
    assert _fields(sonarr["QBittorrent"])["tvCategory"] == "tv-sonarr"
    assert rows["QBittorrent"]["name"] == "qBittorrent" and rows["QBittorrent"]["enable"] is True


def test_sabnzbd_gets_the_categories_radarr_and_sonarr_ask_for(make: Any) -> None:
    """SABnzbd only has its own ("movies", "tv", …), and Radarr refuses a client whose category
    does not exist."""
    stack = make(["radarr", "sonarr4k", "sabnzbd"])
    stack.start("radarr"), stack.start("sonarr4k")
    sab = stack.start("sabnzbd")
    assert isinstance(sab, FakeSabnzbd)
    sab.categories["sonarr4k"] = {"name": "sonarr4k", "dir": "eigener-ordner"}
    report = stack.run()
    assert not report.failed, _texts(report)
    assert sab.categories["radarr"]["dir"] == "radarr"
    assert sab.categories["sonarr4k"]["dir"] == "eigener-ordner"  # one that exists stays
    assert len(stack.servarr("radarr").items["downloadclient"]) == 1


def test_a_category_that_cannot_be_made_stops_the_client(make: Any) -> None:
    stack = make(["radarr", "sabnzbd"])
    stack.start("radarr")
    report = stack.run(
        reach={"radarr": stack.servers["radarr"].url, "sabnzbd": "http://127.0.0.1:9"}
    )
    assert _states(report)["sabnzbd→radarr"] == "blocked" and "Kategorie" in _texts(report)
    stack.start("sabnzbd").api_key = "another-key"  # type: ignore[attr-defined]
    report = stack.run()
    assert _states(report)["sabnzbd→radarr"] == "fail" and "API Key" in _texts(report)
    assert KEYS["sabnzbd"] not in _texts(report)
    assert stack.servarr("radarr").items["downloadclient"] == []


def test_a_service_in_the_vpn_is_entered_as_gluetun_with_its_port(make: Any) -> None:
    stack = make(["radarr", "qbittorrent", "radarr4k", "prowlarr"], ["qbittorrent", "radarr4k"])
    stack.start("radarr"), stack.start("radarr4k"), stack.start("prowlarr")
    report = stack.run()
    assert not report.failed, _texts(report)
    qb = _fields(stack.servarr("radarr").items["downloadclient"][0])
    assert (qb["host"], qb["port"]) == ("gluetun", 8081)
    # Radarr 4K shares gluetun's address with the others: its port inside is 7879, not 7878
    apps = {r["name"]: _fields(r) for r in stack.servarr("prowlarr").items["applications"]}
    assert apps["Radarr 4K"]["baseUrl"] == "http://gluetun:7879"
    assert apps["Radarr"]["baseUrl"] == "http://radarr:7878"
    four_k = _fields(stack.servarr("radarr4k").items["downloadclient"][0])
    assert four_k["movieCategory"] == "radarr4k"


def test_a_second_run_changes_nothing(make: Any) -> None:
    stack = make(["radarr", "sonarr", "prowlarr", "qbittorrent"])
    for name in ("radarr", "sonarr", "prowlarr"):
        stack.start(name)

    def posts() -> int:
        return sum(1 for s in stack.servers.values() for r in s.requests if r[0] == "POST")

    first = stack.run()
    assert "done" in _states(first).values() and posts() > 0
    made = posts()
    second = stack.run()
    assert set(_states(second).values()) <= {"already", "manual"}, _states(second)
    assert posts() == made


def test_a_service_that_moved_into_the_vpn_is_not_entered_a_second_time(make: Any) -> None:
    """Radarr was entered as radarr:7878; later it runs in the tunnel as gluetun:7878. What
    exists stays (with a note what it says now), and nothing is added beside it."""
    names = ["radarr", "prowlarr", "qbittorrent", "seerr"]
    stack = make(names)
    for name in ("radarr", "prowlarr", "seerr"):
        stack.start(name)
    assert not stack.run().failed
    stack.tunnelled = ["radarr", "qbittorrent"]
    report = stack.run()
    states = _states(report)
    assert states["radarr→prowlarr"] == "already" and states["radarr→seerr"] == "already"
    assert states["qbittorrent→radarr"] == "already"
    text = _texts(report)
    assert "dort steht http://radarr:7878, jetzt wäre es http://gluetun:7878" in text
    assert "dort steht radarr:7878, jetzt wäre es gluetun:7878" in text
    assert "dort steht qbittorrent:8081, jetzt wäre es localhost:8081" in text  # both in the tunnel
    assert len(stack.servarr("prowlarr").items["applications"]) == 1
    assert len(stack.servarr("radarr").items["downloadclient"]) == 1
    assert len(stack.servers["seerr"].servers["radarr"]) == 1  # type: ignore[attr-defined]


def test_bazarr_and_seerr_say_too_that_the_other_one_moved(make: Any) -> None:
    stack = make(["radarr", "bazarr", "jellyfin", "seerr"])
    stack.start("bazarr"), stack.start("seerr")
    assert "jetzt wäre es" not in _texts(stack.run()) + _texts(stack.run())
    stack.tunnelled = ["radarr", "jellyfin"]
    report = stack.run()
    states, text = _states(report), _texts(report)
    assert states["radarr→bazarr"] == "already" and states["jellyfin→seerr"] == "already"
    assert "Radarr ist schon eingetragen (dort steht radarr:7878, jetzt wäre es gluetun" in text
    assert "ist eingerichtet (dort steht jellyfin:8096, jetzt wäre es gluetun:8096" in text


def test_dry_run_creates_nothing(make: Any) -> None:
    stack = make(["radarr", "prowlarr", "qbittorrent"])
    stack.start("radarr"), stack.start("prowlarr")
    report = stack.run(dry_run=True)
    assert set(_states(report).values()) <= {"todo", "manual"}
    for server in stack.servers.values():
        assert not [r for r in server.requests if r[0] == "POST"]


def test_the_root_folder_is_set_and_an_existing_one_is_left_alone(make: Any) -> None:
    stack = make(["radarr", "sonarr"])
    radarr, sonarr = stack.start("radarr"), stack.start("sonarr")
    sonarr.items["rootfolder"].append({"id": 1, "path": "/mnt/serien"})
    report = stack.run()
    assert [f["path"] for f in radarr.items["rootfolder"]] == ["/data/movies"]
    assert [f["path"] for f in sonarr.items["rootfolder"]] == ["/mnt/serien"]
    assert _states(report)["→sonarr"] == "already"
    assert "/mnt/serien" in _texts(report)


def test_qbittorrent_without_a_login_is_skipped_with_the_reason(make: Any) -> None:
    stack = make(["radarr", "qbittorrent"])
    stack.start("radarr")
    report = stack.run(qbittorrent_user="", qbittorrent_password="")
    assert _states(report)["qbittorrent→radarr"] == "blocked"
    assert "Passwort" in _texts(report)
    assert stack.servarr("radarr").items["downloadclient"] == []


def test_a_refused_setting_says_why(make: Any) -> None:
    stack = make(["radarr", "qbittorrent"])
    stack.start("radarr").reachable = False  # type: ignore[attr-defined]
    report = stack.run()
    assert _states(report)["qbittorrent→radarr"] == "fail"
    assert report.failed and "Unable to connect to the service" in _texts(report)


def test_a_service_that_does_not_answer_stays_open_and_is_no_failure(make: Any) -> None:
    stack = make(["radarr", "sonarr"])
    stack.start("radarr")
    stack.options()  # sonarr is installed, but no stand-in runs for it
    report = stack.run(
        reach={"radarr": stack.servers["radarr"].url, "sonarr": "http://127.0.0.1:9"}
    )
    assert not report.failed
    assert _states(report)["→sonarr"] == "blocked"
    assert "Läuft der Dienst" in _texts(report)


def test_a_service_without_a_key_is_skipped(make: Any, tmp_path: Path) -> None:
    stack = make(["radarr", "prowlarr"])
    stack.start("radarr"), stack.start("prowlarr")
    (stack.root / "radarr" / "config.xml").write_text("<Config></Config>")
    report = stack.run()
    assert _states(report)["radarr→prowlarr"] == "blocked"
    assert stack.servarr("prowlarr").items["applications"] == []


# --- Prowlarr ----------------------------------------------------------------------------------


def test_prowlarr_gets_radarr_and_sonarr_with_both_addresses(make: Any) -> None:
    stack = make(["radarr", "sonarr", "prowlarr"])
    for name in ("radarr", "sonarr", "prowlarr"):
        stack.start(name)
    report = stack.run()
    assert not report.failed, _texts(report)
    apps = {r["implementation"]: r for r in stack.servarr("prowlarr").items["applications"]}
    radarr = _fields(apps["Radarr"])
    assert radarr["prowlarrUrl"] == "http://prowlarr:9696"
    assert radarr["baseUrl"] == "http://radarr:7878" and radarr["apiKey"] == KEYS["radarr"]
    assert radarr["syncCategories"] == [2000, 2010]  # what the schema says stays
    assert apps["Radarr"]["syncLevel"] == "fullSync"
    assert _fields(apps["Sonarr"])["baseUrl"] == "http://sonarr:8989"


def test_prowlarr_in_the_vpn_is_given_to_radarr_as_gluetun(make: Any) -> None:
    stack = make(["radarr", "prowlarr"], ["prowlarr"])
    stack.start("radarr"), stack.start("prowlarr")
    stack.run()
    app = _fields(stack.servarr("prowlarr").items["applications"][0])
    assert app["prowlarrUrl"] == "http://gluetun:9696"


def test_prowlarr_in_the_vpn_reaches_radarr_over_the_server_in_the_docker_network(
    make: Any,
) -> None:
    """An older gluetun does not know the names in the Docker network: Prowlarr gets the address of
    the server in arr's network and Radarr's published port."""
    stack = make(["radarr", "prowlarr"], ["prowlarr"])
    stack.start("radarr"), stack.start("prowlarr")
    report = stack.run(gateway="172.29.60.1")
    assert not report.failed, _texts(report)
    app = _fields(stack.servarr("prowlarr").items["applications"][0])
    assert app["baseUrl"] == "http://172.29.60.1:7878"  # Prowlarr to Radarr
    assert app["prowlarrUrl"] == "http://gluetun:9696"  # Radarr to Prowlarr


def test_two_services_in_the_vpn_find_each_other_on_localhost(make: Any) -> None:
    stack = make(["prowlarr", "flaresolverr", "radarr"], ["prowlarr", "flaresolverr", "radarr"])
    prowlarr = stack.start("prowlarr")
    stack.start("radarr")
    report = stack.run(gateway="172.29.60.1")
    assert not report.failed, _texts(report)
    assert _fields(prowlarr.items["indexerproxy"][0])["host"] == "http://localhost:8191/"
    app = _fields(prowlarr.items["applications"][0])
    assert app["baseUrl"] == "http://localhost:7878"  # both in the tunnel: one network
    assert app["prowlarrUrl"] == "http://localhost:9696"


def test_prowlarr_in_the_vpn_finds_flaresolverr_outside_by_its_name(make: Any) -> None:
    """FlareSolverr has no port on the server, so the address of the server leads nowhere."""
    stack = make(["prowlarr", "flaresolverr"], ["prowlarr"])
    prowlarr = stack.start("prowlarr")
    report = stack.run(gateway="172.29.60.1")
    assert not report.failed, _texts(report)
    entry = prowlarr.items["indexerproxy"][0]
    assert _fields(entry)["host"] == "http://flaresolverr:8191/"
    assert "dort steht" not in _texts(stack.run(gateway="172.29.60.1"))
    # An older arr had entered the port on the server, which is closed now: said, not changed.
    next(f for f in entry["fields"] if f["name"] == "host")["value"] = "http://172.29.60.1:8191/"
    text = _texts(stack.run(gateway="172.29.60.1"))
    assert "dort steht http://172.29.60.1:8191, jetzt wäre es http://flaresolverr:8191" in text


def test_the_table_of_addresses_says_what_has_no_port_on_the_server(make: Any) -> None:
    stack = make(["prowlarr", "flaresolverr"])
    rows = {title: (inner, server) for title, inner, server in overview.address_rows(
        stack.options(host_ip="192.168.1.10"), {}
    )}  # fmt: skip
    assert rows["Prowlarr"] == ("prowlarr:9696", "http://192.168.1.10:9696")
    assert rows["FlareSolverr"] == ("flaresolverr:8191", "(nur im Docker-Netz)")


def test_a_refused_entry_for_a_service_in_the_vpn_says_which_address_arr_took(make: Any) -> None:
    stack = make(["radarr", "prowlarr"], ["prowlarr"])
    options = stack.options(gateway="172.29.60.1")
    net = links.Net(options, {}, wire.Report())
    link = links.Link("radarr", "prowlarr", "Anwendung", "prowlarr_app")
    hint = net.tunnel_hint(link)
    assert "Prowlarr läuft im VPN" in hint and "http://172.29.60.1:7878" in hint
    assert "`arr connect radarr prowlarr --url radarr=http://radarr:7878`" in hint
    by_name = links.Net(replace(options, urls={"radarr": "http://radarr:7878"}), {}, wire.Report())
    assert by_name.tunnel_hint(link) == ""  # nothing else left to try
    outside = links.Link("radarr", "sonarr", "Anwendung", "prowlarr_app")
    assert net.tunnel_hint(outside) == ""


def test_the_address_notes_explain_the_vpn_only_when_there_is_one(make: Any) -> None:
    stack = make(["radarr", "prowlarr"], ["prowlarr"])
    notes = overview.address_notes(stack.options(gateway="172.29.60.1"))
    assert any("gluetun:<Port>" in n and "localhost:<Port>" in n for n in notes)
    assert any("172.29.60.1" in n for n in notes)
    assert overview.address_notes(make(["radarr"]).options()) == []


def test_flaresolverr_becomes_an_indexer_proxy_with_a_tag(make: Any) -> None:
    stack = make(["prowlarr", "flaresolverr"])
    prowlarr = stack.start("prowlarr")
    report = stack.run()
    assert not report.failed, _texts(report)
    proxy = prowlarr.items["indexerproxy"][0]
    assert _fields(proxy)["host"] == "http://flaresolverr:8191/"
    assert prowlarr.items["tag"] == [{"id": 1, "label": "flaresolverr"}]
    assert proxy["tags"] == [1]
    assert "Tag „flaresolverr“" in _texts(report)
    again = stack.run()
    assert _states(again)["flaresolverr→prowlarr"] == "already"
    assert len(prowlarr.items["tag"]) == 1


# --- Bazarr and Seerr --------------------------------------------------------------------------


def test_bazarr_is_given_radarr_and_sonarr(make: Any) -> None:
    stack = make(["radarr", "sonarr", "bazarr"])
    bazarr = stack.start("bazarr")
    assert isinstance(bazarr, FakeBazarr)
    report = stack.run()
    assert not report.failed, _texts(report)
    assert bazarr.settings["radarr"] == {
        "ip": "radarr", "port": "7878", "apikey": KEYS["radarr"], "base_url": "/", "ssl": False,
    }  # fmt: skip
    assert bazarr.settings["general"]["use_radarr"] is True
    assert bazarr.settings["sonarr"]["ip"] == "sonarr"
    assert _states(stack.run())["radarr→bazarr"] == "already"


def test_bazarr_knows_only_the_normal_radarr_and_sonarr(make: Any) -> None:
    stack = make(["radarr4k", "bazarr"])
    stack.start("bazarr")
    report = stack.run()
    assert "radarr4k→bazarr" not in _states(report)


def test_seerr_gets_the_servers_and_the_4k_one_is_marked(make: Any) -> None:
    stack = make(["radarr", "radarr4k", "sonarr", "seerr"])
    seerr = stack.start("seerr")
    assert isinstance(seerr, FakeSeerr)
    seerr.folders.append({"id": 3, "path": "/data/movies-4k"})
    report = stack.run()
    assert not report.failed, _texts(report)
    movies = {s["name"]: s for s in seerr.servers["radarr"]}
    assert movies["Radarr"]["hostname"] == "radarr" and movies["Radarr"]["is4k"] is False
    assert movies["Radarr"]["activeProfileName"] == "HD - 1080p"
    assert movies["Radarr"]["activeDirectory"] == "/data/movies"
    assert movies["Radarr 4K"]["is4k"] is True
    assert movies["Radarr 4K"]["activeProfileName"] == "Ultra-HD"
    assert movies["Radarr 4K"]["activeDirectory"] == "/data/movies-4k"
    assert movies["Radarr"]["apiKey"] == KEYS["radarr"]
    assert seerr.servers["sonarr"][0]["seriesType"] == "standard"
    assert _states(stack.run())["radarr→seerr"] == "already"


def test_seerr_needs_its_setup_first(make: Any) -> None:
    """A fresh Seerr has a key in its file already and refuses it: that is no failure."""
    stack = make(["radarr", "jellyfin", "seerr"])
    seerr = stack.start("seerr")
    assert isinstance(seerr, FakeSeerr)
    seerr.initialized = False
    fresh = {"main": {"apiKey": KEYS["seerr"]}, "public": {"initialized": False}}
    (stack.root / "seerr" / "settings.json").write_text(json.dumps(fresh))
    report = stack.run()
    assert not report.failed, _texts(report)
    assert _states(report)["radarr→seerr"] == "blocked"
    assert _states(report)["jellyfin→seerr"] == "manual"
    assert "Radarr → Seerr (Server): Seerr: noch nicht eingerichtet" in _texts(report)


def test_seerr_with_its_setup_done_needs_nobody_any_more(make: Any) -> None:
    stack = make(["radarr", "jellyfin", "seerr"])
    stack.start("seerr"), stack.start("radarr")
    assert _states(stack.run())["jellyfin→seerr"] == "already"


# --- choosing and showing ----------------------------------------------------------------------


def test_one_name_only_touches_its_links(make: Any) -> None:
    stack = make(["radarr", "sonarr", "prowlarr", "qbittorrent"])
    for name in ("radarr", "sonarr", "prowlarr"):
        stack.start(name)
    stack.run(names=["radarr"])
    assert stack.servarr("radarr").items["downloadclient"]
    assert stack.servarr("radarr").items["rootfolder"]
    assert [r["name"] for r in stack.servarr("prowlarr").items["applications"]] == ["Radarr"]
    assert stack.servarr("sonarr").items["downloadclient"] == []


def test_x_in_y_enters_only_that(make: Any) -> None:
    stack = make(["radarr", "sonarr", "prowlarr", "qbittorrent", "sabnzbd"])
    for name in ("radarr", "sonarr", "prowlarr"):
        stack.start(name)
    report = stack.run(names=["qbittorrent"], into=["radarr"])
    assert _states(report) == {"qbittorrent→radarr": "done"}
    assert [r["implementation"] for r in stack.servarr("radarr").items["downloadclient"]] == [
        "QBittorrent"
    ]
    assert stack.servarr("sonarr").items["downloadclient"] == []
    assert stack.servarr("prowlarr").items["applications"] == []


def test_the_list_shows_state_and_what_to_type_by_hand(make: Any) -> None:
    stack = make(["radarr", "prowlarr", "qbittorrent", "qui", "homarr"], ["qbittorrent"])
    stack.start("radarr"), stack.start("prowlarr")
    report = stack.run(dry_run=True)
    lines = overview.table(report)
    text = "\n".join(lines)
    assert "· qBittorrent → Radarr" in text and "Download-Client" in text
    assert "✎ qBittorrent → qui" in text
    assert "http://gluetun:8081" in text  # what to enter in qui: the address in the VPN
    assert "Homarr" in text and "http://radarr:7878" in text


def test_the_address_table_names_gluetun_for_the_vpn(make: Any) -> None:
    stack = make(["radarr", "qbittorrent", "radarr4k"], ["qbittorrent", "radarr4k"])
    options = stack.options()
    found = discover(stack.root, ["radarr", "radarr4k"], {})
    rows = {r[0]: r for r in overview.address_rows(options, found)}
    assert rows["Radarr"][1:] == ("radarr:7878", "http://192.168.1.20:7878")
    assert rows["qBittorrent"][1] == "gluetun:8081  (im VPN)"
    assert rows["Radarr 4K"][1] == "gluetun:7879  (im VPN)"
    assert rows["Radarr 4K"][2] == "http://192.168.1.20:7879"
    assert "gluetun:8081" in "\n".join(overview.address_table(list(rows.values())))
