"""The suite must not depend on the developer's shell or `.env` (see DEVLOG, 2026-12-02: a
shell left over from a Vercel verification made one test fail intermittently)."""
from conftest import _hermetic_settings_env

from app.config import Settings


def test_settings_start_from_plain_defaults():
    s = Settings(secret_key="k")
    assert s.vercel is False and s.database_url_unpooled is None and s.vercel_url is None
    assert s.click_mode == "buffered" and s.auto_create_tables is True


def test_fixture_strips_a_hostile_shell_and_dotenv(monkeypatch, tmp_path):
    """Re-create the leak, apply the fixture's cleanup, check Settings is clean again."""
    (tmp_path / ".env").write_text("CODE_LENGTH=3\n")
    monkeypatch.chdir(tmp_path)
    # Re-enable .env reading, which the autouse fixture turned off for this test.
    monkeypatch.setitem(Settings.model_config, "env_file", ".env")
    for k, v in {"VERCEL": "1", "DATABASE_URL_UNPOOLED": "postgres://u:p@h/x",
                 "VERCEL_URL": "x.vercel.app", "CLICK_MODE": "direct"}.items():
        monkeypatch.setenv(k, v)
    leaked = Settings(secret_key="k")  # proves the leak is real without the cleanup
    assert leaked.vercel and leaked.code_length == 3 and leaked.database_url_unpooled

    _hermetic_settings_env.__wrapped__(monkeypatch)
    s = Settings(secret_key="k")
    assert not s.vercel and s.database_url_unpooled is None and s.vercel_url is None
    assert s.code_length == 7 and s.click_mode == "buffered"
