"""The read model: files on disk -> one vendor-neutral fleet view.

Every test here pins a finding that cost something. No hardware, no network -
and specifically no MQTT, which is the whole point of the module.
"""

# Cfg/Rules stand in for real config objects.
# pylint: disable=too-few-public-methods

import json
from datetime import datetime, timedelta, timezone

import pytest

from bambu_mcp import fleet


class Spec:
    def __init__(self, name):
        self.name = name


class Cfg:
    """Enough of BambuConfig for the reader: paths and a printer list."""

    def __init__(self, tmp, names=("P1S",)):
        self.state_dir = str(tmp / "_state")
        self.nas = str(tmp / "nas")
        self.printers = {n: Spec(n) for n in names}
        self.maintenance_path = tmp / "maintenance.toml"
        (tmp / "_state").mkdir(parents=True, exist_ok=True)

    def nas_path(self, *parts):
        from pathlib import Path
        return Path(self.nas).joinpath(*parts)


class Rules:
    """Alert routing stub - maps a code prefix to a priority."""

    def __init__(self, table=None):
        self.table = table or {}

    def for_hms(self, code):
        for prefix, pri in self.table.items():
            if code.startswith(prefix):
                return pri, "because the table said so"
        return "high", ""


def write(cfg, name, payload):
    from pathlib import Path
    p = Path(cfg.state_dir) / name
    p.write_text(json.dumps(payload))


def snapshot(cfg, printer, fields, trays=None, ts=None):
    write(cfg, f"snapshot-{printer}.json", {
        "printer": printer, "vendor": "bambu",
        "ts": (ts or datetime.now(timezone.utc)).isoformat(),
        "fields": fields, "trays": trays or []})


# ------------------------------------------------------- canonical states

@pytest.mark.parametrize("raw,expected", [
    ("IDLE", "idle"), ("RUNNING", "running"), ("PAUSE", "paused"),
    ("FINISH", "finished"), ("FAILED", "failed"), ("PREPARE", "preparing"),
    ("SLICING", "preparing"),
])
def test_bambu_states_map_to_canonical(raw, expected):
    assert fleet.canonical_state("bambu", raw) == expected


@pytest.mark.parametrize("raw,expected", [
    (0, "idle"), (13, "running"), (10, "paused"), (8, "preparing"),
])
def test_sdcp_states_map_to_the_same_canonical_set(raw, expected):
    # The Elegoo has no gcode_state at all. The page must never branch on a
    # vendor string, so both vendors land on one vocabulary.
    assert fleet.canonical_state("elegoo", raw) == expected


def test_an_unknown_state_is_unknown_not_idle():
    # Defaulting to idle would render a machine that is doing something
    # unrecognised as one that is doing nothing.
    assert fleet.canonical_state("bambu", "WAT") == "unknown"
    assert fleet.canonical_state("bambu", None) == "unknown"
    assert fleet.canonical_state("elegoo", "nonsense") == "unknown"


# ------------------------------------------------------------- chamber temp

def test_chamber_is_never_a_number_on_a_machine_that_fakes_it():
    # The P1S pins chamber_temper at exactly 5 through a 180C swing. It is a
    # constant, not a sensor, and it already sent one investigation down a
    # dead end.
    ch = fleet.chamber_reading("P1S", {"chamber_temper": 5})
    assert ch["value"] is None
    assert ch["reported"] is False
    assert "constant" in ch["reason"]


def test_chamber_absent_reads_as_not_reported_not_as_zero():
    ch = fleet.chamber_reading("H2D", {})
    assert ch["value"] is None
    assert "not reported" in ch["reason"]


def test_the_two_machines_give_different_reasons():
    # One lies and one is silent; a dashboard that says "0" for both is wrong
    # in two different ways at once.
    assert (fleet.chamber_reading("P1S", {"chamber_temper": 5})["reason"]
            != fleet.chamber_reading("H2D", {})["reason"])


# ------------------------------------------------------------ AMS materials

def test_tray_keys_are_unit_qualified_never_bare_numbers():
    snap = {"trays": [{"key": "A1", "type": "PLA", "colour": "0047BBFF", "remain": 52},
                      {"key": "B1", "type": "PLA", "colour": "00629BFF", "remain": 90}]}
    keys = [m["key"] for m in fleet.materials(snap, {})]
    assert keys == ["A1", "B1"]


