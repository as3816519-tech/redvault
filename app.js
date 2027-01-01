import { createPublisherUI } from './publish.js';
import { createBrowseUI } from './browse.js';

const RV = window.RVHost;
const OUT_ROOT = '/sdcard/Download/RedditVideos';
const STATE_DIR = `${OUT_ROOT}/.vault-state`;
const IPC_DIR = `${STATE_DIR}/ipc`;
const JOB_FILE = `${STATE_DIR}/job.json`;
const VIDEO_EXTS = ['.mp4', '.m4v', '.webm', '.mov', '.mkv'];
const GIF_EXTS = ['.gif'];
const IMAGE_EXTS = ['.jpg', '.jpeg', '.png', '.webp'];

const prefs = {
  targetMode: RV.storage.get('targetMode', 'user'),
  quality: RV.storage.get('quality', 'best'),
  sort: RV.storage.get('sort', 'default'),
  timeRange: RV.storage.get('timeRange', 'all'),
  minScore: RV.storage.get('minScore', 0),
  maxAgeDays: RV.storage.get('maxAgeDays', 0),
  includeKw: RV.storage.get('includeKw', ''),
  excludeKw: RV.storage.get('excludeKw', ''),
  watermarkHandle: RV.storage.get('watermarkHandle', ''),
  favorites: RV.storage.get('favorites', []),
  includeNsfw: RV.storage.get('includeNsfw', true),
  includeImages: RV.storage.get('includeImages', false),
  limit: RV.storage.get('limit', 0),
  skipExisting: RV.storage.get('skipExisting', true),
  saveMeta: RV.storage.get('saveMeta', false),
  notifyDone: RV.storage.get('notifyDone', true),
  lastUrl: RV.storage.get('lastUrl', ''),
};

const state = {
  tab: 'grab',
  termSessionId: RV.storage.get('termSessionId', ''),
  termSessionVerified: false,
  shellQueue: Promise.resolve(),
  engineSynced: false,
  studioSynced: false,
  lastIpcSweep: 0,
  pollingTimer: null,
  lastJobId: null,
  notifiedJobId: RV.storage.get('notifiedJobId', ''),
  lastScan: null,
  currentFolder: null,
  currentFiles: [],
  vaultFilter: 'all',
  vaultQuery: '',
  vaultSort: 'newest',
  selectMode: false,
  selectedPaths: new Set(),
  postedLog: {},
  probe: null,
  logsOpen: false,
};

const $ = (id) => document.getElementById(id);

function shellQuote(s) {
  return `'${String(s).replace(/'/g, "'\\''")}'`;
}

function stripAnsi(text) {
  return String(text || '').replace(/\x1b\[[0-9;]*[A-Za-z]/g, '');
}

function extractJson(text) {
  const clean = stripAnsi(text).trim();
  if (!clean) return null;
  let obj = null;
  try {
    obj = JSON.parse(clean);
  } catch {}
  if (!obj) {
    const lines = clean.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    for (let i = lines.length - 1; i >= 0; i -= 1) {
      const l = lines[i];
      if (l.startsWith('{') && l.endsWith('}')) {
        try {
          obj = JSON.parse(l);
          break;
        } catch {}
      }
    }
  }
  if (!obj) {
    const firstBrace = clean.indexOf('{');
    const lastBrace = clean.lastIndexOf('}');
    if (firstBrace >= 0 && lastBrace > firstBrace) {
      try {
        obj = JSON.parse(clean.slice(firstBrace, lastBrace + 1));
      } catch {}
    }
  }
  if (obj && typeof obj === 'object' && !('ok' in obj)) {
    for (const key of ['stdout', 'output', 'result']) {
      if (typeof obj[key] === 'string' && obj[key].trim()) {
        const inner = extractJson(obj[key]);
        if (inner && typeof inner === 'object') return inner;
      }
    }
  }
  return obj;
}

function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1073741824) return `${(n / 1048576).toFixed(1)} MB`;
  return `${(n / 1073741824).toFixed(2)} GB`;
}

function classifyFile(name) {
  const low = name.toLowerCase();
  if (VIDEO_EXTS.some((e) => low.endsWith(e))) return 'video';
  if (GIF_EXTS.some((e) => low.endsWith(e))) return 'gif';
  if (IMAGE_EXTS.some((e) => low.endsWith(e))) return 'image';
  return null;
}

function savePref(key, val) {
  prefs[key] = val;
  RV.storage.set(key, val);
}

function setStatusBar() {
  try {
    RV.ui.statusBar({ color: 'var(--rv-background)' });
  } catch {}
}

function makeEl(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}

function makeSvg(paths, viewBox = '0 0 24 24', fill = 'none', strokeWidth = '2') {
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('viewBox', viewBox);
  svg.setAttribute('fill', fill);
  if (fill === 'none') {
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', strokeWidth);
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
  }
  for (const d of paths) {
    const p = document.createElementNS(NS, 'path');
    p.setAttribute('d', d);
    svg.appendChild(p);
  }
  return svg;
}

/* ---------------- Permissions & terminal_mcp bridge ---------------- */

function queryPerm(name) {
  try {
    return RV.permissions.query(name);
  } catch {
    return 'undeclared';
  }
}

async function checkPermissions() {
  return {
    term: queryPerm('mcp:terminal_mcp'),
    stor: queryPerm(`storage:${OUT_ROOT}`),
    notif: queryPerm('notifications'),
    clip: queryPerm('clipboard'),
  };
}

async function requestNeededPermissions({ includeOptional = false } = {}) {
  const perms = await checkPermissions();
  if (perms.term !== 'granted') {
    await RV.permissions.request('mcp:terminal_mcp').catch(() => 'denied');
  }
  if (perms.stor !== 'granted') {
    await RV.permissions.request(`storage:${OUT_ROOT}`).catch(() => 'denied');
  }
  if (includeOptional) {
    if (perms.notif !== 'granted') {
      await RV.permissions.request('notifications').catch(() => 'denied');
    }
    if (perms.clip !== 'granted') {
      await RV.permissions.request('clipboard').catch(() => 'denied');
    }
  }
  await updatePermBanner();
  return checkPermissions();
}

async function updatePermBanner() {
  const p = await checkPermissions();
  const missing = p.term !== 'granted' || p.stor !== 'granted';
  $('perm-banner').hidden = !missing;
  if (missing) {
    const names = [];
    if (p.term !== 'granted') names.push('terminal_mcp');
    if (p.stor !== 'granted') names.push('Downloads/RedditVideos');
    $('perm-banner-body').textContent = `Allow ${names.join(' and ')} so RedVault can run yt-dlp and save videos.`;
  }
}

function mcpText(r) {
  return (r?.content || [])
    .filter((c) => c.type === 'text')
    .map((c) => c.text)
    .join('\n');
}

function parseSessionIds(rawText) {
  const clean = stripAnsi(rawText).trim();
  const ids = [];
  const addId = (v) => {
    const s = String(v || '').trim();
    if (s && s !== 'null' && s !== 'undefined' && !ids.includes(s)) ids.push(s);
  };
  try {
    const data = JSON.parse(clean);
    const list = Array.isArray(data)
      ? data
      : Array.isArray(data?.sessions)
      ? data.sessions
      : data && typeof data === 'object'
      ? [data]
      : [];
    for (const item of list) {
      if (typeof item === 'string') addId(item);
      else if (item && typeof item === 'object') {
        addId(item.session_id ?? item.sessionId ?? item.id ?? item.name);
        if (item.session && typeof item.session === 'object') {
          addId(item.session.session_id ?? item.session.id);
        }
      }
    }
  } catch {}
  if (ids.length === 0) {
    const patterns = [
      /"(?:session_id|sessionId|id)"\s*:\s*"([^"]+)"/gi,
      /session[_\s-]*(?:id)?\s*[:=]\s*([A-Za-z0-9._:-]+)/gi,
      /\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b/gi,
    ];
    for (const re of patterns) {
      let m;
      while ((m = re.exec(clean)) !== null) {
        addId(m[1]);
      }
    }
  }
  return ids;
}

function withTimeout(promise, ms, label) {
  return Promise.race([
    promise,
    new Promise((_, reject) => setTimeout(() => reject(new Error(`${label} timed out (${Math.round(ms / 1000)}s)`)), ms)),
  ]);
}

async function ensureTerminalSession({ forceNew = false } = {}) {
  const p = queryPerm('mcp:terminal_mcp');
  if (p !== 'granted') {
    const res = await RV.permissions.request('mcp:terminal_mcp');
    if (res !== 'granted') {
      throw new Error('Allow terminal permission to run yt-dlp.');
    }
  }

  if (!forceNew && state.termSessionId && state.termSessionVerified) {
    return state.termSessionId;
  }

  if (!forceNew) {
    const listRes = await withTimeout(
      RV.mcp.call('terminal_mcp', 'terminal_list_sessions', {}),
      8000,
      'terminal_list_sessions'
    ).catch((e) => {
      console.error('list_sessions err:', e?.message || String(e));
      return null;
    });
    const listText = listRes ? mcpText(listRes) : '';
    const liveIds = listRes && !listRes.isError ? parseSessionIds(listText) : [];
    if (state.termSessionId && liveIds.includes(state.termSessionId)) {
      state.termSessionVerified = true;
      return state.termSessionId;
    }
  }

  const createRes = await withTimeout(
    RV.mcp.call('terminal_mcp', 'terminal_create_session', {}),
    10000,
    'terminal_create_session'
  );
  const createText = mcpText(createRes);
  if (createRes?.isError) {
    throw new Error(createText || 'Could not create terminal session.');
  }
  let createdIds = parseSessionIds(createText);
  if (createdIds.length === 0) {
    const listRes = await withTimeout(
      RV.mcp.call('terminal_mcp', 'terminal_list_sessions', {}),
      8000,
      'terminal_list_sessions'
    ).catch(() => null);
    const liveIds = listRes && !listRes.isError ? parseSessionIds(mcpText(listRes)) : [];
    createdIds = liveIds.slice(-1);
  }
  const sid = createdIds[0];
  if (!sid) {
    throw new Error(`Could not determine terminal session ID from: ${createText.slice(0, 140)}`);
  }
  state.termSessionId = sid;
  state.termSessionVerified = true;
  RV.storage.set('termSessionId', sid);
  await new Promise((r) => setTimeout(r, 900));
  return sid;
}

