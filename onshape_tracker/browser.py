"""Sends Onshape requests from inside a logged-in browser page, the way the Onshape web app does.

Requests made with the web session aren't API-key calls, so they don't count against the annual
API allowance. This isn't one of Onshape's supported ways to script access (API keys and OAuth
apps are); the owner chose it knowingly. It never falls back to the key.

The session (cookies) is saved in onshape-session.json, which signs in as the owner: treat it like
a password. When it's missing or expired, the transport signs in with ONSHAPE_EMAIL and
ONSHAPE_PASSWORD from .env, filling in Onshape's sign-in page as a person would. Without them, or
if Onshape asks for more (a verification code, a captcha), the run stops instead; then
`python -m onshape_tracker --login` signs in by hand. Chrome is driven through Playwright.
"""

import json
import os
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from .config import PROJECT_ROOT
from .onshape import Reply, SessionUnavailable

SESSION_PATH = PROJECT_ROOT / "onshape-session.json"
# 200 with JSON only when signed in. Requests are sent from this page: it's on the Onshape origin, so
# fetch() is same-origin, and as plain JSON it has no scripts that could navigate away mid-run.
SESSION_INFO = "/api/users/sessioninfo"
LOGIN_TIMEOUT_MINUTES = 10
SIGN_IN_SECONDS = 45  # to finish signing in after the password is submitted
SIGN_IN_FAILURE_SCREENSHOT = PROJECT_ROOT / "sign-in-failure.png"
FETCH = """async (url) => {
    const r = await fetch(url, {credentials: "include", headers: {Accept: "application/json"}});
    return {status: r.status, text: await r.text(), retryAfter: r.headers.get("Retry-After")};
}"""


def save_session(context, path: Path) -> None:
    """Write the context's cookies, readable only by the owner from the moment the file exists."""
    temp = path.with_name(path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(context.storage_state(), f)
    os.replace(temp, path)


def signed_in(context, base_url: str) -> bool:
    # The context's request API shares its cookies, whatever page (if any) is open.
    return context.request.get(base_url + SESSION_INFO).status == 200


def sign_in(context, base_url: str, email: str, password: str) -> None:
    """Sign in on Onshape's sign-in page: email, Continue, then password. Raises SessionUnavailable."""
    page = context.new_page()
    try:
        page.goto(base_url + "/signin", wait_until="domcontentloaded")
        page.locator("input[name=username]").fill(email, timeout=30000)
        page.get_by_role("button", name="Continue").click()
        page.locator("input[type=password]").fill(password, timeout=30000)
        page.keyboard.press("Enter")
        deadline = time.monotonic() + SIGN_IN_SECONDS
        while time.monotonic() < deadline:
            if signed_in(context, base_url):
                return
            page.wait_for_timeout(1000)
        reason = "signing in didn't finish: wrong password, or Onshape asked for a verification code or captcha"
    except PlaywrightTimeout:
        reason = "the Onshape sign-in page didn't show the expected email and password fields"
    try:
        page.screenshot(path=SIGN_IN_FAILURE_SCREENSHOT)  # the password field is masked
        reason += f" (see {SIGN_IN_FAILURE_SCREENSHOT.name})"
    except PlaywrightError:
        pass
    finally:
        page.close()
    raise SessionUnavailable(reason)


class BrowserTransport:
    """A headless Chrome holding the saved session. Use it as a context manager."""

    label = "web session, not counted against the API allowance"

    def __init__(self, base_url: str, credentials: tuple[str, str] | None = None, session_path: Path = SESSION_PATH):
        self.base_url = base_url.rstrip("/")
        self.credentials = credentials  # (email, password) to sign in again with, if the session has lapsed
        self.session_path = session_path

    def __enter__(self) -> "BrowserTransport":
        saved = self.session_path.exists()
        if not saved and not self.credentials:
            raise SessionUnavailable(f"no saved session ({self.session_path.name}) and no ONSHAPE_EMAIL/ONSHAPE_PASSWORD")
        self.playwright = sync_playwright().start()
        try:
            self.browser = self.playwright.chromium.launch(channel="chrome", headless=True)
            self.context = self.browser.new_context(storage_state=str(self.session_path) if saved else None)
            if not (saved and signed_in(self.context, self.base_url)):
                if not self.credentials:
                    raise SessionUnavailable("the saved Onshape session has expired and no ONSHAPE_EMAIL/ONSHAPE_PASSWORD is set")
                sign_in(self.context, self.base_url, *self.credentials)
                save_session(self.context, self.session_path)
            self.page = self.context.new_page()
            if self.page.goto(self.base_url + SESSION_INFO).status != 200:
                raise SessionUnavailable("Onshape signed the session out")
        except BaseException:
            self.playwright.stop()
            raise
        return self

    def get(self, url: str) -> Reply:
        result = self.page.evaluate(FETCH, url)
        return Reply(result["status"], result["text"], result["retryAfter"])

    def __exit__(self, *exc) -> None:
        try:
            save_session(self.context, self.session_path)  # keep any cookies Onshape refreshed
        finally:
            self.browser.close()
            self.playwright.stop()


def login(base_url: str, session_path: Path = SESSION_PATH) -> None:
    """Open a Chrome window, wait for the owner to sign in to Onshape, then save the session."""
    base_url = base_url.rstrip("/")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(base_url + "/signin")
        print("Sign in to Onshape in the Chrome window that just opened. It closes by itself once you're in.")
        deadline = time.monotonic() + LOGIN_TIMEOUT_MINUTES * 60
        while time.monotonic() < deadline:
            try:
                if signed_in(context, base_url):
                    save_session(context, session_path)
                    browser.close()
                    print(f"Signed in. Session saved to {session_path}")
                    return
                page.wait_for_timeout(2000)
            except PlaywrightError:
                raise SystemExit("The browser window was closed before signing in.")
        browser.close()
    raise SystemExit(f"Not signed in after {LOGIN_TIMEOUT_MINUTES} minutes; run --login again.")
