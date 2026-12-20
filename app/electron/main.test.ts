import { fileURLToPath, pathToFileURL } from "node:url";
import path from "node:path";
import { beforeAll, beforeEach, expect, it, vi } from "vitest";
import { permissions } from "./contract";
import { IPC_CHANNELS } from "./channels";

type IpcHandler = (event: unknown, ...args: unknown[]) => Promise<unknown>;

const { handlers, sender, runJsonCommand, reveal } = vi.hoisted(() => ({
  handlers: new Map<string, IpcHandler>(),
  sender: { on: vi.fn(), setWindowOpenHandler: vi.fn() },
  runJsonCommand: vi.fn(),
  reveal: vi.fn(),
}));

const appPath = fileURLToPath(new URL("..", import.meta.url));
const trustedUrl = pathToFileURL(path.join(appPath, "dist", "index.html")).href;
const binary = "/tmp/test-bindery";

vi.mock("electron", () => ({
  app: {
    getLoginItemSettings: () => ({ wasOpenedAtLogin: false }),
    isPackaged: true, requestSingleInstanceLock: () => true, isReady: () => true,
    whenReady: async () => {}, on: vi.fn(), focus: vi.fn(), getAppPath: () => appPath,
    getPath: (name: string) => {
      if (name === "userData") return "/tmp";
      throw new Error("Logging is disabled in this test");
    },
    getLocale: () => "en",
  },
  BrowserWindow: class {
    webContents = sender;
    on = vi.fn();
    loadFile = vi.fn(async () => {});
    isMinimized = () => false;
    show = vi.fn();
    focus = vi.fn();
  },
  ipcMain: { handle: (channel: string, handler: IpcHandler) => handlers.set(channel, handler) },
  Menu: { setApplicationMenu: vi.fn(), buildFromTemplate: vi.fn() },
  nativeImage: { createFromPath: () => ({ setTemplateImage: vi.fn() }) },
  shell: { showItemInFolder: reveal },
  Tray: class {
    setToolTip = vi.fn();
    setImage = vi.fn();
    on = vi.fn();
  },
}));

vi.mock("./daemon", () => ({
  DaemonSupervisor: class {
    state = { status: "starting" };
    start = vi.fn();
  },
}));

vi.mock("./commands", () => ({
  readSavedBinderyPath: async () => binary,
  executableExists: async () => true,
  runJsonCommand,
}));

beforeAll(async () => { await import("./main"); });
beforeEach(() => {
  runJsonCommand.mockReset();
  reveal.mockClear();
});

function invoke(channel: string, ...args: unknown[]) {
  return handlers.get(channel)!({ sender, senderFrame: { parent: null, url: trustedUrl } }, ...args);
}

it("uses fresh status with held and conflict paths immediately after manual sync", async () => {
  const stale = { configured: true, last_attempt: "2026-11-22T01:00:00Z", error: null };
  const fresh = { ...stale, held_paths: ["drafts/local.env"], conflict_paths: ["note.conflict-000000000000.md"] };
  runJsonCommand.mockImplementation(async (_binary: string, args: string[]) => {
    if (args[0] === "sync" && args[1] === "--now") return { value: { exit_code: 0, status: stale } };
    if (args[0] === "sync" && args[1] === "status") return { value: fresh };
    return { value: { connections: [] } };
  });

  expect(await invoke(IPC_CHANNELS.syncNow)).toMatchObject({ sync: fresh, syncing: false });
  expect(runJsonCommand.mock.calls.slice(0, 2).map(([, args]) => args)).toEqual([
    ["sync", "--now", "--wait", "--json"], ["sync", "status", "--json"],
  ]);
});

it("allows Finder to reveal a non-Markdown review file without invoking the CLI from readNote", async () => {
  runJsonCommand.mockResolvedValue({ value: { vault: appPath, vault_exists: true, connections: [] } });
  await invoke(IPC_CHANNELS.getSnapshot);
  runJsonCommand.mockClear();

  expect(await invoke(IPC_CHANNELS.readNote, "package.json")).toEqual({
    error: "Expected a Markdown note", canReveal: true,
  });
  expect(await invoke(IPC_CHANNELS.readNote, "missing.env")).toEqual({
    error: "Expected a Markdown note", canReveal: false,
  });
  expect(runJsonCommand).not.toHaveBeenCalled();
  expect(await invoke(IPC_CHANNELS.revealInFinder, "package.json")).toBeUndefined();
  expect(reveal).toHaveBeenCalledWith(path.join(appPath, "package.json"));
  expect(runJsonCommand.mock.calls.map(([, args]) => args)).toEqual([["status", "--json"]]);
});

