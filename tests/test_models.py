"""Model tests - pure parsing, no printer required."""

from bambu_mcp.models import PrinterStatus, hms_code


def test_hms_code_splits_two_ints_into_four_groups():
    # 0x0300_3100 / 0x0001_0001 -> the part cooling fan fault
    code, url = hms_code({"attr": 0x03003100, "code": 0x00010001})
    assert code == "HMS_0300_3100_0001_0001"
    assert url.endswith("0300_3100_0001_0001")


def test_status_from_minimal_report():
    s = PrinterStatus.from_report("P1S", {
        "gcode_state": "RUNNING", "subtask_name": "stick_happy",
        "mc_percent": 42, "layer_num": 21, "total_layer_num": 50,
        "mc_remaining_time": 17, "nozzle_temper": 219.8,
        "nozzle_target_temper": 220, "bed_temper": 59.5,
        "bed_target_temper": 60,
    })
    assert s.busy is True
    assert "42%" in s.summary() and "layer 21/50" in s.summary()


def test_finish_is_not_busy():
    assert PrinterStatus.from_report("P1S", {"gcode_state": "FINISH"}).busy is False


def test_faults_surface_in_summary():
    s = PrinterStatus.from_report("P1S", {
        "gcode_state": "IDLE",
        "hms": [{"attr": 0x03003100, "code": 0x00010001}],
    })
    assert s.faults[0]["code"] == "HMS_0300_3100_0001_0001"
    assert "FAULTS" in s.summary()


def test_ams_slots_parsed_and_missing_rfid_is_unknown():
    s = PrinterStatus.from_report("P1S", {
        "ams": {"ams": [{"tray": [
            {"id": "0", "tray_type": "PLA", "tray_color": "FF6A13FF", "remain": 80},
            {"id": "1", "tray_type": "PETG", "tray_color": "FFFFFFFF", "remain": -1},
        ]}]},
    })
    assert [x.slot for x in s.ams] == ["A1", "A2"]
    assert s.ams[0].remain == 80
    assert s.ams[1].remain == -1
