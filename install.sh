#!/usr/bin/env bash
# install.sh: set up the `arr` command on this host, then hand over to `arr install`.
#
#   sudo ./install.sh                         ask what to install
#   sudo ./install.sh --packages audiobooks,movies --media-dir /srv/media
#   sudo ./install.sh --restore arr-backup-….tar.gz     move here from another server
#   ./install.sh --dry-run                    only show what it would do to this host
#
# What it does: checks python3, git and curl, installs Docker (with the Compose plugin) if it is
# missing, puts a small `arr` launcher into /usr/local/bin and runs `arr install` (with --restore
# `arr restore`) with everything it does not know itself. Run it from a checkout of the repository: the launcher points there,
# and `arr self-update` is a `git pull` in it.
#
# Docker comes from the official script https://get.docker.com on Debian, Ubuntu, Raspberry Pi OS
# (and what is built on them: Linux Mint, Pop!_OS …) and on Fedora, RHEL, CentOS, Rocky and
# AlmaLinux; on Arch Linux (Manjaro, EndeavourOS …) and openSUSE from the distribution's packages.
# Everything else gets the link to Docker's own instructions. Nothing is installed without asking
# (or --yes).

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${ARR_BIN_DIR:-/usr/local/bin}"
OS_RELEASE="${ARR_OS_RELEASE:-/etc/os-release}" # tests point this at a made-up file
KERNEL="${ARR_KERNEL:-$(uname -s 2>/dev/null || echo unknown)}"
DOCKER_SCRIPT_URL="https://get.docker.com"
ASSUME_YES=0
RUN_INSTALL=1
CHECK_DOCKER=1
DRY_RUN=0
RESTORE=""
PYTHON_CMD="python3"
ARR_ARGS=()

usage() {
  cat <<'EOF'
Aufruf: sudo ./install.sh [Optionen] [Optionen von `arr install`]

  -y, --yes        Fragen mit „ja“ beantworten (auch: Docker installieren) und nie nachfragen
  --restore SICHERUNG
                   statt neu einzurichten eine Sicherung zurückspielen: die Datei von `arr backup`
                   oder den Ordner, in den Backrest sichert (Umzug auf diesen Server, siehe
                   `arr restore --help`)
  --no-install     nur den Befehl `arr` einrichten, `arr install` nicht starten
  --skip-docker    Docker nicht prüfen und nicht installieren
  --dry-run        nur zeigen, was install.sh auf diesem Rechner täte; nichts wird geändert
  -h, --help       diese Hilfe

Docker wird, wenn es fehlt, je nach Betriebssystem installiert: Debian, Ubuntu, Raspberry Pi OS,
Fedora, RHEL, CentOS, Rocky und AlmaLinux (und was darauf aufbaut) mit dem offiziellen Skript von
get.docker.com, Arch Linux und openSUSE aus den Paketen der Distribution.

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
  if [ "$ASSUME_YES" -eq 1 ] || [ "$DRY_RUN" -eq 1 ]; then return 0; fi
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
    --restore)
      [ "$#" -ge 2 ] || die "--restore braucht die Sicherung: --restore arr-backup-….tar.gz"
      RESTORE="$2"
      shift
      ;;
    --restore=*) RESTORE="${1#*=}" ;;
    --no-install) RUN_INSTALL=0 ;;
    --skip-docker) CHECK_DOCKER=0 ;;
    --dry-run) DRY_RUN=1 ;;
    *) ARR_ARGS+=("$1") ;;
  esac
  shift
done

ARR_COMMAND=(install)
if [ -n "$RESTORE" ]; then
  # Said now, not after Docker has been installed.
  [ -e "$RESTORE" ] || die "Die Sicherung $RESTORE gibt es nicht."
  ARR_COMMAND=(restore "$RESTORE")
fi

# --- what kind of system this is ---------------------------------------------------------------
#
# OS_FAMILY: debian, rpm, arch, suse (or unknown); PKG: the package manager that goes with it.

OS_ID=""
OS_LIKE=""
OS_NAME=""
OS_FAMILY="unknown"
PKG=""

os_release_value() {
  # os_release_value NAME: the value from os-release, read in a subshell so that its variables
  # (NAME, VERSION, …) do not leak into this script.
  [ -r "$OS_RELEASE" ] || return 0
  (
    # shellcheck disable=SC1090
    . "$OS_RELEASE"
    printf '%s' "${!1:-}"
  )
}