async function sendToTerminal(command) {
  let sid = await ensureTerminalSession();
  let res = await RV.mcp.call('terminal_mcp', 'terminal_send_command', {
    session_id: sid,
    command,
    append_enter: true,
  });
  let text = mcpText(res);
  if (res?.isError && /session not found|no such session|invalid session/i.test(text)) {
    state.termSessionId = '';
    state.termSessionVerified = false;
    RV.storage.set('termSessionId', '');
    sid = await ensureTerminalSession({ forceNew: true });
    res = await RV.mcp.call('terminal_mcp', 'terminal_send_command', {
      session_id: sid,
      command,
      append_enter: true,
    });
    text = mcpText(res);
  }
  if (res?.isError) {
    throw new Error(text || 'Failed to send command to terminal.');
  }
  return text;
}

function runShell(command, { timeoutMs = 45000 } = {}) {
  const job = () => executeShellIpc(command, timeoutMs);
  const next = state.shellQueue.then(job, job);
  state.shellQueue = next.then(() => undefined, () => undefined);
  return next;
}

async function executeShellIpc(command, timeoutMs) {
  const storPerm = queryPerm(`storage:${OUT_ROOT}`);
  if (storPerm !== 'granted') {
    const req = await RV.permissions.request(`storage:${OUT_ROOT}`).catch(() => 'denied');
    if (req !== 'granted') {
      throw new Error('Allow Downloads/RedditVideos storage permission first.');
    }
  }
  await RV.fs.mkdir(IPC_DIR).catch(() => {});

  // Periodically sweep orphaned IPC files older than 2 minutes
  if (Date.now() - state.lastIpcSweep > 60000) {
    state.lastIpcSweep = Date.now();
    RV.fs.list(IPC_DIR).then((items) => {
      const cutoff = Date.now() - 120000;
      for (const it of items || []) {
        if (it.type === 'file' && (it.mtime || 0) < cutoff) {
          RV.fs.delete(it.path).catch(() => {});
        }
      }
    }).catch(() => {});
  }

  const callId = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  const outFile = `${IPC_DIR}/out_${callId}.txt`;
  const tmpFile = `${outFile}.tmp`;
  const doneFile = `${IPC_DIR}/done_${callId}.flag`;
  const wrapped = ` mkdir -p ${shellQuote(IPC_DIR)} && ( ${command} ) > ${shellQuote(tmpFile)} 2>&1; __rv_rc=$?; mv ${shellQuote(tmpFile)} ${shellQuote(outFile)}; printf '%s' "$__rv_rc" > ${shellQuote(doneFile)}`;

  await sendToTerminal(wrapped);

  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 220));
    const finished = await RV.fs.exists(doneFile).catch(() => false);
    if (finished) {
      const output = await RV.fs.read(outFile).catch(() => '');
      RV.fs.delete(doneFile).catch(() => {});
      RV.fs.delete(outFile).catch(() => {});
      return output;
    }
  }
  throw new Error(`Command timed out after ${Math.round(timeoutMs / 1000)}s waiting for terminal.`);
}

async function ensureEngineScript() {
  if (state.engineSynced) return;
  const check = await runShell(
    'if [ -f "$HOME/redvault/engine.py" ]; then echo DEV; elif [ -f "$HOME/.local/share/redvault/engine.py" ]; then echo INSTALLED; else echo MISSING; fi',
    { timeoutMs: 20000 }
  );
  if (check.includes('DEV') || check.includes('INSTALLED')) {
    state.engineSynced = true;
    return;
  }
  // Fallback when scripts are bundled in assets only
  const resp = await fetch('/engine.py');
  if (!resp.ok) throw new Error('Bundled engine.py could not be loaded.');
  const src = await resp.text();
  const b64 = btoa(unescape(encodeURIComponent(src)));
  await runShell(
    'mkdir -p "$HOME/.local/share/reddit-vault" && : > "$HOME/.local/share/redvault/engine.py.b64"',
    { timeoutMs: 15000 }
  );
  const chunkSize = 2400;
  for (let i = 0; i < b64.length; i += chunkSize) {
    const chunk = b64.slice(i, i + chunkSize);
    await runShell(`printf '%s' ${shellQuote(chunk)} >> "$HOME/.local/share/redvault/engine.py.b64"`, { timeoutMs: 15000 });
  }
  await runShell(
    'base64 -d "$HOME/.local/share/redvault/engine.py.b64" > "$HOME/.local/share/redvault/engine.py" && rm -f "$HOME/.local/share/redvault/engine.py.b64" && chmod +x "$HOME/.local/share/redvault/engine.py"',
    { timeoutMs: 15000 }
  );
  state.engineSynced = true;
}

async function callEngine(argsList, { timeoutMs = 45000 } = {}) {
  await ensureEngineScript();
  const quotedArgs = argsList.map(shellQuote).join(' ');
  const cmd = `ENGINE="$HOME/redvault/engine.py"; [ -f "$ENGINE" ] || ENGINE="$HOME/.local/share/redvault/engine.py"; python3 "$ENGINE" ${quotedArgs}`;
  const out = await runShell(cmd, { timeoutMs });
  const parsed = extractJson(out);
  if (!parsed) {
    throw new Error(`Unexpected engine output: ${stripAnsi(out).slice(0, 200)}`);
  }
  return parsed;
}

async function ensureStudioScript() {
  if (state.studioSynced) return;
  const check = await runShell(
    'if [ -f "$HOME/redvault/studio.py" ]; then echo DEV; elif [ -f "$HOME/.local/share/redvault/studio.py" ]; then echo INSTALLED; else echo MISSING; fi',
    { timeoutMs: 20000 }
  );
  if (check.includes('DEV') || check.includes('INSTALLED')) {
    state.studioSynced = true;
    return;
  }
  const resp = await fetch('/studio.py');
  if (!resp.ok) throw new Error('Bundled studio.py could not be loaded.');
  const src = await resp.text();
  const b64 = btoa(unescape(encodeURIComponent(src)));
  await runShell('mkdir -p "$HOME/.local/share/reddit-vault" && : > "$HOME/.local/share/redvault/studio.py.b64"', { timeoutMs: 15000 });
  for (let i = 0; i < b64.length; i += 2400) {
    await runShell(`printf '%s' ${shellQuote(b64.slice(i, i + 2400))} >> "$HOME/.local/share/redvault/studio.py.b64"`, { timeoutMs: 15000 });
  }
  await runShell(
    'base64 -d "$HOME/.local/share/redvault/studio.py.b64" > "$HOME/.local/share/redvault/studio.py" && rm -f "$HOME/.local/share/redvault/studio.py.b64" && chmod +x "$HOME/.local/share/redvault/studio.py"',
    { timeoutMs: 15000 }
  );
  state.studioSynced = true;
}

async function callStudio(argsList, { timeoutMs = 180000 } = {}) {
  await ensureStudioScript();
  const quoted = argsList.map(shellQuote).join(' ');
  const cmd = `STUDIO="$HOME/redvault/studio.py"; [ -f "$STUDIO" ] || STUDIO="$HOME/.local/share/redvault/studio.py"; python3 "$STUDIO" --root ${shellQuote(OUT_ROOT)} ${quoted}`;
  const out = await runShell(cmd, { timeoutMs });
  const parsed = extractJson(out);
  if (!parsed) throw new Error(`Unexpected studio output: ${stripAnsi(out).slice(0, 200)}`);
  return parsed;
}

/* ---------------- Auth & Engine Status UI ---------------- */

function renderAuthStatus(auth) {
  const dot = $('auth-dot');
  const pill = $('auth-pill-label');
  const summary = $('settings-auth-summary');
  dot.classList.remove('is-ok', 'is-err');

  if (!auth) {
    pill.textContent = 'Check';
    summary.textContent = 'Tap Re-check to inspect saved credentials.';
    return;
  }

  if (auth.mode === 'oauth') {
    dot.classList.add('is-ok');
    pill.textContent = 'OAuth';
    summary.textContent = `OAuth active (Client ID: ${auth.oauth_client_id_hint}). NSFW included.`;
  } else if (auth.mode === 'cookies') {
    if (auth.has_session_cookie) {
      dot.classList.add('is-ok');
      pill.textContent = 'Cookies';
    } else {
      pill.textContent = 'Partial';
    }
    const over = auth.has_over18_cookie ? 'over18=1 active' : 'over18=1 auto-added';
    summary.textContent = `Cookies saved (${auth.cookie_names.slice(0, 6).join(', ')}) · ${over}.`;
  } else {
    dot.classList.add('is-err');
    pill.textContent = 'No auth';
    summary.textContent = 'No Reddit cookies or OAuth saved. Reddit blocks anonymous profile requests (HTTP 403).';
  }
}

async function renderEngineStatus(probe, permsOverride) {
  const list = $('engine-status-list');
  list.textContent = '';
  const perms = permsOverride || (await checkPermissions());

  const rows = [
    {
      k: 'terminal_mcp permission',
      v: perms.term === 'granted' ? 'Granted' : perms.term,
      cls: perms.term === 'granted' ? 'is-ok' : 'is-err',
    },
    {
      k: 'Downloads/RedditVideos',
      v: perms.stor === 'granted' ? 'Read & write' : perms.stor,
      cls: perms.stor === 'granted' ? 'is-ok' : 'is-err',
    },
    {
      k: 'yt-dlp',
      v: probe?.ytdlp_version || (probe ? 'Missing' : 'Checking...'),
      cls: probe?.ytdlp_version ? 'is-ok' : probe ? 'is-err' : 'is-warn',
    },
    {
      k: 'ffmpeg',
      v: probe?.ffmpeg_path ? 'Ready' : probe ? 'Missing' : 'Checking...',
      cls: probe?.ffmpeg_path ? 'is-ok' : probe ? 'is-err' : 'is-warn',
    },
    {
      k: 'Notifications',
      v: perms.notif === 'granted' ? 'Allowed' : perms.notif,
      cls: perms.notif === 'granted' ? 'is-ok' : 'is-warn',
    },
  ];

  for (const r of rows) {
    const li = makeEl('li', 'rv-status-item');
    li.appendChild(makeEl('span', 'rv-status-key', r.k));
    li.appendChild(makeEl('span', `rv-status-val ${r.cls}`, r.v));
    list.appendChild(li);
  }
}

