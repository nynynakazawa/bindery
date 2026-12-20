import { app, BrowserWindow, dialog, ipcMain, Menu, nativeImage, shell, systemPreferences, Tray } from "electron";
import { appendFile, mkdir, readFile, stat } from "node:fs/promises";
import path from "node:path";
import {
  binderyCandidates,
  type CommandOptions,
  commandCandidates,
  executableExists,
  findExecutable,
  findWheel,
  readSavedBinderyPath,
  runAbsoluteCommand,
  runJsonCommand,
  saveBinderyPath,
  uvCandidates,
} from "./commands";
import { IPC_CHANNELS, assertAbsolutePath, configureRendererTrust, parseExternalUrl, validateIpcRequest } from "./security";
import type { IpcChannel } from "./channels";
import { CONTRACT_BUFFER_LIMIT, contractResponse, permissions, type ContractFailure } from "./contract";
import { getLoginItem, launchedAtLogin, setLoginItem } from "./autostart";
import { DaemonSupervisor } from "./daemon";
import { resolveVaultFile } from "./vaultPath";
import type {
  BinderySnapshot, ClientsInfo, CliResponse, CommandResult, NoteDocument, NoteResponse,
  ClientPermissions, NoteLease, NotesData, NoteWrite, NoteWriteResult, PermissionChange, PermissionUpdate, RankingData, RecentEntry, SearchEntry, StatusInfo, SyncInfo,
} from "./types";

const emptyStatus = (error: string): StatusInfo => ({ version: "unknown", vault: "", vault_exists: false, indexed: false, notes: null, passages: null, embedded: null, semantic: "unknown", state_dir: "", error });
const emptyClients = (error: string): ClientsInfo => ({ clients: [], connections: [], error });
const emptySync = (error: string): SyncInfo => ({ configured: false, remote: null, machine: null, sync_id: null, last_success: null, last_attempt: null, git: "never", index: "never", last_error: null, blocked_reason: null, conflicts: 0, held_secrets: 0, scheduler: "absent", interval_seconds: null, peers: [], error });

let tray: Tray | null = null;
let quitting = false;
let quitReady = false;
let trayCopy: Record<string, string> = {};
let dashboard: BrowserWindow | null = null;
let binderyPath: string | null = null;
let selectedVault: string | null = null;
let lastSnapshot: BinderySnapshot | null = null;
let pendingBinderyPath: Promise<string | null> | null = null;
let pendingSync: Promise<BinderySnapshot> | null = null;
let failedSync: { attempted: string | null; succeeded: string | null; syncId: string | null } | null = null;

const daemon = new DaemonSupervisor(ensureBinderyPath, async () => (await getSync()).daemon, updateTray);

function userDataPath(name: string): string {
  return path.join(app.getPath("userData"), name);
}

function assetPath(name: string): string {
  return path.join(app.getAppPath(), "build-assets", name);
}

function safeNativeImage(name: string): Electron.NativeImage {
  try {
    const image = nativeImage.createFromPath(assetPath(name));
    if (process.platform === "darwin") image.setTemplateImage(true);
    return image;
  } catch {
    return nativeImage.createEmpty();
  }
}

async function appendSafeLog(message: string): Promise<void> {
  try {
    const logPath = path.join(app.getPath("logs"), "bindery-app.log");
    await mkdir(path.dirname(logPath), { recursive: true });
    await appendFile(logPath, `${new Date().toISOString()} ${message.replace(/[\r\n]/gu, " ").slice(0, 500)}\n`, { mode: 0o600 });
  } catch {
    // Logging must never make an IPC operation fail.
  }
}

async function ensureBinderyPath(): Promise<string | null> {
  if (binderyPath && await executableExists(binderyPath)) return binderyPath;
  pendingBinderyPath ??= (async () => {
    const saved = await readSavedBinderyPath(userDataPath("bindery-path.json"));
    binderyPath = saved ?? await findExecutable(binderyCandidates());
    if (binderyPath && !saved) {
      await saveBinderyPath(userDataPath("bindery-path.json"), binderyPath).catch(() => {
        void appendSafeLog("Could not save Bindery executable path");
      });
    }
    return binderyPath;
  })().finally(() => { pendingBinderyPath = null; });
  return pendingBinderyPath;
}

