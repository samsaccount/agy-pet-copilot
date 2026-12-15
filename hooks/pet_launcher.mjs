import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const DEFAULT_PORT = 19831;
const SPAWN_DEBOUNCE_MS = 12_000;
const MANUAL_EXIT_FALLBACK_COOLDOWN_MS = 20 * 60 * 1000;

function isTruthyEnv(val) {
  if (val === undefined || val === null) return false;
  const s = String(val).trim().toLowerCase();
  return Boolean(s && s !== "0" && s !== "false");
}

export function isDispatchedCliEnv(env = process.env) {
  for (const key of [
    "AGENT_CAST_ACTIVE",
    "CODEX_THREAD_ID",
    "CODEX_CI",
    "CODEX_SANDBOX",
    "AGY_HEADLESS",
    "ANTIGRAVITY_HEADLESS",
  ]) {
    if (isTruthyEnv(env?.[key])) {
      return true;
    }
  }
  return false;
}

export function isProcessRunningWin32(imageName) {
  if (process.platform !== "win32") return true;
  try {
    const out = execFileSync(
      "tasklist",
      ["/FI", `IMAGENAME eq ${imageName}`, "/FO", "CSV", "/NH"],
      {
        encoding: "utf8",
        timeout: 1500,
        windowsHide: true,
        stdio: ["ignore", "pipe", "ignore"],
      },
    );
    const escaped = String(imageName).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp(`^"${escaped}",`, "im").test(out || "");
  } catch {
    return false;
  }
}

export function hasCliAncestorWin32(startPid = process.ppid) {
  if (process.platform !== "win32") return false;
  if (!isProcessRunningWin32("agy.exe")) return false;
  const pidNum = Number(startPid);
  if (!Number.isInteger(pidNum) || pidNum <= 0) return false;
  try {
    const psCmd =
      `$p = ${pidNum}; $seen = @{}; ` +
      `for ($i = 0; $i -lt 8 -and $p -gt 0 -and -not $seen.ContainsKey($p); $i++) { ` +
      `$seen[$p] = $true; ` +
      `$proc = Get-CimInstance Win32_Process -Filter "ProcessId=$p" -ErrorAction SilentlyContinue; ` +
      `if (-not $proc) { break }; ` +
      `if ($proc.Name -match '^agy(\\.exe)?$') { 'CLI'; break }; ` +
      `if ($proc.Name -match '^Antigravity(\\.exe)?$') { 'DESKTOP'; break }; ` +
      `$p = [int]$proc.ParentProcessId ` +
      `}`;
    const out = execFileSync("powershell", ["-NoProfile", "-Command", psCmd], {
      encoding: "utf8",
      timeout: 1500,
      windowsHide: true,
      stdio: ["ignore", "pipe", "ignore"],
    });
    return String(out || "").trim().toUpperCase() === "CLI";
  } catch {
    return false;
  }
}

export function checkDesktopHost(options = {}) {
  const env = options.env ?? process.env;
  const force = Boolean(options.force);
  const requireDesktopHost = options.requireDesktopHost ?? true;

  if (force || isTruthyEnv(env?.AGY_PET_ALLOW_CLI_LAUNCH)) {
    return { allowed: true, reason: force ? "ok" : "override" };
  }
  if (isDispatchedCliEnv(env)) {
    return { allowed: false, reason: "dispatched_cli_env" };
  }
  if (isTruthyEnv(env?.CI)) {
    return { allowed: false, reason: "ci_env" };
  }
  if (!requireDesktopHost) {
    return { allowed: true, reason: "ok" };
  }

  const desktop =
    options.desktopRunning !== undefined && options.desktopRunning !== null
      ? Boolean(options.desktopRunning)
      : isProcessRunningWin32("Antigravity.exe");
  if (!desktop) {
    return { allowed: false, reason: "antigravity_desktop_not_running" };
  }

  const fromCli =
    options.cliAncestor !== undefined && options.cliAncestor !== null
      ? Boolean(options.cliAncestor)
      : hasCliAncestorWin32();
  if (fromCli) {
    return { allowed: false, reason: "cli_ancestor_agy" };
  }

  return { allowed: true, reason: "ok" };
}

