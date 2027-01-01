import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { afterEach, expect, it, vi } from "vitest";
import { createBackendSession, serveArgs } from "../../electron/backend-session.mjs";

const health = { app: "DevDoctor", ok: true, version: "0.11.0" };
const address = (port) => JSON.stringify({ port, url: `http://127.0.0.1:${port}` }) + "\n";
function response(body = health, status = 200) {
  const json = JSON.stringify(body);
  return new Response(json, { status, headers: { "Content-Length": String(json.length) } });
}

function fixture(overrides = {}) {
  const children = [];
  const start = vi.fn(() => {
    const child = Object.assign(new EventEmitter(), {
      stdout: new PassThrough(), pid: 42, exitCode: null, signalCode: null,
      exit() { this.exitCode = 1; this.emit("exit", 1, null); },
    });
    children.push(child);
    return child;
  });
  const windows = { open: vi.fn(), reset: vi.fn() };
  const quit = vi.fn();
  const stop = vi.fn(async (child) => child.exit());
  const askRestart = vi.fn(async () => false);
  const options = { start, version: health.version, windows, askRestart, quit,
    stop, onReady: vi.fn(), timeoutMs: 1000, ...overrides };
  const session = createBackendSession(options);
  const done = session.run();
  return { session, done, children, ...options };
}

afterEach(() => vi.unstubAllGlobals());

it("restarts only by consent and forgets the previous origin", async () => {
  expect(serveArgs).toEqual(["serve", "--port", "0", "--no-browser", "--json"]);
  const fetch = vi.fn().mockRejectedValueOnce(new Error("binding")).mockImplementation(async () => response());
  vi.stubGlobal("fetch", fetch);
  const consent = Promise.withResolvers();
  const f = fixture({ askRestart: vi.fn(() => consent.promise) });
  const first = address(4321);
  f.children[0].stdout.write(first.slice(0, 8));
  f.children[0].stdout.write(first.slice(8));
  await vi.waitFor(() => expect(f.windows.open).toHaveBeenCalledWith("http://127.0.0.1:4321"));
  f.children[0].exit();
  await vi.waitFor(() => expect(f.askRestart).toHaveBeenCalledWith(expect.any(Error), true, true));
  expect(f.windows.reset).toHaveBeenCalledOnce();
  expect(f.start).toHaveBeenCalledOnce();
  consent.resolve(true);
  await vi.waitFor(() => expect(f.children).toHaveLength(2));
  f.children[1].stdout.write(address(5678));
  await vi.waitFor(() => expect(f.windows.open).toHaveBeenLastCalledWith("http://127.0.0.1:5678"));
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    "http://127.0.0.1:4321/api/health", "http://127.0.0.1:4321/api/health", "http://127.0.0.1:5678/api/health",
  ]);
  await f.session.stop();
  await f.done;
  expect(f.askRestart).toHaveBeenCalledOnce();
  expect(f.quit).not.toHaveBeenCalled();
});

it.each(["junk\n", "x".repeat(4100), address(0), address(65536), address(80).replace("127.0.0.1", "localhost")])(
  "rejects an invalid announcement before making requests", async (input) => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const f = fixture();
    f.children[0].stdout.write(input);
    await f.done;
    expect(fetch).not.toHaveBeenCalled();
    expect(f.windows.open).not.toHaveBeenCalled();
    expect(f.quit).toHaveBeenCalledOnce();
  },
);

it.each([
  () => response({ ...health, app: "Other" }),
  () => response({ ...health, ok: false }),
  () => response({ ...health, version: "0.9.0" }),
  () => response(health, 302),
  () => response("x".repeat(5000)),
  () => new Response("x", { headers: { "Content-Length": "1" } }),
])("rejects mismatched readiness", async (reply) => {
  vi.stubGlobal("fetch", vi.fn(reply));
  const f = fixture();
  f.children[0].stdout.write(address(1234));
  await f.done;
  expect(f.stop).toHaveBeenCalledOnce();
  expect(f.askRestart).toHaveBeenCalledWith(expect.any(Error), false, true);
  expect(f.windows.open).not.toHaveBeenCalled();
});

it("handles a missing packaged binary and a spawn failure", async () => {
  const missing = fixture({ start: () => { throw new Error("missing"); } });
  await missing.done;
  expect(missing.quit).toHaveBeenCalledOnce();
  const f = fixture();
  f.children[0].emit("error", new Error("spawn failed"));
  await f.done;
  expect(f.quit).toHaveBeenCalledOnce();
});

it("refuses a second process if a timed out backend cannot be stopped", async () => {
  const f = fixture({ timeoutMs: 5, stop: async () => {}, askRestart: vi.fn(async () => true) });
  await f.done;
  expect(f.askRestart).toHaveBeenCalledWith(expect.any(Error), false, false);
  expect(f.start).toHaveBeenCalledOnce();
  expect(f.quit).toHaveBeenCalledOnce();
});

it("never opens a window after exit or intentional shutdown during startup", async () => {
  const f = fixture();
  f.children[0].exit();
  await f.done;
  expect(f.askRestart).toHaveBeenCalledWith(expect.any(Error), false, true);
  const second = fixture();
  await Promise.all([second.session.stop(), second.session.stop(), second.done]);
  expect(second.windows.open).not.toHaveBeenCalled();
  expect(second.stop).toHaveBeenCalledOnce();
  expect(second.askRestart).not.toHaveBeenCalled();
});
