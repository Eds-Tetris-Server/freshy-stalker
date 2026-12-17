import collections
import json
from datetime import datetime, timedelta, timezone

import pytest

from onshape_tracker import company
from onshape_tracker.onshape import OnshapeClient, OnshapeError

T0 = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc)


def entry(i, user="u1", name="Ri'Chard Jones", minutes=None):
    return {"microversionId": f"m{i}", "date": (T0 + timedelta(minutes=i if minutes is None else minutes)).isoformat(),
            "userId": user, "username": name}


class PagedHistory(OnshapeClient):
    """Serves documenthistory like Onshape: 50 entries, newest first; /m/{id} pages start at that microversion."""

    def __init__(self, workspaces: dict[str, list[dict]], page_size=50):
        super().__init__("https://cad.example", None)
        self.workspaces, self.page_size, self.urls = workspaces, page_size, []

    def get_json(self, url, params=None):
        self.calls += 1
        self.urls.append(url)
        path = url.split("/api/")[1]
        if "/w/" in path:
            history = self.workspaces[path.split("/w/")[1].split("/")[0]]
            return history[: self.page_size]
        anchor = path.split("/m/")[1].split("/")[0]
        for history in self.workspaces.values():
            ids = [e["microversionId"] for e in history]
            if anchor in ids:
                start = ids.index(anchor)
                return history[start: start + self.page_size]
        raise AssertionError(url)


def newest_first(ids, **kw):
    return [entry(i, **kw) for i in sorted(ids, reverse=True)]


def test_reads_whole_history_across_pages():
    client = PagedHistory({"main": newest_first(range(120))})
    edits = {}
    company.read_workspace(client, "d", "main", edits, stop_at_known=False)
    assert set(edits) == {f"m{i}" for i in range(120)}
    assert client.calls == 4  # 0-49, 49-98, 98-119 with its anchor, then the anchor alone


def test_branch_stops_where_it_joins_main():
    main = newest_first(range(100))
    branch = newest_first([200, 201, 202]) + newest_first(range(60))  # branched off at m59
    client = PagedHistory({"main": main, "b": branch})
    edits = {}
    company.read_workspace(client, "d", "main", edits, stop_at_known=False)
    calls = client.calls
    company.read_workspace(client, "d", "b", edits, stop_at_known=True)
    assert {"m200", "m201", "m202"} <= set(edits) and len(edits) == 103
    assert client.calls == calls + 1


def test_update_reads_only_new_edits():
    client = PagedHistory({"main": newest_first(range(130))})
    edits = {e["microversionId"]: [e["date"], e["userId"], e["username"]] for e in newest_first(range(100))}
    company.read_workspace(client, "d", "main", edits, stop_at_known=True)
    assert len(edits) == 130 and client.calls == 1


def store(tmp_path, *records):
    for record in records:
        company.save_doc(tmp_path, record)
    company.save_document_list(tmp_path, [{"id": r["id"], "name": r["name"], "folder": "8033"} for r in records])


def test_hours_matches_curly_apostrophe_and_sums(tmp_path, capsys):
    # two documents edited in the same hour: merged time counts that hour once
    store(tmp_path, *({"id": doc_id, "name": f"Doc {doc_id}", "modified_at": None, "errors": [], "edits": {
        f"{doc_id}{i}": [(T0 + timedelta(minutes=10 * i)).isoformat(), "u1", "Ri’Chard Jones"] for i in range(7)
    } | {f"{doc_id}x": [T0.isoformat(), "u2", "Someone Else"]}} for doc_id in ("a", "b")))
    company.person_hours(tmp_path, "ri'chard", timedelta(minutes=15), timedelta(minutes=5), None, timezone.utc)
    out = capsys.readouterr().out
    assert "Matched: Ri’Chard Jones" in out
    assert "14 edits in 2 documents" in out
    assert "Estimated time: 1.1 h (2.2 h" in out  # 60 min + 5 pad, once merged, twice summed


