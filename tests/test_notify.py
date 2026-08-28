"""Notifier URL handling.

The scheme guard exists because urlopen honours file:// and custom schemes,
and the ntfy URL comes out of config.toml - so a typo or a bad edit could turn
a push notification into a local file read.
"""

# Unit tests legitimately reach for private helpers: _fmt, _key and
# _request are where the logic worth pinning actually lives.
# NtfyCfg is a test double standing in for the ntfy config section, so it
# has no behaviour of its own to expose.
# pylint: disable=protected-access,too-few-public-methods

import pytest

from bambu_mcp.notify import Notifier


class NtfyCfg:
    def __init__(self, url, user="", password=""):
        self.url = url
        self.user = user
        self.password = password
        self.enabled = True


@pytest.mark.parametrize("url", [
    "https://ntfy.example.com/printer",
    "http://192.168.1.5:10000/printer",
    "HTTPS://NTFY.EXAMPLE.COM/printer",     # scheme compared case-insensitively
])
def test_http_and_https_are_allowed(url):
    req = Notifier(NtfyCfg(url))._request(data=b"x")
    assert req.full_url == url


@pytest.mark.parametrize("url", [
    "file:///etc/passwd",
    "ftp://ntfy.example.com/printer",
    "gopher://ntfy.example.com",
    "/printer",                             # no scheme at all
    "ntfy.example.com/printer",             # bare host, easy typo
])
def test_everything_else_is_refused(url):
    with pytest.raises(ValueError, match="http or https"):
        Notifier(NtfyCfg(url))._request(data=b"x")


def test_the_error_names_the_offending_url():
    # An operator reading this in a log needs to know which line of config.
    with pytest.raises(ValueError) as e:
        Notifier(NtfyCfg("file:///etc/passwd"))._request(data=b"x")
    assert "file" in str(e.value)
    assert "/etc/passwd" in str(e.value)


def test_request_kwargs_are_passed_through():
    req = Notifier(NtfyCfg("https://ntfy.example.com/p"))._request(
        data=b"body", method="PUT")
    assert req.get_method() == "PUT"
    assert req.data == b"body"
