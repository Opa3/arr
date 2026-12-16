#!/usr/bin/env bash
# install.sh: set up the `arr` command on this host, then hand over to `arr install`.
#
#   sudo ./install.sh                         ask what to install
#   sudo ./install.sh --packages audiobooks,movies --media-dir /srv/media
#
# What it does: checks python3, git and curl, offers to install Docker (the official
# https://get.docker.com script), puts a small `arr` launcher into /usr/local/bin and
# runs `arr install` with everything it does not know itself. Run it from a checkout of
# the repository: the launcher points there, and `arr self-update` is a `git pull` in it.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${ARR_BIN_DIR:-/usr/local/bin}"
ASSUME_YES=0
RUN_INSTALL=1
CHECK_DOCKER=1
ARR_ARGS=()

usage() {
  cat <<'EOF'
Aufruf: sudo ./install.sh [Optionen] [Optionen von `arr install`]

  -y, --yes        Fragen mit „ja“ beantworten (auch: Docker installieren) und nie nachfragen
  --no-install     nur den Befehl `arr` einrichten, `arr install` nicht starten
  --skip-docker    Docker nicht prüfen und nicht installieren
  -h, --help       diese Hilfe

Alles andere geht an `arr install` weiter, zum Beispiel:
  sudo ./install.sh --packages audiobooks,movies,requests --media-dir /srv/media
Danach: `arr --help`, und die Anleitung in docs/anleitung.md.
EOF
}

say() { printf '%s\n' "$*"; }
warn() { printf '! %s\n' "$*" >&2; }
die() {
  printf '✗ %s\n' "$*" >&2
  exit 1
}

ask_yes() {
  # ask_yes "question": true if the answer is yes. Without a terminal, only --yes says yes.
  if [ "$ASSUME_YES" -eq 1 ]; then return 0; fi
  if [ ! -t 0 ]; then return 1; fi
  local answer
  read -r -p "$1 [J/n] " answer
  case "${answer:-j}" in
    j | J | ja | Ja | y | Y | yes) return 0 ;;
    *) return 1 ;;
  esac
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h | --help)
      usage
      exit 0
      ;;
    -y | --yes)
      ASSUME_YES=1
      ARR_ARGS+=("$1")
      ;;
    --no-install) RUN_INSTALL=0 ;;
    --skip-docker) CHECK_DOCKER=0 ;;
    *) ARR_ARGS+=("$1") ;;
  esac
  shift
done

# --- who may do what ---------------------------------------------------------------------------

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  if command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
  fi
fi

as_root() {
  if [ -n "$SUDO" ]; then
    "$SUDO" "$@"
  elif [ "$(id -u)" -eq 0 ]; then
    "$@"
  else
    die "Dafür braucht es root-Rechte, und sudo ist nicht installiert. Als root nochmal starten."
  fi
}

have_apt() { command -v apt-get >/dev/null 2>&1; }

apt_install() {
  have_apt || die "Bitte $* installieren (apt-get gibt es hier nicht) und install.sh nochmal starten."
  as_root apt-get update -qq
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
}

# --- what the host needs -----------------------------------------------------------------------

need_tool() {
  # need_tool command package
  if command -v "$1" >/dev/null 2>&1; then return 0; fi
  if ask_yes "$1 fehlt. Mit apt installieren?"; then
    apt_install "$2"
  else
    die "$1 fehlt. Bitte installieren und install.sh nochmal starten."
  fi
}

need_python() {
  need_tool python3 python3
  if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
    die "arr braucht Python 3.9 oder neuer (hier: $(python3 --version 2>&1))."
  fi
}

need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    say "Docker ist nicht installiert."
    if ! ask_yes "Docker jetzt mit dem offiziellen Skript von get.docker.com installieren?"; then
      die "Ohne Docker geht es nicht. Anleitung: https://docs.docker.com/engine/install/"
    fi
    need_tool curl curl
    local script
    script="$(mktemp)"
    curl -fsSL https://get.docker.com -o "$script"
    as_root sh "$script"
    rm -f "$script"
  fi
  if ! docker compose version >/dev/null 2>&1 && ! as_root docker compose version >/dev/null 2>&1; then
    say "Das Docker-Plugin compose fehlt."
    if ask_yes "docker-compose-plugin mit apt installieren?"; then
      apt_install docker-compose-plugin
    else
      die "Bitte das Plugin docker-compose-plugin installieren."
    fi
  fi
  if ! as_root docker info >/dev/null 2>&1; then
    if command -v systemctl >/dev/null 2>&1; then
      as_root systemctl enable --now docker >/dev/null 2>&1 || true
    fi
    as_root docker info >/dev/null 2>&1 ||
      die "Der Docker-Dienst antwortet nicht. Prüfen mit: systemctl status docker"
  fi
}

# --- the launcher ------------------------------------------------------------------------------

write_launcher() {
  local target="$BIN_DIR/arr"
  case "$ROOT" in
    *"'"*) die "Der Ordner $ROOT enthält ein Anführungszeichen ('). Bitte woanders auschecken." ;;
  esac
  [ -f "$ROOT/bin/arr" ] || die "$ROOT/bin/arr fehlt. install.sh gehört in den Ordner des Repos."
  chmod +x "$ROOT/bin/arr" 2>/dev/null || true
  local temp
  temp="$(mktemp)"
  printf '#!/bin/sh\nexec python3 '"'"'%s/bin/arr'"'"' "$@"\n' "$ROOT" >"$temp"
  if [ -w "$BIN_DIR" ] || { [ ! -e "$BIN_DIR" ] && mkdir -p "$BIN_DIR" 2>/dev/null; }; then
    install -m 0755 "$temp" "$target"
  else
    as_root install -d -m 0755 "$BIN_DIR"
    as_root install -m 0755 "$temp" "$target"
  fi
  rm -f "$temp"
  say "✓ Der Befehl arr liegt in $target (zeigt auf $ROOT)."
}

# --- go ----------------------------------------------------------------------------------------

need_python
if [ "$CHECK_DOCKER" -eq 1 ]; then
  need_docker
fi
write_launcher

if [ "$RUN_INSTALL" -eq 0 ]; then
  say "Weiter mit: sudo arr install"
  exit 0
fi

say ""
if [ "$(id -u)" -eq 0 ] || [ -z "$SUDO" ]; then
  exec "$BIN_DIR/arr" install ${ARR_ARGS[@]+"${ARR_ARGS[@]}"}
fi
# Not root: arr writes to /opt/arr and talks to Docker. sudo keeps SUDO_USER, so arr gives the
# files to the person who ran this script.
exec "$SUDO" -E "$BIN_DIR/arr" install ${ARR_ARGS[@]+"${ARR_ARGS[@]}"}
