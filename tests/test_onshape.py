from datetime import datetime, timedelta, timezone

import pytest

from onshape_tracker.onshape import EARLIEST, Document, OnshapeClient, OnshapeError, person_name

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=timezone.utc)
BASE = "https://cad.example/api/v17"
TREE = "https://cad.example/api/globaltreenodes/folder/"
PAGE = 50


def history(count: int, step_minutes: int = 10, prefix: str = "mv", latest: datetime = NOW) -> list[dict]:
    """Synthetic history, newest first, like the real endpoint returns it."""
    return [
        {
            "microversionId": f"{prefix}{k}",
            "date": (latest - timedelta(minutes=k * step_minutes)).isoformat(),
            "userId": "u1",
            "username": "Marcus Fang",
            "description": "edit",
        }
        for k in range(count)
    ]


def doc_node(did: str, modified: datetime, parent: str = "f1") -> dict:
    return {"jsonType": "document-summary", "id": did, "name": f"Doc {did}", "modifiedAt": modified.isoformat(),
            "parentId": parent, "defaultWorkspace": {"id": f"ws-{did}"}}


class FakeClient(OnshapeClient):
    """Serves canned responses; history endpoints mimic Onshape's 50-entry pages."""

    def __init__(self, routes: dict | None = None, histories: dict[str, list[dict]] | None = None, history_cache=None):
        super().__init__("https://cad.example", "key", "secret", history_cache)
        self.routes = routes or {}
        self.histories = histories or {}
        self.requests: list[tuple[str, dict | None]] = []

    def get_json(self, url, params=None):
        self.requests.append((url, params))
        if url.endswith("/documenthistory"):
            _, _, _, did, wm, wmid, _ = url.removeprefix(BASE).split("/")  # /documents/d/{did}/{w|m}/{id}/documenthistory
            full = self.histories[did]
            start = 0 if wm == "w" else next(i for i, e in enumerate(full) if e["microversionId"] == wmid)
            return full[start : start + PAGE]
        response = self.routes[url]
        if isinstance(response, Exception):
            raise response
        return response


def test_history_pages_backward_until_window_start():
    client = FakeClient(histories={"d1": history(120)})
    since = NOW - timedelta(hours=12)  # entries k=0..72 are inside the window
    entries = client.history("d1", "w1", since).since(since)
    assert len(entries) == 73
    assert len({e.microversion_id for e in entries}) == 73
    assert entries == sorted(entries, key=lambda e: e.date)
    assert entries[0].date >= since
    assert len(client.requests) == 2


def test_history_stops_when_no_new_entries():
    client = FakeClient(histories={"d1": history(30)})  # whole document is younger than the window
    result = client.history("d1", "w1", NOW - timedelta(days=7))
    assert len(result.entries) == 30
    assert result.complete_from == EARLIEST
    assert len(client.requests) == 2  # second page only repeats the anchor entry


def cart(modified: datetime = NOW) -> Document:
    return Document("d1", "Cart", modified, "f1", "ws-d1")


def test_rerun_only_reads_edits_made_since_the_last_run():
    since = NOW - timedelta(hours=12)
    first = FakeClient(histories={"d1": history(120)})
    assert len(first.edits_since(cart(), since)) == 73
    assert len(first.requests) == 2

    new_edits = history(5, prefix="new", latest=NOW + timedelta(minutes=50))
    rerun = FakeClient(histories={"d1": new_edits + history(120)}, history_cache=first.history_cache)
    edits = rerun.edits_since(cart(NOW + timedelta(minutes=50)), since)
    assert len(edits) == 78
    assert edits[-1].microversion_id == "new0"
    assert len(rerun.requests) == 1  # the first page already reaches cached edits


def test_unchanged_document_costs_no_calls():
    since = NOW - timedelta(hours=12)
    first = FakeClient(histories={"d1": history(120)})
    expected = first.edits_since(cart(), since)
    rerun = FakeClient(histories={"d1": history(120)}, history_cache=first.history_cache)
    assert rerun.edits_since(cart(), since + timedelta(hours=1)) == [e for e in expected if e.date >= since + timedelta(hours=1)]
    assert rerun.requests == []


def test_rerun_with_a_longer_window_reads_back_past_the_cache():
    first = FakeClient(histories={"d1": history(120)})
    first.edits_since(cart(), NOW - timedelta(hours=2))
    assert len(first.requests) == 1  # one page covers 8 hours

    new_edits = history(5, prefix="new", latest=NOW + timedelta(minutes=50))
    rerun = FakeClient(histories={"d1": new_edits + history(120)}, history_cache=first.history_cache)
    edits = rerun.edits_since(cart(NOW + timedelta(minutes=50)), NOW - timedelta(hours=12))
    assert len(edits) == 78
    assert [url for url, _ in rerun.requests] == [
        f"{BASE}/documents/d/d1/w/ws-d1/documenthistory",
        f"{BASE}/documents/d/d1/m/mv49/documenthistory",  # resumes from the oldest cached edit
    ]


