# Onshape training tracker

Estimates how long each trainee worked on each of their Onshape documents over the past week and posts a summary to Slack.

It reads a parent folder (currently Highlander Robotics' *8033 / Individual Training Work*) where every subfolder belongs to one person. It lists each person's folder, including subfolders, finds the documents modified during the window, and pulls their edit history.

Everyone with edits in the window is reported. The "No activity" list only names current trainees: people whose folder was created or changed (e.g. a document added) within `--roster-days` (default 60). Folders from past seasons are counted in the footer but not named.

## How time is estimated

Onshape doesn't record time spent, only a timestamp per edit. For each document and user:

- Edits are grouped into sessions; a pause longer than `--gap-minutes` (default 15) starts a new session.
- Each session counts as its first-to-last-edit span plus `--pad-minutes` (default 5), which covers work around the edits and gives a single-edit session some time.
- A person's total is the sum over the documents in their folder. Edits by someone else in a trainee's document (e.g. a mentor) count toward that trainee's total, and the report names the other editors.

Time spent only viewing a document is invisible. Treat the numbers as a consistent estimate, not a timesheet.

## Setup

1. `conda env create -f environment.yml && conda activate onshape-tracker`. Google Chrome must be installed (Playwright drives it for the web session).
2. Create an API key at [dev-portal.onshape.com](https://dev-portal.onshape.com) with read scope. The account that creates it must be able to see the training folders. It's only used with `ONSHAPE_AUTH=key` or `--auth key`.
3. Create a Slack app with an [incoming webhook](https://api.slack.com/messaging/webhooks) for the channel to post to.
4. `cp .env.example .env` and fill in the keys, the root folder ID (the hex string in the folder's Onshape URL), any non-person subfolders to skip (`EXCLUDE_FOLDERS`), and the webhook URL.
5. Put the Onshape email and password of an account that can see the training folders in `.env` (`ONSHAPE_EMAIL`, `ONSHAPE_PASSWORD`). The tracker signs in by itself in headless Chrome whenever its saved session is missing or expired, and keeps the session in `onshape-session.json` (git-ignored, mode 600; it signs in as you, so treat it like a password). This needs an email-and-password Onshape login without 2-step verification. Otherwise leave them empty and run `python -m onshape_tracker --login`, which opens Chrome for you to sign in by hand. On a server without a screen, log in on your own computer and copy the file over (`scp -p`).

After changes to `environment.yml`: `conda env update -f environment.yml`.

## Usage

```sh
python -m onshape_tracker --list-tree   # show the person folders and which documents changed this week
python -m onshape_tracker --dry-run     # print the table and Slack payload without posting
python -m onshape_tracker               # print the table and post to Slack
```

Other options: `--days 14`, `--gap-minutes 20`, `--pad-minutes 0`, `--roster-days 90`, `--folder-id <id>`, `--refresh` to re-read the week's history instead of using the cache, and `--auth key` or `--auth session` to override `ONSHAPE_AUTH` (see [API usage](#api-usage)). Each person's name comes from their folder name with any "'s folder" suffix removed, so rename a folder to change how someone appears.

## Running on a server with cron

1. Copy the project, including `.env`, which holds the API key and webhook:
   `rsync -av --exclude __pycache__ --exclude .pytest_cache --exclude history-cache.json ./ server:eds_onshape_tracker/`
   (this includes `onshape-session.json` if you've run `--login` locally)
   then `chmod 600 .env` on the server.
2. On the server: `conda env create -f environment.yml`. On a fresh Anaconda install this can fail with a
   Terms of Service error for Anaconda's default channels; the project only needs conda-forge, so create it with
   `conda create -n onshape-tracker --override-channels -c conda-forge python=3.12 requests python-dotenv pytest`.
3. Check it end to end without posting: `./run.sh --dry-run`, then read `tracker.log`.
4. Add a crontab entry (`crontab -e`). For example, every Sunday at 11:30 pm:

   ```
   30 23 * * 0 /home/you/eds_onshape_tracker/run.sh
   ```

`run.sh` finds conda in the usual install locations. If yours is elsewhere, add `CONDA=/path/to/bin/conda` as a line above the entry in the crontab. Every run appends to `tracker.log` next to the script, including errors, so check it if a report doesn't show up in Slack. Cron runs in the server's time zone, and the report uses `TZ` from `.env` for its dates.

### Or with a systemd user timer

If cron isn't installed, a systemd user timer does the same job. Run `sudo loginctl enable-linger $USER` once so it fires while you're logged out, then create:

`~/.config/systemd/user/onshape-tracker.service`
```ini
[Unit]
Description=Post weekly Onshape training hours to Slack
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
ExecStart=%h/projects/eds_onshape_tracker/run.sh
```

`~/.config/systemd/user/onshape-tracker.timer`
```ini
[Unit]
Description=Weekly Onshape training report, Sundays at 11:30 pm

[Timer]
OnCalendar=Sun *-*-* 23:30:00
# If the machine was off at 11:30 pm, run once at the next boot instead of skipping the week.
Persistent=true

[Install]
WantedBy=timers.target
```

Then `systemctl --user daemon-reload && systemctl --user enable --now onshape-tracker.timer`. Check it with `systemctl --user list-timers`.

## API usage

Onshape plans have an [annual API call allowance](https://onshape-public.github.io/docs/auth/limits/) (2,500 to 10,000 calls a year depending on the plan). API keys and private OAuth apps both count against it. Each run prints its request count to stderr and says whether it went through the web session or the API key.

With `ONSHAPE_AUTH=session` the tracker sends its requests from a headless Chrome signed in as you, the same way the Onshape web app does, so they don't use the allowance. This isn't one of Onshape's supported ways to script access (API keys and OAuth apps are), so it could stop working or conflict with Onshape's terms. If the session has expired, the run signs in again with `ONSHAPE_EMAIL` and `ONSHAPE_PASSWORD`. If that's not possible (no credentials, a wrong password, or Onshape asks for a verification code or captcha), it saves a screenshot to `sign-in-failure.png`, posts a short notice to the Slack channel in place of the report (saying how to sign in again) and stops; it never falls back to the API key, so an expired session can't quietly spend the allowance. To get that week's report anyway, run it once with `--auth key`. Each run saves any cookies Onshape refreshed.

A run makes these requests:

- 1 lists the person folders (`/api/globaltreenodes/folder/{id}`, 100 per page). This is the endpoint the Onshape web UI uses; it isn't in the public API docs, so it could change. The client falls back to the documented `/documents?parentId=` search, and `--list-tree` shows which one was used.
- 1 per person folder and subfolder lists its documents (about 60).
- 1 per 50 edits reads history for each document changed in the window.

A busy week is around 130 requests. That's free through the session. With `--auth key` it costs that many calls, so weekly key runs alone would use about 7,000 calls a year.

Listing every folder replaced an earlier shortcut that searched the company's documents by modification date. That search (`filter=7`) turned out to return only documents the signed-in user had created or opened, so it missed most trainees' work. Without a filter the search returns every document you can see, other teams' included, which is why the company history works from folders too.

Edit history never changes once written, so each run saves what it read to `history-cache.json` (git-ignored). Nothing is ever removed from it, so it becomes an archive of every edit the tracker has seen, roughly 200 bytes per edit. A rerun reads only the edits made since the previous run: a document nobody touched costs nothing, and one with fewer than 50 new edits costs 1 call. The folder listings still run every time, because they're how the tracker finds new folders and changed documents. Each machine keeps its own cache, so a run on your laptop doesn't save calls for the server. `--refresh` reads the window's history from Onshape again but keeps older saved history. If the file ever can't be read, it is renamed to `history-cache.json.unreadable-<time>` rather than overwritten. Back the file up if the archive matters to you.

What the tracker misses:

- Edits on branches. Only each document's main (default) workspace is read.
- Documents a trainee keeps outside their folder.

## One student's time across every company document

The weekly report only looks at the training folders. To estimate one person's time across every Highlander document, all time, branches included. That means Highlander Robotics' *8033* folder (its *'26 Summer Camp Student Work* folder is left out on purpose, see `SKIPPED_FOLDERS`), the folders owned by John Dumper Inc (*Alex Pivotavator*, *testing*), the extra folders listed in `EXTRA_FOLDERS` in `onshape_tracker/company.py` (*2023 Pivotavator Bot*, *WCP Cadathon Hero Heist*, *Highlander Robotics WCP CADathon: Whirlpool*), and both companies' documents in no folder:

```sh
python -m onshape_tracker.company fetch            # save new and changed history to company-history/
python -m onshape_tracker.company users            # everyone who has edited, with edit counts
python -m onshape_tracker.company hours "Jones"    # time by month and by document
python -m onshape_tracker.company hours "Jones" --since 2026-09-01
python -m onshape_tracker.company hours "Ben" --exact  # only the account named exactly "Ben"
python -m onshape_tracker.company leaderboard        # everyone ranked by time (--since, --min-hours)
python -m onshape_tracker.company --all leaderboard  # also count other teams' documents saved earlier
```

`fetch` always uses the web session, never the API key. Each fetch lists the included folders and all their subfolders (about 250 requests) and checks the few company documents that are in no folder. Then it reads history only for new and changed documents: a document whose last-modified time hasn't changed is skipped, and a changed one is read back only to the edits already saved. Which top-level folders exist is worked out once and saved in `company-history/discovered.json`; run `fetch --discover` when a new top-level folder or a document outside any folder should be picked up. It prints every top-level folder with its owner, so you can see what was left out. Requests are spaced 0.3 seconds apart on purpose: a burst of thousands makes Onshape rate-limit your whole account, including opening folders in the browser, for 10 minutes or more. The history is saved as one file per document in `company-history/docs/` (git-ignored), so `users` and `hours` work offline for any student.

`hours` matches part of the Onshape name, case ignored, and uses the same session rules as the weekly report (15-minute gap, 5 minutes added per session). The leaderboard counts accounts with the same name as one person and leaves out Onshape's automatic "System" edits; differently named accounts of the same person (say "Kanoa Glass" and "Kanoa G") stay separate. `hours` gives two totals: one with time across documents open side by side counted once, and one summed per document, which is how the weekly report counts.

## Tests

```sh
pytest
```
