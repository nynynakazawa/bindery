import { app } from "electron";
import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const LOGIN_ARGUMENT = "--bindery-login";

function linuxEntryPath(): string {
  const home = process.env.XDG_CONFIG_HOME;
  const config = home && path.isAbsolute(home) ? home : path.join(os.homedir(), ".config");
  return path.join(config, "autostart", "io.github.nynynakazawa.bindery.desktop");
}

export function desktopExec(executable: string): string {
  if (/[\0\r\n]/u.test(executable)) throw new Error("Invalid autostart executable");
  // Exec first uses Desktop Entry string escaping, then argument quoting.
  const quoted = executable.replace(/["`$\\]/gu, "\\$&").replace(/\\/gu, "\\\\").replace(/%/gu, "%%");
  return `"${quoted}" ${LOGIN_ARGUMENT}`;
}

export async function getLoginItem(): Promise<boolean> {
  if (process.platform === "darwin") return app.getLoginItemSettings().openAtLogin;
  if (process.platform === "win32") return app.getLoginItemSettings({ args: [LOGIN_ARGUMENT] }).openAtLogin;
  if (process.platform !== "linux") return false;
  try {
    const entry = await readFile(linuxEntryPath(), "utf8");
    return /^Exec=.+/mu.test(entry) && !/^Hidden=true\s*$/mu.test(entry);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw error;
  }
}

export async function setLoginItem(enabled: boolean): Promise<boolean> {
  if (enabled && !app.isPackaged) throw new Error("Install Bindery before enabling login startup");
  if (process.platform === "darwin" || process.platform === "win32") {
    const options = process.platform === "win32" ? { args: [LOGIN_ARGUMENT] } : {};
    app.setLoginItemSettings({ ...options, openAtLogin: enabled });
    const settings = app.getLoginItemSettings(options);
    if (settings.openAtLogin !== enabled || (enabled && settings.status === "requires-approval")) {
      throw new Error("Login item setting was not approved");
    }
    return settings.openAtLogin;
  }

  if (process.platform !== "linux") throw new Error("Login startup is unavailable");
  const target = linuxEntryPath();
  if (enabled) {
    const executable = process.env.APPIMAGE || process.execPath;
    if (!path.isAbsolute(executable)) throw new Error("Autostart requires an absolute application path");
    await mkdir(path.dirname(target), { recursive: true });
    const temporary = `${target}.${process.pid}.tmp`;
    try {
      await writeFile(temporary, `[Desktop Entry]\nType=Application\nName=Bindery\nExec=${desktopExec(executable)}\nTerminal=false\n`, { mode: 0o600 });
      await rename(temporary, target);
    } finally {
      await rm(temporary, { force: true });
    }
  } else await rm(target, { force: true });
  return enabled;
}

export function launchedAtLogin(argv: string[]): boolean {
  if (argv.includes(LOGIN_ARGUMENT)) return true;
  if (process.platform !== "darwin" || !app.isPackaged) return false;
  try { return app.getLoginItemSettings().wasOpenedAtLogin; }
  catch { return false; }
}
