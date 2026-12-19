"""Mesa target companies (Desktop/Company Names.xlsx): load, clean, map to everything we know, and search for their jobs.

  python targets.py load           -> cache/target_companies.json        (dedupe, aliases, drop non-companies)
  python targets.py discover       -> company job-board (Greenhouse/Lever/Ashby) discovery for every target
  python targets.py map            -> Desktop/Company Names - mapped.xlsx (what we know about each company + open jobs)
Used by the pipeline: `match(org)` flags jobs at these companies and `names()` feeds the LinkedIn company-by-company sweep.
"""
import json, re, sys
from pathlib import Path
import funding

ROOT = Path(__file__).parent
CACHE = ROOT / "cache"
SRC = Path(r"C:\Users\Admin\Desktop\Company Names.xlsx")
NOT_COMPANY = re.compile(r"^(self[- ]?employed|stealth|freelanc|confidential|independent|iim\b|iit\b|nit\b|bits\b|university\b|college\b|institute\b|school of)|\bmba\b|\bpgp", re.I)


def clean(raw):
    raw = re.sub(r"\s+", " ", str(raw)).strip().rstrip(".,")
    parts = [p.strip(" )") for p in re.split(r"[(/]", raw) if p.strip(" )")]
    return (parts[0] if parts else raw), parts[1:]


def load(path=SRC):
    import openpyxl
    ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    seen, out, dropped = {}, [], []
    for r in ws.iter_rows(min_row=2, max_col=1):
        v = r[0].value
        if not v or not str(v).strip():
            continue
        name, aliases = clean(v)
        if NOT_COMPANY.search(name) or NOT_COMPANY.search(str(v)):
            dropped.append(str(v).strip()); continue
        k = funding.norm(name)
        if len(k) < 2:
            continue
        if k in seen:
            seen[k]["rows"] += 1; continue
        seen[k] = {"name": name, "key": k, "aliases": aliases, "raw": str(v).strip(), "rows": 1}
        out.append(seen[k])
    CACHE.mkdir(exist_ok=True)
    (CACHE / "target_companies.json").write_text(json.dumps({"companies": out, "dropped": dropped}), encoding="utf-8")
    return out, dropped


def _db():
    f = CACHE / "target_companies.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"companies": [], "dropped": []}


_IDX = {}


def index():
    if not _IDX:
        for c in _db()["companies"]:
            _IDX[c["key"]] = c
            for a in c["aliases"]:
                _IDX.setdefault(funding.norm(a), c)
    return _IDX


def match(org):
    """Exact normalised-name match (or alias). Deliberately strict: 'Zepto' must not match 'Zeptonow Foods'."""
    k = funding.norm(org)
    return index().get(k) if k else None


def names():
    return [c["name"] for c in _db()["companies"]]


def _load(name, default):
    f = CACHE / name
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else default


def evidence(org):
    """Facts we resolved for a target company (Wellfound page -> funding/size; LinkedIn page -> headcount/type/founded/industry)."""
    t = match(org)
    if not t:
        return {}
    ev = {}
    w = _load("target_wf.json", {}).get(t["key"]) or {}
    l = _load("target_li.json", {}).get(t["key"]) or {}
    if w.get("raised"): ev["raised"] = w["raised"]
    if l.get("headcount"): ev["headcount"] = l["headcount"]
    for k in ("type", "founded", "industry"):
        if l.get(k): ev[k] = l[k]
    return ev


def _slugs(name):
    n = re.sub(r"[^a-z0-9 ]", " ", name.lower()).split()
    out = []
    for s in ("-".join(n), "".join(n)):
        if s and s not in out:
            out.append(s)
    return out


