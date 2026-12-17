"""Keep a local copy of the edit history of every Highlander Robotics document, and estimate anyone's time from it.

    python -m onshape_tracker.company fetch          # read new and changed documents into company-history/
    python -m onshape_tracker.company users          # everyone who has edited, with edit counts
    python -m onshape_tracker.company hours "Jones"  # one person's estimated time, by month and by document
    python -m onshape_tracker.company leaderboard    # everyone ranked by estimated time

This is separate from the weekly report: it covers every document in Highlander Robotics' folders, not just
the training folders, and every workspace (branches too), not just the default one. It always goes through
the web session, never the API key: a first full fetch is several thousand requests.

Storage is one JSON file per document in company-history/docs/. A document whose modifiedAt hasn't
changed since it was saved isn't read again; a changed one is read from its newest edit back only to
the edits already saved.
"""

import argparse
import collections
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from .activity import hours, working_time
from .browser import BrowserTransport
from .config import PROJECT_ROOT, load_config
from .onshape import OnshapeClient, OnshapeError, SessionUnavailable, is_folder

COMPANY_ID = "659508beed01c42ffd8a687b"  # Highlander Robotics
# Companies whose folders and loose documents count as Highlander work
COMPANY_IDS = {
    COMPANY_ID,
    "6b0ccc360614921b9c0a83ee",  # John Dumper Inc
}
STORE = PROJECT_ROOT / "company-history"
# Folders counted as Highlander work although a person, not the company, owns them (top-level folder IDs)
EXTRA_FOLDERS = {
    "3bebe3d617deedfd53b64c46",  # 2023 Pivotavator Bot (Sattvik)
    "925fe87ab0e2f103c99a15aa",  # WCP Cadathon Hero Heist (Sattvik)
    "efbfad26dd9f8b76cbf94a77",  # Highlander Robotics WCP CADathon: Whirlpool (Curtis)
}
# Top-level folders left out even though an included company owns them
SKIPPED_FOLDERS = {
    "fae109f9e6c9337dd9063f74",  # '26 Summer Camp Student Work (Highlander Robotics): camp students, not team members
}
# Seconds between requests in a company fetch (see PacedTransport)
REQUEST_PAUSE = 0.3
# Onshape records some edits as made by "System" (automatic updates such as derived parts); they aren't anyone's time
NOT_PEOPLE = {"system", "unknown"}


def doc_path(store: Path, document_id: str) -> Path:
    return store / "docs" / f"{document_id}.json"


def load_doc(store: Path, document_id: str) -> dict | None:
    try:
        return json.loads(doc_path(store, document_id).read_text())
    except FileNotFoundError:
        return None


