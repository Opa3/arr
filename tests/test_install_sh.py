from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "install.sh"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def run_script(*args: str, bin_dir: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "ARR_BIN_DIR": str(bin_dir)}
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def test_help_is_german() -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), "--help"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert "Aufruf" in result.stdout and "--no-install" in result.stdout
    assert "--dry-run" in result.stdout and "get.docker.com" in result.stdout


def test_launcher_is_written_and_works(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    result = run_script("--skip-docker", "--no-install", bin_dir=bin_dir)
    assert result.returncode == 0, result.stderr
    launcher = bin_dir / "arr"
    assert launcher.exists() and os.access(launcher, os.X_OK)
    version = subprocess.run(
        [str(launcher), "version"], capture_output=True, text=True, check=False
    )
    assert version.returncode == 0 and version.stdout.startswith("arr ")
    assert str(ROOT) in launcher.read_text()


def test_launcher_can_be_written_twice(tmp_path: Path) -> None:
    for _ in range(2):
        assert run_script("--skip-docker", "--no-install", bin_dir=tmp_path).returncode == 0


def test_missing_docker_without_a_terminal_stops_with_advice(tmp_path: Path) -> None:
    # No terminal and no --yes: the script must not install anything on its own.
    empty_path = tmp_path / "empty"
    empty_path.mkdir()
    for tool in (
        "bash",
        "python3",
        "dirname",
        "id",
        "cat",
        "mktemp",
        "rm",
        "install",
        "chmod",
        "uname",
    ):
        found = shutil.which(tool)
        if found:
            (empty_path / tool).symlink_to(found)
    env = {"PATH": str(empty_path), "ARR_BIN_DIR": str(tmp_path / "bin")}
    result = subprocess.run(
        [str(empty_path / "bash"), str(SCRIPT), "--no-install"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 1
    assert "Docker" in result.stdout + result.stderr
    assert not (tmp_path / "bin" / "arr").exists()


# --- what install.sh does to a host: --dry-run prints the plan ---------------------------------

BASE_TOOLS = (
    "bash",
    "python3",
    "dirname",
    "id",
    "cat",
    "mktemp",
    "rm",
    "install",
    "chmod",
    "uname",
)


def real_tool(name: str) -> Optional[str]:
    """The program itself, not a wrapper that a tool or a shell profile put in front of it."""
    for folder in ("/usr/bin", "/bin", "/usr/local/bin"):
        candidate = Path(folder) / name
        if candidate.exists():
            return str(candidate)
    return shutil.which(name)


def make_host(
    tmp_path: Path,
    os_release: str,
    *,
    tools: tuple = BASE_TOOLS,
    stubs: tuple = (),
    stub_bodies: Optional[dict] = None,
) -> tuple:
    """A PATH with only ``tools`` (real ones) and ``stubs`` (programs that do nothing), and an
    os-release file with the given text. Returns ``(env, bin_dir)``."""
    bin_dir = tmp_path / "hostbin"
    bin_dir.mkdir(parents=True)
    for tool in tools:
        found = real_tool(tool)
        if found:
            (bin_dir / tool).symlink_to(found)
    for stub in stubs:
        body = (stub_bodies or {}).get(stub, "exit 0")
        (bin_dir / stub).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / stub).chmod(0o755)
    release = tmp_path / "os-release"
    release.write_text(os_release)
    env = {
        "PATH": str(bin_dir),
        "ARR_OS_RELEASE": str(release),
        "ARR_KERNEL": "Linux",
        "ARR_BIN_DIR": str(tmp_path / "bin"),
    }
    return env, bin_dir


def plan(env: dict, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(Path(env["PATH"]) / "bash"), str(SCRIPT), "--dry-run", *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
    )


UBUNTU = 'ID=ubuntu\nID_LIKE=debian\nPRETTY_NAME="Ubuntu 24.04 LTS"\nVERSION_ID="24.04"\n'
DEBIAN = 'ID=debian\nPRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nVERSION_ID="12"\n'
MINT = 'ID=linuxmint\nID_LIKE="ubuntu debian"\nPRETTY_NAME="Linux Mint 22"\n'
RASPBERRY = 'ID=raspbian\nID_LIKE=debian\nPRETTY_NAME="Raspbian GNU/Linux 12"\n'
FEDORA = 'ID=fedora\nPRETTY_NAME="Fedora Linux 42"\n'
ROCKY = 'ID=rocky\nID_LIKE="rhel centos fedora"\nPRETTY_NAME="Rocky Linux 9.4"\n'
ALMA = 'ID=almalinux\nID_LIKE="rhel centos fedora"\nPRETTY_NAME="AlmaLinux 9.4"\n'
ARCH = 'ID=arch\nPRETTY_NAME="Arch Linux"\n'
MANJARO = 'ID=manjaro\nID_LIKE=arch\nPRETTY_NAME="Manjaro Linux"\n'
SUSE = 'ID=opensuse-leap\nID_LIKE="suse opensuse"\nPRETTY_NAME="openSUSE Leap 15.6"\n'
TUMBLEWEED = 'ID=opensuse-tumbleweed\nID_LIKE="opensuse suse"\nPRETTY_NAME="openSUSE Tumbleweed"\n'
ALPINE = 'ID=alpine\nPRETTY_NAME="Alpine Linux v3.20"\n'
AMAZON = 'ID=amzn\nID_LIKE=fedora\nPRETTY_NAME="Amazon Linux 2023"\n'

OFFICIAL = ["curl -fsSL https://get.docker.com -o get-docker.sh", "sh get-docker.sh"]


@pytest.mark.parametrize(
    ("os_release", "stubs", "expected"),
    [
        (UBUNTU, (), ["apt-get install -y -qq curl", *OFFICIAL]),
        (DEBIAN, (), ["apt-get install -y -qq curl", *OFFICIAL]),
        (MINT, (), ["apt-get install -y -qq curl", *OFFICIAL]),
        (RASPBERRY, (), ["apt-get install -y -qq curl", *OFFICIAL]),
        (FEDORA, ("dnf",), ["dnf install -y -q curl", *OFFICIAL]),
        (ROCKY, ("dnf",), ["dnf install -y -q curl", *OFFICIAL]),
        (ALMA, ("yum",), ["yum install -y -q curl", *OFFICIAL]),
        (
            ARCH,
            (),
            ["pacman -S --noconfirm --needed docker docker-compose"],
        ),
        (
            MANJARO,
            (),
            ["pacman -S --noconfirm --needed docker docker-compose"],
        ),
        (SUSE, (), ["zypper --non-interactive install docker docker-compose"]),
        (TUMBLEWEED, (), ["zypper --non-interactive install docker docker-compose"]),
    ],
)
def test_docker_is_installed_the_way_the_system_wants_it(
    tmp_path: Path, os_release: str, stubs: tuple, expected: list
) -> None:
    env, _ = make_host(tmp_path, os_release, stubs=stubs)
    result = plan(env)
    out = result.stdout
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Docker ist nicht installiert" in out
    for line in expected:
        assert f"+ {line}" in out or f"+ env DEBIAN_FRONTEND=noninteractive {line}" in out, out
    assert "Trockenlauf: nichts wurde geändert" in out
    # a dry run changes nothing
    assert not (tmp_path / "bin" / "arr").exists()


def test_official_script_is_not_used_where_the_distribution_has_its_own_packages(
    tmp_path: Path,
) -> None:
    env, _ = make_host(tmp_path, ARCH)
    assert "get.docker.com" not in plan(env).stdout


def test_a_system_without_a_known_way_gets_the_link_to_docker(tmp_path: Path) -> None:
    for text in (ALPINE, AMAZON):
        env, _ = make_host(tmp_path / ("h" + str(len(text))), text, stubs=("dnf",))
        result = plan(env)
        assert result.returncode == 1
        assert "https://docs.docker.com/engine/install/" in result.stdout + result.stderr


def test_other_kernels_are_refused_with_a_hint(tmp_path: Path) -> None:
    env, _ = make_host(tmp_path, UBUNTU)
    env["ARR_KERNEL"] = "Darwin"
    result = plan(env)
    assert result.returncode == 1
    assert "Linux" in result.stderr and "macOS" in result.stderr


def test_docker_that_is_there_is_left_alone(tmp_path: Path) -> None:
    env, _ = make_host(
        tmp_path,
        UBUNTU,
        stubs=("docker",),
        stub_bodies={"docker": 'echo "Docker version 27.3.1, build ce12230"'},
    )
    result = plan(env)
    assert result.returncode == 0
    assert "Docker ist installiert" in result.stdout
    assert "get.docker.com" not in result.stdout


def test_podman_is_not_docker(tmp_path: Path) -> None:
    env, _ = make_host(
        tmp_path,
        FEDORA,
        stubs=("docker", "dnf"),
        stub_bodies={"docker": 'echo "podman version 5.2.0"'},
    )
    result = plan(env)
    assert result.returncode == 1
    assert "Podman" in result.stderr


def test_python_and_git_come_from_the_package_manager_of_the_system(tmp_path: Path) -> None:
    # No python3 on this host: Arch calls the package "python", the others "python3".
    env, _ = make_host(
        tmp_path / "arch", ARCH, tools=tuple(t for t in BASE_TOOLS if t != "python3")
    )
    assert "pacman -S --noconfirm --needed python" in plan(env).stdout
    env, _ = make_host(
        tmp_path / "fedora",
        FEDORA,
        tools=tuple(t for t in BASE_TOOLS if t != "python3"),
        stubs=("dnf",),
    )
    assert "dnf install -y -q python3" in plan(env).stdout


def test_a_newer_python_next_to_an_old_python3_is_used(tmp_path: Path) -> None:
    env, bin_dir = make_host(tmp_path, UBUNTU, tools=tuple(t for t in BASE_TOOLS if t != "python3"))
    (bin_dir / "python3").write_text("#!/bin/sh\nexit 1\n")  # too old: the version check fails
    (bin_dir / "python3").chmod(0o755)
    real = real_tool("python3")
    assert real
    (bin_dir / "python3.11").symlink_to(real)
    result = subprocess.run(
        [str(bin_dir / "bash"), str(SCRIPT), "--skip-docker", "--no-install"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    launcher = (tmp_path / "bin" / "arr").read_text()
    assert launcher.startswith("#!/bin/sh\nexec python3.11 ")


# --- --restore: a backup of another server instead of `arr install` ------------------------------


def fake_arr(tmp_path: Path) -> dict:
    """install.sh in a folder where ``bin/arr`` only prints what it was asked to do."""
    folder = tmp_path / "checkout"
    (folder / "bin").mkdir(parents=True)
    shutil.copy(SCRIPT, folder / "install.sh")
    (folder / "bin" / "arr").write_text("import sys\nprint('arr', *sys.argv[1:], sep='|')\n")
    return {
        "args": ["bash", str(folder / "install.sh"), "--skip-docker"],
        "env": {**os.environ, "ARR_BIN_DIR": str(tmp_path / "bin")},
    }


@pytest.mark.skipif(os.geteuid() != 0, reason="without root install.sh calls sudo")
def test_restore_takes_the_place_of_install(tmp_path: Path) -> None:
    file = tmp_path / "my backup.tar.gz"
    file.write_text("")
    fake = fake_arr(tmp_path)
    for option in (["--restore", str(file)], [f"--restore={file}"]):
        result = subprocess.run(
            [*fake["args"], *option, "-y", "--media-dir", "/srv/media"],
            capture_output=True, text=True, check=False, env=fake["env"], stdin=subprocess.DEVNULL,
        )  # fmt: skip
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-1] == f"arr|restore|{file}|-y|--media-dir|/srv/media"
    result = subprocess.run(
        [*fake["args"], "--packages", "movies"],
        capture_output=True, text=True, check=False, env=fake["env"], stdin=subprocess.DEVNULL,
    )  # fmt: skip
    assert result.stdout.splitlines()[-1] == "arr|install|--packages|movies"


def test_restore_looks_for_the_file_before_it_does_anything(tmp_path: Path) -> None:
    for option, text in (
        (["--restore", str(tmp_path / "nope.tar.gz")], "nope.tar.gz gibt es nicht"),
        (["--restore"], "--restore braucht die Sicherung"),
    ):
        result = run_script("--skip-docker", *option, bin_dir=tmp_path / "bin")
        assert result.returncode == 1 and text in result.stderr
    assert not (tmp_path / "bin").exists()
