"""The small program that arr runs in the shared folder of a pair: what it does on a NAS without
room, and when two servers want the same."""

from __future__ import annotations

import errno
import io
import os
from pathlib import Path

import pytest

from arrcli import pairbox
from arrcli.pair import LEASE, WISH, Box, BoxError, NoBox


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def full(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A new file can be made, but nothing fits into it. There is room for what was there before."""
    old = {file.name for file in folder.iterdir()}
    (folder / LEASE).write_bytes(b"old lease")
    real = os.fsync

    def fsync(handle: int) -> None:
        name = Path(os.readlink(f"/proc/self/fd/{handle}")).name
        if name not in {*old, LEASE}:
            os.truncate(handle, 0)
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        real(handle)

    monkeypatch.setattr(pairbox.os, "fsync", fsync)
    return folder


def text(data: bytes) -> str:
    return str(pairbox.encode(data))


def test_only_one_can_be_first(folder: Path) -> None:
    step = {"name": "claim-000002", "data": text(b"one"), "then": {LEASE: text(b"mine")}}
    assert pairbox.exchange({"create": step})["created"]
    step = {"name": "claim-000002", "data": text(b"two"), "then": {LEASE: text(b"theirs")}}
    assert not pairbox.exchange({"create": step})["created"]
    assert (folder / LEASE).read_bytes() == b"mine"


def test_a_marker_that_changed_meanwhile_is_left_alone(folder: Path) -> None:
    (folder / LEASE).write_bytes(b"theirs")
    swap = {"name": LEASE, "expect": text(b"mine"), "data": text(b"mine too")}
    answer = pairbox.exchange({"swap": swap})
    assert not answer["swapped"] and answer["found"] == text(b"theirs")
    assert (folder / LEASE).read_bytes() == b"theirs"


def test_on_a_full_nas_the_marker_goes_on(full: Path) -> None:
    swap = {"name": LEASE, "expect": text(b"old lease"), "data": text(b"new")}
    assert pairbox.exchange({"swap": swap})["swapped"]
    assert (full / LEASE).read_bytes() == b"new"
    assert [file.name for file in full.iterdir()] == [LEASE]


def test_on_a_full_nas_the_other_server_can_take_over(full: Path) -> None:
    step = {"name": "claim-000002", "data": text(b"two"), "then": {LEASE: text(b"two has it")}}
    assert pairbox.exchange({"create": step})["created"]
    assert (full / LEASE).read_bytes() == b"two has it"
    assert not pairbox.exchange({"create": step})["created"]


def test_on_a_full_nas_there_is_no_room_for_more(full: Path) -> None:
    with pytest.raises(OSError, match="No space") as caught:
        pairbox.exchange({"write": {WISH: text(b"please")}})
    assert pairbox.no_room(caught.value) and not (full / WISH).exists()


def test_what_the_person_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    box = Box(tmp_path / "pair")
    with pytest.raises(NoBox, match="Ist das NAS eingebunden"):
        box.exchange(list=True)
    box.make()
    monkeypatch.setattr("arrcli.pair.helper", lambda *_: (pairbox.FULL, b"", "[Errno 28] No space"))
    with pytest.raises(BoxError, match="kein Platz mehr"):
        box.put("pack-000001-0", io.BytesIO(b"x"), 1)


def test_only_names_never_paths(folder: Path) -> None:
    with pytest.raises(ValueError, match="not a name"):
        pairbox.exchange({"write": {"../outside": text(b"x")}})