def test_a_reported_remain_is_marked_as_coming_from_the_printer():
    snap = {"trays": [{"key": "A1", "type": "PLA", "colour": "0047BBFF", "remain": 52}]}
    m = fleet.materials(snap, {})[0]
    assert m["remain_pct"] == 52
    assert m["remain_source"] == "printer"


def test_a_missing_remain_falls_back_to_the_ledger_and_says_so():
    # The P1S reports -1 on every slot forever, so its figure is inferred from
    # what the slicer said each job would use. Showing an estimate identically
    # to a measurement is how a spool runs out mid-print.
    snap = {"trays": [{"key": "A1", "type": "PLA", "colour": "BCBCBCFF", "remain": -1}]}
    ledger = {"slots": {"A1": {"color": "BCBCBCFF", "type": "PLA",
                               "capacity_g": 1000.0, "used_g": 880.0}}}
    m = fleet.materials(snap, ledger)[0]
    assert m["remain_source"] == "estimate"
    assert m["remain_pct"] == pytest.approx(12.0)
    assert m["low"] is True


def test_no_remain_and_no_ledger_is_unknown_not_zero():
    snap = {"trays": [{"key": "A1", "type": "PLA", "colour": "FFFFFFFF", "remain": -1}]}
    m = fleet.materials(snap, {})[0]
    assert m["remain_pct"] is None
    assert m["remain_source"] == "unknown"


def test_tray_colour_loses_the_alpha_channel():
    # Bambu sends RRGGBBAA; handing that to CSS gives a colour nobody chose.
    assert fleet.css_colour("0047BBFF") == "#0047BB"
    assert fleet.css_colour("#00629BFF") == "#00629B"
    assert fleet.css_colour("bad") is None


# ------------------------------------------------------------------ faults

def test_a_muted_fault_never_reaches_the_page():
    # HMS_0300_1100_0002_0001 fires during startup calibration on very nearly
    # every print and has never cost a part. Bannering it is alarm fatigue by
    # day two, which is why alert_rules.toml exists.
    state = {"hms": {"HMS_0300_1100_0002_0001": 123}}
    rules = Rules({"HMS_0300_1100": "mute"})
    assert not fleet.faults(state, rules)


def test_an_unmuted_fault_carries_its_priority_and_note():
    state = {"hms": {"HMS_0C00_8042_0001_0001": 9}}
    out = fleet.faults(state, Rules({"HMS_0C00_8042": "urgent"}))
    assert out[0]["priority"] == "urgent"
    assert out[0]["note"]


def test_both_state_file_shapes_are_accepted():
    # Older state files store hms as a list, newer as code -> timestamp.
    rules = Rules()
    assert len(fleet.faults({"hms": ["A", "B"]}, rules)) == 2
    assert len(fleet.faults({"hms": {"A": 1, "B": 2}}, rules)) == 2
    assert not fleet.faults({}, rules)


# ------------------------------------------------------------ printer view

def test_a_running_printer_reports_its_job(tmp_path):
    cfg = Cfg(tmp_path)
    snapshot(cfg, "P1S", {"gcode_state": "RUNNING", "subtask_name": "ufo_body",
                          "mc_percent": 42, "layer_num": 44,
                          "total_layer_num": 105, "mc_remaining_time": 31,
                          "nozzle_temper": 220.0})
    v = fleet.printer_view(cfg, "P1S", Rules())
    assert v["state"] == "running"
    assert v["active"] is True
    assert v["job"]["name"] == "ufo_body"
    assert v["job"]["progress"] == 42
    assert v["temps"]["nozzle"]["value"] == 220.0


def test_redaction_removes_the_job_name_and_nothing_else(tmp_path):
    # Job names are the one identifying thing on a public page.
    cfg = Cfg(tmp_path)
    snapshot(cfg, "P1S", {"gcode_state": "RUNNING", "subtask_name": "secret_prototype",
                          "mc_percent": 10})
    v = fleet.printer_view(cfg, "P1S", Rules(), redact_jobs=True)
    assert v["job"]["name"] is None
    assert v["job"]["progress"] == 10
    assert v["state"] == "running"


def test_a_missing_snapshot_is_stale_rather_than_healthy(tmp_path):
    # "No data" must never read as "no problem" - that is the exact shape of
    # the failure the freshness work exists to prevent.
    cfg = Cfg(tmp_path)
    v = fleet.printer_view(cfg, "P1S", Rules())
    assert v["telemetry"]["stale"] is True
    assert v["temps"]["nozzle"]["value"] is None


