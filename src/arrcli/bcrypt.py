"""The bcrypt hash of a password that arr made up (Backrest keeps its logins that way).

Python has none, the ``crypt`` module is gone since 3.13, and an image to ask is not there yet when
arr writes the settings. So this is bcrypt itself (Provos and Mazières, "A Future-Adaptable
Password Scheme"), checked in the tests against the known hashes. Python is slow at it: the cost is
low, which is fine for a long random password and would not be for one that a person chose.
"""

from __future__ import annotations

import secrets
import struct
from typing import List, Tuple

COST = 6
_ALPHABET = "./ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_WORDS = 18 + 4 * 256
_MASK = 0xFFFFFFFF


def _pi() -> List[int]:
    """The first 32-bit words of the fraction of pi: what Blowfish starts with."""
    bits = _WORDS * 32
    one = 1 << (bits + 64)

    def arctan(x: int) -> int:
        """arctan(1/x)"""
        total = term = one // x
        n, sign = 3, -1
        while term:
            term //= x * x
            total += sign * (term // n)
            n, sign = n + 2, -sign
        return total

    fraction = (4 * (4 * arctan(5) - arctan(239)) - 3 * one) >> 64
    return list(struct.unpack(f">{_WORDS}I", fraction.to_bytes(bits // 8, "big")))


class _Blowfish:
    def __init__(self) -> None:
        words = _pi()
        self.p, self.s = words[:18], words[18:]

    def encrypt(self, left: int, right: int) -> Tuple[int, int]:
        p, s = self.p, self.s
        for i in range(0, 16, 2):
            left ^= p[i]
            f = (s[left >> 24] + s[256 + (left >> 16 & 255)]) ^ s[512 + (left >> 8 & 255)]
            right ^= (f + s[768 + (left & 255)]) & _MASK
            right ^= p[i + 1]
            f = (s[right >> 24] + s[256 + (right >> 16 & 255)]) ^ s[512 + (right >> 8 & 255)]
            left ^= (f + s[768 + (right & 255)]) & _MASK
        return right ^ p[17], left ^ p[16]

    def expand(self, key: List[int], salt: Tuple[int, ...] = (0, 0, 0, 0)) -> None:
        self.p = [word ^ key[i] for i, word in enumerate(self.p)]
        left = right = at = 0
        for box in (self.p, self.s):
            for i in range(0, len(box), 2):
                left, right = self.encrypt(left ^ salt[at], right ^ salt[at + 1])
                box[i], box[i + 1] = left, right
                at ^= 2


def _base64(data: bytes) -> str:
    """bcrypt's own: another alphabet than everybody else's, and no padding."""
    bits = "".join(f"{byte:08b}" for byte in data)
    return "".join(_ALPHABET[int(bits[i : i + 6].ljust(6, "0"), 2)] for i in range(0, len(bits), 6))


def digest(password: str, salt: bytes, cost: int = COST) -> str:
    """The hash with this salt (16 bytes): ``$2b$06$…``."""
    secret = password.encode("utf-8")[:72] + b"\0"
    key = list(struct.unpack(">18I", (secret * 72)[:72]))
    words = struct.unpack(">4I", salt)
    salted = [words[i % 4] for i in range(18)]
    cipher = _Blowfish()
    cipher.expand(key, words)
    for _ in range(1 << cost):
        cipher.expand(key)
        cipher.expand(salted)
    text = list(struct.unpack(">6I", b"OrpheanBeholderScryDoubt"))
    for i in range(0, 6, 2):
        for _ in range(64):
            text[i], text[i + 1] = cipher.encrypt(text[i], text[i + 1])
    return f"$2b${cost:02d}${_base64(salt)}{_base64(struct.pack('>6I', *text)[:23])}"


def hashed(password: str) -> str:
    return digest(password, secrets.token_bytes(16))
