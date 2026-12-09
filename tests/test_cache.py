from datetime import datetime, timedelta, timezone

from onshape_tracker import cache
from onshape_tracker.onshape import EARLIEST, History, HistoryEntry

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)


def history(*days_ago: float, complete_from: datetime = EARLIEST, workspace: str = "ws") -> History:
    entries = [HistoryEntry(f"mv{d}", NOW - timedelta(days=d), "u1", "Marcus Fang", "edit") for d in days_ago]
    return History(workspace, {e.microversion_id: e for e in entries}, complete_from, modified_at=NOW)


def test_round_trip_keeps_everything(tmp_path):
    path = tmp_path / "cache.json"
    saved = {"d1": history(0, 1.5, 400, complete_from=NOW - timedelta(days=500)), "d2": history(900)}
    cache.save(saved, path)
    assert cache.load(path) == saved
    assert not path.with_name(path.name + ".tmp").exists()


def test_missing_or_wrong_version_cache_is_empty(tmp_path):
    path = tmp_path / "cache.json"
    assert cache.load(path) == {}
    path.write_text('{"version": 0, "documents": {}}')
    assert cache.load(path) == {}


def test_unreadable_cache_is_moved_aside_not_overwritten(tmp_path):
    path = tmp_path / "cache.json"
    path.write_text("{not json")
    assert cache.load(path) == {}
    assert not path.exists()
    [aside] = tmp_path.glob("cache.json.unreadable-*")
    assert aside.read_text() == "{not json"


def test_merge_keeps_archived_edits_a_refresh_did_not_reread():
    archive = {"d1": history(1, 100), "d2": history(5), "d3": history(2, workspace="old")}
    fresh = {"d1": history(0, 1, complete_from=NOW - timedelta(days=7)), "d3": history(0)}
    merged = cache.merge(archive, fresh)
    assert set(merged["d1"].entries) == {"mv0", "mv1", "mv100"}
    assert merged["d1"].complete_from == NOW - timedelta(days=7)
    assert merged["d2"] is archive["d2"]
    assert set(merged["d3"].entries) == {"mv0"}  # a different workspace replaces the old one
