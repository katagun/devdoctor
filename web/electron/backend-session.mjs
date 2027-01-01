import { setTimeout as delay } from "node:timers/promises";
import { stopBackend } from "./backend-stop.mjs";

const MAX_MESSAGE = 4096;
export const serveArgs = ["serve", "--port", "0", "--no-browser", "--json"];

function announcement(stream, signal) {
  return new Promise((resolve, reject) => {
    let line = "";
    const abort = () => finish(reject, signal.reason);
    function finish(done, value) {
      stream.off("data", read);
      signal.removeEventListener("abort", abort);
      done(value);
    }
    function read(chunk) {
      line += chunk.toString("utf8");
      const end = line.indexOf("\n");
      if (end < 0 && line.length <= MAX_MESSAGE) return;
      if (end >= 0 && end <= MAX_MESSAGE) {
        try {
          const { port, url } = JSON.parse(line.slice(0, end));
          if (Number.isInteger(port) && port > 0 && port <= 65535 && url === `http://127.0.0.1:${port}`) {
            finish(resolve, url);
            return;
          }
        } catch { /* Reject anything except the CLI's loopback announcement. */ }
      }
      finish(reject, new Error("Invalid DevDoctor backend address."));
    }
    stream.on("data", read);
    signal.addEventListener("abort", abort, { once: true });
  });
}

async function ready(child, version, signal) {
  const url = await announcement(child.stdout, signal);
  // The listener is bound before the server starts accepting connections.
  while (true) {
    let response;
    try {
      response = await fetch(`${url}/api/health`, {
        redirect: "manual",
        signal: AbortSignal.any([signal, AbortSignal.timeout(1000)]),
      });
    } catch {
      await delay(150, undefined, { signal });
      continue;
    }
    const length = Number(response.headers.get("content-length"));
    if (response.status !== 200 || !(length > 0 && length <= MAX_MESSAGE)) {
      await response.body?.cancel();
      throw new Error("Invalid DevDoctor health response.");
    }
    const health = await response.json();
    if (health?.ok !== true || health.app !== "DevDoctor" || health.version !== version) {
      throw new Error("The backend identity or version does not match DevDoctor.");
    }
    return url;
  }
}

// One child owns one backend origin. A retry always starts from the root URL.
export function createBackendSession({ start, version, windows, onReady, askRestart, quit,
  timeoutMs = 30000, stop = (child) => stopBackend(child, 2000) }) {
  let active = null;
  let quitting = false;
  let recovering = false;

  function shutdown() {
    if (!active) return Promise.resolve();
    const session = active;
    session.controller.abort();
    session.stopping ??= stop(session.child);
    return session.stopping;
  }

  async function run() {
    while (!quitting) {
      let opened = false;
      try {
        const child = start();
        const controller = new AbortController();
        active = { child, controller };
        const failure = new Promise((resolve, reject) => {
          child.once("error", reject);
          child.once("exit", (code, signal) => {
            reject(new Error(`Backend exited (${signal ?? code}).`));
          });
          controller.signal.addEventListener("abort", () => reject(controller.signal.reason), { once: true });
        });
        const timeout = setTimeout(() => controller.abort(new Error("Backend startup timed out.")), timeoutMs);
        let url;
        try {
          url = await Promise.race([ready(child, version, controller.signal), failure]);
        } finally {
          clearTimeout(timeout);
        }
        if (quitting) return;
        windows.open(url);
        opened = true;
        onReady();
        await failure;
      } catch (error) {
        if (quitting) return;
        recovering = true;
        windows.reset();
        await shutdown();
        const child = active?.child;
        active = null;
        if (quitting) return;
        // Do not start a second backend if the OS still holds the first one.
        const canRetry = !child?.pid || child.exitCode !== null || child.signalCode !== null;
        const restart = await askRestart(error, opened, canRetry);
        if (quitting) return;
        if (!canRetry || !restart) {
          quit();
          return;
        }
      } finally {
        recovering = false;
      }
    }
  }

  return {
    run,
    isRecovering: () => recovering,
    stop() {
      quitting = true;
      return shutdown();
    },
  };
}
