"""The package ``tdarr``: files are converted to a smaller format in the background."""

from __future__ import annotations

from pathlib import Path

from arrcli import compose, prepare
from arrcli.catalog import PACKAGES
from arrcli.config import ENV_SECTIONS, Home, State, is_secret


def _state(*extra: str, **kw: object) -> State:
    return State(packages=["movies", "tdarr", *extra], **kw)  # type: ignore[arg-type]


def _block(state: State, name: str = "tdarr") -> str:
    return compose.render(state).split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]


def test_tdarr_is_an_extra_that_needs_films_or_series() -> None:
    package = PACKAGES["tdarr"]
    assert package.services == ("tdarr",)
    assert set(package.needs_one_of) == {"movies", "series"}
    assert package.kind == "extra"


def test_tdarr_sees_the_media_and_keeps_its_cache_on_the_same_disk() -> None:
    block = _block(_state())
    for volume in (
        '"${CONFIG_ROOT}/tdarr/server:/app/server"',
        '"${CONFIG_ROOT}/tdarr/configs:/app/configs"',
        '"${CONFIG_ROOT}/tdarr/logs:/app/logs"',
        '"${MEDIA_ROOT}:/data"',
        '"${MEDIA_ROOT}/transcode:/temp"',
    ):
        assert volume in block


def test_tdarr_asks_for_a_login_and_publishes_only_its_web_page() -> None:
    block = _block(_state())
    assert 'auth: "true"' in block
    assert 'seededApiKey: "${TDARR_API_KEY:?TDARR_API_KEY fehlt in .env}"' in block
    assert 'apiKey: "${TDARR_API_KEY}"' in block
    assert 'seededAdminPassword: "${TDARR_PASSWORD:?TDARR_PASSWORD fehlt in .env}"' in block
    assert '"8265:8265"' in block
    assert "8266:8266" not in block  # Filmarr reaches it inside the network
    # With it the image throws away its FFmpeg and downloads another one.
    assert "ffmpegVersion" not in block


def test_tdarr_without_a_graphics_card_converts_one_file_on_the_processor() -> None:
    block = _block(_state())
    assert 'transcodegpuWorkers: "0"' in block
    assert 'transcodecpuWorkers: "1"' in block


def test_key_and_password_of_tdarr_are_made_once(home: Home) -> None:
    first = prepare.default_env(_state(), home, {}, "/srv/media", 1000, 1000, "UTC")
    assert first["TDARR_API_KEY"].startswith("tapi_")
    assert len(first["TDARR_API_KEY"]) == 5 + 32
    assert len(first["TDARR_PASSWORD"]) >= 16
    again = prepare.default_env(_state(), home, first, "/srv/media", 1000, 1000, "UTC")
    assert again["TDARR_API_KEY"] == first["TDARR_API_KEY"]
    assert again["TDARR_PASSWORD"] == first["TDARR_PASSWORD"]


def test_key_and_password_of_tdarr_are_secrets_with_their_own_section() -> None:
    assert is_secret("TDARR_API_KEY") and is_secret("TDARR_PASSWORD")
    named = [name for _, names in ENV_SECTIONS for name in names]
    assert "TDARR_API_KEY" in named and "TDARR_PASSWORD" in named


def test_tdarr_folders_are_created(tmp_path: Path) -> None:
    media, config = prepare.folders(_state(), tmp_path / "media", tmp_path / "config")
    assert tmp_path / "media" / "transcode" in media
    for name in ("server", "configs", "logs"):
        assert tmp_path / "config" / "tdarr" / name in config
