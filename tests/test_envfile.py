from __future__ import annotations

import stat
from pathlib import Path

import pytest

from arrcli import envfile
from arrcli.config import ENV_SECTIONS


@pytest.mark.parametrize(
    "value",
    [
        "plain",
        "Europe/Berlin",
        "with space",
        "abc$def ghi",
        "it's",
        "both ' and \" and $",
        "back\\slash",
        "a#b",
        "",
    ],
)
def test_round_trip(tmp_path: Path, value: str) -> None:
    path = tmp_path / ".env"
    envfile.write(path, envfile.render({"KEY": value}, []))
    assert envfile.read(path) == {"KEY": value}


def test_dollar_is_never_expanded_by_compose() -> None:
    # Compose expands ${..} and $NAME in unquoted and double-quoted values.
    assert envfile.quote("abc$def") == "'abc$def'"
    assert envfile.quote("it's $x") == '"it\'s \\$x"'


def test_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    envfile.write(path, "A=1\n")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_sections_and_unknown_keys_survive() -> None:
    text = envfile.render(
        {"PUID": "1000", "TZ": "UTC", "MY_OWN": "keep me", "WIREGUARD_PRIVATE_KEY": "k"},
        ENV_SECTIONS,
    )
    assert text.index("PUID") < text.index("TZ") < text.index("WIREGUARD_PRIVATE_KEY")
    assert "# Your own entries" in text
    assert text.rstrip().endswith("MY_OWN='keep me'")


def test_read_ignores_comments_and_inline_comment(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# a comment\n\nA=1 # trailing\nB='x # y'\n", encoding="utf-8")
    assert envfile.read(path) == {"A": "1", "B": "x # y"}


def test_missing_file_reads_as_empty(tmp_path: Path) -> None:
    assert envfile.read(tmp_path / "nope") == {}
