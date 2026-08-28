"""Data age, and whether it is a problem.

A static page is a snapshot; a stale one is indistinguishable from a calm
fleet. These pin the thresholds and the humanising, because the failure this
prevents is silent by construction.
"""

from datetime import datetime, timedelta, timezone

import pytest

from bambu_mcp import freshness as fr

NOW = datetime(2026, 8, 28, 12, 0, tzinfo=timezone.utc)


def ago(**kw):
    return (NOW - timedelta(**kw)).isoformat()


# ------------------------------------------------------------------ parsing

def test_parses_offset_and_z_and_naive_timestamps():
    assert fr.parse_ts("2026-08-28T12:00:00+00:00") == NOW
    assert fr.parse_ts("2026-08-28T12:00:00Z") == NOW
    # A naive stamp is assumed UTC rather than rejected: the monitor writes
    # local-with-offset, but an older file might not carry one.
    assert fr.parse_ts("2026-08-28T12:00:00") == NOW


@pytest.mark.parametrize("bad", [None, "", "not a date", 12345, []])
def test_unparseable_timestamps_are_none_not_now(bad):
    # Falling back to "now" would make every broken stamp look perfectly fresh.
    assert fr.parse_ts(bad) is None


def test_age_of_an_unknown_timestamp_is_none():
    assert fr.age_seconds(None, NOW) is None


# -------------------------------------------------------------- humanising

@pytest.mark.parametrize("seconds,expected", [
    (30, "30s"), (60, "60s"), (600, "10 min"), (7200, "2h"),
    (172800 * 2, "4 days"),
])
def test_durations_read_naturally(seconds, expected):
    assert fr.describe_duration(seconds) == expected


def test_an_unknown_duration_says_so():
    assert fr.describe_duration(None) == "an unknown time"
    assert fr.describe_age(None) == "unknown"


def test_ages_are_phrased_as_the_past():
    assert fr.describe_age(600) == "10 min ago"


# --------------------------------------------------------------- telemetry

def test_recent_telemetry_is_fresh():
    f = fr.telemetry_freshness(ago(minutes=5), NOW)
    assert f["stale"] is False
    assert f["describe"] == "5 min ago"


def test_old_telemetry_is_stale():
    assert fr.telemetry_freshness(ago(hours=2), NOW)["stale"] is True


def test_telemetry_that_never_arrived_is_stale_not_fresh():
    # The dangerous default. "No snapshot" must not read as "no problem".
    assert fr.telemetry_freshness(None, NOW)["stale"] is True
    assert fr.telemetry_freshness("garbage", NOW)["stale"] is True


def test_the_threshold_is_published_so_the_page_can_explain_itself():
    f = fr.telemetry_freshness(ago(minutes=1), NOW)
    assert f["stale_after_seconds"] == fr.TELEMETRY_STALE_SECONDS


def test_telemetry_boundary_is_exclusive():
    at_limit = fr.TELEMETRY_STALE_SECONDS
    assert fr.telemetry_freshness(ago(seconds=at_limit - 1), NOW)["stale"] is False
    assert fr.telemetry_freshness(ago(seconds=at_limit + 1), NOW)["stale"] is True


# ----------------------------------------------------------------- publish

def test_publish_freshness_carries_the_threshold_not_a_verdict():
    # The age here is always ~0 - it is computed at publish time. Only the
    # browser's clock can tell a fresh deploy from a fossil, so the payload
    # ships the threshold and lets the page do the judging.
    f = fr.publish_freshness(NOW.isoformat(), NOW)
    assert f["age_seconds"] == 0
    assert f["stale_after_seconds"] == fr.PUBLISH_STALE_MINUTES * 60
    assert "stale" not in f


def test_publish_threshold_tolerates_one_missed_slow_run():
    # Slow cadence is 30 min; the threshold must survive a single miss without
    # crying wolf, or the alert becomes noise and stops being read.
    from bambu_mcp import publish
    assert (fr.PUBLISH_STALE_MINUTES * 60
            > publish.CADENCE_IDLE_SECONDS * 2)