it("reads and changes permissions using the GUI contract", async () => {
  const clients = [{ id: "claude", label: "Claude Code", group: "major", detected: true,
    permissions: Object.fromEntries(permissions.map((permission) => [permission, true])) }];
  const update = { ok: true, id: "other", permission: "write", value: false };
  runJsonCommand.mockResolvedValueOnce({ value: { clients }, output: { code: 0 } })
    .mockResolvedValueOnce({ value: update, output: { code: 0 } });

  expect(await invoke(IPC_CHANNELS.listClientPermissions)).toEqual({ clients, error: null });
  expect(await invoke(IPC_CHANNELS.setClientPermission, { id: "other", permission: "write", enabled: false }))
    .toEqual({ ...update, error: null });
  expect(runJsonCommand.mock.calls.map(([, args]) => args)).toEqual([
    ["clients", "list", "--json"], ["clients", "set", "other", "write", "off", "--json"],
  ]);
  expect(() => invoke(IPC_CHANNELS.setClientPermission, { id: "--vault", permission: "write", enabled: false }))
    .toThrow("Invalid permission change");
});

it("accepts the shared permission group's ID in place of a member ID", async () => {
  const update = { ok: true, id: "other", permission: "write", value: false };
  runJsonCommand.mockResolvedValueOnce({ value: update, output: { code: 0 } });

  expect(await invoke(IPC_CHANNELS.setClientPermission, { id: "kimi-code", permission: "write", enabled: false }))
    .toEqual({ ...update, error: null });
  expect(runJsonCommand.mock.calls[0][1]).toEqual(["clients", "set", "kimi-code", "write", "off", "--json"]);
});

it("maps the indexed notes and full document contract and sends the Markdown as stdin", async () => {
  const summary = { path: "folder/日本語.md", title: "Title", updated_at: "2026-12-19T09:30:00Z", tags: ["tag"], lease: null };
  const notes = [{ ...summary, passages: 4, embedded: 2 }];
  const content = "---\ntitle: Title\n---\n段落\n";
  const note = { ...summary, content };
  const lease = { holder: "codex@laptop", expires_at: "2026-12-19T09:40:00Z" };

  runJsonCommand.mockResolvedValueOnce({ value: { notes }, output: { code: 0 } })
    .mockResolvedValueOnce({ value: note, output: { code: 0 } })
    .mockResolvedValueOnce({ value: { ok: false, error: "lease_held", lease }, output: { code: 3 } })
    .mockResolvedValueOnce({ value: { ok: true, path: note.path }, output: { code: 0 } });

  expect(await invoke(IPC_CHANNELS.listNotes)).toEqual({ notes, error: null });
  expect(await invoke(IPC_CHANNELS.readNote, note.path)).toEqual({ ...note, error: null });
  expect(await invoke(IPC_CHANNELS.writeNote, { path: note.path, content })).toEqual({ ok: false, error: "lease_held", lease });
  expect(await invoke(IPC_CHANNELS.writeNote, { path: note.path, content })).toEqual({ ok: true, path: note.path });
  expect(runJsonCommand.mock.calls.map(([, args]) => args)).toEqual([
    ["notes", "list", "--json"],
    ["notes", "show", "--json", "--", note.path],
    ["notes", "write", "--json", "--", note.path],
    ["notes", "write", "--json", "--", note.path],
  ]);
  expect(runJsonCommand.mock.calls[2][2]).toMatchObject({ client: "gui", stdin: content });
  expect(() => invoke(IPC_CHANNELS.writeNote, { path: "../outside.md", content })).toThrow("Invalid Vault-relative path");
  expect(() => invoke(IPC_CHANNELS.writeNote, { path: "text.txt", content })).toThrow("Expected a Markdown note");
  expect(() => invoke(IPC_CHANNELS.writeNote, { path: note.path, content: "あ".repeat(700_000) })).toThrow("2 MiB");
});

it("does not confuse an older note payload with the editable contract", async () => {
  runJsonCommand.mockResolvedValueOnce({ value: { notes: [{ path: "note.md", title: "Old", mtime: 1 }] }, output: { code: 0 } });
  expect(await invoke(IPC_CHANNELS.listNotes)).toEqual({ error: "Note index unavailable" });
});

it("prefers permission clients over registration rows even for an empty list", async () => {
  const child = { id: "codex-cli", family: "Codex", label: "CLI", group: "major", detected: true,
    permissions: Object.fromEntries(permissions.map((permission) => [permission, true])) };
  for (const rows of [[child], []]) {
    runJsonCommand.mockResolvedValueOnce({
      value: { clients: [{ id: "codex" }], permission_clients: rows }, output: { code: 0 },
    });
    expect(await invoke(IPC_CHANNELS.listClientPermissions)).toEqual({ clients: rows, error: null });
  }
});
