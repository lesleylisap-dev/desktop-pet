'use strict';
/**
 * Secretary module — Python FastAPI backend process manager + panel window.
 * Loaded once at the end of main.js.
 */

const { app, BrowserWindow, ipcMain, screen, shell } = require('electron');
const { spawn } = require('child_process');
const { EventEmitter } = require('events');
const http = require('http');
const path = require('path');
const fs = require('fs');

const BACKEND_PORT = 7789;
const BACKEND_URL = `http://127.0.0.1:${BACKEND_PORT}`;
const BACKEND_SCRIPT = path.join(__dirname, '..', 'backend', 'main.py');

let secretaryWin = null;
let _backendShouldRun = true;
let backendProc = null;
let _sseRetryTimer = null;
const events = new EventEmitter();

// ── Read Claude env vars (ANTHROPIC_AUTH_TOKEN etc.) from ~/.claude/settings.json ──
function loadClaudeEnv() {
  try {
    const settingsPath = path.join(require('os').homedir(), '.claude', 'settings.json');
    const settings = JSON.parse(fs.readFileSync(settingsPath, 'utf8'));
    return settings.env || {};
  } catch {
    return {};
  }
}

// ── Backend process ──
const BACKEND_LOG = path.join(__dirname, '..', 'backend', 'data', 'backend.log');

// ── Find Python executable (Electron's PATH may not include Python) ──
function findPythonExe() {
  if (process.platform !== 'win32') return 'python3';
  // Try common Windows install locations before relying on PATH
  const localApp = process.env.LOCALAPPDATA || '';
  const userProfile = process.env.USERPROFILE || '';
  const candidates = [];
  for (const ver of ['Python313', 'Python312', 'Python311', 'Python310']) {
    candidates.push(
      path.join(localApp, 'Programs', 'Python', ver, 'pythonw.exe'),
      path.join(localApp, 'Programs', 'Python', ver, 'python.exe'),
      path.join('C:\\', ver, 'pythonw.exe'),
      path.join('C:\\', ver, 'python.exe'),
    );
  }
  candidates.push(
    path.join(userProfile, 'AppData', 'Local', 'Microsoft', 'WindowsApps', 'python.exe'),
  );
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  // Fall back to PATH
  return 'pythonw';
}

