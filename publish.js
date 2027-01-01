// RedVault Publish & Scheduler module (ES module, zero external deps).

export function createPublisherUI(ctx) {
  const { AG, OUT_ROOT, STATE_DIR, runShell, extractJson, shellQuote, formatBytes, queryPerm, switchTab, makeEl, onPosted } = ctx;
  const $ = (id) => document.getElementById(id);

  const CHAR_LIMITS = [
    ['cap-telegram', 'cnt-cap-telegram', 1020],
    ['cap-bluesky', 'cnt-cap-bluesky', 300],
    ['cap-mastodon', 'cnt-cap-mastodon', 500],
    ['cap-discord', 'cnt-cap-discord', 1950],
    ['cap-facebook', 'cnt-cap-facebook', 2000],
    ['cap-instagram', 'cnt-cap-instagram', 2200],
    ['cap-reddit', 'cnt-cap-reddit', 300],
    ['cap-x', 'cnt-cap-x', 280],
  ];

  function localTodayIso() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  const pubState = {
    media: null, // { path, name, size, kind }
    bulkFiles: [],
    tone: 'flirty',
    cfgTab: 'telegram',
    schedDate: '',
    schedTime: '',
    pickingFromVault: false,
    scriptSynced: false,
    platformStatus: {},
    queue: [],
  };

  function updateCharCounts() {
    for (const [inputId, cntId, max] of CHAR_LIMITS) {
      const el = $(inputId);
      const out = $(cntId);
      if (!el || !out) continue;
      const len = (el.value || '').length;
      out.textContent = `${len}/${max}`;
      out.classList.toggle('is-over', len > max);
    }
  }

  function encodeB64Json(obj) {
    return btoa(unescape(encodeURIComponent(JSON.stringify(obj))));
  }

  async function ensurePublisherScript() {
    if (pubState.scriptSynced) return;
    const check = await runShell(
      'if [ -f "$HOME/mini-apps/reddit-vault/publisher.py" ]; then echo DEV; elif [ -f "$HOME/.local/share/reddit-vault/publisher.py" ]; then echo INSTALLED; else echo MISSING; fi',
      { timeoutMs: 20000 }
    );
    if (check.includes('DEV') || check.includes('INSTALLED')) {
      pubState.scriptSynced = true;
      return;
    }
    const resp = await fetch('/publisher.py');
    if (!resp.ok) throw new Error('Bundled publisher.py could not be loaded.');
    const src = await resp.text();
    const b64 = btoa(unescape(encodeURIComponent(src)));
    await runShell('mkdir -p "$HOME/.local/share/reddit-vault" && : > "$HOME/.local/share/reddit-vault/publisher.py.b64"', { timeoutMs: 15000 });
    for (let i = 0; i < b64.length; i += 2400) {
      await runShell(`printf '%s' ${shellQuote(b64.slice(i, i + 2400))} >> "$HOME/.local/share/reddit-vault/publisher.py.b64"`, { timeoutMs: 15000 });
    }
    await runShell(
      'base64 -d "$HOME/.local/share/reddit-vault/publisher.py.b64" > "$HOME/.local/share/reddit-vault/publisher.py" && rm -f "$HOME/.local/share/reddit-vault/publisher.py.b64" && chmod +x "$HOME/.local/share/reddit-vault/publisher.py"',
      { timeoutMs: 15000 }
    );
    pubState.scriptSynced = true;
  }

  async function callPublisher(argsList, { timeoutMs = 60000 } = {}) {
    await ensurePublisherScript();
    const quoted = argsList.map(shellQuote).join(' ');
    const cmd = `PUB="$HOME/mini-apps/reddit-vault/publisher.py"; [ -f "$PUB" ] || PUB="$HOME/.local/share/reddit-vault/publisher.py"; python3 "$PUB" ${quoted}`;
    const out = await runShell(cmd, { timeoutMs });
    const parsed = extractJson(out);
    if (!parsed) throw new Error(`Unexpected publisher output: ${String(out || '').slice(0, 200)}`);
    return parsed;
  }

  function escapeHtml(s) {
    return String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function trimWords(text, maxLen) {
    const t = String(text || '').replace(/\s+/g, ' ').trim();
    if (t.length <= maxLen) return t;
    let cut = t.slice(0, Math.max(0, maxLen - 1));
    const idx = cut.lastIndexOf(' ');
    if (idx > maxLen * 0.45) cut = cut.slice(0, idx);
    return cut.replace(/[\s,.;:-]+$/, '') + '…';
  }

  function parseTags(raw) {
    const seen = new Set();
    const out = [];
    for (const part of String(raw || '').split(/[\s,]+/)) {
      const clean = part.trim().replace(/^#+/, '').replace(/[^A-Za-z0-9_]/g, '');
      if (clean && !seen.has(clean.toLowerCase())) {
        seen.add(clean.toLowerCase());
        out.push(clean);
      }
    }
    return out;
  }

  function buildLocalCaptions() {
    const base = ($('pub-idea').value || '').replace(/\s+/g, ' ').trim()
      || (pubState.media?.kind === 'video' ? 'Just posted a new clip' : 'New drop just went live');
    const nsfw = $('pub-nsfw').checked;
    const link = ($('pub-link').value || '').trim();
    const rawTags = parseTags($('pub-tags').value);
    const tags = rawTags.length ? rawTags : (nsfw ? ['NSFW', 'newpost', 'exclusive'] : ['newpost', 'update']);
    const hash3 = tags.slice(0, 3).map((t) => `#${t}`).join(' ');
    const hash2 = tags.slice(0, 2).map((t) => `#${t}`).join(' ');
    const rgTags = tags.slice(0, 6).map((t) => t.toLowerCase()).join(', ');

    const pick = (arr) => arr[Math.abs(base.length + pubState.tone.length) % arr.length];
    let rdHook, xHook, bsHook, tgLead, ofLead;
    if (pubState.tone === 'teaser') {
      rdHook = pick([`${base} — wait till you see the rest`, `Quick peek: ${base}`]);
      xHook = pick([`Quick teaser: ${base}`, `Preview before the full drop — ${base}`]);
      bsHook = `Sharing a peek today: ${base}`;
      tgLead = 'Preview drop';
      ofLead = `Saw the tease? Here is the full moment: ${base}`;
    } else if (pubState.tone === 'direct') {
      rdHook = base;
      xHook = `New upload: ${base}`;
      bsHook = `New post: ${base}`;
      tgLead = 'New upload';
      ofLead = `Live now: ${base}`;
    } else if (pubState.tone === 'minimal') {
      rdHook = base;
      xHook = base;
      bsHook = base;
      tgLead = base;
      ofLead = base;
    } else {
      rdHook = pick([`${base} — honest thoughts?`, `${base}. Rate the vibe 1–10?`]);
      xHook = pick([`${base} — worth the wait?`, `Mood right now: ${base}`]);
      bsHook = `Hope this makes your day — ${base}`;
      tgLead = 'Fresh for the channel';
      ofLead = `Just unlocked for my favorites: ${base}`;
    }

    const rdTitle = trimWords(rdHook, 280);
    const xTail = [hash3, link].filter(Boolean).join(' ');
    const xText = xTail ? `${trimWords(xHook, Math.max(60, 275 - xTail.length - 2))}\n\n${xTail}` : trimWords(xHook, 275);
    const bsExtra = [nsfw ? '18+' : '', link].filter(Boolean).join(' · ');
    const bsTail = [bsExtra, hash2].filter(Boolean).join(' ');
    const bsText = bsTail ? `${trimWords(bsHook, Math.max(60, 295 - bsTail.length - 2))}\n\n${bsTail}` : trimWords(bsHook, 295);

    const tgLines = [`<b>${escapeHtml(pubState.tone === 'minimal' ? base : tgLead)}</b>`];
    if (pubState.tone !== 'minimal') tgLines.push(escapeHtml(base));
    if (link) tgLines.push(`<a href="${escapeHtml(link)}">More here</a>`);
    if (hash3) tgLines.push(hash3);

    // Instagram & Facebook SFW teasers: strip explicit tags, clean bio/page CTA
    const sfwBlocked = new Set(['nsfw', 'porn', 'xxx', 'nude', 'nudity', 'explicit', '18plus', 'adult', 'gonewild', 'sex', 'sexual', 'fetish', 'bbwnsfw']);
    const igTags = tags.filter((t) => !sfwBlocked.has(t.toLowerCase()));
    const igHash = (igTags.length ? igTags : ['newpost', 'ootd', 'mood']).slice(0, 4).map((t) => `#${t}`).join(' ');
    const igHook = pubState.tone === 'minimal' ? base : `${base}\n\nMore updates linked in bio.`;
    const igCaption = `${igHook}\n\n${igHash}`.slice(0, 2100);
    const fbHook = pubState.tone === 'minimal' ? base : `${base}\n\nCheck the pinned link for more updates.`;
    const fbHash = (igTags.length ? igTags : ['newpost', 'style']).slice(0, 3).map((t) => `#${t}`).join(' ');
    const fbCaption = `${fbHook}\n\n${fbHash}`.slice(0, 2000);

    const dcLines = [pubState.tone === 'minimal' ? base : `**${base}**`];
    if (link) dcLines.push(link);
    if (hash3) dcLines.push(hash3);

    const msTail = [hash3, link].filter(Boolean).join(' ');
    const msText = msTail ? `${trimWords(bsHook, Math.max(80, 485 - msTail.length - 2))}\n\n${msTail}` : trimWords(bsHook, 485);

    const fetlifeCaption = `${base}\n\nThoughts? Drop a comment below.${link ? `\n${link}` : ''}`.slice(0, 1500);
    const loyalfansCaption = `${ofLead}\n\n${link || 'Message me for customs & full sets.'}`.slice(0, 950);
    const c4sKeywords = (tags.length ? tags : ['bbw', 'mistress', 'femdom', 'new']).slice(0, 8).map((t) => t.toLowerCase()).join(', ');
    const clips4saleCaption = `${trimWords(base, 80)}\nKeywords: ${c4sKeywords}`;
    const iwcKeywords = (tags.length ? tags : ['femdom', 'worship', 'bbw', 'custom']).slice(0, 8).map((t) => t.toLowerCase()).join(', ');
    const iwantclipsCaption = `${trimWords(base, 80)}\nTags: ${iwcKeywords}\n${link || 'DM for customs & exclusive sets.'}`.slice(0, 950);
    const mvTags = (tags.length ? tags : ['ManyVids', 'newclip', 'exclusive']).slice(0, 5).map((t) => `#${t}`).join(' ');
    const manyvidsCaption = `${ofLead}\n\n${mvTags}${link ? `\n${link}` : ''}`.slice(0, 950);

    return {
      reddit_title: rdTitle,
      x_text: xText,
      bluesky_text: bsText,
      mastodon_text: msText,
      telegram_caption: tgLines.join('\n').slice(0, 990),
      discord_text: dcLines.join('\n').slice(0, 1900),
      redgifs_title: trimWords(base, 80),
      redgifs_tags: rgTags,
      onlyfans_caption: `${ofLead}\n\n${link || 'DM me what you want next.'}`.slice(0, 950),
      fansly_caption: `${base}\nFull set waiting for you here.${link ? ' ' + link : ''}`.slice(0, 950),
      instagram_caption: igCaption,
      facebook_caption: fbCaption,
      fetlife_caption: fetlifeCaption,
      loyalfans_caption: loyalfansCaption,
      clips4sale_caption: clips4saleCaption,
      iwantclips_caption: iwantclipsCaption,
      manyvids_caption: manyvidsCaption,
    };
  }

  function applyCaptions(caps) {
    $('cap-telegram').value = caps.telegram_caption || '';
    $('cap-bluesky').value = caps.bluesky_text || '';
    $('cap-mastodon').value = caps.mastodon_text || '';
    $('cap-discord').value = caps.discord_text || '';
    $('cap-reddit').value = caps.reddit_title || '';
    $('cap-x').value = caps.x_text || '';
    $('cap-redgifs').value = `${caps.redgifs_title || ''}\nTags: ${caps.redgifs_tags || ''}`;
    $('cap-onlyfans').value = caps.onlyfans_caption || '';
    $('cap-fansly').value = caps.fansly_caption || '';
    $('cap-instagram').value = caps.instagram_caption || '';
    $('cap-facebook').value = caps.facebook_caption || '';
    $('cap-fetlife').value = caps.fetlife_caption || '';
    $('cap-loyalfans').value = caps.loyalfans_caption || '';
    $('cap-clips4sale').value = caps.clips4sale_caption || '';
    $('cap-iwantclips').value = caps.iwantclips_caption || '';
    $('cap-manyvids').value = caps.manyvids_caption || '';
    updateCharCounts();
  }

  function currentCaptions() {
    return {
      telegram_caption: $('cap-telegram').value.trim(),
      bluesky_text: $('cap-bluesky').value.trim(),
      mastodon_text: $('cap-mastodon').value.trim(),
      discord_text: $('cap-discord').value.trim(),
      facebook_caption: $('cap-facebook').value.trim(),
      instagram_caption: $('cap-instagram').value.trim(),
      reddit_title: $('cap-reddit').value.trim(),
      x_text: $('cap-x').value.trim(),
    };
  }

  function selectedPlatforms() {
    const out = [];
    if ($('pub-on-telegram').checked) out.push('telegram');
    if ($('pub-on-bluesky').checked) out.push('bluesky');
    if ($('pub-on-mastodon').checked) out.push('mastodon');
    if ($('pub-on-discord').checked) out.push('discord');
    if ($('pub-on-facebook').checked) out.push('facebook');
    if ($('pub-on-instagram').checked) out.push('instagram');
    if ($('pub-on-reddit').checked) out.push('reddit');
    if ($('pub-on-x').checked) out.push('x');
    return out;
  }

  function renderMediaWarnings(file) {
    const wrap = $('pub-warnings');
    wrap.textContent = '';
    if (!file) {
      wrap.hidden = true;
      return;
    }
    const sz = Number(file.size) || 0;
    const warns = [];
    if (sz > 49 * 1048576) warns.push(`Telegram Bot API limit is ~50 MB (file is ${formatBytes(sz)}).`);
    if (sz > 10 * 1048576) warns.push(`Discord standard webhook limit is 10 MB (file is ${formatBytes(sz)}).`);
    if ((file.kind === 'image' || file.kind === 'gif') && sz > 1_000_000) {
      warns.push(`Bluesky image/GIF blob limit is ~1 MB (original file is ${formatBytes(sz)}, not resized).`);
    }
    if (file.kind === 'gif' && sz > 15 * 1048576) {
      warns.push(`X GIF limit is 15 MB (original file is ${formatBytes(sz)}).`);
    }
    if (file.kind === 'image' && sz > 5 * 1048576) {
      warns.push(`X image limit is 5 MB (original file is ${formatBytes(sz)}).`);
    }
    wrap.hidden = warns.length === 0;
    for (const w of warns) {
      wrap.appendChild(makeEl('p', 'rv-warning-note', w));
    }
  }

  function setMedia(file) {
    pubState.media = file;
    pubState.pickingFromVault = false;
    $('pub-preview-wrap').hidden = !file;
    if (!file) {
      renderMediaWarnings(null);
      return;
    }
    $('pub-media-sub').textContent = 'Original file kept untouched.';
    $('pub-preview-img').src = AG.fs.url(file.path, { thumb: 240 });
    $('pub-media-name').textContent = file.name;
    $('pub-media-info').textContent = `${file.kind.toUpperCase()} · ${formatBytes(file.size)}`;
    renderMediaWarnings(file);
  }

  function renderPlatformBadges(platforms) {
    pubState.platformStatus = platforms || {};
    const names = [];
    for (const p of ['telegram', 'bluesky', 'mastodon', 'discord', 'facebook', 'instagram', 'reddit', 'x']) {
      const ok = Boolean(platforms?.[p]?.configured);
      const badge = $(`pub-state-${p}`);
      if (badge) {
        badge.textContent = ok ? 'READY' : 'SETUP';
        badge.className = `rv-mini-tag${ok ? ' is-nsfw' : ''}`;
      }
      const chk = $(`pub-on-${p}`);
      if (chk) chk.checked = ok;
      if (ok) names.push(p);
    }
    $('pub-cfg-status-line').textContent = names.length
      ? `Configured: ${names.join(', ')}`
      : 'No publisher accounts configured yet.';
    if (platforms?.reddit?.default_subreddit && !$('pub-reddit-sr').value.trim()) {
      $('pub-reddit-sr').value = platforms.reddit.default_subreddit;
    }
  }

  function renderQueue(queue) {
    pubState.queue = Array.isArray(queue) ? queue : [];
    const ul = $('pub-queue-list');
    ul.textContent = '';
    $('pub-queue-empty').hidden = pubState.queue.length > 0;
    for (const item of pubState.queue) {
      const li = makeEl('li', 'rv-queue-item');
      const meta = makeEl('div', 'rv-queue-meta');
      meta.appendChild(makeEl('span', 'rv-queue-title', item.media_name || item.id));
      const dtStr = item.scheduled_at ? new Date(item.scheduled_at).toLocaleString() : 'Now';
      meta.appendChild(makeEl('span', 'rv-queue-sub', `${item.status.toUpperCase()} · ${(item.platforms || []).join(', ')} · ${dtStr}`));
      if ((item.status === 'failed' || item.status === 'partial') && item.error) {
        meta.appendChild(makeEl('span', 'rv-queue-err', item.error));
      }
      li.appendChild(meta);
      const del = makeEl('button', 'rv-btn rv-btn-text rv-btn-sm', 'Delete');
      del.type = 'button';
      del.addEventListener('click', async () => {
        try {
          const res = await callPublisher(['queue-delete', '--out', OUT_ROOT, '--id', item.id], { timeoutMs: 20000 });
          renderQueue(res.queue || []);
          AG.ui.toast('Removed from queue');
        } catch (e) {
          AG.ui.toast(e.message || 'Delete failed');
        }
      });
      li.appendChild(del);
      ul.appendChild(li);
    }
  }

  function renderPublishResults(results, errFallback) {
    const box = $('pub-results');
    box.hidden = false;
    box.textContent = '';
    const entries = Object.entries(results || {});
    if (!entries.length && errFallback) {
      box.appendChild(makeEl('p', 'rv-warning-note', errFallback));
      return;
    }
    for (const [plat, r] of entries) {
      const line = makeEl('div', 'rv-status-item');
      line.appendChild(makeEl('span', 'rv-status-key', plat));
      const val = makeEl('span', `rv-status-val ${r.ok ? 'is-ok' : 'is-err'}`, r.ok ? (r.url ? 'Posted' : 'Sent') : (r.error || 'Failed').slice(0, 180));
      line.appendChild(val);
      box.appendChild(line);
    }
  }

  function updateWhenLabel() {
    if (!pubState.schedDate && !pubState.schedTime) {
      $('pub-when-label').textContent = 'Now';
      return;
    }
    const d = pubState.schedDate || localTodayIso();
    const t = pubState.schedTime || '12:00';
    $('pub-when-label').textContent = `${d} ${t}`;
  }

  function scheduledEpochMs() {
    if (!pubState.schedDate && !pubState.schedTime) return Date.now();
    const d = pubState.schedDate || localTodayIso();
    const t = pubState.schedTime || '12:00';
    const ms = Date.parse(`${d}T${t}:00`);
    return Number.isFinite(ms) ? ms : Date.now();
  }

  async function refreshStatusAndQueue() {
    try {
      if (queryPerm(`storage:${OUT_ROOT}`) === 'granted') {
        const qp = `${STATE_DIR}/publish_queue.json`;
        if (await AG.fs.exists(qp)) {
          const q = await AG.fs.readJSON(qp).catch(() => []);
          renderQueue(q);
        }
      }
      if (queryPerm('mcp:terminal_mcp') === 'granted') {
        const res = await callPublisher(['status', '--out', OUT_ROOT], { timeoutMs: 25000 });
        if (res.ok) renderPlatformBadges(res.platforms);
      }
    } catch {}
  }

  function buildPublishPayload() {
    if (!pubState.media) {
      AG.ui.toast('Select a media file from Vault first');
      return null;
    }
    const platforms = selectedPlatforms();
    if (!platforms.length) {
      AG.ui.toast('Check at least one platform');
      return null;
    }
    return {
      media_path: pubState.media.path,
      platforms,
      captions: currentCaptions(),
      reddit_subreddit: $('pub-reddit-sr').value.trim(),
      reddit_flair: $('pub-reddit-flair').value.trim(),
      ig_public_url: $('pub-ig-url').value.trim(),
      nsfw: $('pub-nsfw').checked,
      tg_spoiler: $('pub-tg-spoiler').checked,
      scheduled_at: scheduledEpochMs(),
    };
  }

  function bindPublishEvents() {
    $('btn-pub-pick-vault').addEventListener('click', () => {
      pubState.pickingFromVault = true;
      switchTab('vault');
      AG.ui.toast('Open any item menu (⋮) → Send to Publish');
    });

    document.querySelectorAll('[data-pub-tone]').forEach((btn) => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('[data-pub-tone]').forEach((b) => b.classList.remove('is-selected'));
        btn.classList.add('is-selected');
        pubState.tone = btn.dataset.pubTone;
      });
    });

    $('btn-pub-generate').addEventListener('click', () => {
      AG.device.haptic('light');
      applyCaptions(buildLocalCaptions());
      AG.ui.toast('Tailored captions ready');
    });

    for (const [inputId] of CHAR_LIMITS) {
      const el = $(inputId);
      if (el) el.addEventListener('input', updateCharCounts);
    }

    $('btn-pub-bulk-cancel')?.addEventListener('click', () => {
      pubState.bulkFiles = [];
      $('pub-bulk-card').hidden = true;
    });

    $('btn-pub-bulk-queue')?.addEventListener('click', async () => {
      if (!pubState.bulkFiles.length) {
        AG.ui.toast('No files selected for bulk schedule');
        return;
      }
      const ready = ['telegram', 'bluesky', 'mastodon', 'discord', 'facebook', 'instagram', 'reddit', 'x'].filter(
        (p) => Boolean(pubState.platformStatus?.[p]?.configured)
      );
      let checked = selectedPlatforms();
      if (!checked.length && ready.length) {
        ready.forEach((p) => { const c = $(`pub-on-${p}`); if (c) c.checked = true; });
        checked = ready;
      }
      if (!checked.length) {
        AG.ui.toast('Check at least one platform (configure in Settings first)');
        return;
      }
      const intervalHours = Number($('pub-bulk-interval').value) || 4;
      const startAt = (pubState.schedDate || pubState.schedTime)
        ? scheduledEpochMs()
        : (Date.now() + 5 * 60 * 1000);
      const payload = {
        media_paths: pubState.bulkFiles.map((f) => f.path),
        platforms: checked,
        idea: $('pub-idea').value.trim(),
        tone: pubState.tone,
        tags: $('pub-tags').value.trim(),
        cta_link: $('pub-link').value.trim(),
        nsfw: $('pub-nsfw').checked,
        tg_spoiler: $('pub-tg-spoiler').checked,
        reddit_subreddit: $('pub-reddit-sr').value.trim(),
        reddit_flair: $('pub-reddit-flair').value.trim(),
        ig_public_url: $('pub-ig-url').value.trim(),
        interval_hours: intervalHours,
        start_at: startAt,
      };
      const btn = $('btn-pub-bulk-queue');
      btn.disabled = true;
      btn.textContent = 'Queueing...';
      try {
        const res = await callPublisher(
          ['queue-add-batch', '--out', OUT_ROOT, '--payload-b64', encodeB64Json(payload)],
          { timeoutMs: 45000 }
        );
        if (!res.ok) {
          AG.ui.toast(res.error || 'Bulk queue failed', { long: true });
          return;
        }
        renderQueue(res.queue || []);
        AG.ui.toast(`Queued ${res.added || pubState.bulkFiles.length} post(s) every ${intervalHours}h`);
        pubState.bulkFiles = [];
        $('pub-bulk-card').hidden = true;
      } catch (e) {
        AG.ui.toast(e.message || 'Bulk schedule failed', { long: true });
      } finally {
        btn.disabled = false;
        btn.textContent = 'Queue all selected';
      }
    });

    document.querySelectorAll('[data-copy-target]').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const el = $(btn.dataset.copyTarget);
        if (!el || !el.value.trim()) {
          AG.ui.toast('Generate captions first');
          return;
        }
        await AG.device.copy(el.value);
        AG.device.haptic('light');
        AG.ui.toast('Copied');
      });
    });

    $('btn-pub-share-file').addEventListener('click', async () => {
      if (!pubState.media) {
        AG.ui.toast('Select a media file first');
        return;
      }
      await AG.intent.send({ action: 'share', path: pubState.media.path, title: pubState.media.name }).catch((e) => {
        AG.ui.toast(e.message || 'Share failed');
      });
    });

    $('btn-pub-date').addEventListener('click', async () => {
      const picked = await AG.ui.pickDate({ value: pubState.schedDate || undefined, title: 'Publish date' });
      if (picked) {
        pubState.schedDate = picked;
        updateWhenLabel();
      }
    });

    $('btn-pub-time').addEventListener('click', async () => {
      const picked = await AG.ui.pickTime({ value: pubState.schedTime || undefined });
      if (picked) {
        pubState.schedTime = picked;
        updateWhenLabel();
      }
    });

    $('btn-pub-now').addEventListener('click', async () => {
      if (!pubState.media) {
        AG.ui.toast('Select a media file from Vault first');
        return;
      }
      const ready = ['telegram', 'bluesky', 'mastodon', 'discord', 'facebook', 'instagram', 'reddit', 'x'].filter(
        (p) => Boolean(pubState.platformStatus?.[p]?.configured)
      );
      if (ready.length === 0) {
        const pick = await AG.ui.sheet({
          title: 'Connect a 1-click platform',
          items: [
            { id: 'telegram', label: 'Telegram Channel (Free Bot API)' },
            { id: 'bluesky', label: 'Bluesky (Free App Password)' },
            { id: 'mastodon', label: 'Mastodon (Free Open API)' },
            { id: 'discord', label: 'Discord (Free 18+ Webhook)' },
            { id: 'meta', label: 'Facebook Page & Instagram (SFW)' },
          ],
        });
        if (pick) {
          switchTab('settings');
          const tabBtn = document.querySelector(`[data-pub-cfg="${pick}"]`);
          if (tabBtn) tabBtn.click();
          tabBtn?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
        return;
      }
      let checked = selectedPlatforms();
      if (checked.length === 0) {
        ready.forEach((p) => { const c = $(`pub-on-${p}`); if (c) c.checked = true; });
        checked = ready;
      }
      // Auto-generate distinct tailored captions for any blank selected platform
      const fresh = buildLocalCaptions();
      const mapIds = {
        telegram: ['cap-telegram', 'telegram_caption'],
        bluesky: ['cap-bluesky', 'bluesky_text'],
        mastodon: ['cap-mastodon', 'mastodon_text'],
        discord: ['cap-discord', 'discord_text'],
        facebook: ['cap-facebook', 'facebook_caption'],
        instagram: ['cap-instagram', 'instagram_caption'],
        reddit: ['cap-reddit', 'reddit_title'],
        x: ['cap-x', 'x_text'],
      };
      for (const p of checked) {
        const [elId, key] = mapIds[p] || [];
        if (elId && !$(elId).value.trim()) $(elId).value = fresh[key] || '';
      }
      const payload = buildPublishPayload();
      if (!payload) return;
      const btn = $('btn-pub-now');
      btn.disabled = true;
      btn.textContent = `Posting to ${payload.platforms.length}...`;
      try {
        const res = await callPublisher(['publish-now', '--out', OUT_ROOT, '--payload-b64', encodeB64Json(payload)], { timeoutMs: 180000 });
        renderPublishResults(res.results, res.error);
        if (res.ok || res.partial) onPosted?.();
        AG.ui.toast(res.ok ? `Posted to ${payload.platforms.length} platform(s)` : (res.partial ? 'Some platforms posted' : 'Post failed — check results'), { long: true });
      } catch (e) {
        renderPublishResults({}, e.message || String(e));
      } finally {
        btn.disabled = false;
        btn.textContent = 'One-click post all';
      }
    });

    $('btn-pub-schedule').addEventListener('click', async () => {
      const payload = buildPublishPayload();
      if (!payload) return;
      if (!pubState.schedDate && !pubState.schedTime) {
        AG.ui.toast('Pick a date and time first');
        return;
      }
      const btn = $('btn-pub-schedule');
      btn.disabled = true;
      btn.textContent = 'Scheduling...';
      try {
        const res = await callPublisher(['queue-add', '--out', OUT_ROOT, '--payload-b64', encodeB64Json(payload)], { timeoutMs: 25000 });
        if (!res.ok) {
          AG.ui.toast(res.error || 'Could not schedule', { long: true });
          return;
        }
        renderQueue(res.queue || []);
        AG.device.haptic('success');
        AG.ui.toast('Scheduled');
      } catch (e) {
        AG.ui.toast(e.message || 'Could not schedule', { long: true });
      } finally {
        btn.disabled = false;
        btn.textContent = 'Add to schedule';
      }
    });

    $('btn-pub-copy-autorun')?.addEventListener('click', async () => {
      const cmd = `while true; do python3 "$HOME/mini-apps/reddit-vault/publisher.py" queue-run-due --out ${shellQuote(OUT_ROOT)}; sleep 300; done`;
      await AG.device.copy(cmd);
      AG.device.haptic('light');
      AG.ui.toast('Auto-scheduler Termux loop copied (runs every 5 min)', { long: true });
    });

    $('btn-pub-run-due').addEventListener('click', async () => {
      const btn = $('btn-pub-run-due');
      btn.disabled = true;
      btn.textContent = 'Running...';
      try {
        const res = await callPublisher(['queue-run-due', '--out', OUT_ROOT], { timeoutMs: 180000 });
        renderQueue(res.queue || []);
        if ((res.ran || 0) > 0) onPosted?.();
        AG.ui.toast(`Processed ${res.ran || 0} due item(s)`);
      } catch (e) {
        AG.ui.toast(e.message || 'Run due failed', { long: true });
      } finally {
        btn.disabled = false;
        btn.textContent = 'Run due';
      }
    });

    // Settings → Publishing accounts sub-tabs
    document.querySelectorAll('[data-pub-cfg]').forEach((btn) => {
      btn.addEventListener('click', () => {
        pubState.cfgTab = btn.dataset.pubCfg;
        document.querySelectorAll('[data-pub-cfg]').forEach((b) => b.classList.remove('is-selected'));
        btn.classList.add('is-selected');
        for (const k of ['telegram', 'bluesky', 'mastodon', 'discord', 'meta', 'reddit', 'x']) {
          $(`pub-cfg-${k}`).hidden = k !== pubState.cfgTab;
        }
        $('pub-cfg-result').textContent = '';
      });
    });

    $('btn-pub-cfg-save').addEventListener('click', async () => {
      const p = pubState.cfgTab;
      const payload = {};
      if (p === 'telegram') {
        payload.telegram = { bot_token: $('cfg-tg-token').value.trim(), chat_id: $('cfg-tg-chat').value.trim() };
      } else if (p === 'bluesky') {
        payload.bluesky = { handle: $('cfg-bsky-handle').value.trim().replace(/^@/, '').toLowerCase(), app_password: $('cfg-bsky-pw').value.trim(), label: $('cfg-bsky-label').value };
      } else if (p === 'mastodon') {
        payload.mastodon = { instance: $('cfg-masto-instance').value.trim(), access_token: $('cfg-masto-token').value.trim(), visibility: $('cfg-masto-vis').value };
      } else if (p === 'discord') {
        payload.discord = { webhook_url: $('cfg-dc-webhook').value.trim() };
      } else if (p === 'meta') {
        const tok = $('cfg-meta-token').value.trim();
        const fbId = $('cfg-fb-page-id').value.trim();
        const igId = $('cfg-ig-user-id').value.trim();
        if (fbId || tok) payload.facebook = { page_id: fbId, page_token: tok };
        if (igId) payload.instagram = { ig_user_id: igId, access_token: tok };
      } else if (p === 'reddit') {
        payload.reddit = {
          client_id: $('cfg-rd-cid').value.trim(),
          client_secret: $('cfg-rd-csec').value.trim(),
          username: $('cfg-rd-user').value.trim(),
          password: $('cfg-rd-pw').value.trim(),
          default_subreddit: $('cfg-rd-sr').value.trim(),
        };
      } else if (p === 'x') {
        payload.x = {
          api_key: $('cfg-x-ak').value.trim(),
          api_secret: $('cfg-x-as').value.trim(),
          access_token: $('cfg-x-at').value.trim(),
          access_secret: $('cfg-x-ats').value.trim(),
        };
      }
      try {
        const res = await callPublisher(['save-config', '--payload-b64', encodeB64Json(payload)], { timeoutMs: 25000 });
        if (!res.ok) {
          $('pub-cfg-result').className = 'rv-inline-result is-err';
          $('pub-cfg-result').textContent = res.error || 'Save failed';
          return;
        }
        renderPlatformBadges(res.platforms);
        $('pub-cfg-result').className = 'rv-inline-result is-ok';
        $('pub-cfg-result').textContent = `${p} saved`;
        // Clear sensitive inputs after saving
        ['cfg-tg-token', 'cfg-bsky-pw', 'cfg-masto-token', 'cfg-dc-webhook', 'cfg-meta-token', 'cfg-rd-csec', 'cfg-rd-pw', 'cfg-x-ak', 'cfg-x-as', 'cfg-x-at', 'cfg-x-ats'].forEach((id) => {
          if ($(id)) $(id).value = '';
        });
      } catch (e) {
        $('pub-cfg-result').className = 'rv-inline-result is-err';
        $('pub-cfg-result').textContent = e.message || 'Save failed';
      }
    });

    $('btn-pub-cfg-test').addEventListener('click', async () => {
      const p = pubState.cfgTab;
      const out = $('pub-cfg-result');
      out.className = 'rv-inline-result';
      out.textContent = 'Testing...';
      try {
        if (p === 'meta') {
          const fbRes = await callPublisher(['test-platform', '--platform', 'facebook'], { timeoutMs: 30000 });
          const igConfigured = Boolean(pubState.platformStatus?.instagram?.configured);
          let msg = `FB: ${fbRes.message || fbRes.error}`;
          let ok = Boolean(fbRes.ok);
          if (igConfigured) {
            const igRes = await callPublisher(['test-platform', '--platform', 'instagram'], { timeoutMs: 30000 });
            msg += ` | IG: ${igRes.message || igRes.error}`;
            ok = ok && Boolean(igRes.ok);
          }
          out.textContent = msg;
          out.classList.add(ok ? 'is-ok' : 'is-err');
          return;
        }
        const res = await callPublisher(['test-platform', '--platform', p], { timeoutMs: 30000 });
        out.textContent = res.message || res.error || (res.ok ? 'OK' : 'Failed');
        out.classList.add(res.ok ? 'is-ok' : 'is-err');
      } catch (e) {
        out.textContent = e.message || 'Test failed';
        out.classList.add('is-err');
      }
    });

    $('btn-pub-cfg-clear').addEventListener('click', async () => {
      const p = pubState.cfgTab;
      const ok = await AG.ui.confirm({ title: `Clear ${p} keys?`, message: 'Saved credentials will be removed.', ok: 'Clear', destructive: true });
      if (!ok) return;
      try {
        const body = p === 'meta' ? { clear_facebook: true, clear_instagram: true } : { [`clear_${p}`]: true };
        const res = await callPublisher(['save-config', '--payload-b64', encodeB64Json(body)], { timeoutMs: 25000 });
        renderPlatformBadges(res.platforms);
        $('pub-cfg-result').textContent = 'Cleared';
        $('pub-cfg-result').className = 'rv-inline-result';
      } catch (e) {
        AG.ui.toast(e.message || 'Clear failed');
      }
    });
  }

  bindPublishEvents();
  updateCharCounts();

  return {
    sendFile(file) {
      setMedia(file);
      pubState.bulkFiles = [];
      $('pub-bulk-card').hidden = true;
      switchTab('publish');
      if (!$('cap-telegram').value.trim()) {
        applyCaptions(buildLocalCaptions());
      } else {
        updateCharCounts();
      }
    },
    openBulkSchedule(files) {
      const list = Array.isArray(files) ? files.filter((f) => f && f.path) : [];
      if (!list.length) return;
      pubState.bulkFiles = list;
      setMedia(list[0]);
      $('pub-bulk-card').hidden = false;
      $('pub-bulk-title').textContent = `Bulk schedule (${list.length} files)`;
      switchTab('publish');
      refreshStatusAndQueue();
      AG.ui.toast(`Ready to schedule ${list.length} file(s)`);
    },
    onTabOpen() {
      updateCharCounts();
      refreshStatusAndQueue();
    },
    onSettingsOpen() {
      refreshStatusAndQueue();
    },
    isPicking() {
      return pubState.pickingFromVault;
    },
  };
}
