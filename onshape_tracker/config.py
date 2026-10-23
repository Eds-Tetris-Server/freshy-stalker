"""Settings loaded from environment variables and the project's .env file."""

import os
import time
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Config:
    access_key: str
    secret_key: str
    base_url: str
    root_folder_id: str | None
    exclude_folders: frozenset[str]
    slack_webhook_url: str | None


def load_config() -> Config:
    load_dotenv(PROJECT_ROOT / ".env")
    if os.environ.get("TZ"):
        time.tzset()  # report dates in the team's timezone even when the server runs on UTC
    missing = [name for name in ("ONSHAPE_ACCESS_KEY", "ONSHAPE_SECRET_KEY") if not os.environ.get(name)]
    if missing:
        raise SystemExit(f"Missing required settings: {', '.join(missing)} (copy .env.example to .env)")
    exclude = os.environ.get("EXCLUDE_FOLDERS", "")
    return Config(
        access_key=os.environ["ONSHAPE_ACCESS_KEY"],
        secret_key=os.environ["ONSHAPE_SECRET_KEY"],
        base_url=os.environ.get("ONSHAPE_BASE_URL") or "https://cad.onshape.com",
        root_folder_id=os.environ.get("ONSHAPE_ROOT_FOLDER_ID") or None,
        exclude_folders=frozenset(name.strip().lower() for name in exclude.split(",") if name.strip()),
        slack_webhook_url=os.environ.get("SLACK_WEBHOOK_URL") or None,
    )