async function runProbe({ interactive = false } = {}) {
  await updatePermBanner();
  const perms = await checkPermissions();
  await renderEngineStatus(state.probe, perms);
  if (perms.term !== 'granted') {
    if (interactive) {
      await requestNeededPermissions();
      return runProbe({ interactive: false });
    }
    renderAuthStatus(null);
    return;
  }
  try {
    const res = await callEngine(['probe', '--out', OUT_ROOT]);
    state.probe = res;
    renderAuthStatus(res.auth);
    await renderEngineStatus(res, perms);
    if (res.active_pid) {
      startPollingJob({ fromProbe: true });
    } else {
      await loadLastJobOnce({ allowRunning: false });
    }
    if ((res.failed_count || 0) > 0) {
      $('btn-retry-failed').hidden = false;
      $('btn-retry-failed').textContent = `Retry failed (${res.failed_count})`;
    }
  } catch (e) {
    console.error('probe error:', e?.message || String(e));
    renderAuthStatus(null);
    if (interactive) {
      RV.ui.toast(e.message || 'Engine probe failed', { long: true });
    }
  }
}

/* ---------------- Grab Tab (Scan + Download) ---------------- */

function showGrabError(title, body, showSettingsBtn = true, opts = {}) {
  $('grab-error').hidden = false;
  $('grab-error-title').textContent = title;
  $('grab-error-body').textContent = body;
  $('btn-error-settings').hidden = !showSettingsBtn;
  const subBtn = $('btn-error-try-sub');
  if (subBtn) {
    const subName = opts && opts.suggestSubreddit ? String(opts.rawName || '').trim() : '';
    subBtn.hidden = !subName;
    subBtn.dataset.sub = subName;
    subBtn.textContent = subName ? `Try r/${subName}` : 'Try Community';
  }
}

function hideGrabError() {
  $('grab-error').hidden = true;
  const subBtn = $('btn-error-try-sub');
  if (subBtn) subBtn.hidden = true;
}

function renderScanResult(res) {
  state.lastScan = res;
  const card = $('scan-card');
  card.hidden = false;
  hideGrabError();

  const targetName = res.target?.subreddit
    ? `r/${res.target.subreddit}`
    : res.target?.username
    ? `u/${res.target.username}`
    : res.target?.folder || 'Media';
  $('scan-title').textContent = targetName;
  $('scan-sub').textContent = `${res.posts_scanned} post(s) checked via ${res.source_used || 'source'}`;

  const stats = $('scan-stats');
  stats.textContent = '';
  const c = res.counts || {};
  const chips = [
    ['Videos', c.video || 0, false],
    ['GIFs', c.gif || 0, false],
    ['Images', c.image || 0, false],
    ['Albums', c.album || 0, false],
    ['NSFW', c.nsfw || 0, true],
    ['Saved', c.archived || 0, false],
  ];
  for (const [label, count, isNsfw] of chips) {
    if (count > 0 || label === 'Videos' || label === 'GIFs') {
      const chip = makeEl('span', `rv-stat-chip${isNsfw ? ' is-nsfw' : ''}`, `${label}: ${count}`);
      stats.appendChild(chip);
    }
  }

  const warn = $('scan-warning');
  if (Array.isArray(res.warnings) && res.warnings.length > 0) {
    warn.hidden = false;
    warn.textContent = 'Used public archive fallback because Reddit blocked direct access. For the newest posts, add cookies in Settings.';
  } else {
    warn.hidden = true;
  }

  const list = $('scan-preview-list');
  list.textContent = '';
  for (const it of res.preview || []) {
    const li = makeEl('li', 'rv-preview-item');
    li.appendChild(makeEl('span', 'rv-preview-title', it.title || it.key));
    const tags = makeEl('span', 'rv-preview-tags');
    if (it.nsfw) tags.appendChild(makeEl('span', 'rv-mini-tag is-nsfw', '18+'));
    tags.appendChild(makeEl('span', 'rv-mini-tag', it.source || it.kind));
    if (it.archived) tags.appendChild(makeEl('span', 'rv-mini-tag', 'Saved'));
    li.appendChild(tags);
    list.appendChild(li);
  }
}

function setBusyButtons(busy) {
  $('btn-scan').disabled = busy;
  $('btn-download').disabled = busy;
}

function normalizeTargetInput(raw) {
  const s = String(raw || '').trim();
  if (!s) return '';
  if (/^https?:\/\//i.test(s) || /^(?:www\.|old\.|new\.|sh\.|v\.|i\.)?(?:reddit\.com|redd\.it|redgifs\.com|imgur\.com|streamable\.com)\//i.test(s)) {
    return s;
  }
  if (/^(?:@|\/?u\/|\/?user\/|\/?r\/)/i.test(s)) {
    return s;
  }
  return prefs.targetMode === 'subreddit' ? `r/${s}` : s;
}

function activeRawTarget() {
  if (prefs.targetMode === 'batch') {
    return ($('input-batch').value || '').trim();
  }
  return ($('input-url').value || '').trim();
}

function appendFilterArgs(args) {
  if (prefs.sort === 'top') {
    args.push('--sort', 'top', '--time-range', prefs.timeRange || 'all');
  }
  const ms = Number(prefs.minScore) || 0;
  if (ms > 0) args.push('--min-score', String(ms));
  const mad = Number(prefs.maxAgeDays) || 0;
  if (mad > 0) args.push('--max-age-days', String(mad));
  const inc = String(prefs.includeKw || '').trim();
  if (inc) args.push('--include-kw', inc);
  const exc = String(prefs.excludeKw || '').trim();
  if (exc) args.push('--exclude-kw', exc);
}

function updateFilterBadge() {
  const active =
    Number(prefs.minScore) > 0 ||
    Number(prefs.maxAgeDays) > 0 ||
    Boolean(String(prefs.includeKw || '').trim()) ||
    Boolean(String(prefs.excludeKw || '').trim());
  const badge = $('filters-active-badge');
  if (badge) badge.hidden = !active;
}

function buildCliCommand(overrideTarget) {
  const raw = overrideTarget || activeRawTarget() || '<username>';
  const url = prefs.targetMode === 'batch' ? raw : (normalizeTargetInput(raw) || '<username>');
  const args = [
    'python3', '-u', '"$HOME/redvault/engine.py"', 'download',
    '--url', shellQuote(url),
    '--out', shellQuote(OUT_ROOT),
    '--quality', shellQuote(prefs.quality),
    '--limit', String(prefs.limit),
  ];
  if (prefs.includeImages) args.push('--include-images');
  if (!prefs.includeNsfw) args.push('--no-nsfw');
  if (!prefs.skipExisting) args.push('--no-skip-existing');
  if (prefs.saveMeta) args.push('--save-meta');
  if (prefs.sort === 'top') args.push('--sort', 'top', '--time-range', prefs.timeRange || 'all');
  if (Number(prefs.minScore) > 0) args.push('--min-score', String(Number(prefs.minScore)));
  if (Number(prefs.maxAgeDays) > 0) args.push('--max-age-days', String(Number(prefs.maxAgeDays)));
  if (String(prefs.includeKw || '').trim()) args.push('--include-kw', shellQuote(String(prefs.includeKw).trim()));
  if (String(prefs.excludeKw || '').trim()) args.push('--exclude-kw', shellQuote(String(prefs.excludeKw).trim()));
  return args.join(' ');
}

function renderFavorites() {
  const favs = Array.isArray(prefs.favorites) ? prefs.favorites : [];
  const strip = $('fav-strip');
  const box = $('fav-chips');
  if (!strip || !box) return;
  strip.hidden = favs.length === 0;
  box.textContent = '';
  for (const fav of favs) {
    const chip = makeEl('button', 'rv-fav-chip');
    chip.type = 'button';
    chip.appendChild(document.createTextNode(fav.label || fav.raw));
    const x = makeEl('span', 'rv-fav-x', '×');
    x.setAttribute('aria-label', `Remove ${fav.label || fav.raw}`);
    x.addEventListener('click', (ev) => {
      ev.stopPropagation();
      savePref('favorites', favs.filter((f) => f.raw.toLowerCase() !== fav.raw.toLowerCase()));
      renderFavorites();
      syncStarButton();
    });
    chip.appendChild(x);
    chip.addEventListener('click', () => {
      const modeBtn = document.querySelector(`[data-target-mode="${fav.mode || 'user'}"]`);
      if (modeBtn) modeBtn.click();
      $('input-url').value = fav.label || fav.raw;
      $('btn-clear-url').hidden = false;
      syncStarButton();
      RV.device.haptic('light');
    });
    box.appendChild(chip);
  }
}

function syncStarButton() {
  const btn = $('btn-fav-toggle');
  if (!btn) return;
  const raw = ($('input-url').value || '').trim();
  const norm = normalizeTargetInput(raw).toLowerCase();
  const favs = Array.isArray(prefs.favorites) ? prefs.favorites : [];
  const saved = Boolean(norm && favs.some((f) => f.raw.toLowerCase() === norm || (f.label || '').toLowerCase() === raw.toLowerCase()));
  btn.classList.toggle('is-saved', saved);
}

