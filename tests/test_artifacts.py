import io
import zipfile

import pytest
from flaketriage.artifacts import fetch
from flaketriage.paths import journals_dir
from flaketriage.store import save_state

from tests import fakegh

JOB = "sys local rootless debian-sid / lima"
ARTIFACT = "journal-sys-local-rootless-debian-sid.log"


def _corpus() -> None:
    save_state(
        {
            "repo": "o/r",
            "workflow": "ci.yml",
            "runs": {},
            "flakes": [
                {
                    "run_id": "9",
                    "job_id": 3,
                    "job": JOB,
                    "date": "2026-08-01",
                }
            ],
        }
    )


def test_no_matching_artifact_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus()
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/9/artifacts": {
                "artifacts": [
                    {"name": "unrelated.txt", "created_at": "2026-08-01T00:00:00Z", "id": 1}
                ]
            }
        },
    )
    messages: list[str] = []
    assert fetch("3", log=messages.append) is None
    assert any("no artifact named" in message for message in messages)


def test_empty_download_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus()
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/9/artifacts": {
                "artifacts": [
                    {
                        "name": ARTIFACT,
                        "created_at": "2026-08-01T00:00:00Z",
                        "expired": False,
                        "id": 4,
                    }
                ]
            },
            "repos/o/r/actions/artifacts/4/zip": b"",
        },
    )
    messages: list[str] = []
    assert fetch("3", log=messages.append) is None
    assert any("download failed" in message for message in messages)


def test_unknown_job_does_not_call_github() -> None:
    save_state({"repo": "o/r", "workflow": "ci.yml", "runs": {}, "flakes": []})
    assert fetch("999", log=lambda *_args: None) is None


def test_expired_artifact_names_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus()
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/9/artifacts": {
                "artifacts": [
                    {
                        "name": ARTIFACT,
                        "created_at": "2026-08-01T00:00:00Z",
                        "expired": True,
                        "id": 1,
                    }
                ]
            }
        },
    )
    messages: list[str] = []
    assert fetch("3", log=messages.append) is None
    assert any(ARTIFACT in message and "expired" in message for message in messages)


def _zip(*members: tuple[str, bytes]) -> bytes:
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as archive:
        for name, payload in members:
            archive.writestr(name, payload)
    return blob.getvalue()


def test_fetch_reads_the_named_member_not_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus()
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/9/artifacts": {
                "artifacts": [
                    {
                        "name": ARTIFACT,
                        "created_at": "2026-08-01T00:00:00Z",
                        "expired": False,
                        "id": 4,
                    }
                ]
            },
            "repos/o/r/actions/artifacts/4/zip": _zip(
                ("not-the-journal.txt", b"DECOY"),
                (f"nested/{ARTIFACT}", b"JOURNAL"),
            ),
        },
    )
    path = fetch("3", log=lambda *_args: None)
    assert path is not None
    assert (journals_dir() / "3.log").read_bytes() == b"JOURNAL"


def test_fetch_takes_the_earliest_artifact(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus()
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/9/artifacts": {
                "artifacts": [
                    {
                        "name": ARTIFACT,
                        "created_at": "2026-08-02T00:00:00Z",
                        "expired": False,
                        "id": 8,
                    },
                    {
                        "name": ARTIFACT,
                        "created_at": "2026-08-01T00:00:00Z",
                        "expired": False,
                        "id": 7,
                    },
                ]
            },
            "repos/o/r/actions/artifacts/7/zip": _zip((ARTIFACT, b"EARLY")),
            "repos/o/r/actions/artifacts/8/zip": _zip((ARTIFACT, b"LATE")),
        },
    )
    messages: list[str] = []
    path = fetch("3", log=messages.append)
    assert path is not None
    assert (journals_dir() / "3.log").read_bytes() == b"EARLY"
    assert any("earliest" in message for message in messages)


def test_archive_without_the_named_member_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus()
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/9/artifacts": {
                "artifacts": [
                    {
                        "name": ARTIFACT,
                        "created_at": "2026-08-01T00:00:00Z",
                        "expired": False,
                        "id": 4,
                    }
                ]
            },
            "repos/o/r/actions/artifacts/4/zip": _zip(("a.txt", b"no"), ("b.txt", b"also no")),
        },
    )
    messages: list[str] = []
    assert fetch("3", log=messages.append) is None
    assert any("no member" in message for message in messages)
    assert not journals_dir().exists() or list(journals_dir().iterdir()) == []


def test_bad_zip_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus()
    fakegh.install(
        monkeypatch,
        {
            "repos/o/r/actions/runs/9/artifacts": {
                "artifacts": [
                    {
                        "name": ARTIFACT,
                        "created_at": "2026-08-01T00:00:00Z",
                        "expired": False,
                        "id": 4,
                    }
                ]
            },
            "repos/o/r/actions/artifacts/4/zip": b"this is not a zip",
        },
    )
    messages: list[str] = []
    assert fetch("3", log=messages.append) is None
    assert any("not a zip" in message for message in messages)
