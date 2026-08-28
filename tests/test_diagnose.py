"""Failure localisation - the pure parts, with no linter or STL needed.

These decide WHERE a print died and which findings could plausibly explain it.
Both are advisory: the printer's own HMS code always outranks them.
"""

import pytest

from bambu_mcp import diagnose as dg


# --------------------------------------------------------- where it stopped

def test_failure_height_scales_the_span_by_layer_fraction():
    # The printer counts layers, the linter measures millimetres. Neither can
    # be compared to the other without this.
    assert dg.failure_height({"layer_num": 55, "total_layer_num": 110}, 42.0) == 21.0


def test_failure_height_at_the_very_top():
    assert dg.failure_height({"layer_num": 110, "total_layer_num": 110}, 42.0) == 42.0


@pytest.mark.parametrize("report,span", [
    ({"layer_num": 0, "total_layer_num": 110}, 42.0),     # never started
    ({"layer_num": 55, "total_layer_num": 0}, 42.0),      # no layer count
    ({"layer_num": 55, "total_layer_num": 110}, None),    # height unknown
    ({"layer_num": 55, "total_layer_num": 110}, 0),       # zero-height model
    ({}, 42.0),                                           # nothing reported
])
def test_failure_height_is_none_when_it_cannot_be_known(report, span):
    # Returning 0.0 here would claim the print died on the first layer, which
    # sends the diagnosis at exactly the wrong feature.
    assert dg.failure_height(report, span) is None


def test_failure_height_survives_junk_in_the_report():
    assert dg.failure_height({"layer_num": "?", "total_layer_num": 110}, 42.0) is None
    assert dg.failure_height({"layer_num": None, "total_layer_num": None}, 42.0) is None


# ------------------------------------------------------- which finding fits

def overhang(bands):
    return {"id": "support.overhang_severe",
            "detail": {"by_height_mm2": bands}}


def test_an_overhang_near_the_failure_height_is_named():
    out = dg.geometry_suspects([overhang({"z20-22": 5275.0})], 21.0)
    assert len(out) == 1
    assert "5275mm2" in out[0]
    assert "where it stopped" in out[0]


def test_an_overhang_far_from_the_failure_height_is_not_blamed():
    # The saucer had severe overhang at z22 and died there. The same finding
    # at z2 explains nothing about a failure at z21.
    assert not dg.geometry_suspects([overhang({"z2-4": 5275.0})], 21.0)


def test_the_worst_nearby_band_is_the_one_reported():
    out = dg.geometry_suspects(
        [overhang({"z20-22": 500.0, "z22-24": 5275.0})], 21.0)
    assert len(out) == 1
    assert "5275mm2" in out[0]


def test_with_no_known_height_every_overhang_band_is_a_candidate():
    out = dg.geometry_suspects([overhang({"z2-4": 100.0, "z40-42": 900.0})], None)
    assert len(out) == 1
    assert "900mm2" in out[0]
    assert "where it stopped" not in out[0]      # no false precision


def test_unparseable_height_bands_are_skipped_not_crashed_on():
    assert not dg.geometry_suspects([overhang({"top": 500.0})], 21.0)


def test_a_peeling_contact_patch_is_reported_at_any_height():
    # It explains a failure anywhere, because it lets go mid-print.
    out = dg.geometry_suspects([{"id": "bed.contact_patch"}], 21.0)
    assert "peel" in out[0]


@pytest.mark.parametrize("fid", [
    "mesh.not_manifold", "mesh.internal_void", "mesh.separate_body"])
def test_broken_meshes_are_always_suspects(fid):
    out = dg.geometry_suspects([{"id": fid}], 21.0)
    assert fid in out[0]


def test_unknown_findings_are_ignored():
    assert not dg.geometry_suspects([{"id": "some.future.check"}], 21.0)


def test_no_findings_means_no_suspects():
    assert not dg.geometry_suspects([], 21.0)
