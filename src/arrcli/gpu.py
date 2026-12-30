"""The graphics card (or the one in the processor) that Jellyfin and Tdarr convert video with.

arr finds out which one the server has and, once a person says so (``arr gpu on``), hands it to
those containers. It installs no driver: the driver belongs to the server.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import List

DEV = Path("/dev")
DRM = Path("/sys/class/drm")

# In the order arr prefers them: a card of its own, then the one in the processor.
TITLES = {"nvidia": "NVIDIA", "intel": "Intel", "amd": "AMD"}
KINDS = tuple(TITLES)
_MAKERS = {"0x8086": "intel", "0x1002": "amd"}
_NVIDIA_TOOLKIT = ("nvidia-ctk", "nvidia-container-runtime-hook")
MANUAL = "docs/grafikkarte.md"


def _render_devices() -> List[tuple]:
    """``(kind, device)`` of every Intel and AMD render device."""
    found = []
    for node in sorted((DEV / "dri").glob("renderD*")):
        try:
            maker = (DRM / node.name / "device" / "vendor").read_text(encoding="ascii").strip()
        except OSError:
            continue
        if maker in _MAKERS:
            found.append((_MAKERS[maker], node))
    return found


def detect() -> List[str]:
    """The kinds of graphics this server has, the preferred one first. An NVIDIA card counts
    only with NVIDIA's own driver, which the containers need."""
    have = {kind for kind, _node in _render_devices()}
    if (DEV / "nvidia0").exists():
        have.add("nvidia")
    return [kind for kind in KINDS if kind in have]


def best(found: List[str]) -> str:
    return found[0] if found else ""


def for_this_server(kind: str) -> str:
    """The card for a setup that used ``kind`` on another server: the same if this one can hand
    it over, else what this one has, else none."""
    if not kind or not problem(kind):
        return kind
    return next((other for other in detect() if not problem(other)), "")


def device(kind: str) -> str:
    """The render device of an Intel or AMD card, as a container sees it."""
    nodes = [node for made_by, node in _render_devices() if made_by == kind]
    return str(nodes[0]) if nodes else "/dev/dri/renderD128"


def problem(kind: str) -> str:
    """Why this server cannot hand such a card to a container; empty if it can."""
    if kind not in detect():
        if kind == "nvidia":
            return (
                "Kein Treiber von NVIDIA zu sehen (/dev/nvidia0 fehlt). Er gehört auf den "
                f"Server, und in eine VM muss die Karte durchgereicht sein: {MANUAL}"
            )
        return (
            f"Keine {TITLES[kind]}-Grafik in diesem Server zu sehen (/dev/dri). In einem "
            f"Proxmox-LXC oder einer VM muss sie erst durchgereicht werden: {MANUAL}"
        )
    if kind == "nvidia" and not any(shutil.which(name) for name in _NVIDIA_TOOLKIT):
        return f"Für NVIDIA fehlt das NVIDIA Container Toolkit auf dem Server: {MANUAL}"
    return ""
