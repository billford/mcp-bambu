"""Typed views over the printer's MQTT report payload.

The raw report is a large, sparsely-populated dict - the printer sends a full
dump on request and thin deltas after that. These models pull out the fields
worth surfacing and leave the rest alone.
"""

from dataclasses import dataclass, field

from . import filament

# gcode_state values seen in the wild
IDLE_STATES = {"IDLE", "FINISH", "FAILED"}


def hms_code(entry: dict) -> tuple[str, str]:
    """Rebuild a HMS fault code and its wiki URL.

    Bambu splits each fault across two 32-bit ints; the wiki keys on the
    four-group dotted form.
    """
    attr, code = entry.get("attr", 0), entry.get("code", 0)
    parts = (attr >> 16, attr & 0xFFFF, code >> 16, code & 0xFFFF)
    joined = "_".join(f"{p:04X}" for p in parts)
    return (f"HMS_{joined}",
            "https://wiki.bambulab.com/en/p1/troubleshooting/hmscode/"
            + joined.lower())


@dataclass
class AMSSlot:
    # "A1".."A4" for the first AMS, "B1".. for the second. NOT a bare number:
    # the H2D has two units that both number their trays 0-3, so "slot 1" named
    # two different spools and the display listed 1,2,3,4 twice.
    slot: str
    material: str = ""
    colour: str = ""
    remain: int = -1     # percent, -1 when the spool has no RFID tag


@dataclass
class PrinterStatus:
    printer: str
    state: str = "UNKNOWN"          # gcode_state
    job: str = ""                   # subtask_name
    percent: int = 0
    layer: int = 0
    total_layers: int = 0
    remaining_min: int = 0
    nozzle_temp: float = 0.0
    nozzle_target: float = 0.0
    bed_temp: float = 0.0
    bed_target: float = 0.0
    chamber_temp: float = 0.0
    fan_part: int = 0
    wifi: str = ""
    print_error: int = 0
    faults: list[dict] = field(default_factory=list)
    ams: list[AMSSlot] = field(default_factory=list)

    @property
    def busy(self) -> bool:
        return self.state not in IDLE_STATES

    @classmethod
    def from_report(cls, printer: str, p: dict) -> "PrinterStatus":
        s = cls(printer=printer)
        s.state = p.get("gcode_state", "UNKNOWN")
        s.job = p.get("subtask_name", "") or p.get("gcode_file", "")
        s.percent = int(p.get("mc_percent", 0) or 0)
        s.layer = int(p.get("layer_num", 0) or 0)
        s.total_layers = int(p.get("total_layer_num", 0) or 0)
        s.remaining_min = int(p.get("mc_remaining_time", 0) or 0)
        s.nozzle_temp = float(p.get("nozzle_temper", 0) or 0)
        s.nozzle_target = float(p.get("nozzle_target_temper", 0) or 0)
        s.bed_temp = float(p.get("bed_temper", 0) or 0)
        s.bed_target = float(p.get("bed_target_temper", 0) or 0)
        s.chamber_temp = float(p.get("chamber_temper", 0) or 0)
        s.fan_part = int(p.get("cooling_fan_speed", 0) or 0)
        s.wifi = p.get("wifi_signal", "")
        s.print_error = int(p.get("print_error", 0) or 0)

        for entry in p.get("hms", []) or []:
            code, url = hms_code(entry)
            s.faults.append({"code": code, "url": url})

        # Keyed by UNIT and tray, never tray alone - see AMSSlot.slot.
        for tray in filament.trays_from_report(p):
            remain = tray.get("remain", -1)
            s.ams.append(AMSSlot(
                slot=tray["_key"],
                material=tray.get("tray_type", "") or "",
                colour=tray.get("tray_color", "") or "",
                remain=int(remain) if remain is not None else -1,
            ))
        return s

    def summary(self) -> str:
        bits = [f"{self.printer}: {self.state}"]
        if self.busy and self.job:
            prog = f"{self.percent}%"
            if self.total_layers:
                prog += f", layer {self.layer}/{self.total_layers}"
            if self.remaining_min:
                prog += f", ~{self.remaining_min} min left"
            bits.append(f"{self.job} ({prog})")
        bits.append(f"nozzle {self.nozzle_temp:.0f}/{self.nozzle_target:.0f}C, "
                    f"bed {self.bed_temp:.0f}/{self.bed_target:.0f}C")
        if self.faults:
            bits.append("FAULTS: " + ", ".join(f["code"] for f in self.faults))
        return " | ".join(bits)
