"""One web-search call for the tool, whichever provider the owner has set up (keys in .env, never logged):

  SERPER_API_KEY                      Serper.dev: Google results incl. the knowledge panel. Free 2,500 searches to start.
  GOOGLE_CSE_KEY + GOOGLE_CSE_CX      Google Programmable Search (Custom Search JSON API). Google closed it to new projects
                                      in 2025, so a new key usually answers 'Permission denied on the service'.

search(query, ctx, recent_days=None) -> {"provider", "organic": [{"title", "link", "snippet", "date"}], "knowledge": {...} | None}
Budget: rules.pacing.google_search (searches per run and per day), shared by every caller. Raises common.BudgetStop when the
allowance is used up, NotSetUp when no provider works, common.Blocked when the provider refuses.
"""
import json, os, urllib.error, urllib.parse, urllib.request
from pathlib import Path

from .. import schema
from . import common

SITE = "google_search"


class NotSetUp(common.NeedsLogin):
    pass


def _env(name):
    v = os.environ.get(name)
    if v:
        return v
    try:
        for line in (Path(schema.ROOT) / ".env").read_text(encoding="utf-8").splitlines():
            k, _, val = line.partition("=")
            if k.strip() == name:
                return val.strip().strip('"').strip("'") or None
    except OSError:
        pass
    return None


def provider():
    """'serper' | 'google' | None (and why)."""
    if _env("SERPER_API_KEY"):
        return "serper", ""
    if _env("GOOGLE_CSE_KEY") and _env("GOOGLE_CSE_CX"):
        return "google", ""
    if _env("GOOGLE_CSE_KEY"):
        return None, "Google search has an API key but no search engine ID (GOOGLE_CSE_CX)"
    return None, "web search is not set up yet (no SERPER_API_KEY or GOOGLE_CSE_KEY in the .env file)"


def _post_json(url, body, headers):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _refusal(e, name):
    try:
        err = json.loads(e.read().decode("utf-8", "replace"))
    except Exception:
        err = {}
    err = err.get("error", err) if isinstance(err, dict) else {}
    reason = ",".join(x.get("reason", "") for x in err.get("errors", []) if isinstance(x, dict)) if isinstance(err, dict) else ""
    msg = (err.get("message") if isinstance(err, dict) else "") or ""
    if e.code == 429 or "Exceeded" in reason or "quota" in (reason + msg).lower() or "credits" in msg.lower():
        return common.BudgetStop(f"{name}: the search allowance is used up ({reason or e.code})")
    if e.code in (400, 401, 403):
        return NotSetUp(f"{name} refused the key ({e.code}{': ' + (reason or msg[:80]) if (reason or msg) else ''})")
    return common.Blocked(f"HTTP {e.code} from {name}", status=e.code)


def search(query, ctx, recent_days=None, num=10, count=True):
    """One search. count=False: the caller already spent the budget unit."""
    if not getattr(ctx, "live", True):
        raise common.Offline("ctx.live is False: no network in offline mode")
    prov, why = provider()
    if not prov:
        raise NotSetUp(why)
    why = common.block_reason(SITE, ctx)
    if why:
        raise common.Cooldown(why)
    if count:
        if not ctx.spend(SITE, "searches"):
            raise common.BudgetStop("the web-search allowance for today is used up (rules.json > pacing.google_search)")
        common.pace(ctx, SITE)
    try:
        if prov == "serper":
            body = {"q": query, "num": num, "gl": "in"}
            if recent_days:
                body["tbs"] = "qdr:w" if recent_days <= 7 else "qdr:m"
            d = _post_json("https://google.serper.dev/search", body, {"X-API-KEY": _env("SERPER_API_KEY")})
            org = [{"title": o.get("title") or "", "link": o.get("link") or "", "snippet": o.get("snippet") or "", "date": o.get("date")} for o in d.get("organic") or []]
            kg = d.get("knowledgeGraph") or None
            return {"provider": "serper", "organic": org, "knowledge": kg}
        params = {"q": query, "num": min(num, 10), "key": _env("GOOGLE_CSE_KEY"), "cx": _env("GOOGLE_CSE_CX")}
        if recent_days:
            params["dateRestrict"] = f"d{int(recent_days)}"
        d = _get_json("https://www.googleapis.com/customsearch/v1?" + urllib.parse.urlencode(params))
        org = [{"title": o.get("title") or "", "link": o.get("link") or "", "snippet": o.get("snippet") or "", "date": None,
                "pagemap": o.get("pagemap")} for o in d.get("items") or []]
        return {"provider": "google", "organic": org, "knowledge": None}
    except urllib.error.HTTPError as e:
        raise _refusal(e, "Serper" if prov == "serper" else "Google search")
