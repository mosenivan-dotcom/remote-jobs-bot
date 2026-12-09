# Remote Jobs Bot

Telegram-бот, который подбирает **только полностью удалённые** вакансии под резюме пользователя.
ТЗ — [docs/TZ.md](docs/TZ.md), правила для агента — [CLAUDE.md](CLAUDE.md).

## Быстрый старт

Нужны: Python 3.12, [uv](https://docs.astral.sh/uv/), GNU make, Docker Desktop.

```
copy .env.example .env      # Windows (Linux: cp .env.example .env)
make install                # зависимости
make up                     # PostgreSQL 16 + Redis 7
make migrate                # схема БД
make lint
make test                   # интеграционные тесты требуют make up
make run-bot                # бот (нужен BOT_TOKEN в .env)
make evals                  # evals LLM (нужен GROQ_API_KEY в .env)
```

## Документы

- [docs/decisions.md](docs/decisions.md) — журнал решений
- [docs/sources.md](docs/sources.md) — реестр источников вакансий
- [docs/privacy_policy.md](docs/privacy_policy.md) — черновик политики обработки ПДн
