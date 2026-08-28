"""Usage-based maintenance: the hours clock, and what it says is due.

Pure logic - no printer, no filesystem except a tmp_path ledger.
"""

# Cfg is a test double for the config object.
# pylint: disable=too-few-public-methods

import pytest

from bambu_mcp import maintenance as mt


class Cfg:
    """Minimal stand-in for the real Config - maintenance only reads state_dir."""

    def __init__(self, state_dir):
        self.state_dir = str(state_dir)


def rule(name, every, printers=None, note=""):
    r = {"name": name, "every_hours": every, "note": note}
    if printers:
        r["printers"] = printers
    return r


# ------------------------------------------------------------ the hours clock

def test_a_job_adds_its_hours_and_counts():
    led = {"hours": 0.0, "jobs": 0, "done": {}}
    mt.add_job(led, 3600)
    mt.add_job(led, 1800)
    assert led["hours"] == 1.5
    assert led["jobs"] == 2


def test_a_negative_duration_cannot_wind_the_clock_back():
    # A clock skew or a bad state transition must never credit hours back:
    # under-reporting maintenance is the failure that costs a printer.
    led = {"hours": 10.0, "jobs": 1, "done": {}}
    mt.add_job(led, -99999)
    assert led["hours"] == 10.0
    assert led["jobs"] == 2


def test_marking_done_records_the_hour_reading_not_the_date():
    led = {"hours": 61.5, "jobs": 9, "done": {}}
    mt.mark_done(led, "Clean X-axis carbon rods")
    entry = led["done"]["Clean X-axis carbon rods"]
    assert entry["at_hours"] == 61.5
    assert entry["at_jobs"] == 9
    assert entry["at"]                      # timestamped, but hours are the key


# ------------------------------------------------------------------- due-ness

def test_a_task_is_due_once_its_interval_has_elapsed():
    led = {"hours": 61.0, "jobs": 5, "done": {}}
    rows = mt.status(led, [rule("Clean rods", 60)], "P1S")
    assert rows[0]["due"] is True
    assert rows[0]["hours_left"] == -1.0     # negative means overdue by that much


def test_marking_done_clears_the_alert_by_moving_the_baseline():
    # The alert must disappear because the CONDITION is false, not because a
    # flag was cleared - there is no dismiss state anywhere in this system.
    led = {"hours": 61.0, "jobs": 5, "done": {}}
    rules = [rule("Clean rods", 60)]
    assert mt.status(led, rules, "P1S")[0]["due"] is True
    mt.mark_done(led, "Clean rods")
    assert mt.status(led, rules, "P1S")[0]["due"] is False


def test_hours_since_counts_from_the_last_reset_not_from_zero():
    led = {"hours": 130.0, "jobs": 9,
           "done": {"Clean rods": {"at_hours": 100.0, "at_jobs": 7}}}
    row = mt.status(led, [rule("Clean rods", 60)], "P1S")[0]
    assert row["hours_since"] == 30.0
    assert row["due"] is False


def test_a_task_scoped_to_one_printer_is_hidden_on_the_others():
    # The H2D has three rod-and-screw sets and a lifting rail the P1S has not.
    rules = [rule("Left nozzle lifting rail", 200, printers=["H2D"])]
    assert not mt.status({"hours": 500.0}, rules, "P1S")
    assert len(mt.status({"hours": 500.0}, rules, "H2D")) == 1


def test_an_unscoped_task_applies_to_every_printer():
    rules = [rule("Inspect nozzle", 80)]
    assert len(mt.status({"hours": 90.0}, rules, "P1S")) == 1
    assert len(mt.status({"hours": 90.0}, rules, "H2D")) == 1


def test_a_zero_or_missing_interval_is_skipped_not_permanently_due():
    # every_hours = 0 would otherwise divide the fleet into permanent nagging.
    assert not mt.status({"hours": 5.0}, [rule("Broken", 0)], "P1S")
    assert not mt.status({"hours": 5.0}, [{"name": "No interval"}], "P1S")


def test_most_overdue_task_sorts_first():
    led = {"hours": 300.0, "jobs": 20, "done": {}}
    rules = [rule("Rarely", 500), rule("Often", 60), rule("Sometimes", 200)]
    assert [r["task"] for r in mt.status(led, rules, "P1S")] == [
        "Often", "Sometimes", "Rarely"]


# --------------------------------------------------------------- rules loading

def test_a_missing_rules_file_yields_no_tasks_rather_than_raising(tmp_path):
    # Deliberate: maintenance nagging must never be able to break the monitor
    # that does fault alerting. Fails quiet, unlike alert_rules.toml.
    assert not mt.load_rules(tmp_path / "nope.toml")


def test_a_corrupt_rules_file_also_fails_quiet(tmp_path):
    bad = tmp_path / "maintenance.toml"
    bad.write_text("[[task]\nname = unclosed")
    assert not mt.load_rules(bad)


def test_rules_round_trip_from_toml(tmp_path):
    f = tmp_path / "maintenance.toml"
    f.write_text('[[task]]\nname = "Grease Z screws"\nevery_hours = 200\n'
                 'note = "Grease on screws, oil on rods - never swapped."\n')
    rules = mt.load_rules(f)
    assert rules[0]["name"] == "Grease Z screws"
    assert mt.status({"hours": 250.0}, rules, "P1S")[0]["due"] is True


# --------------------------------------------------------------- the ledger IO

def test_ledger_round_trips_through_disk(tmp_path):
    cfg = Cfg(tmp_path)
    led = mt.load(cfg, "P1S")
    assert led == {"hours": 0.0, "jobs": 0, "done": {}}
    mt.add_job(led, 7200)
    mt.save(cfg, "P1S", led)
    assert mt.load(cfg, "P1S")["hours"] == 2.0


def test_a_corrupt_ledger_starts_over_rather_than_crashing(tmp_path):
    cfg = Cfg(tmp_path)
    mt.path_for(cfg, "P1S").write_text("{not json")
    assert mt.load(cfg, "P1S") == {"hours": 0.0, "jobs": 0, "done": {}}


def test_each_printer_keeps_its_own_ledger(tmp_path):
    cfg = Cfg(tmp_path)
    mt.save(cfg, "P1S", {"hours": 42.0, "jobs": 3, "done": {}})
    mt.save(cfg, "H2D", {"hours": 7.0, "jobs": 1, "done": {}})
    assert mt.load(cfg, "P1S")["hours"] == 42.0
    assert mt.load(cfg, "H2D")["hours"] == 7.0


@pytest.mark.parametrize("seconds,expected", [
    (0, 0.0), (60, 0.017), (3600, 1.0), (54000, 15.0),
])
def test_hours_conversion(seconds, expected):
    led = {"hours": 0.0, "jobs": 0}
    mt.add_job(led, seconds)
    assert led["hours"] == expected
