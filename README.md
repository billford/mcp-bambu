# mcp-bambu

One project for everything Bambu: an MCP server, an always-on monitor daemon,
and media sync. Three entry points, one config, one set of credentials.

| entry point | run as | what it does |
|---|---|---|
| `bambu_mcp.server` | MCP (Claude Code) | status, files, print control, filament, maintenance, diagnosis |
| `bambu_mcp.monitor` | launchd, always on | MQTT watcher; alerts, event log, filament billing, maintenance clock |
| `bambu_mcp.sync` | launchd, hourly | pulls timelapses to the NAS |
| `bambu_mcp.export` | by hand | render + lint + record a model (see below) |

## Two findings that cost real time — do not re-derive them

1. **The printers' own `.log` files are encrypted.** Only Bambu support can
   read them. Shipping them anywhere is pointless; the live MQTT report stream
   is the only usable local fault source.
2. **MQTT (8883), FTPS (990) and the camera (6000) all work in CLOUD mode** on
   the P1S. LAN Only is *not* required — but the H2D will not display an access
   code outside LAN Only, which is the real reason to convert it.

## Configuration

`config.toml` holds printers, paths and ntfy. `creds.toml` (0600, gitignored)
holds access codes and the ntfy password. Adding a printer is one `[[printers]]`
block plus its access code, and it joins all three entry points automatically.

Alert routing lives in `alert_rules.toml`, re-read on every event so edits need
no restart. A missing or corrupt rules file **fails open** — everything alerts —
because on this fleet quiet has meant broken. Maintenance rules deliberately
fail *quiet*: a missed reminder is an inconvenience, a missed fault is not.

## The export wrapper

```sh
python -m bambu_mcp.export ufo.scad -o ufo_body.stl -D part=body --layer-height 0.2
```

Renders, lints and records job → source + parameters in one step. Use it
instead of calling `openscad` directly — the manifest entry is what makes a
later failure diagnosable, since the printer only ever knows a filename.

## Diagnosis

On `FAILED` or `PAUSE` the monitor classifies the failure and pushes a second
notification saying *why*. The machine's own fault reporting outranks anything
inferred: **if the printer raised an HMS code, that is the answer and the
geometry is not touched.** Only when no fault was reported does it re-lint the
source and locate the problem at the height the print stopped.

`bambu_repair` will then sweep the recorded parameters, render each candidate
with OpenSCAD and score it with `print-lint`, so a proposal is only ever
returned because it *measurably* beat the original. If nothing improves, that
is the answer — "this needs a shape change, not a number."

Both run on a background thread. A dozen OpenSCAD renders on paho's callback
thread would stall telemetry for minutes and trip the staleness alert.

## Gotchas

- **`mcp` is pinned `<2`.** 2.x removed the low-level `Server` decorator API
  this is written against.
- **The package must be `pip install -e .`'d into its venv.** It is registered
  as `python -m bambu_mcp.server`, and `-m` resolves from the *current working
  directory* — so it starts fine from the project dir and fails everywhere
  else, which is where Claude Code actually launches it. Worse, `claude mcp
  list` inherits the shell's cwd, so running it from the project directory
  reports a cheerful "Connected" for a server the session cannot start.
- **The P1S never decrements filament remaining.** `remain` is -1 on every
  slot, tagged or not. Hence `filament.py`, which bills each finished job from
  the slicer's own figures.
- **`subtask_name` is empty at FINISH.** The job name only appears during
  SLICING/PREPARE, so the monitor caches the last one it saw — without that,
  no finished print could ever be charged.
- **SD card filenames contain spaces and commas.** Parse FTP listings with
  `split(maxsplit=8)` and percent-encode URLs, or files silently vanish.
