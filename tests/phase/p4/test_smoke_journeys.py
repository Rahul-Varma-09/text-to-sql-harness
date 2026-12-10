"""P4.7 Phase 4 exit gate: browser smoke journeys in replay mode (ask, stream, follow-up,
show query, give feedback), plus abstaining, the narrow-screen menu and signing out. Needs
the test stack (``make infra-up``).

Real browser, real built web app, real API on the test stack's Cube and ClickHouse; the
model replays recordings (``make record`` refreshes them). Questions come from the golden
set, so their answers are known to be right.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from testkit.e2e import VIEWER, build_web, e2e_settings, serve

QUESTION = "Revenue by customer city"
FOLLOW_UP = ("vehicles by type", "what about Jaipur only?")
OUT_OF_SCOPE = "What is the capital of France?"
TIMEOUT_MS = 30_000
"""Longest wait for an answer: recordings are instant, the stack's queries are not."""


def _bundled_chromium() -> bool:
    """Whether Playwright's own Chromium is installed (``playwright install chromium``)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        return Path(p.chromium.executable_path).exists()


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args: dict[str, Any]) -> dict[str, Any]:
    # without Playwright's own Chromium (a fresh checkout), drive the installed Chrome
    if "channel" in browser_type_launch_args or _bundled_chromium():
        return browser_type_launch_args
    return {**browser_type_launch_args, "channel": "chrome"}


@pytest.fixture(scope="session")
def base_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    settings = e2e_settings()
    web = build_web(settings, tmp_path_factory.mktemp("web"))
    with serve(settings, web) as url:
        yield url


def sign_in(page: Page) -> None:
    page.goto("/")
    page.get_by_label("User ID").fill(VIEWER.user_id)
    page.get_by_label("Password").fill(VIEWER.password)
    page.get_by_role("button", name=re.compile("sign in", re.I)).click()
    expect(page.get_by_role("heading", name="Chat", level=1)).to_be_visible()


def ask(page: Page, question: str) -> None:
    page.get_by_role("textbox", name="Ask a question").fill(question)
    page.get_by_role("button", name="Send").click()


def latest_answer(page: Page, timeout: int = TIMEOUT_MS) -> None:
    """Wait until the newest turn has finished streaming (its steps collapse to a summary)."""
    expect(page.get_by_role("button", name="Send")).to_be_visible(timeout=timeout)
    expect(page.get_by_text(re.compile(r"^(Answered|Finished) in")).last).to_be_visible(
        timeout=timeout
    )


def test_ask_stream_show_query_and_the_rows(page: Page) -> None:
    sign_in(page)
    ask(page, QUESTION)
    # the answer streams in: Stop replaces Send while it runs, then the steps sum up
    latest_answer(page)
    log = page.get_by_role("log", name="Conversation")
    expect(log.get_by_role("article", name="Answer")).to_be_visible()
    expect(
        log.get_by_role("img", name=re.compile("Bar chart of Revenue by Customer city"))
    ).to_be_visible()
    log.get_by_text("Data", exact=True).click()
    expect(log.get_by_role("table", name=re.compile(r"^Result, \d+ rows"))).to_be_visible()
    log.get_by_text("Show query").click()
    sql = log.get_by_role("tabpanel", name="SQL")
    expect(sql).to_contain_text("SELECT")
    expect(sql).to_contain_text("clickhouse")
    expect(page).to_have_url(re.compile(r"[?&]session="))


def test_a_follow_up_builds_on_the_previous_answer(page: Page) -> None:
    sign_in(page)
    first, then = FOLLOW_UP
    ask(page, first)
    latest_answer(page)
    ask(page, then)
    latest_answer(page)
    log = page.get_by_role("log", name="Conversation")
    expect(log.get_by_text(re.compile("^Building on your previous question"))).to_be_visible()
    log.get_by_text("Show query").last.click()
    log.get_by_role("tab", name="Semantic query").last.click()
    expect(log.get_by_role("tabpanel", name="Semantic query").last).to_contain_text("vehicles.city")


def test_feedback_is_given_and_kept(page: Page) -> None:
    sign_in(page)
    ask(page, QUESTION)
    latest_answer(page)
    feedback = page.get_by_role("group", name="Feedback on this answer")
    feedback.get_by_role("button", name="Bad answer").click()
    feedback.get_by_label(re.compile("What should the answer have been")).fill(
        "Show only active customers"
    )
    feedback.get_by_role("button", name="Send feedback").click()
    expect(feedback.get_by_role("status")).to_have_text(re.compile("Thanks for the feedback"))
    # the conversation reopens from its URL with the rating kept
    page.reload()
    restored = page.get_by_role("group", name="Feedback on this answer")
    expect(restored.get_by_role("button", name="Bad answer")).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(page.get_by_text(re.compile(r"^Earlier ·"))).to_be_visible()
    # the open conversation is the current one in the history (other journeys share the user)
    history = page.get_by_role("navigation", name="Conversation history")
    expect(history.locator('a[aria-current="page"]')).to_contain_text(QUESTION)


def test_a_question_outside_the_data_is_declined(page: Page) -> None:
    sign_in(page)
    ask(page, OUT_OF_SCOPE)
    latest_answer(page)
    expect(page.get_by_role("status", name="That's outside what I can answer")).to_be_visible()


def test_the_menu_on_a_narrow_screen(page: Page) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    sign_in(page)
    expect(page.get_by_role("navigation", name="Main")).to_have_count(0)
    page.get_by_role("button", name="Menu").click()
    menu = page.get_by_role("dialog", name="Menu")
    expect(menu).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(page.get_by_role("button", name="Menu")).to_be_focused()
    page.get_by_role("button", name="Menu").click()
    page.get_by_role("dialog", name="Menu").get_by_role("link", name="Status").click()
    expect(page.get_by_role("heading", name="Status", level=1)).to_be_visible()
    expect(page.get_by_role("dialog", name="Menu")).to_have_count(0)


def test_signing_out(page: Page) -> None:
    sign_in(page)
    page.get_by_role("button", name="Sign out").click()
    expect(page.get_by_role("button", name=re.compile("sign in", re.I))).to_be_visible()
