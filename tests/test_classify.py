import unittest

from flaketriage.classify import classify


class TestClassify(unittest.TestCase):
    def test_bats_is_test(self) -> None:
        bucket, _why = classify("not ok |N| podman healthcheck")
        self.assertEqual(bucket, "test")

    def test_make_gate_is_designed(self) -> None:
        bucket, _why = classify("make: *** [TARGET] Error 1")
        self.assertEqual(bucket, "designed")

    def test_arch_mismatch_is_infra(self) -> None:
        raw = "retrieved architecture x86_64 does not match target architecture arm64"
        bucket, _why = classify("", raw=raw)
        self.assertEqual(bucket, "infra")

    def test_missing_log_is_no_log(self) -> None:
        bucket, _why = classify(None)
        self.assertEqual(bucket, "no-log")

    def test_unmatched_is_unknown_not_guessed(self) -> None:
        bucket, _why = classify("")
        self.assertEqual(bucket, "unknown")

    def test_infra_line_reaches_the_infra_bucket(self) -> None:
        raw = "Fatal error: retrieved architecture x86_64 does not match target architecture arm64"
        bucket, _why = classify("", raw=raw)
        self.assertEqual(bucket, "infra")