def test_cache_from_another_workspace_is_ignored():
    first = FakeClient(histories={"d1": history(5)})
    first.edits_since(Document("d1", "Cart", NOW, "f1", "old-ws"), NOW - timedelta(days=7))
    rerun = FakeClient(histories={"d1": history(5)}, history_cache=first.history_cache)
    assert len(rerun.edits_since(cart(), NOW - timedelta(days=7))) == 5
    assert len(rerun.requests) == 2
    assert rerun.history_cache["d1"].workspace_id == "ws-d1"


def test_edits_since_reads_default_workspace_without_extra_calls():
    client = FakeClient(histories={"d1": history(5)})
    document = Document("d1", "Cart", NOW, "f1", "ws-d1")
    assert len(client.edits_since(document, NOW - timedelta(days=7))) == 5
    assert [url for url, _ in client.requests] == [
        f"{BASE}/documents/d/d1/w/ws-d1/documenthistory",
        f"{BASE}/documents/d/d1/m/mv4/documenthistory",
    ]


def test_edits_since_looks_up_missing_workspace():
    client = FakeClient({f"{BASE}/documents/d1": {"defaultWorkspace": {"id": "main"}}}, {"d1": history(1)})
    client.edits_since(Document("d1", "Cart", NOW, "f1", None), NOW - timedelta(days=7))
    assert client.requests[1][0] == f"{BASE}/documents/d/d1/w/main/documenthistory"


def test_search_stops_paging_once_past_the_window():
    since = NOW - timedelta(days=7)
    page2 = f"https://cad.example/api/documents?offset=20"
    client = FakeClient({
        f"{BASE}/documents": {"items": [doc_node(f"a{i}", NOW - timedelta(hours=i)) for i in range(20)], "next": page2},
        page2: {"items": [doc_node("b1", since + timedelta(hours=1)), doc_node("old", since - timedelta(hours=1))],
                "next": "https://cad.example/api/documents?offset=40"},
    })
    docs = client.documents_modified_since(("company-id", 1), since)
    assert [d.id for d in docs] == [f"a{i}" for i in range(20)] + ["b1"]
    assert docs[0].parent_id == "f1" and docs[0].workspace_id == "ws-a0"
    assert len(client.requests) == 2  # never asks for the page after the cutoff
    assert client.requests[0][1] == {"filter": 7, "owner": "company-id", "ownerType": 1, "sortColumn": "modifiedAt",
                                     "sortOrder": "desc", "limit": 20}


def test_search_filter_depends_on_owner_type():
    client = FakeClient({f"{BASE}/documents": {"items": [], "next": None}})
    client.documents_modified_since(("user-id", 0), NOW)
    assert client.requests[0][1]["filter"] == 6
    with pytest.raises(OnshapeError, match="owner type 2"):
        client.documents_modified_since(("x", 2), NOW)


def test_person_folders_in_one_call():
    owner = {"id": "company-id", "type": 1, "name": "Highlander Robotics"}
    folder = lambda fid, name: {"jsonType": "folder", "resourceType": "folder", "id": fid, "name": name, "owner": owner,
                                "createdAt": "2026-09-30T00:00:00+00:00", "modifiedAt": "2026-10-07T00:00:00+00:00"}
    client = FakeClient({
        TREE + "root": {"items": [folder("f1", "Emma's Folder"), folder("f2", "Examples"), doc_node("d0", NOW, "root")],
                        "next": None},
    })
    [emma] = client.person_folders("root", frozenset({"examples"}))
    assert (emma.name, emma.folder_name, emma.folder_id) == ("Emma", "Emma's Folder", "f1")
    assert emma.owner == ("company-id", 1)
    assert emma.created_at == datetime(2026, 9, 30, tzinfo=timezone.utc)
    assert client.requests == [(TREE + "root", {"limit": 100})]
    assert client.folder_listing == "globaltreenodes"


def test_list_folder_falls_back_to_documents_search():
    client = FakeClient({
        TREE + "f1": OnshapeError("gone", 404),
        f"{BASE}/documents": {"items": [{"id": "d1", "parentId": "f1"}], "next": None},
    })
    assert client.list_folder("f1") == [{"id": "d1", "parentId": "f1"}]
    assert client.folder_listing == "documents?parentId"


def test_list_folder_fallback_refuses_unfiltered_results():
    client = FakeClient({
        TREE + "f1": OnshapeError("gone", 404),
        f"{BASE}/documents": {"items": [{"id": "x", "parentId": "elsewhere"}], "next": None},
    })
    with pytest.raises(OnshapeError, match="ignored parentId"):
        client.list_folder("f1")


def test_list_folder_does_not_fall_back_on_auth_errors():
    client = FakeClient({TREE + "f1": OnshapeError("denied", 401)})
    with pytest.raises(OnshapeError, match="denied"):
        client.list_folder("f1")


@pytest.mark.parametrize(
    "folder, expected",
    [("Emma's Folder", "Emma"), ("Marcus's folder", "Marcus"), ("Alex’s folder", "Alex"), ("maxs folder", "Maxs"),
     ("Examples", "Examples"), ("Folder", "Folder"), ("Peter Zee", "Peter Zee")],
)
def test_person_name(folder, expected):
    assert person_name(folder) == expected
