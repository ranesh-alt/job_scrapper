"""Free funding signal: Inc42 startup-funding headlines (RSS) -> {normalised company name: {amount, date, link}}.
Used to tell funded startups (higher capacity to pay) from unverified ones. Coverage is partial by nature: only
companies that made the news. Cached for 12h."""
import json, re, time, urllib.request
from pathlib import Path
import xml.etree.ElementTree as ET

CACHE = Path(__file__).parent / "cache" / "funding.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
VERB = r"(Raises|Raised|Bags|Secures|Closes|Lands|Mops Up|Picks Up|Garners|Nets|Receives|Banks|Gets|Bags)"
AMOUNT = re.compile(r"((?:\$|INR|Rs\.?|₹)\s?[\d.,]+\s?(?:Mn|Million|Cr|Crore|Bn|Billion|K)?)", re.I)


def norm(name):
    n = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    n = re.sub(r"\b(pvt|private|ltd|limited|technologies|technology|labs|ai|india|inc|llp|solutions|co)\b", " ", n)
    return re.sub(r"\s+", "", n)


def load(log=print, pages=6):
    if CACHE.exists() and time.time() - CACHE.stat().st_mtime < 12 * 3600:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    out = {}
    for feed in ("https://inc42.com/feed/", "https://inc42.com/buzz/feed/"):
        for pg in range(1, pages + 1):
            try:
                req = urllib.request.Request(f"{feed}?paged={pg}", headers={"User-Agent": UA})
                root = ET.fromstring(urllib.request.urlopen(req, timeout=25).read())
            except Exception:
                break
            for it in root.iter("item"):
                title = (it.findtext("title") or "").strip()
                m = re.match(r"^(.+?)\s+" + VERB + r"\b", title)
                a = AMOUNT.search(title)
                if m and a:
                    out.setdefault(norm(m.group(1)), {"company": m.group(1).strip(), "amount": a.group(1).strip(), "date": (it.findtext("pubDate") or "")[:16], "link": it.findtext("link")})
            time.sleep(0.7)
    CACHE.parent.mkdir(exist_ok=True); CACHE.write_text(json.dumps(out), encoding="utf-8")
    log(f"funding feed: {len(out)} funded companies from Inc42 headlines")
    return out


def match(funded, org):
    n = norm(org)
    if len(n) < 3:
        return None
    if n in funded:
        return funded[n]
    for k, v in funded.items():  # 'zepto' vs 'zeptoindia' style
        if len(k) >= 5 and len(n) >= 5 and (k.startswith(n) or n.startswith(k) or k.endswith(n) or n in k):
            return v
    return None
