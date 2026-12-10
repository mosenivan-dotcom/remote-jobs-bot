"""Skeleton smoke tests: packages import and settings load with safe defaults."""

import importlib

import pytest

from app.config import ExtractLaneSettings, Settings, get_settings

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


def test_single_extract_model_by_default() -> None:
    settings = Settings(_env_file=None, llm_extract_model="a", extract_daily_limit=7)
    assert settings.extract_lanes() == [ExtractLaneSettings("a", 7, 2)]
    empty = Settings(_env_file=None, llm_extract_model="")
    assert empty.extract_lanes()[0].model is None  # falls back to LLM_MODEL


def test_several_extract_models_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_EXTRACT_MODELS", "openai/gpt-oss-20b, openai/gpt-oss-120b")
    monkeypatch.setenv("EXTRACT_DAILY_LIMITS", "60,40")
    monkeypatch.setenv("EXTRACT_BATCH_SIZES", "2,1")
    assert Settings(_env_file=None).extract_lanes() == [
        ExtractLaneSettings("openai/gpt-oss-20b", 60, 2),
        ExtractLaneSettings("openai/gpt-oss-120b", 40, 1),
    ]
    monkeypatch.delenv("EXTRACT_BATCH_SIZES")
    monkeypatch.setenv("EXTRACT_BATCH_SIZE", "3")
    assert [lane.batch_size for lane in Settings(_env_file=None).extract_lanes()] == [3, 3]


@pytest.mark.parametrize(
    ("limits", "batches", "models"),
    [("60", "", "a,b"), ("60,x", "", "a,b"), ("", "2,0", "a,b"), ("", "", "a,a")],
)
def test_bad_extract_lists_are_rejected(
    monkeypatch: pytest.MonkeyPatch, limits: str, batches: str, models: str
) -> None:
    monkeypatch.setenv("LLM_EXTRACT_MODELS", models)
    monkeypatch.setenv("EXTRACT_DAILY_LIMITS", limits)
    monkeypatch.setenv("EXTRACT_BATCH_SIZES", batches)
    with pytest.raises(ValueError):
        Settings(_env_file=None)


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
