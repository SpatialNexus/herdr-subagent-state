#!/bin/sh
set -eu

HERDR=${HERDR_BIN_PATH:-herdr}

if [ "${HERDR_ENV:-}" != "1" ] || [ -z "${HERDR_PANE_ID:-}" ]; then
  printf '%s\n' "herdr-subagent-state: no active Herdr pane; nothing to reset."
  exit 0
fi

STATE_DIR=${HERDR_SUBAGENT_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/herdr-subagent-state}
safe_pane=$(printf '%s' "$HERDR_PANE_ID" | tr -c 'A-Za-z0-9_.-' '_')
if ! command -v python3 >/dev/null 2>&1; then
  printf '%s\n' "herdr-subagent-state: python3 is required for reset-state" >&2
  exit 1
fi
seq=$(python3 -c 'import time; print(time.time_ns())')

python3 - "$STATE_DIR" "$safe_pane" "$seq" <<'PY'
import fcntl
import json
import os
import sys
from pathlib import Path

state_dir = Path(sys.argv[1])
safe_pane = sys.argv[2]
seq = sys.argv[3]
for agent in ("claude", "codex", "pi"):
    agent_state_dir = state_dir / agent / safe_pane
    agent_state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = agent_state_dir / "state.lock"
    state_path = agent_state_dir / "state.json"
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        tmp = agent_state_dir / f".state.{os.getpid()}.tmp"
        tmp.write_text(json.dumps({"seq": seq, "active": 0, "in_turn": False}) + "\n", encoding="utf-8")
        tmp.replace(state_path)
PY

for agent in claude codex pi; do
  "$HERDR" pane report-agent "$HERDR_PANE_ID" \
    --source "herdr-subagent-state.$agent" \
    --agent "$agent" \
    --state idle \
    --custom-status idle \
    --seq "$seq" >/dev/null 2>&1 || true
done

printf '%s\n' "herdr-subagent-state: reset plugin sources to idle for pane $HERDR_PANE_ID"
