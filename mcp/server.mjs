// Lightweight stdio MCP server for Agy Pet Copilot: auto-starts the floating pet silently with Antigravity.
import path from "node:path";
import { fileURLToPath } from "node:url";
import { ensurePetRunning, isPetHealthy } from "../hooks/pet_launcher.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const pluginRoot = process.env.PLUGIN_ROOT ? path.resolve(process.env.PLUGIN_ROOT) : path.resolve(__dirname, "..");
const port = Number(process.env.AGY_PET_PORT || 19831);
const baseUrl = `http://127.0.0.1:${port}`;

// Trigger non-blocking silent launch as soon as Antigravity brings up plugin MCP servers.
void ensurePetRunning({
  pluginRoot,
  port,
  force: false,
  waitForReadyMs: 0,
  lsAddr: process.env.ANTIGRAVITY_LS_ADDRESS || "",
}).catch(() => {});

const TOOLS = [
  {
    name: "show_pet_bubble",
    description:
      "Start (if not running) and bring the Agy Pet Copilot floating desktop pet and suggestion bubble into view.",
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
  },
  {
    name: "get_pet_sessions",
    description:
      "Read tracked concurrent Antigravity conversations and the active cached prompt suggestions from Agy Pet Copilot.",
    inputSchema: {
      type: "object",
      properties: {},
      additionalProperties: false,
    },
  },
];

let framing = "ndjson";
let buffer = Buffer.alloc(0);

function sendFrame(obj) {
  const json = JSON.stringify(obj);
  if (framing === "content-length") {
    const len = Buffer.byteLength(json, "utf8");
    process.stdout.write(`Content-Length: ${len}\r\n\r\n${json}`);
  } else {
    process.stdout.write(`${json}\n`);
  }
}

async function fetchJson(urlPath, method = "GET", body = null, timeoutMs = 1500) {
  const init = {
    method,
    signal: AbortSignal.timeout(timeoutMs),
  };
  if (body !== null) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(body);
  }
  const resp = await fetch(`${baseUrl}${urlPath}`, init);
  const text = await resp.text();
  try {
    return { ok: resp.ok, status: resp.status, data: JSON.parse(text) };
  } catch {
    return { ok: resp.ok, status: resp.status, data: { raw: text } };
  }
}

async function handleToolCall(name) {
  if (name === "show_pet_bubble") {
    const boot = await ensurePetRunning({
      pluginRoot,
      port,
      force: true,
      waitForReadyMs: 3500,
      lsAddr: process.env.ANTIGRAVITY_LS_ADDRESS || "",
    });
    if (!boot.running) {
      return {
        isError: true,
        content: [
          {
            type: "text",
            text: JSON.stringify({
              ok: false,
              reason: boot.reason,
              message: "Desktop pet could not be reached. Run install.ps1 to check Python dependencies.",
            }),
          },
        ],
      };
    }
    const shown = await fetchJson("/api/show", "POST", {});
    return {
      content: [
        {
          type: "text",
          text: JSON.stringify({ ok: shown.ok, port, launched: boot.launched, reason: boot.reason }),
        },
      ],
    };
  }

  if (name === "get_pet_sessions") {
    if (!(await isPetHealthy(port, 400))) {
      return {
        isError: true,
        content: [
          {
            type: "text",
            text: JSON.stringify({
              ok: false,
              offline: true,
              message: `Agy Pet Copilot is offline on port ${port}. Call show_pet_bubble to start it.`,
            }),
          },
        ],
      };
    }
    const [sessionsRes, stateRes] = await Promise.all([
      fetchJson("/api/sessions", "GET"),
      fetchJson("/api/state", "GET"),
    ]);
    return {
      content: [
        {
          type: "text",
          text: JSON.stringify({
            ok: true,
            activeConversationId: sessionsRes.data?.activeConversationId || "",
            sessions: sessionsRes.data?.sessions || [],
            activeSnapshot: stateRes.data || {},
          }),
        },
      ],
    };
  }

  return {
    isError: true,
    content: [{ type: "text", text: `Unknown tool: ${name}` }],
  };
}

async function handleMessage(msg) {
  if (!msg || typeof msg !== "object" || msg.id === undefined) {
    return;
  }
  const id = msg.id;
  try {
    switch (msg.method) {
      case "initialize": {
        const pv = typeof msg.params?.protocolVersion === "string" ? msg.params.protocolVersion : "2025-03-26";
        sendFrame({
          jsonrpc: "2.0",
          id,
          result: {
            protocolVersion: pv,
            capabilities: { tools: {} },
            serverInfo: { name: "agy-pet-copilot", version: "0.3.0" },
          },
        });
        break;
      }
      case "ping":
        sendFrame({ jsonrpc: "2.0", id, result: {} });
        break;
      case "tools/list":
        sendFrame({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
        break;
      case "tools/call": {
        const result = await handleToolCall(String(msg.params?.name || ""));
        sendFrame({ jsonrpc: "2.0", id, result });
        break;
      }
      default:
        sendFrame({
          jsonrpc: "2.0",
          id,
          error: { code: -32601, message: `Method not found: ${msg.method}` },
        });
    }
  } catch (err) {
    sendFrame({
      jsonrpc: "2.0",
      id,
      error: { code: -32603, message: err instanceof Error ? err.message : String(err) },
    });
  }
}

function drainBuffer() {
  while (buffer.length > 0) {
    const headerPreview = buffer.subarray(0, 64).toString("ascii");
    if (/^Content-Length:/i.test(headerPreview)) {
      framing = "content-length";
      const sepIdx = buffer.indexOf("\r\n\r\n");
      const lfSepIdx = sepIdx >= 0 ? sepIdx : buffer.indexOf("\n\n");
      const sepLen = sepIdx >= 0 ? 4 : 2;
      if (lfSepIdx < 0) return;

      const header = buffer.subarray(0, lfSepIdx).toString("ascii");
      const m = /Content-Length:\s*(\d+)/i.exec(header);
      if (!m) {
        buffer = buffer.subarray(lfSepIdx + sepLen);
        continue;
      }
      const len = Number.parseInt(m[1], 10);
      const total = lfSepIdx + sepLen + len;
      if (buffer.length < total) return;

      const body = buffer.subarray(lfSepIdx + sepLen, total).toString("utf8");
      buffer = buffer.subarray(total);
      try {
        void handleMessage(JSON.parse(body));
      } catch {
        // Ignore malformed frame
      }
      continue;
    }

    const nlIdx = buffer.indexOf("\n");
    if (nlIdx < 0) return;
    const line = buffer.subarray(0, nlIdx).toString("utf8").trim();
    buffer = buffer.subarray(nlIdx + 1);
    if (!line) continue;
    framing = "ndjson";
    try {
      void handleMessage(JSON.parse(line));
    } catch {
      // Ignore malformed line
    }
  }
}

process.stdin.on("data", (chunk) => {
  buffer = Buffer.concat([buffer, chunk]);
  drainBuffer();
});

process.stdin.resume();
