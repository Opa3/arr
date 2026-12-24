"""The hash of the password for Backrest."""

from __future__ import annotations

import pytest

from arrcli import bcrypt


def _salt(text: str) -> bytes:
    """The other way round than ``bcrypt._base64``."""
    bits = "".join(f"{bcrypt._ALPHABET.index(ch):06b}" for ch in text)
    return bytes(int(bits[i : i + 8], 2) for i in range(0, 128, 8))


@pytest.mark.parametrize(
    ("password", "salt", "expected"),
    [  # known ones, from the tests of other implementations
        ("", "DCq7YPn5Rq63x1Lad4cll.", "TV4S6ytwfsfvkgY8jIucDrjc8deX1s."),
        ("a", "m0CrhHm10qJ3lXRY.5zDGO", "3rS2KdeeWLuGmsfGlMfOxih58VYVfxe"),
        ("abcdefghijklmnopqrstuvwxyz", ".rCVZVOThsIa97pEDOxvGu", "RRgzG64bvtJ0938xuqzv18d3ZpQhstC"),
    ],
)
def test_known_hashes(password: str, salt: str, expected: str) -> None:
    assert bcrypt.digest(password, _salt(salt), cost=6) == f"$2b$06${salt}{expected}"


def test_every_hash_has_a_salt_of_its_own() -> None:
    first, second = bcrypt.hashed("password"), bcrypt.hashed("password")
    assert first != second and len(first) == len(second) == 60
