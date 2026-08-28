"""Filament ledger logic - pure functions, no printer needed."""

from bambu_mcp import filament as fl


def tray(idx, colour, ftype="PLA", weight="1000", tag="TAG", unit=0):
    t = {"id": str(idx), "tray_color": colour, "tray_type": ftype,
         "tray_weight": weight, "tag_uid": tag}
    t["_key"] = fl.slot_key(unit, idx)
    return t


def report_with(*units):
    """A report shaped like the printer's: a list of AMS units, each with trays."""
    return {"ams": {"ams": [{"id": str(i), "tray": trays}
                            for i, trays in enumerate(units)]}}


def test_slice_info_parsing():
    import io, zipfile
    xml = b"""<?xml version="1.0"?><config><plate>
      <metadata key="weight" value="8.01"/>
      <filament id="1" type="PLA" color="#00AE42FF" used_m="2.44" used_g="7.40"/>
      <filament id="2" type="PLA-S" color="#FFFFFFFF" used_m="0.19" used_g="0.61"/>
    </plate></config>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Metadata/slice_info.config", xml)
    info = fl.parse_slice_info(buf.getvalue())
    assert info["total_g"] == 8.01
    assert info["filaments"][0]["used_g"] == 7.40
    assert info["filaments"][0]["color"] == "00AE42FF"   # '#' stripped


def test_usage_is_charged_to_the_matching_colour():
    led = {"slots": {}}
    trays = [tray(0, "00AE42FF"), tray(1, "FFFFFFFF")]
    fl.sync_slots(led, trays)
    info = {"total_g": 8.0, "filaments": [
        {"id": "1", "type": "PLA", "color": "00AE42FF", "used_g": 7.4},
        {"id": "2", "type": "PLA", "color": "FFFFFFFF", "used_g": 0.6},
    ]}
    fl.apply_job(led, info, trays)
    assert led["slots"]["A1"]["used_g"] == 7.4
    assert led["slots"]["A2"]["used_g"] == 0.6


def test_unknown_colour_is_skipped_not_misattributed():
    # The spool that printed this job is no longer loaded. Charging it to
    # whatever happens to be in slot 1 would corrupt a good spool's count.
    led = {"slots": {}}
    trays = [tray(0, "BCBCBCFF")]
    fl.sync_slots(led, trays)
    info = {"total_g": 7.4, "filaments": [
        {"id": "1", "type": "PLA", "color": "00AE42FF", "used_g": 7.4}]}
    charged = fl.apply_job(led, info, trays)
    assert charged == []
    assert led["slots"]["A1"]["used_g"] == 0


def test_changing_a_spool_resets_that_slot():
    led = {"slots": {}}
    fl.sync_slots(led, [tray(0, "00AE42FF", tag="A")])
    led["slots"]["A1"]["used_g"] = 600
    changed = fl.sync_slots(led, [tray(0, "2850E0FF", tag="B")])
    assert changed == ["A1"]
    assert led["slots"]["A1"]["used_g"] == 0


def test_capacity_comes_from_the_tag_when_present():
    led = {"slots": {}}
    fl.sync_slots(led, [tray(0, "FFFFFFFF", weight="250")])
    assert fl.report(led)[0]["capacity_g"] == 250


def test_low_flag_trips_under_threshold():
    led = {"slots": {}}
    fl.sync_slots(led, [tray(0, "FFFFFFFF", weight="1000")])
    led["slots"]["A1"]["used_g"] = 900
    row = fl.report(led)[0]
    assert row["low"] is True
    assert row["remaining_pct"] == 10.0


# --- AMS unit keying ------------------------------------------------------
# The H2D has two AMS units and both number their trays 0-3. Keying on the
# tray id alone gave eight physical trays four ledger keys: the units
# overwrote each other on every sync, zeroing used_g and reporting a spool
# swap that never happened. Found latent, before it corrupted anything.

def test_two_ams_units_do_not_collide():
    rep = report_with(
        [{"id": "0", "tray_color": "0047BBFF", "tray_type": "PLA", "tag_uid": "a"}],
        [{"id": "0", "tray_color": "00629BFF", "tray_type": "PLA", "tag_uid": "b"}],
    )
    trays = fl.trays_from_report(rep)
    assert [t["_key"] for t in trays] == ["A1", "B1"]

    led = {"slots": {}}
    fl.sync_slots(led, trays)
    assert sorted(led["slots"]) == ["A1", "B1"]


def test_resyncing_two_units_does_not_report_a_phantom_swap():
    rep = report_with(
        [{"id": "0", "tray_color": "0047BBFF", "tray_type": "PLA", "tag_uid": "a"}],
        [{"id": "0", "tray_color": "00629BFF", "tray_type": "PLA", "tag_uid": "b"}],
    )
    trays = fl.trays_from_report(rep)
    led = {"slots": {}}
    fl.sync_slots(led, trays)
    led["slots"]["A1"]["used_g"] = 250.0

    assert fl.sync_slots(led, trays) == []          # nothing physically changed
    assert led["slots"]["A1"]["used_g"] == 250.0    # and the count survived


def test_usage_is_charged_to_the_right_unit():
    trays = [tray(0, "0047BBFF", unit=0), tray(0, "00629BFF", unit=1)]
    led = {"slots": {}}
    fl.sync_slots(led, trays)
    info = {"total_g": 10.0, "filaments": [
        {"id": "1", "type": "PLA", "color": "00629BFF", "used_g": 10.0}]}
    fl.apply_job(led, info, trays)
    assert led["slots"]["B1"]["used_g"] == 10.0
    assert led["slots"]["A1"]["used_g"] == 0


def test_a_bare_tray_defaults_to_unit_a():
    # One AMS means unit A, so untagged trays keep working unchanged.
    assert fl.tray_key({"id": "2"}) == "A3"


def test_old_numeric_ledger_migrates_to_unit_a():
    led = {"slots": {"1": {"used_g": 120.0, "color": "BCBCBCFF"},
                     "4": {"used_g": 5.0, "color": "2850E0FF"}}}
    assert fl.migrate_ledger(led) is True
    assert sorted(led["slots"]) == ["A1", "A4"]
    assert led["slots"]["A1"]["used_g"] == 120.0
    assert fl.migrate_ledger(led) is False          # idempotent


def test_report_sorts_across_units():
    led = {"slots": {k: {"used_g": 0.0, "capacity_g": 1000.0}
                     for k in ("B2", "A10", "A2", "A1")}}
    assert [r["slot"] for r in fl.report(led)] == ["A1", "A2", "A10", "B2"]
