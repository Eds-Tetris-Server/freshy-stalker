# Onshape training tracker

A small Python CLI that estimates how long each robotics trainee worked on their Onshape documents over the past week, using document edit history, and posts a summary to Slack. It runs weekly (Sundays 11:30 pm Pacific) on a home server from a systemd user timer. `README.md` covers setup and usage for people; this file covers how the code works.

## Layout

```
onshape_tracker/
  __main__.py   CLI and the end-to-end flow
  config.py     loads .env into a Config; applies TZ
  onshape.py    read-only Onshape REST client, its dataclasses, and KeyTransport (API key)
  browser.py    BrowserTransport: sends requests from a logged-in headless Chrome; --login
  cache.py      saves edit history between runs (history-cache.json)
  activity.py   pure functions: edits -> sessions -> hours per person/document
  slack.py      builds Block Kit messages and posts them to the webhook
  company.py    separate CLI: all-time edit history of every team document (company-history/), per-person hours, leaderboard
tests/          pytest; no network (FakeClient serves canned responses)
run.sh          cron/systemd wrapper: finds conda, runs the CLI, appends to tracker.log
environment.yml conda env "onshape-tracker" (conda-forge only)
```

## Flow of one run (`python -m onshape_tracker`)

1. `load_config()` reads `.env` (keys, `ONSHAPE_AUTH`, root folder ID, `EXCLUDE_FOLDERS`, Slack webhook, `TZ`). `open_transport` picks the web session (`ONSHAPE_AUTH=session` or `--auth session`) or the API key. If the session is missing or expired, `BrowserTransport` signs in again with `ONSHAPE_EMAIL`/`ONSHAPE_PASSWORD` (`browser.sign_in`: email, Continue, password, Enter on `/signin`, then polls `sessioninfo`). It never tries to get past a verification code or captcha: it saves `sign-in-failure.png` and gives up. If it can't sign in, `open_transport` raises `SessionUnavailable`. `main` then posts `slack.signed_out_message` to the channel (it prints it with `--dry-run`; `--list-tree` skips it) and exits with an error. It must never fall back to the key on its own, because a full run costs about 130 key calls.
2. `cache.load()` reads `history-cache.json`. With `--refresh` the client starts with an empty cache, but the archive is still loaded so it can be merged back in step 6.
3. `client.person_folders(root)` lists the root folder (*8033 / Individual Training Work*). Each subfolder is one person; the name comes from the folder name minus any "'s folder" suffix (`person_name`).
4. `documents_in(folder)` lists every person folder recursively (one request per folder) and keeps documents whose `modifiedAt` is in the window. Don't go back to searching `/documents` here: with `filter=7` (company) it only returns documents the signed-in user created or opened, and it silently missed most trainees. Without a filter it returns every document the user can see, other teams' included, and its `owner` parameter is ignored.
5. `edits_since(doc, start)` reads each changed document's history (default workspace only).
6. `cache.save(cache.merge(archive, client.history_cache))` runs in a `finally`, so history fetched before an error is kept.
7. `activity.summarize()` turns edits into time. The CLI prints a table, then posts to Slack (or prints the JSON payload with `--dry-run`). `--list-tree` stops after step 4 and prints folders and changed documents.

The request count and the transport used are printed to stderr every run.

## How time is estimated (`activity.py`)

Onshape records a timestamp per edit (microversion), not time spent. Per document and user: edits are sorted, a pause longer than `--gap-minutes` (15) starts a new session, and each session counts as first-to-last-edit span plus `--pad-minutes` (5). A person's total is the sum over the documents in their folder, including edits by other people (mentors), whose names are listed as "also". The "No activity" list only names people whose folder was created or modified within `--roster-days` (60); older folders are counted in the footer.

## Onshape API: constraints that shape the code

