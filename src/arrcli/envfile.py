"""Reading and writing the ``.env`` file that docker compose reads next to ``compose.yaml``."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Tuple

_SPECIAL = set(" #$\"'\\`!&;|<>(){}[]*?~")


def quote(value: str) -> str:
    """A value the way compose's dotenv parser reads it back unchanged."""
    if not value or not any(ch in _SPECIAL for ch in value):
        return value
    if "'" not in value:
        return f"'{value}'"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


def unquote(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        out: List[str] = []
        chars = iter(raw[1:-1])
        for ch in chars:
            out.append(next(chars, "") if ch == "\\" else ch)
        return "".join(out)
    return raw.split(" #", 1)[0].strip()


def read(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        values[key.strip()] = unquote(raw)
    return values


def render(values: Dict[str, str], sections: List[Tuple[str, List[str]]]) -> str:
    """Write ``values`` in the order of ``sections``; keys nobody listed keep their place at the
    end under a heading of their own, so lines a person added by hand survive."""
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
            lines.append(f"{key}={quote(values[key])}")
            seen.add(key)
    rest = [k for k in values if k not in seen]
    if rest:
        lines += ["", "# Your own entries"]
        lines += [f"{k}={quote(values[k])}" for k in rest]
    return "\n".join(lines) + "\n"


def write(path: Path, text: str) -> None:
    """Write with mode 0600 from the first byte, so the secrets are never readable by others."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)  # left over from a crash: its mode would stay
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)
