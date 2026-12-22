"""What a package change in the background tells the screen (progress.py) and the docker side that
feeds it (``Docker.compose`` with a sink)."""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path
from typing import Any, List

import pytest

from arrcli.config import Home, State
from arrcli.docker import Docker
from arrcli.progress import EVENT, Question, Run, TuiConsole
from arrcli.ui import UserError

# --- the lines of docker compose ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            " Image ghcr.io/seerr-team/seerr:latest Pulling",
            ("Image", "ghcr.io/seerr-team/seerr:latest", "Pulling"),
        ),
        (
            "Image lscr.io/linuxserver/sonarr:latest Pulled",
            ("Image", "lscr.io/linuxserver/sonarr:latest", "Pulled"),
        ),
        (" Container arr-sonarr  Started", ("Container", "arr-sonarr", "Started")),
        (" ⠿ Container sonarr  Healthy", ("Container", "sonarr", "Healthy")),
        (" ⠹ sonarr Pulled", ("", "sonarr", "Pulled")),  # older compose: no kind
        (" Network arr_network  Created", ("Network", "arr_network", "Created")),
    ],
)
def test_the_lines_of_compose_are_understood(line: str, expected: Any) -> None:
    found = EVENT.match(line)
    assert found is not None
    assert (found.group(1) or "", found.group(2), found.group(3)) == expected


@pytest.mark.parametrize(
    "line",
    [
        "[+] Running 3/3",
        " ⠹ 45b42c59be33 Already exists",
        " d736e67e6ac3 Pulling fs layer",
        "Error response from daemon: pull access denied",
        "",
    ],
)
def test_other_lines_are_only_log(line: str) -> None:
    assert EVENT.match(line) is None


def feed(run: Run, command: str, lines: List[str], ok: bool = True) -> None:
    run.begin([command, "x"])
    for text in lines:
        run.line(text)
    run.end(ok)


def test_pull_counts_images_and_up_counts_containers() -> None:
    run = Run()
    run.begin(["pull", "sonarr", "seerr"])
    run.line(" Image a:latest Pulling")
    run.line(" Image b:latest Pulling")
    run.line(" Image a:latest Pulled")
    pull = run.steps[-1]
    assert (pull.title, pull.total, pull.done, pull.state) == ("Images laden", 2, 1, "running")
    run.end(True)
    assert (pull.done, pull.state) == (2, "done")  # it went well: all of them are there
    run.begin(["up", "-d"])
    for line in (
        " Network arr_network Creating",  # not a service
        " Container sonarr Creating",
        " Container sonarr Created",  # created is not started
        " Container sonarr Starting",
        " Container seerr Running",  # already up
        " Container sonarr Started",
    ):
        run.line(line)
    up = run.steps[-1]
    assert (up.title, up.total, up.done) == ("Dienste starten", 2, 2)


def test_a_container_that_is_only_created_is_not_done() -> None:
    run = Run()
    run.begin(["up", "-d"])
    run.line(" Container sonarr Created")
    assert (run.steps[-1].total, run.steps[-1].done) == (1, 0)


def test_a_step_that_failed_keeps_its_count_and_the_next_one_starts_fresh() -> None:
    run = Run()
    feed(run, "pull", [" Image a Pulling", " Image b Pulling", " Image a Pulled"], ok=False)
    pull = run.steps[-1]
    assert (pull.state, pull.done, pull.total) == ("failed", 1, 2)
    run.begin(["up", "-d"])
    assert run.steps[-1].total == 0 and [s.title for s in run.steps] == [
        "Vorbereiten",
        "Images laden",
        "Dienste starten",
    ]


def test_a_command_without_a_title_gets_its_name_and_no_bar() -> None:
    run = Run()
    feed(run, "config", ["something"])
    assert run.steps[-1].title == "docker compose config" and run.steps[-1].total == 0


def test_every_line_of_docker_lands_in_the_log_without_colour_codes() -> None:
    run = Run()
    run.begin(["pull"])
    run.line("\x1b[1mImage a Pulled\x1b[0m")
    run.line("   ")
    assert run.lines == [("docker", "Image a Pulled")]


def test_finish_closes_the_last_step_and_logs_the_error() -> None:
    run = Run()
    run.begin(["up"])
    run.finish(False, "Port 80 ist belegt\nzweite Zeile")
    assert run.steps[-1].state == "failed" and run.finished
    assert run.lines == [("fail", "Port 80 ist belegt"), ("fail", "zweite Zeile")]
    ok = Run()
    ok.finish(True, "Fertig")
    assert ok.steps[-1].state == "done" and ok.lines == []


# --- questions ---------------------------------------------------------------------------------


def ask_in_thread(run: Run, question: Question) -> threading.Thread:
    outcome: List[Any] = []

    def work() -> None:
        try:
            outcome.append(run.ask(question))
        except UserError as error:
            outcome.append(error)

    thread = threading.Thread(target=work)
    thread.outcome = outcome  # type: ignore[attr-defined]
    thread.start()
    return thread


def wait_for_question(run: Run) -> Question:
    for _ in range(500):
        question = run.waiting()
        if question is not None:
            return question
        threading.Event().wait(0.01)
    raise AssertionError("the question never showed up")


def test_the_screen_answers_and_the_command_goes_on() -> None:
    run = Run()
    thread = ask_in_thread(run, Question("ask", "Domain"))
    question = wait_for_question(run)
    run.answer(question, "example.org")
    thread.join(5)
    assert thread.outcome == ["example.org"]  # type: ignore[attr-defined]
    assert run.waiting() is None


