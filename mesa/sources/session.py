"""Browser sessions for the boards that need a real browser (LinkedIn, Naukri, IIMJobs).

- Microsoft Edge through Playwright (channel "msedge"), nothing added: no stealth plugin, no user-agent override, no fingerprint changes.
- A signed-in session exists only as the Edge profile folder profiles/<site>/ that the owner creates with `python -m mesa.login <site>`.
  This module never types, reads, prints or stores a password, cookie or code. It only points Edge at that folder.
- A profile folder is opened ONLY when both hold:
    1. its marker (written by mesa.login) says the owner finished signed in, and
    2. the site is listed in SIGNED_IN_READY, i.e. the adapter's signed-in parsers exist and were tested on saved pages.
  SIGNED_IN_READY is empty today, so no profile folder is ever opened by an adapter: every board is read logged-out, and LinkedIn
  with a signed-in profile does nothing at all (see linkedin.py). A folder whose marker says "not signed in" (or has no readable
  marker) is treated exactly like no folder.
- When a profile is used, `logged_in` is True and the stricter logged-in limits of rules.json > pacing apply; there is no state in
  which a profile is driven with the logged-out limits.
- is_blocked() recognises login walls, captchas, checkpoints and rate-limit pages; adapters stop the board when it returns a reason.
"""
import contextlib, os, re
from pathlib import Path

from .. import schema
from .common import Blocked, Offline, BLOCK_TEXT, read_json_safe

MARKER = "mesa_signed_in.json"      # written by mesa.login inside the profile folder: {"signed_in": true|false, "at": iso}

SIGNED_IN_READY = frozenset()       # sites whose signed-in page parsers are implemented AND tested on saved pages. None yet.

SITES = {   # sites an adapter could use a sign-in for: sign-in page, and how a signed-in address looks (addresses only; nothing private is inspected)
    "linkedin":  {"signin": "https://www.linkedin.com/login", "signed_in_url": r"linkedin\.com/(feed|mynetwork|messaging|notifications)"},
    "naukri":    {"signin": "https://www.naukri.com/nlogin/login", "signed_in_url": r"naukri\.com/mnjuser/"},
    "iimjobs":   {"signin": "https://www.iimjobs.com/login", "signed_in_url": r"iimjobs\.com/(jobfeed|myjobs|profile|applied|saved)"},
}
SIGNED_OUT_URL = re.compile(r"/(login|nlogin|signin|sign-in|signup|sign-up|register|authwall|checkpoint|uas/|logout|m/logout|nlogout)", re.I)

WALL_URL = re.compile(r"authwall|/checkpoint|/uas/login|/login(/|$)|/nlogin|/signup(/|$)|/sign-?in(/|$)|captcha|/challenge(/|$)", re.I)
WALL_TITLE = re.compile(r"^(sign up|sign in|log in|login)\b|log in or sign up|^loading https|access denied|just a moment|attention required|"
                        r"security (check|verification)|captcha|unusual activity|too many requests|are you a (human|robot)|^403\b|^429\b", re.I)
ROOTS = ("https://www.linkedin.com", "http://www.linkedin.com", "https://in.linkedin.com")


def profiles_root():
    return Path(os.environ.get("MESA_PROFILES_DIR") or schema.ROOT / "profiles")


def profile_dir(site):
    return profiles_root() / site


def has_profile(site):
    return profile_dir(site).is_dir()


def marked_signed_in(site):
    """What mesa.login recorded when the owner closed the sign-in window. No folder, no marker or an unreadable marker -> False."""
    if not has_profile(site):
        return False
    m = read_json_safe(profile_dir(site) / MARKER, None)
    return isinstance(m, dict) and m.get("signed_in") is True


def profile_state(site):
    """'none' (no folder), 'not_signed_in' (folder whose marker does not say yes) or 'signed_in'."""
    if not has_profile(site):
        return "none"
    return "signed_in" if marked_signed_in(site) else "not_signed_in"


def uses_profile(site):
    """True only when the adapter may open the profile folder (see the module docstring)."""
    return site in SIGNED_IN_READY and profile_state(site) == "signed_in"


def profile_note(site):
    """One line for run health about a profile folder that exists but is not being used; None when there is nothing to say."""
    st = profile_state(site)
    if st == "not_signed_in":
        return f"profiles/{site} ignored: its marker does not say 'signed in' (read logged-out)"
    if st == "signed_in" and site not in SIGNED_IN_READY:
        return f"profiles/{site} not opened: signed-in reading is not supported yet"
    return None


@contextlib.contextmanager
def open(site, ctx, headless=True):                      # noqa: A001  (the name is fixed by docs/CONTRACT.md)
    """Context manager -> (page, logged_in). A fresh logged-out Edge context unless uses_profile(site)."""
    if not getattr(ctx, "live", True):
        raise Offline("ctx.live is False: no browser in offline mode")
    from playwright.sync_api import sync_playwright
    opts = {"locale": "en-US", "viewport": {"width": 1366, "height": 900}}
    with sync_playwright() as p:
        browser = None
        logged_in = uses_profile(site)
        if logged_in:
            context = p.chromium.launch_persistent_context(str(profile_dir(site)), channel="msedge", headless=headless, **opts)
        else:
            browser = p.chromium.launch(channel="msedge", headless=headless)
            context = browser.new_context(**opts)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            yield page, logged_in
        finally:
            with contextlib.suppress(Exception):
                context.close()
            if browser:
                with contextlib.suppress(Exception):
                    browser.close()


def is_blocked(page):
    """Reason (str) when the page is a login wall, captcha, checkpoint or rate-limit page; None when it looks like content."""
    try:
        url = page.url or ""
    except Exception:
        url = ""
    try:
        title = page.title() or ""
    except Exception:
        title = ""
    if WALL_URL.search(url.split("?")[0]):
        return f"login wall or checkpoint (redirected to {url.split('?')[0][:90]})"
    if url.rstrip("/") in ROOTS:
        return "redirected to the home page instead of the page asked for (rate-limit wall)"
    if WALL_TITLE.search(title.strip()):
        return f"wall page (title: '{title.strip()[:70]}')"
    try:
        body = page.evaluate("document.body ? document.body.innerText.slice(0, 5000) : ''") or ""
    except Exception:
        body = ""
    if len(body) < 4000:                                  # wall pages are short; a long page is real content
        m = BLOCK_TEXT.search(body)
        if m:
            return f"wall page ('{m.group(0)}')"
    return None


def visit(page, url, settle=2.5, timeout=45000):
    """Load a page and raise Blocked if the answer is a wall, HTTP 429 or 403. No retry."""
    resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout)
    status = resp.status if resp is not None else None
    if status in (429, 999):
        raise Blocked(f"HTTP {status} (rate limit)", status=status)
    page.wait_for_timeout(int(settle * 1000))
    why = is_blocked(page)
    if why:
        raise Blocked(why)
    if status in (401, 403):
        raise Blocked(f"HTTP {status}", status=status)
    return resp
