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
        "at the end\\",
        "it's at the end\\",
        "\\n is not a line break",
        "two\nlines",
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


def test_a_backslash_at_the_end_does_not_swallow_the_quote() -> None:
    # compose reads 'abc\' as a value whose closing quote is missing (tried with 5.8.1)
    assert envfile.quote("a b\\") == '"a b\\\\"'
    before = {"KEY": "'a b\\'"}  # as arr wrote it before
    assert envfile.render({"KEY": "a b\\"}, [], before).endswith('KEY="a b\\\\"\n')


def test_escapes_between_double_quotes_are_those_of_compose() -> None:
    assert envfile.unquote(r'"a\nb\tc\"d\$e\\n"') == 'a\nb\tc"d$e\\n'
    assert envfile.unquote(r'"C:\dir"') == r"C:\dir"


def test_an_unchanged_line_keeps_its_text(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("ROOT=/srv\nMORE=${ROOT}/more  # mine\nOTHER=${ROOT}/x\n", encoding="utf-8")
    values = envfile.read(path)
    assert values["MORE"] == "${ROOT}/more"
    text = envfile.render(dict(values, OTHER="$new"), [], envfile.read_raw(path))
    assert "MORE=${ROOT}/more  # mine\n" in text and "OTHER='$new'\n" in text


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


def test_a_file_left_over_from_a_crash_is_replaced(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.write_text("mine")
    (tmp_path / ".env.tmp").symlink_to(victim)
    envfile.write(tmp_path / ".env", "A=1\n")
    assert victim.read_text() == "mine" and (tmp_path / ".env").read_text() == "A=1\n"


def test_missing_file_reads_as_empty(tmp_path: Path) -> None:
    assert envfile.read(tmp_path / "nope") == {}