function spawnBackendWith(pythonExe, spawnEnv) {
  // Ensure log dir exists
  const logDir = path.dirname(BACKEND_LOG);
  if (!fs.existsSync(logDir)) fs.mkdirSync(logDir, { recursive: true });
  const logFd = fs.openSync(BACKEND_LOG, 'a');

  const proc = spawn(pythonExe, [BACKEND_SCRIPT], {
    env: spawnEnv,
    detached: false,
    stdio: ['ignore', logFd, logFd],
  });
  fs.close(logFd, () => {});
  fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] spawned ${pythonExe} PID=${proc.pid}\n`);
  proc.on('exit', (code, signal) => {
    fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] process exited code=${code} signal=${signal}\n`);
  });
  proc.on('error', (e) => {
    fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] spawn error: ${e.code} ${e.message}\n`);
  });
  return proc;
}

function startBackend() {
  // Ensure log dir exists before any appendFileSync
  const logDir = path.dirname(BACKEND_LOG);
  if (!fs.existsSync(logDir)) fs.mkdirSync(logDir, { recursive: true });

  const exists = fs.existsSync(BACKEND_SCRIPT);
  fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] startBackend called. BACKEND_SCRIPT=${BACKEND_SCRIPT} exists=${exists}\n`);
  if (!exists) {
    console.warn('[secretary] backend/main.py not found, skipping');
    return;
  }
  const claudeEnv = loadClaudeEnv();
  const spawnEnv = { ...process.env, ...claudeEnv, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' };
  const pythonExe = findPythonExe();
  fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] using python: ${pythonExe}\n`);
  backendProc = spawnBackendWith(pythonExe, spawnEnv);
  backendProc.on('error', (e) => {
    fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] backendProc error: ${e.code} ${e.message}\n`);
  });
  backendProc.on('exit', (code) => {
    if (code !== 0) {
      fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] backendProc exited code=${code}\n`);
    }
    backendProc = null;
    if (_backendShouldRun) {
      fs.appendFileSync(BACKEND_LOG, `[${new Date().toISOString()}] auto-restarting backend in 2s\n`);
      setTimeout(() => { if (_backendShouldRun && !backendProc) startBackend(); }, 2000);
    }
  });
}

function stopBackend() {
  if (backendProc) {
    const pid = backendProc.pid;
    backendProc = null;
    if (pid) {
      // On Windows, .kill() may not terminate pythonw.exe reliably; use taskkill to force.
      // Use async exec so before-quit returns immediately and releases the single-instance lock promptly.
      if (process.platform === 'win32') {
        try { require('child_process').exec(`taskkill /F /T /PID ${pid}`); } catch {}
      } else {
        try { process.kill(pid, 'SIGTERM'); } catch {}
      }
    }
  }
}

// ── Poll /health until ready, then start SSE ──
function killStaleBackend() {
  // Kill any process already listening on the backend port before starting a new one.
  if (process.platform !== 'win32') return;
  try {
    const { execSync } = require('child_process');
    const out = execSync(
      `for /f "tokens=5" %a in ('netstat -ano ^| findstr :${BACKEND_PORT}.*LISTENING') do @echo %a`,
      { shell: 'cmd.exe', stdio: ['ignore', 'pipe', 'ignore'] }
    ).toString().trim();
    if (out && /^\d+$/.test(out)) {
      try { execSync(`taskkill /F /T /PID ${out}`, { stdio: 'ignore' }); } catch {}
    }
  } catch {}
}
function waitForBackend(retries = 30) {
  http.get(`${BACKEND_URL}/health`, (res) => {
    if (res.statusCode === 200) {
      subscribeSSE();
    } else if (retries > 0) {
      setTimeout(() => waitForBackend(retries - 1), 1000);
    }
    res.resume();
  }).on('error', () => {
    if (retries > 0) setTimeout(() => waitForBackend(retries - 1), 1000);
  });
}

// ── SSE subscription → forward events to all Electron windows ──
function subscribeSSE() {
  if (_sseRetryTimer) { clearTimeout(_sseRetryTimer); _sseRetryTimer = null; }
  const req = http.get(`${BACKEND_URL}/events`, (res) => {
    let buf = '';
    res.on('data', (chunk) => {
      buf += chunk.toString();
      const lines = buf.split('\n');
      buf = lines.pop();
      for (const line of lines) {
        if (!line.startsWith('data:')) continue;
        try {
          const ev = JSON.parse(line.slice(5).trim());
          events.emit('event', ev);
          broadcastToWindows('secretary:event', ev);
        } catch {}
      }
    });
    res.on('end', () => { _sseRetryTimer = setTimeout(subscribeSSE, 3000); });
    res.on('error', () => { _sseRetryTimer = setTimeout(subscribeSSE, 3000); });
  });
  req.on('error', () => { _sseRetryTimer = setTimeout(subscribeSSE, 5000); });
  req.end();
}

function broadcastToWindows(channel, payload) {
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) {
      try { win.webContents.send(channel, payload); } catch {}
    }
  }
}

// ── Secretary panel window ──
function computePosition(petBounds) {
  const panelW = 360;
  const panelH = 520;
  const GAP = 12;
  if (petBounds) {
    const mid = { x: petBounds.x + petBounds.width / 2, y: petBounds.y + petBounds.height / 2 };
    const wa = screen.getDisplayNearestPoint(mid).workArea;
    const spaceLeft = petBounds.x - wa.x;
    let x = (spaceLeft >= panelW + GAP)
      ? petBounds.x - panelW - GAP
      : petBounds.x + petBounds.width + GAP;
    x = Math.max(wa.x, Math.min(x, wa.x + wa.width - panelW));
    const y = Math.max(wa.y, Math.min(petBounds.y, wa.y + wa.height - panelH));
    return { x, y, panelW, panelH };
  }
  const wa = screen.getPrimaryDisplay().workArea;
  return {
    x: wa.x + wa.width - panelW - 140,
    y: wa.y + wa.height - panelH - 60,
    panelW, panelH,
  };
}

function show(petBounds) {
  const { x, y, panelW, panelH } = computePosition(petBounds);

  if (secretaryWin && !secretaryWin.isDestroyed()) {
    secretaryWin.setBounds({ x, y, width: panelW, height: panelH });
    secretaryWin.show();
    secretaryWin.focus();
    return;
  }

  secretaryWin = new BrowserWindow({
    width: panelW,
    height: panelH,
    x,
    y,
    frame: false,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    transparent: false,
    backgroundColor: '#1e1e2e',
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  secretaryWin.loadFile(
    path.join(__dirname, '..', 'renderer', 'secretary', 'panel.html')
  );

  secretaryWin.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });

  secretaryWin.on('blur', () => {
    if (secretaryWin && !secretaryWin.isDestroyed()) secretaryWin.hide();
  });
  secretaryWin.on('closed', () => { secretaryWin = null; });
}

// ── IPC ──
ipcMain.on('secretary:open', (_event, petBounds) => {
  show(petBounds || null);
});

// ── Lifecycle ──
app.whenReady().then(() => {
  // Kill any stale backend, then wait briefly for OS to release the port before spawning a new one.
  killStaleBackend();
  setTimeout(() => {
    startBackend();
    waitForBackend();
  }, 300);
});

app.on('before-quit', () => {
  _backendShouldRun = false;
  if (_sseRetryTimer) clearTimeout(_sseRetryTimer);
  stopBackend();
  // Release the single-instance lock immediately so a quickly-relaunched instance
  // can acquire it before this process fully terminates.
  try { app.releaseSingleInstanceLock(); } catch {}
});

module.exports = { show, events };
