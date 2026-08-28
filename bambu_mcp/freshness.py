"""How old the dashboard's data is, and whether that is a problem.

A static page is a snapshot. A stale one is indistinguishable from a calm
fleet, which is this repo's oldest lesson: quiet has meant broken. So every
payload is stamped, and the page renders its own age rather than trusting that
being served means being current.

There are THREE independent ways this can go quiet, and they mean different
things:

- **The publisher stopped.** launchd did not fire, the Mac slept, wrangler's
  token expired. Cloudflare keeps serving the last build, which looks fine and
  is not. Measured against the payload's `generated_at`, and it can only be
  judged in the BROWSER - a JSON file cannot know how long it has been sitting
  there. The page computes this one.
- **The monitor stopped.** The publisher runs, the files are written, but the
  MQTT watcher died or the NAS unmounted, so it is republishing the same
  frozen telemetry. Measured against each snapshot's `ts`.
- **A printer went quiet.** Monitor alive, other machines reporting, but this
  one stopped talking - unplugged, rebooted, off the wifi. Same measurement as
  above but scoped to one machine, and it is the one that actually needs a
  human.

The second and third share a threshold because they share a cause chain; what
separates them is whether the OTHER printers are also silent, which the page
can see and a single reading cannot.
"""

from datetime import datetime, timezone

# The monitor's own staleness threshold is 900s. A printer that has said
# nothing for twice that has stopped talking rather than merely idled - the
# report stream continues while a machine sits IDLE, so silence is not calm.
TELEMETRY_STALE_SECONDS = 1800

# Publishing runs fast while something is printing and slow when everything is
# idle (see publish.CADENCE). Stale is set against the SLOW cadence plus a
# margin, so one missed run does not cry wolf.
PUBLISH_STALE_MINUTES = 75


def parse_ts(value) -> datetime | None:
    """Parse an ISO timestamp, tolerating a trailing Z and a missing zone."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def age_seconds(ts, now: datetime | None = None) -> float | None:
    now = now or datetime.now(timezone.utc)
    parsed = parse_ts(ts) if not isinstance(ts, datetime) else ts
    if parsed is None:
        return None
    return round((now - parsed).total_seconds(), 1)


def describe_duration(seconds: float | None) -> str:
    """A length of time: "40s", "6 min", "3h", "2 days"."""
    if seconds is None:
        return "an unknown time"
    if seconds < 90:
        return f"{round(seconds)}s"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    if seconds < 172800:
        return f"{round(seconds / 3600)}h"
    return f"{round(seconds / 86400)} days"


def describe_age(seconds: float | None) -> str:
    """A point in the past: "6 min ago"."""
    if seconds is None:
        return "unknown"
    return f"{describe_duration(seconds)} ago"


def telemetry_freshness(snapshot_ts, now: datetime | None = None) -> dict:
    """How long since the monitor last heard from one printer.

    A snapshot that has never been written reads as stale rather than fresh.
    The alternative - treating "no data" as "no problem" - is the exact shape
    of the failure this whole file exists to prevent.
    """
    age = age_seconds(snapshot_ts, now)
    return {
        "at": snapshot_ts,
        "age_seconds": age,
        "stale": age is None or age > TELEMETRY_STALE_SECONDS,
        "stale_after_seconds": TELEMETRY_STALE_SECONDS,
        "describe": describe_age(age),
    }


def publish_freshness(generated_at, now: datetime | None = None) -> dict:
    """How old the published payload is.

    Included in the payload so the page knows the threshold it is being judged
    against, but the AGE here is only meaningful at publish time - it is
    always ~0. The browser recomputes it against its own clock, which is the
    only clock that can tell a fresh deploy from a fossil.
    """
    age = age_seconds(generated_at, now)
    return {
        "generated_at": generated_at,
        "age_seconds": age,
        "stale_after_seconds": PUBLISH_STALE_MINUTES * 60,
    }
