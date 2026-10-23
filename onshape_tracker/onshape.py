"""Minimal read-only Onshape REST client: folders, document search and document history.

Onshape plans have an annual API call allowance, so each method makes as few calls as it can.
"""

import re
import time
from dataclasses import dataclass
from datetime import datetime

import requests

API_VERSION = "v17"
ACCEPT = "application/json;charset=UTF-8; qs=0.09"
MAX_RETRIES = 5
FOLDER_PAGE_SIZE = 100
SEARCH_PAGE_SIZE = 20  # the most /documents returns per page
# /documents `filter` for each owner type: 0 = user ("by owner"), 1 = company ("by company").
SEARCH_FILTER_BY_OWNER_TYPE = {0: 6, 1: 7}
FOLDER_SUFFIX = re.compile(r"(?:['’]s)?\s*folder\s*$", re.IGNORECASE)


class OnshapeError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Document:
    id: str
    name: str
    modified_at: datetime | None
    parent_id: str | None
    workspace_id: str | None  # the default workspace

    @classmethod
    def from_node(cls, node: dict) -> "Document":
        return cls(
            id=node["id"],
            name=node["name"],
            modified_at=parse_time(node.get("modifiedAt")),
            parent_id=node.get("parentId"),
            workspace_id=(node.get("defaultWorkspace") or {}).get("id"),
        )


@dataclass(frozen=True)
class PersonFolder:
    name: str
    folder_name: str
    folder_id: str
    created_at: datetime | None
    modified_at: datetime | None
    owner: tuple[str, int] | None  # (id, owner type) of the account that owns the folder


@dataclass(frozen=True)
class HistoryEntry:
    microversion_id: str
    date: datetime
    user_id: str
    username: str
    description: str

    @classmethod
    def from_json(cls, data: dict) -> "HistoryEntry":
        return cls(
            microversion_id=data["microversionId"],
            date=datetime.fromisoformat(data["date"]),
            user_id=data.get("userId", ""),
            username=data.get("username") or "unknown",
            description=data.get("description", ""),
        )


def parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def person_name(folder_name: str) -> str:
    """"Emma's Folder" -> "Emma"; names without a "folder" suffix are kept as-is."""
    name = FOLDER_SUFFIX.sub("", folder_name).strip() or folder_name.strip()
    return name[:1].upper() + name[1:]


def is_folder(node: dict) -> bool:
    return node.get("jsonType") == "folder" or node.get("resourceType") == "folder"


def retry_delay(resp: requests.Response, attempt: int) -> float:
    try:
        return float(resp.headers["Retry-After"])
    except (KeyError, ValueError):
        return 2**attempt


