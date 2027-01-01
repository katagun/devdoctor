import { app, BrowserWindow, Menu, dialog, shell } from "electron";
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  FULL_DISK_ACCESS_SETTINGS_URL,
  fullDiskAccessDialogOptions,
} from "./full-disk-access.mjs";
import { createBackendSession, serveArgs } from "./backend-session.mjs";
import { backendPath } from "./backend-env.mjs";
import { createWindowTracker } from "./window-tracker.mjs";

// Set the app name before any app.getPath()/whenReady call so userData and logs
// land in a "DevDoctor" folder instead of one derived from package.json `name`
// ("devdoctor-web"). Must run before the first app.getPath() below.
app.setName("DevDoctor");

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "../..");
const bundledBackendPath = path.join(process.resourcesPath, "backend", backendExecutableName());
const windows = createWindowTracker({
  createWindow: buildMainWindow,
  getAllWindows: () => BrowserWindow.getAllWindows(),
});
const session = createBackendSession({
  start: startBackend,
  version: JSON.parse(fs.readFileSync(path.join(__dirname, "../package.json"), "utf8")).version,
  windows,
  onReady: () => void maybeShowFirstRunFullDiskAccess(),
  async askRestart(error, opened, canRetry) {
    writeLog("electron", error.message);
    const result = await dialog.showMessageBox({
      type: "error",
      title: opened ? "DevDoctor backend stopped" : "DevDoctor failed to start",
      message: opened ? "The local backend stopped unexpectedly." : "The local backend could not start.",
      detail: [
        error.message,
        !opened && startupHint(),
        canRetry
          ? "Restart opens a fresh window. Check History before retrying any interrupted cleanup."
          : "The previous backend has not exited. Quit and check its status before reopening.",
      ].filter(Boolean).join("\n"),
      buttons: canRetry ? ["Restart", "Quit"] : ["Quit"],
      cancelId: canRetry ? 1 : 0,
    });
    return result.response === 0;
  },
  quit: () => app.quit(),
});
let isQuitting = false;
let logStream = null;
let logPath = null;

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    windows.focus();
  });

  app.whenReady().then(async () => {
    try {
      setupLogging();
      installAppMenu();
      await session.run();
    } catch (error) {
      if (isQuitting) return;
      await dialog.showMessageBox({
        type: "error",
        title: "DevDoctor failed to start",
        message: "DevDoctor could not start its local backend.",
        detail: error instanceof Error ? error.message : String(error),
      });
      app.quit();
    }
  });
}

app.on("window-all-closed", () => {
  if (!session.isRecovering() && process.platform !== "darwin") app.quit();
});

app.on("activate", () => {
  windows.activate();
});

let stopped = false;
app.on("before-quit", (event) => {
  if (stopped) return;
  event.preventDefault();
  if (isQuitting) return;
  isQuitting = true;
  void session.stop().finally(() => {
    stopped = true;
    closeLogStream();
    app.quit();
  });
});

function buildMainWindow(url) {
  const win = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 980,
    minHeight: 640,
    title: "DevDoctor",
    backgroundColor: "#0d1117",
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  win.webContents.setWindowOpenHandler(({ url: targetUrl }) => {
    void shell.openExternal(targetUrl);
    return { action: "deny" };
  });

  win.loadURL(url).catch((error) => {
    if (isQuitting || win.isDestroyed()) return;
    void showMessageBox({
      type: "error",
      title: "DevDoctor failed to load",
      message: "The DevDoctor UI could not load.",
      detail: error instanceof Error ? error.message : String(error),
    });
  });
  return win;
}

// Attach dialogs to the live main window when there is one; a destroyed
// window as parent would throw.
function showMessageBox(options) {
  const win = windows.current();
  return win ? dialog.showMessageBox(win, options) : dialog.showMessageBox(options);
}

function startBackend() {
  const command = backendCommand();
  writeLog("electron", `backendCommand=${command.command} ${command.args.join(" ")}${os.EOL}`);

  const child = spawn(command.command, command.args, {
    cwd: command.cwd,
    env: { ...process.env, PATH: backendPath(process.env.PATH, os.homedir(), fs.existsSync) },
    stdio: ["ignore", "pipe", "pipe"],
  });

  child.stdout?.on("data", (chunk) => {
    writeLog("backend", chunk);
  });
  child.stderr?.on("data", (chunk) => {
    writeLog("backend", chunk);
  });
  return child;
}

