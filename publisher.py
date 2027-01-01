#!/usr/bin/env python3
"""
RedVault multi-platform publisher & scheduler (stdlib Python only).
Supports:
  - Telegram Channel (Bot API: sendPhoto / sendAnimation / sendVideo)
  - Bluesky (AT Protocol App Password + adult self-labels)
  - Reddit (Official OAuth API: title + NSFW/over_18 + optional flair)
  - X / Twitter (OAuth 1.0a HMAC-SHA1: v1.1 media upload + v2 tweet + sensitive flag)
  - Manual Copy-Pack templates for RedGIFs, OnlyFans, Fansly

Never converts media (keeps original file as requested).
All credentials are stored privately in ~/.config/reddit-vault/publishers.json (0600).
"""

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import random
import re
import secrets
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

VERSION = "2.4.0"
DEFAULT_OUT_ROOT = "/sdcard/Download/RedditVideos"
CONFIG_DIR = os.path.expanduser("~/.config/reddit-vault")
PUBLISHERS_FILE = os.path.join(CONFIG_DIR, "publishers.json")
STATE_DIRNAME = ".vault-state"
QUEUE_FILENAME = "publish_queue.json"
POSTED_LOG_FILENAME = "posted_log.json"
DEFAULT_UA = "android:com.redvault.app:v2.4.0 (by /u/redvault_local)"

VIDEO_EXTS = (".mp4", ".m4v", ".webm", ".mov", ".mkv")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def ensure_dir(path, mode=None):
    os.makedirs(path, exist_ok=True)
    if mode is not None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    return path


def atomic_write_text(path, text, mode=None):
    ensure_dir(os.path.dirname(path))
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if mode is not None:
            try:
                os.chmod(tmp_path, mode)
            except OSError:
                pass
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def atomic_write_json(path, obj, mode=None):
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False), mode=mode)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def queue_path(out_root=DEFAULT_OUT_ROOT):
    return os.path.join(ensure_dir(os.path.join(out_root, STATE_DIRNAME)), QUEUE_FILENAME)


def posted_log_path(out_root=DEFAULT_OUT_ROOT):
    return os.path.join(ensure_dir(os.path.join(out_root, STATE_DIRNAME)), POSTED_LOG_FILENAME)


def record_posted(out_root, media_path, results):
    ok_plats = [p for p, r in (results or {}).items() if isinstance(r, dict) and r.get("ok")]
    if not media_path or not ok_plats:
        return
    lp = posted_log_path(out_root)
    data = read_json(lp, {})
    if not isinstance(data, dict):
        data = {}
    key = os.path.abspath(media_path)
    existing = set(data.get(key) or [])
    existing.update(ok_plats)
    data[key] = sorted(existing)
    atomic_write_json(lp, data)


def load_config():
    return read_json(PUBLISHERS_FILE, {}) or {}


def save_config(cfg):
    ensure_dir(CONFIG_DIR, 0o700)
    atomic_write_json(PUBLISHERS_FILE, cfg, mode=0o600)


def masked_status(cfg=None):
    c = cfg if cfg is not None else load_config()
    tg = c.get("telegram") or {}
    bs = c.get("bluesky") or {}
    ms = c.get("mastodon") or {}
    dc = c.get("discord") or {}
    fb = c.get("facebook") or {}
    ig = c.get("instagram") or {}
    rd = c.get("reddit") or {}
    tw = c.get("x") or {}
    df = c.get("defaults") or {}
    return {
        "telegram": {
            "configured": bool(tg.get("bot_token") and tg.get("chat_id")),
            "chat_id": tg.get("chat_id", ""),
        },
        "bluesky": {
            "configured": bool(bs.get("handle") and bs.get("app_password")),
            "handle": bs.get("handle", ""),
            "label": bs.get("label", "porn"),
        },
        "mastodon": {
            "configured": bool(ms.get("instance") and ms.get("access_token")),
            "instance": ms.get("instance", ""),
            "visibility": ms.get("visibility", "public"),
        },
        "discord": {
            "configured": bool(dc.get("webhook_url")),
            "channel_hint": dc.get("channel_hint", ""),
        },
        "facebook": {
            "configured": bool(fb.get("page_id") and fb.get("page_token")),
            "page_id": fb.get("page_id", ""),
        },
        "instagram": {
            "configured": bool(ig.get("ig_user_id") and ig.get("access_token")),
            "ig_user_id": ig.get("ig_user_id", ""),
        },
        "reddit": {
            "configured": bool(
                rd.get("client_id")
                and rd.get("client_secret")
                and rd.get("username")
                and rd.get("password")
            ),
            "username": rd.get("username", ""),
            "default_subreddit": rd.get("default_subreddit", ""),
        },
        "x": {
            "configured": bool(
                tw.get("api_key")
                and tw.get("api_secret")
                and tw.get("access_token")
                and tw.get("access_secret")
            ),
            "handle": tw.get("handle", ""),
        },
        "defaults": {
            "cta_link": df.get("cta_link", ""),
            "hashtags": df.get("hashtags", ""),
            "creator_name": df.get("creator_name", ""),
        },
    }


