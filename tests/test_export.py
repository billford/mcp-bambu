"""OpenSCAD parameter handling.

`-D name=value` is typed: OpenSCAD needs numbers bare and strings quoted, and
getting it backwards renders a different model without complaining.
"""

# Unit tests legitimately reach for private helpers: _fmt, _key and
# _request are where the logic worth pinning actually lives.
# pylint: disable=protected-access

import pytest

from bambu_mcp import export


# ------------------------------------------------------------ -D value typing

@pytest.mark.parametrize("raw,expected", [
    (["part=body"], {"part": "body"}),
    (["layer_height=0.2"], {"layer_height": 0.2}),
    (["count=4"], {"count": 4}),
    (["neg=-3"], {"neg": -3}),
    (["sci=1e3"], {"sci": 1000.0}),
])
def test_defines_are_typed_by_content(raw, expected):
    assert export.parse_defines(raw) == expected


def test_an_int_stays_an_int_and_a_float_stays_a_float():
    # 4 and 4.0 are the same number and different OpenSCAD source text.
    p = export.parse_defines(["a=4", "b=4.0"])
    assert isinstance(p["a"], int)
    assert isinstance(p["b"], float)


def test_a_value_containing_equals_is_kept_whole():
    assert export.parse_defines(["expr=a=b"]) == {"expr": "a=b"}


def test_multiple_defines_accumulate():
    assert export.parse_defines(["part=body", "n=3"]) == {"part": "body", "n": 3}


def test_no_defines_is_an_empty_dict_not_an_error():
    assert not export.parse_defines([])
    assert not export.parse_defines(None)


def test_a_define_without_equals_is_rejected_loudly():
    # Silently ignoring it would render the DEFAULT model and lint it clean -
    # the failure mode where everything reports fine and the part is wrong.
    with pytest.raises(SystemExit, match="expected name=value"):
        export.parse_defines(["part"])


# ------------------------------------------------------- rendering to -D text

@pytest.mark.parametrize("value,expected", [
    (4, "4"),
    (0.2, "0.2"),
    (True, "true"),                 # OpenSCAD booleans are lowercase
    (False, "false"),
    ("body", '"body"'),             # strings must arrive quoted
    ("0.2", "0.2"),                 # numeric-looking strings stay bare
])
def test_values_are_formatted_for_openscad(value, expected):
    assert export._fmt(value) == expected


def test_bools_are_checked_before_numbers():
    # bool is a subclass of int in Python, so an isinstance(v, int) test
    # ordered the other way would emit "1" and "0" - which OpenSCAD accepts
    # and treats as numbers, not booleans.
    assert export._fmt(True) == "true"
    assert export._fmt(1) == "1"
