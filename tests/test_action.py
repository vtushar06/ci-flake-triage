"""The composite action builds argv without a shell, and the workflows stay pinned.

The workflow files are parsed with tests/workflow_yaml.py. Nothing here calls
gh or the network. The offline report test drives the real CLI in-process.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from flaketriage import actionrun
from flaketriage.actionrun import ActionUsageError, build_invocations, default_runner, main

from tests.workflow_yaml import YAMLError, load

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "action.yml"
SMOKE = ROOT / ".github" / "workflows" / "action-smoke.yml"
EXAMPLE = ROOT / "examples" / "workflows" / "flake-triage.yml"
DOCS = ROOT / "docs" / "action.md"

# Release commits reviewed for this change, not tag objects.
EXPECTED_PINS = {
    "actions/checkout": ("3d3c42e5aac5ba805825da76410c181273ba90b1", "v7.0.1"),
    "actions/setup-python": ("6d4fd22b20465ccc0f7354476588e8df7c9ca0e0", "v7.1.0"),
    "actions/upload-artifact": ("cf430e030ddbb5b0abf93d22962f4752f3646cd9", "v7.0.2"),
    "actions/cache": ("55cc8345863c7cc4c66a329aec7e433d2d1c52a9", "v6.1.0"),
}

_SHA = re.compile(r"^[0-9a-f]{40}$")


def _env(**overrides: str) -> dict[str, str]:
    env = {
        actionrun.ENV_REPO: "example/repo",
        actionrun.ENV_WORKFLOW: "ci.yml",
        actionrun.ENV_DATA_DIR: "/work",
        actionrun.ENV_COMMANDS: "report --no-issues",
    }
    env.update(overrides)
    return env


def _argv(
    line: str,
    *,
    repo: str = "example/repo",
    workflow: str = "ci.yml",
    data_dir: str = "/work",
) -> list[str]:
    built = build_invocations(
        actionrun.parse_commands(line),
        repo=repo,
        workflow=workflow,
        data_dir=data_dir,
        interpreter="python",
    )
    assert len(built) == 1
    return built[0]


def _as_map(value: object, label: str) -> dict[str, object]:
    assert isinstance(value, dict), f"{label} is {type(value).__name__}, not a mapping"
    return value


def _as_list(value: object, label: str) -> list[object]:
    assert isinstance(value, list), f"{label} is {type(value).__name__}, not a list"
    return value


def _load(path: Path) -> dict[str, object]:
    return _as_map(load(path.read_text(encoding="utf-8")), str(path))


def _steps(doc: dict[str, object], job: str) -> list[dict[str, object]]:
    jobs = _as_map(doc["jobs"], "jobs")
    body = _as_map(jobs[job], job)
    steps = _as_list(body["steps"], f"{job}.steps")
    return [_as_map(step, "step") for step in steps]


def test_parser_keeps_on_and_false_as_strings() -> None:
    doc = _as_map(
        load("on:\n  pull_request:\n  push:\n    branches:\n      - main\nflag: false\n"),
        "doc",
    )
    assert "on" in doc
    assert doc["flag"] == "false"
    on_map = _as_map(doc["on"], "on")
    assert on_map["pull_request"] is None
    assert _as_list(_as_map(on_map["push"], "push")["branches"], "branches") == ["main"]


def test_parser_literal_block_and_folded_strip() -> None:
    doc = _as_map(
        load("default: |\n  scan\n  extract\n\ndescription: >-\n  one\n  two\n"),
        "doc",
    )
    assert doc["default"] == "scan\nextract\n"
    assert doc["description"] == "one two"


def test_parser_strips_an_inline_comment_and_unquotes() -> None:
    doc = _as_map(
        load('uses: actions/setup-python@abc # v7.1.0\nversion: "3.12"\n'),
        "doc",
    )
    assert doc["uses"] == "actions/setup-python@abc"
    assert doc["version"] == "3.12"


def test_parser_rejects_a_duplicate_key() -> None:
    with pytest.raises(YAMLError, match="duplicate"):
        load("a: 1\na: 2\n")


def test_parse_commands_skips_blanks_comments_and_keeps_quotes() -> None:
    commands = actionrun.parse_commands(
        '\n# backfill\r\nscan --limit 5\r\n\ncheck "podman healthcheck"\n'
    )
    assert commands == [["scan", "--limit", "5"], ["check", "podman healthcheck"]]


def test_build_rejects_an_empty_command_list() -> None:
    with pytest.raises(ActionUsageError, match="empty"):
        build_invocations([], repo="o/r", workflow="ci.yml", data_dir="/work")


def test_parse_commands_rejects_empty_and_unbalanced_quotes() -> None:
    with pytest.raises(ActionUsageError, match="empty"):
        actionrun.parse_commands("\n# nothing\n")
    with pytest.raises(ActionUsageError, match="parse"):
        actionrun.parse_commands('report "unterminated')


def test_prefix_isolates_the_interpreter_and_places_data_dir() -> None:
    argv = _argv("report --no-issues")
    assert argv == [
        "python",
        "-P",
        "-m",
        "flaketriage",
        "--data-dir",
        "/work",
        "report",
        "--no-issues",
    ]


def test_bare_scan_inserts_the_inputs_before_flags() -> None:
    argv = _argv("scan --limit 5 --created 2026-01-01..2026-02-01")
    assert argv[6:] == [
        "scan",
        "example/repo",
        "ci.yml",
        "--limit",
        "5",
        "--created",
        "2026-01-01..2026-02-01",
    ]


def test_scan_keeps_an_explicit_target_and_equals_form_flags() -> None:
    argv = _argv("scan other/name build.yaml --limit=2", repo="ignored/repo")
    assert argv[6:] == ["scan", "other/name", "build.yaml", "--limit=2"]


def test_scan_accepts_an_end_of_flags_marker() -> None:
    argv = _argv("scan -- example/repo ci.yml")
    assert argv[6:] == ["scan", "example/repo", "ci.yml"]


@pytest.mark.parametrize(
    "line",
    [
        "scan only-one",
        "scan a/b ci.yml extra",
        "scan --limit",
        "report --data-dir /tmp --no-issues",
        "report --data-dir=/tmp",
    ],
)
def test_malformed_command_lines_are_usage_errors(line: str) -> None:
    with pytest.raises(ActionUsageError):
        _argv(line)


@pytest.mark.parametrize(
    ("repo", "workflow"),
    [
        ("noslash", "ci.yml"),
        ("a/b/c", "ci.yml"),
        ("../etc", "ci.yml"),
        ("example/repo", "../ci.yml"),
        ("example/repo", "not-a-workflow"),
        ("example/repo", "nested/ci.yml"),
    ],
)
def test_bad_scan_targets_are_usage_errors(repo: str, workflow: str) -> None:
    with pytest.raises(ActionUsageError):
        _argv("scan", repo=repo, workflow=workflow)


@pytest.mark.parametrize("data_dir", ["", "   ", "--help", "/tmp/a\n/tmp/b", "/tmp/a\x00b"])
def test_bad_data_dir_is_a_usage_error(data_dir: str) -> None:
    with pytest.raises(ActionUsageError):
        _argv("report", data_dir=data_dir)


def test_shell_metacharacters_stay_in_the_argv() -> None:
    quoted = _argv('report "$(touch /tmp/pwned)"')
    assert quoted[6:] == ["report", "$(touch /tmp/pwned)"]
    chained = _argv("report --no-issues; echo pwned")
    assert chained[6:] == ["report", "--no-issues;", "echo", "pwned"]


def test_quarantine_and_analyze_lines_keep_their_flags() -> None:
    built = build_invocations(
        actionrun.parse_commands(
            "quarantine --no-issues -o quarantine.toml\n"
            "quarantine check quarantine.toml\n"
            "analyze --evidence context --limit 1\n"
        ),
        repo="example/repo",
        workflow="ci.yml",
        data_dir="/work",
        interpreter="python",
    )
    assert [argv[6:] for argv in built] == [
        ["quarantine", "--no-issues", "-o", "quarantine.toml"],
        ["quarantine", "check", "quarantine.toml"],
        ["analyze", "--evidence", "context", "--limit", "1"],
    ]


def test_export_line_keeps_its_flags() -> None:
    argv = _argv("export --format sarif --since 2026-01-01 -o reports/flakes.sarif")
    assert argv[6:] == [
        "export",
        "--format",
        "sarif",
        "--since",
        "2026-01-01",
        "-o",
        "reports/flakes.sarif",
    ]


def test_non_scan_commands_do_not_gain_a_repository() -> None:
    built = build_invocations(
        actionrun.parse_commands("extract --retry-no-log\nweekly\n"),
        repo="example/repo",
        workflow="ci.yml",
        data_dir="/work",
        interpreter="python",
    )
    assert [argv[6:] for argv in built] == [["extract", "--retry-no-log"], ["weekly"]]


def test_reports_dir_is_under_the_workspace() -> None:
    assert actionrun.reports_dir("/work") == "/work/reports"
    assert actionrun.reports_dir("  /work  ") == "/work/reports"


def test_main_stops_after_the_first_failure_and_hides_the_token() -> None:
    calls: list[list[str]] = []

    def runner(argv: Sequence[str]) -> int:
        calls.append(list(argv))
        return 7

    env = _env(FLAKETRIAGE_ACTION_COMMANDS="extract\nreport")
    env["GH_TOKEN"] = "super-secret-token"
    assert main(env=env, runner=runner) == 7
    assert len(calls) == 1
    assert calls[0][6:] == ["extract"]
    flat = " ".join(arg for argv in calls for arg in argv)
    assert "super-secret-token" not in flat


def test_usage_error_does_not_run_or_publish(tmp_path: Path) -> None:
    output = tmp_path / "github-output.txt"
    calls: list[list[str]] = []
    env = _env(FLAKETRIAGE_ACTION_COMMANDS="# nothing\n")
    env["GITHUB_OUTPUT"] = str(output)
    code = main(env=env, runner=lambda argv: calls.append(list(argv)) or 0)
    assert code == 2
    assert calls == []
    assert not output.exists()


def test_main_publishes_reports_dir_before_running(tmp_path: Path) -> None:
    output = tmp_path / "github-output.txt"
    seen: list[list[str]] = []

    def runner(argv: Sequence[str]) -> int:
        seen.append(list(argv))
        assert output.is_file()
        return 0

    env = _env()
    env["GITHUB_OUTPUT"] = str(output)
    assert main(env=env, runner=runner) == 0
    assert seen[0][4:6] == ["--data-dir", "/work"]
    text = output.read_text(encoding="utf-8")
    marker = text.splitlines()[0].split("<<", 1)[1]
    assert text == f"reports-dir<<{marker}\n/work/reports\n{marker}\n"


def test_missing_interpreter_is_exit_1() -> None:
    def runner(argv: Sequence[str]) -> int:
        raise FileNotFoundError(argv[0])

    assert main(env=_env(), runner=runner) == 1


def test_default_runner_executes_the_argv_without_a_shell() -> None:
    code = default_runner(
        [
            sys.executable,
            "-c",
            "import sys; sys.exit(0 if sys.argv[1] == 'ok' else 4)",
            "ok",
        ]
    )
    assert code == 0


def test_default_commands_match_the_action_file() -> None:
    action = _load(ACTION)
    inputs = _as_map(action["inputs"], "inputs")
    assert set(inputs) == {"repo", "workflow", "token", "data-dir", "commands"}
    default = _as_map(inputs["commands"], "commands")["default"]
    assert isinstance(default, str)
    built = build_invocations(
        actionrun.parse_commands(default),
        repo="o/r",
        workflow="ci.yml",
        data_dir="/data",
        interpreter="python",
    )
    assert [argv[6:] for argv in built] == [
        ["scan", "o/r", "ci.yml"],
        ["extract"],
        ["report"],
        ["weekly"],
        ["propose"],
    ]


def test_action_is_a_composite_and_passes_inputs_through_the_environment() -> None:
    action = _load(ACTION)
    runs = _as_map(action["runs"], "runs")
    assert runs["using"] == "composite"
    steps = [_as_map(step, "step") for step in _as_list(runs["steps"], "steps")]
    for step in steps:
        if "run" in step:
            assert isinstance(step["run"], str)
            assert "${{" not in step["run"]
            assert step["shell"] == "bash"
    install = steps[1]
    install_env = _as_map(install["env"], "install env")
    assert install_env[actionrun.ENV_ACTION_PATH] == "${{ github.action_path }}"
    assert "--no-cache-dir" in str(install["run"])
    run = next(step for step in steps if step.get("id") == "run")
    run_env = _as_map(run["env"], "run env")
    assert run_env["GH_TOKEN"] == "${{ inputs['token'] }}"
    assert run_env[actionrun.ENV_REPO] == "${{ inputs['repo'] }}"
    assert run_env[actionrun.ENV_WORKFLOW] == "${{ inputs['workflow'] }}"
    assert run_env[actionrun.ENV_DATA_DIR] == "${{ inputs['data-dir'] }}"
    assert run_env[actionrun.ENV_COMMANDS] == "${{ inputs['commands'] }}"
    assert run["run"] == "python -P -m flaketriage.actionrun"
    setup = steps[0]
    assert setup["with"] == {"python-version": "3.12"}
    outputs = _as_map(action["outputs"], "outputs")
    reports = _as_map(outputs["reports-dir"], "reports-dir")
    assert reports["value"] == "${{ steps.run.outputs['reports-dir'] }}"


def test_smoke_workflow_reports_offline_from_a_copy_of_the_corpus() -> None:
    doc = _load(SMOKE)
    assert _as_map(doc["permissions"], "permissions") == {"contents": "read"}
    triggers = _as_map(doc["on"], "on")
    assert "pull_request" in triggers
    branches = _as_list(_as_map(triggers["push"], "push")["branches"], "branches")
    assert branches == ["main"]
    steps = _steps(doc, "smoke")
    staging = "${{ runner.temp }}/flake-corpus"
    stage = steps[1]
    assert _as_map(stage["env"], "stage env")["STAGING"] == staging
    assert "cp -a data/." in str(stage["run"])
    action = steps[2]
    assert action["uses"] == "./"
    assert action["id"] == "triage"
    entered = _as_map(action["with"], "with")
    assert entered["commands"] == "report --no-issues"
    assert entered["token"] == "offline"
    assert entered["data-dir"] == staging
    assert "scan" not in str(entered["commands"])
    assert "extract" not in str(entered["commands"])
    verify = steps[3]
    verify_env = _as_map(verify["env"], "verify env")
    assert verify_env["STAGING"] == staging
    assert verify_env["REPORTS"] == "${{ steps.triage.outputs['reports-dir'] }}"
    script = str(verify["run"])
    assert "known-flakes.md" in script
    assert "known-flakes.json" in script
    assert "podman-container-tools/podman" in script


def test_example_is_a_usage_workflow_and_not_live() -> None:
    doc = _load(EXAMPLE)
    permissions = _as_map(doc["permissions"], "permissions")
    assert permissions == {"actions": "write", "contents": "read", "issues": "read"}
    steps = _steps(doc, "triage")
    action = next(step for step in steps if step.get("uses") == "vtushar06/ci-flake-triage@main")
    entered = _as_map(action["with"], "with")
    assert entered["repo"] == "${{ github.repository }}"
    assert entered["workflow"] == "ci.yml"
    assert entered["token"] == "${{ github.token }}"
    assert entered["data-dir"] == "${{ github.workspace }}"
    commands = actionrun.parse_commands(str(entered["commands"]))
    assert commands[0] == ["scan"]
    assert ["report"] in commands
    assert ["propose"] in commands
    live = {path.name for path in (ROOT / ".github" / "workflows").glob("*.yml")}
    assert "action-smoke.yml" in live
    assert "flake-triage.yml" not in live


def test_third_party_actions_are_pinned_to_the_reviewed_commits() -> None:
    seen: set[str] = set()
    for path in (ACTION, SMOKE, EXAMPLE):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"uses:\s*\S+@v\d", text), path
        lines = text.splitlines()
        for number, line in enumerate(lines, 1):
            found = re.search(r"uses:\s*(\S+)", line)
            if not found:
                continue
            token = found.group(1)
            if token.startswith("./"):
                assert path == SMOKE
                continue
            repo, _at, ref = token.partition("@")
            if repo == "vtushar06/ci-flake-triage":
                assert ref == "main"
                window = "\n".join(lines[max(0, number - 6) : number])
                assert "SHA" in window
                continue
            assert repo in EXPECTED_PINS, f"{path}:{number} unexpected {repo}"
            sha, version = EXPECTED_PINS[repo]
            assert ref == sha, f"{path}:{number}"
            assert _SHA.fullmatch(ref)
            assert f"# {version}" in line
            seen.add(repo)
    assert seen == set(EXPECTED_PINS)


def test_github_expressions_are_quoted() -> None:
    for path in (ACTION, SMOKE, EXAMPLE, DOCS):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if "${{" not in code:
                continue
            before = code[: code.index("${{")]
            assert '"' in before or "'" in before, f"{path}:{number} quotes the expression"


def test_docs_name_the_contract() -> None:
    text = DOCS.read_text(encoding="utf-8")
    for word in (
        "repo",
        "workflow",
        "token",
        "data-dir",
        "commands",
        "GH_TOKEN",
        "report --no-issues",
        "export",
        "docs/export.md",
        "docs/quarantine.md",
        "--evidence context",
        "examples/workflows/flake-triage.yml",
        ".github/workflows/action-smoke.yml",
        "PODMAN_READ_TOKEN",
    ):
        assert word in text


def test_cli_usage_error_is_propagated() -> None:
    from flaketriage.cli import main as cli_main

    def runner(argv: Sequence[str]) -> int:
        return cli_main(list(argv[argv.index("--data-dir") :]))

    assert main(env=_env(FLAKETRIAGE_ACTION_COMMANDS="nope"), runner=runner) == 2


def test_report_no_issues_reads_the_given_data_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work = tmp_path / "workspace"
    data = work / "data"
    data.mkdir(parents=True)
    signature = "not ok 1 action-smoke-marker"
    corpus = {
        "repo": "example/repo",
        "workflow": "ci.yml",
        "runs": {"1": {"attempts": 2, "created": "2026-08-01"}},
        "flakes": [
            {
                "run_id": "1",
                "job_id": 10,
                "job": "unit / test",
                "date": "2026-08-01",
                "sig": signature,
                "raw": signature,
            }
        ],
    }
    (data / "corpus.json").write_text(json.dumps(corpus), encoding="utf-8")
    repo_corpus = (ROOT / "data" / "corpus.json").read_bytes()
    repo_report = (ROOT / "reports" / "known-flakes.md").read_bytes()

    from flaketriage.cli import main as cli_main

    def runner(argv: Sequence[str]) -> int:
        return cli_main(list(argv[argv.index("--data-dir") :]))

    env = _env(
        FLAKETRIAGE_ACTION_DATA_DIR=str(work),
        FLAKETRIAGE_ACTION_COMMANDS="report --no-issues",
    )
    code = main(env=env, runner=runner)
    captured = capsys.readouterr()
    assert code == 0, captured.err + captured.out
    report = work / "reports" / "known-flakes.md"
    assert report.is_file()
    assert (work / "reports" / "known-flakes.json").is_file()
    text = report.read_text(encoding="utf-8")
    assert "# known flakes - example/repo" in text
    assert "action-smoke-marker" in text
    assert not (tmp_path / "reports").exists()
    assert (ROOT / "data" / "corpus.json").read_bytes() == repo_corpus
    assert (ROOT / "reports" / "known-flakes.md").read_bytes() == repo_report
