from __future__ import annotations

import base64
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Dict, Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "get.sh"
pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("git") is None, reason="needs bash and git"
)

FAKE_INSTALL = '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$(dirname "$0")/received-args"\n'
GIT = ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid"]


def make_source(path: Path) -> str:
    """A tiny git repository with an install.sh that records its arguments."""
    path.mkdir()
    (path / "install.sh").write_text(FAKE_INSTALL, encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    subprocess.run([*GIT, "-C", str(path), "add", "."], check=True)
    subprocess.run([*GIT, "-C", str(path), "commit", "-q", "-m", "first"], check=True)
    return f"file://{path}"


def run_get(
    *args: str,
    repo: str,
    dest: Path,
    extra_env: Optional[Dict[str, str]] = None,
    path: Optional[str] = None,
) -> subprocess.CompletedProcess:
    env = {**os.environ, "ARR_REPO": repo, "ARR_DIR": str(dest)}
    env.pop("GITHUB_TOKEN", None)
    env.pop("ARR_GITHUB_TOKEN", None)
    if path:
        env["PATH"] = path
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
        start_new_session=True,  # no controlling terminal: the script must never wait for a prompt
    )


def test_fetches_arr_and_hands_the_arguments_to_install_sh(tmp_path: Path) -> None:
    repo = make_source(tmp_path / "source")
    dest = tmp_path / "dest"
    result = run_get("--packages", "audiobooks", "-y", repo=repo, dest=dest)
    assert result.returncode == 0, result.stderr
    assert (dest / "install.sh").exists()
    assert (dest / "received-args").read_text().split() == ["--packages", "audiobooks", "-y"]


def test_a_second_run_updates_the_checkout(tmp_path: Path) -> None:
    source = tmp_path / "source"
    repo = make_source(source)
    dest = tmp_path / "dest"
    assert run_get(repo=repo, dest=dest).returncode == 0
    (source / "NEWS").write_text("new\n", encoding="utf-8")
    subprocess.run([*GIT, "-C", str(source), "add", "."], check=True)
    subprocess.run([*GIT, "-C", str(source), "commit", "-q", "-m", "second"], check=True)
    result = run_get(repo=repo, dest=dest)
    assert result.returncode == 0, result.stderr
    assert (dest / "NEWS").exists()


def test_a_foreign_folder_is_left_alone(tmp_path: Path) -> None:
    repo = make_source(tmp_path / "source")
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "mine.txt").write_text("keep", encoding="utf-8")
    result = run_get(repo=repo, dest=dest)
    assert result.returncode == 1
    assert "kein arr-Ordner" in result.stderr
    assert (dest / "mine.txt").read_text() == "keep"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write everywhere")
def test_without_write_access_it_says_to_use_sudo(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        result = run_get(repo="file:///nonexistent", dest=locked / "arr")
    finally:
        locked.chmod(stat.S_IRWXU)
    assert result.returncode == 1
    assert "sudo" in result.stderr


def test_an_unreachable_repository_shows_why_and_asks_for_nothing(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    result = run_get(repo=f"file://{missing}", dest=tmp_path / "dest")
    assert result.returncode == 1
    assert "fatal:" in result.stderr  # git's own message is not hidden
    assert f"git clone file://{missing}" in result.stderr
    assert "private Kopie" in result.stderr
    assert "GitHub-Token:" not in result.stdout + result.stderr


def fake_git(tmp_path: Path) -> Path:
    """A ``git`` that only records how it was called and lays out a checkout."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    log = tmp_path / "git.log"
    script = bin_dir / "git"
    script.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "ARGS: %s\\n" "$*" >> "{log}"\n'
        f'printf "COUNT: %s\\n" "${{GIT_CONFIG_COUNT:-}}" >> "{log}"\n'
        f'printf "HEADER: %s\\n" "${{GIT_CONFIG_VALUE_2:-}}" >> "{log}"\n'
        'if [ "$1" = clone ]; then\n'
        '  dest="${@: -1}"\n'
        '  mkdir -p "$dest/.git"\n'
        f"  printf '%s\\n' '{FAKE_INSTALL.splitlines()[0]}' "
        '\'echo started > "$(dirname "$0")/ran"\' > "$dest/install.sh"\n'
        "fi\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return bin_dir


def test_the_token_goes_through_the_environment_not_the_command_line(tmp_path: Path) -> None:
    bin_dir = fake_git(tmp_path)
    token = "tok-abcdef123456"
    dest = tmp_path / "dest"
    result = run_get(
        repo="https://example.invalid/arr.git",
        dest=dest,
        extra_env={
            "GITHUB_TOKEN": token,
            # git already gets two settings this way: the header must come after them
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "a.b",
            "GIT_CONFIG_VALUE_0": "1",
            "GIT_CONFIG_KEY_1": "c.d",
            "GIT_CONFIG_VALUE_1": "2",
        },
        path=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    )
    assert result.returncode == 0, result.stderr
    log = (tmp_path / "git.log").read_text()
    args = [line for line in log.splitlines() if line.startswith("ARGS:")]
    assert args and all(token not in line for line in args)
    expected = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    assert f"HEADER: Authorization: Basic {expected}" in log
    assert "COUNT: 3" in log
    assert token not in result.stdout + result.stderr
    assert (dest / "ran").read_text().strip() == "started"
