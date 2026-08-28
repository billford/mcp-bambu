"""Configuration for the Bambu stack (MCP server, monitor daemon, media sync).

One config.toml and one creds.toml drive all three, so a printer added once is
picked up everywhere.

Access codes live in creds.toml (0600, gitignored) and never in config.toml.
"""

from dataclasses import dataclass, field
from pathlib import Path

try:
    import tomllib
except ImportError:                                  # pragma: no cover
    import tomli as tomllib

HERE = Path(__file__).parent.parent


@dataclass
class PrinterSpec:
    """One printer on the LAN."""
    name: str
    host: str
    serial: str
    access_code: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.access_code)


@dataclass
class NtfyConfig:
    server: str = ""
    topic: str = ""
    enabled: bool = False
    user: str = ""
    password: str = ""

    @property
    def url(self) -> str:
        return f"{self.server.rstrip('/')}/{self.topic}"


@dataclass
class MonitorConfig:
    stale_after_seconds: int = 900
    rules_file: str = "alert_rules.toml"


@dataclass
class BambuConfig:
    printers: dict[str, PrinterSpec] = field(default_factory=dict)
    default_printer: str = ""
    nas: str = ""
    state_dir: str = ""
    queue: str = ""
    allow_control: bool = True
    allow_start_print: bool = True
    log_level: str = "INFO"
    # Job names are the one thing in the published payload that could identify
    # what you are making. Everything else is already anonymous.
    redact_jobs: bool = False
    ntfy: NtfyConfig = field(default_factory=NtfyConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    _root: Path = HERE

    # ----------------------------------------------------------- accessors

    def get(self, name: str | None) -> PrinterSpec:
        """Resolve a printer name, falling back to the default."""
        key = name or self.default_printer
        if not key:
            raise KeyError("no printer specified and no default configured")
        if key not in self.printers:
            known = ", ".join(sorted(self.printers)) or "none"
            raise KeyError(f"unknown printer {key!r} (known: {known})")
        spec = self.printers[key]
        if not spec.configured:
            raise KeyError(f"{key} has no access code - add it to creds.toml")
        return spec

    def ready(self) -> list[PrinterSpec]:
        """Every printer that actually has credentials."""
        return [p for p in self.printers.values() if p.configured]

    def nas_path(self, *parts) -> Path:
        return Path(self.nas).expanduser().joinpath(*parts)

    def queue_path(self) -> Path:
        """Drop box of sliced files to mirror onto the printers."""
        return Path(self.queue).expanduser()

    @property
    def maintenance_path(self) -> Path:
        return self._root / "maintenance.toml"

    @property
    def rules_path(self) -> Path:
        p = Path(self.monitor.rules_file).expanduser()
        return p if p.is_absolute() else self._root / p


def load_config(config_path: Path | None = None) -> BambuConfig:
    cfg = BambuConfig()

    if config_path is None:
        config_path = HERE / "config.toml"
    if not config_path.exists():
        return cfg
    cfg._root = config_path.parent   # pylint: disable=protected-access

    with open(config_path, "rb") as f:
        data = tomllib.load(f)

    server = data.get("server", {})
    cfg.default_printer = server.get("default_printer", "")
    cfg.allow_control = server.get("allow_control", True)
    cfg.allow_start_print = server.get("allow_start_print", True)
    cfg.log_level = server.get("log_level", "INFO")

    paths = data.get("paths", {})
    cfg.nas = paths.get("nas", "")
    cfg.state_dir = paths.get("state", "")
    cfg.queue = paths.get("queue", "")

    cfg.redact_jobs = data.get("publish", {}).get("redact_jobs", False)

    mon = data.get("monitor", {})
    cfg.monitor = MonitorConfig(
        stale_after_seconds=mon.get("stale_after_seconds", 900),
        rules_file=mon.get("rules_file", "alert_rules.toml"),
    )

    creds_path = Path(server.get("creds_file", "creds.toml")).expanduser()
    if not creds_path.is_absolute():
        creds_path = cfg._root / creds_path  # pylint: disable=protected-access
    creds = {}
    if creds_path.exists():
        with open(creds_path, "rb") as f:
            creds = tomllib.load(f)

    n = data.get("ntfy", {})
    nc = creds.get("ntfy", {})
    cfg.ntfy = NtfyConfig(
        server=n.get("server", ""),
        topic=n.get("topic", ""),
        enabled=n.get("enabled", False),
        user=nc.get("user", ""),
        password=nc.get("password", ""),
    )

    for entry in data.get("printers", []):
        name = entry["name"]
        cfg.printers[name] = PrinterSpec(
            name=name,
            host=entry["host"],
            serial=entry["serial"],
            access_code=creds.get(name, {}).get("access_code", ""),
        )

    if not cfg.default_printer and cfg.printers:
        ready = cfg.ready()
        cfg.default_printer = (ready[0].name if ready
                               else next(iter(cfg.printers)))

    return cfg


def setup_logging(cfg, fmt: str | None = None) -> None:
    """Stderr logging at the level config asked for.

    Shared because all three entry points - monitor, sync, push - want the
    identical handler, and three copies drifting apart is how one of them
    quietly stops honouring log_level.
    """
    import logging
    import sys
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format=fmt or "%(asctime)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stderr)],
    )
