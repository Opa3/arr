#!/usr/bin/env bash
# get.sh: the one command that installs arr.
#
#   curl -fsSL https://raw.githubusercontent.com/Opa3/arr/main/get.sh | sudo bash
#
# It fetches (or updates) arr into /opt/arr-cli and runs install.sh from there, which sets up the
# `arr` command and starts `arr install`. Everything after `bash -s --` goes to install.sh:
#
#   curl -fsSL .../get.sh | sudo bash -s -- --packages audiobooks,movies -y
#
# If the repository is private (your own fork, say), GitHub wants a token with read access. Give it as
# GITHUB_TOKEN (or ARR_GITHUB_TOKEN) in the environment, or let this script ask for it. The
# token is handed to git through the environment, never put on a command line and never stored
# in the checkout (`.git/config` keeps the plain URL).
#
# Variables: ARR_DIR (default /opt/arr-cli), ARR_REPO (default https://github.com/Opa3/arr.git),
# ARR_BRANCH (default main).

set -euo pipefail

REPO="${ARR_REPO:-https://github.com/Opa3/arr.git}"
DEST="${ARR_DIR:-/opt/arr-cli}"
BRANCH="${ARR_BRANCH:-main}"
TOKEN="${ARR_GITHUB_TOKEN:-${GITHUB_TOKEN:-}}"

say() { printf '%s\n' "$*"; }
die() {
  printf '✗ %s\n' "$*" >&2
  exit 1
}

# /opt needs root; a folder of your own (ARR_DIR) does not.
if [ -d "$DEST" ]; then WRITE_CHECK="$DEST"; else WRITE_CHECK="$(dirname "$DEST")"; fi
if [ ! -w "$WRITE_CHECK" ]; then
  die "Kein Schreibrecht auf $WRITE_CHECK. Bitte mit sudo starten: curl -fsSL <Adresse von get.sh> | sudo bash"
fi
command -v git >/dev/null 2>&1 || die "git fehlt. Zum Beispiel: apt-get install -y git"
command -v bash >/dev/null 2>&1 || die "bash fehlt."

# A terminal for questions, even when this script itself comes through a pipe.
HAVE_TTY=0
if (exec </dev/tty) 2>/dev/null; then HAVE_TTY=1; fi

git_authed() {
  # git_authed ARGS...: run git, logged in with the token (if there is one). The token travels
  # in the environment of a subshell (`export` is a builtin: nothing shows up in the process
  # list). An existing GIT_CONFIG_COUNT is respected: the header is added after its entries.
  if [ -n "$TOKEN" ]; then
    local basic n
    basic="$(printf 'x-access-token:%s' "$TOKEN" | base64 | tr -d '\n')"
    n="${GIT_CONFIG_COUNT:-0}"
    (
      export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT="$((n + 1))"
      export "GIT_CONFIG_KEY_${n}=http.https://github.com/.extraheader"
      export "GIT_CONFIG_VALUE_${n}=Authorization: Basic ${basic}"
      git "$@"
    )
  else
    GIT_TERMINAL_PROMPT=0 git "$@"
  fi
}

fetch() {
  if [ -d "$DEST/.git" ]; then
    say "arr ist schon in $DEST, hole die neueste Version …"
    git_authed -C "$DEST" pull --ff-only --quiet
  else
    say "Hole arr nach $DEST …"
    git_authed clone --quiet --depth 1 --branch "$BRANCH" "$REPO" "$DEST"
  fi
}

if [ ! -d "$DEST/.git" ] && [ -e "$DEST" ] && [ -n "$(ls -A "$DEST" 2>/dev/null)" ]; then
  die "$DEST gibt es schon und es ist kein arr-Ordner. Anderen Ort wählen: ARR_DIR=/pfad"
fi

if ! fetch 2>/dev/null; then
  # Most likely a private repository: ask once for a token, then try again.
  if [ -z "$TOKEN" ] && [ "$HAVE_TTY" -eq 1 ]; then
    say "Das Repository ist nicht ohne Anmeldung erreichbar (privat?)."
    say "Gebraucht wird ein GitHub-Token mit Lese-Recht auf $REPO (Eingabe bleibt unsichtbar)."
    read -r -s -p "GitHub-Token: " TOKEN </dev/tty
    printf '\n'
  fi
  if [ -z "$TOKEN" ]; then
    die "arr lässt sich nicht holen. Ist das Repository privat, dann GITHUB_TOKEN setzen (siehe Kopf von get.sh) oder von Hand: git clone $REPO $DEST"
  fi
  fetch || die "arr lässt sich nicht holen (Token ohne Lese-Recht auf das Repository, kein Netz oder Git älter als 2.31?)."
fi

[ -f "$DEST/install.sh" ] || die "$DEST/install.sh fehlt, der Ordner ist kein arr."

say "Starte die Einrichtung …"
if [ ! -t 0 ] && [ "$HAVE_TTY" -eq 1 ]; then
  # Fragen sollen von der Tastatur kommen, nicht aus der Pipe.
  exec bash "$DEST/install.sh" "$@" </dev/tty
fi
exec bash "$DEST/install.sh" "$@"
