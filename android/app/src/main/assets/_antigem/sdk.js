(function () {
  const N = window.RedVaultNative;
  let seq = 0;
  const pending = new Map();
  const listeners = new Map();
  const backHandlers = [];

  function callAsync(fn) {
    return new Promise((resolve, reject) => {
      const id = `cb_${Date.now()}_${++seq}`;
      pending.set(id, { resolve, reject });
      try {
        fn(id);
      } catch (e) {
        pending.delete(id);
        reject(e);
      }
    });
  }

  window.__rvResolve = function (id, val) {
    const entry = pending.get(id);
    if (!entry) return;
    pending.delete(id);
    entry.resolve(val);
  };

  window.__rvReject = function (id, err) {
    const entry = pending.get(id);
    if (!entry) return;
    pending.delete(id);
    entry.reject(new Error(String(err || 'Native error')));
  };

  window.__rvEmit = function (name, payload) {
    const list = listeners.get(name) || [];
    for (const cb of list) {
      try { cb(payload); } catch {}
    }
  };

  window.__rvHandleBack = function () {
    const viewer = document.getElementById('__rv_media_viewer');
    if (viewer) {
      viewer.__close();
      return true;
    }
    for (let i = backHandlers.length - 1; i >= 0; i--) {
      try {
        if (backHandlers[i]() === true) return true;
      } catch {}
    }
    return false;
  };

  function encodeUtf8B64(str) {
    return btoa(unescape(encodeURIComponent(String(str || ''))));
  }

  function openMediaViewer({ items = [], index = 0 } = {}) {
    return new Promise((resolve) => {
      if (!Array.isArray(items) || !items.length) {
        resolve({ index: 0 });
        return;
      }
      let cur = Math.max(0, Math.min(items.length - 1, Number(index) || 0));
      const old = document.getElementById('__rv_media_viewer');
      if (old) old.remove();

      const overlay = document.createElement('div');
      overlay.id = '__rv_media_viewer';
      overlay.style.cssText = 'position:fixed;inset:0;z-index:9999;background:#000;display:flex;flex-direction:column;color:#fff;font-family:inherit';

      const bar = document.createElement('div');
      bar.style.cssText = 'display:flex;align-items:center;justify-content:space-between;padding:12px 14px;gap:10px;background:rgba(0,0,0,0.65)';
      const title = document.createElement('div');
      title.style.cssText = 'flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:14px;font-weight:600';
      const btnRow = document.createElement('div');
      btnRow.style.cssText = 'display:flex;gap:8px;flex-shrink:0';

      const mkBtn = (txt) => {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = txt;
        b.style.cssText = 'border:0;border-radius:10px;padding:8px 12px;background:rgba(255,255,255,0.16);color:#fff;font-size:13px;font-weight:600';
        return b;
      };
      const shareBtn = mkBtn('Share');
      const closeBtn = mkBtn('Close');
      btnRow.append(shareBtn, closeBtn);
      bar.append(title, btnRow);

      const stage = document.createElement('div');
      stage.style.cssText = 'flex:1;display:flex;align-items:center;justify-content:center;overflow:hidden;position:relative;padding:8px';

      const nav = document.createElement('div');
      nav.style.cssText = 'display:flex;align-items:center;justify-content:space-between;padding:10px 16px;background:rgba(0,0,0,0.65)';
      const prevBtn = mkBtn('Prev');
      const counter = document.createElement('span');
      counter.style.cssText = 'font-size:13px;font-variant-numeric:tabular-nums';
      const nextBtn = mkBtn('Next');
      nav.append(prevBtn, counter, nextBtn);

      const render = () => {
        const it = items[cur];
        title.textContent = it.title || '';
        counter.textContent = `${cur + 1} / ${items.length}`;
        prevBtn.disabled = cur === 0;
        nextBtn.disabled = cur >= items.length - 1;
        prevBtn.style.opacity = cur === 0 ? '0.4' : '1';
        nextBtn.style.opacity = cur >= items.length - 1 ? '0.4' : '1';
        stage.textContent = '';
        const srcRaw = String(it.src || '');
        const src = /^https?:\/\//i.test(srcRaw) ? srcRaw : `/_ag_fs?path=${encodeURIComponent(srcRaw)}`;
        if (it.type === 'video' || /\.(mp4|m4v|webm|mov|mkv)(\?|$)/i.test(srcRaw)) {
          const v = document.createElement('video');
          v.src = src;
          v.controls = true;
          v.autoplay = true;
          v.playsInline = true;
          v.style.cssText = 'max-width:100%;max-height:100%;border-radius:8px';
          stage.appendChild(v);
        } else {
          const img = document.createElement('img');
          img.src = src;
          img.style.cssText = 'max-width:100%;max-height:100%;object-fit:contain;border-radius:6px';
          stage.appendChild(img);
        }
        shareBtn.style.display = /^https?:\/\//i.test(srcRaw) ? 'none' : '';
      };

      const close = () => {
        overlay.remove();
        resolve({ index: cur });
      };
      overlay.__close = close;

      closeBtn.onclick = close;
      shareBtn.onclick = () => {
        const it = items[cur];
        if (it && it.src && !/^https?:\/\//i.test(it.src)) {
          callAsync((id) => N.shareFile(id, it.src, it.title || '')).catch(() => {});
        }
      };
      prevBtn.onclick = () => { if (cur > 0) { cur--; render(); } };
      nextBtn.onclick = () => { if (cur < items.length - 1) { cur++; render(); } };

      let tx = 0;
      stage.addEventListener('touchstart', (e) => { tx = e.touches[0]?.clientX || 0; }, { passive: true });
      stage.addEventListener('touchend', (e) => {
        const dx = (e.changedTouches[0]?.clientX || 0) - tx;
        if (dx > 60 && cur > 0) { cur--; render(); }
        else if (dx < -60 && cur < items.length - 1) { cur++; render(); }
      }, { passive: true });

      overlay.append(bar, stage);
      if (items.length > 1) overlay.appendChild(nav);
      document.body.appendChild(overlay);
      render();
    });
  }

  let initialIntent = null;
  try {
    const raw = N.getInitialIntent();
    if (raw && raw !== 'null') initialIntent = JSON.parse(raw);
  } catch {}

  window.AntiGem = {
    theme: { dark: (() => { try { return Boolean(N.isDark()); } catch { return true; } })(), colors: {} },
    storage: {
      get(key, fallback) {
        try {
          const raw = N.kvGet(String(key), JSON.stringify(fallback === undefined ? null : fallback));
          return JSON.parse(raw);
        } catch {
          return fallback;
        }
      },
      set(key, val) {
        try { N.kvSet(String(key), JSON.stringify(val)); } catch {}
      },
    },
    permissions: {
      query(name) {
        try { return N.queryPermission(String(name)); } catch { return 'granted'; }
      },
      request(name) {
        return callAsync((id) => N.requestPermission(id, String(name)));
      },
    },
    ui: {
      statusBar() {},
      toast(text, opts) {
        try { N.toast(String(text || ''), Boolean(opts && opts.long)); } catch {}
      },
      confirm(x) {
        const o = typeof x === 'string' ? { message: x } : (x || {});
        return callAsync((id) => N.dialogConfirm(id, o.title || 'Confirm', o.message || '', o.ok || 'OK', o.cancel || 'Cancel'));
      },
      prompt(x) {
        const o = typeof x === 'string' ? { message: x } : (x || {});
        return callAsync((id) => N.dialogPrompt(id, o.title || '', o.message || '', o.value || '', o.placeholder || '', o.ok || 'OK'));
      },
      sheet(o) {
        const opts = o || {};
        return callAsync((id) => N.dialogSheet(id, opts.title || '', JSON.stringify(opts.items || [])));
      },
      pickDate(o) {
        return callAsync((id) => N.pickDate(id, (o && o.value) || ''));
      },
      pickTime(o) {
        return callAsync((id) => N.pickTime(id, (o && o.value) || ''));
      },
      viewMedia(arg) {
        const opts = Array.isArray(arg) ? { items: arg.map((s) => (typeof s === 'string' ? { src: s } : s)), index: 0 } : (arg || {});
        return openMediaViewer(opts);
      },
    },
    device: {
      haptic(kind) { try { N.haptic(String(kind || 'light')); } catch {} },
      copy(text) { try { N.copy(String(text || '')); } catch {} return Promise.resolve(); },
      paste() { try { return Promise.resolve(N.paste() || ''); } catch { return Promise.resolve(''); } },
      openUrl(url) { try { N.openUrl(String(url || '')); } catch {} return Promise.resolve(); },
    },
    fs: {
      url(path) { return `/_ag_fs?path=${encodeURIComponent(String(path || ''))}`; },
      exists(path) { return Promise.resolve(Boolean(N.fsExists(String(path || '')))); },
      mkdir(path) { return Promise.resolve(Boolean(N.fsMkdir(String(path || '')))); },
      read(path) { return Promise.resolve(String(N.fsRead(String(path || '')))); },
      readJSON(path) {
        return Promise.resolve().then(() => JSON.parse(String(N.fsRead(String(path || '')))));
      },
      write(path, text) { return Promise.resolve(Boolean(N.fsWrite(String(path || ''), String(text || '')))); },
      delete(path) { return Promise.resolve(Boolean(N.fsDelete(String(path || '')))); },
      list(path) {
        return Promise.resolve().then(() => JSON.parse(String(N.fsList(String(path || '')) || '[]')));
      },
      pick(opts) {
        return callAsync((id) => N.pickFile(id, (opts && opts.accept) || '*/*'));
      },
    },
    intent: {
      current: initialIntent,
      send(opts) {
        const o = opts || {};
        return callAsync((id) => N.shareFile(id, o.path || '', o.title || ''));
      },
    },
    notify: {
      show(o) {
        const opts = o || {};
        try { N.notify(String(opts.title || 'RedVault'), String(opts.body || '')); } catch {}
        return Promise.resolve();
      },
    },
    mcp: {
      call(server, tool, args) {
        if (tool === 'terminal_list_sessions') {
          return Promise.resolve({ isError: false, content: [{ type: 'text', text: JSON.stringify([{ session_id: 'native-1' }]) }] });
        }
        if (tool === 'terminal_create_session') {
          return Promise.resolve({ isError: false, content: [{ type: 'text', text: JSON.stringify({ session_id: 'native-1' }) }] });
        }
        if (tool === 'terminal_send_command') {
          const cmd = String((args && args.command) || '');
          return callAsync((id) => N.runShellAsync(id, encodeUtf8B64(cmd)));
        }
        return Promise.resolve({ isError: true, content: [{ type: 'text', text: `Unsupported tool: ${tool}` }] });
      },
    },
    on(event, cb) {
      if (!listeners.has(event)) listeners.set(event, []);
      listeners.get(event).push(cb);
      return () => {
        const arr = listeners.get(event) || [];
        const i = arr.indexOf(cb);
        if (i >= 0) arr.splice(i, 1);
      };
    },
    onBack(cb) {
      backHandlers.push(cb);
      return () => {
        const i = backHandlers.indexOf(cb);
        if (i >= 0) backHandlers.splice(i, 1);
      };
    },
  };
})();
