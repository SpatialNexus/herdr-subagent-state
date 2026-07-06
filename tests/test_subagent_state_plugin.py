import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
INSTALL = PLUGIN_ROOT / "install" / "install.sh"
UNINSTALL = PLUGIN_ROOT / "install" / "uninstall.sh"
HOOK = PLUGIN_ROOT / "hooks" / "herdr-subagent-state.sh"
PI_EXTENSION = PLUGIN_ROOT / "hooks" / "herdr-subagent-state.ts"
RESET = PLUGIN_ROOT / "actions" / "reset-state.sh"


class SubagentStatePluginTests(unittest.TestCase):
    def run_script(self, script, env, input_text=""):
        return subprocess.run(
            ["sh", str(script)],
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )

    def fake_herdr_env(self, tmp, agent="claude", pane="pane-123"):
        fake = tmp / "fake-herdr.py"
        log = tmp / "args.jsonl"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "entry = {'args': sys.argv[1:], 'payload_env': os.environ.get('HERDR_HOOK_PAYLOAD')}\n"
            "open(os.environ['HERDR_FAKE_LOG'], 'a').write(json.dumps(entry) + '\\n')\n",
            encoding="utf-8",
        )
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(tmp / "home"),
                "HERDR_ENV": "1",
                "HERDR_BIN_PATH": str(fake),
                "HERDR_PANE_ID": pane,
                "HERDR_FAKE_LOG": str(log),
                "HERDR_SUBAGENT_AGENT": agent,
                "HERDR_SUBAGENT_STATE_DIR": str(tmp / "state"),
            }
        )
        return env, log

    def read_fake_calls(self, log):
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def report_agent_calls(self, log):
        return [entry["args"] for entry in self.read_fake_calls(log) if entry["args"][:2] == ["pane", "report-agent"]]

    def base_env(self, tmp):
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(tmp / "home"),
                "HERDR_PLUGIN_ROOT": str(PLUGIN_ROOT),
                "CLAUDE_CONFIG_DIR": str(tmp / "claude"),
                "CODEX_HOME": str(tmp / "codex"),
                "PI_CODING_AGENT_DIR": str(tmp / "pi"),
            }
        )
        return env

    def test_install_is_idempotent_and_preserves_claude_codex_configs(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = self.base_env(tmp)
            claude = Path(env["CLAUDE_CONFIG_DIR"])
            codex = Path(env["CODEX_HOME"])
            claude.mkdir(parents=True)
            codex.mkdir(parents=True)
            (claude / "settings.json").write_text(
                json.dumps({"theme": "dark", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "keep-me"}]}]}}),
                encoding="utf-8",
            )
            (codex / "hooks.json").write_text(json.dumps({"other": True}), encoding="utf-8")
            (codex / "config.toml").write_text("model = 'x'\n\n[profiles.dev.features]\nhooks = false\n", encoding="utf-8")

            first = self.run_script(INSTALL, env)
            second = self.run_script(INSTALL, env)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)

            claude_settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(claude_settings["theme"], "dark")
            stop_commands = [h["command"] for group in claude_settings["hooks"]["Stop"] for h in group.get("hooks", [])]
            self.assertIn("keep-me", stop_commands)
            plugin_commands = [cmd for cmd in stop_commands if "herdr-subagent-state.sh" in cmd]
            self.assertEqual(len(plugin_commands), 1)

            codex_hooks = json.loads((codex / "hooks.json").read_text(encoding="utf-8"))
            pre_tool = codex_hooks["hooks"]["PreToolUse"]
            plugin_pretool = [h for group in pre_tool for h in group.get("hooks", []) if "herdr-subagent-state.sh" in h.get("command", "")]
            self.assertEqual(len(plugin_pretool), 1)
            codex_config = (codex / "config.toml").read_text(encoding="utf-8")
            self.assertIn("[features]\nhooks = true", codex_config)
            self.assertIn("[profiles.dev.features]\nhooks = false", codex_config)
            self.assertTrue(os.access(codex / "hooks" / "herdr-subagent-state.sh", os.X_OK))
            self.assertTrue((Path(env["PI_CODING_AGENT_DIR"]) / "extensions" / "herdr-subagent-state.ts").exists())

    def test_uninstall_removes_only_plugin_entries_and_files(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = self.base_env(tmp)
            self.assertEqual(self.run_script(INSTALL, env).returncode, 0)
            claude = Path(env["CLAUDE_CONFIG_DIR"])
            settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
            settings["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "keep-me"}]})
            (claude / "settings.json").write_text(json.dumps(settings), encoding="utf-8")

            result = self.run_script(UNINSTALL, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            next_settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
            commands = [h["command"] for group in next_settings["hooks"]["Stop"] for h in group.get("hooks", [])]
            self.assertEqual(commands, ["keep-me"])
            self.assertFalse((claude / "hooks" / "herdr-subagent-state.sh").exists())
            self.assertIn("hooks = true", (Path(env["CODEX_HOME"]) / "config.toml").read_text(encoding="utf-8"))

    def test_malformed_json_fails_closed_without_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = self.base_env(tmp)
            claude = Path(env["CLAUDE_CONFIG_DIR"])
            claude.mkdir(parents=True)
            settings = claude / "settings.json"
            settings.write_text("{not json", encoding="utf-8")
            result = self.run_script(INSTALL, env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(settings.read_text(encoding="utf-8"), "{not json")
            self.assertFalse((claude / "hooks" / "herdr-subagent-state.sh").exists())

    def test_non_object_hooks_fails_closed_without_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = self.base_env(tmp)
            codex = Path(env["CODEX_HOME"])
            codex.mkdir(parents=True)
            hooks = codex / "hooks.json"
            original = json.dumps({"hooks": []})
            hooks.write_text(original, encoding="utf-8")
            result = self.run_script(INSTALL, env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(hooks.read_text(encoding="utf-8"), original)
            self.assertFalse((codex / "hooks" / "herdr-subagent-state.sh").exists())

    def test_malformed_codex_config_fails_before_copy_or_hook_patch(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = self.base_env(tmp)
            codex = Path(env["CODEX_HOME"])
            codex.mkdir(parents=True)
            hooks = codex / "hooks.json"
            original_hooks = json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "keep-me"}]}]}})
            hooks.write_text(original_hooks, encoding="utf-8")
            config = codex / "config.toml"
            config.write_text("[features\nhooks = true\n", encoding="utf-8")

            result = self.run_script(INSTALL, env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(hooks.read_text(encoding="utf-8"), original_hooks)
            self.assertEqual(config.read_text(encoding="utf-8"), "[features\nhooks = true\n")
            self.assertFalse((codex / "hooks" / "herdr-subagent-state.sh").exists())

    def test_nonempty_codex_config_fails_closed_without_tomllib(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = self.base_env(tmp)
            env["HERDR_SUBAGENT_DISABLE_TOMLLIB_FOR_TEST"] = "1"
            codex = Path(env["CODEX_HOME"])
            codex.mkdir(parents=True)
            hooks = codex / "hooks.json"
            hooks.write_text(json.dumps({}), encoding="utf-8")
            config = codex / "config.toml"
            config.write_text("model = 'gpt'\n", encoding="utf-8")
            result = self.run_script(INSTALL, env)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(hooks.read_text(encoding="utf-8"), json.dumps({}))
            self.assertEqual(config.read_text(encoding="utf-8"), "model = 'gpt'\n")
            self.assertFalse((codex / "hooks" / "herdr-subagent-state.sh").exists())

    def test_hook_noop_malformed_payload_and_fake_cli_args(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env = os.environ.copy()
            env.update({"HOME": str(tmp / "home")})
            self.assertEqual(self.run_script(HOOK, env, "{}").returncode, 0)

            hook_env, log = self.fake_herdr_env(tmp)
            env.update(hook_env)
            self.assertEqual(self.run_script(HOOK, env, "{bad json").returncode, 0)
            result = self.run_script(HOOK, env, json.dumps({"hook_event_name": "SubagentStart"}))
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = self.read_fake_calls(log)
            self.assertTrue(all(call["payload_env"] is None for call in calls))
            report_agent = [entry["args"] for entry in calls if entry["args"][:2] == ["pane", "report-agent"]][0]
            self.assertEqual(report_agent[:4], ["pane", "report-agent", "pane-123", "--source"])
            self.assertIn("herdr-subagent-state.claude", report_agent)
            self.assertIn("--agent", report_agent)
            self.assertIn("claude", report_agent)
            self.assertIn("--state", report_agent)
            self.assertIn("working", report_agent)
            self.assertIn("--custom-status", report_agent)
            self.assertIn("sub-agent running", report_agent)
            self.assertIn("--seq", report_agent)

    def test_shell_hook_lifecycle_counts_are_locked_and_stop_while_active_stays_working(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, log = self.fake_herdr_env(tmp)
            payload = json.dumps({"hook_event_name": "SubagentStart"})
            processes = [
                subprocess.Popen(
                    ["sh", str(HOOK)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                )
                for _ in range(8)
            ]
            for process in processes:
                stdout, stderr = process.communicate(payload, timeout=5)
                self.assertEqual(process.returncode, 0, stderr or stdout)

            state_file = tmp / "state" / "claude" / "pane-123" / "state.json"
            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["active"], 8)
            self.assertEqual(state["seq"], 8)

            self.assertEqual(self.run_script(HOOK, env, json.dumps({"hook_event_name": "Stop"})).returncode, 0)
            last_agent_report = self.report_agent_calls(log)[-1]
            self.assertIn("working", last_agent_report)
            self.assertIn("continuing", last_agent_report)

            for _ in range(9):
                self.assertEqual(self.run_script(HOOK, env, json.dumps({"hook_event_name": "SubagentStop"})).returncode, 0)
            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["active"], 0)

            self.assertEqual(self.run_script(HOOK, env, json.dumps({"hook_event_name": "Stop"})).returncode, 0)
            last_agent_report = self.report_agent_calls(log)[-1]
            self.assertIn("blocked", last_agent_report)
            self.assertIn("awaiting input", last_agent_report)

    def test_reset_state_uses_high_seq_and_reseeds_future_shell_reports(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, log = self.fake_herdr_env(tmp)
            result = self.run_script(RESET, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = self.report_agent_calls(log)
            self.assertEqual(len(calls), 3)
            seqs = [int(call[call.index("--seq") + 1]) for call in calls]
            self.assertEqual(len(set(seqs)), 1)
            reset_seq = seqs[0]
            self.assertGreater(reset_seq, 1_000_000_000_000_000_000)
            for agent in ["claude", "codex", "pi"]:
                state_file = tmp / "state" / agent / "pane-123" / "state.json"
                state = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertEqual(int(state["seq"]), reset_seq)
                self.assertEqual(state["active"], 0)
                self.assertTrue((tmp / "state" / agent / "pane-123" / "state.lock").exists())

            self.assertEqual(self.run_script(HOOK, env, json.dumps({"hook_event_name": "SubagentStart"})).returncode, 0)
            next_report = self.report_agent_calls(log)[-1]
            next_seq = int(next_report[next_report.index("--seq") + 1])
            self.assertGreater(next_seq, reset_seq)

    def test_pi_extension_registers_default_factory_handlers(self):
        source = PI_EXTENSION.read_text(encoding="utf-8")
        self.assertIn("export default function", source)
        for event_name in ["session_start", "before_agent_start", "tool_call", "agent_end", "session_shutdown"]:
            self.assertIn(f'pi.on("{event_name}"', source)
        self.assertNotIn("export function session_start", source)
        self.assertIn('nextState = state.active > 0 ? "working" : "blocked"', source)

    def test_pi_extension_reports_lifecycle_transitions_with_fake_pi_runtime(self):
        if not shutil.which("bun"):
            self.skipTest("bun is required to execute the TypeScript Pi extension")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, log = self.fake_herdr_env(tmp, agent="pi")
            runner = tmp / "run-pi-extension.ts"
            runner.write_text(
                f"""
                import plugin from {json.dumps(PI_EXTENSION.as_posix())};
                const handlers = new Map<string, Function>();
                plugin({{ on(name: string, handler: Function) {{ handlers.set(name, handler); }} }});
                for (const name of ["session_start", "before_agent_start", "tool_call", "agent_end", "session_shutdown"]) {{
                  if (!handlers.has(name)) throw new Error(`missing handler ${{name}}`);
                }}
                handlers.get("session_start")!();
                handlers.get("before_agent_start")!();
                handlers.get("agent_end")!();
                handlers.get("agent_end")!();
                handlers.get("session_shutdown")!();
                await new Promise((resolve) => setTimeout(resolve, 500));
                """,
                encoding="utf-8",
            )
            result = subprocess.run(["bun", str(runner)], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            reports = self.report_agent_calls(log)
            flattened = "\n".join(" ".join(report) for report in reports)
            self.assertIn("herdr-subagent-state.pi", flattened)
            self.assertIn("starting", flattened)
            self.assertIn("sub-agent running", flattened)
            self.assertIn("awaiting input", flattened)
            self.assertIn("idle", flattened)

    def test_pi_extension_metadata_only_mode_suppresses_agent_reports(self):
        if not shutil.which("bun"):
            self.skipTest("bun is required to execute the TypeScript Pi extension")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, log = self.fake_herdr_env(tmp, agent="pi")
            env["HERDR_SUBAGENT_STATE_METADATA_ONLY"] = "1"
            runner = tmp / "run-pi-metadata-only.ts"
            runner.write_text(
                f"""
                import plugin from {json.dumps(PI_EXTENSION.as_posix())};
                const handlers = new Map<string, Function>();
                plugin({{ on(name: string, handler: Function) {{ handlers.set(name, handler); }} }});
                handlers.get("tool_call")!();
                await new Promise((resolve) => setTimeout(resolve, 300));
                """,
                encoding="utf-8",
            )
            result = subprocess.run(["bun", str(runner)], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = self.read_fake_calls(log)
            self.assertTrue(any(entry["args"][:2] == ["pane", "report-metadata"] for entry in calls))
            self.assertFalse(any(entry["args"][:2] == ["pane", "report-agent"] for entry in calls))

    def test_pi_extension_reset_seed_clears_stale_active_state(self):
        if not shutil.which("bun"):
            self.skipTest("bun is required to execute the TypeScript Pi extension")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            env, log = self.fake_herdr_env(tmp, agent="pi")
            runner = tmp / "run-pi-reset-seed.ts"
            state_file = tmp / "state" / "pi" / "pane-123" / "state.json"
            runner.write_text(
                f"""
                import * as fs from "fs";
                import * as path from "path";
                import plugin from {json.dumps(PI_EXTENSION.as_posix())};
                const handlers = new Map<string, Function>();
                plugin({{ on(name: string, handler: Function) {{ handlers.set(name, handler); }} }});
                handlers.get("before_agent_start")!();
                handlers.get("before_agent_start")!();
                await new Promise((resolve) => setTimeout(resolve, 150));
                const stateFile = {json.dumps(state_file.as_posix())};
                fs.mkdirSync(path.dirname(stateFile), {{ recursive: true }});
                fs.writeFileSync(stateFile, JSON.stringify({{ seq: "9999999999999999999", active: 0, in_turn: false }}));
                handlers.get("agent_end")!();
                await new Promise((resolve) => setTimeout(resolve, 500));
                """,
                encoding="utf-8",
            )
            result = subprocess.run(["bun", str(runner)], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            last_report = self.report_agent_calls(log)[-1]
            self.assertIn("blocked", last_report)
            self.assertIn("awaiting input", last_report)
            self.assertNotIn("resuming", last_report)


if __name__ == "__main__":
    unittest.main()
