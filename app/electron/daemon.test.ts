import { EventEmitter } from "node:events";
import { PassThrough } from "node:stream";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { DaemonSupervisor } from "./daemon";

const { spawn } = vi.hoisted(() => ({ spawn: vi.fn() }));
vi.mock("node:child_process", () => ({ spawn }));

function child() {
  return Object.assign(new EventEmitter(), {
    pid: 12, stdin: new PassThrough(), stdout: new PassThrough(), kill: vi.fn(),
  });
}

beforeEach(() => { vi.useFakeTimers(); spawn.mockReset(); });
afterEach(() => vi.useRealTimers());

it("reads daemon events, backs off after exits, and stops the owned process via stdin", async () => {
  const first = child();
  const second = child();
  spawn.mockReturnValueOnce(first).mockReturnValueOnce(second);
  const supervisor = new DaemonSupervisor(async () => "/bindery", async () => undefined, () => {});
  await supervisor.start();
  expect(spawn.mock.calls[0][1]).toEqual(["daemon", "--json"]);
  first.stdout.write('{"event":"star');
  first.stdout.write('ted","pid":12}\n{"event":"sync_started"}\n');
  expect(supervisor.state).toEqual({ status: "running", pid: 12 });
  expect(supervisor.syncing).toBe(true);

  first.emit("close", 1);
  expect(supervisor.state.status).toBe("retrying");
  await vi.advanceTimersByTimeAsync(999);
  expect(spawn).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(spawn).toHaveBeenCalledTimes(2);
  const stopped = supervisor.stop();
  expect(second.stdin.writableEnded).toBe(true);
  second.emit("close", 0);
  await stopped;
  expect(second.kill).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(spawn).toHaveBeenCalledTimes(2);
});

it("polls the external daemon and takes ownership only when it stops", async () => {
  const launcher = child();
  const replacement = child();
  spawn.mockReturnValueOnce(launcher).mockReturnValueOnce(replacement);
  const external = vi.fn().mockResolvedValueOnce({ running: true, pid: 40 }).mockResolvedValueOnce({ running: false });
  const supervisor = new DaemonSupervisor(async () => "/bindery", external, () => {});
  await supervisor.start();
  launcher.stdout.write('{"event":"already_running","pid":40}\n');
  launcher.emit("close", 3);

  await vi.advanceTimersByTimeAsync(10_000);
  expect(supervisor.state).toEqual({ status: "external", pid: 40 });
  expect(spawn).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(spawn).toHaveBeenCalledTimes(2);
  const stopped = supervisor.stop();
  await vi.advanceTimersByTimeAsync(5_000);
  await stopped;
  expect(replacement.kill).toHaveBeenCalledWith("SIGKILL");
  expect(launcher.kill).not.toHaveBeenCalled();
});

it("keeps running with no CLI and retries executable discovery", async () => {
  const resolve = vi.fn().mockResolvedValue(null);
  const supervisor = new DaemonSupervisor(resolve, async () => undefined, () => {});
  await supervisor.start();
  expect(supervisor.state.status).toBe("unavailable");
  await vi.advanceTimersByTimeAsync(1_000);
  expect(resolve).toHaveBeenCalledTimes(2);
  expect(spawn).not.toHaveBeenCalled();
  await supervisor.stop();
});
