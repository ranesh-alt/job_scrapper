"""Remove LinkedIn company records that were captured from a sign-up wall (all fields empty) so they get looked up again."""
import json
from pathlib import Path
f = Path(__file__).parent / "cache" / "li_company.json"
c = json.loads(f.read_text(encoding="utf-8"))
bad = [u for u, v in c.items() if not v.get("headcount") and not v.get("industry") and not v.get("type")]
for u in bad:
    del c[u]
f.write_text(json.dumps(c), encoding="utf-8")
print(f"removed {len(bad)} blank (walled) records; {len(c)} good records kept")
