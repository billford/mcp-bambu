"""Alert routing rules - including the fail-open guarantee."""

from bambu_mcp.notify import Rules

RULES = """
[defaults]
hms = "high"
failed = "urgent"

[[hms_rules]]
prefix = "HMS_0300"
priority = "low"
note = "general fan family"

[[hms_rules]]
prefix = "HMS_0300_3100"
priority = "urgent"
note = "part cooling fan specifically"

[[hms_rules]]
prefix = "HMS_0500"
priority = "mute"
"""


def _rules(tmp_path, body=RULES):
    p = tmp_path / "alert_rules.toml"
    p.write_text(body)
    return Rules(p)


def test_longest_prefix_wins(tmp_path):
    # specific beats general regardless of declaration order
    assert _rules(tmp_path).for_hms("HMS_0300_3100_0001_0001")[0] == "urgent"
    assert _rules(tmp_path).for_hms("HMS_0300_9999_0000_0000")[0] == "low"


def test_unmatched_code_uses_default(tmp_path):
    assert _rules(tmp_path).for_hms("HMS_1111_0000_0000_0000")[0] == "high"


def test_mute_is_a_valid_priority(tmp_path):
    assert _rules(tmp_path).for_hms("HMS_0500_0100_0000_0000")[0] == "mute"


def test_missing_file_fails_open(tmp_path):
    # A missing rules file must not silence alerting - on this fleet, quiet
    # has meant broken.
    assert Rules(tmp_path / "nope.toml").for_hms("HMS_0300_3100_0001_0001") == ("high", "")


def test_corrupt_file_fails_open(tmp_path):
    r = _rules(tmp_path, "this is not valid toml {{{")
    assert r.for_hms("HMS_0300_3100_0001_0001") == ("high", "")


def test_invalid_priority_falls_back_to_default(tmp_path):
    r = _rules(tmp_path, '[defaults]\nhms="high"\n\n'
                         '[[hms_rules]]\nprefix="HMS_0300"\npriority="EXTREME"\n')
    assert r.for_hms("HMS_0300_0000_0000_0000")[0] == "high"