function setupLogging() {
  const dir = path.join(app.getPath("userData"), "logs");
  fs.mkdirSync(dir, { recursive: true });
  logPath = path.join(dir, "devdoctor-electron.log");
  logStream = fs.createWriteStream(logPath, { flags: "a" });
  writeLog("electron", `Starting DevDoctor ${new Date().toISOString()}\n`);
  writeLog("electron", `repoRoot=${repoRoot}${os.EOL}`);
}

function closeLogStream() {
  logStream?.end();
  logStream = null;
}

function writeLog(source, chunk) {
  const text = Buffer.isBuffer(chunk) ? chunk.toString("utf8") : String(chunk);
  const prefixed = text
    .split(/\r?\n/)
    .filter((line) => line.length > 0)
    .map((line) => `[${source}] ${line}`)
    .join(os.EOL);
  if (!prefixed) return;
  const line = `${prefixed}${os.EOL}`;
  logStream?.write(line);
  if (source === "backend") process.stdout.write(line);
  else process.stderr.write(line);
}

function installAppMenu() {
  const template = [
    {
      label: "DevDoctor",
      submenu: [
        { role: "about" },
        { type: "separator" },
        {
          label: "Open Logs",
          click: () => openLogs(),
        },
        { type: "separator" },
        { role: "quit" },
      ],
    },
    {
      label: "View",
      submenu: [
        { role: "reload" },
        { role: "forceReload" },
        { role: "toggleDevTools" },
        { type: "separator" },
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
      ],
    },
    {
      label: "Window",
      submenu: [{ role: "minimize" }, { role: "close" }],
    },
    {
      label: "Help",
      submenu: [
        ...(process.platform === "darwin"
          ? [
              {
                label: "Full Disk Access...",
                click: () => showFullDiskAccessHelp(),
              },
            ]
          : []),
        {
          label: "Open Logs",
          click: () => openLogs(),
        },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

// On the first successful launch (per userData profile), surface the Full Disk
// Access guidance once so a fresh install knows why some folders may be skipped.
// A marker file keeps it to a single prompt; any failure here is non-fatal.
async function maybeShowFirstRunFullDiskAccess() {
  if (process.platform !== "darwin") return;
  const marker = path.join(app.getPath("userData"), ".first-run-complete");
  try {
    if (fs.existsSync(marker)) return;
    fs.writeFileSync(marker, `${new Date().toISOString()}${os.EOL}`);
  } catch (error) {
    writeLog("electron", `First-run marker check failed: ${error.message}\n`);
    return;
  }
  await showFullDiskAccessHelp();
}

async function showFullDiskAccessHelp() {
  const result = await showMessageBox(fullDiskAccessDialogOptions());
  if (result.response === 0) {
    void shell.openExternal(FULL_DISK_ACCESS_SETTINGS_URL);
  }
}

function openLogs() {
  if (!logPath) return;
  void shell.openPath(logPath).then((error) => {
    if (!error) return;
    writeLog("electron", `Failed to open log file: ${error}\n`);
  });
}

function startupHint() {
  if (app.isPackaged) {
    return ` Expected bundled backend at ${bundledBackendPath}. Build the backend executable before packaging.`;
  }
  return " Make sure `uv` is installed and available on PATH, then run `uv run devdoctor serve --port 0 --no-browser` from the repository to inspect backend startup errors.";
}

function backendCommand() {
  if (app.isPackaged) {
    if (!fs.existsSync(bundledBackendPath)) {
      throw new Error(`Bundled backend executable not found at ${bundledBackendPath}.`);
    }
    return {
      command: bundledBackendPath,
      args: serveArgs,
      cwd: path.dirname(bundledBackendPath),
    };
  }
  return {
    command: "uv",
    args: ["run", "devdoctor", ...serveArgs],
    cwd: repoRoot,
  };
}

function backendExecutableName() {
  return process.platform === "win32" ? "devdoctor.exe" : "devdoctor";
}
