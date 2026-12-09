# Onshape training tracker

A small Python CLI that estimates how long each robotics trainee worked on their Onshape documents over the past week, using document edit history, and posts a summary to Slack. It runs weekly (Sundays 11:30 pm Pacific) on a home server from a systemd user timer. `README.md` covers setup and usage for people; this file covers how the code works.

## Layout

```
onshape_tracker/
  __main__.py   CLI and the end-to-end flow
  config.py     loads .env into a Config; applies TZ
  onshape.py    read-only Onshape REST client and its dataclasses
  cache.py      saves edit history between runs (history-cache.json)
  activity.py   pure functions: edits -> sessions -> hours per person/document
  slack.py      builds Block Kit messages and posts them to the webhook
tests/          pytest; no network (FakeClient serves canned responses)
run.sh          cron/systemd wrapper: finds conda, runs the CLI, appends to tracker.log
environment.yml conda env "onshape-tracker" (conda-forge only)
```

## Flow of one run (`python -m onshape_tracker`)

1. `load_config()` reads `.env` (keys, root folder ID, `EXCLUDE_FOLDERS`, Slack webhook, `TZ`).
2. `cache.load()` reads `history-cache.json`. With `--refresh` the client starts with an empty cache, but the archive is still loaded so it can be merged back in step 6.
3. `client.person_folders(root)` lists the root folder (*8033 / Individual Training Work*). Each subfolder is one person; the name comes from the folder name minus any "'s folder" suffix (`person_name`).
4. For each distinct folder owner, `documents_modified_since(owner, start)` searches `/documents` sorted by `modifiedAt` descending and stops at the window start. Results are grouped by `parent_id`, so only documents sitting **directly** in a person folder count.
5. `edits_since(doc, start)` reads each changed document's history (default workspace only).
6. `cache.save(cache.merge(archive, client.history_cache))` runs in a `finally`, so history fetched before an error is kept.
7. `activity.summarize()` turns edits into time. The CLI prints a table, then posts to Slack (or prints the JSON payload with `--dry-run`). `--list-tree` stops after step 4 and prints folders and changed documents.

The API call count is printed to stderr every run.

## How time is estimated (`activity.py`)

Onshape records a timestamp per edit (microversion), not time spent. Per document and user: edits are sorted, a pause longer than `--gap-minutes` (15) starts a new session, and each session counts as first-to-last-edit span plus `--pad-minutes` (5). A person's total is the sum over the documents in their folder, including edits by other people (mentors), whose names are listed as "also". The "No activity" list only names people whose folder was created or modified within `--roster-days` (60); older folders are counted in the footer.

## Onshape API: constraints that shape the code

- **The call budget is annual** (2,500–10,000 calls a year by plan), and API keys and private OAuth apps both count. Every change should keep calls down. A typical weekly run is about 8–10 calls; a rerun with a warm cache is about 2.
- Auth is HTTP Basic with the API key pair. 429 responses are retried using `Retry-After`.
- Folder contents come from `/api/globaltreenodes/folder/{id}` (undocumented, the endpoint the web UI uses). `list_folder` falls back to the documented `/documents?parentId=`, and raises if that endpoint ignores `parentId`, rather than paging through every document. It never falls back on 401/403.
- `/documents` search pages hold at most 20 items. `filter` is 7 for company owners and 6 for user owners (`SEARCH_FILTER_BY_OWNER_TYPE`).
- Document history returns **at most 50 entries, newest first**. Paging backward means querying `/documents/d/{did}/m/{oldestMicroversionId}/documenthistory`, which starts *at* that microversion, so each later page repeats its anchor entry. A page containing only the anchor means the document's first edit has been reached.

## History cache (`onshape.History`, `cache.py`)

History is append-only, so cached edits never go stale. A `History` holds a workspace's entries by microversion ID plus two markers:

- `complete_from`: every edit **after** this time is in `entries` (strictly after, because a page boundary can split edits with the same timestamp). `EARLIEST` means everything back to the first edit.
- `modified_at`: the document's `modifiedAt` as seen in the search **before** the history was read.

`edits_since` makes no calls if the cached workspace and `modified_at` match the document and `complete_from < since`. Otherwise `history()` pages back from the newest edit. When a page contains any cached microversion, it merges with the cache (history is linear, so everything older down to `complete_from` is already there) and continues backward only if coverage still doesn't reach `since`. A cache entry for a different workspace is ignored.

The cache is a permanent archive: `cache.save` never drops edits or documents, and writes atomically through a `.tmp` file. Never write code that can shrink it. `cache.merge` keeps archived edits that a `--refresh` run didn't read again (a cache entry for a different workspace is replaced). An unreadable file is renamed to `history-cache.json.unreadable-<time>` and never overwritten. A wrong-version file loads as empty and *would* be overwritten, so a format change must bump `cache.VERSION` and migrate the old format in `load`.

## Known limitations (by design, to save calls)

- Only documents owned by the person folder's owner are found (normally the company).
- Only documents directly inside a person folder count, not ones in subfolders.
- Only the default workspace is read; branch edits are missed.
- Viewing without editing is invisible.

## Conventions

- Python 3.12, `requests`, `python-dotenv`, `pytest`. Use the conda env, not venv: `conda env create -f environment.yml` (on a fresh Anaconda install, create it with `--override-channels -c conda-forge`).
- Run tests with `conda run -n onshape-tracker python -m pytest -q`. Tests must never touch the network; extend `FakeClient` in `tests/test_onshape.py`. Its history route mimics the 50-entry, anchor-repeating pages.
- Style: frozen dataclasses, small functions, docstrings that explain *why* (usually an API quirk), type hints, lines up to about 140 characters.
- When behavior or the call cost changes, update `README.md` (its "API usage" section in particular).

## Secrets and side effects

- `.env` holds the Onshape API key pair and the Slack webhook. It is git-ignored and mode 600. Never commit it, print it, or copy its values into other files. `.env.example` lists the variables.
- A run without `--dry-run` posts to a Slack channel the team sees. Use `--dry-run` or `--list-tree` while developing, and get the owner's OK before a real post.
- Every live run spends Onshape API calls from the annual budget, so don't run it in loops. Unit tests are free.
- Git-ignored runtime files: `.env`, `history-cache.json*` (the edit archive: don't delete it), `tracker.log`.

## Deployment

The server holds a copy of the project (rsync'd, including `.env`, excluding `history-cache.json`, `tracker.log` and caches) in `~/projects/eds_onshape_tracker`, with the conda env `onshape-tracker`. `~/.config/systemd/user/onshape-tracker.timer` (`OnCalendar=Sun *-*-* 23:30:00`, `Persistent=true`) starts `onshape-tracker.service`, which runs `run.sh`. Linger is enabled so it runs while logged out. Check runs with `systemctl --user list-timers` and `tracker.log`. Each machine has its own history cache.
