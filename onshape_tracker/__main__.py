"""CLI: estimate each trainee's Onshape time over the past week and post it to Slack."""

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import cache, slack
from .activity import PersonActivity, hours, summarize
from .config import load_config
from .onshape import Document, OnshapeClient, OnshapeError, PersonFolder

NAME_WIDTH = 22


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m onshape_tracker", description=__doc__)
    parser.add_argument("--days", type=float, default=7, help="length of the window ending now (default: 7)")
    parser.add_argument("--gap-minutes", type=float, default=15, help="a pause longer than this starts a new session (default: 15)")
    parser.add_argument("--pad-minutes", type=float, default=5, help="time added to every session (default: 5)")
    parser.add_argument(
        "--roster-days",
        type=float,
        default=60,
        help="leave people out of the no-activity list if their folder hasn't been created or changed in this many days (default: 60)",
    )
    parser.add_argument("--folder-id", help="parent folder of the per-person folders (default: ONSHAPE_ROOT_FOLDER_ID)")
    parser.add_argument("--dry-run", action="store_true", help="print the Slack message instead of posting it")
    parser.add_argument(
        "--list-tree", action="store_true", help="list the person folders and the documents changed in the window, then exit"
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help=f"read the window's history from Onshape again instead of from {cache.CACHE_PATH.name} (older saved history is kept)",
    )
    return parser.parse_args(argv)


def day(t: datetime | None) -> str:
    return f"{t.astimezone():%Y-%m-%d}" if t else "?"


def print_tree(
    people: list[PersonFolder], docs_by_folder: dict[str, list[Document]], changed: int, listing: str | None, days: float
) -> None:
    in_folders = sum(len(docs_by_folder.get(p.folder_id, [])) for p in people)
    print(f"Folder contents listed via: {listing}")
    print(
        f"{len(people)} person folders. {changed} documents changed in the last {days:g} days; "
        f"{in_folders} of them are directly inside a person folder.\n"
    )
    print(f"{'Person':<{NAME_WIDTH}}{'Created':<12}{'Changed':<12}Documents changed in the window")
    for person in people:
        docs = ", ".join(slack.truncate(d.name, 40) for d in docs_by_folder.get(person.folder_id, []))
        name = slack.truncate(person.name, NAME_WIDTH - 1)
        print(f"{name:<{NAME_WIDTH}}{day(person.created_at):<12}{day(person.modified_at):<12}{docs}")


def print_table(report: list[PersonActivity], start: datetime, end: datetime) -> None:
    print(slack.title(start, end))
    print(f"\n{'Person':<{NAME_WIDTH}}{'Hours':>7}{'Edits':>7}{'Days':>6}  Document")
    shown = [p for p in report if p.edits or p.recent]
    for person in shown:
        print(f"{slack.truncate(person.name, NAME_WIDTH - 1):<{NAME_WIDTH}}{hours(person.time):>7.1f}{person.edits:>7}{len(person.days):>6}")
        for doc in person.documents:
            name = slack.truncate(doc.document.name, 60)
            others = person.other_editors(doc)
            if others:
                name += f"  (also: {', '.join(others)})"
            print(f"{'':<{NAME_WIDTH}}{hours(doc.time):>7.1f}{doc.edits:>7}{len(doc.days):>6}  {name}")
    if len(shown) < len(report):
        print(f"({len(report) - len(shown)} older folders with no recent changes not shown)")
    print()


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    config = load_config()
    folder_id = args.folder_id or config.root_folder_id
    if not folder_id:
        raise SystemExit("Set ONSHAPE_ROOT_FOLDER_ID in .env or pass --folder-id")
    if not (args.dry_run or args.list_tree or config.slack_webhook_url):
        raise SystemExit("Set SLACK_WEBHOOK_URL in .env, or use --dry-run to print the message instead")

    archive = cache.load()
    client = OnshapeClient(config.base_url, config.access_key, config.secret_key, {} if args.refresh else archive)
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=args.days)
    try:
        people = client.person_folders(folder_id, config.exclude_folders)
        if not people:
            raise SystemExit(f"No person folders found in folder {folder_id}")
        # Find the week's changed documents with a search instead of listing every person's
        # folder, and keep the ones that sit directly in a person folder.
        changed = [doc for owner in {p.owner for p in people if p.owner} for doc in client.documents_modified_since(owner, start)]
        docs_by_folder: dict[str, list[Document]] = defaultdict(list)
        for doc in changed:
            docs_by_folder[doc.parent_id].append(doc)
        if args.list_tree:
            print_tree(people, docs_by_folder, len(changed), client.folder_listing, args.days)
            return
        edits = [(p, [(doc, client.edits_since(doc, start)) for doc in docs_by_folder.get(p.folder_id, [])]) for p in people]
    except OnshapeError as err:
        raise SystemExit(f"Onshape API error: {err}")
    finally:
        print(f"Onshape API calls this run: {client.calls}", file=sys.stderr)
        if not args.list_tree:
            # Saved even after an error, so a retry doesn't fetch the same history again.
            cache.save(cache.merge(archive, client.history_cache))

    report = summarize(
        edits,
        timedelta(minutes=args.gap_minutes),
        timedelta(minutes=args.pad_minutes),
        recent_since=end - timedelta(days=args.roster_days),
    )
    print_table(report, start, end)
    messages = slack.build_messages(report, start, end, args.gap_minutes, args.pad_minutes, args.roster_days)
    if args.dry_run:
        print(json.dumps(messages, indent=2, ensure_ascii=False))
    else:
        slack.post(config.slack_webhook_url, messages)
        print(f"Posted to Slack ({len(messages)} message{'s' if len(messages) != 1 else ''}).")


if __name__ == "__main__":
    main()
