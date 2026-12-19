"""The shared block memory, seen from enrichment.

When a site answers with a wall, a captcha or HTTP 429 it is left completely alone for rules.pacing.block_cooldown_hours, by every part of
the tool and across runs. The memory is cache/blocks.json: {site: {"at": iso time, "reason": str, "until": iso time}}, owned by
mesa/sources/common.py (blocked_until / block_reason / record_block). This module calls those functions when they exist and otherwise
reads and writes the same file in the same shape, so enrichment honours a block either way.

    reason(ctx, site)          -> None when the site may be contacted, else a sentence saying until when and why
    record(ctx, site, why)     -> remember that the site showed a wall just now
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import schema

BLOCKS_FILE = "blocks.json"
IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_COOLDOWN_HOURS = 12          # only when rules.pacing.block_cooldown_hours is missing


def _common():
    try:
        from ..sources import common
        return common if all(hasattr(common, f) for f in ("blocked_until", "record_block")) else None
    except Exception:                # mesa.sources missing or broken: fall back to the file
        return None


def _now():
    return datetime.now(IST)


def _cooldown(ctx):
    return timedelta(hours=float(ctx.rules.get("pacing", {}).get("block_cooldown_hours", DEFAULT_COOLDOWN_HOURS)))


def _read(ctx):
    """The block file as a dict, or None when it exists but cannot be read (then every site is treated as blocked: the safe side)."""
    try:
        d = schema.read_json(Path(ctx.cache) / BLOCKS_FILE, {})
    except (ValueError, OSError):
        return None
    return d if isinstance(d, dict) else None


def _file_entry(ctx, site):
    d = _read(ctx)
    if d is None:
        return {"reason": f"cache/{BLOCKS_FILE} cannot be read (delete the file to continue)", "until": _now() + _cooldown(ctx)}
    e = d.get(site)
    if not isinstance(e, dict):
        return None
    try:
        until = datetime.fromisoformat(e["until"])
        if until.tzinfo is None:
            until = until.replace(tzinfo=IST)
    except (KeyError, TypeError, ValueError):
        until = _now() + _cooldown(ctx)
    return {"reason": str(e.get("reason") or "a block"), "until": until} if until > _now() else None


def _say(until, why):
    return f"left alone until {until.astimezone(IST).strftime('%d %b %H:%M')} after: {why}"


def reason(ctx, site):
    """None when `site` may be contacted. Otherwise why not, e.g. 'left alone until 20 Dec 03:10 after: HTTP 429'."""
    session = getattr(ctx, "_enrich_blocked", None) or {}
    if site in session:                                    # seen in this run; holds even if the file could not be written
        return _say(*session[site])
    common = _common()
    if common:
        try:
            until = common.blocked_until(site, ctx)
            if until:
                why = common.block_reason(site, ctx) if hasattr(common, "block_reason") else None
                return (why[0].lower() + why[1:]) if why else _say(until, "a block")
        except Exception:
            pass                                           # fall through to the file
    e = _file_entry(ctx, site)
    return _say(e["until"], e["reason"]) if e else None


def record(ctx, site, why):
    """Remember that `site` showed a wall just now. A block that is still running keeps its clock."""
    why = str(why)[:160]
    session = getattr(ctx, "_enrich_blocked", None)
    if session is None:
        session = ctx._enrich_blocked = {}
    session.setdefault(site, (_now() + _cooldown(ctx), why))
    common = _common()
    if common:
        try:
            common.record_block(site, ctx, why)
        except Exception:
            pass
    if _file_entry(ctx, site):                             # written by the shared code (or already there)
        return
    d = _read(ctx)
    if d is None:
        return
    now = _now()
    d[site] = {"at": now.isoformat(timespec="seconds"), "reason": why, "until": (now + _cooldown(ctx)).isoformat(timespec="seconds")}
    try:
        schema.write_json(Path(ctx.cache) / BLOCKS_FILE, d)
    except OSError:
        pass
