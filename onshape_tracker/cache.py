"""Keeps document history between runs, so a rerun only asks Onshape for edits made since the last one.

History never changes once written, so cached edits stay valid; only new edits need fetching.
Nothing is ever dropped: the file is a growing archive of every edit the tracker has read.
"""

import json
import os
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .config import PROJECT_ROOT
from .onshape import History, HistoryEntry, parse_time

CACHE_PATH = PROJECT_ROOT / "history-cache.json"
VERSION = 1


def load(path: Path = CACHE_PATH) -> dict[str, History]:
    """Cached history by document ID; empty if the file is missing.

    An unreadable file is renamed rather than left to be overwritten, since it may hold
    history that Onshape would charge many calls to read again.
    """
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
        aside = path.with_name(f"{path.name}.unreadable-{datetime.now():%Y%m%d-%H%M%S}")
        os.replace(path, aside)
        print(f"Couldn't read the history cache ({err!r}); moved it to {aside.name} and started a new one", file=sys.stderr)
        return {}


def merge(archive: dict[str, History], fresh: dict[str, History]) -> dict[str, History]:
    """`archive` updated with `fresh`, keeping archived edits that `fresh` didn't read again."""
    merged = dict(archive)
    for document_id, history in fresh.items():
        old = archive.get(document_id)
        if old is not None and old is not history and old.workspace_id == history.workspace_id:
            history = replace(history, entries={**old.entries, **history.entries})
        merged[document_id] = history
    return merged


def save(histories: dict[str, History], path: Path = CACHE_PATH) -> None:
    """Write every cached document's history."""
    documents = {
        document_id: {
            "workspaceId": history.workspace_id,
            "modifiedAt": history.modified_at.isoformat() if history.modified_at else None,
            "completeFrom": history.complete_from.isoformat(),
            "entries": [e.to_json() for e in sorted(history.entries.values(), key=lambda e: e.date)],
        }
        for document_id, history in histories.items()
    }
    # Write a temporary file and rename it, so an interrupted run can't leave half a cache.
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(json.dumps({"version": VERSION, "documents": documents}))
        os.replace(temp, path)
    except OSError as err:
        print(f"Could not save the history cache to {path}: {err}", file=sys.stderr)
