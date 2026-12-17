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
  company.py    separate CLI: saves every company document's history (company-history/) and reports one person's time
tests/          pytest; no network (FakeClient serves canned responses)
run.sh          cron/systemd wrapper: finds conda, runs the CLI, appends to tracker.log
environment.yml conda env "onshape-tracker" (conda-forge only)
```

## Flow of one run (`python -m onshape_tracker`)

1. `load_config()` reads `.env` (keys, `ONSHAPE_AUTH`, root folder ID, `EXCLUDE_FOLDERS`, Slack webhook, `TZ`). `open_transport` picks the web session (`ONSHAPE_AUTH=session` or `--auth session`) or the API key. If the session is missing or expired, `BrowserTransport` signs in again with `ONSHAPE_EMAIL`/`ONSHAPE_PASSWORD` (`browser.sign_in`: email, Continue, password, Enter on `/signin`, then polls `sessioninfo`). It never tries to get past a verification code or captcha: it saves `sign-in-failure.png` and gives up. If it can't sign in, `open_transport` raises `SessionUnavailable`. `main` then posts `slack.signed_out_message` to the channel (it prints it with `--dry-run`; `--list-tree` skips it) and exits with an error. It must never fall back to the key on its own, because a full run costs about 130 key calls.
2. `cache.load()` reads `history-cache.json`. With `--refresh` the client starts with an empty cache, but the archive is still loaded so it can be merged back in step 6.
3. `client.person_folders(root)` lists the root folder (*8033 / Individual Training Work*). Each subfolder is one person; the name comes from the folder name minus any "'s folder" suffix (`person_name`).
4. `documents_in(folder)` lists every person folder recursively (one request per folder) and keeps documents whose `modifiedAt` is in the window. Don't go back to searching `/documents`: filtered by company, the search only returns documents the signed-in user created or opened, and it silently missed most trainees.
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

`python -m onshape_tracker.company fetch|users|hours NAME|leaderboard` is separate from the weekly report. It covers documents in top-level folders owned by a company in `COMPANY_IDS` (Highlander Robotics and John Dumper Inc) or listed in `EXTRA_FOLDERS` (two of Sattvik's folders and one of Curtis's), minus `SKIPPED_FOLDERS` (the '26 summer camp folder), at any depth, plus those companies' documents in no folder. Add a folder or company there when the owner asks. A fetch has two steps. **Discovery** (`discover`, first run or `fetch --discover`) finds which top-level folders exist and which company documents are in no folder. Onshape has no call that lists a company's folders, and the `/documents` search ignores its `owner` filter (it returns every document the signed-in user can see, about 90 pages, FRC 840's included) and only gives each document's immediate folder, so discovery follows folders up to the top through `folder_info`, cached in `folders.json` (unreadable folders as null; a 429 is never cached). The result is saved to `discovered.json`. **Listing** (`list_documents`, every fetch) lists each included top-level folder recursively, one request per folder, so moved and new documents are always seen, and checks each folderless document with one request. Every company-fetch request goes through `PacedTransport` (`REQUEST_PAUSE`, 0.3 s): Onshape rate-limits fast bursts for the whole account, and on Dec 16 2026, after about 22,000 requests in a few hours, it refused folder listings for 10+ minutes, which also stopped the owner opening folders in the browser. `get_json` prints a line while it waits out a 429. The result is `company-history/documents.json` (ID → name, folder path); `users`, `hours` and `leaderboard` only count documents listed there, so history saved under `docs/` for other documents (FRC 840's, from the first fetch) is kept but ignored unless `--all` is given. Never delete it.

History is read from every workspace, main first. `read_workspace` pages back from a workspace's head; with `stop_at_known` it stops at the first microversion already saved, which is how branches stop where they join main and how updates read only new edits. A document is skipped when its saved `modified_at` matches, and read to the start again if its last read hit an error. One JSON file per document in `company-history/docs/`, written atomically. It always uses `BrowserTransport`, because a full fetch is thousands of requests. The leaderboard groups accounts by name (apostrophes normalized) and leaves out Onshape's "System" account.

## Known limitations

- Only the default workspace is read; branch edits are missed.
- Only documents inside a person's folder (or its subfolders) count.
- Viewing without editing is invisible.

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
- Every live run spends Onshape API calls from the annual budget, so don't run it in loops. Unit tests are free.
- Git-ignored runtime files: `.env`, `onshape-session.json*`, `sign-in-failure.png`, `history-cache.json*` (the edit archive: don't delete it), `company-history/` (company-wide history: don't delete it either), `tracker.log`.

## Deployment

The server holds a copy of the project (rsync'd, including `.env` and `onshape-session.json`, excluding `history-cache.json`, `tracker.log` and caches) in `~/projects/eds_onshape_tracker`, with the conda env `onshape-tracker`. `~/.config/systemd/user/onshape-tracker.timer` (`OnCalendar=Sun *-*-* 23:30:00`, `Persistent=true`) starts `onshape-tracker.service`, which runs `run.sh`. Linger is enabled so it runs while logged out. Check runs with `systemctl --user list-timers` and `tracker.log`. Each machine has its own history cache.
