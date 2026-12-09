from contextlib import ExitStack

import pytest

from onshape_tracker import __main__ as cli
from onshape_tracker import browser, slack
from onshape_tracker.config import Config
from onshape_tracker.onshape import KeyTransport, SessionUnavailable

CONFIG = Config("key", "secret", "session", "https://cad.example", "root", frozenset(), "https://hooks.slack.example/T/B/x")


class ExpiredSession:
    def __init__(self, base_url, credentials=None):
        pass

    def __enter__(self):
        raise SessionUnavailable("the saved Onshape session has expired")

    def __exit__(self, *exc):
        pass


@pytest.fixture
def signed_out(monkeypatch):
    """An expired session; fails the test if anything falls back to the API key. Returns the Slack posts."""
    monkeypatch.setattr(browser, "BrowserTransport", ExpiredSession)
    monkeypatch.setattr(cli, "KeyTransport", lambda *a: pytest.fail("fell back to the API key"))
    monkeypatch.setattr(cli, "load_config", lambda: CONFIG)
    posts = []
    monkeypatch.setattr(slack, "post", lambda url, messages: posts.append((url, messages)))
    return posts


def test_signed_out_run_posts_a_notice_and_stops(signed_out):
    with pytest.raises(SystemExit, match="--login"):
        cli.main([])
    [(url, [message])] = signed_out
    assert url == CONFIG.slack_webhook_url
    assert "signed out of Onshape" in message["text"]
    assert "--login" in message["blocks"][0]["text"]["text"]


@pytest.mark.parametrize("flag", ["--dry-run", "--list-tree"])
def test_signed_out_dry_run_and_list_tree_post_nothing(signed_out, flag):
    with pytest.raises(SystemExit):
        cli.main([flag])
    assert signed_out == []


def test_failed_notice_still_stops_the_run(signed_out, monkeypatch, capsys):
    def broken(url, messages):
        raise RuntimeError("Slack webhook returned HTTP 404")

    monkeypatch.setattr(slack, "post", broken)
    with pytest.raises(SystemExit, match="--login"):
        cli.main([])
    assert "Couldn't post the signed-out notice" in capsys.readouterr().err


def test_key_is_used_only_when_asked_for():
    with ExitStack() as stack:
        assert isinstance(cli.open_transport(CONFIG, "key", stack), KeyTransport)
