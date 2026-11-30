# Buggy app

A tiny app with one failing test, used by the getting-started paths in the [main README](../../README.md#getting-started-by-use-case).

`health()` in `app.py` returns `500`, and `tests/test_app.py` expects `200` with `{"status": "ok"}`. Check it with `python -m unittest`.