def test_old_telemetry_goes_stale(tmp_path):
    cfg = Cfg(tmp_path)
    old = datetime.now(timezone.utc) - timedelta(hours=3)
    snapshot(cfg, "P1S", {"gcode_state": "IDLE"}, ts=old)
    assert fleet.printer_view(cfg, "P1S", Rules())["telemetry"]["stale"] is True


def test_the_view_never_leaks_an_identifier(tmp_path):
    # The payload goes to a public URL: no IPs, serials, codes or paths.
    cfg = Cfg(tmp_path)
    snapshot(cfg, "P1S", {"gcode_state": "IDLE"})
    blob = json.dumps(fleet.printer_view(cfg, "P1S", Rules()))
    for leak in ("192.168.", "/Volumes/", "access_code", "serial"):
        assert leak not in blob


# ------------------------------------------------------------------ alerts

def _view(**kw):
    base = {"id": "P1S", "state": "idle", "faults": [], "maintenance": [],
            "finish_unverified": None,
            "telemetry": {"stale": False, "describe": "10s ago"}}
    base.update(kw)
    return base


def test_no_problems_means_no_alerts():
    assert not fleet.alerts_for([_view()])


def test_a_failed_print_alerts_urgently():
    a = fleet.alerts_for([_view(state="failed")])
    assert a[0]["kind"] == "failed"
    assert a[0]["priority"] == "urgent"


def test_stale_telemetry_alerts():
    a = fleet.alerts_for([_view(telemetry={"stale": True, "describe": "2h ago"})])
    assert a[0]["kind"] == "stale"
    assert "2h ago" in a[0]["text"]


def test_an_unverified_completion_alerts_rather_than_reading_as_success():
    # The P1S ran a six-hour job to completion while extruding into a bird's
    # nest and reported FINISH. A clean tick there is a lie.
    a = fleet.alerts_for([_view(state="finished",
                                finish_unverified={"reason": "no recent timelapse"})])
    assert [x["kind"] for x in a] == ["unverified"]


def test_due_maintenance_alerts_and_undue_does_not():
    due = {"task": "Clean rods", "due": True, "hours_since": 61.0,
           "every_hours": 60, "note": ""}
    not_due = dict(due, due=False)
    assert fleet.alerts_for([_view(maintenance=[due])])[0]["kind"] == "maintenance"
    assert not fleet.alerts_for([_view(maintenance=[not_due])])


def test_alerts_sort_worst_first():
    a = fleet.alerts_for([_view(
        state="failed",
        maintenance=[{"task": "T", "due": True, "hours_since": 1,
                      "every_hours": 1, "note": ""}],
        telemetry={"stale": True, "describe": "2h ago"})])
    assert [x["priority"] for x in a] == ["urgent", "high", "low"]


def test_alerts_are_computed_not_stored():
    # There is no dismiss state anywhere in this system. The same view must
    # produce the same alerts every time, and a fixed condition must clear.
    bad = _view(state="failed")
    assert len(fleet.alerts_for([bad])) == 1
    assert len(fleet.alerts_for([bad])) == 1
    assert not fleet.alerts_for([_view(state="idle")])


# ------------------------------------------------------------------ events

def test_events_survive_a_torn_final_line(tmp_path):
    # A JSONL file being appended to while it is read ends mid-object.
    cfg = Cfg(tmp_path)
    d = cfg.nas_path("P1S", "events")
    d.mkdir(parents=True)
    (d / "2026-08.jsonl").write_text(
        '{"kind":"state","to":"IDLE"}\n{"kind":"state","to":"RUN"}\n{"kind":"sta')
    assert len(fleet.read_events(cfg, "P1S")) == 2


def test_missing_event_directory_is_empty_not_an_error(tmp_path):
    assert not fleet.read_events(Cfg(tmp_path), "P1S")


def test_payload_reports_whether_anything_is_active(tmp_path):
    # publish cadence keys off this: fast while printing, slow when idle.
    cfg = Cfg(tmp_path, names=("P1S", "H2D"))
    snapshot(cfg, "P1S", {"gcode_state": "IDLE"})
    snapshot(cfg, "H2D", {"gcode_state": "RUNNING"})
    assert fleet.build_payload(cfg, rules=Rules())["any_active"] is True
    snapshot(cfg, "H2D", {"gcode_state": "FINISH"})
    assert fleet.build_payload(cfg, rules=Rules())["any_active"] is False
