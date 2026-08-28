"""job name -> source model, and the fuzzy matching that makes it survive.

A job name arrives at the printer having been through a slicer and a
filesystem. These tests pin the manglings that have actually been seen.
"""

# Unit tests legitimately reach for private helpers: _fmt, _key and
# _request are where the logic worth pinning actually lives.
# pylint: disable=protected-access,too-few-public-methods

from bambu_mcp import manifest


class Cfg:
    """Minimal stand-in for the real Config - manifest only reads state_dir."""

    def __init__(self, state_dir):
        self.state_dir = str(state_dir)


# ------------------------------------------------------------ key normalising

def test_extensions_are_stripped():
    assert manifest._key("ufo_body.3mf") == manifest._key("ufo_body")
    assert manifest._key("ufo_body.stl") == manifest._key("ufo_body")
    assert manifest._key("ufo_body.gcode") == manifest._key("ufo_body")


def test_plate_suffixes_are_stripped():
    # Plate exports routinely append this and nothing upstream asked them to.
    assert manifest._key("ufo_body_plate_1") == manifest._key("ufo_body")
    assert manifest._key("ufo_body plate 2") == manifest._key("ufo_body")


def test_spaces_punctuation_and_case_all_collapse():
    # "Jack O'Lantern Pumpkin.3mf" is the real case this was written for.
    assert (manifest._key("Jack O'Lantern Pumpkin.3mf")
            == manifest._key("jack_o_lantern_pumpkin"))


def test_different_models_do_not_collide():
    assert manifest._key("ufo_body") != manifest._key("ufo_dome")


# -------------------------------------------------------------- record/lookup

def test_a_recorded_job_can_be_looked_up(tmp_path):
    cfg = Cfg(tmp_path)
    manifest.record(cfg, "ufo_body", "~/3D/ufo.scad",
                    {"part": "body", "layer_height": 0.2})
    e = manifest.lookup(cfg, "ufo_body")
    assert e["params"]["part"] == "body"
    assert e["source"].endswith("ufo.scad")
    assert "~" not in e["source"]                 # expanded at record time


def test_lookup_survives_the_slicer_renaming_the_job(tmp_path):
    cfg = Cfg(tmp_path)
    manifest.record(cfg, "ufo_body", "/models/ufo.scad", {"part": "body"})
    for mangled in ("ufo_body.3mf", "ufo_body_plate_1",
                    "UFO_BODY.gcode", "ufo body plate 3"):
        assert manifest.lookup(cfg, mangled) is not None, mangled


def test_lookup_falls_back_to_containment(tmp_path):
    # Plate exports prepend and append text no normalisation rule anticipates.
    cfg = Cfg(tmp_path)
    manifest.record(cfg, "stella_body_a", "/models/stella.scad")
    assert manifest.lookup(cfg, "2026-08-28_stella_body_a_final") is not None


def test_an_unknown_job_returns_none(tmp_path):
    cfg = Cfg(tmp_path)
    manifest.record(cfg, "ufo_body", "/models/ufo.scad")
    assert manifest.lookup(cfg, "something_else_entirely") is None


def test_an_empty_job_name_returns_none_rather_than_matching_everything(tmp_path):
    # subtask_name is empty at FINISH, so this path is hit on every completion.
    cfg = Cfg(tmp_path)
    manifest.record(cfg, "ufo_body", "/models/ufo.scad")
    assert manifest.lookup(cfg, "") is None
    assert manifest.lookup(cfg, None) is None


def test_re_recording_a_job_overwrites_rather_than_duplicating(tmp_path):
    cfg = Cfg(tmp_path)
    manifest.record(cfg, "ufo_body", "/models/ufo.scad", {"layer_height": 0.2})
    manifest.record(cfg, "ufo_body", "/models/ufo.scad", {"layer_height": 0.28})
    assert len(manifest.load(cfg)) == 1
    assert manifest.lookup(cfg, "ufo_body")["params"]["layer_height"] == 0.28


def test_lookup_on_an_empty_manifest_is_not_an_error(tmp_path):
    assert manifest.lookup(Cfg(tmp_path), "anything") is None


def test_a_corrupt_manifest_starts_over_rather_than_crashing(tmp_path):
    cfg = Cfg(tmp_path)
    manifest.path_for(cfg).parent.mkdir(parents=True, exist_ok=True)
    manifest.path_for(cfg).write_text("{ not json")
    assert manifest.load(cfg) == {}
    manifest.record(cfg, "ufo_body", "/models/ufo.scad")
    assert manifest.lookup(cfg, "ufo_body") is not None


def test_the_stl_is_optional_and_recorded_when_given(tmp_path):
    cfg = Cfg(tmp_path)
    assert manifest.record(cfg, "a", "/m/a.scad")["stl"] is None
    assert manifest.record(cfg, "b", "/m/b.scad",
                           stl="/m/b.stl")["stl"] == "/m/b.stl"
