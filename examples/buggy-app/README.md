# Buggy app

A tiny app with one failing test, used by the getting-started paths in the [getting started guide](../../docs/getting-started.md#use-cases).

`health()` in `app.py` returns `500`, and `tests/test_app.py` expects `200` with `{"status": "ok"}`. Check it with `python3 -m unittest`.

From the root of the clone, `bash examples/new-buggy-app.sh` copies it to `/tmp/buggy-app` as its own Git repository, or resets that copy to its first commit.
