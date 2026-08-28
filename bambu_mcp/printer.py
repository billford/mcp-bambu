"""Talk to a Bambu printer over its local interfaces.

Two transports, both local and both usable while the printer is still bound to
Bambu's cloud - LAN Only mode is not required:

  * MQTT over TLS on 8883 - state reports and control commands
  * FTPS (implicit TLS) on 990 - the SD card

FTP is driven through the curl binary rather than a Python FTPS library: the
printer uses implicit TLS with a self-signed certificate and does not support
REST, which trips up most libraries. curl handles it, and this mirrors the
CLI-over-bindings approach used in sdr-mcp's hardware.py.
"""

import json
import logging
import shlex
import ssl
import subprocess
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt

from .config import PrinterSpec

logger = logging.getLogger(__name__)

MQTT_PORT = 8883
FTPS_PORT = 990
FTP_USER = "bblp"


class PrinterError(Exception):
    """Any failure talking to the printer."""


class BambuPrinter:
    def __init__(self, spec: PrinterSpec):
        self.spec = spec
        self._seq = 0

    # ------------------------------------------------------------------ mqtt

    def _client(self, client_id: str) -> mqtt.Client:
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        c.username_pw_set(FTP_USER, self.spec.access_code)
        c.tls_set(cert_reqs=ssl.CERT_NONE)   # self-signed, pinned by the LAN
        c.tls_insecure_set(True)
        return c

    def _next_seq(self) -> str:
        self._seq += 1
        return str(self._seq)

    def get_report(self, timeout: float = 12.0) -> dict:
        """Ask for a full state dump and return the merged `print` object."""
        merged: dict = {}
        done = threading.Event()
        topic_report = f"device/{self.spec.serial}/report"
        topic_request = f"device/{self.spec.serial}/request"

        def on_connect(client, _u, _f, rc, _p=None):
            if rc != 0:
                done.set()
                return
            client.subscribe(topic_report)
            client.publish(topic_request, json.dumps(
                {"pushing": {"sequence_id": self._next_seq(),
                             "command": "pushall"}}))

        def on_message(_c, _u, msg):
            try:
                payload = json.loads(msg.payload)
            except json.JSONDecodeError:
                return
            block = payload.get("print")
            if isinstance(block, dict):
                merged.update(block)
                # the full dump carries these; deltas usually do not
                if "gcode_state" in merged and "nozzle_temper" in merged:
                    done.set()

        c = self._client(f"mcp-status-{int(time.time())}")
        c.on_connect, c.on_message = on_connect, on_message
        try:
            c.connect(self.spec.host, MQTT_PORT, keepalive=30)
        except OSError as e:
            raise PrinterError(
                f"cannot reach {self.spec.name} at {self.spec.host}: {e}") from e

        c.loop_start()
        got = done.wait(timeout)
        c.loop_stop()
        c.disconnect()

        if not merged:
            raise PrinterError(
                f"{self.spec.name} did not report within {timeout:g}s "
                "(printer asleep, or wrong access code)")
        if not got:
            logger.warning("%s: partial report", self.spec.name)
        return merged

    def send(self, payload: dict, settle: float = 1.5) -> None:
        """Publish a command. The printer does not ack, so we let it settle."""
        c = self._client(f"mcp-cmd-{int(time.time())}")
        published = threading.Event()

        def on_connect(client, _u, _f, rc, _p=None):
            if rc != 0:
                published.set()
                return
            client.publish(f"device/{self.spec.serial}/request",
                           json.dumps(payload))
            published.set()

        c.on_connect = on_connect
        try:
            c.connect(self.spec.host, MQTT_PORT, keepalive=30)
        except OSError as e:
            raise PrinterError(f"cannot reach {self.spec.name}: {e}") from e
        c.loop_start()
        published.wait(10)
        time.sleep(settle)
        c.loop_stop()
        c.disconnect()

    # --------------------------------------------------------------- control

    def _print_cmd(self, command: str) -> dict:
        return {"print": {"sequence_id": self._next_seq(), "command": command}}

    def pause(self):
        self.send(self._print_cmd("pause"))

    def resume(self):
        self.send(self._print_cmd("resume"))

    def stop(self):
        self.send(self._print_cmd("stop"))

    def set_light(self, on: bool):
        self.send({"system": {"sequence_id": self._next_seq(),
                              "command": "ledctrl",
                              "led_node": "chamber_light",
                              "led_mode": "on" if on else "off",
                              "led_on_time": 500, "led_off_time": 500,
                              "loop_times": 0, "interval_time": 0}})

    def start_print(self, filename: str, *, plate: int = 1,
                    use_ams: bool = True, bed_leveling: bool = True,
                    flow_cali: bool = False, timelapse: bool = True):
        """Start a .3mf already present on the SD card."""
        name = filename.lstrip("/")
        self.send({"print": {
            "sequence_id": self._next_seq(),
            "command": "project_file",
            "param": f"Metadata/plate_{plate}.gcode",
            "subtask_name": Path(name).stem,
            "url": f"file:///sdcard/{name}",
            "bed_type": "auto",
            "timelapse": timelapse,
            "bed_leveling": bed_leveling,
            "flow_cali": flow_cali,
            "vibration_cali": True,
            "layer_inspect": False,
            "use_ams": use_ams,
            "profile_id": "0", "project_id": "0",
            "subtask_id": "0", "task_id": "0",
        }}, settle=3.0)

    # ------------------------------------------------------------------- ftp

    def _curl(self, args: list[str], timeout: int) -> subprocess.CompletedProcess:
        cmd = ["curl", "-s", "-k", "--ftp-pasv", "--connect-timeout", "15",
               "--max-time", str(timeout),
               "-u", f"{FTP_USER}:{self.spec.access_code}"] + args
        try:
            return subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout + 30, check=False)
        except subprocess.TimeoutExpired as e:
            raise PrinterError(
                f"ftp timeout: {shlex.join(cmd[:6])}...") from e

    def _url(self, path: str) -> str:
        # Percent-encode: filenames on the SD card routinely contain spaces
        # and commas ("0.2mm layer, 2 walls, 10% infill.3mf"), and curl will
        # otherwise report the file as missing.
        from urllib.parse import quote
        return (f"ftps://{self.spec.host}:{FTPS_PORT}/"
                f"{quote(path.lstrip('/'), safe='/')}")

    def list_dir(self, path: str = "/") -> list[dict]:
        r = self._curl([self._url(path if path.endswith("/") else path + "/")], 60)
        if r.returncode != 0:
            raise PrinterError(f"cannot list {path!r}: {r.stderr.strip()}")
        out = []
        for line in r.stdout.splitlines():
            # Unix LIST: perms links owner group size month day time name
            # Split on the first 8 fields ONLY - filenames contain spaces, and
            # taking the last token silently truncates every multi-word name.
            parts = line.split(maxsplit=8)
            if len(parts) < 9:
                continue
            out.append({"name": parts[8].rstrip("\r"),
                        "size": int(parts[4]) if parts[4].isdigit() else 0,
                        "dir": line.startswith("d")})
        return out

    def upload(self, local: Path, remote_name: str | None = None) -> str:
        local = Path(local).expanduser()
        if not local.is_file():
            raise PrinterError(f"no such file: {local}")
        name = remote_name or local.name
        r = self._curl(["-T", str(local), self._url(name)], 900)
        if r.returncode != 0:
            raise PrinterError(f"upload failed: {r.stderr.strip()}")
        return name

    def download_bytes(self, remote: str) -> bytes:
        """Fetch a file straight into memory - used for small .3mf metadata."""
        r = subprocess.run(
            ["curl", "-s", "-k", "--ftp-pasv", "--connect-timeout", "15",
             "--max-time", "300", "-u", f"{FTP_USER}:{self.spec.access_code}",
             self._url(remote)],
            capture_output=True, timeout=340, check=False)
        if r.returncode != 0 or not r.stdout:
            raise PrinterError(f"download failed: {remote}")
        return r.stdout

    def download(self, remote: str, local: Path) -> Path:
        local = Path(local).expanduser()
        local.parent.mkdir(parents=True, exist_ok=True)
        part = local.with_suffix(local.suffix + ".part")
        r = self._curl([self._url(remote), "-o", str(part)], 1800)
        if r.returncode != 0 or not part.exists():
            part.unlink(missing_ok=True)
            raise PrinterError(f"download failed: {r.stderr.strip()}")
        part.rename(local)
        return local
