# Onshape training tracker

Estimates how long each trainee worked on each of their Onshape documents over the past week and posts a summary to Slack.

It reads a parent folder (currently Highlander Robotics' *8033 / Individual Training Work*) where every subfolder belongs to one person. It then searches for documents modified during the window, keeps the ones sitting directly in a person's folder, and pulls their edit history.

Everyone with edits in the window is reported. The "No activity" list only names current trainees: people whose folder was created or changed (e.g. a document added) within `--roster-days` (default 60). Folders from past seasons are counted in the footer but not named.

## How time is estimated

Onshape doesn't record time spent, only a timestamp per edit. For each document and user:

- Edits are grouped into sessions; a pause longer than `--gap-minutes` (default 15) starts a new session.
- Each session counts as its first-to-last-edit span plus `--pad-minutes` (default 5), which covers work around the edits and gives a single-edit session some time.
- A person's total is the sum over the documents in their folder. Edits by someone else in a trainee's document (e.g. a mentor) count toward that trainee's total, and the report names the other editors.

Time spent only viewing a document is invisible. Treat the numbers as a consistent estimate, not a timesheet.

## Setup

1. `conda env create -f environment.yml && conda activate onshape-tracker`
2. Create an API key at [dev-portal.onshape.com](https://dev-portal.onshape.com) with read scope. The account that creates it must be able to see the training folders.
3. Create a Slack app with an [incoming webhook](https://api.slack.com/messaging/webhooks) for the channel to post to.
4. `cp .env.example .env` and fill in the keys, the root folder ID (the hex string in the folder's Onshape URL), any non-person subfolders to skip (`EXCLUDE_FOLDERS`), and the webhook URL.

After changes to `environment.yml`: `conda env update -f environment.yml`.

## Usage

```sh
python -m onshape_tracker --list-tree   # show the person folders and which documents changed this week
python -m onshape_tracker --dry-run     # print the table and Slack payload without posting
python -m onshape_tracker               # print the table and post to Slack
```

Other options: `--days 14`, `--gap-minutes 20`, `--pad-minutes 0`, `--roster-days 90`, `--folder-id <id>`, and `--refresh` to re-read the week's history instead of using the cache (see [API usage](#api-usage)). Each person's name comes from their folder name with any "'s folder" suffix removed, so rename a folder to change how someone appears.

## Running on a server with cron

1. Copy the project, including `.env`, which holds the API key and webhook:
   `rsync -av --exclude __pycache__ --exclude .pytest_cache --exclude history-cache.json ./ server:eds_onshape_tracker/`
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

Onshape plans have an [annual API call allowance](https://onshape-public.github.io/docs/auth/limits/) (2,500 to 10,000 calls a year depending on the plan). API keys and private OAuth apps both count against it, so the tracker keeps calls down. Each run prints its call count to stderr.

- 1 call lists the person folders (`/api/globaltreenodes/folder/{id}`, 100 per page). This is the endpoint the Onshape web UI uses; it isn't in the public API docs, so it could change. The client falls back to the documented `/documents?parentId=` search, and `--list-tree` shows which one was used.
- 1 or 2 calls search the folder owner's documents, newest first, stopping at the start of the window.
- 1 call per 50 edits reads history for each changed document in a person folder.

A typical week costs about 10 calls, so weekly runs use roughly 500 to 1,500 calls a year.

Edit history never changes once written, so each run saves what it read to `history-cache.json` (git-ignored). Nothing is ever removed from it, so it becomes an archive of every edit the tracker has seen, roughly 200 bytes per edit. A rerun reads only the edits made since the previous run: a document nobody touched costs nothing, and one with fewer than 50 new edits costs 1 call. Running it midweek and again on Sunday therefore costs little more than the Sunday run alone. The folder listing and search still run every time, because they're how the tracker finds new folders and changed documents. Each machine keeps its own cache, so a run on your laptop doesn't save calls for the server. `--refresh` reads the window's history from Onshape again but keeps older saved history. If the file ever can't be read, it is renamed to `history-cache.json.unreadable-<time>` rather than overwritten. Back the file up if the archive matters to you.

What the search approach misses:

- Documents owned by someone other than the folder's owner (e.g. a student's personal account). Training documents in a company folder are normally company-owned.
- Documents in a subfolder inside a person's folder. Only documents directly in the person folder are counted.
- Edits on branches. Only each document's main (default) workspace is read.

## Tests

```sh
pytest
```
