#!/usr/bin/env python3
"""
RedVault download engine.
Uses yt-dlp + ffmpeg + Python stdlib only (no extra dependencies).
Handles Reddit user profiles (including NSFW/over_18 posts via OAuth,
user cookies, or public archive fallback), single posts, RedGIFs, Imgur,
Streamable, animated GIFs, and optional images/galleries.
"""

import argparse
import base64
import datetime as dt
import html
import http.cookiejar
import json
import mimetypes
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "2.4.1"
DEFAULT_OUT_ROOT = "/sdcard/Download/RedditVideos"
CONFIG_DIR = os.path.expanduser("~/.config/reddit-vault")
COOKIES_FILE = os.path.join(CONFIG_DIR, "cookies.txt")
OAUTH_FILE = os.path.join(CONFIG_DIR, "oauth.json")
TOKEN_CACHE_FILE = os.path.join(CONFIG_DIR, "token_cache.json")

DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
DEFAULT_OAUTH_UA = "android:com.redvault.app:v2.4.1 (by /u/redvault_local)"

VIDEO_EXTS = (".mp4", ".m4v", ".webm", ".mov", ".mkv")
GIF_EXTS = (".gif", ".gifv")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")

STATE_DIRNAME = ".vault-state"
ARCHIVE_FILENAME = ".archive.txt"


def ensure_dir(path, mode=None):
    os.makedirs(path, exist_ok=True)
    if mode is not None:
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    return path


def state_dir(out_root):
    return ensure_dir(os.path.join(out_root, STATE_DIRNAME))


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


def safe_slug(value, max_len=48, fallback="post"):
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._-")
    if not s:
        s = fallback
    return s[:max_len]


def safe_folder_name(value, fallback="downloads"):
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", str(value or "")).strip("_-")
    if not s:
        s = fallback
    return s[:64]


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def find_bin(name):
    found = shutil.which(name)
    if found:
        return found
    for candidate in (
        os.path.join(os.path.dirname(sys.executable or ""), name),
        os.path.expanduser(f"~/.local/bin/{name}"),
    ):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def get_ytdlp_version(ytdlp_bin):
    if not ytdlp_bin:
        return None
    try:
        out = subprocess.check_output([ytdlp_bin, "--version"], text=True, timeout=10)
        return out.strip()
    except Exception:
        return None


def _unwrap_netscape_line(line):
    s = (line or "").strip()
    if not s:
        return None, False
    is_http_only = False
    if s.startswith("#HttpOnly_"):
        is_http_only = True
        s = s[len("#HttpOnly_"):]
    elif s.startswith("#"):
        return None, False
    parts = s.split("\t")
    if len(parts) < 7:
        return None, False
    return parts[:7], is_http_only


def parse_cookie_names(path):
    names = []
    if not os.path.isfile(path):
        return names
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts, _ = _unwrap_netscape_line(line)
                if parts:
                    names.append(parts[5])
    except OSError:
        pass
    seen = set()
    uniq = []
    for n in names:
        if n not in seen:
            seen.add(n)
            uniq.append(n)
    return uniq


def auth_status_summary():
    cookie_names = parse_cookie_names(COOKIES_FILE)
    oauth = read_json(OAUTH_FILE, {}) or {}
    has_oauth = bool(oauth.get("client_id") and oauth.get("client_secret"))
    has_cookies = bool(cookie_names)
    mode = "none"
    if has_oauth:
        mode = "oauth"
    elif has_cookies:
        mode = "cookies"
    return {
        "mode": mode,
        "has_cookies": has_cookies,
        "cookie_names": cookie_names,
        "has_session_cookie": any(
            n in cookie_names for n in ("reddit_session", "token_v2", "loid")
        ),
        "has_over18_cookie": "over18" in cookie_names,
        "has_oauth": has_oauth,
        "oauth_client_id_hint": (
            oauth["client_id"][:4] + "..." if has_oauth and len(oauth["client_id"]) > 6 else ("set" if has_oauth else "")
        ),
        "oauth_user_agent": oauth.get("user_agent", DEFAULT_OAUTH_UA) if has_oauth else "",
    }


def convert_to_netscape_cookies(raw_text, force_over18=True):
    text = (raw_text or "").strip()
    if not text:
        return ""
    # Strip optional leading "Cookie:" prefix
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()

    lines_out = [
        "# Netscape HTTP Cookie File",
        "# Generated by RedVault (private local file)",
        "",
    ]
    found_names = set()
    exp_default = int(time.time()) + 365 * 86400

    # Detect Netscape format (tabs with >= 7 fields, including #HttpOnly_ lines)
    raw_lines = [l.strip() for l in text.splitlines() if l.strip()]
    is_netscape = any(_unwrap_netscape_line(l)[0] is not None for l in raw_lines)

    if is_netscape:
        for line in raw_lines:
            parts, is_http_only = _unwrap_netscape_line(line)
            if not parts:
                continue
            found_names.add(parts[5])
            prefix = "#HttpOnly_" if is_http_only else ""
            lines_out.append(prefix + "\t".join(parts))
    else:
        # Parse raw header "k=v; k2=v2"
        joined = "; ".join(raw_lines)
        for pair in joined.split(";"):
            pair = pair.strip()
            if not pair or "=" not in pair:
                continue
            k, v = pair.split("=", 1)
            k = k.strip()
            v = v.strip()
            if not k or any(c.isspace() for c in k):
                continue
            found_names.add(k)
            lines_out.append(f".reddit.com\tTRUE\t/\tTRUE\t{exp_default}\t{k}\t{v}")

    if force_over18 and "over18" not in found_names:
        lines_out.append(f".reddit.com\tTRUE\t/\tTRUE\t{exp_default}\tover18\t1")
    return "\n".join(lines_out) + "\n"


def load_cookie_jar(path=COOKIES_FILE, include_nsfw=True):
    jar = http.cookiejar.CookieJar()
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    parts, is_http_only = _unwrap_netscape_line(line)
                    if not parts:
                        continue
                    domain, flag, cpath, secure_s, exp_s, name, value = parts
                    try:
                        exp = int(float(exp_s))
                    except ValueError:
                        exp = 0
                    cookie = http.cookiejar.Cookie(
                        version=0,
                        name=name,
                        value=value,
                        port=None,
                        port_specified=False,
                        domain=domain,
                        domain_specified=True,
                        domain_initial_dot=domain.startswith("."),
                        path=cpath or "/",
                        path_specified=True,
                        secure=(secure_s.upper() == "TRUE"),
                        expires=(exp if exp > 0 else None),
                        discard=(exp <= 0),
                        comment=None,
                        comment_url=None,
                        rest={"HttpOnly": None} if is_http_only else {},
                        rfc2109=False,
                    )
                    jar.set_cookie(cookie)
        except Exception:
            pass
    if include_nsfw:
        has_over18 = any(c.name == "over18" and "reddit.com" in (c.domain or "") for c in jar)
        if not has_over18:
            jar.set_cookie(
                http.cookiejar.Cookie(
                    version=0,
                    name="over18",
                    value="1",
                    port=None,
                    port_specified=False,
                    domain=".reddit.com",
                    domain_specified=True,
                    domain_initial_dot=True,
                    path="/",
                    path_specified=True,
                    secure=True,
                    expires=int(time.time()) + 365 * 86400,
                    discard=False,
                    comment=None,
                    comment_url=None,
                    rest={},
                    rfc2109=False,
                )
            )
    return jar


def make_opener(use_cookies=True, include_nsfw=True):
    handlers = []
    if use_cookies:
        jar = load_cookie_jar(include_nsfw=include_nsfw)
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    return urllib.request.build_opener(*handlers)


