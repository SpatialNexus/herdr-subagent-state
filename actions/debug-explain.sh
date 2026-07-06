#!/bin/sh
set -eu

HERDR=${HERDR_BIN_PATH:-herdr}

if [ "${HERDR_ENV:-}" != "1" ] || [ -z "${HERDR_PANE_ID:-}" ]; then
  printf '%s\n' "herdr-subagent-state: no active Herdr pane; nothing to explain."
  exit 0
fi

exec "$HERDR" agent explain "$HERDR_PANE_ID"
