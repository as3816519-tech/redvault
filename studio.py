#!/usr/bin/env python3
"""
RedVault Media Studio & Vault Utilities (stdlib Python + ffmpeg).
Every transformation creates a NEW copy with a clean suffix and leaves the original untouched.
All file operations are restricted to the target vault root directory.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

DEFAULT_OUT_ROOT = "/sdcard/Download/RedditVideos"
VIDEO_EXTS = (".mp4", ".m4v", ".webm", ".mov", ".mkv")
GIF_EXTS = (".gif",)
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
MEDIA_EXTS = VIDEO_EXTS + GIF_EXTS + IMAGE_EXTS
FONT_CANDIDATES = (
    "/system/fonts/Roboto-Bold.ttf",
    "/system/fonts/DroidSans-Bold.ttf",
    "/system/fonts/DroidSans.ttf",
)


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def find_ffmpeg():
    found = shutil.which("ffmpeg")
    if found:
        return found
    for c in (
        os.path.join(os.path.dirname(sys.executable or ""), "ffmpeg"),
        os.path.expanduser("~/.local/bin/ffmpeg"),
    ):
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def find_font():
    for f in FONT_CANDIDATES:
        if os.path.isfile(f):
            return f
    return None


def ensure_inside_root(path, root=DEFAULT_OUT_ROOT):
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(path)
    if real_path != real_root and not real_path.startswith(real_root + os.sep):
        return None
    return real_path


def unique_out_path(src_path, suffix, new_ext=None):
    directory = os.path.dirname(src_path)
    stem, ext = os.path.splitext(os.path.basename(src_path))
    target_ext = new_ext if new_ext is not None else ext
    candidate = os.path.join(directory, f"{stem}{suffix}{target_ext}")
    i = 2
    while os.path.exists(candidate):
        candidate = os.path.join(directory, f"{stem}{suffix}_{i}{target_ext}")
        i += 1
    return candidate


def escape_drawtext(text):
    # Escape special ffmpeg drawtext characters safely
    s = str(text or "").strip()[:48]
    s = s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
    return s


def run_ffmpeg(cmd, timeout=180):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "ffmpeg failed").strip().splitlines()
        return False, " | ".join(err[-3:])[:260]
    return True, ""


def cmd_strip_meta(args):
    ff = find_ffmpeg()
    if not ff:
        emit({"ok": False, "error": "ffmpeg is not installed."})
        return 1
    src = ensure_inside_root(args.path, args.root)
    if not src or not os.path.isfile(src):
        emit({"ok": False, "error": "Source file not found inside vault."})
        return 1
    ext = os.path.splitext(src)[1].lower()
    out = unique_out_path(src, "_clean", ext)
    if ext in VIDEO_EXTS:
        cmd = [ff, "-y", "-i", src, "-map_metadata", "-1", "-c", "copy", "-movflags", "+faststart", out]
    elif ext in (".jpg", ".jpeg"):
        cmd = [ff, "-y", "-i", src, "-map_metadata", "-1", "-q:v", "2", out]
    else:
        cmd = [ff, "-y", "-i", src, "-map_metadata", "-1", out]
    ok, err = run_ffmpeg(cmd)
    if not ok:
        emit({"ok": False, "error": err})
        return 1
    emit({"ok": True, "out_path": out, "name": os.path.basename(out), "size": os.path.getsize(out)})
    return 0


def cmd_watermark(args):
    ff = find_ffmpeg()
    if not ff:
        emit({"ok": False, "error": "ffmpeg is not installed."})
        return 1
    src = ensure_inside_root(args.path, args.root)
    if not src or not os.path.isfile(src):
        emit({"ok": False, "error": "Source file not found inside vault."})
        return 1
    text = (args.text or "").strip()
    if not text:
        emit({"ok": False, "error": "Enter a watermark handle (e.g. @yourname)."})
        return 1
    font = find_font()
    font_opt = f":fontfile='{font}'" if font else ""
    escaped = escape_drawtext(text)
    vf = (
        f"drawtext=text='{escaped}'{font_opt}:fontsize=max(18\\,h/26):"
        f"fontcolor=white@0.88:box=1:boxcolor=black@0.42:boxborderw=8:"
        f"x=w-tw-max(16\\,w/40):y=h-th-max(16\\,h/40)"
    )
    ext = os.path.splitext(src)[1].lower()
    if ext in GIF_EXTS:
        out = unique_out_path(src, "_wm", ".mp4")
        cmd = [
            ff, "-y", "-i", src,
            "-vf", f"scale=trunc(iw/2)*2:trunc(ih/2)*2,{vf}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-crf", "23",
            out,
        ]
    elif ext in VIDEO_EXTS:
        out = unique_out_path(src, "_wm", ".mp4")
        cmd = [
            ff, "-y", "-i", src,
            "-vf", vf,
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", "-crf", "22",
            out,
        ]
    else:
        out = unique_out_path(src, "_wm", ext if ext in (".jpg", ".jpeg", ".png", ".webp") else ".jpg")
        cmd = [ff, "-y", "-i", src, "-vf", vf, "-q:v", "2", out] if ext in (".jpg", ".jpeg") else [ff, "-y", "-i", src, "-vf", vf, out]
    ok, err = run_ffmpeg(cmd, timeout=240)
    if not ok:
        emit({"ok": False, "error": err})
        return 1
    emit({"ok": True, "out_path": out, "name": os.path.basename(out), "size": os.path.getsize(out)})
    return 0


def cmd_blur_teaser(args):
    ff = find_ffmpeg()
    if not ff:
        emit({"ok": False, "error": "ffmpeg is not installed."})
        return 1
    src = ensure_inside_root(args.path, args.root)
    if not src or not os.path.isfile(src):
        emit({"ok": False, "error": "Source file not found inside vault."})
        return 1
    sigma = max(8, min(48, int(args.strength or 22)))
    ext = os.path.splitext(src)[1].lower()
    if ext in GIF_EXTS or ext in VIDEO_EXTS:
        out = unique_out_path(src, "_sfw_blur", ".mp4")
        vf = f"scale=trunc(iw/2)*2:trunc(ih/2)*2,gblur=sigma={sigma}"
        cmd = [
            ff, "-y", "-i", src, "-t", "10",
            "-vf", vf,
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac" if ext in VIDEO_EXTS else "copy",
            "-movflags", "+faststart", "-crf", "26",
            out,
        ]
        if ext in GIF_EXTS:
            cmd = [
                ff, "-y", "-i", src, "-t", "10",
                "-vf", vf,
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-crf", "26",
                out,
            ]
    else:
        out = unique_out_path(src, "_sfw_blur", ".jpg")
        cmd = [ff, "-y", "-i", src, "-vf", f"gblur=sigma={sigma}", "-q:v", "3", out]
    ok, err = run_ffmpeg(cmd, timeout=180)
    if not ok:
        emit({"ok": False, "error": err})
        return 1
    emit({"ok": True, "out_path": out, "name": os.path.basename(out), "size": os.path.getsize(out)})
    return 0


def cmd_to_mp4(args):
    ff = find_ffmpeg()
    if not ff:
        emit({"ok": False, "error": "ffmpeg is not installed."})
        return 1
    src = ensure_inside_root(args.path, args.root)
    if not src or not os.path.isfile(src):
        emit({"ok": False, "error": "Source file not found inside vault."})
        return 1
    out = unique_out_path(src, "_clip", ".mp4")
    cmd = [
        ff, "-y", "-i", src,
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-crf", "24",
        out,
    ]
    ok, err = run_ffmpeg(cmd, timeout=240)
    if not ok:
        emit({"ok": False, "error": err})
        return 1
    orig_sz = os.path.getsize(src)
    new_sz = os.path.getsize(out)
    emit({"ok": True, "out_path": out, "name": os.path.basename(out), "size": new_sz, "orig_size": orig_sz})
    return 0


def cmd_cover(args):
    ff = find_ffmpeg()
    if not ff:
        emit({"ok": False, "error": "ffmpeg is not installed."})
        return 1
    src = ensure_inside_root(args.path, args.root)
    if not src or not os.path.isfile(src):
        emit({"ok": False, "error": "Source file not found inside vault."})
        return 1
    out = unique_out_path(src, "_cover", ".jpg")
    sec = max(0.0, float(args.at or 0.5))
    cmd = [ff, "-y", "-ss", str(sec), "-i", src, "-frames:v", "1", "-q:v", "2", out]
    ok, err = run_ffmpeg(cmd, timeout=60)
    if not ok or not os.path.isfile(out):
        cmd2 = [ff, "-y", "-i", src, "-frames:v", "1", "-q:v", "2", out]
        ok, err = run_ffmpeg(cmd2, timeout=60)
    if not ok:
        emit({"ok": False, "error": err})
        return 1
    emit({"ok": True, "out_path": out, "name": os.path.basename(out), "size": os.path.getsize(out)})
    return 0


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def cmd_find_dupes(args):
    folder = ensure_inside_root(args.folder, args.root)
    if not folder or not os.path.isdir(folder):
        emit({"ok": False, "error": "Folder not found inside vault."})
        return 1
    by_size = {}
    for name in sorted(os.listdir(folder)):
        if name.startswith("."):
            continue
        p = os.path.join(folder, name)
        if os.path.isfile(p) and os.path.splitext(name)[1].lower() in MEDIA_EXTS:
            sz = os.path.getsize(p)
            by_size.setdefault(sz, []).append(p)
    groups = []
    reclaim = 0
    for sz, paths in by_size.items():
        if len(paths) < 2:
            continue
        by_hash = {}
        for p in paths:
            dig = sha256_file(p)
            by_hash.setdefault(dig, []).append(p)
        for dig, dups in by_hash.items():
            if len(dups) > 1:
                dups_sorted = sorted(dups)
                keep = dups_sorted[0]
                remove = dups_sorted[1:]
                reclaim += sz * len(remove)
                groups.append({
                    "hash": dig[:12],
                    "size": sz,
                    "keep": keep,
                    "remove": remove,
                })
    if args.delete and groups:
        removed = 0
        for g in groups:
            for p in g["remove"]:
                safe = ensure_inside_root(p, args.root)
                if safe and os.path.isfile(safe):
                    os.remove(safe)
                    removed += 1
        emit({"ok": True, "deleted": removed, "reclaimed_bytes": reclaim, "groups": len(groups)})
        return 0
    emit({
        "ok": True,
        "groups": groups,
        "duplicate_files": sum(len(g["remove"]) for g in groups),
        "reclaimable_bytes": reclaim,
    })
    return 0


def cmd_export_csv(args):
    folder = ensure_inside_root(args.folder, args.root)
    if not folder or not os.path.isdir(folder):
        emit({"ok": False, "error": "Folder not found inside vault."})
        return 1
    out_csv = os.path.join(folder, "export.csv")
    rows = []
    for name in sorted(os.listdir(folder)):
        if name.startswith("."):
            continue
        p = os.path.join(folder, name)
        if not os.path.isfile(p):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext not in MEDIA_EXTS:
            continue
        stem = os.path.splitext(name)[0]
        meta_path = os.path.join(folder, f"{stem}.meta.json")
        meta = {}
        if os.path.isfile(meta_path):
            try:
                meta = json.load(open(meta_path, encoding="utf-8"))
            except Exception:
                meta = {}
        rows.append({
            "filename": name,
            "ext": ext.lstrip("."),
            "size_bytes": os.path.getsize(p),
            "post_id": meta.get("post_id", ""),
            "title": meta.get("title", ""),
            "date": meta.get("date", ""),
            "nsfw": meta.get("nsfw", ""),
            "source": meta.get("source", ""),
            "post_url": meta.get("post_url", ""),
        })
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["filename", "ext", "size_bytes", "post_id", "title", "date", "nsfw", "source", "post_url"])
        w.writeheader()
        w.writerows(rows)
    emit({"ok": True, "csv_path": out_csv, "rows": len(rows)})
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="redvault-studio")
    p.add_argument("--root", default=DEFAULT_OUT_ROOT)
    sub = p.add_subparsers(dest="cmd", required=True)

    s1 = sub.add_parser("strip-meta")
    s1.add_argument("--path", required=True)
    s1.set_defaults(func=cmd_strip_meta)

    s2 = sub.add_parser("watermark")
    s2.add_argument("--path", required=True)
    s2.add_argument("--text", required=True)
    s2.set_defaults(func=cmd_watermark)

    s3 = sub.add_parser("blur-teaser")
    s3.add_argument("--path", required=True)
    s3.add_argument("--strength", type=int, default=22)
    s3.set_defaults(func=cmd_blur_teaser)

    s4 = sub.add_parser("to-mp4")
    s4.add_argument("--path", required=True)
    s4.set_defaults(func=cmd_to_mp4)

    s5 = sub.add_parser("cover")
    s5.add_argument("--path", required=True)
    s5.add_argument("--at", type=float, default=0.5)
    s5.set_defaults(func=cmd_cover)

    s6 = sub.add_parser("find-dupes")
    s6.add_argument("--folder", required=True)
    s6.add_argument("--delete", action="store_true")
    s6.set_defaults(func=cmd_find_dupes)

    s7 = sub.add_parser("export-csv")
    s7.add_argument("--folder", required=True)
    s7.set_defaults(func=cmd_export_csv)

    return p


def main():
    args = build_parser().parse_args()
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()