def resolve_wellfound(log=print, limit=2100):
    """Find each target's Wellfound page (slug guess, name-verified) -> total raised + size. Resumable."""
    import collector, time
    T, f = _db()["companies"], CACHE / "target_wf.json"
    out = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    uni = _load("universe.json", {}); wff = _load("wf_funding.json", {})
    todo = [c for c in T if c["key"] not in out][:limit]
    log(f"target -> Wellfound: {len(todo)} to resolve ({len(out)} cached)")
    for i, c in enumerate(todo):
        u = uni.get(c["key"]); w = wff.get(c["key"])
        if u and w:            # already crawled via the universe
            out[c["key"]] = {"slug": (u.get("wf_url") or "").rsplit("/", 1)[-1], "raised": w.get("raised"), "size": w.get("size"), "via": "universe"}; continue
        rec = {}
        for sl in _slugs(c["name"])[:2]:
            try:
                b = collector._get(f"https://wellfound.com/company/{sl}")
            except Exception:
                b = ""
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', b or "", re.S)
            if not m:
                time.sleep(1.2); continue
            try:
                st = json.loads(m.group(1))["props"]["pageProps"]["apolloState"]["data"]
                su = next((x for kk, x in st.items() if kk.startswith("Startup:") and isinstance(x, dict)), None)
                nm = (su or {}).get("name") or ""
                if su and funding.norm(nm) == c["key"]:
                    rec = {"slug": sl, "raised": int(float(su.get("totalRaisedAmount") or 0)), "size": su.get("companySize"), "name": nm}; break
            except Exception:
                pass
            time.sleep(1.2)
        out[c["key"]] = rec
        if i % 25 == 24:
            f.write_text(json.dumps(out), encoding="utf-8"); log(f"  {i + 1}/{len(todo)} resolved; found {sum(1 for v in out.values() if v)}")
        time.sleep(2.2)
    f.write_text(json.dumps(out), encoding="utf-8")
    log(f"target -> Wellfound done: {sum(1 for v in out.values() if v)} of {len(out)} found")


def resolve_linkedin(log=print, limit=2100):
    """Find each target's public LinkedIn company page (slug guess, name-verified) -> headcount, industry, type, founded. Resumable."""
    import random, time
    from playwright.sync_api import sync_playwright
    T, f = _db()["companies"], CACHE / "target_li.json"
    out = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    todo = [c for c in T if c["key"] not in out][:limit]
    log(f"target -> LinkedIn: {len(todo)} to resolve ({len(out)} cached)")
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True); pg = b.new_context(locale="en-US").new_page()
        try:
            for i, c in enumerate(todo):
                rec = {}
                for sl in _slugs(c["name"])[:2]:
                    try:
                        pg.goto(f"https://in.linkedin.com/company/{sl}", wait_until="domcontentloaded", timeout=40000); time.sleep(2.0)
                        import linkedin as _li
                        if _li._walled(pg):   # rate-limit wall: cool down once, then stop WITHOUT recording "not found"
                            time.sleep(120)
                            pg.goto(f"https://in.linkedin.com/company/{sl}", wait_until="domcontentloaded", timeout=40000); time.sleep(2.0)
                            if _li._walled(pg):
                                log("LinkedIn wall persists: stopping; will resume next time"); raise SystemExit
                        title = pg.title() or ""
                        nm = re.sub(r"\s*\|\s*LinkedIn.*$", "", title).strip()
                        if not nm or funding.norm(nm) != c["key"]:
                            continue
                        fl = pg.evaluate("() => { const o = {}; document.querySelectorAll('dt').forEach(e => { o[e.innerText.trim()] = e.nextElementSibling ? e.nextElementSibling.innerText.trim() : ''; }); return o; }")
                        t = pg.evaluate("document.body.innerText")
                        m = re.search(r"(\d[\d,]*)\+?(?:\s*[-–]\s*[\d,]+)?\s+employees", t); sz = re.search(r"(\d[\d,]*)", fl.get("Company size", ""))
                        n = int(m.group(1).replace(",", "")) if m else (int(sz.group(1).replace(",", "")) if sz else None)
                        fy = re.search(r"(19|20)\d\d", fl.get("Founded", ""))
                        rec = {"url": f"https://www.linkedin.com/company/{sl}", "name": nm, "headcount": n, "industry": fl.get("Industry", ""), "type": fl.get("Type", ""),
                               "founded": int(fy.group()) if fy else None, "size": fl.get("Company size", ""), "hq": fl.get("Headquarters", "")}
                        break
                    except SystemExit:
                        raise
                    except Exception:
                        continue
                out[c["key"]] = rec
                if i % 25 == 24:
                    f.write_text(json.dumps(out), encoding="utf-8"); log(f"  {i + 1}/{len(todo)} resolved; found {sum(1 for v in out.values() if v)}")
                time.sleep(random.uniform(2.0, 3.5))
        except SystemExit:
            pass
        finally:
            b.close()
    f.write_text(json.dumps(out), encoding="utf-8")
    log(f"target -> LinkedIn done: {sum(1 for v in out.values() if v)} of {len(out)} found")