async function handleScan() {
  const raw = activeRawTarget();
  if (!raw) {
    const msg = prefs.targetMode === 'batch' ? 'Enter one or more targets first' : prefs.targetMode === 'subreddit' ? 'Enter a community name first' : 'Enter a Reddit username first';
    RV.ui.toast(msg);
    (prefs.targetMode === 'batch' ? $('input-batch') : $('input-url')).focus();
    return;
  }
  const url = prefs.targetMode === 'batch' ? raw : normalizeTargetInput(raw);
  if (prefs.targetMode !== 'batch') savePref('lastUrl', raw);
  hideGrabError();
  setBusyButtons(true);
  $('btn-scan').textContent = 'Scanning...';
  RV.device.haptic('light');

  try {
    const perms = await requestNeededPermissions();
    if (perms.term !== 'granted') {
      throw new Error('Terminal permission is required to scan.');
    }
    const args = ['scan', '--url', url, '--out', OUT_ROOT, '--limit', String(prefs.limit)];
    if (prefs.includeImages) args.push('--include-images');
    if (!prefs.includeNsfw) args.push('--no-nsfw');
    appendFilterArgs(args);
    const res = await callEngine(args, { timeoutMs: 120000 });
    if (!res.ok) {
      showGrabError(
        res.error_code === 'AUTH_REQUIRED' ? 'Reddit login required' : 'Scan failed',
        res.error || 'Could not scan that link.',
        res.error_code === 'AUTH_REQUIRED',
        {
          suggestSubreddit:
            res.error_code === 'NOT_FOUND' &&
            prefs.targetMode === 'user' &&
            /^[A-Za-z0-9_]{2,32}$/.test(raw.replace(/^@|^\/?u\//i, '')),
          rawName: raw.replace(/^@|^\/?u\//i, ''),
        }
      );
      return;
    }
    renderScanResult(res);
    RV.ui.toast(`Found ${res.counts?.total || 0} item(s)`);
  } catch (e) {
    showGrabError('Scan failed', e.message || String(e), false);
  } finally {
    setBusyButtons(false);
    $('btn-scan').textContent = 'Scan';
  }
}

async function handleDownload(overrideUrl) {
  const isOverride = typeof overrideUrl === 'string' && overrideUrl.trim().length > 0;
  const raw = isOverride ? overrideUrl.trim() : activeRawTarget();
  if (!raw) {
    const msg = prefs.targetMode === 'batch' ? 'Enter one or more targets first' : prefs.targetMode === 'subreddit' ? 'Enter a community name first' : 'Enter a Reddit username first';
    RV.ui.toast(msg);
    (prefs.targetMode === 'batch' ? $('input-batch') : $('input-url')).focus();
    return;
  }
  const url = (isOverride || prefs.targetMode === 'batch') ? raw : normalizeTargetInput(raw);
  if (!isOverride && prefs.targetMode !== 'batch') savePref('lastUrl', raw);
  hideGrabError();
  setBusyButtons(true);
  $('btn-download').textContent = 'Starting...';
  RV.device.haptic('medium');

  try {
    const perms = await requestNeededPermissions();
    if (perms.term !== 'granted' || perms.stor !== 'granted') {
      throw new Error('Grant terminal_mcp and Downloads/RedditVideos permissions first.');
    }
    const args = [
      'download',
      '--url', url,
      '--out', OUT_ROOT,
      '--quality', prefs.quality,
      '--limit', String(prefs.limit),
      '--detach',
    ];
    if (prefs.includeImages) args.push('--include-images');
    if (!prefs.includeNsfw) args.push('--no-nsfw');
    if (!prefs.skipExisting) args.push('--no-skip-existing');
    if (prefs.saveMeta) args.push('--save-meta');
    appendFilterArgs(args);
    const so = state.lastScan?.scan_options;
    if (
      !isOverride &&
      prefs.targetMode !== 'batch' &&
      so &&
      Boolean(so.include_images) === Boolean(prefs.includeImages) &&
      Boolean(so.include_nsfw) === Boolean(prefs.includeNsfw) &&
      Number(so.limit) === Number(prefs.limit) &&
      String(so.sort || 'default') === String(prefs.sort || 'default') &&
      String(so.time_range || 'all') === String(prefs.timeRange || 'all') &&
      Number(so.min_score || 0) === Number(prefs.minScore || 0) &&
      Number(so.max_age_days || 0) === Number(prefs.maxAgeDays || 0) &&
      String(so.include_kw || '') === String(prefs.includeKw || '').trim() &&
      String(so.exclude_kw || '') === String(prefs.excludeKw || '').trim()
    ) {
      args.push('--use-cached-scan');
    }

    const res = await callEngine(args, { timeoutMs: 120000 });
    if (!res.ok) {
      showGrabError('Could not start download', res.error || 'Unknown error', false);
      setBusyButtons(false);
      $('btn-download').textContent = 'Fetch & Download';
      return;
    }
    $('job-card').hidden = false;
    $('job-status-title').textContent = 'Downloading';
    $('job-message').textContent = 'Worker started...';
    $('job-badge').textContent = 'LIVE';
    $('job-badge').className = 'rv-status-tag';
    $('btn-stop-job').hidden = false;
    $('btn-open-job-folder').hidden = true;
    startPollingJob();
  } catch (e) {
    showGrabError('Download failed to start', e.message || String(e), false);
    setBusyButtons(false);
    $('btn-download').textContent = 'Fetch & Download';
  }
}

async function handleRetryFailed() {
  setBusyButtons(true);
  $('btn-retry-failed').disabled = true;
  try {
    const args = ['retry-failed', '--out', OUT_ROOT, '--quality', prefs.quality, '--detach'];
    if (!prefs.includeNsfw) args.push('--no-nsfw');
    if (!prefs.skipExisting) args.push('--no-skip-existing');
    if (prefs.saveMeta) args.push('--save-meta');
    const res = await callEngine(args, { timeoutMs: 45000 });
    if (!res.ok) {
      RV.ui.toast(res.error || 'Retry failed to start');
      setBusyButtons(false);
      return;
    }
    $('job-card').hidden = false;
    $('job-status-title').textContent = 'Retrying failed';
    $('job-message').textContent = 'Worker started...';
    startPollingJob();
  } catch (e) {
    RV.ui.toast(e.message || 'Retry error');
    setBusyButtons(false);
  } finally {
    $('btn-retry-failed').disabled = false;
  }
}

async function handleStopJob() {
  RV.device.haptic('light');
  $('btn-stop-job').disabled = true;
  try {
    await RV.fs.mkdir(STATE_DIR).catch(() => {});
    await RV.fs.write(`${STATE_DIR}/stop.flag`, '1');
    callEngine(['stop', '--out', OUT_ROOT], { timeoutMs: 15000 }).catch(() => {});
    RV.ui.toast('Stopping download...');
  } catch (e) {
    RV.ui.toast(e.message || 'Could not stop job');
  } finally {
    $('btn-stop-job').disabled = false;
  }
}

function renderJob(job) {
  if (!job || !job.id) return;
  $('job-card').hidden = false;
  state.lastJobId = job.id;

  const badge = $('job-badge');
  const isRunning = job.status === 'running';
  const isDone = job.status === 'done';
  const isErr = job.status === 'error';

  badge.textContent = isRunning ? 'LIVE' : isDone ? 'DONE' : isErr ? 'ERROR' : 'STOPPED';
  badge.className = `rv-status-tag${isDone ? ' is-done' : isErr ? ' is-err' : ''}`;

  const titleMap = {
    running: 'Downloading',
    done: 'Download complete',
    stopped: 'Download stopped',
    error: 'Download error',
  };
  $('job-status-title').textContent = titleMap[job.status] || 'Status';
  $('job-message').textContent = job.message || '';

  const total = Number(job.total) || 0;
  const done = Number(job.done) || 0;
  const itemPct = Number(job.current_percent) || 0;
  const overall = total > 0 ? Math.min(100, Math.round(((done + (isRunning ? itemPct / 100 : 0)) / total) * 100)) : isDone ? 100 : 0;

  $('job-progress-fill').style.setProperty('--rv-p', String(overall / 100));
  $('job-progressbar').setAttribute('aria-valuenow', String(overall));
  $('job-item-meta').textContent = job.current_title
    ? `${job.current_source ? job.current_source + ' · ' : ''}${job.current_title}`
    : `${overall}% complete`;
  $('job-speed').textContent = job.current_speed || `${overall}%`;

  $('cnt-saved').textContent = String(job.downloaded || 0);
  $('cnt-skipped').textContent = String(job.skipped || 0);
  $('cnt-failed').textContent = String(job.failed || 0);
  $('cnt-total').textContent = String(total);

  $('btn-stop-job').hidden = !isRunning;
  const savedFailed = Number(job.failed_saved_count ?? job.failed ?? 0);
  $('btn-retry-failed').hidden = isRunning || savedFailed <= 0;
  if (savedFailed > 0) $('btn-retry-failed').textContent = `Retry failed (${savedFailed})`;
  $('btn-open-job-folder').hidden = isRunning || !job.target?.folder || job.target?.kind === 'batch' || job.target?.kind === 'retry';

  const logs = Array.isArray(job.logs) ? job.logs.join('\n') : '';
  $('job-logs').textContent = logs;
  if (state.logsOpen) {
    $('job-logs').scrollTop = $('job-logs').scrollHeight;
  }

  setBusyButtons(isRunning);
  $('btn-download').textContent = isRunning ? 'Downloading...' : 'Fetch & Download';

  if (isErr && job.message) {
    const authErr = /403|cookie|oauth|auth/i.test(job.message);
    showGrabError('Download stopped', job.message, authErr);
  }

  if (!isRunning && job.id !== state.notifiedJobId && (isDone || isErr) && prefs.notifyDone) {
    state.notifiedJobId = job.id;
    RV.storage.set('notifiedJobId', job.id);
    if (queryPerm('notifications') === 'granted') {
      RV.notify.show({
        id: 'redvault_job',
        title: isDone ? 'RedVault complete' : 'RedVault finished with error',
        body: job.message || '',
      }).catch(() => {});
    }
  }
}

async function loadLastJobOnce({ allowRunning = true } = {}) {
  try {
    const st = queryPerm(`storage:${OUT_ROOT}`);
    if (st !== 'granted') return null;
    if (!(await RV.fs.exists(JOB_FILE))) return null;
    const job = await RV.fs.readJSON(JOB_FILE);
    if (!allowRunning && job && job.status === 'running') {
      job.status = 'stopped';
      job.message = 'Previous worker stopped early. Tap Fetch & Download to resume (saved files are skipped).';
      job.current_speed = '';
    }
    renderJob(job);
    return job;
  } catch {
    return null;
  }
}

function startPollingJob({ fromProbe = false } = {}) {
  stopPollingJob();
  let misses = 0;
  const maxMisses = fromProbe ? 2 : 10;
  const tick = async () => {
    const job = await loadLastJobOnce({ allowRunning: true });
    if (!job) {
      misses += 1;
      if (misses >= maxMisses) {
        stopPollingJob();
        setBusyButtons(false);
        $('btn-download').textContent = 'Fetch & Download';
      }
      return;
    }
    misses = 0;
    if (job.status !== 'running') {
      stopPollingJob();
      setBusyButtons(false);
      $('btn-download').textContent = 'Fetch & Download';
    }
  };
  tick();
  state.pollingTimer = setInterval(tick, 750);
}

function stopPollingJob() {
  if (state.pollingTimer) {
    clearInterval(state.pollingTimer);
    state.pollingTimer = null;
  }
}

/* ---------------- Vault Tab ---------------- */

async function refreshPostedLog() {
  try {
    if (queryPerm(`storage:${OUT_ROOT}`) !== 'granted') return;
    const path = `${STATE_DIR}/posted_log.json`;
    if (await RV.fs.exists(path)) {
      const data = await RV.fs.readJSON(path);
      state.postedLog = data && typeof data === 'object' ? data : {};
    } else {
      state.postedLog = {};
    }
  } catch {
    state.postedLog = {};
  }
}

async function syncNomediaButton(dirPath, btnId, hideText = 'Hide Gallery', showText = 'Show Gallery') {
  const btn = $(btnId);
  if (!btn || queryPerm(`storage:${OUT_ROOT}`) !== 'granted') return;
  try {
    const hidden = await RV.fs.exists(`${dirPath}/.nomedia`);
    btn.textContent = hidden ? showText : hideText;
    btn.dataset.nomediaHidden = hidden ? '1' : '0';
  } catch {}
}

async function toggleNomedia(dirPath, btnId, hideText = 'Hide Gallery', showText = 'Show Gallery') {
  try {
    const nm = `${dirPath}/.nomedia`;
    const isHidden = await RV.fs.exists(nm).catch(() => false);
    if (isHidden) {
      await RV.fs.delete(nm);
      RV.ui.toast('Visible in Gallery again');
    } else {
      await RV.fs.write(nm, '');
      RV.ui.toast('Hidden from Android Gallery (.nomedia)');
    }
    await syncNomediaButton(dirPath, btnId, hideText, showText);
  } catch (e) {
    RV.ui.toast(e.message || 'Could not update .nomedia');
  }
}

function setSelectMode(on) {
  state.selectMode = Boolean(on);
  if (!state.selectMode) state.selectedPaths.clear();
  $('btn-vault-select').textContent = state.selectMode ? 'Cancel' : 'Select';
  $('vault-bulk-bar').hidden = !(state.tab === 'vault' && state.currentFolder && state.selectMode);
  updateBulkCount();
  renderVaultGrid();
}

function updateBulkCount() {
  $('vault-bulk-count').textContent = `${state.selectedPaths.size} selected`;
}

function getFilteredSortedFiles() {
  const q = String(state.vaultQuery || '').trim().toLowerCase();
  let list = state.vaultFilter === 'all'
    ? state.currentFiles
    : state.currentFiles.filter((f) => f.kind === state.vaultFilter);
  if (q) list = list.filter((f) => String(f.name || '').toLowerCase().includes(q));
  const sorted = list.slice();
  if (state.vaultSort === 'largest') sorted.sort((a, b) => (Number(b.size) || 0) - (Number(a.size) || 0));
  else if (state.vaultSort === 'oldest') sorted.sort((a, b) => (a.mtime || 0) - (b.mtime || 0));
  else sorted.sort((a, b) => (b.mtime || 0) - (a.mtime || 0));
  return sorted;
}

async function loadVaultFolders() {
  const perms = queryPerm(`storage:${OUT_ROOT}`);
  if (perms !== 'granted') {
    $('vault-folders-wrap').hidden = false;
    $('vault-items-wrap').hidden = true;
    $('vault-empty').hidden = false;
    $('vault-root-bar').hidden = true;
    $('vault-folder-list').textContent = '';
    $('vault-empty').querySelector('.rv-empty-title').textContent = 'Folder permission needed';
    $('vault-empty').querySelector('.rv-empty-body').textContent = 'Allow Downloads/RedditVideos to browse saved media.';
    $('btn-empty-grab').textContent = 'Allow folder';
    return;
  }
  $('vault-root-bar').hidden = false;
  syncNomediaButton(OUT_ROOT, 'btn-vault-root-nomedia', 'Hide from Gallery', 'Show in Gallery');

  $('vault-empty').querySelector('.rv-empty-title').textContent = 'No downloads yet';
  $('vault-empty').querySelector('.rv-empty-body').textContent = 'Saved videos and GIFs appear under Downloads/RedditVideos grouped by account.';
  $('btn-empty-grab').textContent = 'Enter username';

  let entries = [];
  try {
    if (await RV.fs.exists(OUT_ROOT)) {
      entries = await RV.fs.list(OUT_ROOT);
    }
  } catch {
    entries = [];
  }

  const dirs = entries.filter((e) => e.type === 'dir' && !e.name.startsWith('.'));
  const listEl = $('vault-folder-list');
  listEl.textContent = '';

  if (dirs.length === 0) {
    $('vault-empty').hidden = false;
    return;
  }
  $('vault-empty').hidden = true;

  for (const d of dirs) {
    let mediaCount = 0;
    let totalSize = 0;
    try {
      const files = await RV.fs.list(d.path);
      for (const f of files) {
        if (f.type === 'file' && !f.name.startsWith('.') && classifyFile(f.name)) {
          mediaCount += 1;
          totalSize += Number(f.size) || 0;
        }
      }
    } catch {}

    const li = document.createElement('li');
    const btn = makeEl('button', 'rv-folder-btn');
    btn.type = 'button';

    const icon = makeEl('span', 'rv-folder-icon');
    icon.appendChild(makeSvg(['M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z']));
    btn.appendChild(icon);

    const body = makeEl('span', 'rv-folder-body');
    body.appendChild(makeEl('span', 'rv-folder-name', d.name));
    body.appendChild(makeEl('span', 'rv-folder-meta', `${mediaCount} file(s) · ${formatBytes(totalSize)}`));
    btn.appendChild(body);

    const chev = makeSvg(['m9 18 6-6-6-6']);
    chev.classList.add('rv-folder-chev');
    btn.appendChild(chev);

    btn.addEventListener('click', () => openVaultFolder(d.name, d.path));
    li.appendChild(btn);
    listEl.appendChild(li);
  }
}

async function openVaultFolder(name, folderPath) {
  state.currentFolder = { name, path: folderPath };
  state.vaultFilter = 'all';
  state.vaultQuery = '';
  state.selectMode = false;
  state.selectedPaths.clear();
  $('vault-search').value = '';
  $('btn-vault-select').textContent = 'Select';
  $('vault-bulk-bar').hidden = true;
  $('vault-folders-wrap').hidden = true;
  $('vault-items-wrap').hidden = false;
  $('btn-back-folder').hidden = false;
  $('topbar-title').textContent = name;

  document.querySelectorAll('#vault-items-wrap .rv-chip').forEach((ch) => {
    ch.classList.toggle('is-selected', ch.dataset.filter === 'all');
  });

  await Promise.all([
    refreshPostedLog(),
    syncNomediaButton(folderPath, 'btn-vault-nomedia', 'Hide Gallery', 'Show Gallery'),
  ]);

  try {
    const entries = await RV.fs.list(folderPath);
    state.currentFiles = entries
      .filter((e) => e.type === 'file' && !e.name.startsWith('.'))
      .map((e) => ({ ...e, kind: classifyFile(e.name) }))
      .filter((e) => e.kind !== null)
      .sort((a, b) => (b.mtime || 0) - (a.mtime || 0));
  } catch {
    state.currentFiles = [];
  }
  renderVaultGrid();
}

function closeVaultFolder() {
  state.currentFolder = null;
  state.currentFiles = [];
  state.selectMode = false;
  state.selectedPaths.clear();
  $('vault-bulk-bar').hidden = true;
  $('vault-folders-wrap').hidden = false;
  $('vault-items-wrap').hidden = true;
  $('btn-back-folder').hidden = true;
  $('topbar-title').textContent = 'Vault';
  loadVaultFolders();
}

function renderVaultGrid() {
  const filtered = getFilteredSortedFiles();

  const bytes = filtered.reduce((acc, f) => acc + (Number(f.size) || 0), 0);
  $('vault-folder-summary').textContent = `${filtered.length} item(s) · ${formatBytes(bytes)}`;

  const grid = $('vault-media-grid');
  grid.classList.toggle('is-selecting', state.selectMode);
  grid.textContent = '';
  $('vault-filter-empty').hidden = filtered.length > 0;

  const viewerItems = filtered.map((f) => ({
    src: f.path,
    type: f.kind === 'video' ? 'video' : 'image',
    title: f.name,
  }));

  filtered.forEach((f, idx) => {
    const isPicked = state.selectMode && state.selectedPaths.has(f.path);
    const tile = makeEl('div', `rv-media-tile${isPicked ? ' is-picked' : ''}`);
    tile.setAttribute('role', 'button');
    tile.setAttribute('tabindex', '0');
    tile.setAttribute('aria-label', f.name);

    const img = document.createElement('img');
    img.src = RV.fs.url(f.path, { thumb: 320 });
    img.loading = 'lazy';
    img.alt = '';
    tile.appendChild(img);

    const postedPlats = state.postedLog?.[f.path];
    if (Array.isArray(postedPlats) && postedPlats.length > 0) {
      const pTag = makeEl('span', 'rv-tile-posted', 'POSTED');
      pTag.title = `Posted: ${postedPlats.join(', ')}`;
      tile.appendChild(pTag);
    }

    if (f.kind === 'video' || f.kind === 'gif') {
      const badge = makeEl('span', 'rv-tile-badge');
      if (f.kind === 'video') {
        badge.appendChild(makeSvg(['m8 5 11 7-11 7z'], '0 0 24 24', 'currentColor'));
        badge.appendChild(document.createTextNode('VID'));
      } else {
        badge.appendChild(document.createTextNode('GIF'));
      }
      tile.appendChild(badge);
    }

    if (state.selectMode) {
      tile.appendChild(makeEl('span', 'rv-tile-check', isPicked ? '✓' : ''));
    } else {
      const more = makeEl('button', 'rv-tile-more');
      more.type = 'button';
      more.setAttribute('aria-label', `Options for ${f.name}`);
      more.appendChild(makeSvg(['M12 5a1 1 0 1 0 0 2 1 1 0 0 0 0-2zM12 11a1 1 0 1 0 0 2 1 1 0 0 0 0-2zM12 17a1 1 0 1 0 0 2 1 1 0 0 0 0-2z'], '0 0 24 24', 'currentColor'));
      more.addEventListener('click', (ev) => {
        ev.stopPropagation();
        openFileSheet(f);
      });
      tile.appendChild(more);
    }

    let lpTimer = null;
    let lpTriggered = false;
    let startX = 0;
    let startY = 0;
    const cancelLp = () => {
      if (lpTimer) {
        clearTimeout(lpTimer);
        lpTimer = null;
      }
    };
    tile.addEventListener('pointerdown', (ev) => {
      if (ev.target.closest('.rv-tile-more')) return;
      lpTriggered = false;
      startX = ev.clientX;
      startY = ev.clientY;
      cancelLp();
      lpTimer = setTimeout(() => {
        lpTimer = null;
        lpTriggered = true;
        RV.device.haptic('medium');
        if (!state.selectMode) state.selectMode = true;
        state.selectedPaths.add(f.path);
        $('btn-vault-select').textContent = 'Cancel';
        $('vault-bulk-bar').hidden = false;
        updateBulkCount();
        renderVaultGrid();
      }, 420);
    });
    tile.addEventListener('pointermove', (ev) => {
      if (Math.hypot(ev.clientX - startX, ev.clientY - startY) > 10) cancelLp();
    });
    tile.addEventListener('pointerup', cancelLp);
    tile.addEventListener('pointercancel', cancelLp);

    tile.addEventListener('click', async () => {
      if (lpTriggered) {
        lpTriggered = false;
        return;
      }
      if (state.selectMode) {
        if (state.selectedPaths.has(f.path)) state.selectedPaths.delete(f.path);
        else state.selectedPaths.add(f.path);
        updateBulkCount();
        renderVaultGrid();
        return;
      }
      try {
        await RV.ui.viewMedia({ items: viewerItems, index: idx });
      } catch (e) {
        RV.ui.toast(e.message || 'Could not open file');
      }
    });
    tile.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        tile.click();
      }
    });

    grid.appendChild(tile);
  });
}

