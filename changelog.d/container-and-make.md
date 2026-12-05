- `make check` runs the same lint, format, type and test commands as CI.
  `make format` rewrites files, and `make wheel` builds the wheel and
  installs it in a fresh virtualenv.
- A container image runs those checks with no network. CI builds it and
  runs `docker run --rm --network none flaketriage` on every pull request.
