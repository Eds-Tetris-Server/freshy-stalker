"""Minimal read-only Onshape REST client: folder contents and document history.

Onshape plans have an annual API call allowance for API-key calls, so each method makes as few
calls as it can. Requests go through a transport: KeyTransport here, or browser.BrowserTransport,
which sends them from a logged-in browser page instead.
"""

import json
import re
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Protocol
from urllib.parse import urlencode

import requests

API_VERSION = "v17"
ACCEPT = "application/json;charset=UTF-8; qs=0.09"
MAX_RETRIES = 5
FOLDER_PAGE_SIZE = 100
SEARCH_PAGE_SIZE = 20  # the most /documents returns per page
FOLDER_SUFFIX = re.compile(r"(?:['’]s)?\s*folder\s*$", re.IGNORECASE)
EARLIEST = datetime.min.replace(tzinfo=timezone.utc)


class SessionUnavailable(RuntimeError):
    """The saved web session (browser.py) is missing or signed out."""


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

    def to_json(self) -> dict:
        """The API's own format, so from_json reads it back."""
        return {
            "microversionId": self.microversion_id,
            "date": self.date.isoformat(),
            "userId": self.user_id,
            "username": self.username,
            "description": self.description,
        }


@dataclass(frozen=True)
class History:
    """Edits read from one workspace. Every edit after `complete_from` is in `entries`."""

    workspace_id: str
    entries: dict[str, HistoryEntry]  # by microversion ID
    complete_from: datetime = EARLIEST  # EARLIEST: back to the document's first edit
    modified_at: datetime | None = None  # the document's modifiedAt when this was read

    def since(self, since: datetime) -> list[HistoryEntry]:
        """Edits at or after `since`, oldest first."""
        return sorted((e for e in self.entries.values() if e.date >= since), key=lambda e: e.date)


def parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def person_name(folder_name: str) -> str:
    """"Emma's Folder" -> "Emma"; names without a "folder" suffix are kept as-is."""
    name = FOLDER_SUFFIX.sub("", folder_name).strip() or folder_name.strip()
    return name[:1].upper() + name[1:]


def is_folder(node: dict) -> bool:
    return node.get("jsonType") == "folder" or node.get("resourceType") == "folder"


def retry_delay(retry_after: str | None, attempt: int) -> float:
    try:
        return float(retry_after)
    except (TypeError, ValueError):
        return 2**attempt


@dataclass(frozen=True)
class Reply:
    status: int
    text: str
    retry_after: str | None = None


class Transport(Protocol):
    label: str  # how the run's request count is described

    def get(self, url: str) -> Reply: ...


class KeyTransport:
    """Onshape's supported access for scripts: the API key pair over HTTP Basic. Counts against the allowance."""

    label = "API key"

    def __init__(self, access_key: str, secret_key: str):
        self.session = requests.Session()
        self.session.auth = (access_key, secret_key)
        self.session.headers["Accept"] = ACCEPT

    def get(self, url: str) -> Reply:
        resp = self.session.get(url, timeout=30)
        return Reply(resp.status_code, resp.text, resp.headers.get("Retry-After"))


class OnshapeClient:
    def __init__(self, base_url: str, transport: Transport | None, history_cache: dict[str, History] | None = None):
        self.base_url = base_url.rstrip("/")
        self.transport = transport
        self.calls = 0
        self.folder_listing: str | None = None  # which endpoint served folder contents
        # History already read, by document ID. cache.py keeps it between runs.
        self.history_cache = {} if history_cache is None else history_cache

    def url(self, path: str, versioned: bool = True) -> str:
        prefix = f"/api/{API_VERSION}" if versioned else "/api"
        return f"{self.base_url}{prefix}{path}"

    def get_json(self, url: str, params: dict | None = None):
        if params:
            url = f"{url}?{urlencode(params)}"
        for attempt in range(MAX_RETRIES):
            self.calls += 1
            reply = self.transport.get(url)
            if reply.status == 429 and attempt < MAX_RETRIES - 1:
                delay = retry_delay(reply.retry_after, attempt)
                # Onshape's rate limit can ask for a wait of 10+ minutes; say so, or the run looks hung
                print(f"Onshape is rate-limiting requests; waiting {delay:.0f}s as it asks", file=sys.stderr, flush=True)
                time.sleep(delay)
                continue
            if not 200 <= reply.status < 300:
                raise OnshapeError(f"GET {url} failed with HTTP {reply.status}: {reply.text[:300]}", reply.status)
            return json.loads(reply.text)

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

    def documents_in(self, folder_id: str) -> list[Document]:
        """Every document in a folder or its subfolders, whoever owns it. One request per folder.

        Onshape's document search can't replace this: filtered by company, it only returns
        documents the signed-in user created or opened, which misses most trainees' work.
        """
        documents = []
        for node in self.list_folder(folder_id):
            if is_folder(node):
                documents += self.documents_in(node["id"])
            elif not node.get("trash"):
                documents.append(Document.from_node(node))
        return documents

    def history(self, document_id: str, workspace_id: str, since: datetime, cached: History | None = None) -> History:
        """Every edit in a workspace at or after `since`, plus what `cached` already holds.

        Each call returns at most 50 entries, newest first, and a query made from a
        microversion starts at that microversion. So page backward from the newest edit
        until the history passes `since` or nothing new comes back. Reaching an edit that's
        already cached skips ahead to the oldest cached one, since everything between is too.
        """
        known = cached.entries if cached and cached.workspace_id == workspace_id else {}
        entries: dict[str, HistoryEntry] = {}
        url = self.url(f"/documents/d/{document_id}/w/{workspace_id}/documenthistory")
        while True:
            page = [HistoryEntry.from_json(e) for e in self.get_json(url)]
            new = [e for e in page if e.microversion_id not in entries]
            entries.update((e.microversion_id, e) for e in new)
            if any(e.microversion_id in known for e in page):
                complete_from = min(cached.complete_from, *(e.date for e in page))
                entries = {**known, **entries}
                known = {}
            elif new:
                complete_from = min(e.date for e in new)
            else:
                complete_from = EARLIEST  # only the anchor came back: it's the document's first edit
            if complete_from < since:
                return History(workspace_id, entries, complete_from)
            oldest = min(entries.values(), key=lambda e: e.date)
            url = self.url(f"/documents/d/{document_id}/m/{oldest.microversion_id}/documenthistory")

    def edits_since(self, document: Document, since: datetime) -> list[HistoryEntry]:
        """Edits in the document's default workspace at or after `since`, oldest first.

        Other branches are skipped, which saves a call per document; training documents
        rarely use them. A document that hasn't changed since its history was cached
        costs no calls.
        """
        workspace_id = document.workspace_id
        if not workspace_id:
            workspace_id = self.get_json(self.url(f"/documents/{document.id}"))["defaultWorkspace"]["id"]
        history = self.history_cache.get(document.id)
        unchanged = (
            history is not None
            and document.modified_at is not None
            and (history.workspace_id, history.modified_at) == (workspace_id, document.modified_at)
        )
        if not (unchanged and history.complete_from < since):
            history = replace(self.history(document.id, workspace_id, since, history), modified_at=document.modified_at)
            self.history_cache[document.id] = history
        return history.since(since)