def test_hours_unknown_name_exits(tmp_path):
    store(tmp_path, {"id": "a", "name": "A", "modified_at": None, "errors": [], "edits": {}})
    with pytest.raises(SystemExit):
        company.person_hours(tmp_path, "nobody", timedelta(minutes=15), timedelta(minutes=5), None, timezone.utc)


def test_leaderboard_merges_same_name_and_skips_system(tmp_path, capsys):
    edits = {f"a{i}": [(T0 + timedelta(minutes=10 * i)).isoformat(), "u1", "Ri'Chard Jones"] for i in range(4)}
    edits |= {f"b{i}": [(T0 + timedelta(minutes=10 * i + 40)).isoformat(), "u9", "Ri’Chard Jones"] for i in range(3)}
    edits |= {f"s{i}": [(T0 + timedelta(minutes=i)).isoformat(), "sys", "System"] for i in range(30)}
    store(tmp_path, {"id": "a", "name": "A", "modified_at": None, "errors": [], "edits": edits})
    company.leaderboard(tmp_path, timedelta(minutes=15), timedelta(minutes=5), None, timezone.utc, 0)
    out = capsys.readouterr().out
    assert "System" not in out
    row = [line for line in out.splitlines() if "Jones" in line]
    assert len(row) == 1 and "1.1" in row[0] and " 7 " in row[0]  # one 60-minute session + 5, 7 edits


def test_only_listed_documents_count(tmp_path, capsys):
    """History saved for another team's document stays on disk but isn't counted."""
    ours = {"id": "a", "name": "Ours", "modified_at": None, "errors": [], "edits": {"m1": [T0.isoformat(), "u1", "Pat"]}}
    theirs = {"id": "b", "name": "FRC 840 doc", "modified_at": None, "errors": [], "edits": {"m2": [T0.isoformat(), "u2", "Lee"]}}
    store(tmp_path, ours)
    company.save_doc(tmp_path, theirs)
    company.leaderboard(tmp_path, timedelta(minutes=15), timedelta(minutes=5), None, timezone.utc, 0)
    out = capsys.readouterr().out
    assert "Pat" in out and "Lee" not in out
    company.leaderboard(tmp_path, timedelta(minutes=15), timedelta(minutes=5), None, timezone.utc, 0, everything=True)
    assert "Lee" in capsys.readouterr().out


HL = {"id": company.COMPANY_ID, "name": "Highlander Robotics"}
OTHER = {"id": "840", "name": "FRC 840"}


class Tree(OnshapeClient):
    """Search results, folder info, folder listings and single documents, like Onshape serves them."""

    FOLDERS = {"sub": {"name": "Season", "parentId": "8033", "owner": HL},
               "8033": {"name": "8033", "parentId": None, "owner": HL},
               "theirs": {"name": "Build Season", "parentId": None, "owner": OTHER}}
    LISTINGS = {"8033": [{"id": "sub", "name": "Season", "jsonType": "folder"}, {"id": "d7", "name": "Moved in", "trash": False}],
                "sub": [{"id": "d1", "name": "Turret"}, {"id": "d8", "name": "Binned", "trash": True}],
                "theirs": [{"id": "d2", "name": "Their robot"}]}
    SEARCH = [{"id": "d1", "name": "Turret", "parentId": "sub", "owner": HL},
              {"id": "d2", "name": "Their robot", "parentId": "theirs", "owner": OTHER},
              {"id": "d3", "name": "Loose", "parentId": None, "owner": HL},
              {"id": "d4", "name": "Their loose", "parentId": None, "owner": OTHER},
              {"id": "d6", "name": "Hidden folder", "parentId": "secret", "owner": HL}]

    def __init__(self):
        super().__init__("https://cad.example", None)
        self.requests = collections.Counter()

    def get_json(self, url, params=None):
        path = url.split("/api/")[1]
        if "/folders/" in path:
            self.requests["folder info"] += 1
            folder_id = path.rsplit("/", 1)[1]
            if folder_id not in self.FOLDERS:
                raise OnshapeError("no access", 403)
            return self.FOLDERS[folder_id]
        if "globaltreenodes/folder/" in path:
            self.requests["listing"] += 1
            return {"items": self.LISTINGS[path.split("/folder/")[1].split("?")[0]]}
        if "/documents/" in path:
            self.requests["document"] += 1
            return {"id": "d3", "name": "Loose", "parentId": None}
        self.requests["search"] += 1
        return {"items": self.SEARCH}


