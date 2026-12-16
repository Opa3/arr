from __future__ import annotations

from dataclasses import dataclass

from arrcli.config import Home
from arrcli.docker import Docker
from arrcli.ui import Console


@dataclass
class Context:
    home: Home
    console: Console
    docker: Docker
