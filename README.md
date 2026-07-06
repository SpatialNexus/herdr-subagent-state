# Herdr Sub-Agent State Bridge

This plugin installs native Claude Code, Codex, and Pi hooks that report a
plugin-owned Herdr state source while tools or delegated sub-agents are active.
It does not alter prompts, model choice, or agent behavior.

## Install

From a linked plugin directory:

```sh
herdr plugin link plugins/herdr-subagent-state
herdr plugin action invoke install --plugin herdr-subagent-state
```

The installer uses `HERDR_BIN_PATH` at runtime through the installed hooks. It
uses Python stdlib for config patching and does not require `jq`. Python 3.11+
is recommended; if Codex already has a non-empty `config.toml`, install fails
closed on older Python versions because they cannot validate TOML with stdlib.

Installed locations:

- Claude Code: `$CLAUDE_CONFIG_DIR/hooks/herdr-subagent-state.sh` or `~/.claude/hooks/herdr-subagent-state.sh`, with `settings.json` updated.
- Codex: `$CODEX_HOME/hooks/herdr-subagent-state.sh` or `~/.codex/hooks/herdr-subagent-state.sh`, with `hooks.json` updated and top-level `[features] hooks = true` ensured in `config.toml`.
- Pi: `$PI_CODING_AGENT_DIR/extensions/herdr-subagent-state.ts` or `~/.pi/agent/extensions/herdr-subagent-state.ts`.

After installing or updating Codex hooks, open Codex and run `/hooks` to trust
or retrust the hook hash.

Uninstall with:

```sh
herdr plugin action invoke uninstall --plugin herdr-subagent-state
```

Uninstall removes only this plugin's hook entries and copied hook files. It
leaves unrelated config and Codex `config.toml` feature settings intact.

## Behavior

The shell hooks no-op unless `HERDR_ENV=1`, `HERDR_BIN_PATH`, and
`HERDR_PANE_ID` are present. Hook failures and malformed payloads exit 0 so the
agent is never blocked.

Claude and Codex report through plugin-specific sources:

- `herdr-subagent-state.claude`
- `herdr-subagent-state.codex`

Pi reports through `herdr-subagent-state.pi`. Pi already has an official Herdr
lifecycle integration; this plugin is enhancement-only there. Set
`HERDR_SUBAGENT_STATE_METADATA_ONLY=1` for Pi if the official integration is the
authoritative state source and you only want metadata registration.

State mapping is conservative: tool and sub-agent starts report `working`,
sub-agent stops report `working`/`resuming`, and parent `Stop` reports
`blocked` only when no plugin-tracked work is active.

## Actions

- `debug-explain` runs `herdr agent explain $HERDR_PANE_ID` when inside Herdr.
- `reset-state` reports each plugin lifecycle source as `idle` using current CLI
  syntax: `herdr pane report-agent <pane_id> --source ... --agent ... --state ...`.
  It requires Python 3 so it can lock and reseed the plugin state cache safely.

For troubleshooting, inspect `herdr agent explain <pane>` and look for the
plugin source plus any `screen_detection_skip_reason`. If another integration is
already authoritative, prefer that source and use this plugin as metadata or a
Claude/Codex bridge.

## Limitations

- Linux and macOS only. Windows would need PowerShell command wrappers and is
  intentionally not installed by this package.
- The hook state cache is local to the machine under
  `${XDG_STATE_HOME:-~/.local/state}/herdr-subagent-state` unless
  `HERDR_SUBAGENT_STATE_DIR` is set.
