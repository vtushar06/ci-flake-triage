- The corpus can live in a sqlite database as well as `data/corpus.json`.
  JSON stays the default. `store.toml` or `FLAKETRIAGE_STORE=sqlite` selects
  the backend, and `scan`, `extract`, `report`, `trend`, and `quarantine`
  keep reading whichever one is active.
- `flaketriage store migrate` brings a database up to the current schema and
  can import the JSON corpus. `store export` writes the canonical JSON back.
  `store check` reports integrity problems and `store vacuum` compacts the file.
- A sqlite corpus uses WAL, so a reader keeps its snapshot while a scan saves.
  Window, quarantine, and signature-group queries use indexes instead of
  parsing the whole JSON document.