async function runStudioAction(label, args) {
  RV.ui.toast(`${label}...`);
  try {
    const res = await callStudio(args, { timeoutMs: 240000 });
    if (!res.ok) {
      RV.ui.toast(res.error || `${label} failed`, { long: true });
      return null;
    }
    if (res.name) {
      RV.ui.toast(`Saved ${res.name} (${formatBytes(res.size || 0)})`, { long: true });
    }
    if (state.currentFolder) {
      await openVaultFolder(state.currentFolder.name, state.currentFolder.path);
    }
    return res;
  } catch (e) {
    RV.ui.toast(e.message || `${label} error`, { long: true });
    return null;
  }
}

async function openFileSheet(file) {
  const items = [
    { id: 'publish', label: 'Send to Publish' },
    { id: 'open', label: 'Open viewer' },
    { id: 'share', label: 'Share file' },
    { id: 'strip_meta', label: 'Studio: Strip EXIF (copy)' },
    { id: 'watermark', label: 'Studio: Watermark @handle (copy)' },
    { id: 'blur_teaser', label: 'Studio: SFW blur teaser (copy)' },
  ];
  if (file.kind === 'gif') items.push({ id: 'to_mp4', label: 'Studio: Save MP4 copy' });
  if (file.kind === 'video' || file.kind === 'gif') items.push({ id: 'cover', label: 'Studio: Extract cover JPG' });
  items.push({ id: 'delete', label: 'Delete', destructive: true });

  const choice = await RV.ui.sheet({ title: file.name, items });
  if (choice === 'publish') {
    publisherUI?.sendFile(file);
  } else if (choice === 'open') {
    await RV.ui.viewMedia({
      items: [{ src: file.path, type: file.kind === 'video' ? 'video' : 'image', title: file.name }],
      index: 0,
    }).catch((e) => RV.ui.toast(e.message || 'Could not open'));
  } else if (choice === 'share') {
    await RV.intent.send({ action: 'share', path: file.path, title: file.name }).catch((e) => {
      RV.ui.toast(e.message || 'Could not share');
    });
  } else if (choice === 'strip_meta') {
    await runStudioAction('Stripping metadata', ['strip-meta', '--path', file.path]);
  } else if (choice === 'watermark') {
    const handle = await RV.ui.prompt({
      title: 'Watermark text',
      message: 'Added to bottom-right on a new copy (original untouched).',
      value: prefs.watermarkHandle || '@',
      placeholder: '@yourhandle',
      ok: 'Create copy',
    });
    if (handle && handle.trim()) {
      savePref('watermarkHandle', handle.trim());
      await runStudioAction('Applying watermark', ['watermark', '--path', file.path, '--text', handle.trim()]);
    }
  } else if (choice === 'blur_teaser') {
    await runStudioAction('Creating SFW blur teaser', ['blur-teaser', '--path', file.path, '--strength', '24']);
  } else if (choice === 'to_mp4') {
    await runStudioAction('Saving MP4 copy', ['to-mp4', '--path', file.path]);
  } else if (choice === 'cover') {
    await runStudioAction('Extracting cover JPG', ['cover', '--path', file.path, '--at', '0.5']);
  } else if (choice === 'delete') {
    const ok = await RV.ui.confirm({
      title: 'Delete file?',
      message: file.name,
      ok: 'Delete',
      destructive: true,
    });
    if (!ok) return;
    await RV.fs.delete(file.path).catch((e) => RV.ui.toast(e.message || 'Delete failed'));
    state.currentFiles = state.currentFiles.filter((f) => f.path !== file.path);
    renderVaultGrid();
    RV.ui.toast('Deleted');
  }
}