- **The API-key budget is annual** (2,500–10,000 calls a year by plan), and API keys and private OAuth apps both count. Requests sent through the web session (`browser.py`) don't count, which is why session mode is the default and why listing every folder (about 130 requests in a busy week) is affordable. In key mode the same run costs that many calls, so the key is only used when asked for explicitly (`--auth key`).
- Key auth is HTTP Basic with the API key pair. Session auth runs `fetch()` with the session's cookies inside a page parked on `/api/users/sessioninfo`. That page is plain JSON with no scripts, so it can't navigate away mid-run, and its 200 doubles as the signed-in check (it's 204 when signed out). An earlier page, the `/favicon.ico` 404 page, did navigate away after a few seconds. Session mode isn't an Onshape-supported way to script access; the owner chose it knowingly.
- Every request goes through `OnshapeClient.get_json` → `transport.get(url) -> Reply`. 429 responses are retried using `Retry-After`.
- Folder contents come from `/api/globaltreenodes/folder/{id}` (undocumented, the endpoint the web UI uses). `list_folder` falls back to the documented `/documents?parentId=`, and raises if that endpoint ignores `parentId`, rather than paging through every document. It never falls back on 401/403.
- Document history returns **at most 50 entries, newest first**. Paging backward means querying `/documents/d/{did}/m/{oldestMicroversionId}/documenthistory`, which starts *at* that microversion, so each later page repeats its anchor entry. A page containing only the anchor means the document's first edit has been reached.

## History cache (`onshape.History`, `cache.py`)

History is append-only, so cached edits never go stale. A `History` holds a workspace's entries by microversion ID plus two markers:

- `complete_from`: every edit **after** this time is in `entries` (strictly after, because a page boundary can split edits with the same timestamp). `EARLIEST` means everything back to the first edit.
- `modified_at`: the document's `modifiedAt` as seen in the folder listing **before** the history was read.

`edits_since` makes no calls if the cached workspace and `modified_at` match the document and `complete_from < since`. Otherwise `history()` pages back from the newest edit. When a page contains any cached microversion, it merges with the cache (history is linear, so everything older down to `complete_from` is already there) and continues backward only if coverage still doesn't reach `since`. A cache entry for a different workspace is ignored.

The cache is a permanent archive: `cache.save` never drops edits or documents, and writes atomically through a `.tmp` file. Never write code that can shrink it. `cache.merge` keeps archived edits that a `--refresh` run didn't read again (a cache entry for a different workspace is replaced). An unreadable file is renamed to `history-cache.json.unreadable-<time>` and never overwritten. A wrong-version file loads as empty and *would* be overwritten, so a format change must bump `cache.VERSION` and migrate the old format in `load`.

## Company-wide history (`company.py`)

`python -m onshape_tracker.company [--all] fetch|users|hours NAME|leaderboard` is separate from the weekly report: the all-time edit history of every team document, branches included, for questions like one person's hours by month or a team leaderboard.

**Which documents count.** Top-level folders owned by a company in `COMPANY_IDS` (Highlander Robotics, John Dumper Inc) or listed in `EXTRA_FOLDERS` (Sattvik's *2023 Pivotavator Bot* and *WCP Cadathon Hero Heist*, Curtis's *Highlander Robotics WCP CADathon: Whirlpool*), minus `SKIPPED_FOLDERS` (*'26 Summer Camp Student Work*), at any depth, plus those companies' documents in no folder. In practice that's *8033* and everything under it, about 694 documents. FRC 840's folders are visible to the owner's account but deliberately not counted. Add or skip a folder or company in those sets when the owner asks; a folder inside 8033 needs nothing, because 8033 is listed recursively.

**Fetch, step 1: discovery** (`discover`, on the first fetch or with `fetch --discover`). Onshape has no call that lists a company's folders, and the `/documents` search ignores its `owner` filter (it returns every document the user can see, about 90 pages) and gives only each document's immediate folder. So discovery follows every folder up to its top-level folder through `folder_info`, cached in `folders.json` (unreadable folders as null; a 429 is never cached), and saves the top-level folders and folderless company documents to `discovered.json`. Run it again only when a new top-level folder or folderless document should be picked up.

**Fetch, step 2: listing** (`list_documents`, every fetch). Each included top-level folder is listed recursively, one request per folder (about 250), so moved and new documents are always seen; each folderless document is checked with one request; the list is de-duplicated by ID and written to `documents.json` (ID → name, folder path).

**Fetch, step 3: history.** A document is skipped when its saved `modified_at` matches; otherwise every workspace is read, main first. `read_workspace` pages back from a workspace's head and, with `stop_at_known`, stops at the first microversion already saved: that's how updates read only new edits and how branches stop where they join main. A document whose last read hit an error is read to the start again.

**Pacing.** Every company-fetch request goes through `PacedTransport` (`REQUEST_PAUSE`, 0.3 s), and always through `BrowserTransport`, never the API key. On Dec 16 2026, after about 22,000 unpaced requests in a few hours, Onshape rate-limited the whole account (429 with `Retry-After` of 10+ minutes), which also stopped the owner opening folders in the browser. `get_json` prints a line while it waits out a 429. Don't remove the pause, and stop any running fetch if the owner says Onshape isn't loading for them.

**Storage** (`company-history/`, git-ignored, about 70 MB; never delete it): `docs/<document id>.json` (name, `modified_at`, `errors`, `edits` as microversion ID → [date, user ID, username]), `documents.json`, `discovered.json`, `folders.json`. `docs/` also holds the history of about 1,000 other visible documents (FRC 840's and personal ones) from the first, unfiltered fetch, as of Dec 16 2026. Reports ignore them unless `--all` is given, and fetch no longer updates them.

**Reports** read only the saved data, so they're free and offline. `hours NAME` matches part of the name, case ignored (`--exact` for the whole name, so "Ben" isn't also "Ben F." or "Bennett"), and prints totals, by month and by document. `leaderboard` ranks everyone (`--since`, `--min-hours`). Both use the weekly report's session rules (15-minute gap, 5 minutes per session) on a person's edits merged across documents, so two documents open side by side count once; `hours` also prints the per-document sum the weekly report uses. Accounts are grouped by name with apostrophes normalized (`same_person`), so differently named accounts of one person stay separate, and Onshape's "System" account is left out (`NOT_PEOPLE`).

The owner has also asked for things computed ad hoc from this data with short scripts rather than commands: each person's longest calendar day and busiest rolling 24-hour window, month-by-month charts, and a shareable zip of CSVs (`people.csv`, `monthly_hours.csv`, `daily_hours.csv`, `best_24h_windows.csv`, `documents.csv`, `edits.csv` plus a README). Reuse `company.load_all`, `same_person`, `NOT_PEOPLE` and `activity.sessions`/`working_time` for those, so numbers match the leaderboard. The data shows when students were working down to the minute, so mention that when the owner wants to share it.

## Known limitations

- Weekly report: only the default workspace is read, so branch edits are missed (the company history reads every workspace), and only documents inside a person's folder (or its subfolders) count.
- Viewing without editing is invisible everywhere; estimated hours are a lower bound.

## Conventions

- Python 3.12, `requests`, `python-dotenv`, `pytest`, `playwright-python` (driving the system Google Chrome via `channel="chrome"`, so no browser download). Playwright is imported lazily, only for session runs.
- Use the conda env, not venv: `conda env create -f environment.yml` (on a fresh Anaconda install, create it with `--override-channels -c conda-forge`).
- Run tests with `conda run -n onshape-tracker python -m pytest -q`. Tests must never touch the network; extend `FakeClient` in `tests/test_onshape.py`. Its history route mimics the 50-entry, anchor-repeating pages.
- Style: frozen dataclasses, small functions, docstrings that explain *why* (usually an API quirk), type hints, lines up to about 140 characters.
- When behavior or the call cost changes, update `README.md` (its "API usage" section in particular).

## Secrets and side effects

- `.env` holds the Onshape API key pair and the Slack webhook. It is git-ignored and mode 600. Never commit it, print it, or copy its values into other files. `.env.example` lists the variables.
- `ONSHAPE_PASSWORD` in `.env` is the owner's Onshape password; `Config` keeps it out of `repr`. Never log or print it.
- `onshape-session.json` holds the owner's Onshape session cookies (from `--login` or an automatic sign-in) and signs in as them. It is git-ignored and written mode 600. Never print it, commit it, or copy it anywhere except the owner's own server.
- A run without `--dry-run` posts to a Slack channel the team sees. Use `--dry-run` or `--list-tree` while developing, and get the owner's OK before a real post.
- A run in key mode spends calls from the annual API budget; a session-mode run doesn't, but large bursts get the whole account rate-limited (see the company section). Don't run either in loops. Unit tests are free.
- Git-ignored runtime files: `.env`, `onshape-session.json*`, `sign-in-failure.png`, `history-cache.json*` (the edit archive: don't delete it), `company-history/` (company-wide history: don't delete it either), `tracker.log`.

## Deployment

The server holds a copy of the project in `~/projects/eds_onshape_tracker`, rsync'd from the laptop including `.git`, excluding `.env`, `onshape-session.json*`, `sign-in-failure.png`, `history-cache.json*`, `tracker.log`, `company-history/` and caches. Its `.env` has `ONSHAPE_AUTH=session` and the sign-in credentials, and it signs itself in and keeps its own session file. The conda env `onshape-tracker` runs from `/opt/anaconda3/bin/conda`. `company-history/` was copied over once (Dec 16 2026) and is updated on the server by running `fetch` there. `~/.config/systemd/user/onshape-tracker.timer` (`OnCalendar=Sun *-*-* 23:30:00`, `Persistent=true`) starts `onshape-tracker.service`, which runs `run.sh`. Linger is enabled so it runs while logged out. Check runs with `systemctl --user list-timers` and `tracker.log`. Each machine has its own history cache.
