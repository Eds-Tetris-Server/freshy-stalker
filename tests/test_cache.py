from datetime import datetime, timedelta, timezone

from onshape_tracker import cache
from onshape_tracker.onshape import EARLIEST, History, HistoryEntry

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)


def history(*days_ago: float, complete_from: datetime = EARLIEST) -> History:
    entries = [HistoryEntry(f"mv{d}", NOW - timedelta(days=d), "u1", "Marcus Fang", "edit") for d in days_ago]
    return History("ws", {e.microversion_id: e for e in entries}, complete_from, modified_at=NOW)


def test_round_trip(tmp_path):
    path = tmp_path / "cache.json"
    keep_after = NOW - timedelta(days=30)
    saved = {"d1": history(0, 1.5, 3, complete_from=NOW - timedelta(days=40))}
    cache.save(saved, keep_after, path)
    assert cache.load(path) == {"d1": history(0, 1.5, 3, complete_from=keep_after)}
    assert not path.with_name(path.name + ".tmp").exists()


def test_save_drops_old_edits_and_idle_documents(tmp_path):
    path = tmp_path / "cache.json"
    cache.save({"d1": history(1, 45), "d2": history(50, 60)}, NOW - timedelta(days=30), path)
    loaded = cache.load(path)
    assert list(loaded) == ["d1"]
    assert list(loaded["d1"].entries) == ["mv1"]
    assert loaded["d1"].complete_from == NOW - timedelta(days=30)  # the dropped edits are no longer covered


def test_missing_or_unreadable_cache_is_empty(tmp_path):
    path = tmp_path / "cache.json"
    assert cache.load(path) == {}
    path.write_text("{not json")
    assert cache.load(path) == {}
    path.write_text('{"version": 0, "documents": {}}')
    assert cache.load(path) == {}
