# RedVault

**RedVault v2.4.0** is a standalone Android app for NSFW keyword search (18+ photos, GIFs & videos), browsing Reddit user and community feeds, downloading media via your own session cookies or OAuth, editing non-destructive copies in a local `ffmpeg` Media Studio, and cross-posting or scheduling across platforms.

## Download APK

Grab the latest `arm64-v8a` APK from [GitHub Releases](https://github.com/as3816519-tech/redvault/releases).

- Embedded Python, `yt-dlp`, and `ffmpeg` (`youtubedl-android:0.18.1`) built right into the app.
- Background `WorkManager` scheduler (`queue-run-due` every 15 minutes when online).
- Bespoke Obsidian Darkroom UI with dark/light system theme sync and adaptive Android launcher icon.
- On first launch on Android 11+, grant **All files access** so RedVault can read/write `/sdcard/Download/RedditVideos`.

## Features

- **Grab:** User, Community (`r/`), and Batch modes; NSFW (`over_18`) support via user-supplied Reddit cookies or OAuth; smart 403 access reason detection (`private` / `banned` / `quarantined`); 1-tap `Try r/<name>` suggestion; static images toggle; quality selector (`Best` / `1080p` / `720p` / `480p`); `Latest` / `Top` (`day`–`all`); smart filters; Favorites watchlist + `Check all new`; `Retry failed`; Android Share Intent support.
- **Posts:** Live paginated Reddit browser with inline previews, gallery swipe viewer, `Include 18+` and `Blur 18+` toggles, type filters, single-post save, and long-press multi-select batch download.
- **Vault & Media Studio:** `.nomedia` Gallery hide/show toggle, search & sort, SHA-256 duplicate finder, CSV export, `POSTED` badges, multi-select (`All`, `+10`, `Studio`, `Schedule`, `Delete`), and non-destructive `ffmpeg` copies (`Strip EXIF`, `Watermark @handle`, `SFW blur teaser`, `GIF → MP4`, `Cover JPG`).
- **Publish & Scheduler:**
  - **API platforms:** Telegram Bot API (spoiler blur, auto-retry, HTML-safe truncation & plain-text fallback), Bluesky ATProto (adult self-labels + UTF-8 link/tag facets), Mastodon (instance SSRF-guarded), Discord Webhook (official host guard), Facebook Page (SFW), Instagram Business (SFW, public `https://` URL), Reddit OAuth, and X / Twitter (requires X API credits; currently uses v1.1 media upload endpoint).
  - **Copy-ready packs:** RedGIFs, OnlyFans, Fansly, FetLife, LoyalFans, Clips4Sale, IWantClips, and ManyVids.
  - **Scheduler:** Single and bulk spaced queues (`publish_queue.json`), live character counters, 4 offline caption tones, and full error readouts.

## Project Layout

```text
android/        # Standalone Android APK project (Kotlin + WebView + WorkManager + youtubedl-android)
.github/        # GitHub Actions workflow to build and publish the APK release
index.html      # 5-tab UI (Grab, Posts, Vault, Publish, Settings)
theme.css       # Obsidian Darkroom design tokens (dark & light mode)
style.css       # Component layout, motion, and responsive contact-sheet grids
app.js          # Core state, native bridge client, Grab & Vault UI
browse.js       # Paginated Reddit Posts browser & multi-select
publish.js      # Cross-poster, caption generator, & scheduler queue UI
engine.py       # Reddit/RedGIFs/Imgur/Streamable scanner, downloader & browse API
publisher.py    # Multi-platform publisher & queue runner (stdlib only)
studio.py       # Non-destructive ffmpeg Media Studio & vault tools
icon.png        # 512x512 app icon
```

## Privacy & Security

- Credentials and session cookies are stored **locally** in app-private storage (`~/.config/reddit-vault/`, `0600` permissions), outside `Downloads` and outside git.
- Never commit `cookies.txt`, `oauth.json`, `publishers.json`, or downloaded media.
- Only download or publish content that you own or have explicit rights and consent to use, and follow each platform's terms of service and age/moderation policies.
