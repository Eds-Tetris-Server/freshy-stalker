"""Keeps document history between runs, so a rerun only asks Onshape for edits made since the last one.

History never changes once written, so cached edits stay valid; only new edits need fetching.
"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from .config import PROJECT_ROOT
from .onshape import History, HistoryEntry, parse_time

CACHE_PATH = PROJECT_ROOT / "history-cache.json"
VERSION = 1
KEEP = timedelta(days=30)  # how much history to keep when the report window is shorter


def load(path: Path = CACHE_PATH) -> dict[str, History]:
    """Cached history by document ID; empty if the file is missing or unreadable."""
    try:
        data = json.loads(path.read_text())
        if data.get("version") != VERSION:
            return {}
        return {
            document_id: History(
                workspace_id=h["workspaceId"],
                entries={e["microversionId"]: HistoryEntry.from_json(e) for e in h["entries"]},
                complete_from=datetime.fromisoformat(h["completeFrom"]),
                modified_at=parse_time(h["modifiedAt"]),
            )
            for document_id, h in data["documents"].items()
        }
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError, AttributeError) as err:
        print(f"Ignoring unreadable history cache {path}: {err!r}", file=sys.stderr)
        return {}


def save(histories: dict[str, History], keep_after: datetime, path: Path = CACHE_PATH) -> None:
    """Write the cache, dropping edits older than `keep_after` and documents left with none."""
    documents = {}
    for document_id, history in histories.items():
        kept = history.since(keep_after)
        if kept:
            documents[document_id] = {
                "workspaceId": history.workspace_id,
                "modifiedAt": history.modified_at.isoformat() if history.modified_at else None,
                "completeFrom": max(history.complete_from, keep_after).isoformat(),
                "entries": [e.to_json() for e in kept],
            }
    # Write a temporary file and rename it, so an interrupted run can't leave half a cache.
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(json.dumps({"version": VERSION, "documents": documents}))
        os.replace(temp, path)
    except OSError as err:
        print(f"Could not save the history cache to {path}: {err}", file=sys.stderr)
