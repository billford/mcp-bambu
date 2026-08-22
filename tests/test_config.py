"""Config tests - resolution rules and the credential guard."""

import pytest

from bambu_mcp.config import BambuConfig, PrinterSpec


def _cfg():
    c = BambuConfig(default_printer="P1S")
    c.printers = {
        "P1S": PrinterSpec("P1S", "10.0.0.1", "SER1", "code"),
        "H2D": PrinterSpec("H2D", "10.0.0.2", "SER2", ""),   # no code yet
    }
    return c


def test_defaults_when_no_name_given():
    assert _cfg().get(None).name == "P1S"


def test_unknown_printer_lists_known_ones():
    with pytest.raises(KeyError, match="H2D"):
        _cfg().get("nope")


def test_printer_without_access_code_is_refused():
    # A printer must never be addressed with an empty password - that would
    # look like a connection bug rather than missing configuration.
    with pytest.raises(KeyError, match="access code"):
        _cfg().get("H2D")