detect_os() {
  case "$KERNEL" in
    Linux) ;;
    Darwin)
      die "arr läuft auf Linux, nicht auf macOS. Am einfachsten: eine Linux-VM (zum Beispiel Ubuntu Server) und dort install.sh ausführen."
      ;;
    MINGW* | MSYS* | CYGWIN*)
      die "arr läuft auf Linux, nicht auf Windows. Unter Windows: WSL2 mit Ubuntu einrichten und install.sh dort ausführen."
      ;;
    *) die "arr läuft auf Linux (hier: $KERNEL)." ;;
  esac
  OS_ID="$(os_release_value ID)"
  OS_LIKE="$(os_release_value ID_LIKE)"
  OS_NAME="$(os_release_value PRETTY_NAME)"
  : "${OS_NAME:=${OS_ID:-Linux}}"
  local all=" $OS_ID $OS_LIKE "
  case "$all" in
    *" debian "* | *" ubuntu "* | *" raspbian "*)
      OS_FAMILY="debian"
      PKG="apt"
      ;;
    *" arch "* | *" archlinux "*)
      OS_FAMILY="arch"
      PKG="pacman"
      ;;
    *" rhel "* | *" centos "* | *" fedora "*)
      OS_FAMILY="rpm"
      if command -v dnf >/dev/null 2>&1; then PKG="dnf"; elif command -v yum >/dev/null 2>&1; then PKG="yum"; fi
      ;;
    *" suse "* | *" opensuse "* | *" sles "*)
      OS_FAMILY="suse"
      PKG="zypper"
      ;;
  esac
}

# --- who may do what ---------------------------------------------------------------------------

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  if command -v sudo >/dev/null 2>&1; then
    SUDO="sudo"
  fi
fi

as_root() {
  # as_root command…: run it with root rights. With --dry-run it only says what it would run.
  if [ "$DRY_RUN" -eq 1 ]; then
    say "  + $*"
  elif [ -n "$SUDO" ]; then
    "$SUDO" "$@"
  elif [ "$(id -u)" -eq 0 ]; then
    "$@"
  else
    die "Dafür braucht es root-Rechte, und sudo ist nicht installiert. Als root nochmal starten."
  fi
}

pkg_names() {
  # The package names are written the Debian way; some systems call them differently.
  local name
  for name in "$@"; do
    case "$PKG:$name" in
      pacman:python3) printf '%s\n' python ;;
      *) printf '%s\n' "$name" ;;
    esac
  done
}

pkg_install() {
  # pkg_install name…: install packages with the package manager of this system.
  local names=() line
  while IFS= read -r line; do names+=("$line"); done < <(pkg_names "$@")
  case "$PKG" in
    apt)
      as_root apt-get update -qq
      as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${names[@]}"
      ;;
    dnf) as_root dnf install -y -q "${names[@]}" ;;
    yum) as_root yum install -y -q "${names[@]}" ;;
    pacman) as_root pacman -S --noconfirm --needed "${names[@]}" ;;
    zypper) as_root zypper --non-interactive install "${names[@]}" ;;
    *) die "Bitte $* installieren (dieses System kennt install.sh nicht) und install.sh nochmal starten." ;;
  esac
}

# --- what the host needs -----------------------------------------------------------------------

need_tool() {
  # need_tool command package
  if command -v "$1" >/dev/null 2>&1; then return 0; fi
  if [ -z "$PKG" ]; then
    die "$1 fehlt. Bitte installieren und install.sh nochmal starten."
  fi
  if ask_yes "$1 fehlt. Mit $PKG installieren?"; then
    pkg_install "$2"
  else
    die "$1 fehlt. Bitte installieren und install.sh nochmal starten."
  fi
}

python_ok() {
  # python_ok command: is it Python 3.9 or newer?
  command -v "$1" >/dev/null 2>&1 &&
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null
}

find_python() {
  # The first interpreter that is new enough: older systems often have python3.11 next to an old
  # python3.
  local candidate
  for candidate in python3 python3.13 python3.12 python3.11 python3.10 python3.9; do
    if python_ok "$candidate"; then
      PYTHON_CMD="$candidate"
      return 0
    fi
  done
  return 1
}

need_python() {
  if find_python; then return 0; fi
  if command -v python3 >/dev/null 2>&1; then
    die "arr braucht Python 3.9 oder neuer (hier: $(python3 --version 2>&1)). Ein neueres Python installieren (zum Beispiel python3.11) oder ein neueres Betriebssystem nehmen."
  fi
  need_tool python3 python3
  if [ "$DRY_RUN" -eq 1 ]; then return 0; fi
  find_python || die "arr braucht Python 3.9 oder neuer (hier: $(python3 --version 2>&1))."
}

# --- Docker ------------------------------------------------------------------------------------

docker_help_url="https://docs.docker.com/engine/install/"

docker_official_script() {
  need_tool curl curl
  if [ "$DRY_RUN" -eq 1 ]; then
    as_root curl -fsSL "$DOCKER_SCRIPT_URL" -o get-docker.sh
    as_root sh get-docker.sh
    return 0
  fi
  local script
  script="$(mktemp)"
  curl -fsSL "$DOCKER_SCRIPT_URL" -o "$script"
  as_root sh "$script"
  rm -f "$script"
}