def test_discover_finds_roots_and_folderless_documents(monkeypatch):
    monkeypatch.setattr(company, "EXTRA_FOLDERS", set())
    folders = {}
    found = company.discover(Tree(), folders)
    assert found["loose"] == ["d3"]
    assert {i: (r["name"], company.included(i, r)) for i, r in found["roots"].items()} == {
        "8033": ("8033", True), "theirs": ("Build Season", False)}
    assert folders["secret"] is None


def test_list_documents_walks_included_folders_only(monkeypatch):
    monkeypatch.setattr(company, "EXTRA_FOLDERS", set())
    tree = Tree()
    found = company.discover(tree, {})
    documents = company.list_documents(tree, found)
    assert {d["id"]: d["folder"] for d in documents} == {"d7": "8033", "d1": "8033/Season", "d3": "(no folder)"}


def test_folder_cache_avoids_lookups(monkeypatch):
    monkeypatch.setattr(company, "EXTRA_FOLDERS", set())
    folders, tree = {}, Tree()
    company.discover(tree, folders)
    first = tree.requests["folder info"]
    company.discover(tree, folders)
    assert first == 4 and tree.requests["folder info"] == first


def test_rate_limit_is_not_cached_as_unreadable(monkeypatch):
    monkeypatch.setattr(company, "EXTRA_FOLDERS", set())
    tree = Tree()
    original = tree.get_json

    def limited(url, params=None):
        if "/folders/" in url:
            raise OnshapeError("Too many requests", 429)
        return original(url, params)

    tree.get_json = limited
    folders = {}
    with pytest.raises(OnshapeError):
        company.discover(tree, folders)
    assert folders == {}


def test_extra_folders_are_included(monkeypatch):
    monkeypatch.setattr(company, "EXTRA_FOLDERS", {"theirs"})
    tree = Tree()
    documents = company.list_documents(tree, company.discover(tree, {}))
    assert {d["id"]: d["folder"] for d in documents}["d2"] == "Build Season"


def test_paced_transport_waits_between_requests(monkeypatch):
    class Instant:
        label = "test"

        def get(self, url):
            return url

    sleeps = []
    monkeypatch.setattr(company.time, "sleep", sleeps.append)
    paced = company.PacedTransport(Instant(), 0.3)
    paced.get("a"), paced.get("b")
    assert sleeps[0] == 0 and 0.29 < sleeps[1] <= 0.3


def test_skipped_folders_are_left_out(monkeypatch):
    monkeypatch.setattr(company, "EXTRA_FOLDERS", set())
    monkeypatch.setattr(company, "SKIPPED_FOLDERS", {"8033"})
    tree = Tree()
    documents = company.list_documents(tree, company.discover(tree, {}))
    assert {d["id"] for d in documents} == {"d3"}


def test_hours_exact_name(tmp_path, capsys):
    edits = {"a": [T0.isoformat(), "u1", "Ben"], "b": [T0.isoformat(), "u2", "Ben F."], "c": [T0.isoformat(), "u3", "Bennett"]}
    store(tmp_path, {"id": "a", "name": "A", "modified_at": None, "errors": [], "edits": edits})
    company.person_hours(tmp_path, "ben", timedelta(minutes=15), timedelta(minutes=5), None, timezone.utc, exact=True)
    assert "Matched: Ben\n" in capsys.readouterr().out
