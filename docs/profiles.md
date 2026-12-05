# profiles

Markers, classify rules, normalisation masks, the issue label and the match
stopwords live in a TOML profile. The Python does not mention podman, bats or
ginkgo except by loading `resources/profiles/podman.toml`.

## picking one

`flaketriage.toml` in the workspace root selects it:

```toml
profile = "generic"
```

The workspace is `--data-dir`, or `FLAKETRIAGE_HOME`, or the current directory.
No file means `podman`.

Shipped profiles:

- `podman` — bats, ginkgo and make, the infrastructure lines seen on that CI,
  and the tests-included gate classified as `designed`. This is the previous
  behaviour.
- `generic` — pytest, go test, jest and make. A make error is a failing
  target, not a gate. There is no infrastructure list; add lines when a real
  log has earned them. A bare `Error:` matches nothing, on purpose.

A file at `<workspace>/profiles/<name>.toml` replaces the shipped profile of
the same name, or adds a new one. The name is the filename without `.toml`.

## what a profile holds

```toml
issue_label = "flakes"          # fetch_issues asks GitHub for this label
stopwords = ["the", "test"]     # dropped before signature/issue overlap

markers = [ 'FAILED \S+::.*' ]  # tried in order, first match wins
infra_lines = []                # only if no marker matched

[[masks]]                       # applied in order, before the shared masks
pattern = '\(\d+(?:\.\d+)?s\)'
replace = '(<DUR>)'

[[rules]]                       # see the masked signature
bucket = "test"                 # test, designed, infra, no-log, or unknown
pattern = '^FAILED '
why = "pytest reported a test failure"

query_strips = [ '^\s*failed ' ]  # optional; `check` only, after lowercasing
```

`markers` and `infra_lines` are tried against the whole log. A pattern listed
first wins even when a later pattern occurs earlier in the text. That is why
a bats `not ok` line stays the signature when a `#| FAIL:` detail follows it,
and why the jest test line is listed before `FAIL <file>`.

Masks in the profile run first. Then the shared masks run, in this order:
uuid, hex pointer, `goroutine N`, timestamp, duration (`ms`/`us`/`ns`), long
hex hash, a make target (`make: *** [TARGET]`), an IPv4 address, and a port
that sits on that address. The port mask does not touch `file:line`. A
profile does not repeat those. The podman `in <N>ms` strip is in the profile
because it has to happen before the duration mask, or one healthcheck flake
becomes two.

Rules do not see a missing log. `sig is None` is always `no-log`, and an
empty signature and raw text is `unknown` ("no framework marker matched").
Anything left over is `unknown` ("no rule matched").

`query_strips` are only for `check`. They run on the lowercased pasted name
and the lowercased stored signature, and the result is then reduced to
letters and digits. Podman needs them so `not ok 212 |220| podman healthcheck
in 15635ms` compares equal to `not ok |N| podman healthcheck`.

Stopwords are lowercased. Tokens shorter than three characters never
counted, so a short stopword does nothing.

## when a profile is rejected

A profile that cannot be used fails the command with one line, naming the
file and the key. No traceback.

- an unknown key, including one inside a mask or a rule
- a missing required key
- a regex that does not compile, or an empty pattern
- a bucket outside `test`, `designed`, `infra`, `no-log`, `unknown`
- a `profile` value that is not a plain name (`podman`, `generic`, `my-ci`)
- a name that does not resolve to a file

`flaketriage.toml` may also name the CI provider. `profile` is still required
when the file exists. The other keys are optional:

```toml
profile = "gitlab"
provider = "github"          # or gitlab; default github
gitlab_url = "https://gitlab.example.com"
gitlab_source = "push"       # only with provider = "gitlab"
gitlab_ref = "main"          # only with provider = "gitlab"
```

`provider` is `github` or `gitlab`. A GitLab key without `provider = "gitlab"`
is rejected. `gitlab_url` is the instance, not a token; the token stays in
`GITLAB_TOKEN`. Command-line flags override these keys. docs/gitlab.md is
the rest of that setup.

## still hard-coded

Two podman details are not in the profile yet.

- Journal artifact names. The job `sys local rootless debian-sid / lima`
  looks for `journal-sys-local-rootless-debian-sid.log` and
  `sys-local-rootless-debian-sid.logs`.
- The aggregate job prefix `total `, which scan and corroborate skip so a
  gate job is not counted as its own flake.

Moving either is a follow-up.