async function runBindery(args: string[]): Promise<{ output: Awaited<ReturnType<typeof runAbsoluteCommand>>; executable: string | null }> {
  const executable = await ensureBinderyPath();
  if (!executable) {
    return { executable: null, output: { stdout: "", stderr: "Bindery executable not found", code: 127 } };
  }
  const output = await runAbsoluteCommand(executable, args);
  void appendSafeLog(`bindery ${args[0] ?? "operation"} exited=${output.code}`);
  return { executable, output };
}

async function binderyJson<T>(args: string[], fallback: T, options?: { maxBuffer?: number; timeout?: number }): Promise<T> {
  const executable = await ensureBinderyPath();
  if (!executable) return fallback;
  const result = await runJsonCommand<T>(executable, args, options);
  if (result.value && typeof result.value === "object") return result.value;
  return fallback;
}

async function getStatus(): Promise<StatusInfo> {
  const fallback = emptyStatus("Bindery status unavailable");
  return binderyJson<StatusInfo>(["status", "--json"], fallback);
}

async function getClients(): Promise<ClientsInfo> {
  const fallback = emptyClients("Bindery clients unavailable");
  const clients = await binderyJson<ClientsInfo>(["clients", "--json"], fallback);
  return Array.isArray(clients.clients) && Array.isArray(clients.connections) ? clients : fallback;
}

async function getSync(fallback = emptySync("Bindery sync status unavailable")): Promise<SyncInfo> {
  return binderyJson<SyncInfo>(["sync", "status", "--json"], fallback);
}

async function getSnapshot(syncResult?: SyncInfo): Promise<BinderySnapshot> {
  const [status, clients, sync] = await Promise.all([getStatus(), getClients(), syncResult ?? getSync()]);
  if (failedSync && (sync.last_attempt !== failedSync.attempted ||
      sync.last_success !== failedSync.succeeded || sync.sync_id !== failedSync.syncId)) failedSync = null;
  const snapshot = {
    status,
    clients,
    sync: failedSync ? { ...sync, error: "Sync could not be completed" } : sync,
    syncing: daemon.syncing || (!syncResult && Boolean(pendingSync)),
    daemon: daemon.state,
    refreshed_at: new Date().toISOString(),
  };
  lastSnapshot = snapshot;
  updateTray();
  return snapshot;
}

function syncNow(): Promise<BinderySnapshot> {
  if (pendingSync) return pendingSync;
  failedSync = null;
  pendingSync = (async () => {
    const result = await binderyJson<{ exit_code?: number; status?: SyncInfo; ok?: boolean }>(["sync", "--now", "--wait", "--json"], { exit_code: 1 }, { timeout: 120_000 });
    const sync = await getSync(result.status);
    // "skipped" means another scheduled run held the lock; that run reports its own result.
    if (result.ok !== true && (!result.status || (result.exit_code !== 0 && !result.status.skipped && !sync.error && !sync.last_error && !sync.blocked_reason))) {
      failedSync = { attempted: sync.last_attempt, succeeded: sync.last_success, syncId: sync.sync_id };
    }
    void appendSafeLog(`bindery sync exited=${result.exit_code}`);
    return getSnapshot(sync);
  })().finally(() => {
    pendingSync = null;
    updateTray();
  });
  updateTray();
  return pendingSync;
}

function updateTray(): void {
  if (!tray) return;
  if (process.platform === "darwin") {
    const active = Boolean(pendingSync || daemon.syncing || lastSnapshot?.clients.connections.length);
    tray.setImage(trayImage(active));
  }
  tray.setToolTip(`Bindery · ${trayCopy[`daemon.${daemon.state.status}`] ?? daemon.state.status}`);
}