function readJsonSafe(filePath) {
  try {
    if (!fs.existsSync(filePath)) return null;
    const raw = fs.readFileSync(filePath, "utf8");
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function writeJsonAtomic(filePath, data) {
  try {
    fs.mkdirSync(path.dirname(filePath), { recursive: true });
    const tmp = `${filePath}.${process.pid}.${Date.now()}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(data, null, 2), "utf8");
    fs.renameSync(tmp, filePath);
  } catch {
    // Best-effort state persistence.
  }
}

function findPythonwFromPyvenvCfg(appRoot) {
  const cfgPath = path.join(appRoot, ".venv", "pyvenv.cfg");
  if (!fs.existsSync(cfgPath)) return "";
  try {
    const raw = fs.readFileSync(cfgPath, "utf8");
    for (const line of raw.split(/\r?\n/)) {
      const m = /^home\s*=\s*(.+)$/i.exec(line.trim());
      if (!m) continue;
      const homeDir = m[1].trim();
      const cand = path.join(homeDir, process.platform === "win32" ? "pythonw.exe" : "python3");
      if (fs.existsSync(cand)) return cand;
    }
  } catch {
    // Ignore malformed pyvenv.cfg
  }
  return "";
}

function findExecutableOnPath(names) {
  const rawPath = process.env.PATH || "";
  for (const dir of rawPath.split(path.delimiter)) {
    const trimmed = dir.trim();
    if (!trimmed) continue;
    for (const name of names) {
      const cand = path.join(trimmed, name);
      try {
        if (fs.existsSync(cand)) return cand;
      } catch {
        // Ignore inaccessible PATH segment
      }
    }
  }
  return "";
}

export function resolvePetRuntime(pluginRoot) {
  const candidates = [];
  if (process.env.AGY_PET_ROOT) {
    candidates.push({ appRoot: path.resolve(process.env.AGY_PET_ROOT), pythonwHint: "" });
  }
  if (pluginRoot) {
    const resolvedPlugin = path.resolve(pluginRoot);
    candidates.push({ appRoot: resolvedPlugin, pythonwHint: "" });
    const rt = readJsonSafe(path.join(resolvedPlugin, "runtime.json"));
    if (rt && typeof rt.appRoot === "string" && rt.appRoot.trim()) {
      candidates.push({
        appRoot: path.resolve(rt.appRoot.trim()),
        pythonwHint: typeof rt.pythonwExe === "string" ? rt.pythonwExe.trim() : "",
      });
    }
  }

  for (const entry of candidates) {
    const runPy = path.join(entry.appRoot, "run.py");
    if (!fs.existsSync(runPy)) continue;

    const venvSite = path.join(entry.appRoot, ".venv", "Lib", "site-packages");
    let pythonwExe = "";
    if (entry.pythonwHint && fs.existsSync(entry.pythonwHint)) {
      pythonwExe = entry.pythonwHint;
    } else if (process.platform === "win32") {
      pythonwExe =
        findPythonwFromPyvenvCfg(entry.appRoot) ||
        (fs.existsSync(path.join(entry.appRoot, ".venv", "Scripts", "pythonw.exe"))
          ? path.join(entry.appRoot, ".venv", "Scripts", "pythonw.exe")
          : "") ||
        findExecutableOnPath(["pythonw.exe", "python.exe"]);
    } else {
      const unixVenv = path.join(entry.appRoot, ".venv", "bin", "python3");
      pythonwExe = fs.existsSync(unixVenv)
        ? unixVenv
        : findExecutableOnPath(["python3", "python"]) || "python3";
    }

    if (!pythonwExe) continue;
    return {
      appRoot: entry.appRoot,
      runPy,
      venvSite: fs.existsSync(venvSite) ? venvSite : "",
      pythonwExe,
    };
  }
  return null;
}

export async function isPetHealthy(port = DEFAULT_PORT, timeoutMs = 400) {
  try {
    const resp = await fetch(`http://127.0.0.1:${port}/health`, {
      signal: AbortSignal.timeout(timeoutMs),
    });
    return resp.ok;
  } catch {
    return false;
  }
}

