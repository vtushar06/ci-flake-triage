- `flaketriage serve` serves the corpus already on disk as HTML pages and a
  JSON API, including `/openapi.json`. It does not call GitHub and it does
  not write the corpus, a quarantine file, or a report. Attempt diffs read a
  local log directory, and draft comments read a local issues file.
