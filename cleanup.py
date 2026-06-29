#!/usr/bin/env python3
"""
cleanup.py — find large video files, compress them, and group the originals
for deletion.

Workflow
--------
1. scan      Read-only. Walk a root folder, find videos >= a size threshold,
             probe each with ffprobe, and write a manifest (JSON) plus a
             human-readable table.

2. compress  Re-encode each scanned file to a smaller H.265 / 1080p copy in
             the compressed/ folder. On a *successful* compress (one that
             actually saves meaningful space), the original is MOVED into the
             to-delete/ folder, mirroring its original path. Nothing is ever
             deleted by this tool.

3. report    Summarize what's in the work folder and how much space you can
             reclaim by emptying to-delete/.

Defaults are tuned for: root=~, min-size=500MB, codec=H.265, max-height=1080p.
Requires ffmpeg + ffprobe on PATH.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, asdict
from pathlib import Path

# Containers we treat as video.
VIDEO_EXTS = {
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".wmv", ".flv", ".webm",
    ".mpg", ".mpeg", ".m2ts", ".mts", ".ts", ".3gp", ".ogv", ".vob",
}

# Default work folder lives in the home directory.
DEFAULT_WORKDIR = Path.home() / "VideoCleanup"

# ffprobe codec_name(s) that mean a file is already in a given target codec.
# Used to skip files that are already compressed to what we'd produce.
CODEC_ALIASES = {
    "libx265": {"hevc", "h265", "hvc1"},
    "libx264": {"h264", "avc1"},
}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def human(n: float) -> str:
    """Bytes -> human readable string."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def require_tools() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if shutil.which(t) is None]
    if missing:
        sys.exit(f"error: required tool(s) not found on PATH: {', '.join(missing)}\n"
                 f"Install with: brew install ffmpeg")