class OnshapeClient:
    def __init__(self, base_url: str, access_key: str, secret_key: str):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.auth = (access_key, secret_key)
        self.session.headers["Accept"] = ACCEPT
        self.calls = 0
        self.folder_listing: str | None = None  # which endpoint served folder contents

    def url(self, path: str, versioned: bool = True) -> str:
        prefix = f"/api/{API_VERSION}" if versioned else "/api"
        return f"{self.base_url}{prefix}{path}"

    def get_json(self, url: str, params: dict | None = None):
        for attempt in range(MAX_RETRIES):
            self.calls += 1
            resp = self.session.get(url, params=params, timeout=30)
            if resp.status_code == 429 and attempt < MAX_RETRIES - 1:
                time.sleep(retry_delay(resp, attempt))
                continue
            if not resp.ok:
                raise OnshapeError(f"GET {resp.url} failed with HTTP {resp.status_code}: {resp.text[:300]}", resp.status_code)
            return resp.json()

    def get_paged(self, url: str, params: dict | None = None):
        """Yield items from a list endpoint, following its `next` links only as far as the caller reads."""
        seen = set()
        while url and url not in seen:
            seen.add(url)
            page = self.get_json(url, params)
            yield from page.get("items", [])
            url, params = page.get("next"), None

    def list_folder(self, folder_id: str) -> list[dict]:
        """Raw tree nodes (folders and documents) directly inside a folder."""
        # The endpoint the Onshape web UI uses. It works but isn't in the public API docs.
        try:
            url = self.url(f"/globaltreenodes/folder/{folder_id}", versioned=False)
            items = list(self.get_paged(url, {"limit": FOLDER_PAGE_SIZE}))
            self.folder_listing = "globaltreenodes"
            return items
        except OnshapeError as err:
            if err.status in (401, 403):
                raise
        # The documented search endpoint. It has been reported to ignore parentId, which
        # would mean paging through every document, so bail out on the first stray item.
        items = []
        for item in self.get_paged(self.url("/documents"), {"parentId": folder_id, "limit": SEARCH_PAGE_SIZE}):
            if item.get("parentId") != folder_id:
                raise OnshapeError(f"Could not list folder {folder_id}: /documents ignored parentId")
            items.append(item)
        self.folder_listing = "documents?parentId"
        return items

    def person_folders(self, root_id: str, exclude: frozenset[str] = frozenset()) -> list[PersonFolder]:
        """Each folder directly inside the root is one person, unless its name is excluded."""
        return [
            PersonFolder(
                name=person_name(node["name"]),
                folder_name=node["name"],
                folder_id=node["id"],
                created_at=parse_time(node.get("createdAt")),
                modified_at=parse_time(node.get("modifiedAt")),
                owner=(node["owner"]["id"], node["owner"]["type"]) if node.get("owner") else None,
            )
            for node in self.list_folder(root_id)
            if is_folder(node) and node["name"].strip().lower() not in exclude
        ]

    def documents_modified_since(self, owner: tuple[str, int], since: datetime) -> list[Document]:
        """Documents belonging to `owner` that changed at or after `since`, newest first.

        Searching by modification time finds the week's work in a call or two, instead of
        listing every person's folder.
        """
        owner_id, owner_type = owner
        if owner_type not in SEARCH_FILTER_BY_OWNER_TYPE:
            raise OnshapeError(f"Can't search documents owned by owner type {owner_type}")
        params = {
            "filter": SEARCH_FILTER_BY_OWNER_TYPE[owner_type],
            "owner": owner_id,
            "ownerType": owner_type,
            "sortColumn": "modifiedAt",
            "sortOrder": "desc",
            "limit": SEARCH_PAGE_SIZE,
        }
        documents = []
        for node in self.get_paged(self.url("/documents"), params):
            document = Document.from_node(node)
            if document.modified_at and document.modified_at < since:
                break
            documents.append(document)
        return documents

    def history(self, document_id: str, workspace_id: str, since: datetime) -> list[HistoryEntry]:
        """Edits in a workspace at or after `since`, oldest first.

        Each call returns at most 50 entries, newest first, and a query made from a
        microversion starts at that microversion. So page backward from the oldest
        entry seen until the history passes `since` or nothing new comes back.
        """
        entries: dict[str, HistoryEntry] = {}
        url = self.url(f"/documents/d/{document_id}/w/{workspace_id}/documenthistory")
        while True:
            new = [e for e in map(HistoryEntry.from_json, self.get_json(url)) if e.microversion_id not in entries]
            if not new:
                break
            entries.update((e.microversion_id, e) for e in new)
            oldest = min(new, key=lambda e: e.date)
            if oldest.date < since:
                break
            url = self.url(f"/documents/d/{document_id}/m/{oldest.microversion_id}/documenthistory")
        return sorted((e for e in entries.values() if e.date >= since), key=lambda e: e.date)

    def edits_since(self, document: Document, since: datetime) -> list[HistoryEntry]:
        """Edits in the document's default workspace at or after `since`, oldest first.

        Other branches are skipped, which saves a call per document; training documents
        rarely use them.
        """
        workspace_id = document.workspace_id
        if not workspace_id:
            workspace_id = self.get_json(self.url(f"/documents/{document.id}"))["defaultWorkspace"]["id"]
        return self.history(document.id, workspace_id, since)
