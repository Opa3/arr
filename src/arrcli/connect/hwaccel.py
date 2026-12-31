"""Jellyfin's side of the graphics card: Dashboard → Wiedergabe → Transkodierung, set through
its API. The card itself reaches the container through ``compose.py``."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from arrcli.connect.setup import Jellyfin
from arrcli.docker import Docker
from arrcli.ui import UserError

VAINFO = "/usr/lib/jellyfin-ffmpeg/vainfo"
"""In the image of Jellyfin: what an Intel or AMD card can do."""
TYPES = {"intel": "qsv", "amd": "vaapi", "nvidia": "nvenc"}
"""Which way Jellyfin uses the card of each maker."""
NAMES = {
    "none": "keine",
    "qsv": "Intel QuickSync (QSV)",
    "vaapi": "VA-API",
    "nvenc": "NVIDIA NVENC",
}
_OURS = tuple(TYPES.values())
# The profiles vainfo lists, and what Jellyfin calls the format.
_FORMATS = (
    ("VAProfileH264", "h264"),
    ("VAProfileHEVC", "hevc"),
    ("VAProfileMPEG2", "mpeg2video"),
    ("VAProfileVC1", "vc1"),
    ("VAProfileVP8", "vp8"),
    ("VAProfileVP9", "vp9"),
    ("VAProfileAV1", "av1"),
)
# NVIDIA has no vainfo: what every card of the last years reads.
_NVIDIA_FORMATS = ["h264", "hevc", "mpeg2video", "vc1"]


def read_vainfo(output: str) -> Tuple[List[str], bool, bool]:
    """``(formats the card can read, HEVC in 10 bit, VP9 in 10 bit)``."""
    profiles = [
        line.split(":", 1)[0].strip()
        for line in output.splitlines()
        if "VAEntrypointVLD" in line  # reading; the other entry points write
    ]
    formats = [name for start, name in _FORMATS if any(p.startswith(start) for p in profiles)]
    return formats, "VAProfileHEVCMain10" in profiles, "VAProfileVP9Profile2" in profiles


def ask_card(docker: Docker, kind: str, device: str) -> str:
    """What the card at ``device`` can do, as Jellyfin's container sees it; empty if it cannot
    be asked (NVIDIA has no such tool)."""
    if kind == "nvidia":
        return ""
    command = ["exec", "-T", "jellyfin", VAINFO, "--display", "drm", "--device", device]
    try:
        return docker.compose(*command, capture=True)
    except (UserError, OSError):
        return ""


def _changes(kind: str, device: str, vainfo: str) -> Dict[str, Any]:
    changes: Dict[str, Any] = {
        "HardwareAccelerationType": TYPES[kind],
        "EnableHardwareEncoding": True,
    }
    if kind == "nvidia":
        changes["HardwareDecodingCodecs"] = list(_NVIDIA_FORMATS)
        changes["EnableTonemapping"] = True
        return changes
    changes["VaapiDevice"] = device
    if kind == "intel":
        changes["QsvDevice"] = device
        changes["EnableVppTonemapping"] = True  # HDR films, without OpenCL
    formats, hevc10, vp9_10 = read_vainfo(vainfo)
    if formats:
        changes["HardwareDecodingCodecs"] = formats
        changes["EnableDecodingColorDepth10Hevc"] = hevc10
        changes["EnableDecodingColorDepth10Vp9"] = vp9_10
    return changes


def current(jellyfin: Jellyfin) -> str:
    return str(jellyfin.encoding().get("HardwareAccelerationType") or "none")


def switch_on(jellyfin: Jellyfin, kind: str, device: str, vainfo: str) -> None:
    jellyfin.set_encoding({**jellyfin.encoding(), **_changes(kind, device, vainfo)})


def switch_off(jellyfin: Jellyfin) -> bool:
    """Back to the processor, if Jellyfin uses a card. ``False``: nothing to change."""
    have = jellyfin.encoding()
    if have.get("HardwareAccelerationType") not in _OURS:
        return False
    jellyfin.set_encoding({**have, "HardwareAccelerationType": "none"})
    return True
