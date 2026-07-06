#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PLUGIN_ROOT=${HERDR_PLUGIN_ROOT:-$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)}

if ! command -v python3 >/dev/null 2>&1; then
  printf '%s\n' "herdr-subagent-state: python3 is required for uninstall" >&2
  exit 1
fi

exec python3 "$PLUGIN_ROOT/install/config_patch.py" uninstall --plugin-root "$PLUGIN_ROOT"
