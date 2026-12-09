"""Format the weekly summary as Slack Block Kit messages and post them to a webhook."""

from datetime import datetime

import requests

from .activity import PersonActivity, hours

MAX_BLOCKS = 50
MAX_SECTION_CHARS = 3000
MAX_NAME_CHARS = 80


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def title(start: datetime, end: datetime) -> str:
    start, end = start.astimezone(), end.astimezone()
    return f"Onshape training activity: {start:%b} {start.day} – {end:%b} {end.day}"


def person_lines(person: PersonActivity) -> list[str]:
    lines = [f"*{escape(person.name)}*: {hours(person.time):.1f} h across {plural(len(person.days), 'day')}"]
    for doc in person.documents:
        line = f"• {escape(truncate(doc.document.name, MAX_NAME_CHARS))}: {hours(doc.time):.1f} h ({plural(doc.edits, 'edit')})"
        others = person.other_editors(doc)
        if others:
            line += f" _(also edited by {escape(', '.join(others))})_"
        lines.append(line)
    return lines


def pack(lines: list[str], limit: int = MAX_SECTION_CHARS) -> list[str]:
    """Join lines into as few chunks as fit within Slack's section text limit."""
    chunks = [""]
    for line in lines:
        candidate = f"{chunks[-1]}\n{line}" if chunks[-1] else line
        if len(candidate) > limit and chunks[-1]:
            chunks.append(line)
        else:
            chunks[-1] = candidate
    return chunks


def section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def signed_out_message(reason: str, host: str) -> dict:
    """Posted instead of the report when the tracker's Onshape sign-in has lapsed."""
    text = "Onshape training report skipped: the tracker is signed out of Onshape"
    return {
        "text": text,
        "blocks": [
            section(
                f":warning: *{text}* ({escape(reason)}).\n"
                f"Sign in again with `python -m onshape_tracker --login` on {escape(host)}, or log in on another computer "
                "and copy `onshape-session.json` there. Running it once with `--auth key` sends this week's report using API calls."
            )
        ],
    }


def build_messages(
    people: list[PersonActivity],
    start: datetime,
    end: datetime,
    gap_minutes: float,
    pad_minutes: float,
    roster_days: float,
) -> list[dict]:
    heading = title(start, end)
    blocks: list[dict] = [{"type": "header", "text": {"type": "plain_text", "text": heading}}]
    active = [p for p in people if p.edits]
    idle = [p for p in people if not p.edits and p.recent]
    hidden = len(people) - len(active) - len(idle)
    for person in active:
        blocks += [section(chunk) for chunk in pack(person_lines(person))]
    if not active:
        blocks.append(section("No edits in any training document this week."))
    if idle:
        blocks.append(section("*No activity:* " + escape(", ".join(p.name for p in idle))))
    note = (
        f"Estimated from Onshape edit history: edits less than {gap_minutes:g} min apart count as one "
        f"session, plus {pad_minutes:g} min per session. Time spent only viewing a document isn't counted."
    )
    if hidden:
        note += f" {plural(hidden, 'older folder')} with no changes in the last {roster_days:g} days not listed."
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": note}]})
    return [{"text": heading, "blocks": blocks[i : i + MAX_BLOCKS]} for i in range(0, len(blocks), MAX_BLOCKS)]


def post(webhook_url: str, messages: list[dict]) -> None:
    for message in messages:
        resp = requests.post(webhook_url, json=message, timeout=30)
        if resp.status_code != 200:
            raise RuntimeError(f"Slack webhook returned HTTP {resp.status_code}: {resp.text[:200]}")