start_docker_service() {
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    as_root systemctl enable --now docker || true
  elif command -v service >/dev/null 2>&1; then
    as_root service docker start || true
  fi
}

install_docker() {
  # Install Docker Engine and the Compose plugin the way this system wants it.
  case "$OS_FAMILY" in
    debian) docker_official_script ;;
    rpm)
      case " $OS_ID " in
        *" fedora "* | *" centos "* | *" rhel "* | *" rocky "* | *" almalinux "* | *" ol "*)
          docker_official_script
          ;;
        *)
          die "Für $OS_NAME kennt install.sh keinen Weg, Docker zu installieren. Bitte nach $docker_help_url installieren (Docker Engine mit dem Compose-Plugin, nicht Docker Desktop) und install.sh nochmal starten."
          ;;
      esac
      ;;
    arch)
      pkg_install docker docker-compose
      start_docker_service
      ;;
    suse)
      pkg_install docker docker-compose
      start_docker_service
      ;;
    *)
      die "Für $OS_NAME kennt install.sh keinen Weg, Docker zu installieren. Bitte nach $docker_help_url installieren (Docker Engine mit dem Compose-Plugin, nicht Docker Desktop) und install.sh nochmal starten."
      ;;
  esac
}

install_compose_plugin() {
  case "$OS_FAMILY" in
    debian)
      # docker-compose-plugin comes with Docker's own repository, docker-compose-v2 with the
      # distribution's docker.io.
      if apt-cache show docker-compose-plugin >/dev/null 2>&1 || [ "$DRY_RUN" -eq 1 ]; then
        pkg_install docker-compose-plugin
      elif apt-cache show docker-compose-v2 >/dev/null 2>&1; then
        pkg_install docker-compose-v2
      else
        die "Das Docker-Plugin compose fehlt und lässt sich hier nicht per apt installieren. Anleitung: $docker_help_url"
      fi
      ;;
    rpm) pkg_install docker-compose-plugin ;;
    arch | suse) pkg_install docker-compose ;;
    *) die "Das Docker-Plugin compose fehlt. Anleitung: $docker_help_url" ;;
  esac
}

need_docker() {
  say "System: $OS_NAME (${PKG:-ohne bekannte Paketverwaltung})"
  if command -v docker >/dev/null 2>&1; then
    case "$(docker --version 2>/dev/null || true)" in
      *[Pp]odman*)
        die "Das Programm docker ist hier Podman. arr braucht Docker Engine mit dem Compose-Plugin ($docker_help_url)."
        ;;
    esac
    say "Docker ist installiert."
  else
    say "Docker ist nicht installiert."
    if ! ask_yes "Docker jetzt installieren?"; then
      die "Ohne Docker geht es nicht. Anleitung: $docker_help_url"
    fi
    install_docker
    if [ "$DRY_RUN" -eq 0 ] && ! command -v docker >/dev/null 2>&1; then
      die "Docker ist nach der Installation nicht zu finden. Anleitung: $docker_help_url"
    fi
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    # Nothing was installed, so there is nothing to ask docker about.
    command -v docker >/dev/null 2>&1 && return 0
    say "  (danach: Compose-Plugin prüfen, Dienst starten)"
    return 0
  fi
  if ! docker compose version >/dev/null 2>&1 && ! as_root docker compose version >/dev/null 2>&1; then
    say "Das Docker-Plugin compose fehlt."
    if ask_yes "Das Compose-Plugin installieren?"; then
      install_compose_plugin
    else
      die "Bitte das Compose-Plugin installieren: $docker_help_url"
    fi
  fi
  if ! as_root docker info >/dev/null 2>&1; then
    start_docker_service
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
  printf '#!/bin/sh\nexec %s '"'"'%s/bin/arr'"'"' "$@"\n' "$PYTHON_CMD" "$ROOT" >"$temp"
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

detect_os
need_python
if [ "$CHECK_DOCKER" -eq 1 ]; then
  need_docker
fi

if [ "$DRY_RUN" -eq 1 ]; then
  say "Trockenlauf: nichts wurde geändert. Der Befehl arr würde nach $BIN_DIR/arr kommen."
  exit 0
fi

write_launcher

if [ "$RUN_INSTALL" -eq 0 ]; then
  say "Weiter mit: sudo arr install (oder mit einer Sicherung: sudo arr restore SICHERUNG)"
  exit 0
fi

say ""
if [ "$(id -u)" -eq 0 ] || [ -z "$SUDO" ]; then
  exec "$BIN_DIR/arr" "${ARR_COMMAND[@]}" ${ARR_ARGS[@]+"${ARR_ARGS[@]}"}
fi
# Not root: arr writes to /opt/arr and talks to Docker. sudo keeps SUDO_USER, so arr gives the
# files to the person who ran this script.
exec "$SUDO" -E "$BIN_DIR/arr" "${ARR_COMMAND[@]}" ${ARR_ARGS[@]+"${ARR_ARGS[@]}"}
