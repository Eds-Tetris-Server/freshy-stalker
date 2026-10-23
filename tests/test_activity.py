from datetime import datetime, timedelta, timezone

from onshape_tracker.activity import hours, is_recent, sessions, summarize, working_time
from onshape_tracker.onshape import Document, HistoryEntry, PersonFolder
from onshape_tracker.slack import build_messages, pack

GAP = timedelta(minutes=15)
PAD = timedelta(minutes=5)
T0 = datetime(2026, 10, 20, 12, 0, tzinfo=timezone.utc)
RECENT = T0 - timedelta(days=60)
OLD = T0 - timedelta(days=400)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def edit(minutes: float, user: str = "Marcus Fang", mid: str | None = None) -> HistoryEntry:
    return HistoryEntry(mid or f"mv{minutes}-{user}", at(minutes), "uid", user, "Part Studio 1 :: Edit")


def doc(doc_id: str, name: str, modified: datetime = T0) -> Document:
    return Document(doc_id, name, modified, f"parent-{doc_id}", f"ws-{doc_id}")


def person(name: str, docs: list[tuple[Document, list[HistoryEntry]]], created: datetime = T0):
    """A (PersonFolder, [(document, edits)]) pair, as summarize() takes it."""
    return PersonFolder(name, name, f"f-{name}", created, created, ("company", 1)), docs


def test_single_edit_counts_as_pad():
    assert working_time([at(0)], GAP, PAD) == PAD


def test_continuous_edits_form_one_session():
    assert working_time([at(0), at(5), at(10)], GAP, PAD) == timedelta(minutes=15)


def test_gap_equal_to_threshold_stays_in_session():
    assert sessions([at(0), at(15)], GAP) == [(at(0), at(15))]
    assert working_time([at(0), at(15)], GAP, PAD) == timedelta(minutes=20)


def test_gap_longer_than_threshold_splits_session():
    assert sessions([at(0), at(16)], GAP) == [(at(0), at(0)), (at(16), at(16))]
    assert working_time([at(0), at(16)], GAP, PAD) == timedelta(minutes=10)


def test_unsorted_input_is_sorted():
    assert sessions([at(30), at(0), at(10)], GAP) == [(at(0), at(10)), (at(30), at(30))]


def test_users_are_sessionized_separately():
    cart = doc("d1", "Robot Cart", T0)
    # Marcus works 0-60 (65 min); a mentor makes two separate edits (5 + 5 min).
    edits = [edit(m) for m in range(0, 61, 10)] + [edit(20, "Mentor"), edit(50, "Mentor")]
    [marcus] = summarize([person("Marcus", [(cart, edits)])], GAP, PAD, RECENT)
    [activity] = marcus.documents
    assert activity.time_by_user == {"Marcus Fang": timedelta(minutes=65), "Mentor": timedelta(minutes=10)}
    assert marcus.time == timedelta(minutes=75)
    assert marcus.main_user == "Marcus Fang"
    assert marcus.other_editors(activity) == ["Mentor"]
    assert marcus.edits == 9


def test_summary_sorts_by_time_and_keeps_idle_people():
    a = doc("a", "Gearbox", T0)
    b = doc("b", "Drivetrain", T0)
    report = summarize(
        [
            person("Emma", [(a, [])]),
            person("Alex", [(a, [edit(0, "Alex Choy")])]),
            person("Yajwan", [(a, [edit(0, "Yajwan")]), (b, [edit(m, "Yajwan") for m in (0, 10, 20)])]),
        ],
        GAP,
        PAD,
        RECENT,
    )
    assert [p.name for p in report] == ["Yajwan", "Alex", "Emma"]
    assert [d.document.name for d in report[0].documents] == ["Drivetrain", "Gearbox"]
    assert report[2].documents == [] and report[2].time == timedelta()
    assert hours(report[0].time) == 0.5


def test_active_days_counts_distinct_dates():
    gusset = doc("d", "T Gusset", T0)
    edits = [edit(0), edit(48 * 60)]  # two days apart, so distinct in any timezone
    [max_] = summarize([person("Max", [(gusset, edits)])], GAP, PAD, RECENT)
    assert len(max_.days) == 2


def test_recent_means_folder_created_or_changed_recently():
    def folder(created, modified):
        return PersonFolder("P", "P", "f", created, modified, None)

    assert is_recent(folder(T0, T0), RECENT)
    assert is_recent(folder(OLD, T0), RECENT)  # e.g. a document was added to an old folder
    assert not is_recent(folder(OLD, OLD), RECENT)
    assert not is_recent(folder(None, None), RECENT)


def test_slack_message_lists_recent_idle_people_only():
    cart = doc("d", "Robot <Cart> & Co", T0)
    report = summarize(
        [
            person("Marcus", [(cart, [edit(0), edit(10)])]),
            person("Emma", []),
            person("Alumni", [(doc("o", "Old", OLD), [])], created=OLD),
        ],
        GAP,
        PAD,
        RECENT,
    )
    [message] = build_messages(report, T0 - timedelta(days=7), T0, 15, 5, 60)
    sections = "\n".join(b["text"]["text"] for b in message["blocks"] if b["type"] == "section")
    assert "*Marcus*: 0.2 h across 1 day" in sections
    assert "Robot &lt;Cart&gt; &amp; Co: 0.2 h (2 edits)" in sections
    assert "*No activity:* Emma" in sections
    assert "Alumni" not in sections
    assert "1 older folder with no changes in the last 60 days not listed" in message["blocks"][-1]["elements"][0]["text"]
    assert message["blocks"][0]["type"] == "header"


def test_slack_messages_split_at_block_limit():
    report = summarize(
        [person(f"P{i}", [(doc(str(i), f"Doc {i}", T0), [edit(0, f"P{i}")])]) for i in range(60)], GAP, PAD, RECENT
    )
    messages = build_messages(report, T0, T0, 15, 5, 60)
    assert len(messages) == 2
    assert all(len(m["blocks"]) <= 50 for m in messages)


def test_pack_respects_section_limit():
    chunks = pack(["x" * 1000] * 5, limit=3000)
    assert all(len(c) <= 3000 for c in chunks)
    assert sum(c.count("x") for c in chunks) == 5000
