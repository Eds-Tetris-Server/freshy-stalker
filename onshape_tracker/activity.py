"""Turn edit timestamps into estimated working time. Pure functions, no API calls."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .onshape import Document, HistoryEntry, PersonFolder


def sessions(times: list[datetime], gap: timedelta) -> list[tuple[datetime, datetime]]:
    """Group timestamps into (start, end) sessions, splitting wherever a pause exceeds `gap`."""
    result: list[tuple[datetime, datetime]] = []
    for t in sorted(times):
        if result and t - result[-1][1] <= gap:
            result[-1] = (result[-1][0], t)
        else:
            result.append((t, t))
    return result


def working_time(times: list[datetime], gap: timedelta, pad: timedelta) -> timedelta:
    """Each session's span from first to last edit, plus `pad` for work around its edits."""
    return sum(((end - start) + pad for start, end in sessions(times, gap)), timedelta())


def hours(td: timedelta) -> float:
    return td.total_seconds() / 3600


@dataclass
class DocumentActivity:
    document: Document
    edits: int
    time: timedelta
    time_by_user: dict[str, timedelta]
    days: set[date]


@dataclass
class PersonActivity:
    name: str
    documents: list[DocumentActivity]  # only documents with edits, most time first
    main_user: str | None  # the Onshape user with the most time in this person's documents
    recent: bool  # folder created or changed since the roster cutoff

    @property
    def time(self) -> timedelta:
        return sum((d.time for d in self.documents), timedelta())

    @property
    def edits(self) -> int:
        return sum(d.edits for d in self.documents)

    @property
    def days(self) -> set[date]:
        return set().union(*(d.days for d in self.documents))

    def other_editors(self, doc: DocumentActivity) -> list[str]:
        return sorted(user for user in doc.time_by_user if user != self.main_user)


def document_activity(document: Document, edits: list[HistoryEntry], gap: timedelta, pad: timedelta) -> DocumentActivity:
    # Sessions are per user, so two people editing at once both get their time counted.
    times_by_user: dict[str, list[datetime]] = defaultdict(list)
    for edit in edits:
        times_by_user[edit.username].append(edit.date)
    time_by_user = {user: working_time(times, gap, pad) for user, times in times_by_user.items()}
    return DocumentActivity(
        document=document,
        edits=len(edits),
        time=sum(time_by_user.values(), timedelta()),
        time_by_user=time_by_user,
        days={edit.date.astimezone().date() for edit in edits},
    )


def is_recent(folder: PersonFolder, since: datetime) -> bool:
    """Whether the folder was created or changed (e.g. a document added) at or after `since`."""
    return any(t and t >= since for t in (folder.created_at, folder.modified_at))


def summarize(
    people: list[tuple[PersonFolder, list[tuple[Document, list[HistoryEntry]]]]],
    gap: timedelta,
    pad: timedelta,
    recent_since: datetime,
) -> list[PersonActivity]:
    """Per-person activity, most time first. People with no edits are kept, with zero time."""
    result = []
    for folder, documents in people:
        activities = [document_activity(doc, edits, gap, pad) for doc, edits in documents if edits]
        activities.sort(key=lambda a: a.time, reverse=True)
        user_totals: dict[str, timedelta] = defaultdict(timedelta)
        for activity in activities:
            for user, time in activity.time_by_user.items():
                user_totals[user] += time
        main_user = max(user_totals, key=user_totals.get) if user_totals else None
        result.append(PersonActivity(folder.name, activities, main_user, is_recent(folder, recent_since)))
    result.sort(key=lambda p: p.time, reverse=True)
    return result
