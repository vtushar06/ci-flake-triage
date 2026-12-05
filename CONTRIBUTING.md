# Contributing

Python 3.11 or newer. From a checkout:

```
python3 -m pip install -e ".[dev]"
```

Real GitHub commands need a logged-in `gh`. Real GitLab commands need `GITLAB_TOKEN` in the environment. The tests do not: they fail if a test reaches `gh` or the network. Use `tests/fakegh.py` when a test needs a GitHub response, and `tests/fakegitlab.py` when it needs a GitLab response.

Four checks, the same ones CI runs:

```
ruff check .
ruff format --check .
mypy
pytest
```

`ruff format` rewrites the files; the check above only reports drift. `make check` runs those four commands, the same way CI does. `make install` installs the dev extra, `make format` rewrites files, and `make wheel` builds the wheel the way the wheel job does.

The image runs the same checks with the network off:

```
docker build -t flaketriage . && docker run --rm --network none flaketriage
```

Commits are `area: summary`, lowercase, one line if it fits. `gh: retry a dropped log fetch` is the shape. The summary says what changed.

Each pull request adds its own file under `changelog.d/` instead of editing `CHANGELOG.md`, so two branches do not collide. The file is a short list of what a user of the tool would notice.
