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


def test_fetch_writes_the_first_zip_member(monkeypatch: pytest.MonkeyPatch) -> None:
    _corpus()
    blob = io.BytesIO()
    with zipfile.ZipFile(blob, "w") as archive:
        archive.writestr("first.log", b"from the first member")
        archive.writestr("second.log", b"from the second")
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
            "repos/o/r/actions/artifacts/4/zip": blob.getvalue(),
        },
    )
    path = fetch("3", log=lambda *_args: None)
    assert path is not None
    assert (journals_dir() / "3.log").read_bytes() == b"from the first member"