def test_cancelling_a_question_ends_the_command_with_an_error() -> None:
    run = Run()
    thread = ask_in_thread(run, Question("confirm", "Weiter?"))
    run.cancel(wait_for_question(run))
    thread.join(5)
    [outcome] = thread.outcome  # type: ignore[attr-defined]
    assert isinstance(outcome, UserError) and str(outcome) == "Abgebrochen."


def test_stopping_the_run_gives_up_a_waiting_question() -> None:
    run = Run()
    thread = ask_in_thread(run, Question("ask", "Domain"))
    wait_for_question(run)
    run.stop()
    thread.join(5)
    assert not thread.is_alive()
    [outcome] = thread.outcome  # type: ignore[attr-defined]
    assert isinstance(outcome, UserError)


def test_the_console_of_the_screen_logs_what_a_command_says() -> None:
    run = Run()
    console = TuiConsole(run)
    assert console.interactive and not console.assume_yes
    console.say("a\nb")
    console.head("Kopf")
    console.ok("gut")
    console.warn("hm")
    console.fail("schlecht")
    console.dim("leise")
    assert run.lines == [
        ("say", "a"), ("say", "b"), ("head", "Kopf"), ("ok", "gut"), ("warn", "hm"),
        ("fail", "schlecht"), ("dim", "leise"),
    ]  # fmt: skip


def test_the_console_asks_through_the_run_and_keeps_the_defaults() -> None:
    run = Run()
    console = TuiConsole(run)
    results: List[Any] = []

    def command() -> None:
        results.append(console.ask("Zertifikate", "auto"))
        results.append(console.ask("Token", secret=True))
        results.append(console.confirm("Sicher?", default=False))
        results.append(console.choose_many("Welche?", [("a", "A", "x"), ("b", "B", "y")], ["a"]))

    thread = threading.Thread(target=command)
    thread.start()
    seen: List[Question] = []
    for answer in ("  ", " geheim ", True, ["b"]):
        question = wait_for_question(run)
        seen.append(question)
        run.answer(question, answer)
        while run.question is question:  # the command takes the answer and asks the next
            threading.Event().wait(0.01)
    thread.join(5)
    assert results == ["auto", "geheim", True, ["b"]]
    assert [q.kind for q in seen] == ["ask", "ask", "confirm", "many"]
    assert seen[1].secret and seen[3].default == ["a"] and seen[3].options[0][1] == "A"


# --- Docker.compose with a sink ---------------------------------------------------------------


def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Docker:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "docker"
    script.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    home = Home(tmp_path / "arr")
    home.path.mkdir()
    return Docker(home)


def test_compose_with_a_sink_hands_over_every_line_stdout_and_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = fake_docker(
        tmp_path,
        monkeypatch,
        'echo " Image a:latest Pulling"; echo " Image a:latest Pulled" >&2; '
        'printf " Image b:latest Pulling\\r Image b:latest Pulled\\n"\n',
    )
    run = Run()
    streaming = docker.with_sink(run)
    assert streaming.home is docker.home and docker.sink is None
    assert streaming.compose("pull", "a", "b") == ""
    pull = run.steps[-1]
    assert (pull.title, pull.total, pull.done, pull.state) == ("Images laden", 2, 2, "done")
    assert [text for _kind, text in run.lines] == [
        " Image a:latest Pulling".rstrip(),
        " Image a:latest Pulled".rstrip(),
        " Image b:latest Pulling".rstrip(),
        " Image b:latest Pulled".rstrip(),
    ]


def test_compose_with_a_sink_reads_no_input_from_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = fake_docker(
        tmp_path, monkeypatch, 'if read x; then echo "got $x"; else echo eof; fi\n'
    )
    run = Run()
    docker.with_sink(run).compose("up", "-d")
    assert run.lines == [("docker", "eof")]


def test_a_failing_command_raises_with_its_last_lines_and_ends_the_step_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = fake_docker(
        tmp_path, monkeypatch, 'echo " Image a Pulling"; echo "pull access denied"; exit 3\n'
    )
    run = Run()
    with pytest.raises(UserError) as error:
        docker.with_sink(run).compose("pull", "a")
    assert "Code 3" in str(error.value) and "pull access denied" in str(error.value)
    assert run.steps[-1].state == "failed"
    # without a check the caller looks at the step itself
    docker.with_sink(Run()).compose("pull", "a", check=False)


def test_with_a_sink_nothing_starts_while_the_nas_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = fake_docker(tmp_path, monkeypatch, 'echo "docker $*" >> "$0.calls"\n')
    calls = tmp_path / "bin" / "docker.calls"
    share = str(tmp_path / "share")  # a plain folder: nothing is mounted there
    docker.home.save_state(State(nas={"protocol": "nfs", "source": "nas:/media", "mount": share}))
    run = Run()
    screen = docker.with_sink(run)
    for command in Docker.STARTING:
        for capture in (False, True):
            with pytest.raises(UserError, match="NAS ist nicht eingebunden"):
                screen.compose(command, "sonarr", capture=capture)
    assert not calls.exists() and run.lines == [] and [s.command for s in run.steps] == [""]
    screen.compose("pull", "sonarr")  # fetching images writes nothing into the media folder
    assert " pull sonarr" in calls.read_text(encoding="utf-8")


def test_capture_still_returns_the_output_even_with_a_sink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = fake_docker(tmp_path, monkeypatch, 'echo "sonarr"\n')
    run = Run()
    assert docker.with_sink(run).compose("ps", capture=True).strip() == "sonarr"
    assert run.lines == [] and len(run.steps) == 1  # nothing for the screen


def test_a_missing_docker_is_an_error_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Home(tmp_path / "arr")
    home.path.mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    with pytest.raises(UserError, match="ließ sich nicht starten"):
        Docker(home, Run()).compose("up")