def http_get(url, headers=None, timeout=20, use_cookies=True, include_nsfw=True):
    hdrs = {"Accept-Language": "en-US,en;q=0.9"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    opener = make_opener(use_cookies=use_cookies, include_nsfw=include_nsfw)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read(), resp.geturl()
    except urllib.error.HTTPError as e:
        body = b""
        try:
            body = e.read()
        except Exception:
            pass
        return e.code, dict(e.headers or {}), body, e.geturl() or url


def get_oauth_token():
    oauth = read_json(OAUTH_FILE, {}) or {}
    cid = (oauth.get("client_id") or "").strip()
    csec = (oauth.get("client_secret") or "").strip()
    ua = (oauth.get("user_agent") or DEFAULT_OAUTH_UA).strip() or DEFAULT_OAUTH_UA
    if not cid or not csec:
        return None, ua, "OAuth credentials not configured."

    cached = read_json(TOKEN_CACHE_FILE, {}) or {}
    if (
        cached.get("access_token")
        and cached.get("client_id") == cid
        and cached.get("expires_at", 0) > time.time() + 60
    ):
        return cached["access_token"], ua, None

    data = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode("utf-8")
    basic = base64.b64encode(f"{cid}:{csec}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        "https://www.reddit.com/api/v1/access_token",
        data=data,
        headers={
            "Authorization": f"Basic {basic}",
            "User-Agent": ua,
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        return None, ua, f"OAuth token error (HTTP {e.code}). Check Client ID and Secret."
    except Exception as e:
        return None, ua, f"OAuth connection failed: {e}"

    tok = payload.get("access_token")
    if not tok:
        return None, ua, f"OAuth failed: {payload.get('error', 'no token returned')}"
    exp = int(time.time()) + int(payload.get("expires_in", 3600))
    ensure_dir(CONFIG_DIR, 0o700)
    atomic_write_json(
        TOKEN_CACHE_FILE,
        {"access_token": tok, "expires_at": exp, "client_id": cid},
        mode=0o600,
    )
    return tok, ua, None


def parse_target(raw_input):
    raw = (raw_input or "").strip()
    if not raw or raw.startswith("-"):
        return None, "Please enter a valid Reddit profile URL or username."

    # Bare r/subreddit or /r/subreddit
    m_sub = re.match(r"^/?r/([A-Za-z0-9_]{2,32})/?$", raw, re.I)
    if m_sub and "http" not in raw.lower() and "." not in raw:
        subreddit = m_sub.group(1)
        return {
            "kind": "reddit_subreddit",
            "subreddit": subreddit,
            "folder": safe_folder_name(f"r_{subreddit}"),
            "url": f"https://www.reddit.com/r/{subreddit}/",
        }, None

    # Bare @username, u/username, /u/username, user/username, or username
    m_user = re.match(r"^(?:@|/?u/|/?user/)?([A-Za-z0-9_-]{2,32})/?$", raw)
    if m_user and "http" not in raw.lower() and "." not in raw:
        username = m_user.group(1)
        return {
            "kind": "reddit_user",
            "username": username,
            "folder": safe_folder_name(username),
            "url": f"https://www.reddit.com/user/{username}/submitted/",
        }, None

    # Prepend https:// if user omitted scheme on domain
    if not re.match(r"^https?://", raw, re.I):
        if re.match(r"^(?:www\.|old\.|new\.|sh\.|v\.|i\.)?(?:reddit\.com|redd\.it|redgifs\.com|imgur\.com|streamable\.com)/", raw, re.I):
            raw = "https://" + raw
        else:
            return None, "Only http(s) URLs or Reddit usernames (u/name) are supported."

    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return None, "Only http(s) URLs are supported."
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    # Reddit user profile URL
    if host.endswith("reddit.com"):
        m_post = re.search(r"/(?:(?:r|u|user)/[^/]+/)?comments/([A-Za-z0-9]+)", path, re.I)
        if m_post:
            post_id = m_post.group(1)
            m_u = re.search(r"/(?:u|user)/([^/]+)/comments/", path, re.I)
            folder = safe_folder_name(m_u.group(1)) if m_u else "single_posts"
            return {
                "kind": "reddit_post",
                "post_id": post_id,
                "folder": folder,
                "url": f"https://www.reddit.com/comments/{post_id}/",
            }, None

        m_prof = re.match(r"^/(?:u|user)/([A-Za-z0-9_-]{2,32})(?:/.*)?$", path, re.I)
        if m_prof:
            username = m_prof.group(1)
            return {
                "kind": "reddit_user",
                "username": username,
                "folder": safe_folder_name(username),
                "url": f"https://www.reddit.com/user/{username}/submitted/",
            }, None

        m_sr = re.match(r"^/r/([A-Za-z0-9_]{2,32})(?:/.*)?$", path, re.I)
        if m_sr:
            subreddit = m_sr.group(1)
            return {
                "kind": "reddit_subreddit",
                "subreddit": subreddit,
                "folder": safe_folder_name(f"r_{subreddit}"),
                "url": f"https://www.reddit.com/r/{subreddit}/",
            }, None

    if host == "redd.it":
        pid = path.strip("/").split("/")[0]
        if pid:
            return {
                "kind": "reddit_post",
                "post_id": pid,
                "folder": "single_posts",
                "url": f"https://www.reddit.com/comments/{pid}/",
            }, None

    if host == "v.redd.it":
        vid = path.strip("/").split("/")[0]
        if vid:
            return {
                "kind": "direct_url",
                "folder": "single_posts",
                "post_id": vid,
                "url": raw,
                "source": "v.redd.it",
            }, None

    # RedGIFs creator profile or single video
    if host.endswith("redgifs.com"):
        m_rg_user = re.match(r"^/users/([A-Za-z0-9_.-]+)", path, re.I)
        if m_rg_user:
            name = m_rg_user.group(1)
            return {
                "kind": "redgifs_user",
                "username": name,
                "folder": safe_folder_name(f"redgifs_{name}"),
                "url": f"https://www.redgifs.com/users/{name}",
            }, None
        return {
            "kind": "direct_url",
            "folder": "redgifs_clips",
            "url": raw,
            "source": "redgifs",
        }, None

    # Imgur album / gallery / direct
    if host.endswith("imgur.com"):
        m_alb = re.match(r"^/(?:a|gallery)/([A-Za-z0-9]+)", path, re.I)
        if m_alb:
            return {
                "kind": "imgur_album",
                "folder": safe_folder_name(f"imgur_{m_alb.group(1)}"),
                "url": raw,
                "source": "imgur",
            }, None
        return {
            "kind": "direct_url",
            "folder": "imgur_clips",
            "url": raw,
            "source": "imgur",
        }, None

    # Generic supported URL (Streamable etc.)
    return {
        "kind": "direct_url",
        "folder": "direct_clips",
        "url": raw,
        "source": host or "web",
    }, None


def parse_reddit_403_reason(body_text):
    try:
        data = json.loads(body_text or "")
        if isinstance(data, dict):
            reason = str(data.get("reason") or "").strip().lower()
            if reason in ("private", "banned", "quarantined", "gated", "gold_only", "employees_only"):
                return reason
    except Exception:
        pass
    return ""


def is_login_or_block_response(status, body_text, final_url):
    if status in (401, 403):
        return True
    if "/login" in (final_url or "").lower():
        return True
    low = (body_text or "")[:1200].lower()
    if "blocked by network security" in low or "whoa there, pardner" in low:
        return True
    return False


def fetch_posts_oauth(name, limit=0, include_nsfw=True, is_subreddit=False, sort="default", time_range="all"):
    token, ua, err = get_oauth_token()
    if err:
        return None, err, "oauth"
    posts = []
    after = None
    max_posts = limit if limit > 0 else 2000
    sort_mode = "top" if str(sort or "").lower() == "top" else "default"
    t_range = str(time_range or "all").lower()
    if t_range not in ("day", "week", "month", "year", "all"):
        t_range = "all"
    while len(posts) < max_posts:
        batch = min(100, max_posts - len(posts))
        params = {
            "limit": str(batch),
            "raw_json": "1",
            "include_over_18": "on" if include_nsfw else "off",
        }
        if not is_subreddit:
            params["sort"] = "top" if sort_mode == "top" else "new"
        if sort_mode == "top":
            params["t"] = t_range
        if after:
            params["after"] = after
        qname = urllib.parse.quote(name)
        if is_subreddit:
            path = f"/r/{qname}/top" if sort_mode == "top" else f"/r/{qname}"
        else:
            path = f"/user/{qname}/submitted"
        url = f"https://oauth.reddit.com{path}?{urllib.parse.urlencode(params)}"
        status, headers, body, final_url = http_get(
            url,
            headers={"Authorization": f"Bearer {token}", "User-Agent": ua, "Accept": "application/json"},
            use_cookies=False,
        )
        if status == 404:
            label = f"Community r/{name}" if is_subreddit else f"User u/{name}"
            return None, f"{label} not found.", "oauth"
        if status == 429:
            return None, "Reddit rate limit hit (HTTP 429). Try again in a minute.", "oauth"
        if status != 200:
            return None, f"Reddit OAuth returned HTTP {status}.", "oauth"
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
        except Exception:
            return None, "Unexpected non-JSON response from Reddit OAuth.", "oauth"
        listing = (data or {}).get("data") or {}
        children = listing.get("children") or []
        for ch in children:
            if isinstance(ch, dict) and ch.get("data"):
                posts.append(ch["data"])
        after = listing.get("after")
        if not after or not children:
            break
        time.sleep(0.35)
    return posts[:max_posts], None, "oauth"


def fetch_posts_reddit_json(name, host="www.reddit.com", limit=0, include_nsfw=True, use_cookies=True, is_subreddit=False, sort="default", time_range="all"):
    posts = []
    after = None
    max_posts = limit if limit > 0 else 2000
    sort_mode = "top" if str(sort or "").lower() == "top" else "default"
    t_range = str(time_range or "all").lower()
    if t_range not in ("day", "week", "month", "year", "all"):
        t_range = "all"
    source = f"{host}{'_cookies' if use_cookies else '_anon'}"
    while len(posts) < max_posts:
        batch = min(100, max_posts - len(posts))
        params = {
            "limit": str(batch),
            "raw_json": "1",
            "include_over_18": "on" if include_nsfw else "off",
        }
        if not is_subreddit:
            params["sort"] = "top" if sort_mode == "top" else "new"
        if sort_mode == "top":
            params["t"] = t_range
        if after:
            params["after"] = after
        qname = urllib.parse.quote(name)
        if is_subreddit:
            path = f"/r/{qname}/top.json" if sort_mode == "top" else f"/r/{qname}.json"
        else:
            path = f"/user/{qname}/submitted.json"
        url = f"https://{host}{path}?{urllib.parse.urlencode(params)}"
        status, headers, body, final_url = http_get(
            url,
            headers={
                "User-Agent": DEFAULT_BROWSER_UA,
                "Accept": "application/json, text/plain, */*",
            },
            use_cookies=use_cookies,
            include_nsfw=include_nsfw,
        )
        body_text = body.decode("utf-8", errors="replace")
        if status == 404:
            label = f"Community r/{name}" if is_subreddit else f"User u/{name}"
            return None, f"{label} not found.", source
        if status == 429:
            return None, "Reddit rate limited this request (HTTP 429).", source
        if status == 403:
            reason = parse_reddit_403_reason(body_text)
            if reason:
                label = f"Community r/{name}" if is_subreddit else f"User u/{name}"
                return None, f"ACCESS_DENIED: {label} is {reason} on Reddit.", source
        if is_login_or_block_response(status, body_text, final_url):
            return None, f"AUTH_REQUIRED: Reddit returned HTTP {status} on {host}.", source
        if status != 200:
            return None, f"Reddit returned HTTP {status} on {host}.", source
        try:
            data = json.loads(body_text)
        except Exception:
            return None, f"AUTH_REQUIRED: Reddit returned HTML instead of JSON on {host}.", source
        listing = (data or {}).get("data") or {}
        children = listing.get("children") or []
        for ch in children:
            if isinstance(ch, dict) and ch.get("data"):
                posts.append(ch["data"])
        after = listing.get("after")
        if not after or not children:
            break
        time.sleep(0.5)
    return posts[:max_posts], None, source


def fetch_posts_arctic_shift(name, limit=0, is_subreddit=False):
    posts = []
    before = None
    max_posts = limit if limit > 0 else 500
    while len(posts) < max_posts:
        batch = min(100, max_posts - len(posts))
        params = {"limit": str(batch), "sort": "desc"}
        params["subreddit" if is_subreddit else "author"] = name
        if before is not None:
            params["before"] = str(before)
        url = f"https://arctic-shift.photon-reddit.com/api/posts/search?{urllib.parse.urlencode(params)}"
        status, _, body, _ = http_get(
            url,
            headers={"User-Agent": DEFAULT_OAUTH_UA, "Accept": "application/json"},
            timeout=15,
            use_cookies=False,
            include_nsfw=True,
        )
        if status != 200:
            if posts:
                break
            return None, f"Arctic Shift archive unavailable (HTTP {status}).", "arctic_shift"
        try:
            payload = json.loads(body.decode("utf-8", errors="replace"))
        except Exception:
            if posts:
                break
            return None, "Arctic Shift returned invalid JSON.", "arctic_shift"
        if payload.get("error"):
            if posts:
                break
            return None, f"Arctic Shift error: {payload['error']}", "arctic_shift"
        rows = payload.get("data") or []
        if not rows:
            break
        posts.extend(rows)
        last_ts = rows[-1].get("created_utc")
        if not last_ts or last_ts == before:
            break
        before = int(last_ts)
        time.sleep(0.35)
    return posts[:max_posts], None, "arctic_shift"


def fetch_listing_posts(name, limit=0, include_nsfw=True, is_subreddit=False, sort="default", time_range="all"):
    errors = []
    auth = auth_status_summary()

    if auth["has_oauth"]:
        posts, err, src = fetch_posts_oauth(
            name, limit=limit, include_nsfw=include_nsfw, is_subreddit=is_subreddit,
            sort=sort, time_range=time_range,
        )
        if posts is not None:
            return posts, src, errors
        errors.append(f"OAuth: {err}")
        if "not found" in (err or "").lower():
            return None, None, errors

    if auth["has_cookies"]:
        for host in ("www.reddit.com", "old.reddit.com"):
            posts, err, src = fetch_posts_reddit_json(
                name, host=host, limit=limit, include_nsfw=include_nsfw, use_cookies=True,
                is_subreddit=is_subreddit, sort=sort, time_range=time_range,
            )
            if posts is not None:
                return posts, src, errors
            errors.append(f"{host} (cookies): {err}")
            if "not found" in (err or "").lower():
                return None, None, errors

    # Try unauthenticated Reddit JSON briefly
    posts, err, src = fetch_posts_reddit_json(
        name, host="www.reddit.com", limit=limit, include_nsfw=include_nsfw, use_cookies=False,
        is_subreddit=is_subreddit, sort=sort, time_range=time_range,
    )
    if posts is not None:
        return posts, src, errors
    errors.append(f"Reddit direct: {err}")

    # Optional public archive fallback
    posts, err, src = fetch_posts_arctic_shift(name, limit=limit, is_subreddit=is_subreddit)
    if posts is not None:
        return posts, src, errors
    errors.append(f"Archive fallback: {err}")

    return None, None, errors


def fetch_user_posts(username, limit=0, include_nsfw=True):
    return fetch_listing_posts(username, limit=limit, include_nsfw=include_nsfw, is_subreddit=False)


def fetch_single_reddit_post(post_id, include_nsfw=True):
    auth = auth_status_summary()
    if auth["has_oauth"]:
        token, ua, err = get_oauth_token()
        if not err and token:
            st, _, body, _ = http_get(
                f"https://oauth.reddit.com/comments/{post_id}?raw_json=1&limit=1",
                headers={"Authorization": f"Bearer {token}", "User-Agent": ua},
                use_cookies=False,
            )
            if st == 200:
                try:
                    arr = json.loads(body.decode("utf-8", errors="replace"))
                    return arr[0]["data"]["children"][0]["data"], "oauth"
                except Exception:
                    pass
    for host in ("www.reddit.com", "old.reddit.com"):
        st, _, body, fin = http_get(
            f"https://{host}/comments/{post_id}.json?raw_json=1&limit=1",
            headers={"User-Agent": DEFAULT_BROWSER_UA, "Accept": "application/json"},
            use_cookies=auth["has_cookies"],
            include_nsfw=include_nsfw,
        )
        txt = body.decode("utf-8", errors="replace")
        if st == 200 and not is_login_or_block_response(st, txt, fin):
            try:
                arr = json.loads(txt)
                return arr[0]["data"]["children"][0]["data"], host
            except Exception:
                pass
    return None, None


def clean_url(url):
    return html.unescape(str(url or "").strip())


def format_post_date(created_utc):
    try:
        return dt.datetime.fromtimestamp(float(created_utc), tz=dt.timezone.utc).strftime("%Y%m%d")
    except Exception:
        return "unknown"


def extract_media_items(post, include_images=False, include_nsfw=True):
    """Return list of normalized downloadable items from one Reddit submission dict."""
    if not isinstance(post, dict):
        return []
    is_nsfw = bool(post.get("over_18"))
    if is_nsfw and not include_nsfw:
        return []

    post_id = str(post.get("id") or "").strip()
    title = str(post.get("title") or post_id or "post").strip()
    slug = safe_slug(title, max_len=40, fallback=post_id or "post")
    created_utc = 0
    try:
        created_utc = int(float(post.get("created_utc") or 0))
    except Exception:
        created_utc = 0
    score_val = 0
    try:
        score_val = int(post.get("score") or 0)
    except Exception:
        score_val = 0
    date_str = format_post_date(post.get("created_utc"))
    permalink = clean_url(post.get("permalink") or f"/comments/{post_id}/")
    post_url = permalink if permalink.startswith("http") else f"https://www.reddit.com{permalink}"

    # Unwrap crossposts because NSFW videos/RedGIFs often live in crosspost_parent_list
    src_post = post
    cp_list = post.get("crosspost_parent_list")
    if isinstance(cp_list, list) and cp_list and isinstance(cp_list[0], dict):
        src_post = cp_list[0]

    url = clean_url(src_post.get("url_overridden_by_dest") or src_post.get("url") or "")
    parsed = urllib.parse.urlparse(url) if url else None
    host = (parsed.hostname or "").lower() if parsed else ""
    path_low = (parsed.path or "").lower() if parsed else ""

    items = []

    def add_item(key, kind, source, dl_url, ext_hint=None, fallback_url=None, use_ytdlp=False, audio_hint=False):
        items.append({
            "key": key,
            "post_id": post_id,
            "title": title[:120],
            "date": date_str,
            "created_utc": created_utc,
            "score": score_val,
            "nsfw": is_nsfw,
            "kind": kind,          # video | gif | image | album
            "source": source,      # v.redd.it | redgifs | imgur | reddit-gif | gallery | image | streamable
            "url": dl_url,
            "post_url": post_url,
            "fallback_url": fallback_url or "",
            "ext_hint": ext_hint or "",
            "use_ytdlp": use_ytdlp,
            "has_audio": audio_hint,
            "filename_stem": f"{date_str}_{post_id}_{slug}" if not key.endswith(post_id) and "_" in key else f"{date_str}_{post_id}_{slug}",
        })

    # 1. Native Reddit video (v.redd.it)
    media = src_post.get("secure_media") or src_post.get("media") or {}
    rv = media.get("reddit_video") if isinstance(media, dict) else None
    if isinstance(rv, dict) and rv.get("fallback_url"):
        is_gif = bool(rv.get("is_gif"))
        fb_url = clean_url(rv["fallback_url"])
        add_item(
            key=f"reddit_{post_id}",
            kind="gif" if is_gif else "video",
            source="v.redd.it",
            dl_url=post_url,
            ext_hint="mp4",
            fallback_url=fb_url,
            use_ytdlp=True,
            audio_hint=not is_gif,
        )
        return items

    if src_post.get("is_video") or host == "v.redd.it":
        add_item(
            key=f"reddit_{post_id}",
            kind="video",
            source="v.redd.it",
            dl_url=post_url if post_id else url,
            ext_hint="mp4",
            fallback_url=url if "v.redd.it" in url else "",
            use_ytdlp=True,
            audio_hint=True,
        )
        return items

    # 2. RedGIFs (video / gif with optional sound)
    if host.endswith("redgifs.com"):
        m_rg = re.search(r"/(?:watch|ifr)/([A-Za-z0-9]+)", parsed.path, re.I)
        if m_rg:
            rg_id = m_rg.group(1)
            add_item(
                key=f"redgifs_{rg_id.lower()}",
                kind="video",
                source="redgifs",
                dl_url=f"https://www.redgifs.com/watch/{rg_id}",
                ext_hint="mp4",
                fallback_url="",
                use_ytdlp=True,
                audio_hint=True,
            )
            return items
        if path_low.endswith(VIDEO_EXTS):
            add_item(
                key=f"redgifs_direct_{post_id}",
                kind="video",
                source="redgifs",
                dl_url=url,
                ext_hint=os.path.splitext(path_low)[1].lstrip(".") or "mp4",
                use_ytdlp=False,
            )
            return items

    # 3. Imgur (gifv, mp4, gif, album, gallery, image)
    if host.endswith("imgur.com"):
        if path_low.endswith(".gifv"):
            mp4_url = re.sub(r"\.gifv$", ".mp4", url, flags=re.I)
            add_item(
                key=f"imgur_{post_id}",
                kind="gif",
                source="imgur",
                dl_url=mp4_url,
                ext_hint="mp4",
                fallback_url=url,
                use_ytdlp=False,
            )
            return items
        if path_low.endswith(VIDEO_EXTS):
            add_item(
                key=f"imgur_{post_id}",
                kind="video",
                source="imgur",
                dl_url=url,
                ext_hint=os.path.splitext(path_low)[1].lstrip(".") or "mp4",
                use_ytdlp=False,
            )
            return items
        if path_low.endswith(".gif"):
            add_item(
                key=f"imgur_gif_{post_id}",
                kind="gif",
                source="imgur",
                dl_url=url,
                ext_hint="gif",
                use_ytdlp=False,
            )
            return items
        if re.match(r"^/(?:a|gallery)/[A-Za-z0-9]+", path_low):
            add_item(
                key=f"imgur_album_{post_id}",
                kind="album",
                source="imgur",
                dl_url=url,
                use_ytdlp=True,
            )
            return items
        if include_images and path_low.endswith(IMAGE_EXTS):
            add_item(
                key=f"imgur_img_{post_id}",
                kind="image",
                source="imgur",
                dl_url=url,
                ext_hint=os.path.splitext(path_low)[1].lstrip(".") or "jpg",
                use_ytdlp=False,
            )
            return items

    # 4. Streamable & other known yt-dlp video hosts
    if any(host.endswith(d) for d in ("streamable.com", "vidble.com", "erome.com", "catbox.moe", "bunkr.cr")):
        add_item(
            key=f"ext_{post_id}",
            kind="video",
            source=host,
            dl_url=url,
            ext_hint="mp4",
            use_ytdlp=True,
        )
        return items

    # 5. Reddit animated video preview (for GIF posts)
    preview = src_post.get("preview") or {}
    rvp = preview.get("reddit_video_preview") if isinstance(preview, dict) else None
    if isinstance(rvp, dict) and rvp.get("fallback_url"):
        add_item(
            key=f"redditgif_{post_id}",
            kind="gif",
            source="reddit-gif",
            dl_url=clean_url(rvp["fallback_url"]),
            ext_hint="mp4",
            fallback_url=url if path_low.endswith(".gif") else "",
            use_ytdlp=False,
        )
        return items

    # 6. Direct video or GIF links
    if path_low.endswith(VIDEO_EXTS):
        add_item(
            key=f"direct_{post_id}",
            kind="video",
            source=host or "direct",
            dl_url=url,
            ext_hint=os.path.splitext(path_low)[1].lstrip(".") or "mp4",
            use_ytdlp=False,
        )
        return items

    if path_low.endswith(".gif"):
        # Prefer mp4 variant if Reddit preview provides one
        mp4_alt = ""
        try:
            mp4_alt = clean_url(preview["images"][0]["variants"]["mp4"]["source"]["url"])
        except Exception:
            mp4_alt = ""
        add_item(
            key=f"gif_{post_id}",
            kind="gif",
            source=host or "reddit-gif",
            dl_url=url,
            ext_hint="gif",
            fallback_url=mp4_alt,
            use_ytdlp=False,
        )
        return items

    # 7. Reddit Gallery (may contain animated GIFs even if include_images=False!)
    if src_post.get("is_gallery") and isinstance(src_post.get("media_metadata"), dict):
        meta = src_post["media_metadata"]
        g_order = []
        gdata = src_post.get("gallery_data") or {}
        if isinstance(gdata, dict) and isinstance(gdata.get("items"), list):
            g_order = [it.get("media_id") for it in gdata["items"] if it.get("media_id") in meta]
        if not g_order:
            g_order = list(meta.keys())
        idx = 0
        for mid in g_order:
            m = meta.get(mid) or {}
            if m.get("status") != "valid":
                continue
            mime = str(m.get("m") or "").lower()
            s_obj = m.get("s") or {}
            idx += 1
            if "gif" in mime or s_obj.get("mp4"):
                dl = clean_url(s_obj.get("mp4") or s_obj.get("gif") or s_obj.get("u") or "")
                if dl:
                    ext = "mp4" if s_obj.get("mp4") else "gif"
                    items.append({
                        "key": f"gal_{post_id}_{mid}",
                        "post_id": post_id,
                        "title": title[:120],
                        "date": date_str,
                        "created_utc": created_utc,
                        "score": score_val,
                        "nsfw": is_nsfw,
                        "kind": "gif",
                        "source": "gallery",
                        "url": dl,
                        "post_url": post_url,
                        "fallback_url": clean_url(s_obj.get("gif") or ""),
                        "ext_hint": ext,
                        "use_ytdlp": False,
                        "has_audio": False,
                        "filename_stem": f"{date_str}_{post_id}_{idx:02d}_{slug}",
                    })
            elif include_images:
                dl = clean_url(s_obj.get("u") or "")
                if dl:
                    ext = "png" if "png" in mime else "webp" if "webp" in mime else "jpg"
                    items.append({
                        "key": f"gal_{post_id}_{mid}",
                        "post_id": post_id,
                        "title": title[:120],
                        "date": date_str,
                        "created_utc": created_utc,
                        "score": score_val,
                        "nsfw": is_nsfw,
                        "kind": "image",
                        "source": "gallery",
                        "url": dl,
                        "post_url": post_url,
                        "fallback_url": "",
                        "ext_hint": ext,
                        "use_ytdlp": False,
                        "has_audio": False,
                        "filename_stem": f"{date_str}_{post_id}_{idx:02d}_{slug}",
                    })
        return items

    # 8. Static images (only when include_images=True)
    if include_images and path_low.endswith(IMAGE_EXTS):
        add_item(
            key=f"img_{post_id}",
            kind="image",
            source=host or "i.redd.it",
            dl_url=url,
            ext_hint=os.path.splitext(path_low)[1].lstrip(".") or "jpg",
            use_ytdlp=False,
        )
        return items

    return items


def load_archive(folder_path):
    path = os.path.join(folder_path, ARCHIVE_FILENAME)
    keys = set()
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    k = line.strip()
                    if k:
                        keys.add(k)
        except OSError:
            pass
    return keys


def append_archive(folder_path, key):
    ensure_dir(folder_path)
    path = os.path.join(folder_path, ARCHIVE_FILENAME)
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{key}\n")


def summarize_items(items, archive_keys):
    counts = {"total": len(items), "video": 0, "gif": 0, "image": 0, "album": 0, "nsfw": 0, "archived": 0}
    sources = {}
    for it in items:
        k = it["kind"]
        counts[k] = counts.get(k, 0) + 1
        if it.get("nsfw"):
            counts["nsfw"] += 1
        if it["key"] in archive_keys:
            counts["archived"] += 1
        s = it.get("source") or "other"
        sources[s] = sources.get(s, 0) + 1
    return counts, sources


def cmd_probe(args):
    out_root = args.out or DEFAULT_OUT_ROOT
    ytdlp = find_bin("yt-dlp")
    ffmpeg = find_bin("ffmpeg")
    writable = False
    try:
        ensure_dir(out_root)
        test_file = os.path.join(state_dir(out_root), ".write_test")
        with open(test_file, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(test_file)
        writable = True
    except Exception:
        writable = False

    active_pid = None
    pid_file = os.path.join(out_root, STATE_DIRNAME, "active.pid")
    if os.path.isfile(pid_file):
        try:
            pid = int(open(pid_file).read().strip())
            if is_engine_pid_alive(pid):
                active_pid = pid
            else:
                os.remove(pid_file)
        except Exception:
            active_pid = None

    # Heal stale job.json left behind if a worker exited unexpectedly (e.g. SIGKILL)
    job_file = os.path.join(out_root, STATE_DIRNAME, "job.json")
    if active_pid is None and os.path.isfile(job_file):
        jdata = read_json(job_file, None)
        if isinstance(jdata, dict) and jdata.get("status") == "running":
            jdata["status"] = "stopped"
            jdata["message"] = "Previous worker stopped early. Tap Fetch & Download to resume (saved files are skipped)."
            jdata["finished_at"] = int(time.time() * 1000)
            jdata["current_speed"] = ""
            atomic_write_json(job_file, jdata)

    failed_file = os.path.join(out_root, STATE_DIRNAME, "failed_items.json")
    failed_list = read_json(failed_file, [])
    failed_count = len(failed_list) if isinstance(failed_list, list) else 0

    emit({
        "ok": True,
        "engine_version": VERSION,
        "python_version": sys.version.split()[0],
        "ytdlp_path": ytdlp or "",
        "ytdlp_version": get_ytdlp_version(ytdlp) or "",
        "ffmpeg_path": ffmpeg or "",
        "out_root": out_root,
        "out_writable": writable,
        "active_pid": active_pid,
        "failed_count": failed_count,
        "auth": auth_status_summary(),
    })


def cmd_save_auth(args):
    ensure_dir(CONFIG_DIR, 0o700)
    payload = {}
    if args.payload_b64:
        try:
            payload = json.loads(base64.b64decode(args.payload_b64).decode("utf-8"))
        except Exception as e:
            emit({"ok": False, "error": f"Invalid auth payload: {e}"})
            return 1

    if payload.get("clear_cookies"):
        if os.path.isfile(COOKIES_FILE):
            os.remove(COOKIES_FILE)
    if payload.get("clear_oauth"):
        for f in (OAUTH_FILE, TOKEN_CACHE_FILE):
            if os.path.isfile(f):
                os.remove(f)

    if payload.get("cookies_text"):
        converted = convert_to_netscape_cookies(payload["cookies_text"], force_over18=True)
        if not converted.strip() or len(converted.splitlines()) <= 3:
            emit({"ok": False, "error": "Could not parse any valid cookies. Paste Cookie header or Netscape cookies.txt."})
            return 1
        atomic_write_text(COOKIES_FILE, converted, mode=0o600)

    if payload.get("client_id") or payload.get("client_secret"):
        cid = str(payload.get("client_id") or "").strip()
        csec = str(payload.get("client_secret") or "").strip()
        ua = str(payload.get("user_agent") or DEFAULT_OAUTH_UA).strip() or DEFAULT_OAUTH_UA
        if not cid or not csec:
            emit({"ok": False, "error": "Both Client ID and Client Secret are required for OAuth."})
            return 1
        atomic_write_json(
            OAUTH_FILE,
            {"client_id": cid, "client_secret": csec, "user_agent": ua},
            mode=0o600,
        )
        if os.path.isfile(TOKEN_CACHE_FILE):
            os.remove(TOKEN_CACHE_FILE)

    emit({"ok": True, "auth": auth_status_summary()})
    return 0


def cmd_test_auth(args):
    auth = auth_status_summary()
    if auth["has_oauth"]:
        tok, ua, err = get_oauth_token()
        if err:
            emit({"ok": False, "mode": "oauth", "error": err})
            return 0
        st, _, body, _ = http_get(
            "https://oauth.reddit.com/user/spez/about?raw_json=1",
            headers={"Authorization": f"Bearer {tok}", "User-Agent": ua, "Accept": "application/json"},
            use_cookies=False,
        )
        emit({
            "ok": st == 200,
            "mode": "oauth",
            "http_status": st,
            "message": "OAuth API connected and ready (NSFW included)." if st == 200 else f"OAuth request returned HTTP {st}.",
        })
        return 0

    if auth["has_cookies"]:
        for host in ("www.reddit.com", "old.reddit.com"):
            st, _, body, fin = http_get(
                f"https://{host}/api/me.json",
                headers={"User-Agent": DEFAULT_BROWSER_UA, "Accept": "application/json"},
                use_cookies=True,
                include_nsfw=True,
            )
            txt = body.decode("utf-8", errors="replace")
            if st == 200 and not is_login_or_block_response(st, txt, fin):
                try:
                    data = (json.loads(txt) or {}).get("data") or {}
                    name = data.get("name")
                    if name:
                        emit({
                            "ok": True,
                            "mode": "cookies",
                            "username": name,
                            "over_18": bool(data.get("over_18")),
                            "http_status": st,
                            "message": f"Logged in as u/{name} ({'18+ enabled' if data.get('over_18') else 'enable NSFW in Reddit settings'}).",
                        })
                        return 0
                    emit({
                        "ok": False,
                        "mode": "cookies",
                        "http_status": st,
                        "message": "Cookies accepted by Reddit, but no active logged-in session found.",
                    })
                    return 0
                except Exception:
                    pass
        emit({
            "ok": False,
            "mode": "cookies",
            "http_status": st,
            "message": f"Reddit rejected or blocked the cookies (HTTP {st}). Re-export fresh cookies from your browser.",
        })
        return 0

    emit({
        "ok": False,
        "mode": "none",
        "message": "No cookies or OAuth saved. Reddit blocks anonymous profile requests (HTTP 403).",
    })
    return 0


def cmd_update_ytdlp(args):
    pip = find_bin("pip3") or sys.executable
    cmd = [pip, "install", "-U", "yt-dlp"] if pip.endswith("pip3") else [sys.executable, "-m", "pip", "install", "-U", "yt-dlp"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        ver = get_ytdlp_version(find_bin("yt-dlp"))
        emit({
            "ok": proc.returncode == 0,
            "ytdlp_version": ver or "",
            "output": (proc.stdout + "\n" + proc.stderr).strip()[-1000:],
        })
        return proc.returncode
    except Exception as e:
        emit({"ok": False, "error": str(e)})
        return 1


def parse_keywords(raw):
    if not raw:
        return []
    return [tok.strip().lower() for tok in str(raw).split(",") if tok.strip()]


def filter_items(items, min_score=0, max_age_days=0, include_kw="", exclude_kw=""):
    ms = int(min_score or 0)
    mad = int(max_age_days or 0)
    inc = parse_keywords(include_kw)
    exc = parse_keywords(exclude_kw)
    if ms <= 0 and mad <= 0 and not inc and not exc:
        return list(items)
    cutoff_ts = int(time.time()) - mad * 86400 if mad > 0 else 0
    out = []
    for it in items:
        if ms > 0 and int(it.get("score") or 0) < ms:
            continue
        if cutoff_ts > 0:
            cts = int(it.get("created_utc") or 0)
            if cts <= 0 or cts < cutoff_ts:
                continue
        tl = str(it.get("title") or "").lower()
        if inc and not any(k in tl for k in inc):
            continue
        if exc and any(k in tl for k in exc):
            continue
        out.append(it)
    return out


def split_targets(raw_input):
    raw = str(raw_input or "").strip()
    if not raw:
        return []
    parts = []
    for line in re.split(r"[\r\n]+", raw):
        ln = line.strip()
        if not ln:
            continue
        if "?" in ln:
            parts.append(ln)
        else:
            for tok in ln.split(","):
                t = tok.strip()
                if t:
                    parts.append(t)
    seen = set()
    unique = []
    for p in parts:
        key = p.lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def failed_items_path(out_root):
    return os.path.join(state_dir(out_root), "failed_items.json")


def load_failed_items(out_root):
    data = read_json(failed_items_path(out_root), [])
    return data if isinstance(data, list) else []


def save_failed_items(out_root, rows):
    atomic_write_json(failed_items_path(out_root), rows)


def _preview_row(it, archive_keys):
    return {
        "key": it["key"],
        "title": it["title"],
        "kind": it["kind"],
        "source": it["source"],
        "nsfw": it["nsfw"],
        "date": it["date"],
        "score": int(it.get("score") or 0),
        "archived": it["key"] in archive_keys,
    }


def perform_scan(
    target,
    include_images=False,
    include_nsfw=True,
    limit=0,
    out_root=DEFAULT_OUT_ROOT,
    sort="default",
    time_range="all",
    min_score=0,
    max_age_days=0,
    include_kw="",
    exclude_kw="",
):
    out_dir = os.path.join(out_root, target["folder"])
    archive_keys = load_archive(out_dir)

    if target["kind"] in ("reddit_user", "reddit_subreddit"):
        is_sub = target["kind"] == "reddit_subreddit"
        listing_name = target["subreddit"] if is_sub else target["username"]
        posts, src_used, errs = fetch_listing_posts(
            listing_name,
            limit=limit,
            include_nsfw=include_nsfw,
            is_subreddit=is_sub,
            sort=sort,
            time_range=time_range,
        )
        if posts is None:
            not_found_err = next((e for e in errs if "not found" in e.lower()), None)
            access_err = next((e for e in errs if "ACCESS_DENIED:" in e), None)
            auth_needed = (not not_found_err) and (not access_err) and any("AUTH_REQUIRED" in e or "403" in e for e in errs)
            if not_found_err:
                clean_nf = (
                    f"Community r/{listing_name} not found. Check the spelling or switch to User mode."
                    if is_sub
                    else f"User u/{listing_name} not found. Check the spelling or switch to Community mode."
                )
            elif access_err:
                clean_access = access_err.split("ACCESS_DENIED:", 1)[1].strip()
            return {
                "ok": False,
                "error_code": (
                    "NOT_FOUND" if not_found_err
                    else ("ACCESS_DENIED" if access_err else ("AUTH_REQUIRED" if auth_needed else "FETCH_FAILED"))
                ),
                "target": target,
                "error": (
                    clean_nf
                    if not_found_err
                    else (
                        clean_access
                        if access_err
                        else (
                            "Reddit blocked unauthenticated access (HTTP 403). Add your Reddit cookies or OAuth keys in Settings to fetch all posts including NSFW."
                            if auth_needed
                            else (errs[0] if errs else ("Could not fetch community." if is_sub else "Could not fetch Reddit profile."))
                        )
                    )
                ),
                "details": errs,
            }
        raw_items = []
        seen_keys = set()
        for post in posts:
            for it in extract_media_items(post, include_images=include_images, include_nsfw=include_nsfw):
                if it["key"] not in seen_keys:
                    seen_keys.add(it["key"])
                    raw_items.append(it)
        items = filter_items(
            raw_items,
            min_score=min_score,
            max_age_days=max_age_days,
            include_kw=include_kw,
            exclude_kw=exclude_kw,
        )
        counts, sources = summarize_items(items, archive_keys)
        return {
            "ok": True,
            "target": target,
            "source_used": src_used,
            "posts_scanned": len(posts),
            "filtered_out": max(0, len(raw_items) - len(items)),
            "counts": counts,
            "sources": sources,
            "items": items,
            "preview": [_preview_row(it, archive_keys) for it in items[:25]],
            "out_dir": out_dir,
            "scanned_at": int(time.time() * 1000),
            "warnings": errs if src_used == "arctic_shift" else [],
        }

    if target["kind"] == "reddit_post":
        post, src_used = fetch_single_reddit_post(target["post_id"], include_nsfw=include_nsfw)
        if post:
            items = extract_media_items(post, include_images=include_images, include_nsfw=include_nsfw)
            counts, sources = summarize_items(items, archive_keys)
            return {
                "ok": True,
                "target": target,
                "source_used": src_used,
                "posts_scanned": 1,
                "counts": counts,
                "sources": sources,
                "items": items,
                "preview": [_preview_row(it, archive_keys) for it in items],
                "out_dir": out_dir,
                "scanned_at": int(time.time() * 1000),
            }
        # Fall back to handing single post URL directly to yt-dlp
        item = {
            "key": f"reddit_{target['post_id']}",
            "post_id": target["post_id"],
            "title": f"Reddit post {target['post_id']}",
            "date": dt.datetime.now().strftime("%Y%m%d"),
            "created_utc": int(time.time()),
            "score": 0,
            "nsfw": include_nsfw,
            "kind": "video",
            "source": "v.redd.it",
            "url": target["url"],
            "post_url": target["url"],
            "fallback_url": "",
            "ext_hint": "mp4",
            "use_ytdlp": True,
            "has_audio": True,
            "filename_stem": f"post_{target['post_id']}",
        }
        counts, sources = summarize_items([item], archive_keys)
        return {
            "ok": True,
            "target": target,
            "source_used": "yt-dlp-direct",
            "posts_scanned": 1,
            "counts": counts,
            "sources": sources,
            "items": [item],
            "preview": [_preview_row(item, archive_keys)],
            "out_dir": out_dir,
            "scanned_at": int(time.time() * 1000),
        }

    # RedGIFs creator, Imgur album, or generic direct URL
    item = {
        "key": f"{target['kind']}_{safe_slug(target['url'], 32)}",
        "post_id": target.get("post_id", safe_slug(target.get("username", "clip"), 20)),
        "title": target.get("username") or target["url"],
        "date": dt.datetime.now().strftime("%Y%m%d"),
        "created_utc": int(time.time()),
        "score": 0,
        "nsfw": include_nsfw,
        "kind": "album" if target["kind"] in ("redgifs_user", "imgur_album") else "video",
        "source": target.get("source") or target["kind"],
        "url": target["url"],
        "post_url": target["url"],
        "fallback_url": "",
        "ext_hint": "mp4",
        "use_ytdlp": True,
        "has_audio": True,
        "filename_stem": f"{safe_slug(target.get('username', 'media'), 30)}",
    }
    counts, sources = summarize_items([item], archive_keys)
    return {
        "ok": True,
        "target": target,
        "source_used": "yt-dlp-direct",
        "posts_scanned": 1,
        "counts": counts,
        "sources": sources,
        "items": [item],
        "preview": [_preview_row(item, archive_keys)],
        "out_dir": out_dir,
        "scanned_at": int(time.time() * 1000),
    }


def _scan_options_dict(args):
    return {
        "include_images": bool(args.include_images),
        "include_nsfw": bool(args.include_nsfw),
        "limit": int(args.limit),
        "sort": str(getattr(args, "sort", "default") or "default"),
        "time_range": str(getattr(args, "time_range", "all") or "all"),
        "min_score": int(getattr(args, "min_score", 0) or 0),
        "max_age_days": int(getattr(args, "max_age_days", 0) or 0),
        "include_kw": str(getattr(args, "include_kw", "") or "").strip(),
        "exclude_kw": str(getattr(args, "exclude_kw", "") or "").strip(),
    }


def cmd_scan(args):
    raw_targets = split_targets(args.url)
    if not raw_targets:
        emit({"ok": False, "error": "Enter a username, community, or URL."})
        return 1
    out_root = args.out or DEFAULT_OUT_ROOT
    if len(raw_targets) > 1:
        parsed_targets = []
        for rt in raw_targets:
            t, err = parse_target(rt)
            if err:
                emit({"ok": False, "error": f"Invalid target '{rt}': {err}"})
                return 1
            parsed_targets.append(t)
        total_posts = 0
        total_counts = {"total": 0, "video": 0, "gif": 0, "image": 0, "album": 0, "nsfw": 0, "archived": 0}
        combined_sources = {}
        combined_preview = []
        warnings = []
        ok_any = False
        for t in parsed_targets:
            r = perform_scan(
                t,
                include_images=args.include_images,
                include_nsfw=args.include_nsfw,
                limit=args.limit,
                out_root=out_root,
                sort=args.sort,
                time_range=args.time_range,
                min_score=args.min_score,
                max_age_days=args.max_age_days,
                include_kw=args.include_kw,
                exclude_kw=args.exclude_kw,
            )
            if r.get("ok"):
                ok_any = True
                total_posts += int(r.get("posts_scanned") or 0)
                for k, v in (r.get("counts") or {}).items():
                    total_counts[k] = total_counts.get(k, 0) + int(v or 0)
                for k, v in (r.get("sources") or {}).items():
                    combined_sources[k] = combined_sources.get(k, 0) + int(v or 0)
                combined_preview.extend(r.get("preview") or [])
            else:
                warnings.append(f"{t['folder']}: {r.get('error', 'scan failed')}")
        if not ok_any:
            emit({"ok": False, "error": warnings[0] if warnings else "All batch targets failed."})
            return 1
        emit({
            "ok": True,
            "batch_count": len(parsed_targets),
            "target": {"kind": "batch", "folder": f"{len(parsed_targets)} targets", "url": ", ".join(t["folder"] for t in parsed_targets[:4])},
            "source_used": "batch",
            "posts_scanned": total_posts,
            "counts": total_counts,
            "sources": combined_sources,
            "preview": combined_preview[:25],
            "out_dir": out_root,
            "scanned_at": int(time.time() * 1000),
            "warnings": warnings,
        })
        return 0

    target, err = parse_target(raw_targets[0])
    if err:
        emit({"ok": False, "error": err})
        return 1
    res = perform_scan(
        target,
        include_images=args.include_images,
        include_nsfw=args.include_nsfw,
        limit=args.limit,
        out_root=out_root,
        sort=args.sort,
        time_range=args.time_range,
        min_score=args.min_score,
        max_age_days=args.max_age_days,
        include_kw=args.include_kw,
        exclude_kw=args.exclude_kw,
    )
    if res.get("ok"):
        res["scan_options"] = _scan_options_dict(args)
        # Persist full items internally for instant follow-up download
        sdir = state_dir(out_root)
        atomic_write_json(os.path.join(sdir, "scan_latest.json"), res)
        public_res = {k: v for k, v in res.items() if k != "items"}
        emit(public_res)
        return 0
    emit(res)
    return 1


class JobTracker:
    def __init__(self, out_root, target, total, source_used=""):
        self.out_root = out_root
        self.sdir = state_dir(out_root)
        self.job_path = os.path.join(self.sdir, "job.json")
        self.stop_flag = os.path.join(self.sdir, "stop.flag")
        self.pid_path = os.path.join(self.sdir, "active.pid")
        self.last_flush = 0.0
        self.state = {
            "id": f"job_{int(time.time())}",
            "status": "running",
            "target": target,
            "source_used": source_used,
            "out_dir": os.path.join(out_root, target["folder"]),
            "total": total,
            "done": 0,
            "downloaded": 0,
            "skipped": 0,
            "failed": 0,
            "current_title": "",
            "current_source": "",
            "current_percent": 0,
            "current_speed": "",
            "started_at": int(time.time() * 1000),
            "finished_at": None,
            "message": "Starting...",
            "logs": [],
            "errors": [],
        }
        self.active_proc = None

    def clear_stop(self):
        if os.path.isfile(self.stop_flag):
            try:
                os.remove(self.stop_flag)
            except OSError:
                pass

    def should_stop(self):
        return os.path.isfile(self.stop_flag)

    def log(self, msg):
        ts = dt.datetime.now().strftime("%H:%M:%S")
        self.state["logs"].append(f"[{ts}] {msg}")
        if len(self.state["logs"]) > 80:
            self.state["logs"] = self.state["logs"][-80:]
        self.flush(force=True)

    def flush(self, force=False):
        now = time.time()
        if force or (now - self.last_flush) >= 0.45:
            self.last_flush = now
            atomic_write_json(self.job_path, self.state)


def quality_format(quality):
    q = str(quality or "best").lower()
    if q == "1080":
        return "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"
    if q == "720":
        return "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=720]+bestaudio/best[height<=720]/best"
    if q == "480":
        return "bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=480]+bestaudio/best[height<=480]/best"
    return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"


def stream_download(url, dest_path, referer="", timeout=25, tracker=None, retries=1):
    ensure_dir(os.path.dirname(dest_path))
    part_path = dest_path + ".part"
    headers = {
        "User-Agent": DEFAULT_BROWSER_UA,
        "Accept": "*/*",
    }
    if referer:
        headers["Referer"] = referer
    last_err = ""
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        opener = make_opener(use_cookies=True, include_nsfw=True)
        try:
            with opener.open(req, timeout=timeout) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype or "application/json" in ctype:
                    return False, f"Unexpected content-type: {ctype}"
                total_len = int(resp.headers.get("Content-Length") or 0)
                read_bytes = 0
                t0 = time.time()
                with open(part_path, "wb") as out:
                    while True:
                        if tracker and tracker.should_stop():
                            out.close()
                            if os.path.exists(part_path):
                                os.remove(part_path)
                            return False, "STOPPED"
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out.write(chunk)
                        read_bytes += len(chunk)
                        if tracker and total_len > 0:
                            pct = int(min(100, read_bytes * 100 / total_len))
                            elapsed = max(0.05, time.time() - t0)
                            bps = read_bytes / elapsed
                            tracker.state["current_percent"] = pct
                            tracker.state["current_speed"] = f"{bps / (1024 * 1024):.1f} MB/s" if bps >= 1048576 else f"{bps / 1024:.0f} KB/s"
                            tracker.flush()
            if os.path.getsize(part_path) < 256:
                os.remove(part_path)
                return False, "Downloaded file was unexpectedly empty."
            os.replace(part_path, dest_path)
            return True, ""
        except Exception as e:
            last_err = str(e)
            if os.path.exists(part_path):
                try:
                    os.remove(part_path)
                except OSError:
                    pass
            if attempt < retries:
                time.sleep(0.6)
    return False, last_err


def download_redgifs_api_fallback(url, dest_path, quality="best", tracker=None):
    m = re.search(r"/(?:watch|ifr)/([A-Za-z0-9]+)", url, re.I)
    if not m:
        return False, "Not a RedGIFs watch URL."
    rg_id = m.group(1).lower()
    st, _, body, _ = http_get(
        "https://api.redgifs.com/v2/auth/temporary",
        headers={"User-Agent": DEFAULT_BROWSER_UA, "Accept": "application/json"},
        use_cookies=False,
    )
    if st != 200:
        return False, f"RedGIFs token failed (HTTP {st})."
    try:
        token = json.loads(body.decode("utf-8")).get("token")
    except Exception:
        return False, "Invalid RedGIFs auth response."
    if not token:
        return False, "No RedGIFs token returned."
    st2, _, body2, _ = http_get(
        f"https://api.redgifs.com/v2/gifs/{rg_id}",
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": DEFAULT_BROWSER_UA,
            "Accept": "application/json",
        },
        use_cookies=False,
    )
    if st2 != 200:
        return False, f"RedGIFs metadata failed (HTTP {st2})."
    try:
        urls = (json.loads(body2.decode("utf-8")).get("gif") or {}).get("urls") or {}
    except Exception:
        return False, "Invalid RedGIFs gif JSON."
    pick = urls.get("sd") if str(quality) == "480" else (urls.get("hd") or urls.get("sd"))
    if not pick:
        return False, "No media URL in RedGIFs response."
    url_ext = os.path.splitext(urllib.parse.urlparse(pick).path)[1].lower()
    if url_ext in (".jpg", ".jpeg", ".png", ".webp") and dest_path.lower().endswith(".mp4"):
        dest_path = dest_path[:-4] + url_ext
    return stream_download(pick, dest_path, referer="https://www.redgifs.com/", tracker=tracker)


def download_vreddit_fallback(fallback_url, dest_path, ffmpeg_bin, tracker=None):
    if not fallback_url:
        return False, "No fallback URL."
    base = fallback_url.split("?")[0]
    tmp_video = dest_path + ".vonly.mp4"
    ok, err = stream_download(base, tmp_video, referer="https://www.reddit.com/", tracker=tracker)
    if not ok:
        return False, err

    # Try matching DASH audio stream next to video
    parent = base.rsplit("/", 1)[0]
    tmp_audio = dest_path + ".aonly.mp4"
    has_audio = False
    for aname in ("DASH_AUDIO_128.mp4", "DASH_AUDIO_64.mp4", "DASH_audio.mp4", "audio"):
        aok, _ = stream_download(f"{parent}/{aname}", tmp_audio, referer="https://www.reddit.com/", timeout=20)
        if aok:
            has_audio = True
            break

    if has_audio and ffmpeg_bin:
        try:
            proc = subprocess.run(
                [ffmpeg_bin, "-y", "-i", tmp_video, "-i", tmp_audio, "-c", "copy", "-movflags", "+faststart", dest_path],
                capture_output=True,
                timeout=120,
            )
            if proc.returncode == 0 and os.path.isfile(dest_path):
                for p in (tmp_video, tmp_audio):
                    if os.path.exists(p):
                        os.remove(p)
                return True, ""
        except Exception:
            pass
    if os.path.exists(tmp_audio):
        try:
            os.remove(tmp_audio)
        except OSError:
            pass
    os.replace(tmp_video, dest_path)
    return True, ""


def run_ytdlp(ytdlp_bin, ffmpeg_bin, url, out_dir, output_tmpl, quality="best", include_nsfw=True, is_playlist=False, archive_path=None, tracker=None, save_meta=False):
    cmd = [
        ytdlp_bin,
        "--no-warnings",
        "--newline",
        "--progress",
        "--retries", "3",
        "--fragment-retries", "3",
        "--concurrent-fragments", "2",
        "--merge-output-format", "mp4",
        "-f", quality_format(quality),
        "-o", output_tmpl,
    ]
    if ffmpeg_bin:
        cmd.extend(["--ffmpeg-location", os.path.dirname(ffmpeg_bin)])
    if is_playlist:
        cmd.append("--yes-playlist")
    else:
        cmd.append("--no-playlist")
    if archive_path:
        cmd.extend(["--download-archive", archive_path])
    if save_meta:
        cmd.append("--write-info-json")

    if os.path.isfile(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 20:
        cmd.extend(["--cookies", COOKIES_FILE])
    elif include_nsfw and "reddit.com" in url:
        cmd.extend(["--add-header", "Cookie: over18=1"])

    cmd.extend(["--", url])

    ensure_dir(out_dir)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        shell=False,
    )
    if tracker:
        tracker.active_proc = proc
    last_lines = []
    pct_re = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%(?:.*?at\s+([0-9.]+\s*[KMG]i?B/s))?")
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            if tracker and tracker.should_stop():
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return False, "STOPPED"
            m = pct_re.search(line)
            if m and tracker:
                tracker.state["current_percent"] = int(float(m.group(1)))
                if m.group(2):
                    tracker.state["current_speed"] = m.group(2)
                tracker.flush()
            else:
                last_lines.append(line)
                if len(last_lines) > 12:
                    last_lines.pop(0)
        rc = proc.wait()
    finally:
        if tracker:
            tracker.active_proc = None
    if rc == 0:
        return True, ""
    tail = " | ".join(last_lines[-3:]) if last_lines else f"yt-dlp exited with code {rc}"
    return False, tail[:300]


def _download_one_item(it, out_dir, ytdlp_bin, ffmpeg_bin, args, tracker):
    is_multi = it.get("kind") == "album"
    if args.save_meta and it.get("post_id"):
        atomic_write_json(
            os.path.join(out_dir, f"{it['filename_stem']}.meta.json"),
            it,
        )

    if it.get("use_ytdlp"):
        if is_multi:
            tmpl = os.path.join(out_dir, "%(upload_date|media)s_%(id)s_%(title).36B.%(ext)s")
            arch_path = os.path.join(out_dir, ".ytdlp_archive.txt") if args.skip_existing else None
            return run_ytdlp(
                ytdlp_bin, ffmpeg_bin, it["url"], out_dir, tmpl,
                quality=args.quality, include_nsfw=args.include_nsfw,
                is_playlist=True, archive_path=arch_path, tracker=tracker,
                save_meta=args.save_meta,
            ), is_multi
        tmpl = os.path.join(out_dir, f"{it['filename_stem']}.%(ext)s")
        ok, fail_err = run_ytdlp(
            ytdlp_bin, ffmpeg_bin, it["url"], out_dir, tmpl,
            quality=args.quality, include_nsfw=args.include_nsfw,
            is_playlist=False, archive_path=None, tracker=tracker,
            save_meta=args.save_meta,
        )
        if not ok and fail_err != "STOPPED":
            if it["source"] == "redgifs":
                tracker.log(f"yt-dlp missed RedGIFs {it['post_id']}, trying RedGIFs v2 API...")
                dest = os.path.join(out_dir, f"{it['filename_stem']}.mp4")
                ok, fail_err = download_redgifs_api_fallback(it["url"], dest, quality=args.quality, tracker=tracker)
            elif it["source"] == "v.redd.it" and it.get("fallback_url"):
                tracker.log(f"yt-dlp missed {it['post_id']}, trying direct v.redd.it + ffmpeg...")
                dest = os.path.join(out_dir, f"{it['filename_stem']}.mp4")
                ok, fail_err = download_vreddit_fallback(it["fallback_url"], dest, ffmpeg_bin, tracker=tracker)
        return (ok, fail_err), is_multi

    ext = it.get("ext_hint") or os.path.splitext(urllib.parse.urlparse(it["url"]).path)[1].lstrip(".") or "mp4"
    if ext == "gifv":
        ext = "mp4"
    dest = os.path.join(out_dir, f"{it['filename_stem']}.{ext}")
    referer = "https://www.reddit.com/" if "redd" in it["url"] else ""
    ok, fail_err = stream_download(it["url"], dest, referer=referer, tracker=tracker)
    if not ok and fail_err != "STOPPED" and it.get("fallback_url"):
        fb_ext = "mp4" if ".mp4" in it["fallback_url"].lower() else ext
        fb_dest = os.path.join(out_dir, f"{it['filename_stem']}.{fb_ext}")
        ok, fail_err = stream_download(it["fallback_url"], fb_dest, referer=referer, tracker=tracker)
    if not ok and fail_err != "STOPPED" and it["source"] == "imgur":
        tmpl = os.path.join(out_dir, f"{it['filename_stem']}.%(ext)s")
        ok, fail_err = run_ytdlp(
            ytdlp_bin, ffmpeg_bin, it.get("fallback_url") or it["url"], out_dir, tmpl,
            quality=args.quality, include_nsfw=args.include_nsfw,
            is_playlist=False, tracker=tracker,
        )
    return (ok, fail_err), is_multi


def _install_job_signals(tracker):
    def _sigterm(_signum, _frame):
        atomic_write_text(tracker.stop_flag, "1")
        if tracker.active_proc:
            try:
                tracker.active_proc.terminate()
            except Exception:
                pass

    signal.signal(signal.SIGTERM, _sigterm)
    for sig_name in ("SIGHUP", "SIGPIPE"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, signal.SIG_IGN)
            except Exception:
                pass


def _append_filter_flags(cmd, args):
    sort_val = getattr(args, "sort", "default") or "default"
    tr_val = getattr(args, "time_range", "all") or "all"
    if sort_val != "default":
        cmd.extend(["--sort", sort_val])
    if tr_val != "all":
        cmd.extend(["--time-range", tr_val])
    if int(getattr(args, "min_score", 0) or 0) > 0:
        cmd.extend(["--min-score", str(int(args.min_score))])
    if int(getattr(args, "max_age_days", 0) or 0) > 0:
        cmd.extend(["--max-age-days", str(int(args.max_age_days))])
    inc = str(getattr(args, "include_kw", "") or "").strip()
    exc = str(getattr(args, "exclude_kw", "") or "").strip()
    if inc:
        cmd.extend(["--include-kw", inc])
    if exc:
        cmd.extend(["--exclude-kw", exc])


def run_download_job(args):
    out_root = args.out or DEFAULT_OUT_ROOT
    sdir = state_dir(out_root)
    ytdlp_bin = find_bin("yt-dlp")
    ffmpeg_bin = find_bin("ffmpeg")
    if not ytdlp_bin:
        emit({"ok": False, "error": "yt-dlp is not installed."})
        return 1

    raw_targets = split_targets(args.url)
    if not raw_targets:
        emit({"ok": False, "error": "Enter a username, community, or URL."})
        return 1

    parsed_targets = []
    for rt in raw_targets:
        t, err = parse_target(rt)
        if err:
            emit({"ok": False, "error": f"Invalid target '{rt}': {err}"})
            return 1
        parsed_targets.append(t)

    is_batch = len(parsed_targets) > 1
    job_target = (
        {"kind": "batch", "folder": f"{len(parsed_targets)} targets", "url": ", ".join(t["folder"] for t in parsed_targets[:4])}
        if is_batch
        else parsed_targets[0]
    )

    tracker = JobTracker(out_root, job_target, total=0)
    if is_batch:
        tracker.state["out_dir"] = out_root
    tracker.clear_stop()
    atomic_write_text(tracker.pid_path, str(os.getpid()))
    tracker.log(f"Scanning {job_target['url']} ...")
    _install_job_signals(tracker)

    failed_map = {
        f"{row.get('out_dir', '')}:{row.get('key', '')}": row
        for row in load_failed_items(out_root)
        if isinstance(row, dict) and row.get("key") and row.get("item")
    }

    try:
        queue = []
        sources_used = []
        scan_errs = []

        if not is_batch:
            target = parsed_targets[0]
            scan = None
            want_opts = _scan_options_dict(args)
            if args.use_cached_scan:
                cached = read_json(os.path.join(sdir, "scan_latest.json"), {})
                opts = cached.get("scan_options") or {}
                if (
                    cached
                    and cached.get("ok")
                    and (cached.get("target") or {}).get("url") == target["url"]
                    and bool(opts.get("include_images")) == want_opts["include_images"]
                    and bool(opts.get("include_nsfw", True)) == want_opts["include_nsfw"]
                    and int(opts.get("limit", 0)) == want_opts["limit"]
                    and str(opts.get("sort", "default")) == want_opts["sort"]
                    and str(opts.get("time_range", "all")) == want_opts["time_range"]
                    and int(opts.get("min_score", 0)) == want_opts["min_score"]
                    and int(opts.get("max_age_days", 0)) == want_opts["max_age_days"]
                    and str(opts.get("include_kw", "")) == want_opts["include_kw"]
                    and str(opts.get("exclude_kw", "")) == want_opts["exclude_kw"]
                    and (time.time() * 1000 - cached.get("scanned_at", 0)) < 600_000
                    and isinstance(cached.get("items"), list)
                ):
                    scan = cached
                    tracker.log(f"Using recent scan ({len(scan['items'])} items).")

            if scan is None:
                scan = perform_scan(
                    target,
                    include_images=args.include_images,
                    include_nsfw=args.include_nsfw,
                    limit=args.limit,
                    out_root=out_root,
                    sort=args.sort,
                    time_range=args.time_range,
                    min_score=args.min_score,
                    max_age_days=args.max_age_days,
                    include_kw=args.include_kw,
                    exclude_kw=args.exclude_kw,
                )

            if not scan.get("ok"):
                tracker.state["status"] = "error"
                tracker.state["message"] = scan.get("error", "Scan failed.")
                tracker.state["finished_at"] = int(time.time() * 1000)
                tracker.log(f"ERROR: {tracker.state['message']}")
                return 1
            sources_used.append(scan.get("source_used", ""))
            out_dir = ensure_dir(scan["out_dir"])
            for it in scan["items"]:
                queue.append((out_dir, it))
        else:
            for idx_t, t in enumerate(parsed_targets, start=1):
                if tracker.should_stop():
                    break
                tracker.state["message"] = f"Scanning [{idx_t}/{len(parsed_targets)}] {t['folder']}..."
                tracker.flush(force=True)
                scan = perform_scan(
                    t,
                    include_images=args.include_images,
                    include_nsfw=args.include_nsfw,
                    limit=args.limit,
                    out_root=out_root,
                    sort=args.sort,
                    time_range=args.time_range,
                    min_score=args.min_score,
                    max_age_days=args.max_age_days,
                    include_kw=args.include_kw,
                    exclude_kw=args.exclude_kw,
                )
                if not scan.get("ok"):
                    msg = f"{t['folder']}: {scan.get('error', 'scan failed')}"
                    scan_errs.append(msg)
                    tracker.log(f"Scan skipped · {msg}")
                    continue
                if scan.get("source_used"):
                    sources_used.append(scan["source_used"])
                od = ensure_dir(scan["out_dir"])
                for it in scan["items"]:
                    queue.append((od, it))
            if not queue and scan_errs:
                tracker.state["status"] = "error"
                tracker.state["message"] = scan_errs[0]
                tracker.state["finished_at"] = int(time.time() * 1000)
                tracker.log(f"ERROR: {scan_errs[0]}")
                return 1

        tracker.state["source_used"] = sources_used[0] if len(set(sources_used)) == 1 else "batch"
        tracker.state["total"] = len(queue)
        tracker.state["message"] = f"Found {len(queue)} media items"
        tracker.log(f"Found {len(queue)} item(s) across {len(parsed_targets)} target(s).")

        if not queue:
            tracker.state["status"] = "done"
            tracker.state["message"] = "No matching video/GIF posts found."
            tracker.state["finished_at"] = int(time.time() * 1000)
            tracker.flush(force=True)
            return 0

        archive_cache = {}
        for idx, (out_dir, it) in enumerate(queue, start=1):
            if tracker.should_stop():
                tracker.state["status"] = "stopped"
                tracker.state["message"] = f"Stopped ({tracker.state['downloaded']} saved, {tracker.state['skipped']} skipped)"
                tracker.log("Download stopped by user.")
                break

            if out_dir not in archive_cache:
                archive_cache[out_dir] = load_archive(out_dir) if args.skip_existing else set()
            archive_keys = archive_cache[out_dir]

            key = it["key"]
            title = it["title"]
            tracker.state["current_title"] = title
            tracker.state["current_source"] = it["source"]
            tracker.state["current_percent"] = 0
            tracker.state["current_speed"] = ""
            tracker.state["message"] = f"[{idx}/{len(queue)}] {it['source']} · {title[:42]}"
            tracker.flush(force=True)

            if args.skip_existing and key in archive_keys:
                tracker.state["skipped"] += 1
                tracker.state["done"] += 1
                tracker.flush()
                continue

            (ok, fail_err), is_multi = _download_one_item(it, out_dir, ytdlp_bin, ffmpeg_bin, args, tracker)

            if fail_err == "STOPPED":
                tracker.state["status"] = "stopped"
                tracker.state["message"] = f"Stopped ({tracker.state['downloaded']} saved, {tracker.state['skipped']} skipped)"
                tracker.log("Download stopped by user.")
                break

            f_key = f"{out_dir}:{key}"
            if ok:
                tracker.state["downloaded"] += 1
                if args.skip_existing and not is_multi:
                    append_archive(out_dir, key)
                    archive_keys.add(key)
                failed_map.pop(f_key, None)
                tracker.log(f"Saved: {it['source']} · {title[:48]}")
            else:
                tracker.state["failed"] += 1
                err_line = f"{it['post_id'] or it['source']}: {fail_err}"
                failed_map[f_key] = {
                    "key": key,
                    "out_dir": out_dir,
                    "item": it,
                    "error": err_line[:240],
                    "failed_at": int(time.time() * 1000),
                }
                tracker.state["errors"].append(err_line)
                if len(tracker.state["errors"]) > 40:
                    tracker.state["errors"] = tracker.state["errors"][-40:]
                tracker.log(f"FAILED: {err_line[:110]}")

            tracker.state["done"] += 1
            tracker.state["current_percent"] = 100
            tracker.flush(force=True)

        save_failed_items(out_root, list(failed_map.values()))
        tracker.state["failed_saved_count"] = len(failed_map)

        if tracker.state["status"] == "running":
            tracker.state["status"] = "done"
            tracker.state["message"] = (
                f"Done: {tracker.state['downloaded']} saved, "
                f"{tracker.state['skipped']} skipped, {tracker.state['failed']} failed"
            )
            tracker.log(tracker.state["message"])
    except Exception as e:
        tracker.state["status"] = "error"
        tracker.state["message"] = f"Unexpected error: {e}"
        tracker.log(f"ERROR: {e}")
    finally:
        tracker.state["finished_at"] = int(time.time() * 1000)
        tracker.state["current_speed"] = ""
        tracker.flush(force=True)
        if os.path.isfile(tracker.pid_path):
            try:
                if open(tracker.pid_path).read().strip() == str(os.getpid()):
                    os.remove(tracker.pid_path)
            except OSError:
                pass
    return 0 if tracker.state["status"] in ("done", "stopped") else 1


def run_retry_failed_job(args):
    out_root = args.out or DEFAULT_OUT_ROOT
    ytdlp_bin = find_bin("yt-dlp")
    ffmpeg_bin = find_bin("ffmpeg")
    if not ytdlp_bin:
        emit({"ok": False, "error": "yt-dlp is not installed."})
        return 1

    rows = [r for r in load_failed_items(out_root) if isinstance(r, dict) and r.get("item") and r.get("out_dir")]
    target = {"kind": "retry", "folder": "failed_retry", "url": f"Retrying {len(rows)} failed item(s)"}
    tracker = JobTracker(out_root, target, total=len(rows), source_used="retry-failed")
    tracker.state["out_dir"] = out_root
    tracker.clear_stop()
    atomic_write_text(tracker.pid_path, str(os.getpid()))
    _install_job_signals(tracker)

    if not rows:
        tracker.state["status"] = "done"
        tracker.state["message"] = "No failed items to retry."
        tracker.state["finished_at"] = int(time.time() * 1000)
        tracker.flush(force=True)
        if os.path.isfile(tracker.pid_path):
            try:
                os.remove(tracker.pid_path)
            except OSError:
                pass
        return 0

    remaining = []
    archive_cache = {}
    try:
        tracker.log(f"Retrying {len(rows)} failed item(s)...")
        for idx, row in enumerate(rows, start=1):
            if tracker.should_stop():
                remaining.extend(rows[idx - 1:])
                tracker.state["status"] = "stopped"
                tracker.state["message"] = f"Stopped ({tracker.state['downloaded']} recovered)"
                break
            it = row["item"]
            out_dir = ensure_dir(row["out_dir"])
            if out_dir not in archive_cache:
                archive_cache[out_dir] = load_archive(out_dir) if args.skip_existing else set()
            key = it["key"]
            title = it.get("title") or key
            tracker.state["current_title"] = title
            tracker.state["current_source"] = it.get("source", "")
            tracker.state["current_percent"] = 0
            tracker.state["message"] = f"Retry [{idx}/{len(rows)}] {title[:42]}"
            tracker.flush(force=True)

            (ok, fail_err), is_multi = _download_one_item(it, out_dir, ytdlp_bin, ffmpeg_bin, args, tracker)
            if fail_err == "STOPPED":
                remaining.extend(rows[idx - 1:])
                tracker.state["status"] = "stopped"
                tracker.state["message"] = f"Stopped ({tracker.state['downloaded']} recovered)"
                break
            if ok:
                tracker.state["downloaded"] += 1
                if args.skip_existing and not is_multi:
                    append_archive(out_dir, key)
                    archive_cache[out_dir].add(key)
                tracker.log(f"Recovered: {title[:48]}")
            else:
                tracker.state["failed"] += 1
                row["error"] = f"{it.get('post_id') or it.get('source')}: {fail_err}"[:240]
                row["failed_at"] = int(time.time() * 1000)
                remaining.append(row)
                tracker.log(f"Still failed: {row['error'][:100]}")
            tracker.state["done"] += 1
            tracker.state["current_percent"] = 100
            tracker.flush(force=True)

        save_failed_items(out_root, remaining)
        tracker.state["failed_saved_count"] = len(remaining)
        if tracker.state["status"] == "running":
            tracker.state["status"] = "done"
            tracker.state["message"] = f"Retry done: {tracker.state['downloaded']} recovered, {len(remaining)} still failed"
            tracker.log(tracker.state["message"])
    except Exception as e:
        tracker.state["status"] = "error"
        tracker.state["message"] = f"Retry error: {e}"
        tracker.log(f"ERROR: {e}")
    finally:
        tracker.state["finished_at"] = int(time.time() * 1000)
        tracker.state["current_speed"] = ""
        tracker.flush(force=True)
        if os.path.isfile(tracker.pid_path):
            try:
                if open(tracker.pid_path).read().strip() == str(os.getpid()):
                    os.remove(tracker.pid_path)
            except OSError:
                pass
    return 0 if tracker.state["status"] in ("done", "stopped") else 1


def is_engine_pid_alive(pid):
    if not pid or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    cmdline_path = f"/proc/{pid}/cmdline"
    if os.path.isfile(cmdline_path):
        try:
            cmd = open(cmdline_path, "rb").read().decode("utf-8", errors="ignore")
            return "engine.py" in cmd
        except OSError:
            pass
    return True


def _check_existing_worker(sdir):
    pid_file = os.path.join(sdir, "active.pid")
    if os.path.isfile(pid_file):
        try:
            old_pid = int(open(pid_file).read().strip())
            if is_engine_pid_alive(old_pid):
                return False
            os.remove(pid_file)
        except Exception:
            pass
    return True


def cmd_download(args):
    out_root = args.out or DEFAULT_OUT_ROOT
    sdir = state_dir(out_root)
    pid_file = os.path.join(sdir, "active.pid")
    if not args.worker and not _check_existing_worker(sdir):
        emit({"ok": False, "error": "Another download job is already running. Stop it first."})
        return 1

    if args.detach:
        child_cmd = [
            sys.executable, "-u", os.path.abspath(__file__), "download",
            "--url", args.url, "--out", out_root,
            "--quality", args.quality, "--limit", str(args.limit),
            "--worker",
        ]
        if args.include_images:
            child_cmd.append("--include-images")
        if not args.include_nsfw:
            child_cmd.append("--no-nsfw")
        if not args.skip_existing:
            child_cmd.append("--no-skip-existing")
        if args.save_meta:
            child_cmd.append("--save-meta")
        if args.use_cached_scan:
            child_cmd.append("--use-cached-scan")
        _append_filter_flags(child_cmd, args)

        log_path = os.path.join(sdir, "worker.log")
        with open(log_path, "ab") as lf:
            proc = subprocess.Popen(
                child_cmd,
                stdin=subprocess.DEVNULL,
                stdout=lf,
                stderr=lf,
                start_new_session=True,
                shell=False,
            )
        atomic_write_text(pid_file, str(proc.pid))
        emit({"ok": True, "started": True, "pid": proc.pid, "job_file": os.path.join(sdir, "job.json")})
        return 0

    return run_download_job(args)


def cmd_retry_failed(args):
    out_root = args.out or DEFAULT_OUT_ROOT
    sdir = state_dir(out_root)
    pid_file = os.path.join(sdir, "active.pid")
    if not args.worker and not _check_existing_worker(sdir):
        emit({"ok": False, "error": "Another download job is already running. Stop it first."})
        return 1
    if args.detach:
        child_cmd = [
            sys.executable, "-u", os.path.abspath(__file__), "retry-failed",
            "--out", out_root, "--quality", args.quality, "--worker",
        ]
        if not args.include_nsfw:
            child_cmd.append("--no-nsfw")
        if not args.skip_existing:
            child_cmd.append("--no-skip-existing")
        if args.save_meta:
            child_cmd.append("--save-meta")
        log_path = os.path.join(sdir, "worker.log")
        with open(log_path, "ab") as lf:
            proc = subprocess.Popen(
                child_cmd,
                stdin=subprocess.DEVNULL,
                stdout=lf,
                stderr=lf,
                start_new_session=True,
                shell=False,
            )
        atomic_write_text(pid_file, str(proc.pid))
        emit({"ok": True, "started": True, "pid": proc.pid, "job_file": os.path.join(sdir, "job.json")})
        return 0
    return run_retry_failed_job(args)


def fetch_posts_page_oauth(name, limit=25, after=None, include_nsfw=True, is_subreddit=False, sort="default", time_range="all"):
    token, ua, err = get_oauth_token()
    if err:
        return None, None, err, "oauth"
    sort_mode = "top" if str(sort or "").lower() == "top" else "default"
    t_range = str(time_range or "all").lower()
    if t_range not in ("day", "week", "month", "year", "all"):
        t_range = "all"
    batch = max(1, min(100, int(limit or 25)))
    params = {
        "limit": str(batch),
        "raw_json": "1",
        "include_over_18": "on" if include_nsfw else "off",
    }
    if not is_subreddit:
        params["sort"] = "top" if sort_mode == "top" else "new"
    if sort_mode == "top":
        params["t"] = t_range
    if after:
        params["after"] = str(after)
    qname = urllib.parse.quote(name)
    path = (f"/r/{qname}/top" if sort_mode == "top" else f"/r/{qname}") if is_subreddit else f"/user/{qname}/submitted"
    url = f"https://oauth.reddit.com{path}?{urllib.parse.urlencode(params)}"
    status, _, body, _ = http_get(
        url,
        headers={"Authorization": f"Bearer {token}", "User-Agent": ua, "Accept": "application/json"},
        use_cookies=False,
    )
    if status == 404:
        return None, None, (f"Community r/{name} not found." if is_subreddit else f"User u/{name} not found."), "oauth"
    if status == 429:
        return None, None, "Reddit rate limit hit (HTTP 429). Try again in a minute.", "oauth"
    if status != 200:
        return None, None, f"Reddit OAuth returned HTTP {status}.", "oauth"
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return None, None, "Unexpected non-JSON response from Reddit OAuth.", "oauth"
    listing = (data or {}).get("data") or {}
    children = listing.get("children") or []
    posts = [ch["data"] for ch in children if isinstance(ch, dict) and ch.get("data")]
    return posts, listing.get("after") or "", None, "oauth"


def fetch_posts_page_reddit_json(name, host="www.reddit.com", limit=25, after=None, include_nsfw=True, use_cookies=True, is_subreddit=False, sort="default", time_range="all"):
    sort_mode = "top" if str(sort or "").lower() == "top" else "default"
    t_range = str(time_range or "all").lower()
    if t_range not in ("day", "week", "month", "year", "all"):
        t_range = "all"
    batch = max(1, min(100, int(limit or 25)))
    source = f"{host}{'_cookies' if use_cookies else '_anon'}"
    params = {
        "limit": str(batch),
        "raw_json": "1",
        "include_over_18": "on" if include_nsfw else "off",
    }
    if not is_subreddit:
        params["sort"] = "top" if sort_mode == "top" else "new"
    if sort_mode == "top":
        params["t"] = t_range
    if after:
        params["after"] = str(after)
    qname = urllib.parse.quote(name)
    path = (f"/r/{qname}/top.json" if sort_mode == "top" else f"/r/{qname}.json") if is_subreddit else f"/user/{qname}/submitted.json"
    url = f"https://{host}{path}?{urllib.parse.urlencode(params)}"
    status, _, body, final_url = http_get(
        url,
        headers={
            "User-Agent": DEFAULT_BROWSER_UA,
            "Accept": "application/json, text/plain, */*",
        },
        use_cookies=use_cookies,
        include_nsfw=include_nsfw,
    )
    body_text = body.decode("utf-8", errors="replace")
    if status == 404:
        return None, None, (f"Community r/{name} not found." if is_subreddit else f"User u/{name} not found."), source
    if status == 429:
        return None, None, "Reddit rate limited this request (HTTP 429).", source
    if status == 403:
        reason = parse_reddit_403_reason(body_text)
        if reason:
            label = f"Community r/{name}" if is_subreddit else f"User u/{name}"
            return None, None, f"ACCESS_DENIED: {label} is {reason} on Reddit.", source
    if is_login_or_block_response(status, body_text, final_url):
        return None, None, f"AUTH_REQUIRED: Reddit returned HTTP {status} on {host}.", source
    if status != 200:
        return None, None, f"Reddit returned HTTP {status} on {host}.", source
    try:
        data = json.loads(body_text)
    except Exception:
        return None, None, f"AUTH_REQUIRED: Reddit returned HTML instead of JSON on {host}.", source
    listing = (data or {}).get("data") or {}
    children = listing.get("children") or []
    posts = [ch["data"] for ch in children if isinstance(ch, dict) and ch.get("data")]
    return posts, listing.get("after") or "", None, source


def _pick_preview_url(src_post):
    preview = src_post.get("preview")
    if isinstance(preview, dict):
        imgs = preview.get("images") or []
        if imgs and isinstance(imgs[0], dict):
            res_list = imgs[0].get("resolutions") or []
            best = None
            for r in res_list:
                w = int(r.get("width") or 0)
                if 320 <= w <= 960 and r.get("url"):
                    best = clean_url(r["url"])
                    if w >= 540:
                        break
            if best:
                return best
            s = imgs[0].get("source") or {}
            if s.get("url"):
                return clean_url(s["url"])
    return ""


def _serialize_browse_post(post):
    post_id = str(post.get("id") or "").strip()
    is_nsfw = bool(post.get("over_18"))
    permalink = clean_url(post.get("permalink") or f"/comments/{post_id}/")
    post_url = permalink if permalink.startswith("http") else f"https://www.reddit.com{permalink}"

    src_post = post
    cp_list = post.get("crosspost_parent_list")
    if isinstance(cp_list, list) and cp_list and isinstance(cp_list[0], dict):
        src_post = cp_list[0]

    url = clean_url(src_post.get("url_overridden_by_dest") or src_post.get("url") or "")
    parsed = urllib.parse.urlparse(url) if url else None
    host = (parsed.hostname or "").lower() if parsed else ""
    path_low = (parsed.path or "").lower() if parsed else ""

    thumb_raw = clean_url(src_post.get("thumbnail") or post.get("thumbnail") or "")
    thumb_url = thumb_raw if thumb_raw.startswith("http") else ""
    preview_url = _pick_preview_url(src_post) or _pick_preview_url(post)
    gallery_urls = []
    media_url = url or post_url
    kind = "link"
    source = host or "reddit"

    media = src_post.get("secure_media") or src_post.get("media") or {}
    rv = media.get("reddit_video") if isinstance(media, dict) else None
    rvp = (src_post.get("preview") or {}).get("reddit_video_preview") if isinstance(src_post.get("preview"), dict) else None

    if src_post.get("is_self") and not url.startswith("http") or (post.get("is_self") and host.endswith("reddit.com") and "/comments/" in path_low):
        kind = "text"
        source = "self"
    elif isinstance(rv, dict) and rv.get("fallback_url"):
        kind = "gif" if rv.get("is_gif") else "video"
        source = "v.redd.it"
        media_url = clean_url(rv["fallback_url"])
    elif src_post.get("is_video") or host == "v.redd.it":
        kind = "video"
        source = "v.redd.it"
    elif host.endswith("redgifs.com"):
        kind = "video"
        source = "redgifs"
    elif src_post.get("is_gallery") and isinstance(src_post.get("media_metadata"), dict):
        kind = "gallery"
        source = "gallery"
        meta = src_post["media_metadata"]
        gdata = src_post.get("gallery_data") or {}
        g_order = [it.get("media_id") for it in (gdata.get("items") or []) if it.get("media_id") in meta] if isinstance(gdata, dict) else []
        if not g_order:
            g_order = list(meta.keys())
        for mid in g_order[:12]:
            m = meta.get(mid) or {}
            if m.get("status") != "valid":
                continue
            s_obj = m.get("s") or {}
            u = clean_url(s_obj.get("u") or s_obj.get("gif") or "")
            if u:
                gallery_urls.append(u)
        if not preview_url and gallery_urls:
            p_list = (meta.get(g_order[0]) or {}).get("p") or []
            pick_p = next((clean_url(x["u"]) for x in p_list if int(x.get("x") or 0) >= 480 and x.get("u")), "")
            preview_url = pick_p or gallery_urls[0]
        if gallery_urls:
            media_url = gallery_urls[0]
    elif isinstance(rvp, dict) and rvp.get("fallback_url"):
        kind = "gif"
        source = host or "reddit-gif"
        media_url = url if path_low.endswith((".gif", ".mp4")) else clean_url(rvp["fallback_url"])
    elif path_low.endswith(".gif") or path_low.endswith(".gifv"):
        kind = "gif"
        source = host or "gif"
        if not preview_url and path_low.endswith(".gif") and url.startswith("http"):
            preview_url = url
    elif path_low.endswith(VIDEO_EXTS):
        kind = "video"
        source = host or "video"
    elif path_low.endswith(IMAGE_EXTS):
        kind = "image"
        source = host or "i.redd.it"
        if not preview_url:
            preview_url = url

    created_utc = 0
    try:
        created_utc = int(float(post.get("created_utc") or 0))
    except Exception:
        created_utc = 0
    score_val = 0
    try:
        score_val = int(post.get("score") or 0)
    except Exception:
        score_val = 0
    comments_val = 0
    try:
        comments_val = int(post.get("num_comments") or 0)
    except Exception:
        comments_val = 0

    return {
        "id": post_id,
        "title": str(post.get("title") or "").strip()[:300],
        "author": str(post.get("author") or "").strip(),
        "subreddit": str(post.get("subreddit") or "").strip(),
        "selftext": str(post.get("selftext") or "").strip()[:1400],
        "score": score_val,
        "num_comments": comments_val,
        "created_utc": created_utc,
        "date_label": dt.datetime.fromtimestamp(created_utc, tz=dt.timezone.utc).strftime("%Y-%m-%d") if created_utc > 0 else "",
        "nsfw": is_nsfw,
        "kind": kind,
        "source": source,
        "permalink": post_url,
        "url": url,
        "media_url": media_url,
        "preview_url": preview_url or thumb_url,
        "thumb_url": thumb_url,
        "gallery_urls": gallery_urls,
        "has_media": kind in ("video", "gif", "image", "gallery"),
    }


def cmd_browse(args):
    target, err = parse_target(args.url)
    if err:
        emit({"ok": False, "error": err})
        return 1

    if target["kind"] == "reddit_post":
        post, src_used = fetch_single_reddit_post(target["post_id"], include_nsfw=args.include_nsfw)
        if not post:
            emit({"ok": False, "error": "Could not load that Reddit post."})
            return 1
        emit({
            "ok": True,
            "target": target,
            "source_used": src_used or "reddit",
            "after": "",
            "posts": [_serialize_browse_post(post)],
        })
        return 0

    if target["kind"] not in ("reddit_user", "reddit_subreddit"):
        emit({"ok": False, "error": "Browse supports Reddit usernames, communities (r/...), or single post links."})
        return 1

    is_sub = target["kind"] == "reddit_subreddit"
    listing_name = target["subreddit"] if is_sub else target["username"]
    auth = auth_status_summary()
    errors = []
    raw_posts = None
    next_after = ""
    src_used = ""

    if auth["has_oauth"]:
        raw_posts, next_after, e, src_used = fetch_posts_page_oauth(
            listing_name, limit=args.limit, after=args.after or None,
            include_nsfw=args.include_nsfw, is_subreddit=is_sub,
            sort=args.sort, time_range=args.time_range,
        )
        if raw_posts is None:
            errors.append(f"OAuth: {e}")
            if "not found" in (e or "").lower():
                emit({"ok": False, "error_code": "NOT_FOUND", "error": (f"Community r/{listing_name} not found. Check spelling or switch to User mode." if is_sub else f"User u/{listing_name} not found. Check spelling or switch to Community mode.")})
                return 1

    if raw_posts is None and auth["has_cookies"]:
        for host in ("www.reddit.com", "old.reddit.com"):
            raw_posts, next_after, e, src_used = fetch_posts_page_reddit_json(
                listing_name, host=host, limit=args.limit, after=args.after or None,
                include_nsfw=args.include_nsfw, use_cookies=True,
                is_subreddit=is_sub, sort=args.sort, time_range=args.time_range,
            )
            if raw_posts is not None:
                break
            errors.append(f"{host} (cookies): {e}")
            if "not found" in (e or "").lower():
                emit({"ok": False, "error_code": "NOT_FOUND", "error": (f"Community r/{listing_name} not found. Check spelling or switch to User mode." if is_sub else f"User u/{listing_name} not found. Check spelling or switch to Community mode.")})
                return 1

    if raw_posts is None:
        raw_posts, next_after, e, src_used = fetch_posts_page_reddit_json(
            listing_name, host="www.reddit.com", limit=args.limit, after=args.after or None,
            include_nsfw=args.include_nsfw, use_cookies=False,
            is_subreddit=is_sub, sort=args.sort, time_range=args.time_range,
        )
        if raw_posts is None:
            errors.append(f"Reddit direct: {e}")

    if raw_posts is None:
        auth_needed = any("AUTH_REQUIRED" in x or "403" in x for x in errors)
        emit({
            "ok": False,
            "error_code": "AUTH_REQUIRED" if auth_needed else "FETCH_FAILED",
            "error": (
                "Reddit blocked unauthenticated access (HTTP 403). Add your Reddit cookies in Settings."
                if auth_needed else (errors[0] if errors else "Could not load posts.")
            ),
            "details": errors,
        })
        return 1

    posts = []
    for p in raw_posts:
        if not args.include_nsfw and bool(p.get("over_18")):
            continue
        posts.append(_serialize_browse_post(p))

    emit({
        "ok": True,
        "target": target,
        "source_used": src_used,
        "after": next_after or "",
        "posts": posts,
    })
    return 0


def _redgifs_temp_token():
    st, _, body, _ = http_get(
        "https://api.redgifs.com/v2/auth/temporary",
        headers={"User-Agent": DEFAULT_BROWSER_UA, "Accept": "application/json"},
        timeout=12,
        use_cookies=False,
    )
    if st != 200:
        return "", f"RedGIFs auth failed (HTTP {st})."
    try:
        tok = str(json.loads(body.decode("utf-8", errors="replace")).get("token") or "").strip()
    except Exception:
        return "", "Invalid RedGIFs auth response."
    if not tok:
        return "", "No RedGIFs token returned."
    return tok, ""


def _serialize_redgifs_item(g):
    rg_id = str(g.get("id") or "").strip()
    if not rg_id:
        return None
    urls = g.get("urls") or {}
    is_image = int(g.get("type") or 1) == 2
    media_url = clean_url(urls.get("hd") or urls.get("sd") or "")
    preview_url = clean_url(urls.get("poster") or urls.get("thumbnail") or media_url)
    thumb_url = clean_url(urls.get("thumbnail") or preview_url)
    tags = [str(t).strip() for t in (g.get("tags") or []) if str(t).strip()][:8]
    desc = str(g.get("description") or "").strip()
    title = desc[:180] if desc else (" ".join(tags[:5]) or rg_id)
    created_utc = 0
    try:
        created_utc = int(float(g.get("createDate") or 0))
    except Exception:
        created_utc = 0
    likes = 0
    try:
        likes = int(g.get("likes") or 0)
    except Exception:
        likes = 0
    return {
        "id": f"rg_{rg_id}",
        "title": title,
        "author": str(g.get("userName") or "").strip(),
        "subreddit": "",
        "selftext": "",
        "score": likes,
        "num_comments": 0,
        "created_utc": created_utc,
        "date_label": dt.datetime.fromtimestamp(created_utc, tz=dt.timezone.utc).strftime("%Y-%m-%d") if created_utc > 0 else "",
        "nsfw": True,
        "kind": "image" if is_image else "video",
        "source": "redgifs",
        "permalink": f"https://www.redgifs.com/watch/{rg_id}",
        "url": f"https://www.redgifs.com/watch/{rg_id}",
        "media_url": media_url,
        "preview_url": preview_url,
        "thumb_url": thumb_url,
        "gallery_urls": [],
        "has_media": True,
        "has_audio": bool(g.get("hasAudio")) and not is_image,
        "duration": g.get("duration") or 0,
        "tags": tags,
    }


def _normalize_search_tags(query):
    words = []
    seen = set()
    for part in re.split(r"[\s,]+", str(query or "").strip()):
        w = part.strip().lstrip("#").lower()
        if w and w not in seen:
            seen.add(w)
            words.append(w)
    return words[:6]


def _fetch_redgifs_tag_suggestions(token, query_words, limit=8):
    out = []
    seen = set()
    for w in (query_words or [])[:2]:
        u = "https://api.redgifs.com/v2/tags/suggest?" + urllib.parse.urlencode({"query": w})
        st, _, body, _ = http_get(
            u,
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": DEFAULT_BROWSER_UA,
                "Accept": "application/json",
            },
            timeout=8,
            use_cookies=False,
        )
        if st != 200:
            continue
        try:
            arr = json.loads(body.decode("utf-8", errors="replace"))
        except Exception:
            continue
        if isinstance(arr, list):
            for tag in arr:
                t = str(tag or "").strip()
                if t and t.lower() not in seen:
                    seen.add(t.lower())
                    out.append(t)
                    if len(out) >= limit:
                        return out
    return out


def _fetch_redgifs_search(token, query, media_type="g", order="trending", page=1, count=12):
    tags = _normalize_search_tags(query)
    if not tags:
        return [], 0, ""
    params = {
        "tags": ",".join(tags),
        "count": str(max(1, min(40, int(count)))),
        "page": str(max(1, int(page))),
        "order": order,
        "type": media_type,
    }
    url = "https://api.redgifs.com/v2/gifs/search?" + urllib.parse.urlencode(params)
    st, _, body, _ = http_get(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": DEFAULT_BROWSER_UA,
            "Accept": "application/json",
        },
        timeout=15,
        use_cookies=False,
    )
    if st != 200:
        return None, 0, f"RedGIFs search failed (HTTP {st})."
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return None, 0, "Invalid RedGIFs search JSON."
    items = []
    for g in (data.get("gifs") or []):
        if isinstance(g, dict):
            s = _serialize_redgifs_item(g)
            if s:
                items.append(s)
    pages = int(data.get("pages") or 0)
    return items, pages, ""


def _fetch_nsfw_subreddit_matches(query, limit=8):
    url = "https://www.reddit.com/api/subreddit_autocomplete_v2.json?" + urllib.parse.urlencode({
        "query": query,
        "include_over_18": "true",
        "limit": str(max(1, min(15, int(limit)))),
    })
    st, _, body, _ = http_get(
        url,
        headers={"User-Agent": DEFAULT_BROWSER_UA, "Accept": "application/json"},
        timeout=10,
        use_cookies=auth_status_summary()["has_cookies"],
        include_nsfw=True,
    )
    if st != 200:
        return []
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return []
    out = []
    seen = set()
    for ch in (((data or {}).get("data") or {}).get("children") or []):
        d = (ch or {}).get("data") or {}
        if not d.get("over18"):
            continue
        name = str(d.get("display_name") or "").strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({
            "name": f"r/{name}",
            "raw": name,
            "subscribers": int(d.get("subscribers") or 0),
        })
    return out


def cmd_search_nsfw(args):
    q = str(args.query or "").strip()
    if not q:
        emit({"ok": False, "error": "Enter a keyword to search."})
        return 1
    page = max(1, int(args.page or 1))
    limit = max(4, min(40, int(args.limit or 24)))
    media = str(args.media or "all").lower()
    if media not in ("all", "video", "photo"):
        media = "all"
    order_map = {"trending": "trending", "latest": "latest", "top": "top28"}
    order = order_map.get(str(args.sort or "trending").lower(), "trending")

    tok, err = _redgifs_temp_token()
    if err:
        emit({"ok": False, "error": err})
        return 1

    posts = []
    max_pages = 0
    errors = []
    if media == "video":
        items, mp, e = _fetch_redgifs_search(tok, q, media_type="g", order=order, page=page, count=limit)
        if items is not None:
            posts = items
            max_pages = mp
        else:
            errors.append(e)
    elif media == "photo":
        items, mp, e = _fetch_redgifs_search(tok, q, media_type="i", order=order, page=page, count=limit)
        if items is not None:
            posts = items
            max_pages = mp
        else:
            errors.append(e)
    else:
        half = max(2, limit // 2)
        vids, mp_v, e_v = _fetch_redgifs_search(tok, q, media_type="g", order=order, page=page, count=half)
        pics, mp_p, e_p = _fetch_redgifs_search(tok, q, media_type="i", order=order, page=page, count=half)
        if vids is None and pics is None:
            errors.extend([x for x in (e_v, e_p) if x])
        else:
            v_list = vids or []
            p_list = pics or []
            max_pages = max(mp_v, mp_p)
            for i in range(max(len(v_list), len(p_list))):
                if i < len(v_list):
                    posts.append(v_list[i])
                if i < len(p_list):
                    posts.append(p_list[i])

    if not posts and errors:
        emit({"ok": False, "error": errors[0], "details": errors})
        return 1

    communities = _fetch_nsfw_subreddit_matches(q, limit=10) if page == 1 else []
    q_tags = _normalize_search_tags(q)
    suggested_tags = _fetch_redgifs_tag_suggestions(tok, q_tags, limit=8) if (page == 1 and len(posts) < 4) else []
    next_page = str(page + 1) if (max_pages and page < max_pages and posts) else ""
    emit({
        "ok": True,
        "query": q,
        "tags_used": q_tags,
        "media": media,
        "sort": args.sort,
        "page": page,
        "after": next_page,
        "nsfw_only": True,
        "communities": communities,
        "suggested_tags": suggested_tags,
        "posts": posts,
    })
    return 0


def cmd_stop(args):
    out_root = args.out or DEFAULT_OUT_ROOT
    sdir = state_dir(out_root)
    atomic_write_text(os.path.join(sdir, "stop.flag"), "1")
    pid_file = os.path.join(sdir, "active.pid")
    stopped = False
    if os.path.isfile(pid_file):
        try:
            pid = int(open(pid_file).read().strip())
            os.kill(pid, signal.SIGTERM)
            stopped = True
        except Exception:
            pass
    emit({"ok": True, "signaled": stopped})
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="redvault-engine")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_probe = sub.add_parser("probe")
    sp_probe.add_argument("--out", default=DEFAULT_OUT_ROOT)
    sp_probe.set_defaults(func=cmd_probe)

    sp_auth = sub.add_parser("save-auth")
    sp_auth.add_argument("--payload-b64", required=True)
    sp_auth.set_defaults(func=cmd_save_auth)

    sp_test = sub.add_parser("test-auth")
    sp_test.set_defaults(func=cmd_test_auth)

    sp_upd = sub.add_parser("update-ytdlp")
    sp_upd.set_defaults(func=cmd_update_ytdlp)

    sp_scan = sub.add_parser("scan")
    sp_scan.add_argument("--url", required=True)
    sp_scan.add_argument("--out", default=DEFAULT_OUT_ROOT)
    sp_scan.add_argument("--limit", type=int, default=0)
    sp_scan.add_argument("--sort", default="default", choices=["default", "top"])
    sp_scan.add_argument("--time-range", default="all", choices=["day", "week", "month", "year", "all"])
    sp_scan.add_argument("--min-score", type=int, default=0)
    sp_scan.add_argument("--max-age-days", type=int, default=0)
    sp_scan.add_argument("--include-kw", default="")
    sp_scan.add_argument("--exclude-kw", default="")
    sp_scan.add_argument("--include-images", action="store_true")
    sp_scan.add_argument("--no-nsfw", dest="include_nsfw", action="store_false")
    sp_scan.set_defaults(include_nsfw=True, func=cmd_scan)

    sp_dl = sub.add_parser("download")
    sp_dl.add_argument("--url", required=True)
    sp_dl.add_argument("--out", default=DEFAULT_OUT_ROOT)
    sp_dl.add_argument("--quality", default="best", choices=["best", "1080", "720", "480"])
    sp_dl.add_argument("--limit", type=int, default=0)
    sp_dl.add_argument("--sort", default="default", choices=["default", "top"])
    sp_dl.add_argument("--time-range", default="all", choices=["day", "week", "month", "year", "all"])
    sp_dl.add_argument("--min-score", type=int, default=0)
    sp_dl.add_argument("--max-age-days", type=int, default=0)
    sp_dl.add_argument("--include-kw", default="")
    sp_dl.add_argument("--exclude-kw", default="")
    sp_dl.add_argument("--include-images", action="store_true")
    sp_dl.add_argument("--no-nsfw", dest="include_nsfw", action="store_false")
    sp_dl.add_argument("--no-skip-existing", dest="skip_existing", action="store_false")
    sp_dl.add_argument("--save-meta", action="store_true")
    sp_dl.add_argument("--use-cached-scan", action="store_true")
    sp_dl.add_argument("--detach", action="store_true")
    sp_dl.add_argument("--worker", action="store_true")
    sp_dl.set_defaults(include_nsfw=True, skip_existing=True, func=cmd_download)

    sp_rf = sub.add_parser("retry-failed")
    sp_rf.add_argument("--out", default=DEFAULT_OUT_ROOT)
    sp_rf.add_argument("--quality", default="best", choices=["best", "1080", "720", "480"])
    sp_rf.add_argument("--no-nsfw", dest="include_nsfw", action="store_false")
    sp_rf.add_argument("--no-skip-existing", dest="skip_existing", action="store_false")
    sp_rf.add_argument("--save-meta", action="store_true")
    sp_rf.add_argument("--detach", action="store_true")
    sp_rf.add_argument("--worker", action="store_true")
    sp_rf.set_defaults(include_nsfw=True, skip_existing=True, func=cmd_retry_failed)

    sp_browse = sub.add_parser("browse")
    sp_browse.add_argument("--url", required=True)
    sp_browse.add_argument("--limit", type=int, default=25)
    sp_browse.add_argument("--after", default="")
    sp_browse.add_argument("--sort", default="default", choices=["default", "top"])
    sp_browse.add_argument("--time-range", default="all", choices=["day", "week", "month", "year", "all"])
    sp_browse.add_argument("--no-nsfw", dest="include_nsfw", action="store_false")
    sp_browse.set_defaults(include_nsfw=True, func=cmd_browse)

    sp_nsfw = sub.add_parser("search-nsfw")
    sp_nsfw.add_argument("--query", required=True)
    sp_nsfw.add_argument("--media", default="all", choices=["all", "video", "photo"])
    sp_nsfw.add_argument("--sort", default="trending", choices=["trending", "latest", "top"])
    sp_nsfw.add_argument("--page", type=int, default=1)
    sp_nsfw.add_argument("--limit", type=int, default=24)
    sp_nsfw.set_defaults(func=cmd_search_nsfw)

    sp_stop = sub.add_parser("stop")
    sp_stop.add_argument("--out", default=DEFAULT_OUT_ROOT)
    sp_stop.set_defaults(func=cmd_stop)

    return p


def main():
    args = build_parser().parse_args()
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()
