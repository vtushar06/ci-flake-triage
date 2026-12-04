## what changed

## why

## checks

The four commands from CONTRIBUTING.md:

- [ ] `ruff check .`
- [ ] `ruff format --check .`
- [ ] `mypy`
- [ ] `pytest`

Tests must not reach `gh` or the network. Do not put a token or a full job
log in the diff or in this description.

If a user of the tool would notice the change, add a file under
`changelog.d/` and do not edit `CHANGELOG.md`.
