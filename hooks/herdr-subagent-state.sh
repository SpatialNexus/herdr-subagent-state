#!/bin/sh
# Native Claude/Codex lifecycle hook for Herdr sub-agent state. Agent hook
# execution must never fail or block the agent, so every path exits 0.

if [ "${HERDR_ENV:-}" != "1" ] || [ -z "${HERDR_BIN_PATH:-}" ] || [ -z "${HERDR_PANE_ID:-}" ]; then
  exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
  exit 0
fi

payload_file=$(mktemp "${TMPDIR:-/tmp}/herdr-subagent-state.XXXXXX") || exit 0
chmod 600 "$payload_file" 2>/dev/null || true
trap 'rm -f "$payload_file"' EXIT HUP INT TERM
# Read at most one byte beyond the parser limit so oversized hook payloads
# cannot fill the temp directory before Python rejects them.
dd bs=1048577 count=1 of="$payload_file" 2>/dev/null || true

python3 - "$payload_file" <<'PY' >/dev/null 2>&1 || true
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

AGENT_NAMES = {
    "claude": "Claude Code",
    "codex": "Codex",
}


def safe_piece(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value or "unknown")[:120]


def state_path(agent, pane):
    override = os.environ.get("HERDR_SUBAGENT_STATE_DIR")
    if override:
        base = Path(override)
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")) / "herdr-subagent-state"
    path = base / safe_piece(agent) / safe_piece(pane) / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def lock_path(path):
    return path.with_name("state.lock")


def load_state(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"seq": int(data.get("seq", 0)), "active": max(0, int(data.get("active", 0))), "in_turn": bool(data.get("in_turn", False))}
    except Exception:
        pass
    return {"seq": 0, "active": 0, "in_turn": False}


def save_state(path, state):
    tmp = path.with_name(".state.tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(path)


def event_name(payload):
    for key in ("hook_event_name", "event", "event_name", "type"):
        value = payload.get(key)
        if isinstance(value, str):
            return value
    return ""


def report(args, timeout=1.0):
    try:
        subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    except Exception:
        pass


try:
    payload_path = Path(sys.argv[1])
    # Keep hook payloads out of process argv/environ and cap parsing work. A
    # large/malformed payload simply suppresses this optional state report.
    raw_payload = payload_path.read_text(encoding="utf-8", errors="replace")[: 1024 * 1024 + 1]
    if len(raw_payload) > 1024 * 1024:
        sys.exit(0)
    payload = json.loads(raw_payload or "{}")
except Exception:
    sys.exit(0)
if not isinstance(payload, dict):
    sys.exit(0)

agent = os.environ.get("HERDR_SUBAGENT_AGENT") or "claude"
if agent not in AGENT_NAMES:
    agent = "codex" if "codex" in " ".join(sys.argv).lower() else "claude"
pane = os.environ.get("HERDR_PANE_ID")
bin_path = os.environ.get("HERDR_BIN_PATH")
if not pane or not bin_path:
    sys.exit(0)

source = f"herdr-subagent-state.{agent}"
display = AGENT_NAMES[agent]
path = state_path(agent, pane)
event = event_name(payload)
stop_hook_active = bool(payload.get("stop_hook_active") or payload.get("stopHookActive"))

with open(lock_path(path), "a+", encoding="utf-8") as lock_file:
    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
    state = load_state(path)
    next_state = None
    status = None
    if event == "SessionStart":
        state["in_turn"] = True
        next_state, status = "working", "starting"
    elif event == "PreToolUse":
        state["in_turn"] = True
        next_state, status = "working", "running tools"
    elif event == "SubagentStart":
        state["in_turn"] = True
        state["active"] = max(0, state.get("active", 0)) + 1
        next_state, status = "working", "sub-agent running"
    elif event == "SubagentStop":
        state["active"] = max(0, state.get("active", 0) - 1)
        next_state, status = "working", "resuming"
    elif event == "Stop":
        if stop_hook_active or state.get("active", 0) > 0:
            next_state, status = "working", "continuing"
        else:
            state["in_turn"] = False
            next_state, status = "blocked", "awaiting input"
    elif event in ("SessionEnd", "SessionStop", "Shutdown"):
        state["active"] = 0
        state["in_turn"] = False
        next_state, status = "idle", "idle"
    else:
        sys.exit(0)

    state["seq"] = max(0, int(state.get("seq", 0))) + 1
    seq = state["seq"]
    save_state(path, state)

# Identity is pane-label.sh's job; this hook reports STATE only (see claude-agents patches/).
report([bin_path, "pane", "report-metadata", pane, "--source", f"{source}.metadata", "--agent", agent, "--applies-to-source", source, "--state-label", "working=active", "--state-label", "blocked=awaiting input"])
report([bin_path, "pane", "report-agent", pane, "--source", source, "--agent", agent, "--state", next_state, "--custom-status", status, "--seq", str(seq)])
PY

exit 0
