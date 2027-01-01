// RedVault Reddit Posts Browser module (ES module, zero external deps).

export function createBrowseUI(ctx) {
  const {
    RV,
    callEngine,
    queryPerm,
    makeEl,
    makeSvg,
    switchTab,
    getFavorites,
    getGrabTarget,
    saveSinglePost,
  } = ctx;

  const $ = (id) => document.getElementById(id);

  const bState = {
    mode: 'search', // search | user | subreddit
    sort: 'default',
    searchSort: 'trending',
    timeRange: 'all',
    filter: 'all', // all | media | video | image | text
    includeNsfw: true,
    blurNsfw: false,
    activeQuery: '',
    after: '',
    loading: false,
    posts: [],
    communities: [],
    suggestedTags: [],
    revealedIds: new Set(),
    autoLoadedOnce: false,
    selectMode: false,
    selectedUrls: new Set(),
  };

  function updatePostsBulkUI(forceVisible = true) {
    const btn = $('btn-posts-select');
    if (btn) btn.textContent = bState.selectMode ? 'Cancel' : 'Select';
    const bar = $('posts-bulk-bar');
    if (bar) bar.hidden = !(forceVisible && bState.selectMode);
    const cnt = $('posts-bulk-count');
    if (cnt) cnt.textContent = `${bState.selectedUrls.size} selected`;
  }

  function setPostsSelectMode(on) {
    bState.selectMode = Boolean(on);
    if (!bState.selectMode) bState.selectedUrls.clear();
    updatePostsBulkUI(true);
    renderFeed();
  }

  function normalizeTarget(raw) {
    const s = String(raw || '').trim();
    if (!s) return '';
    if (/^https?:\/\//i.test(s) || /^(?:www\.|old\.|new\.|sh\.)?reddit\.com\//i.test(s)) {
      return s;
    }
    if (/^(?:@|\/?u\/|\/?user\/|\/?r\/)/i.test(s)) return s;
    return bState.mode === 'subreddit' ? `r/${s}` : s;
  }

  function formatCount(n) {
    const v = Number(n) || 0;
    if (v >= 1000000) return `${(v / 1000000).toFixed(1)}M`;
    if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
    return String(v);
  }

  function formatRelative(createdUtc, fallbackDate) {
    const ts = Number(createdUtc) || 0;
    if (!ts) return fallbackDate || '';
    const diff = Math.max(0, Math.floor(Date.now() / 1000) - ts);
    if (diff < 60) return 'now';
    if (diff < 3600) return `${Math.floor(diff / 60)}m`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
    if (diff < 86400 * 30) return `${Math.floor(diff / 86400)}d`;
    return fallbackDate || `${Math.floor(diff / (86400 * 30))}mo`;
  }

  function syncNetBanner() {
    const banner = $('posts-net-banner');
    if (!banner) return;
    banner.hidden = queryPerm('network') === 'granted';
  }

  function renderCommunityChips() {
    const box = $('posts-communities');
    if (!box) return;
    box.textContent = '';
    if (bState.mode !== 'search' || (!bState.communities.length && !bState.suggestedTags.length)) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    for (const c of bState.communities) {
      const chip = makeEl('button', 'rv-fav-chip', c.name);
      chip.type = 'button';
      chip.addEventListener('click', () => {
        setMode('subreddit');
        $('posts-input').value = c.raw;
        loadPosts({ append: false });
      });
      box.appendChild(chip);
    }
    for (const tag of bState.suggestedTags) {
      const chip = makeEl('button', 'rv-fav-chip', `#${tag}`);
      chip.type = 'button';
      chip.addEventListener('click', () => {
        setMode('search');
        $('posts-input').value = tag.toLowerCase();
        loadPosts({ append: false });
      });
      box.appendChild(chip);
    }
  }

  function renderQuickFavorites() {
    const box = $('posts-fav-chips');
    if (!box) return;
    box.textContent = '';
    if (bState.mode === 'search') {
      box.hidden = true;
      return;
    }
    const favs = (getFavorites?.() || []).slice(0, 12);
    if (!favs.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    for (const f of favs) {
      const chip = makeEl('button', 'rv-fav-chip', f.label || f.raw);
      chip.type = 'button';
      chip.addEventListener('click', () => {
        setMode(f.mode === 'subreddit' ? 'subreddit' : 'user');
        $('posts-input').value = f.label || f.raw;
        loadPosts({ append: false });
      });
      box.appendChild(chip);
    }
  }

  function populateSortOptions() {
    const sel = $('posts-sort');
    if (!sel) return;
    sel.textContent = '';
    const opts = bState.mode === 'search'
      ? [
          ['trending', 'Trending'],
          ['latest', 'Latest'],
          ['top', 'Top · 28d'],
        ]
      : [
          ['default', 'Latest'],
          ['top_day', 'Top · Today'],
          ['top_week', 'Top · Week'],
          ['top_month', 'Top · Month'],
          ['top_all', 'Top · All'],
        ];
    for (const [val, label] of opts) {
      const o = document.createElement('option');
      o.value = val;
      o.textContent = label;
      sel.appendChild(o);
    }
    sel.value = bState.mode === 'search' ? bState.searchSort : (bState.sort === 'top' ? `top_${bState.timeRange}` : 'default');
  }

  function setMode(mode) {
    bState.mode = (mode === 'subreddit' || mode === 'user') ? mode : 'search';
    document.querySelectorAll('[data-posts-mode]').forEach((b) => {
      b.classList.toggle('is-selected', b.dataset.postsMode === bState.mode);
    });
    const isSearch = bState.mode === 'search';
    $('posts-input').placeholder = isSearch
      ? 'Search 18+ keyword...'
      : (bState.mode === 'subreddit' ? 'community (e.g. pics)' : 'username (e.g. name)');
    $('btn-posts-load').textContent = isSearch ? 'Search' : 'Load';
    const textChip = $('posts-chip-text');
    if (textChip) {
      textChip.hidden = isSearch;
      if (isSearch && bState.filter === 'text') {
        bState.filter = 'all';
        document.querySelectorAll('[data-posts-filter]').forEach((c) => {
          c.classList.toggle('is-selected', c.dataset.postsFilter === 'all');
        });
      }
    }
    const nsfwChk = $('posts-nsfw');
    if (nsfwChk) {
      if (isSearch) {
        nsfwChk.checked = true;
        nsfwChk.disabled = true;
        bState.includeNsfw = true;
      } else {
        nsfwChk.disabled = false;
      }
    }
    populateSortOptions();
    renderCommunityChips();
    renderQuickFavorites();
  }

  function matchesFilter(post) {
    if (bState.filter === 'all') return true;
    if (bState.filter === 'media') return Boolean(post.has_media);
    if (bState.filter === 'video') return post.kind === 'video' || post.kind === 'gif';
    if (bState.filter === 'image') return post.kind === 'image' || post.kind === 'gallery';
    if (bState.filter === 'text') return post.kind === 'text' || Boolean(post.selftext);
    return true;
  }

  function renderFeed() {
    const feed = $('posts-feed');
    const empty = $('posts-empty');
    const moreWrap = $('posts-more-wrap');
    const summary = $('posts-summary');
    feed.textContent = '';

    const visible = bState.posts.filter(matchesFilter);
    if (bState.posts.length > 0) {
      summary.hidden = false;
      summary.textContent = `Showing ${visible.length} of ${bState.posts.length} loaded post(s)`;
    } else {
      summary.hidden = true;
    }

    if (!bState.loading && visible.length === 0) {
      empty.hidden = false;
      if (bState.posts.length > 0) {
        $('posts-empty-title').textContent = 'No matching posts';
        $('posts-empty-body').textContent = 'Switch the filter chip above to view other media types.';
      } else if (bState.mode === 'search' && bState.activeQuery) {
        $('posts-empty-title').textContent = 'No exact 18+ matches';
        $('posts-empty-body').textContent = `No posts matched all tags in "${bState.activeQuery}". Try 1–2 words or tap a suggested #tag above.`;
      } else if (bState.mode === 'search') {
        $('posts-empty-title').textContent = 'NSFW Keyword Search';
        $('posts-empty-body').textContent = 'Type 1–3 tag words (e.g. "indian bbw") to browse exact 18+ photos, GIFs, and videos.';
      } else {
        $('posts-empty-title').textContent = 'Browse Reddit posts';
        $('posts-empty-body').textContent = 'Enter a username or community name above to scroll posts, previews, videos and GIFs.';
      }
    } else {
      empty.hidden = true;
    }

    for (const post of visible) {
      const isPicked = bState.selectMode && post.has_media && bState.selectedUrls.has(post.permalink);
      const card = makeEl('article', `rv-surface rv-post-card${isPicked ? ' is-picked' : ''}`);

      // Meta row
      const meta = makeEl('div', 'rv-post-meta');
      const who = makeEl('div', 'rv-post-who');
      const labels = [];
      if (post.author) labels.push(`u/${post.author}`);
      if (post.subreddit) labels.push(`r/${post.subreddit}`);
      const dtLabel = formatRelative(post.created_utc, post.date_label);
      if (dtLabel) labels.push(dtLabel);
      who.textContent = labels.join(' · ');
      meta.appendChild(who);

      const tags = makeEl('div', 'rv-preview-tags');
      if (post.nsfw) tags.appendChild(makeEl('span', 'rv-mini-tag is-nsfw', '18+'));
      const kindMap = {
        video: 'VID',
        gif: 'GIF',
        gallery: `GAL · ${post.gallery_urls?.length || ''}`.replace(/· $/, ''),
        image: 'IMG',
        text: 'TEXT',
        link: 'LINK',
      };
      tags.appendChild(makeEl('span', 'rv-mini-tag', kindMap[post.kind] || 'POST'));
      if (bState.selectMode && post.has_media) {
        const chk = makeEl('span', 'rv-post-select-check', isPicked ? '✓' : '');
        chk.setAttribute('aria-label', isPicked ? 'Selected' : 'Not selected');
        tags.appendChild(chk);
      }
      meta.appendChild(tags);
      card.appendChild(meta);

      const togglePick = () => {
        if (!post.has_media) return;
        if (bState.selectedUrls.has(post.permalink)) bState.selectedUrls.delete(post.permalink);
        else bState.selectedUrls.add(post.permalink);
        updatePostsBulkUI(true);
        renderFeed();
      };

      if (post.has_media) {
        let lpTimer = null;
        let lpFired = false;
        let sx = 0;
        let sy = 0;
        const clearLp = () => { if (lpTimer) { clearTimeout(lpTimer); lpTimer = null; } };
        card.addEventListener('pointerdown', (ev) => {
          if (ev.target.closest('button')) return;
          lpFired = false;
          sx = ev.clientX;
          sy = ev.clientY;
          clearLp();
          lpTimer = setTimeout(() => {
            lpTimer = null;
            lpFired = true;
            RV.device.haptic('medium');
            bState.selectMode = true;
            bState.selectedUrls.add(post.permalink);
            updatePostsBulkUI(true);
            renderFeed();
          }, 420);
        });
        card.addEventListener('pointermove', (ev) => {
          if (Math.hypot(ev.clientX - sx, ev.clientY - sy) > 10) clearLp();
        });
        card.addEventListener('pointerup', clearLp);
        card.addEventListener('pointercancel', clearLp);
        card.addEventListener('click', (ev) => {
          if (lpFired) { lpFired = false; ev.stopPropagation(); return; }
          if (bState.selectMode && !ev.target.closest('button')) {
            togglePick();
          }
        });
      }

      // Title
      card.appendChild(makeEl('h3', 'rv-post-title', post.title || '(Untitled post)'));

      // Selftext (clamped, tap to expand)
      if (post.selftext) {
        const body = makeEl('p', 'rv-post-body is-clamped', post.selftext);
        body.addEventListener('click', () => body.classList.toggle('is-clamped'));
        card.appendChild(body);
      }

      // Media preview block
      const previewUrl = post.preview_url || post.thumb_url || '';
      if (previewUrl) {
        const mediaWrap = makeEl('div', 'rv-post-media');
        const shouldBlur = Boolean(post.nsfw && bState.blurNsfw && !bState.revealedIds.has(post.id));

        const img = document.createElement('img');
        img.src = previewUrl;
        img.loading = 'lazy';
        img.alt = post.title || '';
        img.referrerPolicy = 'no-referrer';
        img.className = `rv-post-img${shouldBlur ? ' is-blurred' : ''}`;

        img.addEventListener('error', () => {
          if (post.thumb_url && img.src !== post.thumb_url) {
            img.src = post.thumb_url;
            return;
          }
          mediaWrap.textContent = '';
          const fallback = makeEl('div', 'rv-post-media-fallback');
          fallback.appendChild(makeEl('span', 'rv-row-sub', queryPerm('network') === 'granted' ? 'Preview unavailable — tap Open or Save' : 'Allow Internet permission to load preview'));
          mediaWrap.appendChild(fallback);
        });

        mediaWrap.appendChild(img);

        if (shouldBlur) {
          const veil = makeEl('div', 'rv-post-veil');
          veil.appendChild(makeEl('span', 'rv-mini-tag is-nsfw', '18+ · Tap to reveal'));
          mediaWrap.appendChild(veil);
        } else if (post.kind === 'video' || post.kind === 'gif') {
          const play = makeEl('span', 'rv-post-play-pill');
          if (post.kind === 'video') {
            play.appendChild(makeSvg(['m8 5 11 7-11 7z'], '0 0 24 24', 'currentColor'));
          }
          play.appendChild(document.createTextNode(post.kind === 'video' ? 'VIDEO' : 'GIF'));
          mediaWrap.appendChild(play);
        } else if (post.kind === 'gallery' && (post.gallery_urls?.length || 0) > 1) {
          mediaWrap.appendChild(makeEl('span', 'rv-post-play-pill', `${post.gallery_urls.length} photos`));
        }

        mediaWrap.addEventListener('click', async () => {
          if (bState.selectMode && post.has_media) return;
          if (post.nsfw && bState.blurNsfw && !bState.revealedIds.has(post.id)) {
            bState.revealedIds.add(post.id);
            renderFeed();
            return;
          }
          if (post.kind === 'video') {
            const pick = await RV.ui.sheet({
              title: post.title || 'Video post',
              items: [
                { id: 'save', label: 'Save video to Vault (with audio)' },
                { id: 'open', label: 'Open post on Reddit' },
              ],
            });
            if (pick === 'save') saveSinglePost?.(post.permalink);
            else if (pick === 'open') RV.device.openUrl(post.permalink).catch(() => {});
            return;
          }
          const viewerUrls = post.kind === 'gallery' && post.gallery_urls?.length
            ? post.gallery_urls
            : [post.media_url && /\.(jpg|jpeg|png|webp|gif)(\?|$)/i.test(post.media_url) ? post.media_url : previewUrl];
          if (queryPerm('network') === 'granted') {
            try {
              await RV.ui.viewMedia({
                items: viewerUrls.map((u, i) => ({
                  src: u,
                  type: 'image',
                  title: viewerUrls.length > 1 ? `${i + 1}/${viewerUrls.length} · ${post.title}` : post.title,
                })),
                index: 0,
              });
              return;
            } catch {}
          }
          RV.device.openUrl(post.permalink).catch(() => {});
        });

        card.appendChild(mediaWrap);
      }

      // Footer actions
      const foot = makeEl('div', 'rv-post-foot');
      const stats = makeEl('div', 'rv-post-stats rv-num');
      const upWrap = makeEl('span', 'rv-post-stat');
      upWrap.appendChild(makeSvg(['m12 5 6 7H6z'], '0 0 24 24', 'currentColor'));
      upWrap.appendChild(document.createTextNode(formatCount(post.score)));
      stats.appendChild(upWrap);

      const cmWrap = makeEl('span', 'rv-post-stat');
      cmWrap.appendChild(makeSvg(['M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z'], '0 0 24 24', 'none', '1.9'));
      cmWrap.appendChild(document.createTextNode(formatCount(post.num_comments)));
      stats.appendChild(cmWrap);
      foot.appendChild(stats);

      const btns = makeEl('div', 'rv-post-actions');
      if (post.has_media) {
        const saveBtn = makeEl('button', 'rv-btn rv-btn-primary rv-btn-sm', 'Save');
        saveBtn.type = 'button';
        saveBtn.addEventListener('click', () => {
          RV.device.haptic('light');
          saveSinglePost?.(post.permalink);
        });
        btns.appendChild(saveBtn);
      }
      const openBtn = makeEl('button', 'rv-btn rv-btn-tonal rv-btn-sm', 'Open');
      openBtn.type = 'button';
      openBtn.addEventListener('click', () => {
        RV.device.openUrl(post.permalink).catch((e) => RV.ui.toast(e.message || 'Could not open link'));
      });
      btns.appendChild(openBtn);

      const copyBtn = makeEl('button', 'rv-btn rv-btn-text rv-btn-sm', 'Copy');
      copyBtn.type = 'button';
      copyBtn.addEventListener('click', async () => {
        await RV.device.copy(post.permalink);
        RV.ui.toast('Post link copied');
      });
      btns.appendChild(copyBtn);

      foot.appendChild(btns);
      card.appendChild(foot);
      feed.appendChild(card);
    }

    moreWrap.hidden = !bState.after || bState.posts.length === 0;
    $('btn-posts-more').disabled = bState.loading;
    $('btn-posts-more').textContent = bState.loading ? 'Loading...' : 'Load more posts';
  }

  async function loadPosts({ append = false } = {}) {
    const isSearch = bState.mode === 'search';
    const raw = ($('posts-input').value || '').trim();
    const targetUrl = append ? bState.activeQuery : (isSearch ? raw : normalizeTarget(raw));
    if (!targetUrl) {
      RV.ui.toast(isSearch ? 'Enter an NSFW keyword' : (bState.mode === 'subreddit' ? 'Enter a community name' : 'Enter a username'));
      $('posts-input').focus();
      return;
    }
    if (queryPerm('mcp:terminal_mcp') !== 'granted') {
      const res = await RV.permissions.request('mcp:terminal_mcp').catch(() => 'denied');
      if (res !== 'granted') {
        RV.ui.toast('Allow terminal permission first');
        return;
      }
    }

    bState.loading = true;
    $('btn-posts-load').disabled = true;
    $('btn-posts-load').textContent = '...';
    $('posts-error').hidden = true;
    if (!append) {
      bState.posts = [];
      bState.after = '';
      if (isSearch) {
        bState.communities = [];
        bState.suggestedTags = [];
      }
      bState.activeQuery = targetUrl;
      bState.revealedIds.clear();
      $('posts-summary').hidden = true;
      $('posts-loading').hidden = false;
      renderCommunityChips();
      renderFeed();
    } else {
      $('btn-posts-more').disabled = true;
      $('btn-posts-more').textContent = 'Loading...';
    }

    try {
      let args;
      if (isSearch) {
        const mediaArg = bState.filter === 'video' ? 'video' : (bState.filter === 'image' ? 'photo' : 'all');
        args = [
          'search-nsfw',
          '--query', targetUrl,
          '--media', mediaArg,
          '--sort', bState.searchSort,
          '--page', append && bState.after ? String(bState.after) : '1',
          '--limit', '24',
        ];
      } else {
        args = [
          'browse',
          '--url', targetUrl,
          '--limit', '25',
          '--sort', bState.sort,
          '--time-range', bState.timeRange,
        ];
        if (!bState.includeNsfw) args.push('--no-nsfw');
        if (append && bState.after) args.push('--after', bState.after);
      }

      const res = await callEngine(args, { timeoutMs: 60000 });
      if (!res.ok) {
        $('posts-error').hidden = false;
        $('posts-error-text').textContent = res.error || 'Could not load results.';
        $('btn-posts-error-settings').hidden = res.error_code !== 'AUTH_REQUIRED';
        return;
      }

      const incoming = Array.isArray(res.posts) ? res.posts : [];
      if (append) {
        const seen = new Set(bState.posts.map((p) => p.id));
        for (const p of incoming) {
          if (!seen.has(p.id)) {
            seen.add(p.id);
            bState.posts.push(p);
          }
        }
      } else {
        bState.posts = incoming;
        if (isSearch) {
          bState.communities = Array.isArray(res.communities) ? res.communities : [];
          bState.suggestedTags = Array.isArray(res.suggested_tags) ? res.suggested_tags : [];
          renderCommunityChips();
        }
      }
      bState.after = res.after || '';
      renderFeed();
    } catch (e) {
      $('posts-error').hidden = false;
      $('posts-error-text').textContent = e.message || 'Failed to load results.';
      $('btn-posts-error-settings').hidden = true;
    } finally {
      bState.loading = false;
      $('btn-posts-load').disabled = false;
      $('btn-posts-load').textContent = bState.mode === 'search' ? 'Search' : 'Load';
      $('posts-loading').hidden = true;
      renderFeed();
    }
  }

  function bindEvents() {
    document.querySelectorAll('[data-posts-mode]').forEach((btn) => {
      btn.addEventListener('click', () => {
        setMode(btn.dataset.postsMode);
        RV.device.haptic('light');
      });
    });

    $('btn-posts-load').addEventListener('click', () => loadPosts({ append: false }));
    $('posts-input').addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        loadPosts({ append: false });
      }
    });

    $('btn-posts-more').addEventListener('click', () => loadPosts({ append: true }));

    document.querySelectorAll('[data-posts-filter]').forEach((chip) => {
      chip.addEventListener('click', () => {
        document.querySelectorAll('[data-posts-filter]').forEach((c) => c.classList.remove('is-selected'));
        chip.classList.add('is-selected');
        bState.filter = chip.dataset.postsFilter;
        if (bState.mode === 'search' && bState.activeQuery && (bState.filter === 'video' || bState.filter === 'image' || bState.filter === 'all')) {
          loadPosts({ append: false });
          return;
        }
        renderFeed();
      });
    });

    $('posts-sort').addEventListener('change', (e) => {
      const val = e.target.value;
      if (bState.mode === 'search') {
        bState.searchSort = val;
      } else if (val === 'default') {
        bState.sort = 'default';
        bState.timeRange = 'all';
      } else {
        bState.sort = 'top';
        bState.timeRange = val.replace('top_', '');
      }
      if (bState.activeQuery) loadPosts({ append: false });
    });

    $('posts-nsfw').addEventListener('change', (e) => {
      bState.includeNsfw = e.target.checked;
      if (bState.activeQuery) loadPosts({ append: false });
    });

    $('posts-blur').addEventListener('change', (e) => {
      bState.blurNsfw = e.target.checked;
      renderFeed();
    });

    $('btn-posts-allow-net').addEventListener('click', async () => {
      await RV.permissions.request('network').catch(() => 'denied');
      syncNetBanner();
      if (bState.posts.length) renderFeed();
    });

    $('btn-posts-error-settings').addEventListener('click', () => switchTab('settings'));

    $('btn-posts-select')?.addEventListener('click', () => setPostsSelectMode(!bState.selectMode));
    $('btn-posts-bulk-cancel')?.addEventListener('click', () => setPostsSelectMode(false));
    $('btn-posts-bulk-all')?.addEventListener('click', () => {
      const mediaVisible = bState.posts.filter(matchesFilter).filter((p) => p.has_media);
      const allPicked = mediaVisible.length > 0 && mediaVisible.every((p) => bState.selectedUrls.has(p.permalink));
      if (allPicked) mediaVisible.forEach((p) => bState.selectedUrls.delete(p.permalink));
      else mediaVisible.forEach((p) => bState.selectedUrls.add(p.permalink));
      updatePostsBulkUI(true);
      renderFeed();
    });
    $('btn-posts-bulk-plus10')?.addEventListener('click', () => {
      const mediaVisible = bState.posts.filter(matchesFilter).filter((p) => p.has_media);
      let added = 0;
      for (const p of mediaVisible) {
        if (!bState.selectedUrls.has(p.permalink)) {
          bState.selectedUrls.add(p.permalink);
          added += 1;
          if (added >= 10) break;
        }
      }
      updatePostsBulkUI(true);
      renderFeed();
      RV.ui.toast(added > 0 ? `Added ${added} more (${bState.selectedUrls.size} total)` : 'All visible media selected');
    });
    $('btn-posts-bulk-save')?.addEventListener('click', () => {
      const urls = Array.from(bState.selectedUrls);
      if (!urls.length) {
        RV.ui.toast('Select at least one media post');
        return;
      }
      setPostsSelectMode(false);
      saveSinglePost?.(urls.join('\n'));
    });
  }

  bindEvents();

  return {
    openTarget(raw, mode = 'user') {
      setMode(mode);
      $('posts-input').value = String(raw || '').trim();
      bState.autoLoadedOnce = true;
      setPostsSelectMode(false);
      switchTab('posts');
      loadPosts({ append: false });
    },
    onTabOpen() {
      syncNetBanner();
      setMode(bState.mode);
      renderQuickFavorites();
      updatePostsBulkUI(true);
      renderFeed();
    },
    syncBulkBar(isPostsActive) {
      updatePostsBulkUI(isPostsActive);
    },
    isSelecting() {
      return bState.selectMode;
    },
    exitSelect() {
      setPostsSelectMode(false);
    },
    onPermissionChange() {
      syncNetBanner();
    },
  };
}
