"""The Twilio auth token can arrive as a mounted secret file.

Some hosts (Render "Secret Files") cannot inject a secret into the environment
through their dashboard, so they mount it as a file instead.  The environment
variable must still win when both are present.
"""

import importlib

from app import config


def _reload_config(monkeypatch, tmp_path, *, env_token, file_name, file_body):
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    if file_name is not None:
        (secrets_dir / file_name).write_text(file_body, encoding="utf-8")
    monkeypatch.setenv("SECRETS_DIR", str(secrets_dir))
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", env_token)
    return importlib.reload(config)


def test_token_read_from_mounted_secret_file(monkeypatch, tmp_path):
    mod = _reload_config(
        monkeypatch,
        tmp_path,
        env_token="",
        file_name="twilio_auth_token",
        file_body="0123456789abcdef0123456789abcdef\n",
    )
    try:
        assert mod.settings.twilio_auth_token == "0123456789abcdef0123456789abcdef"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_uppercase_secret_file_is_also_accepted(monkeypatch, tmp_path):
    mod = _reload_config(
        monkeypatch,
        tmp_path,
        env_token="",
        file_name="TWILIO_AUTH_TOKEN",
        file_body="fedcba9876543210fedcba9876543210",
    )
    try:
        assert mod.settings.twilio_auth_token == "fedcba9876543210fedcba9876543210"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_environment_variable_wins_over_secret_file(monkeypatch, tmp_path):
    mod = _reload_config(
        monkeypatch,
        tmp_path,
        env_token="from-environment",
        file_name="twilio_auth_token",
        file_body="from-file",
    )
    try:
        assert mod.settings.twilio_auth_token == "from-environment"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_missing_secret_everywhere_is_empty(monkeypatch, tmp_path):
    mod = _reload_config(
        monkeypatch,
        tmp_path,
        env_token="",
        file_name=None,
        file_body="",
    )
    try:
        assert mod.settings.twilio_auth_token == ""
    finally:
        monkeypatch.undo()
        importlib.reload(config)
