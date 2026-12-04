# tuning - prompts, causes, and how to know a tweak helped

Everything a maintainer would tune lives outside the code:

- `flaketriage/resources/classify.txt` - the classification prompt. `{causes}` and `{evidence}` are filled in
  at run time.
- `flaketriage/resources/causes.json` - the label set with one line of meaning each. Add a cause here and it is
  immediately allowed; the model's answers are validated against this list and anything outside
  it becomes an explicit unknown. A file of the same name in the workspace root (the directory
  `--data-dir` names) overrides the bundled copy. The classify prompt works the same way.
- `data/labels.json` - blind hand labels, signature to cause. Written from the evidence before
  seeing any model output, so the eval means something.

The loop:

    edit flaketriage/resources/classify.txt or flaketriage/resources/causes.json
    python3 -m flaketriage eval
    python3 -m flaketriage eval --json

eval prints agreement against the hand labels, per-class precision and recall, and the confusion
pairs. `--json` prints the same numbers. If the number went up, the tweak helped. If you did not
run eval, you do not know.

What the model is allowed to say:

- a cause other than unknown is kept only when `deciding_line` is a non-empty quote that
  actually appears in the evidence. A missing quote and a quote the evidence does not contain
  are both stored as unknown.
- `confidence` has to be `high`, `medium` or `low`. Anything else is unknown.

Which evidence it sees:

    python3 -m flaketriage analyze                      # --evidence auto
    python3 -m flaketriage analyze --evidence context
    python3 -m flaketriage analyze --evidence diff
    python3 -m flaketriage eval                         # --evidence context
    python3 -m flaketriage eval --evidence auto

`auto` uses the attempt diff when the failing log and the passing log are both still
retrievable and the diff is non-empty, and otherwise the context block. The verdict records
which one it used. `context` never calls GitHub. `diff` skips a flake whose pair of logs is
gone rather than quietly substituting the context block. A flake that already has a verdict
is left alone. `analyze` defaults to `auto` because the diff is the stronger input. `eval`
defaults to `context` so the tuning loop keeps working after the logs have expired.

The client reads `FLAKETRIAGE_MODEL_URL`, `FLAKETRIAGE_MODEL` and `FLAKETRIAGE_MODEL_KEY`
when it makes a call, not at import. The default URL is `http://localhost:11434/v1` and the
default model is `qwen2.5:3b`. If that endpoint cannot be reached, analyze and eval exit 1
and print `model unavailable`. There is no traceback. Verdicts already stored are kept; a
failure before the first verdict does not rewrite the corpus.

Two rules that are load-bearing:

- the model only ever sees a pre-extracted block or an attempt diff, never a raw log. That is
  what keeps a 3B local model workable and the cost bounded.
- the model's verdict lands in its own field and never overrides a rule bucket. Reports label it
  unverified. A person confirms before it is used anywhere.
