import unittest

import pytest
from flaketriage.model import parse_verdict, verify_deciding_line

CAUSES = {"race": "", "infra": "", "unknown": ""}


class TestVerdictParsing(unittest.TestCase):
    def test_valid_json_accepted(self) -> None:
        verdict = parse_verdict(
            '{"cause": "race", "confidence": "high", "deciding_line": "x"}',
            CAUSES,
        )
        self.assertEqual(verdict["cause"], "race")

    def test_prose_wrapped_json_accepted(self) -> None:
        verdict = parse_verdict(
            'Sure! Here is my answer: {"cause": "infra", "confidence": "low", "deciding_line": ""}'
            " hope that helps",
            CAUSES,
        )
        self.assertEqual(verdict["cause"], "infra")

    def test_invalid_label_becomes_unknown(self) -> None:
        verdict = parse_verdict(
            '{"cause": "gremlins", "confidence": "high", "deciding_line": ""}',
            CAUSES,
        )
        self.assertEqual(verdict["cause"], "unknown")
        self.assertEqual(verdict["note"], "invalid label")

    def test_garbage_becomes_unknown_not_crash(self) -> None:
        verdict = parse_verdict("I cannot answer that", CAUSES)
        self.assertEqual(verdict["cause"], "unknown")


class TestDecidingLine(unittest.TestCase):
    def test_hallucinated_quote_downgrades_to_unknown(self) -> None:
        verdict = {"cause": "race", "confidence": "high", "deciding_line": "made up line"}
        out = verify_deciding_line(verdict, "real evidence only here")
        self.assertEqual(out["cause"], "unknown")

    def test_real_quote_passes(self) -> None:
        verdict = {"cause": "race", "confidence": "high", "deciding_line": "unlinkat /x failed"}
        out = verify_deciding_line(verdict, "before\nunlinkat /x failed\nafter")
        self.assertEqual(out["cause"], "race")


def test_real_urlopen_is_refused() -> None:
    import urllib.request

    with pytest.raises(AssertionError, match="network"):
        urllib.request.urlopen("http://example.com")
