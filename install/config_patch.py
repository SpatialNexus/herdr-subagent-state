#!/usr/bin/env python3
"""Install/uninstall helpers for the Herdr sub-agent state plugin.

This script intentionally uses only the Python standard library so plugin
actions do not require jq or extra packages. JSON configuration is parsed and
type-checked before mutation; malformed or unsupported shapes fail closed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: keep install usable, but less strict.
    tomllib = None
if os.environ.get("HERDR_SUBAGENT_DISABLE_TOMLLIB_FOR_TEST") == "1":
    tomllib = None


PLUGIN_ID = "herdr-subagent-state"
SHELL_HOOK = "herdr-subagent-state.sh"
PI_EXTENSION = "herdr-subagent-state.ts"
HOOK_EVENTS = ["SessionStart", "PreToolUse", "SubagentStart", "SubagentStop", "Stop"]


def eprint(message: str) -> None:
    print(message, file=sys.stderr)


def load_json_object(path: Path, description: str) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{description} at {path} is malformed JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{description} at {path} must be a JSON object")
    return data


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def ensure_hooks_object(root: dict, path: Path, description: str) -> dict:
    hooks = root.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"hooks in {description} at {path} must be a JSON object")
    return hooks


def hook_command(target_hook: Path, agent: str) -> str:
    # Native Claude/Codex hook configs store a shell command string. Keep it
    # simple and quote only single quotes for POSIX sh parsing.
    quoted = str(target_hook).replace("'", "'\\''")
    return f"HERDR_SUBAGENT_AGENT={agent} '{quoted}'"


def ensure_command_hook(hooks: dict, event: str, command: str) -> None:
    entries = hooks.setdefault(event, [])
    if not isinstance(entries, list):
        raise ValueError(f"hook entries for {event} must be an array")
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        nested = entry.get("hooks")
        if isinstance(nested, list):
            for hook in nested:
                if isinstance(hook, dict) and hook.get("type") == "command" and hook.get("command") == command:
                    return
    entries.append(
        {
            "matcher": "*",
            "hooks": [
                {
                    "type": "command",
                    "command": command,
                    "timeout": 5,
                    "statusMessage": "Updating Herdr sub-agent state",
                }
            ],
        }
    )


def remove_command_hook(hooks: dict, event: str, command: str) -> None:
    entries = hooks.get(event)
    if entries is None:
        return
    if not isinstance(entries, list):
        raise ValueError(f"hook entries for {event} must be an array")
    kept_entries = []
    for entry in entries:
        if not isinstance(entry, dict):
            kept_entries.append(entry)
            continue
        nested = entry.get("hooks")
        if not isinstance(nested, list):
            kept_entries.append(entry)
            continue
        kept_hooks = [
            hook
            for hook in nested
            if not (isinstance(hook, dict) and hook.get("type") == "command" and hook.get("command") == command)
        ]
        if kept_hooks:
            new_entry = dict(entry)
            new_entry["hooks"] = kept_hooks
            kept_entries.append(new_entry)
    if kept_entries:
        hooks[event] = kept_entries
    else:
        hooks.pop(event, None)


def patch_hook_json(path: Path, command: str, install: bool, description: str) -> None:
    root = load_json_object(path, description)
    hooks = ensure_hooks_object(root, path, description)
    for event in HOOK_EVENTS:
        if install:
            ensure_command_hook(hooks, event, command)
        else:
            remove_command_hook(hooks, event, command)
    if not hooks:
        root.pop("hooks", None)
    write_json(path, root)


def validate_hook_json(path: Path, description: str) -> None:
    root = load_json_object(path, description)
    hooks = ensure_hooks_object(root, path, description)
    for event, entries in hooks.items():
        if not isinstance(event, str):
            raise ValueError(f"hook event names in {description} at {path} must be strings")
        if not isinstance(entries, list):
            raise ValueError(f"hook entries for {event} must be an array")


def table_header(line: str) -> str | None:
    stripped = line.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        return stripped
    return None


def is_toml_key(line: str, key: str) -> bool:
    stripped = line.strip()
    return stripped.startswith(f"{key} ") or stripped.startswith(f"{key}=")


def codex_config_with_hooks(content: str) -> str:
    lines = content.splitlines()
    trailing_newline = content.endswith("\n")
    in_features = False
    features_index: int | None = None
    hooks_index: int | None = None
    deprecated_indexes: list[int] = []
    for index, line in enumerate(lines):
        header = table_header(line)
        if header is not None:
            in_features = header == "[features]"
            if in_features and features_index is None:
                features_index = index
            continue
        if not in_features:
            continue
        if is_toml_key(line, "codex_hooks"):
            deprecated_indexes.append(index)
        elif is_toml_key(line, "hooks"):
            hooks_index = index
    if hooks_index is not None:
        lines[hooks_index] = "hooks = true"
    for index in reversed(deprecated_indexes):
        lines.pop(index)
        if hooks_index is not None and index < hooks_index:
            hooks_index -= 1
    if hooks_index is None:
        if features_index is not None:
            lines.insert(features_index + 1, "hooks = true")
            result = "\n".join(lines)
            return result + ("\n" if trailing_newline or result else "")
        result = content.rstrip("\n")
        if result:
            result += "\n\n"
        result += "[features]\nhooks = true\n"
        return result
    result = "\n".join(lines)
    return result + ("\n" if trailing_newline or result else "")


def ensure_codex_config(path: Path) -> None:
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    next_content = codex_config_with_hooks(content)
    if next_content != content:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(next_content, encoding="utf-8")
        tmp.replace(path)


def plan_codex_config(path: Path) -> tuple[str, str]:
    content = path.read_text(encoding="utf-8") if path.exists() else ""
    if content.strip() and tomllib is None:
        raise ValueError(
            f"Codex config at {path} is non-empty but this Python cannot validate TOML; use Python 3.11+"
        )
    if tomllib is not None and content.strip():
        try:
            tomllib.loads(content)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"Codex config at {path} is malformed TOML: {exc}") from exc
    return content, codex_config_with_hooks(content)


def preflight_config_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.preflight")
    tmp.write_text(content, encoding="utf-8")
    tmp.unlink()


def write_planned_config(path: Path, old_content: str, next_content: str) -> None:
    if next_content == old_content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(next_content, encoding="utf-8")
    tmp.replace(path)


def copy_executable(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    mode = dst.stat().st_mode
    dst.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def maybe_root(env_name: str, default: Path, binary: str | None = None) -> Path | None:
    env_value = os.environ.get(env_name)
    if env_value:
        return Path(env_value).expanduser()
    if default.exists():
        return default
    if binary and shutil.which(binary):
        return default
    return None


def install(root: Path) -> int:
    hooks_src = root / "hooks" / SHELL_HOOK
    pi_src = root / "hooks" / PI_EXTENSION
    home = Path.home()
    installed: list[str] = []
    skipped: list[str] = []

    claude_root = maybe_root("CLAUDE_CONFIG_DIR", home / ".claude", "claude")
    codex_root = maybe_root("CODEX_HOME", home / ".codex", "codex")
    pi_root = maybe_root("PI_CODING_AGENT_DIR", home / ".pi" / "agent", "pi")
    codex_config_plan: tuple[str, str] | None = None

    # Preflight config shapes before copying executable hooks so malformed user
    # config fails closed without leaving partially installed files behind.
    if claude_root:
        validate_hook_json(claude_root / "settings.json", "Claude settings")
    if codex_root:
        validate_hook_json(codex_root / "hooks.json", "Codex hooks")
        codex_config_path = codex_root / "config.toml"
        codex_config_plan = plan_codex_config(codex_config_path)
        preflight_config_write(codex_config_path, codex_config_plan[1])

    if claude_root:
        hook_dst = claude_root / "hooks" / SHELL_HOOK
        copy_executable(hooks_src, hook_dst)
        patch_hook_json(claude_root / "settings.json", hook_command(hook_dst, "claude"), True, "Claude settings")
        installed.append(f"Claude Code ({claude_root})")
    else:
        skipped.append("Claude Code (no CLAUDE_CONFIG_DIR, ~/.claude, or claude binary found)")

    if codex_root:
        hook_dst = codex_root / "hooks" / SHELL_HOOK
        copy_executable(hooks_src, hook_dst)
        patch_hook_json(codex_root / "hooks.json", hook_command(hook_dst, "codex"), True, "Codex hooks")
        if codex_config_plan is not None:
            write_planned_config(codex_root / "config.toml", codex_config_plan[0], codex_config_plan[1])
        else:
            ensure_codex_config(codex_root / "config.toml")
        installed.append(f"Codex ({codex_root})")
    else:
        skipped.append("Codex (no CODEX_HOME, ~/.codex, or codex binary found)")

    if pi_root:
        ext_dst = pi_root / "extensions" / PI_EXTENSION
        ext_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pi_src, ext_dst)
        installed.append(f"Pi ({pi_root})")
    else:
        skipped.append("Pi (no PI_CODING_AGENT_DIR, ~/.pi/agent, or pi binary found)")

    for item in installed:
        print(f"installed: {item}")
    for item in skipped:
        print(f"skipped: {item}")
    if codex_root:
        print("Codex: run /hooks in Codex and trust/retrust the Herdr sub-agent hook after install or update.")
    return 0


def uninstall(root: Path) -> int:
    home = Path.home()
    for agent, env_name, default, settings_name in [
        ("claude", "CLAUDE_CONFIG_DIR", home / ".claude", "settings.json"),
        ("codex", "CODEX_HOME", home / ".codex", "hooks.json"),
    ]:
        target_root = Path(os.environ.get(env_name, default)).expanduser()
        hook_dst = target_root / "hooks" / SHELL_HOOK
        config_path = target_root / settings_name
        if config_path.exists():
            patch_hook_json(config_path, hook_command(hook_dst, agent), False, f"{agent} hooks")
        if hook_dst.exists():
            hook_dst.unlink()
        print(f"uninstalled: {agent} entries from {target_root} if present")
    pi_root = Path(os.environ.get("PI_CODING_AGENT_DIR", home / ".pi" / "agent")).expanduser()
    pi_dst = pi_root / "extensions" / PI_EXTENSION
    if pi_dst.exists():
        pi_dst.unlink()
    print(f"uninstalled: Pi extension from {pi_root} if present")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install", "uninstall", "codex-config-with-hooks"])
    parser.add_argument("--plugin-root", default=os.environ.get("HERDR_PLUGIN_ROOT"))
    args = parser.parse_args(argv)
    try:
        if args.action == "codex-config-with-hooks":
            sys.stdout.write(codex_config_with_hooks(sys.stdin.read()))
            return 0
        root = Path(args.plugin_root).resolve() if args.plugin_root else Path(__file__).resolve().parents[1]
        if args.action == "install":
            return install(root)
        return uninstall(root)
    except Exception as exc:  # installer actions may fail closed on config errors.
        eprint(f"herdr-subagent-state: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
