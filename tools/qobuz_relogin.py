#!/usr/bin/env python3
"""Sign in to Qobuz in a real Chrome and print the session as a Cookie header.

For LW_STORE_QOBUZ_RELOGIN_CMD: the session keeper runs this when a probe finds
the session dead, and takes what it prints as a fresh jar.

    qobuz_relogin.py /path/to/qobuz.login

The login file is two lines, email then password, readable by its owner only.
Stdout carries the Cookie header and nothing else; everything said about how the
sign-in went goes to stderr. A non-zero exit means stdout is not a session.

It needs Playwright and an installed Google Chrome, neither of which the app
itself depends on, so it lives in its own environment:

    python3 -m venv relogin-venv && relogin-venv/bin/pip install playwright

The window is real, not headless, because the form sits behind an invisible
reCAPTCHA that scores the browser. A challenge it cannot answer ends the run
with exit 2 rather than being worked around.
"""
from __future__ import annotations

import sys
from pathlib import Path

SIGNIN = "https://www.qobuz.com/signin"
PROBE = "https://www.qobuz.com/profile/downloads/track"
CONSENT = ("#didomi-notice-agree-button", "button:has-text('Agree')")


def say(*parts: object) -> None:
    print(*parts, file=sys.stderr)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        say("usage: qobuz_relogin.py LOGIN_FILE")
        return 64
    lines = Path(argv[1]).read_text().splitlines()
    if len(lines) < 2 or not lines[0].strip() or not lines[1]:
        say("login file must hold an email line and a password line")
        return 65
    email, password = lines[0].strip(), lines[1]

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome", headless=False,
            args=["--disable-blink-features=AutomationControlled"])
        try:
            ctx = browser.new_context(locale="en-US",
                                      viewport={"width": 1366, "height": 850})
            page = ctx.new_page()
            page.goto(SIGNIN, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            for selector in CONSENT:
                try:
                    page.click(selector, timeout=1500)
                    break
                except Exception:  # noqa: BLE001 - no banner is the usual case
                    pass
            page.fill("input[name=_username]", email)
            page.fill("input[name=_password]", password)
            # Without this Qobuz issues a session with nothing to renew it from.
            page.check("input[name=_remember_me]", timeout=3000, force=True)
            page.wait_for_timeout(800)
            page.press("input[name=_password]", "Enter")
            try:
                page.wait_for_url(lambda url: "/signin" not in url, timeout=30000)
            except Exception:  # noqa: BLE001 - judged by where it ended up, below
                pass
            if "/signin" in page.url:
                say("still on the sign-in page: refused, or challenged")
                return 2
            page.goto(PROBE, wait_until="domcontentloaded", timeout=45000)
            if "/signin" in page.url:
                say("signed in, but the purchases page still asks for a sign-in")
                return 3
            cookies = ctx.cookies("https://www.qobuz.com/")
        finally:
            browser.close()

    say("signed in;", len(cookies), "cookies")
    print("; ".join(f"{c['name']}={c['value']}" for c in cookies))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
