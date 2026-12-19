import { spawn, type ChildProcess } from "node:child_process";
import { createInterface } from "node:readline";
import type { DaemonInfo, DaemonState } from "./types";

const MAX_RESTART_DELAY = 60_000;
const STOP_TIMEOUT = 5_000;
const EXTERNAL_POLL_INTERVAL = 10_000;

export class DaemonSupervisor {
  state: DaemonState = { status: "starting" };
  syncing = false;

  private child?: ChildProcess;
  private timer?: ReturnType<typeof setTimeout>;
  private restartDelay = 1_000;
  private starting = false;
  private stopping = false;
  private shutdown?: Promise<void>;

  constructor(
    private readonly resolveExecutable: () => Promise<string | null>,
    private readonly externalStatus: () => Promise<DaemonInfo | undefined>,
    private readonly changed: () => void,
  ) {}

  private update(state: DaemonState) {
    this.state = state;
    this.changed();
  }

  private schedule(action: () => void, delay: number) {
    if (this.stopping) return;
    clearTimeout(this.timer);
    this.timer = setTimeout(action, delay);
  }

  private restart(status: "unavailable" | "retrying") {
    this.update({ status });
    this.schedule(() => void this.start(), this.restartDelay);
    this.restartDelay = Math.min(this.restartDelay * 2, MAX_RESTART_DELAY);
  }

  private watchExternal() {
    this.schedule(async () => {
      const daemon = await this.externalStatus().catch(() => undefined);
      if (this.stopping) return;
      if (daemon?.running === false) void this.start();
      else {
        if (daemon?.pid != null) this.update({ status: "external", pid: daemon.pid });
        this.watchExternal();
      }
    }, EXTERNAL_POLL_INTERVAL);
  }

  async start(): Promise<void> {
    if (this.stopping || this.starting || this.child) return;
    this.starting = true;
    clearTimeout(this.timer);
    try {
      const executable = await this.resolveExecutable();
      if (this.stopping) return;
      if (!executable) {
        this.restart("unavailable");
        return;
      }
      this.update({ status: "starting" });
      const startedAt = Date.now();
      const child = spawn(executable, ["daemon", "--json"], {
        shell: false, windowsHide: true, stdio: ["pipe", "pipe", "ignore"],
        env: { ...process.env, PYTHONIOENCODING: "utf-8" },
      });
      this.child = child;
      let external = false;
      let unavailable = false;
      child.on("error", (error: NodeJS.ErrnoException) => { unavailable = error.code === "ENOENT" || error.code === "EACCES"; });
      child.stdin.on("error", () => { /* The daemon can exit before its pipe is closed. */ });
      const lines = createInterface({ input: child.stdout });
      lines.on("error", () => { /* Process exit drives the supervisor state. */ });
      lines.on("line", (line) => {
        if (this.stopping) return;
        let event: { event?: string; pid?: number };
        try { event = JSON.parse(line); } catch { return; }
        if (event?.event === "started") this.update({ status: "running", pid: event.pid ?? child.pid });
        if (event?.event === "already_running") {
          external = true;
          this.update({ status: "external", pid: event.pid });
        }
        if (event?.event === "sync_started" || event?.event === "sync_finished") {
          this.syncing = event.event === "sync_started";
          this.changed();
        }
      });
      child.once("close", () => {
        lines.close();
        this.child = undefined;
        this.syncing = false;
        if (this.stopping) return;
        if (external) {
          this.changed();
          this.watchExternal();
        } else {
          if (Date.now() - startedAt >= MAX_RESTART_DELAY) this.restartDelay = 1_000;
          this.restart(unavailable ? "unavailable" : "retrying");
        }
      });
    } catch {
      if (!this.stopping) this.restart("unavailable");
    } finally {
      this.starting = false;
    }
  }

  stop(): Promise<void> {
    this.stopping = true;
    clearTimeout(this.timer);
    const child = this.child;
    if (!child) return Promise.resolve();
    return this.shutdown ??= new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        child.kill("SIGKILL");
        resolve();
      }, STOP_TIMEOUT);
      child.once("close", () => {
        clearTimeout(timer);
        resolve();
      });
      child.stdin?.end();
    });
  }
}
