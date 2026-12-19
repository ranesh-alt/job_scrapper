"""Verify the companies behind jobs currently held out as "company size / startup status not verified yet":
look up each company's public LinkedIn page (headcount, type, founded, industry), then re-score everything.
Run:  python verify_pending.py [max_companies]
"""
import json, sys
from pathlib import Path
import linkedin, pipeline

d = json.loads(pipeline.OUT.read_text(encoding="utf-8"))
pending = [j for j in d["jobs"] if "not verified" in (j.get("fit_reason") or "") and j.get("organization_url")]
print(f"{len(pending)} jobs with unverified companies")
n = int(sys.argv[1]) if len(sys.argv) > 1 else 200
linkedin.enrich_companies(pending, print, n)
pipeline.rescore()
