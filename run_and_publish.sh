#!/bin/bash
# Exports the fleet state and republishes the static dashboard.
#
# Neither step runs under `set -e`: both failures are ones the Python side
# cannot report on its own, so their exit codes are caught here and turned into
# notifications. Without this a broken pipeline looks exactly like a calm
# workshop - Cloudflare just keeps serving whatever was published last, and on
# this fleet quiet has meant broken more than once.
#
# The page defends itself too: it stamps every payload and renders its own age
# in the browser, because a JSON file cannot know how long it has been sitting
# there. Belt and braces, deliberately - this script catches the failure fast,
# the page catches it even if this script never runs again.
set -uo pipefail

# Unchecked, a failed cd runs the venv path from the wrong directory: the
# export fails to launch AND so does the alert about it, which is silence twice
# over.
cd "$(dirname "$0")" || { echo "cannot cd to script directory" >&2; exit 1; }

PY=${PY:-./.venv/bin/python}
PROJECT=${CF_PAGES_PROJECT:-printer-dashboard}

LOG=$(mktemp)
trap 'rm -f "$LOG"' EXIT

# $1 = human label, rest = command
run_step() {
  local label="$1"; shift
  if "$@" 2>&1 | tee "$LOG"; then
    return 0
  fi
  local detail
  detail=$(tail -n 3 "$LOG" | tr '\n' ' ')
  "$PY" -m bambu_mcp.publish step-failed "$label" "${detail:-exited non-zero.}"
  exit 1
}

run_step "Fleet export" "$PY" -m bambu_mcp.publish

# The deploy is guarded for the same reason as the export: an expired wrangler
# token or a network blip would otherwise leave the site serving the previous
# build indefinitely, with the failure visible only in a log nobody reads.
run_step "Dashboard deploy" npx --yes wrangler pages deploy site \
  --project-name "$PROJECT" --branch main --commit-dirty=true