/* ---------------- Settings Auth Actions ---------------- */

async function saveAuthPayload(payload, successMsg) {
  const b64 = btoa(unescape(encodeURIComponent(JSON.stringify(payload))));
  const res = await callEngine(['save-auth', '--payload-b64', b64]);
  if (!res.ok) {
    RV.ui.toast(res.error || 'Could not save credentials', { long: true });
    return false;
  }
  renderAuthStatus(res.auth);
  if (state.probe) state.probe.auth = res.auth;
  RV.ui.toast(successMsg);
  return true;
}

/* ---------------- Tab Switching & Back ---------------- */

function switchTab(tab) {
  state.tab = tab;
  document.querySelectorAll('.rv-view').forEach((v) => v.classList.remove('is-active'));
  $(`view-${tab}`).classList.add('is-active');
  document.querySelectorAll('.rv-nav-item').forEach((b) => {
    b.classList.toggle('is-active', b.dataset.tab === tab);
  });
  $('grab-cta-bar').hidden = tab !== 'grab';
  $('vault-bulk-bar').hidden = !(tab === 'vault' && state.currentFolder && state.selectMode);
  if (typeof browseUI !== 'undefined') browseUI?.syncBulkBar(tab === 'posts');
  $('btn-refresh-vault').hidden = tab !== 'vault';
  $('btn-back-folder').hidden = !(tab === 'vault' && state.currentFolder);
  $('btn-auth-pill').hidden = tab === 'settings';

  if (tab === 'grab') {
    $('topbar-title').textContent = 'RedVault';
  } else if (tab === 'posts') {
    $('topbar-title').textContent = 'Posts';
    browseUI?.onTabOpen();
  } else if (tab === 'vault') {
    $('topbar-title').textContent = state.currentFolder ? state.currentFolder.name : 'Vault';
    if (state.currentFolder) {
      openVaultFolder(state.currentFolder.name, state.currentFolder.path);
    } else {
      loadVaultFolders();
    }
  } else if (tab === 'publish') {
    $('topbar-title').textContent = 'Publish';
    publisherUI?.onTabOpen();
  } else {
    $('topbar-title').textContent = 'Settings';
    renderEngineStatus(state.probe);
    publisherUI?.onSettingsOpen();
  }
  $('main-scroll').scrollTop = 0;
}

/* ---------------- Bind Events ---------------- */