def probe(path: Path) -> dict:
    """Return basic media info via ffprobe. Empty dict on failure."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries",
        "format=duration,bit_rate:stream=codec_name,width,height",
        "-of", "json", str(path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        data = json.loads(out.stdout or "{}")
    except (subprocess.SubprocessError, json.JSONDecodeError):
        return {}
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    v = streams[0] if streams else {}
    return {
        "codec": v.get("codec_name"),
        "width": v.get("width"),
        "height": v.get("height"),
        "duration": _to_float(fmt.get("duration")),
        "bit_rate": _to_int(fmt.get("bit_rate")),
    }


def _to_float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _to_int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


@dataclass
class VideoFile:
    path: str
    size: int
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    bit_rate: int | None = None


# --------------------------------------------------------------------------- #
# scan
# --------------------------------------------------------------------------- #
def cmd_scan(args: argparse.Namespace) -> None:
    require_tools()
    root = Path(args.root).expanduser().resolve()
    workdir = Path(args.workdir).expanduser().resolve()
    min_bytes = int(args.min_size * 1024 * 1024)

    if not root.is_dir():
        sys.exit(f"error: root is not a directory: {root}")

    print(f"Scanning {root} for videos >= {human(min_bytes)} ...")
    print("(this can take a while on a large home folder)\n")

    found: list[VideoFile] = []
    scanned = 0
    t0 = time.time()

    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
        dp = Path(dirpath)
        # Don't descend into our own work folder or obvious junk.
        if _is_within(dp, workdir):
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not _skip_dir(dp / d)]

        for name in filenames:
            if Path(name).suffix.lower() not in VIDEO_EXTS:
                continue
            fp = dp / name
            try:
                if fp.is_symlink():
                    continue
                size = fp.stat().st_size
            except OSError:
                continue
            scanned += 1
            if size < min_bytes:
                continue
            info = probe(fp)
            found.append(VideoFile(path=str(fp), size=size, **info))
            print(f"  + {human(size):>9}  {_relabel(fp, root)}")

    found.sort(key=lambda v: v.size, reverse=True)
    workdir.mkdir(parents=True, exist_ok=True)
    manifest = workdir / "manifest.json"
    manifest.write_text(json.dumps(
        {"root": str(root), "min_bytes": min_bytes,
         "generated": time.time(), "files": [asdict(v) for v in found]},
        indent=2,
    ))

    total = sum(v.size for v in found)
    dt = time.time() - t0
    print(f"\nScanned {scanned} video files in {dt:.0f}s.")
    print(f"Found {len(found)} file(s) >= {human(min_bytes)}, "
          f"totaling {human(total)}.")
    print(f"Manifest written to: {manifest}")
    if found:
        print(f"\nNext: review the list, then run\n"
              f"    python3 {Path(__file__).name} compress\n"
              f"Add --dry-run first to preview without encoding.")


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent)
        return True
    except (ValueError, OSError):
        return False


def _skip_dir(p: Path) -> bool:
    name = p.name
    if name.startswith("."):
        return True
    # macOS / app bundles & libraries that won't hold user videos worth touching.
    return name in {
        "Library", "node_modules", ".Trash", "Photos Library.photoslibrary",
    } or name.endswith((".app", ".photoslibrary", ".framework"))


def _relabel(fp: Path, root: Path) -> str:
    try:
        return "~/" + str(fp.relative_to(root))
    except ValueError:
        return str(fp)


# --------------------------------------------------------------------------- #
# compress
# --------------------------------------------------------------------------- #
def cmd_compress(args: argparse.Namespace) -> None:
    require_tools()
    workdir = Path(args.workdir).expanduser().resolve()
    manifest = workdir / "manifest.json"
    if not manifest.exists():
        sys.exit(f"error: no manifest at {manifest}\nRun the 'scan' command first.")

    data = json.loads(manifest.read_text())
    files = data["files"]
    root = Path(data["root"])
    compressed_dir = workdir / "compressed"
    delete_dir = workdir / "to-delete"

    if not files:
        print("Manifest is empty — nothing to compress.")
        return

    print(f"{'[DRY RUN] ' if args.dry_run else ''}"
          f"Compressing {len(files)} file(s) "
          f"-> {args.codec}, max {args.max_height}p, CRF {args.crf}\n")

    results = []
    saved_total = 0
    for i, entry in enumerate(files, 1):
        src = Path(entry["path"])
        size = entry["size"]
        if not src.exists():
            print(f"[{i}/{len(files)}] SKIP (missing): {src}")
            continue

        # Mirror the source's location (relative to scan root) under both
        # the compressed/ and to-delete/ trees so names never collide.
        try:
            rel = src.relative_to(root)
        except ValueError:
            rel = Path(src.name)
        out = (compressed_dir / rel).with_suffix(".mp4")
        out.parent.mkdir(parents=True, exist_ok=True)

        print(f"[{i}/{len(files)}] {_relabel(src, root)}  ({human(size)})")

        # Already in the target codec? Re-encoding it to the same codec is
        # wasted work, so skip unless the user forces a re-compress.
        src_codec = (entry.get("codec") or "").lower()
        if not args.recompress and src_codec in CODEC_ALIASES.get(args.codec, set()):
            print(f"      already {src_codec} (target {args.codec}) — skipping")
            results.append({"src": str(src), "codec": src_codec,
                            "status": "already-codec"})
            continue

        if out.exists() and out.stat().st_size > 0:
            print(f"      already compressed -> {out.name}, skipping encode")
            results.append({"src": str(src), "out": str(out),
                            "status": "exists"})
            continue

        if args.dry_run:
            print(f"      would encode -> {out}")
            continue

        ok, new_size = _encode(src, out, args)
        if not ok:
            print(f"      FAILED to encode — original left untouched")
            results.append({"src": str(src), "status": "failed"})
            continue

        savings = size - new_size
        ratio = savings / size if size else 0
        if ratio < args.min_savings:
            print(f"      only {ratio*100:.0f}% smaller "
                  f"({human(new_size)}) — below {args.min_savings*100:.0f}% "
                  f"threshold; discarding compressed copy, keeping original")
            out.unlink(missing_ok=True)
            results.append({"src": str(src), "status": "kept",
                            "new_size": new_size})
            continue

        # Worthwhile: keep compressed copy, move original to review pile.
        dest = delete_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        saved_total += savings
        print(f"      OK  {human(size)} -> {human(new_size)} "
              f"(saved {human(savings)}, {ratio*100:.0f}%)")
        print(f"      original moved to: {dest}")
        results.append({"src": str(src), "out": str(out),
                        "moved_to": str(dest), "status": "compressed",
                        "old_size": size, "new_size": new_size})

    (workdir / "results.json").write_text(json.dumps(results, indent=2))
    print(f"\n{'[DRY RUN] no files changed.' if args.dry_run else ''}")
    if not args.dry_run:
        moved = [r for r in results if r["status"] == "compressed"]
        print(f"Compressed {len(moved)} file(s). "
              f"Reclaimable after deletion: ~{human(saved_total)}.")
        print(f"Originals grouped in: {delete_dir}")
        print(f"Review them, then delete when satisfied:\n"
              f"    open '{delete_dir}'        # eyeball the pile\n"
              f"    rm -rf '{delete_dir}'      # delete them all")


def _encode(src: Path, out: Path, args: argparse.Namespace) -> tuple[bool, int]:
    """Encode src -> out. Returns (success, new_size_bytes)."""
    # Keep the real extension last so ffmpeg can infer the muxer (foo.part.mp4).
    part = out.with_name(out.stem + ".part" + out.suffix)
    vf = f"scale=-2:'min({args.max_height},ih)'"
    if args.codec == "libx265":
        vtag = ["-tag:v", "hvc1"]
    else:
        vtag = []
    cmd = [
        "ffmpeg", "-y", "-nostdin", "-loglevel", "warning", "-stats",
        "-i", str(src),
        "-map_metadata", "0",
        "-c:v", args.codec, "-crf", str(args.crf), "-preset", args.preset,
        *vtag,
        "-vf", vf,
        "-c:a", "aac", "-b:a", f"{args.audio_kbps}k",
        "-movflags", "+faststart",
        str(part),
    ]
    try:
        proc = subprocess.run(cmd)
    except KeyboardInterrupt:
        part.unlink(missing_ok=True)
        raise
    if proc.returncode != 0 or not part.exists():
        part.unlink(missing_ok=True)
        return False, 0
    new_size = part.stat().st_size
    part.replace(out)
    return True, new_size


# --------------------------------------------------------------------------- #
# replace
# --------------------------------------------------------------------------- #
def cmd_replace(args: argparse.Namespace) -> None:
    """Move the compressed copies into the original files' locations."""
    workdir = Path(args.workdir).expanduser().resolve()
    results_path = workdir / "results.json"
    if not results_path.exists():
        sys.exit(f"error: no results at {results_path}\n"
                 f"Run the 'compress' command first.")

    results = json.loads(results_path.read_text())
    # Only entries we actually compressed have both a compressed copy in
    # compressed/ and a vacated original location to move it back into.
    targets = [r for r in results if r.get("status") == "compressed"]
    if not targets:
        print("No compressed files to move into place.")
        return

    print(f"{'[DRY RUN] ' if args.dry_run else ''}"
          f"Moving {len(targets)} compressed file(s) into their original "
          f"locations\n")

    moved = 0
    for r in targets:
        out = Path(r["out"])
        # The compressed copy is always .mp4; place it where the original was,
        # keeping the original folder but adopting the new container suffix.
        dest = Path(r["src"]).with_suffix(out.suffix)
        if not out.exists():
            print(f"  SKIP (compressed copy missing): {out}")
            continue
        if dest.exists():
            print(f"  SKIP (something already at destination): {dest}")
            continue
        print(f"  {out.name} -> {dest}")
        if args.dry_run:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(out), str(dest))
        moved += 1

    if args.dry_run:
        print("\n[DRY RUN] no files changed.")
    else:
        print(f"\nMoved {moved} compressed file(s) into place.")
        print(f"The originals are still grouped in: {workdir / 'to-delete'}")
        print(f"Delete them when satisfied:\n"
              f"    rm -rf '{workdir / 'to-delete'}'")


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #
def cmd_report(args: argparse.Namespace) -> None:
    workdir = Path(args.workdir).expanduser().resolve()
    delete_dir = workdir / "to-delete"
    compressed_dir = workdir / "compressed"

    def tree_size(p: Path) -> int:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) \
            if p.exists() else 0

    print(f"Work folder: {workdir}")
    print(f"  compressed/ : {human(tree_size(compressed_dir))}")
    print(f"  to-delete/  : {human(tree_size(delete_dir))}  "
          f"<- delete this folder to reclaim the space")
    if delete_dir.exists():
        print(f"\nTo delete the grouped originals:\n    rm -rf '{delete_dir}'")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Find, compress, and group large video files for deletion.")
    p.add_argument("--workdir", default=str(DEFAULT_WORKDIR),
                   help=f"working folder (default: {DEFAULT_WORKDIR})")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="find large videos (read-only)")
    s.add_argument("--root", default=str(Path.home()),
                   help="folder to scan (default: home)")
    s.add_argument("--min-size", type=float, default=500,
                   help="size threshold in MB (default: 500)")
    s.set_defaults(func=cmd_scan)

    c = sub.add_parser("compress", help="compress scanned files, group originals")
    c.add_argument("--dry-run", action="store_true",
                   help="show the plan without encoding or moving anything")
    c.add_argument("--codec", default="libx265",
                   choices=["libx265", "libx264"], help="video codec")
    c.add_argument("--recompress", action="store_true",
                   help="re-encode even files already in the target codec "
                        "(by default such files are skipped)")
    c.add_argument("--crf", type=int, default=28,
                   help="quality (lower=better/larger; 28 default for x265)")
    c.add_argument("--preset", default="medium", help="ffmpeg preset")
    c.add_argument("--max-height", type=int, default=1080,
                   help="downscale taller videos to this height (default 1080)")
    c.add_argument("--audio-kbps", type=int, default=128, help="audio bitrate")
    c.add_argument("--min-savings", type=float, default=0.15,
                   help="discard compressed copy if it saves less than this "
                        "fraction (default 0.15 = 15%%)")
    c.set_defaults(func=cmd_compress)

    rp = sub.add_parser("replace",
                        help="move compressed copies into the originals' locations")
    rp.add_argument("--dry-run", action="store_true",
                    help="show the plan without moving anything")
    rp.set_defaults(func=cmd_replace)

    r = sub.add_parser("report", help="summarize the work folder / space")
    r.set_defaults(func=cmd_report)
    return p


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
