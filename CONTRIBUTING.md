# Contributing

Python 3.11 or newer. From a checkout:

```
python3 -m pip install -e ".[dev]"
```

Real commands need a logged-in `gh`. The tests do not: they fail if a test reaches `gh` or the network. Use `tests/fakegh.py` when a test needs a GitHub response.

Four checks, the same ones CI runs:

```
ruff check .
ruff format --check .
mypy
pytest
```

`ruff format` rewrites the files; the check above only reports drift.

Commits are `area: summary`, lowercase, one line if it fits. `gh: retry a dropped log fetch` is the shape. The summary says what changed.

Each pull request adds its own file under `changelog.d/` instead of editing `CHANGELOG.md`, so two branches do not collide. The file is a short list of what a user of the tool would notice.