function bindEvents() {
  // Bottom nav
  document.querySelectorAll('.rv-nav-item').forEach((btn) => {
    btn.addEventListener('click', () => {
      RV.device.haptic('light');
      switchTab(btn.dataset.tab);
    });
  });

  // Topbar actions
  $('btn-auth-pill').addEventListener('click', () => switchTab('settings'));
  $('btn-back-folder').addEventListener('click', closeVaultFolder);
  $('btn-refresh-vault').addEventListener('click', () => {
    if (state.currentFolder) {
      openVaultFolder(state.currentFolder.name, state.currentFolder.path);
    } else {
      loadVaultFolders();
    }
  });
  $('btn-grant-perms').addEventListener('click', () => runProbe({ interactive: true }));

  // URL bar
  const urlInput = $('input-url');
  const syncClearBtn = () => {
    $('btn-clear-url').hidden = !urlInput.value.trim();
    syncStarButton();
  };
  urlInput.addEventListener('input', syncClearBtn);
  $('btn-clear-url').addEventListener('click', () => {
    urlInput.value = '';
    syncClearBtn();
    urlInput.focus();
  });
  $('btn-fav-toggle').addEventListener('click', () => {
    const raw = urlInput.value.trim();
    if (!raw) {
      RV.ui.toast('Enter a username or community first');
      return;
    }
    const norm = normalizeTargetInput(raw);
    const favs = Array.isArray(prefs.favorites) ? prefs.favorites.slice() : [];
    const idx = favs.findIndex((f) => f.raw.toLowerCase() === norm.toLowerCase());
    if (idx >= 0) {
      favs.splice(idx, 1);
      RV.ui.toast('Removed from favorites');
    } else {
      favs.push({
        raw: norm,
        label: prefs.targetMode === 'subreddit' ? norm : raw.replace(/^\/?u\//i, ''),
        mode: prefs.targetMode === 'subreddit' ? 'subreddit' : 'user',
      });
      RV.ui.toast('Saved to favorites');
    }
    savePref('favorites', favs);
    renderFavorites();
    syncStarButton();
    RV.device.haptic('light');
  });
  $('btn-fav-check-all').addEventListener('click', () => {
    const favs = Array.isArray(prefs.favorites) ? prefs.favorites : [];
    if (!favs.length) return;
    handleDownload(favs.map((f) => f.raw).join('\n'));
  });
  $('btn-paste-url').addEventListener('click', async () => {
    try {
      const p = queryPerm('clipboard');
      if (p !== 'granted') {
        const res = await RV.permissions.request('clipboard');
        if (res !== 'granted') {
          RV.ui.toast('Allow clipboard to paste links');
          return;
        }
      }
      const txt = await RV.device.paste();
      if (txt && txt.trim()) {
        urlInput.value = txt.trim();
        syncClearBtn();
        RV.device.haptic('light');
      } else {
        RV.ui.toast('Clipboard is empty');
      }
    } catch (e) {
      RV.ui.toast(e.message || 'Paste failed');
    }
  });

  function applyTargetModeUI(mode) {
    const isBatch = mode === 'batch';
    $('single-target-wrap').hidden = isBatch;
    $('batch-target-wrap').hidden = !isBatch;
    $('input-url').placeholder = mode === 'subreddit' ? 'community name (e.g. pics)' : 'username (e.g. name)';
  }

  document.querySelectorAll('[data-target-mode]').forEach((btn) => {
    btn.classList.toggle('is-selected', btn.dataset.targetMode === prefs.targetMode);
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-target-mode]').forEach((b) => b.classList.remove('is-selected'));
      btn.classList.add('is-selected');
      savePref('targetMode', btn.dataset.targetMode);
      applyTargetModeUI(btn.dataset.targetMode);
      syncStarButton();
    });
  });
  applyTargetModeUI(prefs.targetMode);
  renderFavorites();

  // Toggles, quality, sort & smart filters
  $('opt-nsfw').checked = Boolean(prefs.includeNsfw);
  $('opt-nsfw').addEventListener('change', (e) => savePref('includeNsfw', e.target.checked));

  $('opt-images').checked = Boolean(prefs.includeImages);
  $('opt-images').addEventListener('change', (e) => savePref('includeImages', e.target.checked));

  document.querySelectorAll('[data-quality]').forEach((btn) => {
    btn.classList.toggle('is-selected', btn.dataset.quality === prefs.quality);
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-quality]').forEach((b) => b.classList.remove('is-selected'));
      btn.classList.add('is-selected');
      savePref('quality', btn.dataset.quality);
    });
  });

  document.querySelectorAll('[data-sort]').forEach((btn) => {
    btn.classList.toggle('is-selected', btn.dataset.sort === prefs.sort);
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-sort]').forEach((b) => b.classList.remove('is-selected'));
      btn.classList.add('is-selected');
      savePref('sort', btn.dataset.sort);
      $('opt-time-range').hidden = btn.dataset.sort !== 'top';
    });
  });
  $('opt-time-range').value = prefs.timeRange || 'all';
  $('opt-time-range').hidden = prefs.sort !== 'top';
  $('opt-time-range').addEventListener('change', (e) => savePref('timeRange', e.target.value));

  $('opt-min-score').value = prefs.minScore ? String(prefs.minScore) : '';
  $('opt-min-score').addEventListener('input', (e) => { savePref('minScore', Number(e.target.value) || 0); updateFilterBadge(); });
  $('opt-max-age-days').value = String(prefs.maxAgeDays || 0);
  $('opt-max-age-days').addEventListener('change', (e) => { savePref('maxAgeDays', Number(e.target.value) || 0); updateFilterBadge(); });
  $('opt-inc-kw').value = prefs.includeKw || '';
  $('opt-inc-kw').addEventListener('input', (e) => { savePref('includeKw', e.target.value); updateFilterBadge(); });
  $('opt-exc-kw').value = prefs.excludeKw || '';
  $('opt-exc-kw').addEventListener('input', (e) => { savePref('excludeKw', e.target.value); updateFilterBadge(); });
  updateFilterBadge();

  $('btn-clear-filters').addEventListener('click', () => {
    savePref('minScore', 0);
    savePref('maxAgeDays', 0);
    savePref('includeKw', '');
    savePref('excludeKw', '');
    $('opt-min-score').value = '';
    $('opt-max-age-days').value = '0';
    $('opt-inc-kw').value = '';
    $('opt-exc-kw').value = '';
    updateFilterBadge();
    RV.ui.toast('Filters reset');
  });

  const copyCli = async () => {
    await RV.device.copy(buildCliCommand());
    RV.device.haptic('light');
    RV.ui.toast('CLI command copied (great for 500+ posts)');
  };
  $('btn-copy-cli').addEventListener('click', copyCli);
  $('btn-copy-cli-inline').addEventListener('click', copyCli);

  // Primary Grab buttons
  $('btn-scan').addEventListener('click', handleScan);
  $('btn-download').addEventListener('click', () => handleDownload());
  $('btn-dismiss-scan').addEventListener('click', () => { $('scan-card').hidden = true; });
  $('btn-scan-open-posts')?.addEventListener('click', () => {
    const tgt = state.lastScan?.target;
    if (tgt?.subreddit) browseUI?.openTarget(tgt.subreddit, 'subreddit');
    else if (tgt?.username) browseUI?.openTarget(tgt.username, 'user');
    else {
      const raw = activeRawTarget();
      browseUI?.openTarget(raw, prefs.targetMode === 'subreddit' ? 'subreddit' : 'user');
    }
  });
  $('btn-stop-job').addEventListener('click', handleStopJob);
  $('btn-retry-failed').addEventListener('click', handleRetryFailed);
  $('btn-toggle-logs').addEventListener('click', () => {
    state.logsOpen = !state.logsOpen;
    $('job-logs').hidden = !state.logsOpen;
    $('btn-toggle-logs').textContent = state.logsOpen ? 'Hide logs' : 'Show logs';
  });
  $('btn-open-job-folder').addEventListener('click', async () => {
    const folder = state.lastJobId ? (await RV.fs.readJSON(JOB_FILE).catch(() => null))?.target?.folder : null;
    switchTab('vault');
    if (folder) {
      await openVaultFolder(folder, `${OUT_ROOT}/${folder}`);
    }
  });
  $('btn-error-settings').addEventListener('click', () => switchTab('settings'));
  $('btn-error-dismiss').addEventListener('click', hideGrabError);
  $('btn-error-try-sub')?.addEventListener('click', () => {
    const sub = $('btn-error-try-sub').dataset.sub;
    if (!sub) return;
    prefs.targetMode = 'subreddit';
    savePref('targetMode', 'subreddit');
    document.querySelectorAll('[data-target-mode]').forEach((b) => {
      b.classList.toggle('is-selected', b.dataset.targetMode === 'subreddit');
    });
    $('input-url').value = sub;
    hideGrabError();
    handleScan();
  });

  // Vault filters, search, sort, tools & empty CTA
  document.querySelectorAll('#vault-items-wrap .rv-chip').forEach((chip) => {
    chip.addEventListener('click', () => {
      document.querySelectorAll('#vault-items-wrap .rv-chip').forEach((c) => c.classList.remove('is-selected'));
      chip.classList.add('is-selected');
      state.vaultFilter = chip.dataset.filter;
      renderVaultGrid();
    });
  });
  $('vault-search').addEventListener('input', (e) => {
    state.vaultQuery = e.target.value;
    renderVaultGrid();
  });
  $('vault-sort').addEventListener('change', (e) => {
    state.vaultSort = e.target.value;
    renderVaultGrid();
  });
  $('btn-vault-select').addEventListener('click', () => setSelectMode(!state.selectMode));
  $('btn-bulk-cancel').addEventListener('click', () => setSelectMode(false));
  $('btn-bulk-all').addEventListener('click', () => {
    const visible = getFilteredSortedFiles();
    const allPicked = visible.length > 0 && visible.every((f) => state.selectedPaths.has(f.path));
    if (allPicked) visible.forEach((f) => state.selectedPaths.delete(f.path));
    else visible.forEach((f) => state.selectedPaths.add(f.path));
    updateBulkCount();
    renderVaultGrid();
  });
  $('btn-bulk-plus10').addEventListener('click', () => {
    const visible = getFilteredSortedFiles();
    let added = 0;
    for (const f of visible) {
      if (!state.selectedPaths.has(f.path)) {
        state.selectedPaths.add(f.path);
        added += 1;
        if (added >= 10) break;
      }
    }
    updateBulkCount();
    renderVaultGrid();
    RV.ui.toast(added > 0 ? `Added ${added} more (${state.selectedPaths.size} total)` : 'All visible files selected');
  });
  $('btn-bulk-studio').addEventListener('click', async () => {
    const files = state.currentFiles.filter((f) => state.selectedPaths.has(f.path));
    if (!files.length) {
      RV.ui.toast('Select at least one file');
      return;
    }
    const choice = await RV.ui.sheet({
      title: `Studio batch (${files.length} files)`,
      items: [
        { id: 'strip_meta', label: 'Strip EXIF (new copies)' },
        { id: 'watermark', label: 'Watermark @handle (new copies)' },
        { id: 'blur_teaser', label: 'SFW blur teaser (new copies)' },
        { id: 'to_mp4', label: 'Convert GIFs to MP4 copies' },
      ],
    });
    if (!choice) return;
    let wmText = '';
    if (choice === 'watermark') {
      const entered = await RV.ui.prompt({
        title: 'Watermark text',
        message: `Applied to ${files.length} file(s) as new copies.`,
        value: prefs.watermarkHandle || '@',
        placeholder: '@yourhandle',
        ok: 'Apply',
      });
      if (!entered || !entered.trim()) return;
      wmText = entered.trim();
      savePref('watermarkHandle', wmText);
    }
    const targetFiles = choice === 'to_mp4' ? files.filter((f) => f.kind === 'gif') : files;
    if (!targetFiles.length) {
      RV.ui.toast('No GIFs among selected files');
      return;
    }
    let okCount = 0;
    let failCount = 0;
    for (let i = 0; i < targetFiles.length; i += 1) {
      const f = targetFiles[i];
      $('vault-bulk-count').textContent = `${i + 1}/${targetFiles.length}...`;
      const args = choice === 'strip_meta'
        ? ['strip-meta', '--path', f.path]
        : choice === 'watermark'
        ? ['watermark', '--path', f.path, '--text', wmText]
        : choice === 'blur_teaser'
        ? ['blur-teaser', '--path', f.path, '--strength', '24']
        : ['to-mp4', '--path', f.path];
      try {
        const res = await callStudio(args, { timeoutMs: 240000 });
        if (res.ok) okCount += 1;
        else failCount += 1;
      } catch {
        failCount += 1;
      }
    }
    setSelectMode(false);
    if (state.currentFolder) await openVaultFolder(state.currentFolder.name, state.currentFolder.path);
    RV.ui.toast(`Studio done: ${okCount} saved${failCount ? `, ${failCount} failed` : ''}`, { long: true });
  });
  $('btn-bulk-delete').addEventListener('click', async () => {
    const paths = Array.from(state.selectedPaths);
    if (!paths.length) return;
    const ok = await RV.ui.confirm({
      title: `Delete ${paths.length} file(s)?`,
      message: 'Selected files will be removed permanently.',
      ok: 'Delete all',
      destructive: true,
    });
    if (!ok) return;
    for (const p of paths) {
      await RV.fs.delete(p).catch(() => {});
    }
    state.currentFiles = state.currentFiles.filter((f) => !state.selectedPaths.has(f.path));
    setSelectMode(false);
    RV.ui.toast(`Deleted ${paths.length} file(s)`);
  });
  $('btn-bulk-schedule').addEventListener('click', () => {
    const files = state.currentFiles.filter((f) => state.selectedPaths.has(f.path));
    if (!files.length) {
      RV.ui.toast('Select at least one file');
      return;
    }
    setSelectMode(false);
    publisherUI?.openBulkSchedule(files);
  });
  $('btn-vault-root-nomedia').addEventListener('click', () => {
    toggleNomedia(OUT_ROOT, 'btn-vault-root-nomedia', 'Hide from Gallery', 'Show in Gallery');
  });
  $('btn-vault-nomedia').addEventListener('click', () => {
    if (state.currentFolder) {
      toggleNomedia(state.currentFolder.path, 'btn-vault-nomedia', 'Hide Gallery', 'Show Gallery');
    }
  });
  $('btn-vault-dupes').addEventListener('click', async () => {
    if (!state.currentFolder) return;
    RV.ui.toast('Scanning duplicates...');
    try {
      const res = await callStudio(['find-dupes', '--folder', state.currentFolder.path], { timeoutMs: 120000 });
      if (!res.ok) {
        RV.ui.toast(res.error || 'Duplicate scan failed');
        return;
      }
      if (!res.duplicate_files) {
        RV.ui.toast('No exact duplicates found');
        return;
      }
      const ok = await RV.ui.confirm({
        title: `Delete ${res.duplicate_files} duplicate(s)?`,
        message: `Frees ${formatBytes(res.reclaimable_bytes || 0)}. Keeps one copy of each file.`,
        ok: 'Delete dupes',
        destructive: true,
      });
      if (!ok) return;
      const del = await callStudio(['find-dupes', '--folder', state.currentFolder.path, '--delete'], { timeoutMs: 120000 });
      if (del.ok) {
        RV.ui.toast(`Removed ${del.deleted} duplicate(s), freed ${formatBytes(del.reclaimed_bytes || 0)}`, { long: true });
        await openVaultFolder(state.currentFolder.name, state.currentFolder.path);
      }
    } catch (e) {
      RV.ui.toast(e.message || 'Duplicate check failed', { long: true });
    }
  });
  $('btn-vault-csv').addEventListener('click', async () => {
    if (!state.currentFolder) return;
    try {
      const res = await callStudio(['export-csv', '--folder', state.currentFolder.path], { timeoutMs: 60000 });
      if (res.ok) RV.ui.toast(`Exported ${res.rows} row(s) to export.csv`, { long: true });
      else RV.ui.toast(res.error || 'CSV export failed');
    } catch (e) {
      RV.ui.toast(e.message || 'CSV export error');
    }
  });
  $('btn-empty-grab').addEventListener('click', async () => {
    const p = queryPerm(`storage:${OUT_ROOT}`);
    if (p !== 'granted') {
      await requestNeededPermissions();
      loadVaultFolders();
    } else {
      switchTab('grab');
    }
  });

  // Settings auth sub-tabs
  document.querySelectorAll('[data-auth-tab]').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('[data-auth-tab]').forEach((b) => b.classList.remove('is-selected'));
      btn.classList.add('is-selected');
      const isCookies = btn.dataset.authTab === 'cookies';
      $('auth-panel-cookies').hidden = !isCookies;
      $('auth-panel-oauth').hidden = isCookies;
    });
  });

  $('btn-import-cookies').addEventListener('click', async () => {
    const files = await RV.fs.pick({ accept: 'text/*', multiple: false });
    if (!files || !files.length) return;
    try {
      const txt = await RV.fs.read(files[0].path);
      $('input-cookies').value = txt;
      RV.ui.toast(`Loaded ${files[0].name} — tap Save cookies`);
    } catch (e) {
      RV.ui.toast(e.message || 'Could not read file');
    }
  });

  $('btn-save-cookies').addEventListener('click', async () => {
    const text = $('input-cookies').value.trim();
    if (!text) {
      RV.ui.toast('Paste cookies or import cookies.txt first');
      return;
    }
    const ok = await saveAuthPayload({ cookies_text: text }, 'Cookies saved privately');
    if (ok) $('input-cookies').value = '';
  });

  $('btn-clear-cookies').addEventListener('click', async () => {
    const ok = await RV.ui.confirm({ title: 'Clear cookies?', message: 'Saved Reddit cookies will be removed.', ok: 'Clear', destructive: true });
    if (ok) await saveAuthPayload({ clear_cookies: true }, 'Cookies cleared');
  });

  $('btn-save-oauth').addEventListener('click', async () => {
    const cid = $('input-client-id').value.trim();
    const csec = $('input-client-secret').value.trim();
    const ua = $('input-oauth-ua').value.trim();
    if (!cid || !csec) {
      RV.ui.toast('Enter both Client ID and Client Secret');
      return;
    }
    const ok = await saveAuthPayload({ client_id: cid, client_secret: csec, user_agent: ua }, 'OAuth credentials saved');
    if (ok) {
      $('input-client-id').value = '';
      $('input-client-secret').value = '';
    }
  });

  $('btn-clear-oauth').addEventListener('click', async () => {
    const ok = await RV.ui.confirm({ title: 'Clear OAuth?', message: 'Saved OAuth keys will be removed.', ok: 'Clear', destructive: true });
    if (ok) await saveAuthPayload({ clear_oauth: true }, 'OAuth cleared');
  });

  $('btn-test-auth').addEventListener('click', async () => {
    const out = $('auth-test-result');
    out.className = 'rv-inline-result';
    out.textContent = 'Testing...';
    try {
      const res = await callEngine(['test-auth']);
      out.textContent = res.message || (res.ok ? 'Connected' : 'Failed');
      out.classList.add(res.ok ? 'is-ok' : 'is-err');
    } catch (e) {
      out.textContent = e.message || 'Test failed';
      out.classList.add('is-err');
    }
  });

  // Options
  $('opt-limit').value = String(prefs.limit);
  $('opt-limit').addEventListener('change', (e) => savePref('limit', Number(e.target.value) || 0));

  $('opt-skip').checked = Boolean(prefs.skipExisting);
  $('opt-skip').addEventListener('change', (e) => savePref('skipExisting', e.target.checked));

  $('opt-meta').checked = Boolean(prefs.saveMeta);
  $('opt-meta').addEventListener('change', (e) => savePref('saveMeta', e.target.checked));

  $('opt-notify').checked = Boolean(prefs.notifyDone);
  $('opt-notify').addEventListener('change', (e) => savePref('notifyDone', e.target.checked));

  // Engine buttons
  $('btn-recheck-engine').addEventListener('click', () => runProbe({ interactive: true }));
  $('btn-update-ytdlp').addEventListener('click', async () => {
    $('btn-update-ytdlp').disabled = true;
    $('btn-update-ytdlp').textContent = 'Updating...';
    try {
      const res = await callEngine(['update-ytdlp'], { timeoutMs: 180000 });
      RV.ui.toast(res.ok ? `yt-dlp ${res.ytdlp_version}` : 'Update failed', { long: true });
      await runProbe({ interactive: false });
    } catch (e) {
      RV.ui.toast(e.message || 'Update failed');
    } finally {
      $('btn-update-ytdlp').disabled = false;
      $('btn-update-ytdlp').textContent = 'Update yt-dlp';
    }
  });
  $('btn-request-all-perms').addEventListener('click', async () => {
    await requestNeededPermissions({ includeOptional: true });
    await runProbe({ interactive: false });
  });

  // Restore last username (extract username cleanly if a full Reddit profile URL was saved)
  if (prefs.lastUrl) {
    const mUser = String(prefs.lastUrl).match(/reddit\.com\/(?:u|user)\/([A-Za-z0-9_-]{2,32})/i);
    urlInput.value = mUser ? mUser[1] : prefs.lastUrl;
    syncClearBtn();
  }

  // Native back handling
  RV.onBack(() => {
    if (state.tab === 'posts' && browseUI?.isSelecting()) {
      browseUI.exitSelect();
      return true;
    }
    if (state.tab === 'vault' && state.selectMode) {
      setSelectMode(false);
      return true;
    }
    if (state.tab === 'vault' && state.currentFolder) {
      closeVaultFolder();
      return true;
    }
    if (state.tab !== 'grab') {
      switchTab('grab');
      return true;
    }
    return false;
  });

  function applySharedIntent(intent) {
    if (!intent) return;
    const raw = String(intent.text || intent.value || intent.url || '').trim();
    if (!raw) return;
    const urlMatch = raw.match(/https?:\/\/[^\s]+/i);
    const val = urlMatch ? urlMatch[0] : raw;
    switchTab('grab');
    const isSub = /reddit\.com\/r\//i.test(val) || /^\/?r\//i.test(val);
    const modeBtn = document.querySelector(`[data-target-mode="${isSub ? 'subreddit' : 'user'}"]`);
    if (modeBtn) modeBtn.click();
    urlInput.value = val;
    syncClearBtn();
    RV.ui.toast('Target loaded from Share');
  }

  try {
    if (RV.intent?.current) applySharedIntent(RV.intent.current);
  } catch {}
  try {
    RV.on('intent', applySharedIntent);
  } catch {}

  RV.on('theme', setStatusBar);
  RV.on('permission', () => {
    updatePermBanner();
    renderEngineStatus(state.probe);
    browseUI?.onPermissionChange();
  });
  RV.on('resume', () => {
    updatePermBanner();
    if (state.tab === 'vault' && !state.currentFolder) loadVaultFolders();
  });
}

/* ---------------- Boot ---------------- */

const publisherUI = createPublisherUI({
  RV,
  OUT_ROOT,
  STATE_DIR,
  runShell,
  extractJson,
  shellQuote,
  formatBytes,
  queryPerm,
  switchTab,
  makeEl,
  onPosted: () => {
    refreshPostedLog().then(() => {
      if (state.tab === 'vault' && state.currentFolder) renderVaultGrid();
    });
  },
});

const browseUI = createBrowseUI({
  RV,
  callEngine,
  queryPerm,
  makeEl,
  makeSvg,
  switchTab,
  getFavorites: () => (Array.isArray(prefs.favorites) ? prefs.favorites : []),
  getGrabTarget: () => ({ raw: activeRawTarget(), mode: prefs.targetMode }),
  saveSinglePost: (url) => {
    switchTab('grab');
    handleDownload(url);
  },
});

setStatusBar();
bindEvents();
runProbe({ interactive: false });
