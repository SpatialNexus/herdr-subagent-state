// @ts-nocheck

import { execFile } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";

type PluginState = {
  seq: bigint;
  active: number;
  inTurn: boolean;
};

const AGENT = "pi";
const SOURCE = "herdr-subagent-state.pi";
const DISPLAY_AGENT = "Pi";
const pluginState: PluginState = {
  seq: BigInt(Date.now()) * 1_000_000n,
  active: 0,
  inTurn: false,
};

function enabled(): boolean {
  return process.env.HERDR_ENV === "1" && !!process.env.HERDR_BIN_PATH && !!process.env.HERDR_PANE_ID;
}

function safePiece(value: string): string {
  return (value || "unknown").replace(/[^A-Za-z0-9_.-]+/g, "_").slice(0, 120);
}

function stateSeedFile(): string {
  const base = process.env.HERDR_SUBAGENT_STATE_DIR || path.join(process.env.XDG_STATE_HOME || path.join(os.homedir(), ".local", "state"), "herdr-subagent-state");
  return path.join(base, AGENT, safePiece(process.env.HERDR_PANE_ID || "unknown"), "state.json");
}

function syncExternalSeqSeed(): void {
  try {
    const parsed = JSON.parse(fs.readFileSync(stateSeedFile(), "utf8"));
    const rawSeq = parsed?.seq;
    if (typeof rawSeq === "string" || typeof rawSeq === "number") {
      const seed = BigInt(rawSeq);
      if (seed > pluginState.seq) {
        const parsedActive = Number(parsed?.active ?? 0);
        pluginState.seq = seed;
        pluginState.active = Number.isFinite(parsedActive) ? Math.max(0, parsedActive) : 0;
        pluginState.inTurn = !!(parsed?.in_turn ?? parsed?.inTurn);
      }
    }
  } catch (_err) {
    // The reset action may not have seeded a file yet. That is fine.
  }
}

function nextSeq(): bigint {
  syncExternalSeqSeed();
  const wallClockSeq = BigInt(Date.now()) * 1_000_000n;
  if (wallClockSeq > pluginState.seq) pluginState.seq = wallClockSeq;
  pluginState.seq += 1n;
  return pluginState.seq;
}

function callHerdr(args: string[]): void {
  const binPath = process.env.HERDR_BIN_PATH;
  if (!binPath) return;
  try {
    const child = execFile(binPath, args, { timeout: 1000 }, () => undefined);
    child.unref?.();
  } catch (_err) {
    // Hook failures must not affect the agent.
  }
}

function reportMetadata(): void {
  const pane = process.env.HERDR_PANE_ID;
  if (!pane) return;
  callHerdr([
    "pane",
    "report-metadata",
    pane,
    "--source",
    `${SOURCE}.metadata`,
    "--agent",
    AGENT,
    "--applies-to-source",
    SOURCE,
    // Identity is pane-label.sh's job; this hook reports STATE only
    // (see claude-agents patches/).
    "--state-label",
    "working=active",
    "--state-label",
    "blocked=awaiting input",
  ]);
}

function reportAgent(state: string, status: string, seq: bigint): void {
  const pane = process.env.HERDR_PANE_ID;
  if (!pane || process.env.HERDR_SUBAGENT_STATE_METADATA_ONLY === "1") return;
  callHerdr(["pane", "report-agent", pane, "--source", SOURCE, "--agent", AGENT, "--state", state, "--custom-status", status, "--seq", String(seq)]);
}

function handle(eventName: string): void {
  if (!enabled()) return;
  syncExternalSeqSeed();
  const state = pluginState;
  let nextState: string | undefined;
  let status: string | undefined;
  switch (eventName) {
    case "session_start":
      state.inTurn = true;
      nextState = "working";
      status = "starting";
      break;
    case "before_agent_start":
      state.inTurn = true;
      state.active += 1;
      nextState = "working";
      status = "sub-agent running";
      break;
    case "tool_call":
      state.inTurn = true;
      nextState = "working";
      status = "running tools";
      break;
    case "agent_end":
      state.active = Math.max(0, state.active - 1);
      state.inTurn = state.active > 0;
      nextState = state.active > 0 ? "working" : "blocked";
      status = nextState === "working" ? "resuming" : "awaiting input";
      break;
    case "session_shutdown":
      state.active = 0;
      state.inTurn = false;
      nextState = "idle";
      status = "idle";
      break;
    default:
      return;
  }
  const seq = nextSeq();
  reportMetadata();
  reportAgent(nextState, status, seq);
}

export default function herdrSubagentState(pi): void {
  if (!enabled()) return;
  pi.on("session_start", () => handle("session_start"));
  pi.on("before_agent_start", () => handle("before_agent_start"));
  pi.on("tool_call", () => handle("tool_call"));
  pi.on("agent_end", () => handle("agent_end"));
  pi.on("session_shutdown", () => handle("session_shutdown"));
}
