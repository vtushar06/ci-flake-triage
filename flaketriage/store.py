"""Load and save the corpus.

Writes go to a sibling temporary file and then replace the real one, so a
crash mid-write cannot leave a half-written corpus. The bytes are
``json.dump(..., indent=1)``, which is what the corpus on disk already is.
"""

import json
import os
from typing import cast

from .paths import corpus_path
from .types import Corpus


def empty_state() -> Corpus:
    return {"repo": None, "workflow": None, "runs": {}, "flakes": []}


def load_state() -> Corpus:
    path = corpus_path()
    if not path.is_file():
        return empty_state()
    with path.open(encoding="utf-8") as handle:
        return cast(Corpus, json.load(handle))


def save_state(state: Corpus) -> None:
    path = corpus_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=1)
    os.replace(temporary, path)
