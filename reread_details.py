"""Re-read the LinkedIn job pages of the jobs currently listed, to capture work mode (Remote / Hybrid / On-site) from the full
description. Stops by itself if LinkedIn shows its sign-up wall. Then re-scores.   Run:  python reread_details.py [max]"""
import json, sys
import linkedin, pipeline
d = json.loads(pipeline.OUT.read_text(encoding="utf-8"))
li = [j for j in d["jobs"] if j["source"] == "linkedin" and j.get("_jid")]
linkedin.enrich_details(li, print, int(sys.argv[1]) if len(sys.argv) > 1 else 300)
pipeline.rescore()
