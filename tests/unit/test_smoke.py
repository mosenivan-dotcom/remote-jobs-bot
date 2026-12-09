"""Skeleton smoke tests: packages import and settings load with safe defaults."""

import importlib

import pytest

from app.config import Settings, get_settings

PACKAGES = [
    "app",
    "app.bot",
    "app.bot.handlers",
    "app.bot.keyboards",
    "app.bot.states",
    "app.bot.texts",
    "app.core",
    "app.resume",
    "app.collectors",
    "app.llm",
    "app.llm.providers",
    "app.db",
    "app.db.models",
    "app.db.repositories",
    "app.workers",
]


@pytest.mark.parametrize("name", PACKAGES)
def test_package_imports(name: str) -> None:
    importlib.import_module(name)


def test_settings_defaults() -> None:
    settings = get_settings()
    assert settings.env == "test"
    assert settings.bot_token is None
    assert settings.remote_confidence_threshold == 0.8
    assert str(settings.database_url).startswith("postgresql+asyncpg://")


def test_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("REMOTE_CONFIDENCE_THRESHOLD", "0.9")
    settings = Settings()
    assert settings.bot_token is not None
    assert settings.bot_token.get_secret_value() == "123:abc"
    assert "123:abc" not in repr(settings)
    assert settings.remote_confidence_threshold == 0.9


def test_threshold_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REMOTE_CONFIDENCE_THRESHOLD", "1.5")
    with pytest.raises(ValueError):
        Settings()


def test_core_does_not_import_bot_or_collectors() -> None:
    """Architecture rule from CLAUDE.md: app.core must not depend on app.bot / app.collectors."""
    import ast
    from pathlib import Path

    core_dir = Path(importlib.import_module("app.core").__file__ or "").parent
    for path in core_dir.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert not name.startswith(("app.bot", "app.collectors")), f"{path}: imports {name}"
