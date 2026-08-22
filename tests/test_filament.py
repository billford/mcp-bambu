"""Filament ledger logic - pure functions, no printer needed."""

from bambu_mcp import filament as fl


def tray(idx, colour, ftype="PLA", weight="1000", tag="TAG"):
    return {"id": str(idx), "tray_color": colour, "tray_type": ftype,
            "tray_weight": weight, "tag_uid": tag}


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
    assert led["slots"]["1"]["used_g"] == 7.4
    assert led["slots"]["2"]["used_g"] == 0.6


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
    assert led["slots"]["1"]["used_g"] == 0


def test_changing_a_spool_resets_that_slot():
    led = {"slots": {}}
    fl.sync_slots(led, [tray(0, "00AE42FF", tag="A")])
    led["slots"]["1"]["used_g"] = 600
    changed = fl.sync_slots(led, [tray(0, "2850E0FF", tag="B")])
    assert changed == ["1"]
    assert led["slots"]["1"]["used_g"] == 0


def test_capacity_comes_from_the_tag_when_present():
    led = {"slots": {}}
    fl.sync_slots(led, [tray(0, "FFFFFFFF", weight="250")])
    assert fl.report(led)[0]["capacity_g"] == 250


def test_low_flag_trips_under_threshold():
    led = {"slots": {}}
    fl.sync_slots(led, [tray(0, "FFFFFFFF", weight="1000")])
    led["slots"]["1"]["used_g"] = 900
    row = fl.report(led)[0]
    assert row["low"] is True
    assert row["remaining_pct"] == 10.0
