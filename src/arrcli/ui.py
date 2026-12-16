"""Output and questions. Everything a person reads goes through here."""

from __future__ import annotations

import getpass
import os
import sys
from typing import List, Optional

_COLORS = {"red": "31", "green": "32", "yellow": "33", "blue": "34", "bold": "1", "dim": "2"}


class UserError(Exception):
    """Something the person can fix; the message says how. Ends the command with exit code 1."""


class Console:
    def __init__(self, assume_yes: bool = False, interactive: Optional[bool] = None) -> None:
        self.assume_yes = assume_yes
        if interactive is None:
            interactive = sys.stdin.isatty() and sys.stdout.isatty()
        self.interactive = interactive and not assume_yes

    # --- output ---------------------------------------------------------------------------

    @staticmethod
    def _paint(text: str, color: str) -> str:
        if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
            return text
        return f"\033[{_COLORS[color]}m{text}\033[0m"

    def say(self, text: str = "") -> None:
        print(text, flush=True)

    def head(self, text: str) -> None:
        print(f"\n{self._paint(text, 'bold')}", flush=True)

    def ok(self, text: str) -> None:
        print(f"{self._paint('✓', 'green')} {text}", flush=True)

    def warn(self, text: str) -> None:
        print(f"{self._paint('!', 'yellow')} {text}", flush=True)

    def fail(self, text: str) -> None:
        print(f"{self._paint('✗', 'red')} {text}", file=sys.stderr, flush=True)

    def dim(self, text: str) -> None:
        print(self._paint(text, "dim"), flush=True)

    # --- questions ------------------------------------------------------------------------

    def ask(self, question: str, default: str = "", secret: bool = False) -> str:
        """Ask for a value. Without a terminal (or with --yes) the default is taken."""
        if not self.interactive:
            return default
        suffix = f" [{default}]" if default and not secret else ""
        prompt = f"{question}{suffix}: "
        answer = getpass.getpass(prompt) if secret else input(prompt)
        return answer.strip() or default

    def confirm(self, question: str, default: bool = True) -> bool:
        if self.assume_yes:
            return True
        if not self.interactive:
            return default
        hint = "J/n" if default else "j/N"
        while True:
            answer = input(f"{question} [{hint}]: ").strip().lower()
            if not answer:
                return default
            if answer in ("j", "ja", "y", "yes"):
                return True
            if answer in ("n", "nein", "no"):
                return False

    def choose_many(self, question: str, options: List[tuple], defaults: List[str]) -> List[str]:
        """Pick several of ``(key, title, description)``; returns the keys."""
        if not self.interactive:
            return list(defaults)
        self.say(question)
        for index, (_key, title, description) in enumerate(options, start=1):
            mark = "x" if options[index - 1][0] in defaults else " "
            self.say(f"  {index}) [{mark}] {title}: {description}")
        while True:
            raw = input("Nummern mit Komma, Enter für die Vorauswahl: ").strip()
            if not raw:
                return list(defaults)
            try:
                picked = [options[int(n) - 1][0] for n in raw.replace(" ", "").split(",") if n]
            except (ValueError, IndexError):
                self.warn("Das waren keine gültigen Nummern.")
                continue
            return picked
