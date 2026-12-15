// Fail-open Antigravity lifecycle hook -> ensures desktop pet is running silently & forwards turn state.
import path from "node:path";
import { fileURLToPath } from "node:url";
import { ensurePetRunning, hasCliAncestorWin32, isDispatchedCliEnv } from "./pet_launcher.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const pluginRoot = path.resolve(__dirname, "..");
const port = Number(process.env.AGY_PET_PORT || 19831);
const url = `http://127.0.0.1:${port}/api/hook-event`;

async function readStdin() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf8").trim();
}

async function postHook(payload, timeoutMs) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(timeoutMs),
  });
  return resp.ok;
}

async function main() {
  if (
    process.env.AGY_PET_ALLOW_CLI_LAUNCH !== "1" &&
    (isDispatchedCliEnv(process.env) || hasCliAncestorWin32())
  ) {
    process.stdout.write("{}\n");
    return;
  }

  let payload = {};
  try {
    const raw = await readStdin();
    if (raw) {
      payload = JSON.parse(raw);
    }
  } catch {
    payload = {};
  }

  const eventName = String(payload.hookEventName || "");
  if (eventName === "PreInvocation" && Number(payload.invocationNum || 0) > 0) {
    process.stdout.write("{}\n");
    return;
  }

  const lsAddr = String(process.env.ANTIGRAVITY_LS_ADDRESS || "").trim();
  const forwarded = lsAddr ? { ...payload, lsAddress: lsAddr } : payload;

  let delivered = false;
  try {
    delivered = await postHook(forwarded, 400);
  } catch {
    delivered = false;
  }

  if (!delivered) {
    try {
      const waitMs = eventName === "SessionStart" ? 0 : 1800;
      const boot = await ensurePetRunning({
        pluginRoot,
        port,
        force: false,
        waitForReadyMs: waitMs,
        lsAddr,
      });
      if (boot.running) {
        await postHook(forwarded, 800);
      }
    } catch {
      // Fail open silently when launch or delivery is unavailable.
    }
  }

  process.stdout.write("{}\n");
}

main().catch(() => {
  process.stdout.write("{}\n");
});