function createDashboard(): BrowserWindow {
  const window = new BrowserWindow({
    width: 1100,
    height: 720,
    minWidth: 880,
    minHeight: 560,
    title: "Bindery",
    ...(process.platform === "darwin" ? { titleBarStyle: "hiddenInset", trafficLightPosition: { x: 16, y: 16 } } : {}),
    show: false,
    backgroundColor: "#000000",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  window.webContents.on("will-navigate", (event) => event.preventDefault());
  window.webContents.on("will-redirect", (event) => event.preventDefault());
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  window.on("close", (event) => {
    if (!quitting && tray) {
      event.preventDefault();
      window.hide();
    }
  });
  window.on("closed", () => { dashboard = null; });
  const loaded = app.isPackaged
    ? window.loadFile(path.join(app.getAppPath(), "dist", "index.html"))
    : window.loadURL("http://localhost:5173");
  void loaded.catch(() => { void appendSafeLog("Dashboard renderer could not be loaded"); });
  return window;
}

function showDashboard(): void {
  if (!app.isReady() || quitting) return;
  dashboard ??= createDashboard();
  if (dashboard.isMinimized()) dashboard.restore();
  if (process.platform === "darwin") app.focus({ steal: true });
  dashboard.show();
  dashboard.focus();
}

async function runContract<T extends object>(args: string[], options?: CommandOptions) {
  const executable = await ensureBinderyPath();
  return executable ? runJsonCommand<T | ContractFailure>(executable, args, { maxBuffer: CONTRACT_BUFFER_LIMIT, ...options }) : undefined;
}

async function listClientPermissions(): Promise<CliResponse<{ clients: ClientPermissions[] }>> {
  type Listing = { clients: ClientPermissions[]; permission_clients?: ClientPermissions[] };
  const result = await runContract<Listing>(["clients", "list", "--json"]);
  const rows = (listing: Partial<Listing>) =>
    listing.permission_clients === undefined ? listing.clients : listing.permission_clients;
  const response = contractResponse<Listing>(result, (listing) => {
    const clients = rows(listing);
    return Array.isArray(clients) && clients.every((client) =>
      typeof client?.id === "string" && typeof client.label === "string" && typeof client.detected === "boolean" &&
      (client.family === undefined || typeof client.family === "string") &&
      (client.group === "major" || client.group === "other") &&
      permissions.every((permission) => typeof client.permissions?.[permission] === "boolean"));
  }, "Client permissions unavailable");
  return response.error === null ? { clients: rows(response)!, error: null } : response;
}

async function setClientPermission({ id, permission, enabled }: PermissionChange): Promise<CliResponse<PermissionUpdate>> {
  const result = await runContract<PermissionUpdate>(["clients", "set", id, permission, enabled ? "on" : "off", "--json"]);
  // The CLI returns the shared group ID when a member of that group is updated.
  return contractResponse(result, (updated) => updated.ok === true && (updated.id === id || updated.id === "other") &&
    updated.permission === permission && updated.value === enabled, "Could not update the permission");
}

function dashboardJson<T>(args: string[], error: string): Promise<CliResponse<T>> {
  return binderyJson<CliResponse<T>>(args, { error }, { maxBuffer: CONTRACT_BUFFER_LIMIT });
}

async function resolveNoteActionPath(relative: string, status?: StatusInfo): Promise<string> {
  // Note commands use the registered Vault, independently of a pending setup selection.
  // Another local process can replace a path component after validation and before the OS opens it.
  const { vault, vault_exists } = status ?? await getStatus();
  if (!vault || !vault_exists) throw new Error("No registered Vault");
  assertAbsolutePath(vault);
  return resolveVaultFile(vault, relative);
}

async function readNote(relative: string): Promise<NoteResponse> {
  const markdown = /\.md$/iu.test(relative);
  const note = markdown
    ? contractResponse(await runContract<NoteDocument>(["notes", "show", "--json", "--", relative]),
      (document) => typeof document.content === "string" && typeof document.path === "string" &&
        typeof document.title === "string" && Array.isArray(document.tags), "Could not read the note")
    : { error: "Expected a Markdown note" };
  if (note.error === null) return note;
  // The review list comes from a snapshot that already identifies its Vault.
  const status = markdown ? undefined : lastSnapshot?.status;
  const canReveal = (markdown || status !== undefined) &&
    await resolveNoteActionPath(relative, status).then(() => true, () => false);
  return { ...note, canReveal };
}

async function listNotes(): Promise<CliResponse<NotesData>> {
  return contractResponse(await runContract<NotesData>(["notes", "list", "--json"]), ({ notes }) =>
    Array.isArray(notes) && notes.every((note) => typeof note?.path === "string" && typeof note.title === "string" &&
      typeof note.updated_at === "string" && Array.isArray(note.tags) &&
      Number.isInteger(note.passages) && Number.isInteger(note.embedded)), "Note index unavailable");
}

async function writeNote({ path: relative, content }: NoteWrite): Promise<NoteWriteResult> {
  const result = await runContract<Extract<NoteWriteResult, { ok: true }> | (ContractFailure & { lease?: NoteLease })>(
    ["notes", "write", "--json", "--", relative], { stdin: content, client: "gui" });
  if (result?.output.code === 3 && result.value?.ok === false && result.value.error === "lease_held") {
    const lease = "lease" in result.value ? result.value.lease : undefined;
    return { ok: false, error: "lease_held", lease };
  }
  const response = contractResponse(result, (value) => value.ok === true && "path" in value &&
    typeof value.path === "string", "Could not save the note");
  return response.error === null && response.ok ? { ok: true, path: response.path } :
    { ok: false, error: response.error ?? "Could not save the note" };
}

function getConfiguredVault(status: StatusInfo): string {
  const vault = selectedVault ?? status.vault;
  if (!vault) throw new Error("Select a Vault first");
  assertAbsolutePath(vault);
  return path.resolve(vault);
}

async function operationResult(operation: string, args: string[]): Promise<CommandResult> {
  const result = await runBindery(args);
  if (result.output.code === 0) return { ok: true, message: `${operation} completed`, output: result.output.stdout.slice(-1000) };
  return { ok: false, message: result.output.stderr.trim().slice(-500) || `${operation} failed`, output: result.output.stdout.slice(-1000) };
}

async function installClients(): Promise<CommandResult> {
  const vault = getConfiguredVault(await getStatus());
  for (const client of ["claude", "codex", "antigravity"]) {
    const result = await runBindery(["install", client, "--write", "--vault", vault]);
    if (result.output.code !== 0) return { ok: false, message: result.output.stderr.trim().slice(-500) || `install ${client} failed` };
  }
  return { ok: true, message: "clients installed" };
}

function setupWheelDirectory(): string {
  return app.isPackaged ? path.join(process.resourcesPath, "wheel") : path.resolve(__dirname, "..", "..", "dist-wheel");
}

function registerIpc(): void {
  const guarded = <Args extends [] | [unknown], T>(channel: IpcChannel, action: (...args: Args) => T): void => {
    ipcMain.handle(channel, (event, ...args: unknown[]) => {
      if (event.sender !== dashboard?.webContents || event.senderFrame?.parent !== null || args.length > 1) {
        throw new Error("Invalid IPC invocation");
      }
      validateIpcRequest(channel, args[0], event.senderFrame.url);
      return action(...args as Args);
    });
  };

  guarded(IPC_CHANNELS.getSnapshot, () => getSnapshot());
  guarded(IPC_CHANNELS.syncNow, syncNow);
  guarded(IPC_CHANNELS.listClientPermissions, listClientPermissions);
  guarded(IPC_CHANNELS.setClientPermission, setClientPermission);
  guarded(IPC_CHANNELS.search, (query: string) => query.trim()
    ? dashboardJson<{ results: SearchEntry[] }>(["search", "--json", "--", query], "Search unavailable")
    : { results: [], error: null });
  guarded(IPC_CHANNELS.listNotes, listNotes);
  guarded(IPC_CHANNELS.readNote, readNote);
  guarded(IPC_CHANNELS.writeNote, writeNote);
  guarded(IPC_CHANNELS.recent, () => dashboardJson<{ entries: RecentEntry[] }>(["recent", "--json", "--limit", "20"], "Recent records unavailable"));
  guarded(IPC_CHANNELS.ranking, () => dashboardJson<RankingData>(["ranking", "--json", "--limit", "10"], "Rankings unavailable"));
  guarded(IPC_CHANNELS.openInObsidian, async (relative: string) => {
    const target = await resolveNoteActionPath(relative);
    if (!/\.md$/iu.test(target)) throw new Error("Expected a Markdown note");
    await shell.openExternal(`obsidian://open?path=${encodeURIComponent(target)}`);
  });
  guarded(IPC_CHANNELS.revealInFinder, async (relative: string) => {
    shell.showItemInFolder(await resolveNoteActionPath(relative));
  });
  guarded(IPC_CHANNELS.openExternal, (url: string) => shell.openExternal(parseExternalUrl(url).href));
  guarded(IPC_CHANNELS.getLoginItem, getLoginItem);
  guarded(IPC_CHANNELS.setLoginItem, setLoginItem);
  guarded(IPC_CHANNELS.openVault, async () => {
    const status = await getStatus();
    const target = status.vault;
    try {
      assertAbsolutePath(target);
      await stat(target);
      const message = await shell.openPath(target);
      return { ok: !message, message };
    } catch (error) {
      return { ok: false, message: error instanceof Error ? error.message : "Vault could not be opened" };
    }
  });
  guarded(IPC_CHANNELS.openLog, async () => {
    const target = path.join(app.getPath("logs"), "bindery-app.log");
    try {
      await mkdir(path.dirname(target), { recursive: true });
      await appendFile(target, "", { mode: 0o600 });
      const message = await shell.openPath(target);
      return { ok: !message, message };
    } catch (error) {
      return { ok: false, message: error instanceof Error ? error.message : "Log could not be opened" };
    }
  });
  guarded(IPC_CHANNELS.checkUv, async () => {
    const uvPath = await findExecutable(uvCandidates());
    if (!uvPath) return { available: false, path: null, version: null, error: "uv was not found in the supported locations" };
    const result = await runAbsoluteCommand(uvPath, ["--version"]);
    return { available: result.code === 0, path: uvPath, version: result.stdout.trim() || null, error: result.code === 0 ? null : result.stderr.trim() || "uv check failed" };
  });
  guarded(IPC_CHANNELS.installWheel, async () => {
    const uvPath = await findExecutable(uvCandidates());
    const wheel = await findWheel(setupWheelDirectory());
    if (!uvPath) return { ok: false, message: "uv was not found" };
    if (!wheel) return { ok: false, message: "Bundled Bindery wheel was not found" };
    const result = await runAbsoluteCommand(uvPath, ["tool", "install", wheel]);
    if (result.code !== 0) return { ok: false, message: result.stderr.trim().slice(-500) || "wheel installation failed" };
    binderyPath = await findExecutable(binderyCandidates());
    if (binderyPath) {
      await saveBinderyPath(userDataPath("bindery-path.json"), binderyPath);
      if (daemon.state.status === "unavailable" || daemon.state.status === "retrying") void daemon.start();
    }
    return binderyPath ? { ok: true, message: "Bindery wheel installed" } : { ok: false, message: "Bindery installed but executable was not found" };
  });
  guarded(IPC_CHANNELS.selectVault, async () => {
    const parent = dashboard;
    const result = parent
      ? await dialog.showOpenDialog(parent, { properties: ["openDirectory", "createDirectory"] })
      : await dialog.showOpenDialog({ properties: ["openDirectory", "createDirectory"] });
    const chosen = result.canceled ? null : result.filePaths[0] ?? null;
    if (chosen) { assertAbsolutePath(chosen); selectedVault = path.resolve(chosen); }
    return chosen;
  });
  guarded(IPC_CHANNELS.installClients, () => installClients());
  guarded(IPC_CHANNELS.writeGlobalPrompt, () => operationResult("prompt", ["prompt", "--global", "--write"]));
  guarded(IPC_CHANNELS.initSync, async (remote: string) => {
    const vault = getConfiguredVault(await getStatus());
    return operationResult("sync init", ["sync", "init", "--remote", remote, "--vault", vault, "--write"]);
  });
  guarded(IPC_CHANNELS.pairSync, async (remote: string) => {
    const vault = getConfiguredVault(await getStatus());
    return operationResult("sync pair", ["sync", "pair", remote, "--vault", vault]);
  });
  guarded(IPC_CHANNELS.installScheduler, async () => {
    const vault = getConfiguredVault(await getStatus());
    return operationResult("sync install", ["sync", "install", "--vault", vault, "--write"]);
  });
}

// A new status item is added at the left end of the menu bar items. On a
// crowded MacBook menu bar that is behind the notch, under the frontmost app's
// menus, so the icon is invisible. macOS reads the item's position (distance
// from the right edge) from this default before creating it; seeding it once
// puts the icon beside the clock. Once the user moves the icon, macOS saves the
// new position and this leaves it alone.
const TRAY_POSITION_KEY = "NSStatusItem Preferred Position Item-0";
const TRAY_POSITION_FROM_RIGHT = 220;

function placeTrayNearClockOnFirstRun(): void {
  if (process.platform !== "darwin") return;
  try {
    const current = systemPreferences.getUserDefault(TRAY_POSITION_KEY, "float");
    if (!current) systemPreferences.setUserDefault(TRAY_POSITION_KEY, "float", TRAY_POSITION_FROM_RIGHT);
  } catch {
    // Position is cosmetic; never block the tray on it.
  }
}

function trayImage(active = false): Electron.NativeImage {
  if (process.platform === "darwin") return safeNativeImage(active ? "trayActiveTemplate.png" : "trayTemplate.png");
  if (process.platform === "win32") return safeNativeImage("icon.ico");
  return safeNativeImage("icon.png").resize({ width: 24, height: 24 });
}

async function linuxTrayAvailable(): Promise<boolean> {
  const gdbus = await findExecutable(commandCandidates("gdbus"));
  if (!gdbus) return false;
  const result = await runAbsoluteCommand(gdbus, [
    "call", "--session", "--dest", "org.kde.StatusNotifierWatcher",
    "--object-path", "/StatusNotifierWatcher", "--method", "org.freedesktop.DBus.Properties.Get",
    "org.kde.StatusNotifierWatcher", "IsStatusNotifierHostRegistered",
  ], { timeout: 1_500 });
  return result.code === 0 && result.stdout.trim() === "(<true>,)";
}

async function createTray(): Promise<void> {
  if (process.platform === "linux" && !await linuxTrayAvailable()) return;
  const language = app.getLocale().toLowerCase().startsWith("ja") ? "ja" : "en";
  trayCopy = JSON.parse(await readFile(path.join(app.getAppPath(), "src", "copy", `${language}.json`), "utf8")) as Record<string, string>;
  if (quitting) return;
  placeTrayNearClockOnFirstRun();
  const image = trayImage();
  if (image.isEmpty()) return;
  const menu = Menu.buildFromTemplate([
    { label: trayCopy["actions.openBindery"], click: showDashboard },
    { label: trayCopy["actions.syncNow"], click: () => { void syncNow().catch(() => { void appendSafeLog("Tray sync failed"); }); } },
    { type: "separator" },
    { label: trayCopy["actions.quit"], role: "quit" },
  ]);
  const item = new Tray(image);
  item.on("click", showDashboard);
  if (process.platform === "darwin") item.on("right-click", () => item.popUpContextMenu(menu));
  else item.setContextMenu(menu);
  tray = item;
  updateTray();
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", (_event, argv) => {
    if (!launchedAtLogin(argv) || !tray) showDashboard();
  });
  app.on("activate", showDashboard);
  app.on("window-all-closed", () => { if (!tray) app.quit(); });
  app.on("before-quit", (event) => {
    if (quitReady) return;
    event.preventDefault();
    if (quitting) return;
    quitting = true;
    void daemon.stop().finally(() => { quitReady = true; app.quit(); });
  });
  app.on("will-quit", () => { tray?.destroy(); tray = null; });

  void app.whenReady().then(async () => {
    configureRendererTrust({ packaged: app.isPackaged, indexPath: path.join(app.getAppPath(), "dist", "index.html") });
    registerIpc();
    if (process.platform === "darwin") {
      Menu.setApplicationMenu(Menu.buildFromTemplate([
        { role: "appMenu" }, { role: "fileMenu" }, { role: "editMenu" }, { role: "windowMenu" },
      ]));
    }
    void daemon.start();
    const automatic = launchedAtLogin(process.argv);
    if (!automatic) showDashboard();
    await createTray().catch(() => { void appendSafeLog("Tray could not be created"); });
    if (automatic && !tray) showDashboard();
  });
}
