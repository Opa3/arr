"""Reading and writing the ``.env`` file that docker compose reads next to ``compose.yaml``."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_SPECIAL = set(" #$\"'\\`!&;|<>(){}[]*?~\n")
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "$": "$", "\\": "\\"}
"""What compose replaces between double quotes; a backslash before anything else stays."""


def quote(value: str) -> str:
    """A value the way compose's dotenv parser reads it back unchanged."""
    if not value or not any(ch in _SPECIAL for ch in value):
        return value
    if "'" not in value and "\n" not in value and not value.endswith("\\"):
        return f"'{value}'"  # a backslash before the last quote would belong to that quote
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return '"' + escaped.replace("\n", "\\n") + '"'


def unquote(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        out: List[str] = []
        chars = iter(raw[1:-1])
        for ch in chars:
            if ch == "\\":
                after = next(chars, "")
                ch = _ESCAPES.get(after, "\\" + after)
            out.append(ch)
        return "".join(out)
    return raw.split(" #", 1)[0].strip()


def read(path: Path) -> Dict[str, str]:
    return {key: unquote(raw) for key, raw in read_raw(path).items()}


def read_raw(path: Path) -> Dict[str, str]:
    """The text behind each ``KEY=``, as it is in the file."""
    return parse_raw(path.read_text(encoding="utf-8")) if path.exists() else {}


def parse(text: str) -> Dict[str, str]:
    return {key: unquote(raw) for key, raw in parse_raw(text).items()}


def parse_raw(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        values[key.strip()] = raw.strip()
    return values


def render(
    values: Dict[str, str],
    sections: List[Tuple[str, List[str]]],
    before: Optional[Dict[str, str]] = None,
) -> str:
    """Write ``values`` in the order of ``sections``; keys nobody listed keep their place at the
    end under a heading of their own, so lines a person added by hand survive. A value that did
    not change keeps the text it has in the file (``before``, from ``read_raw``): in
    ``X=${MEDIA_ROOT}/more`` compose fills in the other value, between quotes of arr it would
    not."""

    def line(key: str) -> str:
        raw = (before or {}).get(key)
        if raw is None or unquote(raw) != values[key] or raw.endswith("\\'"):  # see quote
            raw = quote(values[key])
        return f"{key}={raw}"

    lines: List[str] = [
        "# Written by arr. Change values here and run `arr config regenerate`; arr keeps",
        "# keys it does not know. Secrets live in this file: it is readable by its owner only.",
    ]
    seen = set()
    for heading, keys in sections:
        present = [k for k in keys if k in values]
        if not present:
            continue
        lines += ["", f"# {heading}"]
        for key in present:
            lines.append(line(key))
            seen.add(key)
    rest = [k for k in values if k not in seen]
    if rest:
        lines += ["", "# Your own entries"]
        lines += [line(k) for k in rest]
    return "\n".join(lines) + "\n"


def write(path: Path, text: str) -> None:
    """Write with mode 0600 from the first byte, so the secrets are never readable by others."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)  # left over from a crash: its mode would stay
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)
