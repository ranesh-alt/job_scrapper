"""Sign in to a job board yourself, once, in a browser profile kept on this PC.

    python -m mesa.login <site>          site = linkedin | naukri | iimjobs

Opens a VISIBLE Microsoft Edge window on the site's sign-in page, using the profile folder profiles/<site>/.
You sign in by hand; close the window when you are done. The tool then prints only "signed in: yes" or "signed in: no".

What this script does NOT do: it never types, reads, prints or stores a password, a cookie or a verification code.
It only watches the address of the open tab (to tell a signed-in page from the sign-in page) and writes a yes/no marker
into the profile folder. Delete the folder to sign out for good.

NOTE (Dec 2026): no adapter opens a profile folder yet (mesa/sources/session.py > SIGNED_IN_READY is empty), because the
signed-in pages have no tested parsers. A signed-in profiles/linkedin makes the LinkedIn adapter do nothing at all, on purpose.
Every board is read logged-out today, so there is currently no reason to run this.
"""
import re, sys, time

from . import schema
from .sources import session


def watch(context, site, sleep=None):
    """Follow the window until the owner closes it. Returns True when the last recognisable address was a signed-in one
    (a sign-in, sign-up, checkpoint or sign-out address seen later turns it back to False)."""
    sleep = sleep or time.sleep
    signed = re.compile(session.SITES[site]["signed_in_url"], re.I)
    state = False
    while True:
        try:
            pages = [p for p in context.pages if not p.is_closed()]
            if not pages:
                break
            for p in pages:
                url = p.url or ""
                if session.SIGNED_OUT_URL.search(url.split("?")[0]):
                    state = False
                elif signed.search(url):
                    state = True
        except Exception:
            break                                   # the window (or Edge itself) was closed
        sleep(1.0)
    return state


def _launch(site):
    from playwright.sync_api import sync_playwright
    folder = session.profile_dir(site)
    folder.mkdir(parents=True, exist_ok=True)
    p = sync_playwright().start()
    context = None
    try:
        context = p.chromium.launch_persistent_context(str(folder), channel="msedge", headless=False, locale="en-US", viewport=None)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(session.SITES[site]["signin"], wait_until="domcontentloaded", timeout=60000)
    except Exception:                               # never leave Edge or Playwright running behind a failed start
        _close(context, p)
        raise
    return p, context


def _close(context, p):
    for closer in (getattr(context, "close", None), getattr(p, "stop", None)):
        try:
            closer and closer()
        except Exception:
            pass


def main(argv=None, launch=_launch, out=print):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in session.SITES:
        out("usage: python -m mesa.login <site>     site = " + " | ".join(session.SITES))
        return 2
    site = argv[0]
    try:
        p, context = launch(site)
    except Exception as e:
        out(f"could not open the sign-in window ({e.__class__.__name__})")
        out("signed in: no")
        return 1
    try:
        signed_in = watch(context, site)
    finally:
        _close(context, p)
    schema.write_json(session.profile_dir(site) / session.MARKER, {"signed_in": bool(signed_in), "at": schema.now_iso()})
    out("signed in: yes" if signed_in else "signed in: no")
    return 0


if __name__ == "__main__":
    sys.exit(main())
