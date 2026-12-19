"""Run context shared by every module: rules, the sourcing day, logging, and the per-site pacing budget."""
import random, time
from . import schema


class Ctx:
    def __init__(self, rules=None, today=None, log=print, live=True, sleep=time.sleep):
        self.rules = rules or schema.load_rules()
        self.today = today or schema.today_ist()
        self.log = log
        self.live = live              # False in tests: modules must not touch the network
        self._sleep = sleep
        self.cache = schema.CACHE
        self.data = schema.DATA
        self.cache.mkdir(parents=True, exist_ok=True)
        self._budget_file = self.cache / f"budget_{self.today.isoformat()}.json"
        self._run_used = {}

    # ---- pacing ----
    def limits(self, site, logged_in=False):
        p = self.rules["pacing"].get(site, {})
        if "logged_in" in p or "logged_out" in p:
            p = p["logged_in" if logged_in else "logged_out"]
        return p

    def pace(self, site, logged_in=False):
        """Sleep a human-looking random interval for this site. Call before every page load."""
        lo, hi = self.limits(site, logged_in).get("delay_seconds", [1, 2])
        self._sleep(random.uniform(lo, hi))

    def spend(self, site, kind, n=1, logged_in=False):
        """Count n units of `kind` (e.g. 'job_views', 'company_views', 'pages', 'searches') against the budget for the site.
        `max_<kind>_per_day` budgets are kept on disk and shared by every run that day; `max_<kind>_per_run` budgets belong to this Ctx.
        Returns False, without counting, when the budget in rules.json > pacing would be exceeded: the caller must then stop."""
        lim = self.limits(site, logged_in)
        key = f"{site}.{kind}"
        if f"max_{kind}_per_day" in lim:
            used = schema.read_json(self._budget_file, {})
            if used.get(key, 0) + n > lim[f"max_{kind}_per_day"]:
                return False
            used[key] = used.get(key, 0) + n
            schema.write_json(self._budget_file, used)
            return True
        cap = lim.get(f"max_{kind}_per_run")
        if cap is not None and self._run_used.get(key, 0) + n > cap:
            return False
        self._run_used[key] = self._run_used.get(key, 0) + n
        return True

    def used(self, site, kind):
        return schema.read_json(self._budget_file, {}).get(f"{site}.{kind}", 0) + self._run_used.get(f"{site}.{kind}", 0)
