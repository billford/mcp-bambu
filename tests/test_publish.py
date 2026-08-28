"""The export that feeds the static page.

Writes files and nothing else - no MQTT, no HTTP. The one network call in the
whole pipeline is wrangler, and that lives in the shell script where its exit
code can be caught.
"""

# Cfg/Rules stand in for real config objects.
# pylint: disable=too-few-public-methods

import json
from datetime import datetime, timezone

from bambu_mcp import publish
from tests.test_fleet import Cfg, snapshot


def test_export_writes_both_data_files(tmp_path):
    cfg = Cfg(tmp_path, names=("P1S",))
    cfg.rules_path = tmp_path / "alert_rules.toml"
    cfg.redact_jobs = False
    snapshot(cfg, "P1S", {"gcode_state": "IDLE"})

    out = tmp_path / "site" / "data"
    payload = publish.export(cfg, out)

    assert (out / "fleet.json").exists()
    assert (out / "history.json").exists()
    assert payload["printers"][0]["id"] == "P1S"
    # Re-readable: a half-written file would break the page silently.
    assert json.loads((out / "fleet.json").read_text())["generated_at"]


def test_a_second_export_replaces_rather_than_appends(tmp_path):
    # The publisher runs on a timer forever; anything that accumulated would
    # grow without bound and eventually stop being served.
    cfg = Cfg(tmp_path, names=("P1S",))
    cfg.rules_path = tmp_path / "alert_rules.toml"
    cfg.redact_jobs = False
    snapshot(cfg, "P1S", {"gcode_state": "IDLE"})
    out = tmp_path / "site" / "data"
    publish.export(cfg, out)
    publish.export(cfg, out)
    data = json.loads((out / "fleet.json").read_text())
    assert len(data["printers"]) == 1
    assert data["printers"][0]["id"] == "P1S"


def test_redaction_reaches_the_written_file(tmp_path):
    # The opt-out has to survive all the way to disk, not just the view layer.
    cfg = Cfg(tmp_path, names=("P1S",))
    cfg.rules_path = tmp_path / "alert_rules.toml"
    cfg.redact_jobs = True
    snapshot(cfg, "P1S", {"gcode_state": "RUNNING",
                          "subtask_name": "secret_prototype"})
    out = tmp_path / "site" / "data"
    publish.export(cfg, out)
    assert "secret_prototype" not in (out / "fleet.json").read_text()
    assert "secret_prototype" not in (out / "history.json").read_text()


def test_the_published_payload_carries_no_identifiers(tmp_path):
    # This file is served from a public URL.
    cfg = Cfg(tmp_path, names=("P1S", "H2D"))
    cfg.rules_path = tmp_path / "alert_rules.toml"
    cfg.redact_jobs = False
    snapshot(cfg, "P1S", {"gcode_state": "IDLE"})
    out = tmp_path / "site" / "data"
    publish.export(cfg, out)
    blob = (out / "fleet.json").read_text() + (out / "history.json").read_text()
    for leak in ("192.168.", ".ts.net", "/Volumes/", "access_code",
                 "serial", str(tmp_path)):
        assert leak not in blob, leak


def test_cadence_is_faster_while_printing_than_when_idle():
    # A pool can be sampled twice a day; a printer mid-job cannot.
    assert publish.CADENCE_ACTIVE_SECONDS < publish.CADENCE_IDLE_SECONDS


def test_history_drops_the_rebuildable_url(tmp_path):
    cfg = Cfg(tmp_path, names=("P1S",))
    cfg.redact_jobs = False
    d = cfg.nas_path("P1S", "events")
    d.mkdir(parents=True)
    (d / "2026-08.jsonl").write_text(json.dumps({
        "kind": "hms_raised", "code": "HMS_X", "ts": "2026-08-28T00:00:00+00:00",
        "url": "https://wiki.bambulab.com/whatever"}) + "\n")
    rows = publish.history(cfg)["printers"]["P1S"]
    assert rows[0]["code"] == "HMS_X"
    assert "url" not in rows[0]


def test_build_stamps_the_payload_with_its_publish_time(tmp_path):
    # Without this the page cannot tell a fresh deploy from a fossil.
    cfg = Cfg(tmp_path, names=("P1S",))
    cfg.rules_path = tmp_path / "alert_rules.toml"
    cfg.redact_jobs = False
    snapshot(cfg, "P1S", {"gcode_state": "IDLE"})
    now = datetime(2026, 8, 28, 12, 0, tzinfo=timezone.utc)
    payload = publish.build(cfg, now)
    assert payload["generated_at"] == now.isoformat()
    assert payload["freshness"]["stale_after_seconds"] > 0
