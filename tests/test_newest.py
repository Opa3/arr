"""AudioARR and Filmarr follow their newest release: a new one needs nothing new in arr."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Iterator, List

import pytest

from arrcli import safeupdate, updater, versions
from arrcli.catalog import SERVICES
from arrcli.cli import main
from arrcli.config import Home
from arrcli.docker import Docker

from fakes import FakeServer, Reply

COMMON = ["--puid", "1000", "--pgid", "1000", "--tz", "Europe/Berlin"]
REAL_IMAGE_ABSENT = Docker.image_absent


class GitHub(FakeServer):
    def __init__(self) -> None:
        super().__init__()
        self.published = {"AudioARR": ["1.2.0", "1.10.0"], "Filmarr": ["2.0.0"]}
        self.down = False

    def handle(self, method: str, path: str, headers: Any, body: Any) -> Reply:
        if self.down:
            return 503, {"message": "no"}, {}
        repo = path.split("/")[3]
        return 200, [{"tag_name": f"v{v}"} for v in self.published[repo]], {}


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    with GitHub() as server:
        monkeypatch.setenv("ARR_GITHUB_API", server.url)
        yield server


@pytest.fixture
def pulled(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """A Docker that does nothing: every app starts and is well."""
    seen: List[str] = []

    def pull(self: Docker, image: str) -> str:
        seen.append(image)
        return ""

    def image(self: Docker, name: str) -> str:
        svc = SERVICES[name]
        return svc.image_at(self.home.env()[svc.version_env])

    monkeypatch.setattr(Docker, "problems", staticmethod(lambda: []))
    monkeypatch.setattr(Docker, "compose", lambda self, *a, **more: "")
    monkeypatch.setattr(Docker, "validate", lambda self: None)
    monkeypatch.setattr(Docker, "pull", pull)
    monkeypatch.setattr(Docker, "pull_denied", lambda self, image: False)
    monkeypatch.setattr(Docker, "service_image", image)
    monkeypatch.setattr(Docker, "running", lambda self: self.home.load_state().services())
    monkeypatch.setattr(Docker, "running_services", lambda self: self.home.load_state().services())
    monkeypatch.setattr(Docker, "restarts", lambda self, name: 0)
    monkeypatch.setattr(Docker, "container_state", lambda self, name: ("running", "healthy"))
    monkeypatch.setattr(safeupdate, "STEP", 0)
    return seen


def arr(home: Home, *args: str) -> int:
    return main(["--home", str(home.path), *args])


def install(home: Home, packages: str = "audiobooks,audioarr") -> int:
    media = str(home.path.parent / "media")
    return arr(
        home, "-y", "install", "--packages", packages, "--no-start", "--media-dir", media, *COMMON
    )


def version(home: Home) -> str:
    return home.env()["AUDIOARR_VERSION"]


def released(github: GitHub, number: str) -> None:
    github.published["AudioARR"].append(number)


def test_a_new_installation_takes_the_newest_release(
    home: Home, github: GitHub, pulled: List[str]
) -> None:
    assert install(home, "audiobooks,movies,audioarr,filmarr") == 0
    assert (version(home), home.env()["FILMARR_VERSION"]) == ("1.10.0", "2.0.0")
    assert home.load_state().fixed == []


def test_an_app_that_is_added_takes_the_newest_release(
    home: Home, github: GitHub, pulled: List[str]
) -> None:
    assert install(home, "audiobooks,movies") == 0
    assert "AUDIOARR_VERSION" not in home.env()
    assert arr(home, "-y", "add", "audioarr") == 0
    assert version(home) == "1.10.0"


def test_without_github_it_still_installs(
    home: Home, github: GitHub, pulled: List[str], capsys: pytest.CaptureFixture[str]
) -> None:
    github.down = True
    assert install(home) == 0
    assert version(home) == versions.FALLBACK["audioarr"]
    assert "arr update audioarr" in capsys.readouterr().out


def test_a_release_without_its_image_yet_is_not_taken(
    home: Home, github: GitHub, pulled: List[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Docker, "image_absent", lambda self, image: image.endswith(":1.10.0"))
    assert install(home) == 0
    assert version(home) == "1.2.0"


def test_update_brings_the_newest_release_with_a_copy(
    home: Home, github: GitHub, pulled: List[str]
) -> None:
    assert install(home) == 0
    released(github, "1.11.0")
    assert arr(home, "-y", "update") == 0
    assert version(home) == "1.11.0"
    assert "ghcr.io/opa3/audioarr:1.11.0" in pulled
    (copy,) = safeupdate.backups(home, "audioarr")
    assert copy.name.endswith("-1.10.0")


def test_a_named_version_stays(home: Home, github: GitHub, pulled: List[str]) -> None:
    assert install(home) == 0
    assert arr(home, "-y", "update", "--audioarr", "1.2.0") == 0
    assert home.load_state().fixed == ["audioarr"]
    released(github, "1.11.0")
    assert arr(home, "-y", "update") == 0
    assert version(home) == "1.2.0"


def test_asking_for_the_app_follows_the_newest_again(
    home: Home, github: GitHub, pulled: List[str]
) -> None:
    assert install(home) == 0
    assert arr(home, "-y", "update", "--audioarr", "1.2.0") == 0
    assert arr(home, "-y", "update", "audioarr") == 0
    assert version(home) == "1.10.0"
    assert home.load_state().fixed == []


def test_a_named_newer_version_of_one_app_stays(
    home: Home, github: GitHub, pulled: List[str]
) -> None:
    assert install(home) == 0
    released(github, "1.11.0")
    released(github, "1.12.0")
    assert arr(home, "-y", "update", "audioarr", "--audioarr", "1.11.0") == 0
    assert arr(home, "-y", "update") == 0
    assert version(home) == "1.11.0"


def test_config_set_holds_a_version_and_unset_lets_go(
    home: Home, github: GitHub, pulled: List[str]
) -> None:
    assert install(home) == 0
    assert arr(home, "config", "set", "AUDIOARR_VERSION", "1.10.0") == 0  # the one that runs
    assert home.load_state().fixed == ["audioarr"]
    assert arr(home, "config", "unset", "AUDIOARR_VERSION") == 0
    assert home.load_state().fixed == []


def test_the_button_in_the_app_lets_go(
    home: Home, github: GitHub, pulled: List[str], ctx: Any
) -> None:
    assert install(home) == 0
    state = home.load_state()
    state.fixed, state.updater = ["audioarr"], True
    home.save_state(state)
    released(github, "1.11.0")
    box = updater.inbox(home, "audioarr")
    box.mkdir(parents=True)
    request = '{"protocol": 1, "id": "request-1", "action": "update", "version": "1.11.0"}'
    (box / updater.REQUEST).write_text(request, encoding="utf-8")
    (job,) = updater.run(ctx)
    assert (job.state, version(home)) == ("done", "1.11.0")
    assert home.load_state().fixed == []


@pytest.mark.parametrize("broken", ["github", "image"])
def test_plain_update_goes_on_when_there_is_nothing_to_be_had(
    home: Home,
    github: GitHub,
    pulled: List[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    broken: str,
) -> None:
    assert install(home) == 0
    released(github, "1.11.0")
    if broken == "github":
        github.down = True
    else:
        monkeypatch.setattr(Docker, "pull", lambda self, image: "manifest unknown")
    assert arr(home, "-y", "update") == 0
    assert version(home) == "1.10.0"
    assert "AudioARR bleibt auf 1.10.0" in capsys.readouterr().out
    assert arr(home, "-y", "update", "audioarr") == 1  # asked for by name: that did not work


@pytest.mark.parametrize(
    "code, said, absent",
    [
        (0, "", False),
        (1, "manifest unknown", True),
        (1, "no such manifest: example", True),
        (1, "unauthorized", False),
        (1, "dial tcp: no route to host", False),
    ],
)
def test_only_the_registry_says_that_an_image_is_absent(
    home: Home, monkeypatch: pytest.MonkeyPatch, code: int, said: str, absent: bool
) -> None:
    def docker(*args: Any, **kwargs: Any) -> Any:
        return subprocess.CompletedProcess(args, code, "", said)

    monkeypatch.setattr(subprocess, "run", docker)
    assert REAL_IMAGE_ABSENT(Docker(Home(Path("/nowhere"))), "example:1.0.0") is absent