def build_map():
    """One row per target company with everything we know + the relevant open jobs found so far."""
    import sector
    T = _db()["companies"]
    uni, wff, boards = _load("universe.json", {}), _load("wf_funding.json", {}), _load("ats_boards.json", {})
    yc = {funding.norm(c["name"]): c for c in _load("yc_oss.json", [])}
    li = {}
    for url, v in _load("li_company.json", {}).items():
        li[funding.norm(url.rstrip("/").split("/")[-1].replace("-", " "))] = (url, v)
    twf, tli = _load("target_wf.json", {}), _load("target_li.json", {})
    jobs = _load("jobs.json", {"jobs": []})["jobs"]
    by_org = {}
    for j in jobs:
        by_org.setdefault(funding.norm(j["organization"]), []).append(j)
    rows = []
    for c in T:
        keys = [c["key"]] + [funding.norm(a) for a in c["aliases"]]
        u = next((uni[k] for k in keys if k in uni), None)
        w = next((wff[k] for k in keys if k in wff), None)
        y = next((yc[k] for k in keys if k in yc), None)
        l = next((li[k] for k in keys if k in li), None)
        tl, tw = tli.get(c["key"]) or {}, twf.get(c["key"]) or {}
        if tl and not l: l = (tl["url"], tl)
        if tw and not w: w = {"raised": tw.get("raised"), "size": tw.get("size")}
        if tw and not u: u = {"sources": ["wellfound"], "wf_url": f"https://wellfound.com/company/{tw.get('slug')}"}
        b = next((boards[k] for k in keys if k in boards and boards[k]["boards"]), None)
        js = [j for k in keys for j in by_org.get(k, [])]
        text = " ".join(x for x in ((y or {}).get("one_liner"), (y or {}).get("industry"), (l[1].get("industry") if l else None), c["name"]) if x)
        found_on = [n for n, ok in (("Wellfound", u and "wellfound" in u["sources"]), ("Y Combinator", y), ("LinkedIn", l), ("Company job board", b), ("Inc42 funding news", u and "inc42" in u["sources"])) if ok]
        rows.append({
            "Company": c["name"], "Also listed as": "; ".join(c["aliases"]), "Times in your list": c["rows"],
            "Found on": ", ".join(found_on) or "not found yet",
            "Sector": ", ".join(sector.classify(text)), "Headcount": (l[1].get("headcount") if l else None) or (u or {}).get("size") or (w or {}).get("size", ""),
            "Founded": (l[1].get("founded") if l else None) or "", "Raised (USD, Wellfound)": (w or {}).get("raised") or "",
            "YC batch": (y or {}).get("batch", ""), "Website": (y or {}).get("website", ""),
            "LinkedIn company page": l[0] if l else "", "Wellfound page": (u or {}).get("wf_url", ""),
            "Job board": "; ".join(f"{a}:{s}" for a, s in b["boards"]) if b else "",
            "Relevant open jobs": len(js), "Core-fit jobs": sum(1 for j in js if j.get("fit") == "core"),
            "Job titles": " | ".join(j["title"] for j in js[:6]),
            "Best job link": max(js, key=lambda j: (j.get("pay_ge") or {}).get("20") or 0)["url"] if js else "",
        })
    return rows


def write_xlsx(rows, out):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Mapped companies"
    cols = list(rows[0].keys()); ws.append(cols)
    for r in rows:
        ws.append([r[c] for c in cols])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="0B1818"); c.alignment = Alignment(vertical="center")
    for i, w in enumerate([28, 24, 8, 34, 22, 11, 8, 14, 12, 28, 34, 34, 24, 9, 9, 60, 40], 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws.freeze_panes = "B2"; ws.auto_filter.ref = ws.dimensions
    d = wb.create_sheet("Not in list (dropped)")
    d.append(["Rows removed because they are not companies"]); [d.append([x]) for x in _db()["dropped"]]
    wb.save(out)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "load"
    if cmd == "load":
        out, dropped = load(); print(f"{len(out)} unique companies; dropped {len(dropped)} non-companies: {dropped[:8]}")
    elif cmd == "discover":
        import ats
        T = _db()["companies"]
        ats.discover({c["key"]: {"name": c["name"]} for c in T}, max_companies=3000, workers=10)
    elif cmd == "wellfound":
        resolve_wellfound()
    elif cmd == "linkedin":
        resolve_linkedin()
    elif cmd == "map":
        rows = build_map(); out = Path(r"C:\Users\Admin\Desktop\Company Names - mapped.xlsx"); write_xlsx(rows, out)
        n = len(rows); print(f"mapped {n} companies -> {out}")
        print("found on >=1 source:", sum(1 for r in rows if r["Found on"] != "not found yet"), "| with relevant open jobs:", sum(1 for r in rows if r["Relevant open jobs"]),
              "| funding known:", sum(1 for r in rows if r["Raised (USD, Wellfound)"]))
