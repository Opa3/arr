from __future__ import annotations

from typing import List

import pytest

from arrcli import monitor
from arrcli.monitor import Live, Monitor, Row, Usage
from arrcli.ui import UserError

PS = """\
audioarr|running|Up 3 hours (healthy)
radarr|running|Up 3 hours
searxng|running|Up 5 seconds (health: starting)
mousehole|running|Up 3 hours (unhealthy)
sabnzbd|exited|Exited (0) 2 hours ago
bazarr|restarting|Restarting (1) 4 seconds ago
jellyfin|paused|Up 2 minutes (Paused)
"""

STATS = """\
audioarr|0.31%|184.3MiB / 15.6GiB
radarr|12.50%|1.2GiB / 15.6GiB
qbittorrent|--|0B / 0B
broken line
"""


@pytest.mark.parametrize(
    ("text", "size"),
    [
        ("0B", 0),
        ("512B", 512),
        ("184.3MiB", int(184.3 * 1024**2)),
        ("1,5GiB", int(1.5 * 1024**3)),
        ("2kB", 2000),
        ("3KiB", 3072),
        ("1.2GB", int(1.2 * 1000**3)),
        ("12", 12),
    ],
)
def test_parse_size(text: str, size: int) -> None:
    assert monitor.parse_size(text) == size


@pytest.mark.parametrize("text", ["", "--", "lots", "5 parsecs"])
def test_parse_size_refuses_nonsense(text: str) -> None:
    assert monitor.parse_size(text) is None


def test_parse_percent() -> None:
    assert monitor.parse_percent("0.31%") == 0.31
    assert monitor.parse_percent(" 12,5 % ") == 12.5
    assert monitor.parse_percent("--") is None


def test_health_is_read_from_the_status_text() -> None:
    live = monitor.parse_ps(PS)
    assert live["audioarr"].health == "healthy"
    assert live["radarr"].health == ""
    assert live["searxng"].health == "starting"
    assert live["mousehole"].health == "unhealthy"
    # "healthy" and "health: starting" both begin with "health": that was once mistaken.
    assert live["audioarr"].health != "starting"


def test_describe_says_it_in_words() -> None:
    live = monitor.parse_ps(PS)
    said = {name: monitor.describe(item) for name, item in live.items()}
    assert said["audioarr"] == ("ok", "läuft")
    assert said["radarr"] == ("ok", "läuft")
    assert said["searxng"] == ("wait", "startet")
    assert said["mousehole"] == ("bad", "nicht gesund")
    assert said["sabnzbd"] == ("off", "gestoppt")
    assert said["bazarr"] == ("bad", "startet neu")
    assert said["jellyfin"] == ("off", "pausiert")
    assert monitor.describe(None) == ("missing", "nicht angelegt")


def test_parse_stats_skips_lines_it_cannot_read() -> None:
    usage = monitor.parse_stats(STATS)
    assert usage["audioarr"] == Usage(0.31, int(184.3 * 1024**2))
    assert usage["radarr"].cpu == 12.5
    assert usage["qbittorrent"] == Usage(None, 0)
    assert "broken line" not in usage


def test_parse_meminfo() -> None:
    text = "MemTotal:       16384000 kB\nMemFree:         1000 kB\n"
    assert monitor.parse_meminfo(text) == 16384000 * 1024
    assert monitor.parse_meminfo("nothing") == 0


def test_numbers_are_german_and_short() -> None:
    assert monitor.fmt_size(None) == monitor.NO_VALUE
    assert monitor.fmt_size(512 * 1024) == "512 KB"
    assert monitor.fmt_size(int(5.25 * 1024**2)) == "5,2 MB"
    assert monitor.fmt_size(184 * 1024**2) == "184 MB"
    assert monitor.fmt_size(int(1.25 * 1024**3)) == "1,2 GB"
    assert monitor.fmt_cpu(None) == monitor.NO_VALUE
    assert monitor.fmt_cpu(0.31) == "0,3 %"
    assert monitor.fmt_cpu(12.5) == "12 %"


def rows(*triples: tuple) -> List[Row]:
    return [Row(name, name.title(), kind, kind, cpu, mem, "") for name, kind, cpu, mem in triples]


def test_rows_of_a_stopped_container_carry_no_load() -> None:
    live = {"a": Live("exited", "Exited (0)"), "b": Live("running", "Up 1 hour")}
    usage = {"a": Usage(5.0, 100), "b": Usage(1.0, 200)}
    built = monitor.build_rows(["a", "b", "c"], {"b": "Bee"}, {}, {}, live, usage)
    assert [(r.name, r.kind, r.cpu, r.mem) for r in built] == [
        ("a", "off", None, None),
        ("b", "ok", 1.0, 200),
        ("c", "missing", None, None),
    ]
    assert built[1].title == "Bee" and built[0].title == "a"


def test_nothing_is_claimed_before_docker_has_answered() -> None:
    built = monitor.build_rows(["a"], {}, {}, {}, {}, {}, known=False)
    assert built[0].kind == "off" and built[0].label == "…"


def test_sorting_puts_the_hungry_first_and_the_stopped_last() -> None:
    data = rows(
        ("a", "off", None, None),
        ("b", "ok", 1.0, 100),
        ("c", "ok", 9.0, 50),
        ("d", "missing", None, None),
        ("e", "ok", 0.1, 300),
    )
    assert [r.name for r in monitor.sort_rows(data, "mem")] == ["e", "b", "c", "a", "d"]
    assert [r.name for r in monitor.sort_rows(data, "cpu")] == ["c", "b", "e", "a", "d"]
    assert [r.name for r in monitor.sort_rows(data, "order")] == ["a", "b", "c", "d", "e"]


def test_totals() -> None:
    data = rows(("a", "ok", 1.5, 100), ("b", "wait", 0.5, 50), ("c", "off", None, None))
    total = monitor.totals(data)
    assert (total.running, total.total, total.cpu, total.mem) == (2, 3, 2.0, 150)


class Asked:
    """A stand-in for ``Docker`` that answers with text, or fails."""

    def __init__(self) -> None:
        self.ps = PS
        self.stats = STATS
        self.fail = ""
        self.stats_asked = 0

    def ps_text(self) -> str:
        if self.fail:
            raise UserError(self.fail)
        return self.ps

    def stats_text(self) -> str:
        self.stats_asked += 1
        return self.stats


def test_monitor_keeps_what_it_knew_when_docker_stops_answering() -> None:
    docker = Asked()
    mon = Monitor(docker)
    assert mon.snapshot()[3] == 0.0  # nothing yet
    mon.poll_once()
    live, usage, error, seen = mon.snapshot()
    assert "audioarr" in live and usage["radarr"].cpu == 12.5 and not error and seen > 0
    docker.fail = "Docker: Cannot connect to the Docker daemon"
    mon.poll_once()
    live, usage, error, again = mon.snapshot()
    assert "audioarr" in live and error.startswith("Docker:") and again == seen


def test_monitor_does_not_ask_for_stats_when_nothing_runs() -> None:
    docker = Asked()
    docker.ps = "sabnzbd|exited|Exited (0) 2 hours ago\n"
    mon = Monitor(docker)
    mon.poll_once()
    assert docker.stats_asked == 0 and mon.snapshot()[1] == {}


def test_rows_know_whether_they_run_in_the_tunnel() -> None:
    rows = monitor.build_rows(
        ["radarr", "qbittorrent", "caddy"],
        {}, {}, {}, {}, {},
        tunnel={"radarr": "no", "qbittorrent": "yes"},
    )  # fmt: skip
    assert [row.tunnel for row in rows] == ["no", "yes", ""]
