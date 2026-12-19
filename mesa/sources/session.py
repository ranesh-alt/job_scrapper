"""Browser sessions for the boards that need a real browser (LinkedIn, Naukri, IIMJobs).

- Microsoft Edge through Playwright (channel "msedge"), nothing added: no stealth plugin, no user-agent override, no fingerprint changes.
- A signed-in session exists only as the Edge profile folder profiles/<site>/ that the owner creates with `python -m mesa.login <site>`.
  This module never types, reads, prints or stores a password, cookie or code. It only points Edge at that folder.
- is_blocked() recognises login walls, captchas, checkpoints and rate-limit pages; adapters stop the board when it returns a reason.
"""
import contextlib, os, re
from pathlib import Path

from .. import schema
from .common import Blocked, Offline, BLOCK_TEXT

MARKER = "mesa_signed_in.json"      # written by mesa.login inside the profile folder: {"signed_in": true|false, "at": iso}

SITES = {   # sign-in page per site, and how a signed-in address looks (addresses only; nothing private is inspected)
    "linkedin":  {"signin": "https://www.linkedin.com/login", "signed_in_url": r"linkedin\.com/(feed|mynetwork|messaging|notifications)"},
    "naukri":    {"signin": "https://www.naukri.com/nlogin/login", "signed_in_url": r"naukri\.com/mnjuser/"},
    "iimjobs":   {"signin": "https://www.iimjobs.com/login", "signed_in_url": r"iimjobs\.com/(jobfeed|myjobs|profile|applied|saved)"},
    "instahyre": {"signin": "https://www.instahyre.com/login/", "signed_in_url": r"instahyre\.com/candidate/"},
    "wellfound": {"signin": "https://wellfound.com/login", "signed_in_url": r"wellfound\.com/(jobs(\?|$|/home)|applications|messages|profile)"},
    "cutshort":  {"signin": "https://cutshort.io/login", "signed_in_url": r"cutshort\.io/(profile|jobs/recommended|dashboard|applications)"},
}
SIGNED_OUT_URL = re.compile(r"/(login|nlogin|signin|sign-in|signup|sign-up|register|authwall|checkpoint|uas/)", re.I)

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
    """What mesa.login recorded when the owner closed the sign-in window. No profile -> False."""
    m = schema.read_json(profile_dir(site) / MARKER, None) if has_profile(site) else None
    return bool(m and m.get("signed_in"))


@contextlib.contextmanager
def open(site, ctx, headless=True):                      # noqa: A001  (the name is fixed by docs/CONTRACT.md)
    """Context manager -> (page, logged_in). Uses the owner's profile folder when it exists, else a fresh logged-out context."""
    if not getattr(ctx, "live", True):
        raise Offline("ctx.live is False: no browser in offline mode")
    from playwright.sync_api import sync_playwright
    opts = {"locale": "en-US", "viewport": {"width": 1366, "height": 900}}
    with sync_playwright() as p:
        browser = None
        if has_profile(site):
            context = p.chromium.launch_persistent_context(str(profile_dir(site)), channel="msedge", headless=headless, **opts)
            logged_in = marked_signed_in(site)
        else:
            browser = p.chromium.launch(channel="msedge", headless=headless)
            context = browser.new_context(**opts)
            logged_in = False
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
        raise Blocked(f"HTTP {status} (rate limit)")
    page.wait_for_timeout(int(settle * 1000))
    why = is_blocked(page)
    if why:
        raise Blocked(why)
    if status in (401, 403):
        raise Blocked(f"HTTP {status}")
    return resp
