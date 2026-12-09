"""Settings loaded from environment variables and the project's .env file."""

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Config:
    access_key: str | None
    secret_key: str | None = field(repr=False)
    auth: str  # "session": a logged-in browser (browser.py); "key": the API key
    base_url: str
    root_folder_id: str | None
    exclude_folders: frozenset[str]
    slack_webhook_url: str | None = field(repr=False)
    # Onshape sign-in for session mode, used to sign in again when the saved session has expired.
    email: str | None = None
    password: str | None = field(default=None, repr=False)


def load_config() -> Config:
    load_dotenv(PROJECT_ROOT / ".env")
    if os.environ.get("TZ"):
        time.tzset()  # report dates in the team's timezone even when the server runs on UTC
    auth = os.environ.get("ONSHAPE_AUTH") or "key"
    if auth not in ("key", "session"):
        raise SystemExit(f"ONSHAPE_AUTH must be key or session, not {auth!r}")
    missing = [name for name in ("ONSHAPE_ACCESS_KEY", "ONSHAPE_SECRET_KEY") if not os.environ.get(name)]
    if missing and auth == "key":
        raise SystemExit(f"Missing required settings: {', '.join(missing)} (copy .env.example to .env)")
    exclude = os.environ.get("EXCLUDE_FOLDERS", "")
    return Config(
        access_key=os.environ.get("ONSHAPE_ACCESS_KEY") or None,
        secret_key=os.environ.get("ONSHAPE_SECRET_KEY") or None,
        auth=auth,
        base_url=os.environ.get("ONSHAPE_BASE_URL") or "https://cad.onshape.com",
        root_folder_id=os.environ.get("ONSHAPE_ROOT_FOLDER_ID") or None,
        exclude_folders=frozenset(name.strip().lower() for name in exclude.split(",") if name.strip()),
        slack_webhook_url=os.environ.get("SLACK_WEBHOOK_URL") or None,
        email=os.environ.get("ONSHAPE_EMAIL") or None,
        password=os.environ.get("ONSHAPE_PASSWORD") or None,
    )