def _http_json(url, method="GET", headers=None, data=None, timeout=30):
    hdrs = {"User-Agent": DEFAULT_UA, "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(raw), raw
            except Exception:
                return resp.status, None, raw
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        try:
            return e.code, json.loads(raw), raw
        except Exception:
            return e.code, None, raw
    except Exception as e:
        return 0, None, str(e)


def _encode_multipart(fields, files):
    """Build multipart/form-data body. fields: list[(k,v)], files: list[(field, filename, mime, bytes)]."""
    boundary = "----RedVault" + secrets.token_hex(12)
    chunks = []
    for k, v in fields:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(v).encode("utf-8") + b"\r\n")
    for field, filename, mime, blob in files:
        safe_name = os.path.basename(filename).replace('"', "_")
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field}"; filename="{safe_name}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {mime}\r\n\r\n".encode("utf-8"))
        chunks.append(blob + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _detect_media_info(file_path):
    if not file_path or not os.path.isfile(file_path):
        return None
    ext = os.path.splitext(file_path)[1].lower()
    mime = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
    if ext == ".gif":
        kind = "gif"
        mime = "image/gif"
    elif ext in VIDEO_EXTS:
        kind = "video"
        if mime == "application/octet-stream":
            mime = "video/mp4"
    elif ext in IMAGE_EXTS:
        kind = "image"
    else:
        kind = "document"
    return {
        "path": file_path,
        "name": os.path.basename(file_path),
        "ext": ext,
        "mime": mime,
        "kind": kind,
        "size": os.path.getsize(file_path),
    }


def _trim_words(text, max_len):
    t = re.sub(r"\s+", " ", (text or "").strip())
    if len(t) <= max_len:
        return t
    cut = t[: max(0, max_len - 1)].rsplit(" ", 1)[0]
    if len(cut) < max_len // 2:
        cut = t[: max(0, max_len - 1)]
    return cut.rstrip(" ,.;:-") + "…"


def _parse_tags(raw_tags):
    tags = []
    for tok in re.split(r"[\s,]+", str(raw_tags or "")):
        t = tok.strip().lstrip("#")
        t = re.sub(r"[^A-Za-z0-9_]", "", t)
        if t and t.lower() not in {x.lower() for x in tags}:
            tags.append(t)
    return tags


def generate_platform_captions(idea, tone="flirty", nsfw=True, cta_link="", raw_tags="", creator_name="", media_kind="image", variant_idx=0):
    base = re.sub(r"\s+", " ", (idea or "").strip())
    if not base:
        base = "New drop just went live" if media_kind != "video" else "Just posted a new clip"
    tags = _parse_tags(raw_tags)
    if not tags:
        tags = ["NSFW", "newpost", "exclusive"] if nsfw else ["newpost", "update"]
    hash_line_3 = " ".join(f"#{t}" for t in tags[:3])
    hash_line_2 = " ".join(f"#{t}" for t in tags[:2])
    rg_tags = ", ".join(t.lower() for t in tags[:6])
    link = (cta_link or "").strip()

    tone_key = (tone or "flirty").lower()
    if tone_key == "teaser":
        rd_hooks = [f"{base} — wait till you see the rest", f"Thought I'd share a quick peek: {base}", f"{base} (full set on my page)"]
        x_hooks = [f"Quick teaser: {base}", f"Little preview before the full drop — {base}", f"Couldn't keep this one to myself. {base}"]
        bs_hooks = [f"Sharing a peek today: {base}", f"Fresh drop — {base}"]
        tg_lead = f"Preview drop"
        of_lead = f"You already saw the tease… here's the full moment: {base}"
    elif tone_key == "direct":
        rd_hooks = [f"{base}", f"New post: {base}"]
        x_hooks = [f"{base}", f"New upload: {base}"]
        bs_hooks = [f"{base}", f"New post: {base}"]
        tg_lead = f"New upload"
        of_lead = f"Live now: {base}"
    elif tone_key == "minimal":
        rd_hooks = [base]
        x_hooks = [base]
        bs_hooks = [base]
        tg_lead = base
        of_lead = base
    else:  # flirty default
        rd_hooks = [f"{base} — be honest, would you keep scrolling?", f"{base}. Rate the vibe 1–10?", f"Just for you today: {base}"]
        x_hooks = [f"{base} — worth the wait?", f"Mood right now: {base}", f"Caught this moment for you: {base}"]
        bs_hooks = [f"Hope this makes your day better — {base}", f"Fresh one for the feed: {base}"]
        tg_lead = f"Fresh for the channel"
        of_lead = f"Just unlocked for my favorites: {base}"

    # Deterministic varied pick based on idea text & batch variant index
    seed = int(hashlib.sha256(f"{base}|{tone_key}|{variant_idx}".encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed)

    # Reddit: NO hashtags (Reddit dislikes hashtags), crisp title <= 300
    reddit_title = _trim_words(rng.choice(rd_hooks), 280)

    # X / Twitter: punchy <= 275 chars + optional link + up to 3 hashtags
    x_body = rng.choice(x_hooks)
    x_tail = " ".join(p for p in [hash_line_3, link] if p)
    x_max_body = max(60, 275 - (len(x_tail) + 2 if x_tail else 0))
    x_text = f"{_trim_words(x_body, x_max_body)}\n\n{x_tail}".strip() if x_tail else _trim_words(x_body, 275)

    # Bluesky: conversational <= 295 chars + subtle 18+ label note + up to 2 tags
    bs_body = rng.choice(bs_hooks)
    bs_extra = " · ".join(p for p in ["18+" if nsfw else "", link] if p)
    bs_tail = " ".join(p for p in [bs_extra, hash_line_2] if p)
    bs_max = max(60, 295 - (len(bs_tail) + 2 if bs_tail else 0))
    bs_text = f"{_trim_words(bs_body, bs_max)}\n\n{bs_tail}".strip() if bs_tail else _trim_words(bs_body, 295)

    # Telegram: HTML formatted caption <= 1000 chars
    tg_title = f"<b>{_escape_html(tg_lead)}</b>" if tone_key != "minimal" else f"<b>{_escape_html(base)}</b>"
    tg_lines = [tg_title]
    if tone_key != "minimal":
        tg_lines.append(_escape_html(base))
    if creator_name:
        tg_lines.append(f"By {_escape_html(creator_name)}")
    if link:
        tg_lines.append(f'<a href="{_escape_html(link)}">More here</a>')
    if hash_line_3:
        tg_lines.append(hash_line_3)
    tg_text = "\n".join(tg_lines)[:990]

    # RedGIFs: short clean searchable title + comma tags
    rg_title = _trim_words(base, 80)

    # OnlyFans / Fansly: subscriber-focused copy
    fan_tail = f"\n\n{link}" if link else "\n\nDM me what you want to see next."
    onlyfans_text = (of_lead + fan_tail)[:950]
    fansly_text = f"{base}\nFull gallery & unblurred clips waiting for you here.{(' ' + link) if link else ''}"[:950]

    # Instagram & Facebook SFW teasers: strip explicit tags, clean bio/page CTA
    sfw_blocked = {"nsfw", "porn", "xxx", "nude", "nudity", "explicit", "18plus", "adult", "gonewild", "sex", "sexual", "fetish", "bbwnsfw"}
    ig_tags = [t for t in tags if t.lower() not in sfw_blocked]
    ig_hash = " ".join(f"#{t}" for t in (ig_tags or ["newpost", "ootd", "mood"])[:4])
    ig_hook = base if tone_key == "minimal" else f"{base}\n\nMore updates linked in bio."
    instagram_text = f"{ig_hook}\n\n{ig_hash}"[:2100]
    fb_hook = base if tone_key == "minimal" else f"{base}\n\nCheck the pinned link for more updates."
    facebook_text = f"{fb_hook}\n\n{' '.join(f'#{t}' for t in (ig_tags or ['newpost', 'style'])[:3])}"[:2000]

    # Discord 18+ community server webhook
    dc_lines = [f"**{base}**" if tone_key != "minimal" else base]
    if link:
        dc_lines.append(link)
    if hash_line_3:
        dc_lines.append(hash_line_3)
    discord_text = "\n".join(dc_lines)[:1900]

    # Mastodon: <= 485 chars (500 platform limit; spoiler_text applied when NSFW)
    ms_tail = " ".join(p for p in [hash_line_3, link] if p)
    ms_max = max(80, 485 - (len(ms_tail) + 2 if ms_tail else 0))
    ms_text = f"{_trim_words(bs_body, ms_max)}\n\n{ms_tail}".strip() if ms_tail else _trim_words(bs_body, 485)

    # FetLife / LoyalFans / Clips4Sale / IWantClips / ManyVids
    fetlife_text = (f"{base}\n\nThoughts? Drop a comment below." + (f"\n{link}" if link else ""))[:1500]
    loyalfans_text = (f"{of_lead}\n\n{link if link else 'Message me for customs & full sets.'}")[:950]
    c4s_keywords = ", ".join(t.lower() for t in (tags[:8] if tags else ["bbw", "mistress", "femdom", "new"]))
    clips4sale_text = f"{_trim_words(base, 80)}\nKeywords: {c4s_keywords}"
    iwc_keywords = ", ".join(t.lower() for t in (tags[:8] if tags else ["femdom", "worship", "bbw", "custom"]))
    iwantclips_text = f"{_trim_words(base, 80)}\nTags: {iwc_keywords}\n{link if link else 'DM for customs & exclusive sets.'}"
    mv_tags = " ".join(f"#{t}" for t in (tags[:5] if tags else ["ManyVids", "newclip", "exclusive"]))
    manyvids_text = f"{of_lead}\n\n{mv_tags}" + (f"\n{link}" if link else "")

    return {
        "reddit_title": reddit_title,
        "x_text": x_text,
        "bluesky_text": bs_text,
        "mastodon_text": ms_text,
        "telegram_caption": tg_text,
        "discord_text": discord_text,
        "redgifs_title": rg_title,
        "redgifs_tags": rg_tags,
        "onlyfans_caption": onlyfans_text,
        "fansly_caption": fansly_text,
        "instagram_caption": instagram_text,
        "facebook_caption": facebook_text,
        "fetlife_caption": fetlife_text,
        "loyalfans_caption": loyalfans_text,
        "clips4sale_caption": clips4sale_text,
        "iwantclips_caption": iwantclips_text[:950],
        "manyvids_caption": manyvids_text[:950],
    }


def _escape_html(s):
    return (
        str(s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ---------------- Platform 1: Telegram Bot API ----------------

def _normalize_tg_chat_id(chat_id):
    cid = str(chat_id or "").strip()
    if not cid:
        return ""
    if cid.startswith("@") or re.fullmatch(r"-?\d+", cid):
        return cid
    return "@" + cid


def test_telegram(cfg):
    tg = cfg.get("telegram") or {}
    token = (tg.get("bot_token") or "").strip()
    chat_id = _normalize_tg_chat_id(tg.get("chat_id"))
    if not token or not chat_id:
        return {"ok": False, "error": "Telegram bot token and chat ID are required."}
    st, data, raw = _http_json(f"https://api.telegram.org/bot{token}/getMe")
    if st != 200 or not (data or {}).get("ok"):
        desc = (data or {}).get("description") or raw[:180]
        return {"ok": False, "http_status": st, "error": f"Telegram getMe failed: {desc}"}
    bot_user = data["result"].get("username", "bot")
    st2, d2, raw2 = _http_json(
        f"https://api.telegram.org/bot{token}/getChat?chat_id={urllib.parse.quote(chat_id)}"
    )
    if st2 != 200 or not (d2 or {}).get("ok"):
        desc2 = (d2 or {}).get("description") or raw2[:180]
        return {"ok": False, "http_status": st2, "error": f"Bot @{bot_user} ok, but chat_id check failed: {desc2}"}
    title = d2["result"].get("title") or d2["result"].get("username") or chat_id
    return {"ok": True, "message": f"Connected: @{bot_user} → {title}"}


def _safe_html_slice(text, limit=1020):
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    last_lt = cut.rfind("<")
    last_gt = cut.rfind(">")
    if last_lt > last_gt:
        cut = cut[:last_lt]
    last_amp = cut.rfind("&")
    last_semi = cut.rfind(";")
    if last_amp > last_semi and len(cut) - last_amp <= 10:
        cut = cut[:last_amp]
    closers = ""
    for tag in ("a", "code", "i", "b"):
        opens = len(re.findall(rf"<{tag}(?:\s|>)", cut, flags=re.I))
        closes = len(re.findall(rf"</{tag}\s*>", cut, flags=re.I))
        if opens > closes:
            closers += f"</{tag}>" * (opens - closes)
    if closers:
        room = max(0, limit - len(closers))
        if len(cut) > room:
            cut = cut[:room]
            lt, gt = cut.rfind("<"), cut.rfind(">")
            if lt > gt:
                cut = cut[:lt]
        cut += closers
    return cut[:limit]


def post_telegram(cfg, media, caption, spoiler=True):
    tg = cfg.get("telegram") or {}
    token = (tg.get("bot_token") or "").strip()
    chat_id = _normalize_tg_chat_id(tg.get("chat_id"))
    if not token or not chat_id:
        return {"ok": False, "error": "Telegram is not configured."}
    if media["size"] > 49 * 1024 * 1024:
        return {"ok": False, "error": f"File is {media['size']/1048576:.1f} MB (Telegram Bot API limit is ~50 MB)."}

    if media["kind"] == "video":
        endpoint, field = "sendVideo", "video"
    elif media["kind"] == "gif":
        endpoint, field = "sendAnimation", "animation"
    elif media["kind"] == "image":
        endpoint, field = "sendPhoto", "photo"
    else:
        endpoint, field = "sendDocument", "document"

    raw_caption = str(caption or "").strip()
    safe_caption = _safe_html_slice(raw_caption, 1020)
    use_html = bool(safe_caption)
    fields = [
        ("chat_id", chat_id),
        ("caption", safe_caption),
    ]
    if use_html:
        fields.append(("parse_mode", "HTML"))
    if spoiler and endpoint in ("sendPhoto", "sendVideo", "sendAnimation"):
        fields.append(("has_spoiler", "true"))

    blob = open(media["path"], "rb").read()
    body, ctype = _encode_multipart(fields, [(field, media["name"], media["mime"], blob)])
    st, data, raw = 0, None, ""
    for attempt in range(3):
        st, data, raw = _http_json(
            f"https://api.telegram.org/bot{token}/{endpoint}",
            method="POST",
            headers={"Content-Type": ctype},
            data=body,
            timeout=120,
        )
        if st != 0 or attempt == 2:
            break
        time.sleep(1.5 * (attempt + 1))
    if st == 400 and use_html and "parse entities" in ((data or {}).get("description") or raw).lower():
        plain = re.sub(r"</?(?:b|i|u|s|code|pre|a|tg-spoiler)(?:\s+[^>]*)?>", "", raw_caption, flags=re.I)[:1020]
        plain_fields = [(k, v) for k, v in fields if k not in ("caption", "parse_mode")]
        plain_fields.append(("caption", plain))
        body, ctype = _encode_multipart(plain_fields, [(field, media["name"], media["mime"], blob)])
        st, data, raw = _http_json(
            f"https://api.telegram.org/bot{token}/{endpoint}",
            method="POST",
            headers={"Content-Type": ctype},
            data=body,
            timeout=120,
        )
    if st != 200 or not (data or {}).get("ok"):
        desc = (data or {}).get("description") or raw[:200]
        return {"ok": False, "http_status": st, "error": desc}
    msg = data.get("result") or {}
    mid = msg.get("message_id")
    uname = (msg.get("chat") or {}).get("username")
    url = f"https://t.me/{uname}/{mid}" if uname and mid else ""
    return {"ok": True, "id": str(mid or ""), "url": url}


# ---------------- Platform 2: Bluesky AT Protocol ----------------

def _bsky_session(bs):
    handle = (bs.get("handle") or "").strip().lstrip("@").lower()
    pw = (bs.get("app_password") or "").strip()
    if not handle or not pw:
        return None, "Bluesky handle and App Password are required."
    payload = json.dumps({"identifier": handle, "password": pw}).encode("utf-8")
    st, data, raw = _http_json(
        "https://bsky.social/xrpc/com.atproto.server.createSession",
        method="POST",
        headers={"Content-Type": "application/json"},
        data=payload,
    )
    if st != 200 or not (data or {}).get("accessJwt"):
        err = (data or {}).get("message") or raw[:180]
        return None, f"Bluesky auth failed (HTTP {st}): {err}"
    return data, None


def test_bluesky(cfg):
    sess, err = _bsky_session(cfg.get("bluesky") or {})
    if err:
        return {"ok": False, "error": err}
    return {"ok": True, "message": f"Connected as @{sess.get('handle')}"}


def post_bluesky(cfg, media, text, nsfw=True):
    bs = cfg.get("bluesky") or {}
    sess, err = _bsky_session(bs)
    if err:
        return {"ok": False, "error": err}
    jwt = sess["accessJwt"]
    did = sess["did"]
    pds = "https://bsky.social"

    if media["kind"] in ("image", "gif"):
        if media["size"] > 1_000_000:
            return {
                "ok": False,
                "error": f"File is {media['size']/1048576:.1f} MB (Bluesky image/blob limit is ~1 MB per image without resizing).",
            }
    elif media["kind"] == "video":
        if media["size"] > 50_000_000:
            return {"ok": False, "error": f"Video is {media['size']/1048576:.1f} MB (over 50 MB Bluesky limit)."}

    blob_bytes = open(media["path"], "rb").read()
    st_up, d_up, raw_up = _http_json(
        f"{pds}/xrpc/com.atproto.repo.uploadBlob",
        method="POST",
        headers={"Authorization": f"Bearer {jwt}", "Content-Type": media["mime"]},
        data=blob_bytes,
        timeout=90,
    )
    if st_up != 200 or not (d_up or {}).get("blob"):
        msg = (d_up or {}).get("message") or raw_up[:200]
        return {"ok": False, "http_status": st_up, "error": f"Blob upload failed: {msg}"}

    blob_ref = d_up["blob"]
    if media["kind"] == "video":
        embed = {"$type": "app.bsky.embed.video", "video": blob_ref, "alt": _trim_words(text, 200)}
    else:
        embed = {
            "$type": "app.bsky.embed.images",
            "images": [{"alt": _trim_words(text, 200), "image": blob_ref}],
        }

    # Build hashtag & link facets cleanly (UTF-8 byte offsets)
    clean_text = _trim_words(text, 299)
    facets = []
    for m in re.finditer(r"https?://[^\s]+", clean_text):
        u = m.group(0).rstrip(".,);")
        b_start = len(clean_text[: m.start()].encode("utf-8"))
        b_end = len(clean_text[: m.start() + len(u)].encode("utf-8"))
        facets.append({
            "index": {"byteStart": b_start, "byteEnd": b_end},
            "features": [{"$type": "app.bsky.richtext.facet#link", "uri": u}],
        })
    for m in re.finditer(r"(?<!\w)#([A-Za-z0-9_]+)", clean_text):
        b_start = len(clean_text[: m.start()].encode("utf-8"))
        b_end = len(clean_text[: m.end()].encode("utf-8"))
        facets.append({
            "index": {"byteStart": b_start, "byteEnd": b_end},
            "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)}],
        })

    record = {
        "$type": "app.bsky.feed.post",
        "text": clean_text,
        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
        "embed": embed,
    }
    if facets:
        record["facets"] = facets
    if nsfw:
        label_val = (bs.get("label") or "porn").strip()
        if label_val not in ("porn", "sexual", "nudity"):
            label_val = "porn"
        record["labels"] = {
            "$type": "com.atproto.label.defs#selfLabels",
            "values": [{"val": label_val}],
        }

    payload = json.dumps({
        "repo": did,
        "collection": "app.bsky.feed.post",
        "record": record,
    }).encode("utf-8")
    st, data, raw = _http_json(
        f"{pds}/xrpc/com.atproto.repo.createRecord",
        method="POST",
        headers={"Authorization": f"Bearer {jwt}", "Content-Type": "application/json"},
        data=payload,
    )
    if st != 200 or not (data or {}).get("uri"):
        msg = (data or {}).get("message") or raw[:200]
        return {"ok": False, "http_status": st, "error": msg}
    rkey = data["uri"].rsplit("/", 1)[-1]
    return {"ok": True, "id": data["uri"], "url": f"https://bsky.app/profile/{sess.get('handle')}/post/{rkey}"}


# ---------------- Platform 3: Reddit Official OAuth API ----------------

def _reddit_user_token(rd):
    cid = (rd.get("client_id") or "").strip()
    csec = (rd.get("client_secret") or "").strip()
    user = (rd.get("username") or "").strip()
    pw = (rd.get("password") or "").strip()
    ua = (rd.get("user_agent") or DEFAULT_UA).strip() or DEFAULT_UA
    if not (cid and csec and user and pw):
        return None, ua, "Reddit OAuth requires Client ID, Secret, username, and password."
    basic = base64.b64encode(f"{cid}:{csec}".encode("utf-8")).decode("ascii")
    form = urllib.parse.urlencode({
        "grant_type": "password",
        "username": user,
        "password": pw,
    }).encode("utf-8")
    st, data, raw = _http_json(
        "https://www.reddit.com/api/v1/access_token",
        method="POST",
        headers={
            "Authorization": f"Basic {basic}",
            "User-Agent": ua,
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=form,
    )
    if st != 200 or not (data or {}).get("access_token"):
        err = (data or {}).get("error") or raw[:180]
        return None, ua, f"Reddit OAuth failed (HTTP {st}): {err}"
    return data["access_token"], ua, None


def test_reddit_publish(cfg):
    rd = cfg.get("reddit") or {}
    tok, ua, err = _reddit_user_token(rd)
    if err:
        return {"ok": False, "error": err}
    st, data, raw = _http_json(
        "https://oauth.reddit.com/api/v1/me",
        headers={"Authorization": f"Bearer {tok}", "User-Agent": ua},
    )
    if st != 200 or not (data or {}).get("name"):
        return {"ok": False, "http_status": st, "error": raw[:180]}
    return {"ok": True, "message": f"Connected as u/{data['name']} (OAuth write ready)"}


def post_reddit(cfg, media, title, subreddit, flair_id="", nsfw=True):
    rd = cfg.get("reddit") or {}
    tok, ua, err = _reddit_user_token(rd)
    if err:
        return {"ok": False, "error": err}
    sr = (subreddit or rd.get("default_subreddit") or "").strip().lstrip("r/").strip("/")
    if not sr:
        return {"ok": False, "error": "Enter target subreddit (or u_username for your profile)."}

    # Upload media via Reddit media lease API
    if media["kind"] not in ("image", "gif", "video"):
        return {"ok": False, "error": f"Unsupported Reddit media type: {media['ext']}"}

    lease_body = urllib.parse.urlencode({
        "filepath": media["name"],
        "mimetype": media["mime"],
    }).encode("utf-8")
    st_l, d_l, raw_l = _http_json(
        "https://oauth.reddit.com/api/media/asset.json",
        method="POST",
        headers={
            "Authorization": f"Bearer {tok}",
            "User-Agent": ua,
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=lease_body,
    )
    if st_l != 200 or not (d_l or {}).get("args"):
        return {"ok": False, "http_status": st_l, "error": f"Media lease failed: {raw_l[:180]}"}

    upload_action = d_l["args"]["action"]
    if upload_action.startswith("//"):
        upload_action = "https:" + upload_action
    fields = [(f["name"], f["value"]) for f in d_l["args"]["fields"]]
    blob = open(media["path"], "rb").read()
    body, ctype = _encode_multipart(fields, [("file", media["name"], media["mime"], blob)])
    st_s3, _, raw_s3 = _http_json(
        upload_action,
        method="POST",
        headers={"Content-Type": ctype, "User-Agent": ua},
        data=body,
        timeout=120,
    )
    if st_s3 not in (200, 201, 204):
        return {"ok": False, "http_status": st_s3, "error": f"Media upload failed: {raw_s3[:180]}"}

    asset_id = d_l.get("asset", {}).get("asset_id")
    m_loc = re.search(r"<Location>([^<]+)</Location>", raw_s3)
    media_url = urllib.parse.unquote(m_loc.group(1)) if m_loc else (
        f"https://reddit-uploaded-media.s3-accelerate.amazonaws.com/{asset_id}" if asset_id else ""
    )

    submit_data = {
        "api_type": "json",
        "sr": sr,
        "title": _trim_words(title, 300),
        "kind": "video" if media["kind"] == "video" else "image",
        "url": media_url,
        "nsfw": "true" if nsfw else "false",
        "resubmit": "true",
    }
    if flair_id:
        submit_data["flair_id"] = flair_id.strip()

    st_sub, d_sub, raw_sub = _http_json(
        "https://oauth.reddit.com/api/submit",
        method="POST",
        headers={
            "Authorization": f"Bearer {tok}",
            "User-Agent": ua,
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=urllib.parse.urlencode(submit_data).encode("utf-8"),
    )
    errs = (((d_sub or {}).get("json") or {}).get("errors") or [])
    if st_sub != 200 or errs:
        return {"ok": False, "http_status": st_sub, "error": str(errs or raw_sub[:200])}
    res_data = (((d_sub or {}).get("json") or {}).get("data") or {})
    return {"ok": True, "id": res_data.get("id", ""), "url": res_data.get("url", "")}


# ---------------- Platform 4: X / Twitter (OAuth 1.0a HMAC-SHA1) ----------------

def _pct(s):
    return urllib.parse.quote(str(s), safe="~-._")


def _oauth1_header(method, url, api_key, api_secret, access_token, access_secret, extra_params=None):
    parsed = urllib.parse.urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    oauth_params = {
        "oauth_consumer_key": api_key,
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_token": access_token,
        "oauth_version": "1.0",
    }
    all_params = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    if extra_params:
        all_params.update(extra_params)
    all_params.update(oauth_params)
    param_str = "&".join(f"{_pct(k)}={_pct(v)}" for k, v in sorted(all_params.items()))
    sig_base = "&".join([method.upper(), _pct(base_url), _pct(param_str)])
    signing_key = f"{_pct(api_secret)}&{_pct(access_secret)}"
    digest = hmac.new(signing_key.encode("utf-8"), sig_base.encode("utf-8"), hashlib.sha1).digest()
    oauth_params["oauth_signature"] = base64.b64encode(digest).decode("ascii")
    return "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth_params.items()))


def test_x(cfg):
    tw = cfg.get("x") or {}
    ak, asc = (tw.get("api_key") or "").strip(), (tw.get("api_secret") or "").strip()
    at, ats = (tw.get("access_token") or "").strip(), (tw.get("access_secret") or "").strip()
    if not (ak and asc and at and ats):
        return {"ok": False, "error": "X requires API Key, API Secret, Access Token, and Access Secret."}
    url = "https://api.x.com/2/users/me"
    hdr = _oauth1_header("GET", url, ak, asc, at, ats)
    st, data, raw = _http_json(url, headers={"Authorization": hdr})
    if st != 200 or not (data or {}).get("data"):
        return {"ok": False, "http_status": st, "error": (data or {}).get("detail") or raw[:180]}
    u = data["data"]
    return {"ok": True, "message": f"Connected as @{u.get('username')}"}


def post_x(cfg, media, text, nsfw=True):
    tw = cfg.get("x") or {}
    ak, asc = (tw.get("api_key") or "").strip(), (tw.get("api_secret") or "").strip()
    at, ats = (tw.get("access_token") or "").strip(), (tw.get("access_secret") or "").strip()
    if not (ak and asc and at and ats):
        return {"ok": False, "error": "X / Twitter is not configured."}
    if media["kind"] == "gif" and media["size"] > 15 * 1024 * 1024:
        return {"ok": False, "error": f"GIF is {media['size']/1048576:.1f} MB (X limit is 15 MB for GIFs)."}
    if media["kind"] == "image" and media["size"] > 5 * 1024 * 1024:
        return {"ok": False, "error": f"Image is {media['size']/1048576:.1f} MB (X limit is 5 MB)."}

    # Upload media via v1.1 chunked upload
    upload_url = "https://upload.twitter.com/1.1/media/upload.json"
    media_cat = "tweet_video" if media["kind"] == "video" else ("tweet_gif" if media["kind"] == "gif" else "tweet_image")

    init_params = {
        "command": "INIT",
        "total_bytes": str(media["size"]),
        "media_type": media["mime"],
        "media_category": media_cat,
    }
    st_i, d_i, raw_i = _http_json(
        upload_url,
        method="POST",
        headers={
            "Authorization": _oauth1_header("POST", upload_url, ak, asc, at, ats, extra_params=init_params),
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=urllib.parse.urlencode(init_params).encode("utf-8"),
    )
    if st_i not in (200, 202) or not (d_i or {}).get("media_id_string"):
        return {"ok": False, "http_status": st_i, "error": f"X INIT failed: {raw_i[:180]}"}
    media_id = d_i["media_id_string"]

    chunk_size = 4 * 1024 * 1024
    with open(media["path"], "rb") as f:
        seg = 0
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            body, ctype = _encode_multipart(
                [("command", "APPEND"), ("media_id", media_id), ("segment_index", str(seg))],
                [("media", media["name"], media["mime"], chunk)],
            )
            st_a, _, raw_a = _http_json(
                upload_url,
                method="POST",
                headers={
                    "Authorization": _oauth1_header("POST", upload_url, ak, asc, at, ats),
                    "Content-Type": ctype,
                },
                data=body,
                timeout=120,
            )
            if st_a not in (200, 204):
                return {"ok": False, "http_status": st_a, "error": f"X APPEND failed: {raw_a[:180]}"}
            seg += 1

    fin_params = {"command": "FINALIZE", "media_id": media_id}
    st_f, d_f, raw_f = _http_json(
        upload_url,
        method="POST",
        headers={
            "Authorization": _oauth1_header("POST", upload_url, ak, asc, at, ats, extra_params=fin_params),
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=urllib.parse.urlencode(fin_params).encode("utf-8"),
    )
    if st_f not in (200, 201, 202):
        return {"ok": False, "http_status": st_f, "error": f"X FINALIZE failed: {raw_f[:180]}"}

    # Poll async media processing if needed
    proc = (d_f or {}).get("processing_info")
    waited = 0
    while proc and proc.get("state") in ("pending", "in_progress") and waited < 60:
        secs = min(8, int(proc.get("check_after_secs", 3)))
        time.sleep(secs)
        waited += secs
        qs = {"command": "STATUS", "media_id": media_id}
        s_url = f"{upload_url}?{urllib.parse.urlencode(qs)}"
        _, d_s, _ = _http_json(s_url, headers={"Authorization": _oauth1_header("GET", s_url, ak, asc, at, ats)})
        proc = (d_s or {}).get("processing_info")
        if proc and proc.get("state") == "failed":
            return {"ok": False, "error": f"X media processing failed: {proc.get('error')}"}

    if nsfw:
        meta_url = "https://upload.twitter.com/1.1/media/metadata/create.json"
        _http_json(
            meta_url,
            method="POST",
            headers={
                "Authorization": _oauth1_header("POST", meta_url, ak, asc, at, ats),
                "Content-Type": "application/json",
            },
            data=json.dumps({"media_id": media_id, "sensitive_warning": ["adult_content"]}).encode("utf-8"),
        )

    tweet_url = "https://api.x.com/2/tweets"
    payload = {
        "text": _trim_words(text, 280),
        "media": {"media_ids": [media_id]},
    }
    st_t, d_t, raw_t = _http_json(
        tweet_url,
        method="POST",
        headers={
            "Authorization": _oauth1_header("POST", tweet_url, ak, asc, at, ats),
            "Content-Type": "application/json",
        },
        data=json.dumps(payload).encode("utf-8"),
    )
    if st_t not in (200, 201) or not (d_t or {}).get("data"):
        err_msg = (d_t or {}).get("detail") or (d_t or {}).get("title") or raw_t[:200]
        return {"ok": False, "http_status": st_t, "error": err_msg}
    tid = d_t["data"]["id"]
    return {"ok": True, "id": tid, "url": f"https://x.com/i/web/status/{tid}"}


# ---------------- Platform 5: Discord Webhook (free 1-click) ----------------

def _validate_discord_webhook(url):
    u = (url or "").strip()
    if not u:
        return None, "Discord webhook URL is required."
    parsed = urllib.parse.urlparse(u)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"):
        return None, "Only official https://discord.com/api/webhooks/... URLs are allowed."
    if not parsed.path.startswith("/api/webhooks/"):
        return None, "URL must be a Discord webhook (/api/webhooks/...)."
    return u, None


def test_discord(cfg):
    dc = cfg.get("discord") or {}
    url, err = _validate_discord_webhook(dc.get("webhook_url"))
    if err:
        return {"ok": False, "error": err}
    st, data, raw = _http_json(url, method="GET")
    if st != 200 or not (data or {}).get("id"):
        return {"ok": False, "http_status": st, "error": (data or {}).get("message") or raw[:180]}
    name = data.get("name") or "Webhook"
    return {"ok": True, "message": f"Connected webhook: {name}"}


def post_discord(cfg, media, content, spoiler=True):
    dc = cfg.get("discord") or {}
    url, err = _validate_discord_webhook(dc.get("webhook_url"))
    if err:
        return {"ok": False, "error": err}
    if media["size"] > 10 * 1024 * 1024:
        return {
            "ok": False,
            "error": f"File is {media['size']/1048576:.1f} MB (standard Discord webhook limit is 10 MB).",
        }
    send_name = f"SPOILER_{media['name']}" if (spoiler and not media["name"].startswith("SPOILER_")) else media["name"]
    payload_json = json.dumps({"content": str(content or "")[:1950]})
    blob = open(media["path"], "rb").read()
    body, ctype = _encode_multipart(
        [("payload_json", payload_json)],
        [("files[0]", send_name, media["mime"], blob)],
    )
    post_url = url + ("&wait=true" if "?" in url else "?wait=true")
    st, data, raw = _http_json(
        post_url,
        method="POST",
        headers={"Content-Type": ctype},
        data=body,
        timeout=90,
    )
    if st not in (200, 204):
        return {"ok": False, "http_status": st, "error": (data or {}).get("message") or raw[:180]}
    mid = (data or {}).get("id", "")
    return {"ok": True, "id": str(mid), "url": ""}


# ---------------- Platform 6 & 7: Facebook Page & Instagram (Meta Graph API, SFW only) ----------------

GRAPH_BASE = "https://graph.facebook.com/v21.0"


def _valid_digits(val):
    s = str(val or "").strip()
    return s if re.fullmatch(r"\d{5,32}", s) else None


def test_facebook(cfg):
    fb = cfg.get("facebook") or {}
    pid = _valid_digits(fb.get("page_id"))
    tok = (fb.get("page_token") or "").strip()
    if not pid or not tok:
        return {"ok": False, "error": "Facebook Page ID and Page Access Token are required."}
    st, data, raw = _http_json(
        f"{GRAPH_BASE}/{pid}?fields=id,name&access_token={urllib.parse.quote(tok)}"
    )
    if st != 200 or not (data or {}).get("id"):
        err = ((data or {}).get("error") or {}).get("message") or raw[:180]
        return {"ok": False, "http_status": st, "error": err}
    return {"ok": True, "message": f"Connected FB Page: {data.get('name', pid)}"}


def post_facebook(cfg, media, caption):
    fb = cfg.get("facebook") or {}
    pid = _valid_digits(fb.get("page_id"))
    tok = (fb.get("page_token") or "").strip()
    if not pid or not tok:
        return {"ok": False, "error": "Facebook Page is not configured."}
    if media["kind"] == "gif":
        return {"ok": False, "error": "Meta Graph API does not support raw .gif photo posts; use JPG/PNG/MP4 (SFW only)."}
    if media["kind"] not in ("image", "video"):
        return {"ok": False, "error": f"Unsupported Facebook media type: {media['ext']}"}

    blob = open(media["path"], "rb").read()
    if media["kind"] == "video":
        url = f"https://graph-video.facebook.com/v21.0/{pid}/videos"
        fields = [("access_token", tok), ("description", str(caption or "")[:2000])]
        file_field = "source"
    else:
        url = f"{GRAPH_BASE}/{pid}/photos"
        fields = [("access_token", tok), ("caption", str(caption or "")[:2000]), ("published", "true")]
        file_field = "source"

    body, ctype = _encode_multipart(fields, [(file_field, media["name"], media["mime"], blob)])
    st, data, raw = _http_json(url, method="POST", headers={"Content-Type": ctype}, data=body, timeout=120)
    if st not in (200, 201) or not (data or {}).get("id"):
        err = ((data or {}).get("error") or {}).get("message") or raw[:180]
        return {"ok": False, "http_status": st, "error": err}
    post_id = str(data.get("post_id") or data.get("id"))
    return {"ok": True, "id": post_id, "url": f"https://www.facebook.com/{post_id}"}


def test_instagram(cfg):
    ig = cfg.get("instagram") or {}
    ig_id = _valid_digits(ig.get("ig_user_id"))
    tok = (ig.get("access_token") or "").strip()
    if not ig_id or not tok:
        return {"ok": False, "error": "Instagram User ID and Access Token are required."}
    st, data, raw = _http_json(
        f"{GRAPH_BASE}/{ig_id}?fields=id,username&access_token={urllib.parse.quote(tok)}"
    )
    if st != 200 or not (data or {}).get("id"):
        err = ((data or {}).get("error") or {}).get("message") or raw[:180]
        return {"ok": False, "http_status": st, "error": err}
    return {"ok": True, "message": f"Connected IG: @{data.get('username', ig_id)}"}


def post_instagram(cfg, media, caption, public_media_url=""):
    ig = cfg.get("instagram") or {}
    ig_id = _valid_digits(ig.get("ig_user_id"))
    tok = (ig.get("access_token") or "").strip()
    if not ig_id or not tok:
        return {"ok": False, "error": "Instagram Business/Creator is not configured."}
    pub_url = (public_media_url or "").strip()
    parsed = urllib.parse.urlparse(pub_url)
    if parsed.scheme != "https" or not parsed.hostname:
        return {
            "ok": False,
            "error": "Instagram API requires a public https:// media URL (paste one in the Publish card, or use Meta Business Suite).",
        }

    is_video = media["kind"] == "video" or parsed.path.lower().endswith(VIDEO_EXTS)
    params = {"access_token": tok, "caption": str(caption or "")[:2100]}
    if is_video:
        params["media_type"] = "REELS"
        params["video_url"] = pub_url
    else:
        params["image_url"] = pub_url

    st_c, d_c, raw_c = _http_json(
        f"{GRAPH_BASE}/{ig_id}/media",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=urllib.parse.urlencode(params).encode("utf-8"),
        timeout=60,
    )
    if st_c not in (200, 201) or not (d_c or {}).get("id"):
        err = ((d_c or {}).get("error") or {}).get("message") or raw_c[:180]
        return {"ok": False, "http_status": st_c, "error": err}
    creation_id = d_c["id"]

    # Wait briefly for video container processing if needed
    if is_video:
        for _ in range(10):
            st_s, d_s, _ = _http_json(
                f"{GRAPH_BASE}/{creation_id}?fields=status_code&access_token={urllib.parse.quote(tok)}"
            )
            code = (d_s or {}).get("status_code")
            if code == "FINISHED":
                break
            if code == "ERROR":
                return {"ok": False, "error": "Instagram video processing failed."}
            time.sleep(3)

    st_p, d_p, raw_p = _http_json(
        f"{GRAPH_BASE}/{ig_id}/media_publish",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=urllib.parse.urlencode({"creation_id": creation_id, "access_token": tok}).encode("utf-8"),
        timeout=60,
    )
    if st_p not in (200, 201) or not (d_p or {}).get("id"):
        err = ((d_p or {}).get("error") or {}).get("message") or raw_p[:180]
        return {"ok": False, "http_status": st_p, "error": err}
    return {"ok": True, "id": str(d_p["id"]), "url": ""}


# ---------------- Platform 8: Mastodon (100% free open API) ----------------

def _validate_mastodon_instance(raw_url):
    u = str(raw_url or "").strip()
    if not u:
        return None, "Mastodon instance URL is required (e.g. https://mastodon.social)."
    if not re.match(r"^https?://", u, re.I):
        u = "https://" + u
    parsed = urllib.parse.urlparse(u)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme != "https" or not host or "." not in host:
        return None, "Use a valid public https:// Mastodon instance URL."
    if host in ("localhost",) or host.endswith((".local", ".internal")):
        return None, "Local/private Mastodon hosts are not allowed."
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return None, "Private/loopback IP addresses are not allowed."
    except ValueError:
        pass
    return f"https://{host}", None


def test_mastodon(cfg):
    ms = cfg.get("mastodon") or {}
    base, err = _validate_mastodon_instance(ms.get("instance"))
    tok = (ms.get("access_token") or "").strip()
    if err:
        return {"ok": False, "error": err}
    if not tok:
        return {"ok": False, "error": "Mastodon Access Token is required."}
    st, data, raw = _http_json(
        f"{base}/api/v1/accounts/verify_credentials",
        headers={"Authorization": f"Bearer {tok}"},
    )
    if st != 200 or not (data or {}).get("acct"):
        msg = (data or {}).get("error") or raw[:180]
        return {"ok": False, "http_status": st, "error": f"Mastodon auth failed (HTTP {st}): {msg}"}
    host = urllib.parse.urlparse(base).hostname
    return {"ok": True, "message": f"Connected as @{data['acct']} ({host})"}


def post_mastodon(cfg, media, status_text, nsfw=True):
    ms = cfg.get("mastodon") or {}
    base, err = _validate_mastodon_instance(ms.get("instance"))
    tok = (ms.get("access_token") or "").strip()
    if err:
        return {"ok": False, "error": err}
    if not tok:
        return {"ok": False, "error": "Mastodon is not configured."}
    if media["kind"] == "image" and media["size"] > 16 * 1024 * 1024:
        return {"ok": False, "error": f"Image is {media['size']/1048576:.1f} MB (typical Mastodon limit is ~16 MB)."}
    if media["kind"] in ("video", "gif") and media["size"] > 40 * 1024 * 1024:
        return {"ok": False, "error": f"Media is {media['size']/1048576:.1f} MB (typical Mastodon limit is ~40 MB)."}

    blob = open(media["path"], "rb").read()
    body, ctype = _encode_multipart(
        [("description", _trim_words(status_text, 400))],
        [("file", media["name"], media["mime"], blob)],
    )
    st_m, d_m, raw_m = _http_json(
        f"{base}/api/v2/media",
        method="POST",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": ctype},
        data=body,
        timeout=120,
    )
    if st_m not in (200, 202) or not (d_m or {}).get("id"):
        msg = (d_m or {}).get("error") or raw_m[:180]
        return {"ok": False, "http_status": st_m, "error": f"Mastodon media upload failed: {msg}"}
    media_id = str(d_m["id"])

    # Wait briefly if Mastodon processes video/GIF asynchronously (HTTP 202)
    if st_m == 202 or not d_m.get("url"):
        for _ in range(12):
            time.sleep(2.5)
            st_p, d_p, _ = _http_json(
                f"{base}/api/v1/media/{media_id}",
                headers={"Authorization": f"Bearer {tok}"},
            )
            if st_p == 200 and (d_p or {}).get("url"):
                break
            if st_p >= 400:
                break

    vis = str(ms.get("visibility") or "public").strip().lower()
    if vis not in ("public", "unlisted"):
        vis = "public"
    payload_obj = {
        "status": str(status_text or "").strip()[:500],
        "media_ids": [media_id],
        "sensitive": bool(nsfw),
        "visibility": vis,
    }
    if nsfw:
        payload_obj["spoiler_text"] = "18+ NSFW"
    st_s, d_s, raw_s = _http_json(
        f"{base}/api/v1/statuses",
        method="POST",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        data=json.dumps(payload_obj).encode("utf-8"),
        timeout=60,
    )
    if st_s not in (200, 201) or not (d_s or {}).get("id"):
        msg = (d_s or {}).get("error") or raw_s[:180]
        return {"ok": False, "http_status": st_s, "error": f"Mastodon post failed: {msg}"}
    return {"ok": True, "id": str(d_s["id"]), "url": d_s.get("url", "")}


# ---------------- Dispatch & Queue ----------------

def execute_publish(item, out_root=DEFAULT_OUT_ROOT):
    cfg = load_config()
    media = _detect_media_info(item.get("media_path", ""))
    if not media:
        return {"ok": False, "error": f"Media file not found: {item.get('media_path', '')}", "results": {}}
    platforms = item.get("platforms") or []
    captions = item.get("captions") or {}
    nsfw = bool(item.get("nsfw", True))
    results = {}

    for plat in platforms:
        if plat == "telegram":
            results["telegram"] = post_telegram(
                cfg, media, captions.get("telegram_caption", ""), spoiler=bool(item.get("tg_spoiler", True))
            )
        elif plat == "bluesky":
            results["bluesky"] = post_bluesky(cfg, media, captions.get("bluesky_text", ""), nsfw=nsfw)
        elif plat == "mastodon":
            results["mastodon"] = post_mastodon(cfg, media, captions.get("mastodon_text", ""), nsfw=nsfw)
        elif plat == "discord":
            results["discord"] = post_discord(
                cfg, media, captions.get("discord_text", ""), spoiler=bool(item.get("tg_spoiler", True))
            )
        elif plat == "facebook":
            results["facebook"] = post_facebook(cfg, media, captions.get("facebook_caption", ""))
        elif plat == "instagram":
            results["instagram"] = post_instagram(
                cfg, media, captions.get("instagram_caption", ""), public_media_url=item.get("ig_public_url", "")
            )
        elif plat == "reddit":
            results["reddit"] = post_reddit(
                cfg, media, captions.get("reddit_title", ""),
                subreddit=item.get("reddit_subreddit", ""),
                flair_id=item.get("reddit_flair", ""),
                nsfw=nsfw,
            )
        elif plat == "x":
            results["x"] = post_x(cfg, media, captions.get("x_text", ""), nsfw=nsfw)

    all_ok = bool(results) and all(r.get("ok") for r in results.values())
    any_ok = any(r.get("ok") for r in results.values())
    if any_ok:
        try:
            record_posted(out_root, media["path"], results)
        except Exception:
            pass
    return {"ok": all_ok, "partial": any_ok and not all_ok, "results": results}


def _load_payload(b64_arg):
    if not b64_arg:
        return {}
    return json.loads(base64.b64decode(b64_arg).decode("utf-8"))


def cmd_status(args):
    cfg = load_config()
    q = read_json(queue_path(args.out), []) or []
    emit({"ok": True, "platforms": masked_status(cfg), "queue_count": len(q), "due_count": sum(1 for x in q if x.get("status") == "scheduled" and x.get("scheduled_at", 0) <= int(time.time() * 1000))})


def cmd_save_config(args):
    payload = _load_payload(args.payload_b64)
    cfg = load_config()
    for section in ("telegram", "bluesky", "mastodon", "discord", "facebook", "instagram", "reddit", "x", "defaults"):
        if section in payload and isinstance(payload[section], dict):
            cur = dict(cfg.get(section) or {})
            for k, v in payload[section].items():
                if v == "__CLEAR__":
                    cur.pop(k, None)
                elif v != "":
                    val = str(v).strip()
                    if section == "telegram" and k == "chat_id":
                        val = _normalize_tg_chat_id(val)
                    elif section == "bluesky" and k == "handle":
                        val = val.lstrip("@").lower()
                    elif section == "mastodon" and k == "instance":
                        norm, err = _validate_mastodon_instance(val)
                        if err:
                            emit({"ok": False, "error": err})
                            return
                        val = norm
                    cur[k] = val
            cfg[section] = cur
        if payload.get(f"clear_{section}"):
            cfg.pop(section, None)
    save_config(cfg)
    emit({"ok": True, "platforms": masked_status(cfg)})


def cmd_test_platform(args):
    cfg = load_config()
    p = args.platform
    if p == "telegram":
        res = test_telegram(cfg)
    elif p == "bluesky":
        res = test_bluesky(cfg)
    elif p == "mastodon":
        res = test_mastodon(cfg)
    elif p == "discord":
        res = test_discord(cfg)
    elif p == "facebook":
        res = test_facebook(cfg)
    elif p == "instagram":
        res = test_instagram(cfg)
    elif p == "reddit":
        res = test_reddit_publish(cfg)
    elif p == "x":
        res = test_x(cfg)
    else:
        res = {"ok": False, "error": f"Unknown platform: {p}"}
    res["platform"] = p
    emit(res)


def cmd_generate_captions(args):
    payload = _load_payload(args.payload_b64)
    cfg = load_config()
    defaults = cfg.get("defaults") or {}
    caps = generate_platform_captions(
        idea=payload.get("idea", ""),
        tone=payload.get("tone", "flirty"),
        nsfw=bool(payload.get("nsfw", True)),
        cta_link=payload.get("cta_link") or defaults.get("cta_link", ""),
        raw_tags=payload.get("tags") or defaults.get("hashtags", ""),
        creator_name=payload.get("creator_name") or defaults.get("creator_name", ""),
        media_kind=payload.get("media_kind", "image"),
    )
    emit({"ok": True, "captions": caps})


def cmd_publish_now(args):
    payload = _load_payload(args.payload_b64)
    res = execute_publish(payload, out_root=args.out or DEFAULT_OUT_ROOT)
    emit(res)


def _idea_from_filename(path):
    stem = os.path.splitext(os.path.basename(path or ""))[0]
    stem = re.sub(r"^\d{8}_[A-Za-z0-9]+_(?:\d+_)?", "", stem)
    stem = re.sub(r"[_-]+", " ", stem).strip()
    return stem[:90] if len(stem) >= 3 else "New drop just went live"


def cmd_queue_add_batch(args):
    payload = _load_payload(args.payload_b64)
    out_root = args.out or DEFAULT_OUT_ROOT
    media_paths = [str(p).strip() for p in (payload.get("media_paths") or []) if str(p).strip()]
    platforms = [str(p).strip() for p in (payload.get("platforms") or []) if str(p).strip()]
    if not media_paths:
        emit({"ok": False, "error": "Select at least one media file."})
        return
    if not platforms:
        emit({"ok": False, "error": "Select at least one target platform."})
        return
    cfg = load_config()
    defaults = cfg.get("defaults") or {}
    base_idea = str(payload.get("idea") or "").strip()
    tone = str(payload.get("tone") or "flirty")
    nsfw = bool(payload.get("nsfw", True))
    tg_spoiler = bool(payload.get("tg_spoiler", True))
    cta_link = str(payload.get("cta_link") or defaults.get("cta_link", ""))
    raw_tags = str(payload.get("tags") or defaults.get("hashtags", ""))
    creator_name = str(payload.get("creator_name") or defaults.get("creator_name", ""))
    try:
        interval_hours = max(0.25, float(payload.get("interval_hours") or 4))
    except Exception:
        interval_hours = 4.0
    now_ms = int(time.time() * 1000)
    try:
        start_at = int(payload.get("start_at") or (now_ms + 5 * 60 * 1000))
    except Exception:
        start_at = now_ms + 5 * 60 * 1000

    qp = queue_path(out_root)
    q = read_json(qp, []) or []
    added = []
    for idx, mp in enumerate(media_paths):
        info = _detect_media_info(mp)
        kind = info["kind"] if info else "image"
        idea_i = base_idea if base_idea else _idea_from_filename(mp)
        caps = generate_platform_captions(
            idea=idea_i,
            tone=tone,
            nsfw=nsfw,
            cta_link=cta_link,
            raw_tags=raw_tags,
            creator_name=creator_name,
            media_kind=kind,
            variant_idx=idx,
        )
        sched_ms = int(start_at + idx * interval_hours * 3600 * 1000)
        item = {
            "id": f"pub_{uuid.uuid4().hex[:10]}",
            "media_path": mp,
            "media_name": os.path.basename(mp),
            "platforms": platforms,
            "captions": caps,
            "reddit_subreddit": payload.get("reddit_subreddit", ""),
            "reddit_flair": payload.get("reddit_flair", ""),
            "nsfw": nsfw,
            "tg_spoiler": tg_spoiler,
            "ig_public_url": payload.get("ig_public_url", ""),
            "scheduled_at": sched_ms,
            "status": "scheduled",
            "created_at": now_ms,
            "results": {},
        }
        q.append(item)
        added.append(item)
    q.sort(key=lambda x: x.get("scheduled_at", 0))
    atomic_write_json(qp, q)
    emit({"ok": True, "added": len(added), "items": added, "queue": q})


def cmd_posted_log(args):
    data = read_json(posted_log_path(args.out or DEFAULT_OUT_ROOT), {})
    if not isinstance(data, dict):
        data = {}
    emit({"ok": True, "posted": data})


def cmd_queue_add(args):
    payload = _load_payload(args.payload_b64)
    qp = queue_path(args.out)
    q = read_json(qp, []) or []
    item = {
        "id": f"pub_{uuid.uuid4().hex[:10]}",
        "media_path": payload.get("media_path", ""),
        "media_name": os.path.basename(payload.get("media_path", "")),
        "platforms": payload.get("platforms") or [],
        "captions": payload.get("captions") or {},
        "reddit_subreddit": payload.get("reddit_subreddit", ""),
        "reddit_flair": payload.get("reddit_flair", ""),
        "nsfw": bool(payload.get("nsfw", True)),
        "tg_spoiler": bool(payload.get("tg_spoiler", True)),
        "ig_public_url": payload.get("ig_public_url", ""),
        "scheduled_at": int(payload.get("scheduled_at") or int(time.time() * 1000)),
        "status": "scheduled",
        "created_at": int(time.time() * 1000),
        "results": {},
    }
    q.append(item)
    q.sort(key=lambda x: x.get("scheduled_at", 0))
    atomic_write_json(qp, q)
    emit({"ok": True, "item": item, "queue": q})


def cmd_queue_list(args):
    q = read_json(queue_path(args.out), []) or []
    emit({"ok": True, "queue": q})


def cmd_queue_delete(args):
    qp = queue_path(args.out)
    q = read_json(qp, []) or []
    q2 = [x for x in q if x.get("id") != args.id]
    atomic_write_json(qp, q2)
    emit({"ok": True, "queue": q2})


def cmd_queue_run_due(args):
    out_root = args.out or DEFAULT_OUT_ROOT
    qp = queue_path(out_root)
    q = read_json(qp, []) or []
    now_ms = int(time.time() * 1000)
    ran = 0
    for item in q:
        if item.get("status") == "scheduled" and int(item.get("scheduled_at") or 0) <= now_ms:
            out = execute_publish(item, out_root=out_root)
            item["results"] = out.get("results", {})
            item["ran_at"] = int(time.time() * 1000)
            if out.get("ok"):
                item["status"] = "posted"
                item.pop("error", None)
            elif out.get("partial"):
                item["status"] = "partial"
                errs = [f"{k}: {v.get('error', 'failed')}" for k, v in (out.get("results") or {}).items() if not v.get("ok")]
                item["error"] = " | ".join(errs)[:240]
            else:
                item["status"] = "failed"
                errs = [f"{k}: {v.get('error', 'failed')}" for k, v in (out.get("results") or {}).items() if not v.get("ok")]
                item["error"] = (out.get("error") or " | ".join(errs))[:240]
            ran += 1
    atomic_write_json(qp, q)
    emit({"ok": True, "ran": ran, "queue": q})


def build_parser():
    p = argparse.ArgumentParser(prog="redvault-publisher")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status")
    s.add_argument("--out", default=DEFAULT_OUT_ROOT)
    s.set_defaults(func=cmd_status)

    sc = sub.add_parser("save-config")
    sc.add_argument("--payload-b64", required=True)
    sc.set_defaults(func=cmd_save_config)

    tp = sub.add_parser("test-platform")
    tp.add_argument("--platform", required=True, choices=["telegram", "bluesky", "mastodon", "discord", "facebook", "instagram", "reddit", "x"])
    tp.set_defaults(func=cmd_test_platform)

    gc = sub.add_parser("generate-captions")
    gc.add_argument("--payload-b64", required=True)
    gc.set_defaults(func=cmd_generate_captions)

    pn = sub.add_parser("publish-now")
    pn.add_argument("--out", default=DEFAULT_OUT_ROOT)
    pn.add_argument("--payload-b64", required=True)
    pn.set_defaults(func=cmd_publish_now)

    qa = sub.add_parser("queue-add")
    qa.add_argument("--out", default=DEFAULT_OUT_ROOT)
    qa.add_argument("--payload-b64", required=True)
    qa.set_defaults(func=cmd_queue_add)

    qab = sub.add_parser("queue-add-batch")
    qab.add_argument("--out", default=DEFAULT_OUT_ROOT)
    qab.add_argument("--payload-b64", required=True)
    qab.set_defaults(func=cmd_queue_add_batch)

    pl = sub.add_parser("posted-log")
    pl.add_argument("--out", default=DEFAULT_OUT_ROOT)
    pl.set_defaults(func=cmd_posted_log)

    ql = sub.add_parser("queue-list")
    ql.add_argument("--out", default=DEFAULT_OUT_ROOT)
    ql.set_defaults(func=cmd_queue_list)

    qd = sub.add_parser("queue-delete")
    qd.add_argument("--out", default=DEFAULT_OUT_ROOT)
    qd.add_argument("--id", required=True)
    qd.set_defaults(func=cmd_queue_delete)

    qr = sub.add_parser("queue-run-due")
    qr.add_argument("--out", default=DEFAULT_OUT_ROOT)
    qr.set_defaults(func=cmd_queue_run_due)

    return p


def main():
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
