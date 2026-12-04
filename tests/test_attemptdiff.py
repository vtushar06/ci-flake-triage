import unittest

from flaketriage.attemptdiff import diff


class TestAttemptDiff(unittest.TestCase):
    def test_unique_failing_lines_survive_shared_noise(self) -> None:
        fail = (
            "2026-01-01T00:00:00.0Z shared setup\n"
            "2026-01-01T00:00:01.0Z not ok 5 |100| t\n"
            "2026-01-01T00:00:02.0Z unlinkat /x: read-only file system\n"
        )
        ok = "2026-01-01T00:00:00.0Z shared setup\n2026-01-01T00:00:01.0Z ok 5 |100| t\n"
        lines = diff(fail, ok)
        self.assertTrue(any("read-only file system" in line for line in lines))
        self.assertFalse(any("shared setup" in line for line in lines))

    def test_missing_pass_log_yields_everything_marked(self) -> None:
        lines = diff("2026-01-01T00:00:01.0Z not ok 5 |100| t\n", "")
        self.assertTrue(lines)

    def test_infrastructure_chatter_is_dropped(self) -> None:
        fail = "not ok 1 the test\nRunner name: abc\nlowercase signal from the test"
        lines = diff(fail, "ok 1 the test\n")
        self.assertTrue(any("lowercase signal" in line for line in lines))
        self.assertFalse(any("runner name" in line.lower() for line in lines))

    def test_all_caps_banner_is_dropped(self) -> None:
        lines = diff("SOME ALL CAPS LABEL\nlowercase signal\n", "")
        self.assertEqual(lines, ["lowercase signal"])

    def test_lines_outside_the_failure_window_are_ignored(self) -> None:
        # [FAIL] survives normalise, so it still anchors the window. A bats
        # "not ok N" line does not: normalise rewrites the number first.
        early = [f"early unique {i}" for i in range(450)]
        fail = "\n".join([*early, "[FAIL] the test", "close unique"]) + "\n"
        lines = diff(fail, "", window=400)
        self.assertTrue(any("close unique" in line for line in lines))
        self.assertFalse(any(line == "early unique 0" for line in lines))
        # the window is 400 lines, then max_lines keeps the tail, so a line
        # just before the marker survives and one near the start does not
        self.assertTrue(any(line == "early unique 449" for line in lines))
        self.assertFalse(any(line == "early unique 60" for line in lines))

    def test_max_lines_keeps_the_tail_of_the_window(self) -> None:
        body = [f"unique detail {i:02d}" for i in range(30)] + ["not ok 1 thing"]
        lines = diff("\n".join(body) + "\n", "", max_lines=5)
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[-1], "not ok thing")
        self.assertNotIn("unique detail 00", lines)
        self.assertIn("unique detail 26", lines)


def test_render_fetches_the_passing_attempt_through_the_fake_api(monkeypatch: object) -> None:
    from flaketriage.attemptdiff import render
    from flaketriage.store import save_state

    from tests import fakegh

    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {
                    "run_id": "99",
                    "job_id": "10",
                    "job": "sys / lima",
                    "date": "2026-08-01",
                }
            ],
        }
    )
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/jobs/10/logs": (
                "2026-01-01T00:00:01.0Z not ok 5 |100| t\n"
                "2026-01-01T00:00:02.0Z unlinkat /x: read-only file system\n"
            ),
            "repos/o/r/actions/jobs/11/logs": "2026-01-01T00:00:01.0Z ok 5 |100| t\n",
            "repos/o/r/actions/runs/99": {"run_attempt": 2},
            "repos/o/r/actions/runs/99/attempts/2/jobs": {
                "jobs": [{"name": "sys / lima", "id": 11}]
            },
        },
    )
    messages: list[str] = []
    lines = render("10", log=messages.append)
    assert lines is not None
    assert any("read-only file system" in line for line in lines)
    assert any("failing attempt" in message for message in messages)


def test_render_says_when_the_job_or_the_passing_log_is_missing(monkeypatch: object) -> None:
    from flaketriage.attemptdiff import render
    from flaketriage.store import save_state

    from tests import fakegh

    save_state({"repo": "o/r", "workflow": "ci.yml", "runs": {}, "flakes": []})
    messages: list[str] = []
    assert render("10", log=messages.append) is None
    assert messages == ["job 10 is not in the corpus"]

    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [{"run_id": "99", "job_id": "10", "job": "sys / lima", "date": "2026-08-01"}],
        }
    )
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/jobs/10/logs": "not ok 1 t\nboom\n",
            "repos/o/r/actions/runs/99": {"run_attempt": 2},
            "repos/o/r/actions/runs/99/attempts/2/jobs": {"jobs": []},
        },
    )
    messages.clear()
    assert render("10", log=messages.append) is None
    assert any("passing attempt" in message for message in messages)
