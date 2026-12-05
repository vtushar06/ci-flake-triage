"""Caps for untrusted CI artifacts.

A test report is uploaded by the workflow under test, so it is not a
trusted input. The caps keep one hostile artifact from filling memory
or the ledger. They are arguments, not module globals, so a test can
shrink them and a caller can raise them.
"""

from __future__ import annotations

from dataclasses import dataclass

_FIELDS = (
    "max_bytes",
    "max_member_bytes",
    "max_artifact_members",
    "max_cases",
    "max_depth",
    "max_attributes",
    "max_attr_chars",
    "max_capture_chars",
    "max_message_chars",
    "max_field_chars",
    "max_line_bytes",
    "max_element_bytes",
    "max_output_head",
    "max_output_tail",
    "max_prolog_bytes",
    "max_json_depth",
    "max_labels",
    "max_directory_files",
)


@dataclass(frozen=True, slots=True)
class Limits:
    """Every bound the parsers and the ingest path enforce."""

    max_bytes: int = 64 * 1024 * 1024
    max_member_bytes: int = 64 * 1024 * 1024
    max_artifact_members: int = 5_000
    max_cases: int = 100_000
    max_depth: int = 48
    max_attributes: int = 64
    max_attr_chars: int = 64 * 1024
    max_capture_chars: int = 16 * 1024
    max_message_chars: int = 8 * 1024
    max_field_chars: int = 2_000
    max_line_bytes: int = 1024 * 1024
    max_element_bytes: int = 4 * 1024 * 1024
    max_output_head: int = 4 * 1024
    max_output_tail: int = 12 * 1024
    max_prolog_bytes: int = 1024 * 1024
    max_json_depth: int = 64
    max_labels: int = 20
    max_directory_files: int = 10_000

    def __post_init__(self) -> None:
        for name in _FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
