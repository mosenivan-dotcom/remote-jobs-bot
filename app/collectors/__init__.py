"""Vacancy sources.

Contract (docs/TZ.md): a collector fetches raw items since a point in time; a repeated run
creates no duplicates; the raw item is kept so it can be reprocessed without a new request.
For Telegram channels the raw item is a post, and normalization into vacancies is the LLM
step `extract_vacancy` (app/core/posts.py), run by the workers within the LLM budget.
"""