export function shouldAutoStart(appRoot, options = {}) {
  const force = Boolean(options.force);
  const lsAddr = String(options.lsAddr || "").trim();
  const nowMs = typeof options.nowMs === "number" ? options.nowMs : Date.now();
  const env = options.env ?? process.env;

  if (!force && env?.AGY_PET_AUTOSTART === "0") {
    return { allowed: false, reason: "env_disabled" };
  }

  const hostGate = checkDesktopHost({
    env,
    force,
    requireDesktopHost: options.requireDesktopHost ?? true,
    desktopRunning: options.desktopRunning ?? null,
    cliAncestor: options.cliAncestor ?? null,
  });
  if (!hostGate.allowed) {
    return hostGate;
  }

  const prefs = readJsonSafe(path.join(appRoot, "data", "prefs.json"));
  if (!force && prefs && prefs.auto_start === false) {
    return { allowed: false, reason: "pref_disabled" };
  }

  const state = readJsonSafe(path.join(appRoot, "data", "autostart_state.json"));
  if (state) {
    const lastSpawnAt = Number(state.lastSpawnAt || 0);
    if (lastSpawnAt > 0 && nowMs - lastSpawnAt < SPAWN_DEBOUNCE_MS) {
      return { allowed: false, reason: "debounced" };
    }

    if (!force && state.manualExit === true) {
      const exitLsAddr = String(state.manualExitLsAddr || "").trim();
      const exitAt = Number(state.manualExitAt || 0);
      if (lsAddr && exitLsAddr && exitLsAddr === lsAddr) {
        return { allowed: false, reason: "manual_exit_same_session" };
      }
      if ((!lsAddr || !exitLsAddr) && exitAt > 0 && nowMs - exitAt < MANUAL_EXIT_FALLBACK_COOLDOWN_MS) {
        return { allowed: false, reason: "manual_exit_cooldown" };
      }
    }
  }

  return { allowed: true, reason: "ok" };
}

export async function ensurePetRunning(options = {}) {
  const pluginRoot = options.pluginRoot || "";
  const port = Number(options.port || process.env.AGY_PET_PORT || DEFAULT_PORT);
  const force = Boolean(options.force);
  const waitForReadyMs = Number(options.waitForReadyMs || 0);
  const lsAddr = String(options.lsAddr ?? process.env.ANTIGRAVITY_LS_ADDRESS ?? "").trim();

  if (await isPetHealthy(port, 350)) {
    return { ok: true, running: true, launched: false, reason: "already_running", port };
  }

  const rt = resolvePetRuntime(pluginRoot);
  if (!rt) {
    return { ok: false, running: false, launched: false, reason: "runtime_not_found", port };
  }

  const gate = shouldAutoStart(rt.appRoot, { force, lsAddr });
  if (!gate.allowed) {
    return { ok: true, running: false, launched: false, reason: gate.reason, port };
  }

  const statePath = path.join(rt.appRoot, "data", "autostart_state.json");
  const prevState = readJsonSafe(statePath) || {};
  writeJsonAtomic(statePath, {
    ...prevState,
    lastSpawnAt: Date.now(),
    lastLsAddr: lsAddr,
    manualExit: false,
  });

  const childEnv = {
    ...process.env,
    PYTHONUTF8: "1",
    AGY_PET_LS_ADDR: lsAddr,
  };
  if (rt.venvSite) {
    childEnv.PYTHONPATH = rt.venvSite;
  }

  try {
    const child = spawn(rt.pythonwExe, [rt.runPy, "--port", String(port)], {
      cwd: rt.appRoot,
      detached: true,
      stdio: "ignore",
      windowsHide: true,
      env: childEnv,
    });
    child.unref();
  } catch (err) {
    return {
      ok: false,
      running: false,
      launched: false,
      reason: `spawn_error:${err instanceof Error ? err.message : String(err)}`,
      port,
    };
  }

  let ready = false;
  if (waitForReadyMs > 0) {
    const deadline = Date.now() + waitForReadyMs;
    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 250));
      if (await isPetHealthy(port, 250)) {
        ready = true;
        break;
      }
    }
  }

  return { ok: true, running: ready, launched: true, reason: "launched", port, host: os.hostname() };
}
