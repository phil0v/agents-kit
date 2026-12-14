import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import type { ExtensionAPI, ExtensionContext, ToolCallEvent } from "@earendil-works/pi-coding-agent";

const scriptsDir = join(dirname(fileURLToPath(import.meta.url)), "..", "scripts");
const guardTimeout = 120_000;

type GuardResult = {
  stdout: string;
  stderr: string;
  code: number;
  timedOut: boolean;
};

export function runGuard(name: string, payload: unknown, cwd: string, timeoutMs = guardTimeout): Promise<GuardResult> {
  return new Promise((resolve) => {
    const child = spawn("python3", [join(scriptsDir, name), "--pi"], {
      cwd,
      env: { ...process.env, LOCAL_GUARDS_HOOK_FORMAT: "pi" },
      stdio: ["pipe", "pipe", "pipe"],
      detached: process.platform !== "win32",
    });
    const kill = (signal: NodeJS.Signals) => {
      child.kill(signal);
      if (process.platform !== "win32" && child.pid) {
        try {
          process.kill(-child.pid, signal);
        } catch (error) {
          stderr += error instanceof Error ? error.message : String(error);
        }
      }
    };
    let stdout = "";
    let stderr = "";
    let timedOut = false;
    let settled = false;
    const timer = setTimeout(() => {
      timedOut = true;
      kill("SIGTERM");
      const killTimer = setTimeout(() => kill("SIGKILL"), 1_000);
      killTimer.unref();
      finish(1);
    }, timeoutMs);
    const finish = (code: number) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve({ stdout, stderr, code, timedOut });
    };
    child.stdout.on("data", (chunk: Buffer) => {
      stdout += chunk.toString();
    });
    child.stderr.on("data", (chunk: Buffer) => {
      stderr += chunk.toString();
    });
    child.stdin.on("error", (error: NodeJS.ErrnoException) => {
      if (error.code !== "EPIPE") {
        stderr += error.message;
      }
    });
    child.on("error", (error: Error) => {
      stderr += error.message;
      finish(1);
    });
    child.on("close", (code) => {
      finish(code ?? 1);
    });
    child.stdin.end(JSON.stringify(payload));
  });
}

function guardFailure(name: string, result: GuardResult): string | undefined {
  if (result.code === 0 && !result.timedOut) return undefined;
  const detail = result.stderr.trim() || (result.timedOut ? "timed out" : `exited ${result.code}`);
  return `${name} failed: ${detail}`;
}

function evaluateGuard(name: string, result: GuardResult): { block: true; reason: string } | undefined {
  const failure = guardFailure(name, result);
  if (failure) return { block: true, reason: failure };
  const trimmed = result.stdout.trim();
  if (!trimmed) return { block: true, reason: `${name} returned empty output` };
  try {
    const parsed = JSON.parse(trimmed) as { decision?: string; reason?: string };
    if (parsed.decision === "allow") return undefined;
    if (parsed.decision === "deny") {
      return {
        block: true,
        reason: parsed.reason || "local-guards denied the command",
      };
    }
  } catch {
    return { block: true, reason: `${name} returned malformed output` };
  }
  return { block: true, reason: `${name} returned malformed output` };
}

async function runToolGuards(event: ToolCallEvent, ctx: ExtensionContext): Promise<{ block: true; reason: string } | undefined> {
  if (event.toolName !== "bash" && event.toolName !== "write" && event.toolName !== "edit") {
    return undefined;
  }
  let input: unknown = event.input;
  if (event.toolName === "bash") {
    const raw = event.input as { command?: unknown } | undefined;
    input = { command: typeof raw?.command === "string" ? raw.command : "" };
  }
  const guardName = "policy-guard.py";
  return evaluateGuard(
    guardName,
    await runGuard(guardName, { cwd: ctx.cwd, toolName: event.toolName, input }, ctx.cwd),
  );
}

export default function registerLocalGuards(pi: ExtensionAPI): void {
  pi.on("tool_call", (event, ctx) => runToolGuards(event, ctx));
}
