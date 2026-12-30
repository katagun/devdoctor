import { EventEmitter } from "node:events";
import { afterEach, expect, it, vi } from "vitest";
import { stopBackend } from "../../electron/backend-stop.mjs";

function backend() {
  const child = Object.assign(new EventEmitter(), {pid: 123, exitCode: null, signalCode: null});
  child.kill = vi.fn(() => { child.killed = true; return true; });
  return child;
}

afterEach(() => vi.useRealTimers());

it.each([{pid: undefined}, {exitCode: 0}, {signalCode: "SIGTERM"}])("leaves a stopped backend alone %o", async (status) => {
  const child = Object.assign(backend(), status);
  await stopBackend(child, 2000);
  expect(child.kill).not.toHaveBeenCalled();
});

it("waits for exit and cancels escalation", async () => {
  vi.useFakeTimers();
  const child = backend();
  const done = stopBackend(child, 2000);
  expect(child.kill).toHaveBeenCalledWith("SIGTERM");
  child.emit("exit", 0);
  await done;
  vi.runAllTimers();
  expect(child.kill).toHaveBeenCalledTimes(1);
});

it.each([true, false])("escalates a delivered SIGTERM even if killed is true, exit=%s", async (exit) => {
  vi.useFakeTimers();
  const child = backend();
  const done = stopBackend(child, 2000);
  vi.advanceTimersByTime(1999);
  expect(child.killed).toBe(true);
  expect(child.kill).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(1);
  expect(child.kill).toHaveBeenLastCalledWith("SIGKILL");
  if (exit) child.emit("exit", null, "SIGKILL");
  vi.runAllTimers();
  await done;
  expect(child.listenerCount("exit")).toBe(0);
});
