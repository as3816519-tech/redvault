# RedVault (`com.antigem.redditvault`)

**RedVault v2.2.0** is an AntiGem Mini App for browsing Reddit user/community feeds, downloading videos (including `over_18` posts via your own session cookies or OAuth), GIFs, and images, editing safe copies in a local `ffmpeg` Media Studio, and cross-posting or scheduling across platforms.

## Features

- **Grab:** User, Community (`r/`), and Batch modes; NSFW (`over_18`) support via user-supplied Reddit cookies or OAuth; static images toggle; quality selector (`Best` / `1080p` / `720p` / `480p`); `Latest` / `Top` (`day`–`all`); smart filters (min upvotes, date range, include/exclude keywords); Favorites watchlist + `Check all new`; `Retry failed`; Termux command copy; Android Share Intent support.
- **Posts:** Live paginated Reddit browser for users and communities with inline previews, gallery viewer, `Include 18+` and `Blur 18+` toggles, type filters, single-post save, and long-press multi-select batch download.
- **Vault & Media Studio:** `.nomedia` Gallery hide/show toggle, search & sort, SHA-256 duplicate finder, CSV export, `POSTED` badges, multi-select (`All`, `+10`, `Studio`, `Schedule`, `Delete`), and non-destructive `ffmpeg` copies (`Strip EXIF`, `Watermark @handle`, `SFW blur teaser`, `GIF → MP4`, `Cover JPG`).
- **Publish & Scheduler:**
  - **API platforms:** Telegram Bot API (spoiler blur + auto-retry), Bluesky ATProto (adult self-labels + link/tag facets), Mastodon (instance SSRF-guarded, free open API), Discord Webhook (official host guard), Facebook Page (SFW), Instagram Business (SFW, public `https://` URL), Reddit OAuth, and X / Twitter (requires X API credits; currently uses v1.1 media upload endpoint).
  - **Copy-ready packs:** RedGIFs, OnlyFans, Fansly, FetLife, LoyalFans, Clips4Sale, IWantClips, and ManyVids.
  - **Scheduler:** Single and bulk spaced queues (`publish_queue.json`), live character counters, 4 offline caption tones, detailed failure reasons, and copyable Termux `queue-run-due` loop command.

## Requirements

- AntiGem Mini App runtime (with `terminal_mcp` & storage permissions for `/sdcard/Download/RedditVideos`)
- Termux / Linux environment with:
  - `python3` (stdlib only — no extra pip packages beyond `yt-dlp`)
  - `yt-dlp` (`pip3 install yt-dlp`)
  - `ffmpeg`

## Project Layout

```text
manifest.json   # AntiGem Mini App manifest (v2.2.0)
index.html      # 5-tab UI (Grab, Posts, Vault, Publish, Settings)
style.css       # Material 3 theming via AntiGem --ag-* tokens
app.js          # Core state, terminal_mcp file-IPC bridge, Grab & Vault UI
browse.js       # Paginated Reddit Posts browser & multi-select
publish.js      # Cross-poster, caption generator, & scheduler queue UI
engine.py       # Reddit/RedGIFs/Imgur/Streamable scanner, downloader & browse API
publisher.py    # Multi-platform publisher & queue runner (stdlib only)
studio.py       # Non-destructive ffmpeg Media Studio & vault tools
icon.png        # 512x512 app icon
```

## Privacy & Security

- Credentials and session cookies are stored **locally** outside the repo and outside `Downloads` (`~/.config/reddit-vault/`, `0600` permissions).
- Never commit `cookies.txt`, `oauth.json`, `publishers.json`, or downloaded media.
- Only download or publish content that you own or have explicit rights and consent to use, and follow each platform's terms of service and age/moderation policies.

## Installation (AntiGem DEV App)

Place this folder at `~/mini-apps/reddit-vault/`, ensure scripts are executable (`chmod +x engine.py publisher.py studio.py`), install `yt-dlp`, then open **RedVault** from AntiGem's Mini Apps drawer.
