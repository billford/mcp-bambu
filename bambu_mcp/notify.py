"""ntfy delivery and the data-driven alert rules.

Two lessons from the rest of the fleet are baked in here:

  * A non-2xx response is a FAILURE, loudly. ntfy rate-limiting once returned
    429s that were logged as successes, so dropped alerts read as delivered.
  * A broken rules file fails OPEN - everything still alerts. Silence is the
    dangerous failure mode, not noise.
"""

import base64
import pathlib
import logging
import urllib.error
import urllib.parse
import urllib.request

try:
    import tomllib
except ImportError:                                  # pragma: no cover
    import tomli as tomllib

logger = logging.getLogger(__name__)

VALID_PRIORITIES = {"min", "low", "default", "high", "urgent", "mute"}


class Rules:
    """Alert routing, re-read from disk on every lookup."""

    def __init__(self, path):
        self.path = path

    def _load(self) -> dict:
        try:
            with open(self.path, "rb") as f:
                return tomllib.load(f)
        except FileNotFoundError:
            return {}
        except (tomllib.TOMLDecodeError, OSError) as e:
            # Fail open: a broken rules file must not silence the monitor.
            logger.error("alert rules unreadable (%s) - defaulting to alerting "
                         "on everything: %s", self.path, e)
            return {}

    def for_hms(self, code: str) -> tuple[str, str]:
        """Return (priority, note) for an HMS code."""
        data = self._load()
        default = data.get("defaults", {}).get("hms", "high")
        best = None
        for rule in data.get("hms_rules", []):
            prefix = rule.get("prefix", "")
            if prefix and code.startswith(prefix):
                # longest prefix wins, so specific beats general
                if best is None or len(prefix) > len(best.get("prefix", "")):
                    best = rule
        if best is None:
            return default, ""
        priority = best.get("priority", default)
        if priority not in VALID_PRIORITIES:
            logger.warning("rule for %s has invalid priority %r - using %s",
                           prefix, priority, default)
            priority = default
        return priority, best.get("note", "")

    def for_kind(self, kind: str, fallback: str = "default") -> str:
        return self._load().get("defaults", {}).get(kind, fallback)


class Notifier:
    # urlopen will happily honour file:// and custom schemes. The ntfy
    # URL comes out of config.toml, so pin it to real HTTP here rather
    # than trusting whatever the file said.
    ALLOWED_SCHEMES = ("http", "https")

    def __init__(self, cfg):
        self.cfg = cfg

    def _request(self, **kw) -> urllib.request.Request:
        url = self.cfg.url
        scheme = urllib.parse.urlparse(url).scheme.lower()
        if scheme not in self.ALLOWED_SCHEMES:
            raise ValueError(
                f"ntfy server must be http or https, "
                f"got {scheme or 'no'} scheme: {url!r}")
        return urllib.request.Request(url, **kw)

    def send_file(self, title: str, body: str, path, priority: str = "default",
                  tags: str = "") -> bool:
        """Send a notification with an image attached.

        ntfy takes the file as the request body and the text in a header, which
        is the opposite of send(). Worth the extra method: a completion alert
        that carries a picture of the plate is the difference between "the
        printer says it finished" and knowing that it did.
        """
        if priority == "mute" or not self.cfg.enabled:
            logger.info("[not sent] %s: %s", title, body)
            return True
        try:
            data = pathlib.Path(path).read_bytes()
        except OSError as e:
            logger.warning("attachment unreadable (%s): %s", path, e)
            return self.send(title, body, priority, tags)

        req = self._request(data=data, method="PUT")
        req.add_header("Title", title)
        req.add_header("Message", body.replace("\n", " "))
        req.add_header("Filename", pathlib.Path(path).name)
        req.add_header("Priority", priority)
        if tags:
            req.add_header("Tags", tags)
        if self.cfg.user:
            token = base64.b64encode(
                f"{self.cfg.user}:{self.cfg.password}".encode()).decode()
            req.add_header("Authorization", f"Basic {token}")
        try:
            # nosec B310 - req comes from _request(), which pins the
            # scheme to http/https. bandit cannot see that guard.
            with urllib.request.urlopen(req, timeout=60) as r:  # nosec B310
                if r.status // 100 != 2:
                    logger.error("NTFY DELIVERY FAILED status=%s title=%r",
                                 r.status, title)
                    return False
                return True
        except Exception as e:
            logger.error("NTFY DELIVERY FAILED %s: %s", type(e).__name__, e)
        return False

    def send(self, title: str, body: str, priority: str = "default",
             tags: str = "") -> bool:
        if priority == "mute":
            logger.info("muted by rule: %s", title)
            return True
        if not self.cfg.enabled:
            logger.info("[ntfy disabled] %s: %s", title, body)
            return True

        req = self._request(data=body.encode())
        req.add_header("Title", title)
        req.add_header("Priority", priority)
        if tags:
            req.add_header("Tags", tags)
        if self.cfg.user:
            token = base64.b64encode(
                f"{self.cfg.user}:{self.cfg.password}".encode()).decode()
            req.add_header("Authorization", f"Basic {token}")

        try:
            # nosec B310 - req comes from _request(), which pins the
            # scheme to http/https. bandit cannot see that guard.
            with urllib.request.urlopen(req, timeout=15) as r:  # nosec B310
                if r.status // 100 != 2:
                    logger.error("NTFY DELIVERY FAILED status=%s title=%r",
                                 r.status, title)
                    return False
                return True
        except urllib.error.HTTPError as e:
            logger.error("NTFY DELIVERY FAILED status=%s title=%r", e.code, title)
        except Exception as e:                       # pragma: no cover
            logger.error("NTFY DELIVERY FAILED %s: %s", type(e).__name__, e)
        return False
