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
