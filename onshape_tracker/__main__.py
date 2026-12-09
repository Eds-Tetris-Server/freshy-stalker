"""CLI: estimate each trainee's Onshape time over the past week and post it to Slack."""

import argparse
import json
import socket
import sys
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone

from . import cache, slack
from .activity import PersonActivity, hours, summarize
from .config import Config, load_config
from .onshape import Document, KeyTransport, OnshapeClient, OnshapeError, PersonFolder, SessionUnavailable, Transport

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
    parser.add_argument("--login", action="store_true", help="sign in to Onshape in a browser window and save the session, then exit")
    parser.add_argument("--auth", choices=["session", "key"], help="how to reach Onshape (default: ONSHAPE_AUTH, else key)")
    return parser.parse_args(argv)


def day(t: datetime | None) -> str:
    return f"{t.astimezone():%Y-%m-%d}" if t else "?"


def print_tree(people: list[PersonFolder], docs_by_folder: dict[str, list[Document]], listing: str | None, days: float) -> None:
    changed = sum(len(docs) for docs in docs_by_folder.values())
    print(f"Folder contents listed via: {listing}")
    print(f"{len(people)} person folders. {changed} of their documents changed in the last {days:g} days.\n")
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


def open_transport(config: Config, auth: str, stack: ExitStack) -> Transport:
    """The browser session or the API key, as asked.

    A session run never falls back to the key: listing every folder costs about 130 key calls,
    so an expired session raises SessionUnavailable instead of quietly spending the allowance.
    """
    if auth == "session":
        from . import browser  # Playwright is only needed for session runs

        credentials = (config.email, config.password) if config.email and config.password else None
        return stack.enter_context(browser.BrowserTransport(config.base_url, credentials))
    if not (config.access_key and config.secret_key):
        raise SystemExit("Set ONSHAPE_ACCESS_KEY and ONSHAPE_SECRET_KEY in .env, or use the web session (--login)")
    return KeyTransport(config.access_key, config.secret_key)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    config = load_config()
    if args.login:
        from . import browser

        browser.login(config.base_url)
        return
    with ExitStack() as stack:
        try:
            transport = open_transport(config, args.auth or config.auth, stack)
        except SessionUnavailable as err:
            report_signed_out(args, config, err)
            raise SystemExit(f"Can't reach Onshape: {err}. Run `python -m onshape_tracker --login` to sign in again.")
        run(args, config, transport)


def report_signed_out(args: argparse.Namespace, config: Config, err: SessionUnavailable) -> None:
    """Tell the channel this week's report didn't happen, so a lapsed sign-in doesn't go unnoticed."""
    if args.list_tree:
        return
    message = slack.signed_out_message(str(err), socket.gethostname())
    if args.dry_run:
        print(json.dumps(message, indent=2, ensure_ascii=False))
    elif config.slack_webhook_url:
        try:
            slack.post(config.slack_webhook_url, [message])
            print("Posted a signed-out notice to Slack.", file=sys.stderr)
        except (RuntimeError, OSError) as post_err:  # requests' errors are OSErrors
            print(f"Couldn't post the signed-out notice to Slack: {post_err}", file=sys.stderr)


def run(args: argparse.Namespace, config: Config, transport: Transport) -> None:
    folder_id = args.folder_id or config.root_folder_id
    if not folder_id:
        raise SystemExit("Set ONSHAPE_ROOT_FOLDER_ID in .env or pass --folder-id")
    if not (args.dry_run or args.list_tree or config.slack_webhook_url):
        raise SystemExit("Set SLACK_WEBHOOK_URL in .env, or use --dry-run to print the message instead")

    archive = cache.load()
    client = OnshapeClient(config.base_url, transport, {} if args.refresh else archive)
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=args.days)
    try:
        people = client.person_folders(folder_id, config.exclude_folders)
        if not people:
            raise SystemExit(f"No person folders found in folder {folder_id}")
        # One request per folder: free through the web session, but about 60 API-key calls a run.
        docs_by_folder = {
            p.folder_id: [doc for doc in client.documents_in(p.folder_id) if doc.modified_at and doc.modified_at >= start]
            for p in people
        }
        if args.list_tree:
            print_tree(people, docs_by_folder, client.folder_listing, args.days)
            return
        edits = [(p, [(doc, client.edits_since(doc, start)) for doc in docs_by_folder.get(p.folder_id, [])]) for p in people]
    except OnshapeError as err:
        raise SystemExit(f"Onshape API error: {err}")
    finally:
        print(f"Onshape API calls this run: {client.calls} ({transport.label})", file=sys.stderr)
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
