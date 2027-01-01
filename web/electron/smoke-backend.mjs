// Exercise a real packaged child. Only the test's first, idle process is stopped.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createBackendSession, serveArgs } from "./backend-session.mjs";

const executable = path.resolve(process.argv[2]);
const version = JSON.parse(fs.readFileSync(new URL("../package.json", import.meta.url))).version;
const home = fs.mkdtempSync(path.join(os.tmpdir(), "devdoctor-desktop-"));
const children = [];
const origins = [];
let failure;
let resets = 0;
const session = createBackendSession({
  start() {
    const child = spawn(executable, serveArgs, {
      cwd: home, env: { HOME: home, TMPDIR: home, PATH: "/usr/bin:/bin" },
      stdio: ["ignore", "pipe", "inherit"],
    });
    children.push(child);
    return child;
  },
  version,
  windows: {
    open: (address) => origins.push(address),
    reset: () => { resets += 1; },
  },
  onReady() {
    if (children.length === 1) children[0].kill("SIGTERM");
    else void session.stop();
  },
  askRestart(error, opened, canRetry) {
    if (opened && canRetry && children.length === 1) return true;
    failure = error;
    return false;
  },
  quit: () => {},
});
const watchdog = setTimeout(() => {
  failure = new Error("Packaged backend did not recover in time.");
  void session.stop();
}, 75000);
try {
  await session.run();
  if (failure) throw failure;
  assert.equal(resets, 1);
  assert.equal(origins.length, 2);
  for (const url of origins) assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
  console.log(`Packaged backend v${version} passed startup and restart.`);
} finally {
  clearTimeout(watchdog);
  await session.stop();
  fs.rmSync(home, { recursive: true, force: true });
}
