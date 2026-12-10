// Fail-open Antigravity lifecycle hook -> forwards turn state to local pet copilot.
const port = Number(process.env.AGY_PET_PORT || 19831);
const url = `http://127.0.0.1:${port}/api/hook-event`;

async function readStdin() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf8").trim();
}

async function main() {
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

  try {
    await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(1500),
    });
  } catch {
    // Fail open silently when the desktop pet is not running.
  }

  process.stdout.write("{}\n");
}

main().catch(() => {
  process.stdout.write("{}\n");
});