def save_doc(store: Path, record: dict) -> None:
    path = doc_path(store, record["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record))
    os.replace(tmp, path)


def visible_documents(client: OnshapeClient) -> list[dict]:
    """Every document the signed-in user can see. The search ignores its owner filter, so this includes other
    teams' documents (FRC 840's, for one)."""
    return [
        item for item in client.get_paged(client.url("/documents"), {"limit": 20})
        if not is_folder(item) and not item.get("trash")
    ]


def folder_info(client: OnshapeClient, folders: dict, folder_id: str) -> dict | None:
    """A folder's name, parent and owner, from the cache or one request. None if the user can't read it."""
    if folder_id not in folders:
        try:
            info = client.get_json(client.url(f"/folders/{folder_id}"))
            owner = info.get("owner") or {}
            folders[folder_id] = {"name": info["name"], "parentId": info.get("parentId"),
                                  "owner_id": owner.get("id"), "owner_name": owner.get("name", "?")}
        except OnshapeError as err:
            if err.status not in (403, 404):
                raise  # a rate limit or outage isn't "can't read it", so don't cache it as such
            folders[folder_id] = None
    return folders[folder_id]


def discover(client: OnshapeClient, folders: dict) -> dict:
    """Find the top-level folders to list and the companies' documents that are in no folder.

    Onshape has no call that lists a company's folders, so this searches every visible document (about 90
    requests) and follows each one's folder up to its top-level folder (cached in folders.json). It only needs
    to run when a new top-level folder or folderless document appears: `fetch --discover`.
    Returns {"roots": {id: {name, owner_id, owner_name}}, "loose": [document IDs]}.
    """
    roots, loose = {}, []
    for doc in visible_documents(client):
        folder_id = doc.get("parentId")
        if not folder_id:
            if (doc.get("owner") or {}).get("id") in COMPANY_IDS:
                loose.append(doc["id"])
            continue
        while folder_id and (folder := folder_info(client, folders, folder_id)):
            if not folder.get("parentId"):
                roots[folder_id] = folder
                break
            folder_id = folder["parentId"]
    for folder_id in EXTRA_FOLDERS:
        if folder_id not in roots and (folder := folder_info(client, folders, folder_id)):
            roots[folder_id] = folder
    return {"roots": {i: {k: f[k] for k in ("name", "owner_id", "owner_name")} for i, f in roots.items()}, "loose": loose}


def included(folder_id: str, root: dict) -> bool:
    return (root["owner_id"] in COMPANY_IDS or folder_id in EXTRA_FOLDERS) and folder_id not in SKIPPED_FOLDERS


def list_documents(client: OnshapeClient, found: dict) -> list[dict]:
    """Every document to track, each with a "folder" path: the included top-level folders listed recursively
    (one request per folder, so moves and new documents are always seen), plus the folderless documents."""
    documents = []

    def walk(folder_id, path):
        for node in client.list_folder(folder_id):
            if is_folder(node):
                walk(node["id"], f"{path}/{node['name']}")
            elif not node.get("trash"):
                documents.append({**node, "folder": path})

    for folder_id, root in found["roots"].items():
        if included(folder_id, root):
            walk(folder_id, root["name"])
    for document_id in found["loose"]:
        try:
            doc = client.get_json(client.url(f"/documents/{document_id}"))
        except OnshapeError as err:
            if err.status not in (403, 404):
                raise
            continue  # deleted, or no longer shared
        if not doc.get("trash") and not doc.get("parentId"):
            documents.append({**doc, "folder": "(no folder)"})
    return list({doc["id"]: doc for doc in documents}.values())  # a document can be reached twice (shared folders)


def read_workspace(client: OnshapeClient, document_id: str, workspace_id: str, edits: dict, stop_at_known: bool) -> None:
    """Page back from a workspace's newest edit, adding to `edits` (by microversion ID).

    With stop_at_known, stop at the first edit already in `edits`: history is linear, so everything older is
    there already. That covers both an update of a saved document and a branch reaching the history it shares
    with the main workspace.
    """
    url, anchor = client.url(f"/documents/d/{document_id}/w/{workspace_id}/documenthistory"), None
    while url:
        page = client.get_json(url)
        if anchor and page and page[0]["microversionId"] == anchor:
            page = page[1:]  # each later page starts at its anchor, which the previous page already had
        new = [entry for entry in page if entry["microversionId"] not in edits]
        for entry in new:
            edits[entry["microversionId"]] = [entry["date"], entry.get("userId", ""), entry.get("username") or "unknown"]
        if not new or (stop_at_known and len(new) < len(page)):
            return
        anchor = page[-1]["microversionId"]
        url = client.url(f"/documents/d/{document_id}/m/{anchor}/documenthistory")


def load_json(store: Path, name: str):
    try:
        return json.loads((store / name).read_text())
    except FileNotFoundError:
        return None


def save_json(store: Path, name: str, data) -> None:
    store.mkdir(parents=True, exist_ok=True)
    tmp = store / f"{name}.tmp"
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, store / name)


class PacedTransport:
    """Waits between requests. Onshape rate-limits fast bursts for the whole account, which also locks the owner
    out of opening folders in the browser for 10+ minutes, so the company fetch goes slowly on purpose."""

    def __init__(self, transport, pause: float):
        self.transport, self.pause, self.label, self.last = transport, pause, transport.label, 0.0

    def get(self, url: str):
        time.sleep(max(0.0, self.last + self.pause - time.monotonic()))
        try:
            return self.transport.get(url)
        finally:
            self.last = time.monotonic()


def fetch(store: Path, refresh: bool, list_only: bool, rediscover: bool = False) -> None:
    config = load_config()
    started = time.time()
    with BrowserTransport(config.base_url, (config.email, config.password) if config.email and config.password else None) as transport:
        client = OnshapeClient(config.base_url, PacedTransport(transport, REQUEST_PAUSE))
        found = load_json(store, "discovered.json")
        if found is None or rediscover:
            folders = load_json(store, "folders.json") or {}
            try:
                found = discover(client, folders)
            finally:
                save_json(store, "folders.json", folders)
            save_json(store, "discovered.json", found)
            for folder_id, root in sorted(found["roots"].items(), key=lambda r: r[1]["name"]):
                state = "included" if included(folder_id, root) else "skipped "
                print(f"  {state}  {root['name']}  (owned by {root['owner_name']})", file=sys.stderr)
            print(f"  {len(found['loose'])} company documents in no folder", file=sys.stderr)
        documents = list_documents(client, found)
        save_document_list(store, documents)
        print(f"{len(documents)} documents to track; {client.calls} requests so far", file=sys.stderr)
        if list_only:
            return
        read = skipped = 0
        for i, doc in enumerate(documents, 1):
            saved = None if refresh else load_doc(store, doc["id"])
            if saved and saved.get("modified_at") and saved["modified_at"] == doc.get("modifiedAt") and not saved.get("errors"):
                skipped += 1
                continue
            record = {"id": doc["id"], "name": doc["name"], "modified_at": doc.get("modifiedAt"),
                      "edits": dict(saved["edits"]) if saved else {}, "errors": []}
            default = (doc.get("defaultWorkspace") or {}).get("id")
            try:
                workspaces = [w["id"] for w in client.get_json(client.url(f"/documents/d/{doc['id']}/workspaces"))]
            except OnshapeError as err:
                record["errors"].append(str(err)[:300])
                workspaces = [default] if default else []
            workspaces.sort(key=lambda w: w != default)  # main first, so branches stop where they join it
            for n, workspace_id in enumerate(workspaces):
                try:
                    # a saved read that hit an error may have stopped partway, so read it to the start again
                    complete = bool(saved) and not saved.get("errors")
                    read_workspace(client, doc["id"], workspace_id, record["edits"], stop_at_known=complete or n > 0)
                except OnshapeError as err:
                    record["errors"].append(str(err)[:300])
            save_doc(store, record)
            read += 1
            if read % 25 == 0:
                print(f"{i}/{len(documents)} documents, {client.calls} requests, {time.time() - started:.0f}s", file=sys.stderr)
        print(f"Read {read} documents, {skipped} unchanged; {client.calls} requests (web session, "
              f"not counted against the API allowance), {time.time() - started:.0f}s", file=sys.stderr)


def save_document_list(store: Path, documents: list[dict]) -> None:
    """documents.json decides which saved histories count; docs/ may hold others from earlier fetches."""
    store.mkdir(parents=True, exist_ok=True)
    tmp = store / "documents.json.tmp"
    tmp.write_text(json.dumps({d["id"]: {"name": d["name"], "folder": d["folder"]} for d in documents}, indent=1))
    os.replace(tmp, store / "documents.json")


def load_all(store: Path, everything: bool = False) -> list[dict]:
    """Saved histories of the documents in documents.json, each with its folder path.

    With `everything`, every saved history instead, including other teams' documents from earlier fetches.
    """
    if everything:
        return [json.loads(p.read_text()) | {"folder": "?"} for p in sorted((store / "docs").glob("*.json"))]
    try:
        listed = json.loads((store / "documents.json").read_text())
    except FileNotFoundError:
        sys.exit(f"No document list in {store}. Run `python -m onshape_tracker.company fetch` first.")
    records = []
    for document_id, entry in listed.items():
        record = load_doc(store, document_id)
        if record:
            records.append({**record, "folder": entry["folder"]})
    return records


def users(store: Path, everything: bool = False) -> None:
    counts = collections.Counter()
    for record in load_all(store, everything):
        for _, user_id, name in record["edits"].values():
            counts[(name, user_id)] += 1
    for (name, user_id), n in counts.most_common():
        print(f"{n:7d}  {name}  ({user_id})")


def same_person(name: str) -> str:
    """Accounts are grouped by name: some people have two (one name typed with a curly apostrophe)."""
    return " ".join(name.lower().replace("’", "'").split())


def leaderboard(store: Path, gap: timedelta, pad: timedelta, since: datetime | None, tz, minimum_hours: float,
                everything: bool = False) -> None:
    """Everyone ranked by estimated time, with accounts of the same name counted as one person."""
    times, names, docs = collections.defaultdict(list), collections.defaultdict(collections.Counter), collections.defaultdict(set)
    for record in load_all(store, everything):
        for d, _, name in record["edits"].values():
            t = datetime.fromisoformat(d)
            if since is None or t >= since:
                key = same_person(name)
                times[key].append(t)
                names[key][name] += 1
                docs[key].add(record["id"])
    people = {key: ts for key, ts in times.items() if key not in NOT_PEOPLE}
    rows = sorted(((working_time(ts, gap, pad), key) for key, ts in people.items()), reverse=True)
    rows = [(td, key) for td, key in rows if hours(td) >= minimum_hours]
    period = f"since {since:%Y-%m-%d}" if since else "all time"
    scope = "every saved document (other teams' too)" if everything else "Highlander Robotics documents"
    print(f"Estimated Onshape time in {scope}, {period} (at least {minimum_hours:g} h)\n")
    print(f"{'#':>3}  {'Name':<28}{'Hours':>8}{'Edits':>9}{'Docs':>6}{'Days':>6}  {'First':<10}  {'Last':<10}")
    for rank, (td, key) in enumerate(rows, 1):
        ts = times[key]
        days = len({t.astimezone(tz).date() for t in ts})
        print(f"{rank:>3}  {names[key].most_common(1)[0][0][:27]:<28}{hours(td):>8.1f}{len(ts):>9}{len(docs[key]):>6}{days:>6}  "
              f"{min(ts).astimezone(tz):%Y-%m-%d}  {max(ts).astimezone(tz):%Y-%m-%d}")
    hidden = len(people) - len(rows)
    if hidden:
        print(f"\n{hidden} more people with less than {minimum_hours:g} h (--min-hours 0 lists everyone)")


def person_hours(store: Path, pattern: str, gap: timedelta, pad: timedelta, since: datetime | None, tz,
                 everything: bool = False, exact: bool = False) -> None:
    records = load_all(store, everything)
    needle = pattern.lower().replace("’", "'")
    def matches(name):
        name = same_person(name)
        return name == same_person(pattern) if exact else needle in name

    names = {(user_id, name) for r in records for _, user_id, name in r["edits"].values() if matches(name)}
    if not names:
        sys.exit(f"Nobody named like {pattern!r} has edited any of the {len(records)} saved documents.")
    ids = {user_id for user_id, _ in names}
    print("Matched:", ", ".join(sorted({name for _, name in names})))
    if len(ids) > 1:
        print(f"  ({len(ids)} different accounts; all are counted)")
    per_doc, everything = [], []
    for record in records:
        times = [datetime.fromisoformat(d) for d, user_id, _ in record["edits"].values() if user_id in ids]
        times = [t for t in times if since is None or t >= since]
        if times:
            per_doc.append((working_time(times, gap, pad), len(times), min(times), max(times), record["name"]))
            everything += times
    if not everything:
        sys.exit("No edits in that period.")
    per_doc.sort(key=lambda p: p[0], reverse=True)
    summed = sum((p[0] for p in per_doc), timedelta())
    first, last = min(everything).astimezone(tz), max(everything).astimezone(tz)
    print(f"{len(everything)} edits in {len(per_doc)} documents, {first:%Y-%m-%d} to {last:%Y-%m-%d}, "
          f"on {len({t.astimezone(tz).date() for t in everything})} days")
    print(f"Estimated time: {hours(working_time(everything, gap, pad)):.1f} h "
          f"({hours(summed):.1f} h if time in documents open side by side is counted once per document, as the weekly report does)")
    print("\nBy month:")
    by_month = collections.defaultdict(list)
    for t in everything:
        by_month[t.astimezone(tz).strftime("%Y-%m")].append(t)
    for month in sorted(by_month):
        print(f"  {month}  {hours(working_time(by_month[month], gap, pad)):6.1f} h  {len(by_month[month]):6d} edits")
    print("\nBy document:")
    for td, n, a, b, name in per_doc:
        print(f"  {hours(td):6.1f} h  {n:6d} edits  {a.astimezone(tz):%Y-%m-%d} to {b.astimezone(tz):%Y-%m-%d}  {name}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m onshape_tracker.company", description=__doc__.split("\n\n")[0])
    parser.add_argument("--store", type=Path, default=STORE, help="where the history is saved (default: company-history/)")
    parser.add_argument("--all", action="store_true", dest="everything",
                        help="count every saved document, including other teams' documents from earlier fetches")
    sub = parser.add_subparsers(dest="command", required=True)
    f = sub.add_parser("fetch", help="read new and changed documents")
    f.add_argument("--refresh", action="store_true", help="read every document again from scratch")
    f.add_argument("--list-only", action="store_true", help="only update the list of documents, not their history")
    f.add_argument("--discover", action="store_true",
                   help="search again for new top-level folders and documents in no folder (about 90 requests plus new folders)")
    sub.add_parser("users", help="everyone who has edited, with edit counts")
    h = sub.add_parser("hours", help="one person's estimated time")
    h.add_argument("name", help="part of the person's Onshape name, case ignored")
    h.add_argument("--since", type=datetime.fromisoformat, help="only edits on or after this date (YYYY-MM-DD)")
    h.add_argument("--exact", action="store_true", help="match the whole name (so \"Ben\" isn't also Ben F. or Bennett)")
    h.add_argument("--gap-minutes", type=float, default=15)
    h.add_argument("--pad-minutes", type=float, default=5)
    b = sub.add_parser("leaderboard", help="everyone ranked by estimated time")
    b.add_argument("--since", type=datetime.fromisoformat, help="only edits on or after this date (YYYY-MM-DD)")
    b.add_argument("--min-hours", type=float, default=1, help="hide people below this (default 1)")
    b.add_argument("--gap-minutes", type=float, default=15)
    b.add_argument("--pad-minutes", type=float, default=5)
    args = parser.parse_args()

    if args.command == "fetch":
        try:
            fetch(args.store, args.refresh, args.list_only, args.discover)
        except SessionUnavailable as err:
            sys.exit(f"Can't reach Onshape: {err}. Run `python -m onshape_tracker --login` to sign in again.")
    elif args.command == "users":
        users(args.store, args.everything)
    else:
        load_dotenv(PROJECT_ROOT / ".env")
        tz = ZoneInfo(os.environ.get("TZ") or "America/Los_Angeles")
        since = args.since.replace(tzinfo=tz) if args.since and args.since.tzinfo is None else args.since
        gap, pad = timedelta(minutes=args.gap_minutes), timedelta(minutes=args.pad_minutes)
        if args.command == "leaderboard":
            leaderboard(args.store, gap, pad, since, tz, args.min_hours, args.everything)
        else:
            person_hours(args.store, args.name, gap, pad, since, tz, args.everything, args.exact)


if __name__ == "__main__":
    main()
