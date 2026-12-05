"""app/core/env.py: the repo-root .env is loaded without overriding real variables."""

from app.core.env import load_repo_env


def test_loads_missing_variables_but_never_overrides(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("AQARAI_TEST_NEW=from-file\nAQARAI_TEST_SET=from-file\n", encoding="utf-8")
    monkeypatch.setenv("AQARAI_LOAD_DOTENV", "1")
    monkeypatch.setenv("AQARAI_TEST_SET", "from-render")
    monkeypatch.delenv("AQARAI_TEST_NEW", raising=False)

    assert load_repo_env(env) is True
    import os
    assert os.environ["AQARAI_TEST_NEW"] == "from-file"
    assert os.environ["AQARAI_TEST_SET"] == "from-render"  # Render's value wins
    monkeypatch.delenv("AQARAI_TEST_NEW")


def test_switched_off_for_tests(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("AQARAI_TEST_OFF=1\n", encoding="utf-8")
    monkeypatch.setenv("AQARAI_LOAD_DOTENV", "0")  # what tests/conftest.py sets
    monkeypatch.delenv("AQARAI_TEST_OFF", raising=False)
    assert load_repo_env(env) is False
    import os
    assert "AQARAI_TEST_OFF" not in os.environ


def test_missing_file_is_fine(tmp_path, monkeypatch):
    monkeypatch.setenv("AQARAI_LOAD_DOTENV", "1")
    assert load_repo_env(tmp_path / "nope.env") is False
