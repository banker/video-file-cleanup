# Video File Cleanup

Find large video files under your home folder, compress them to a reasonable
size, and group the originals into one folder so you can review and delete them.

Requires `ffmpeg` + `ffprobe` (`brew install ffmpeg`).

## Usage

```bash
# 1. Find large videos (read-only). Writes ~/VideoCleanup/manifest.json
python3 cleanup.py scan

# 2. Preview what would be compressed — encodes/moves nothing
python3 cleanup.py compress --dry-run

# 3. Actually compress. Compressed copies go to ~/VideoCleanup/compressed/.
#    Each original that shrinks meaningfully is MOVED to ~/VideoCleanup/to-delete/
python3 cleanup.py compress

# 4. See how much space you'll reclaim
python3 cleanup.py report

# 5. (Optional) Move the compressed copies into the originals' locations
python3 cleanup.py replace --dry-run   # preview the moves
python3 cleanup.py replace             # do it

# 6. When happy, delete the grouped originals yourself
open ~/VideoCleanup/to-delete      # eyeball them first
rm -rf ~/VideoCleanup/to-delete    # then delete
```

## What it does

- **scan** walks `~` (skips `Library/`, hidden dirs, app bundles, Photos
  library, `node_modules`, and the work folder), finds videos ≥ 500 MB, and
  records size/codec/resolution/duration in a manifest.
- **compress** re-encodes each file to H.265, capped at 1080p, audio AAC 128k.
  - Writes to a `.part.mp4` temp file and renames on success, so an interrupted
    run never leaves a corrupt output in place.
  - If a file saves less than 15% (already efficiently encoded), the compressed
    copy is discarded and the original is left untouched — no quality lost for
    no gain.
  - Files already in the target codec (e.g. an H.265 source when targeting
    H.265) are skipped, since re-encoding them is wasted work. Pass
    `--recompress` to force them through anyway.
  - Only on a worthwhile compress is the original **moved** to `to-delete/`.
- **replace** moves each compressed copy out of `compressed/` and into its
  original file's location (as a `.mp4`). The originals stay in `to-delete/`
  for you to delete. Use `--dry-run` to preview.
- The tool **never deletes anything.** Deletion is always your manual final step.

## Common tweaks

```bash
python3 cleanup.py scan --root ~/Movies --min-size 1000   # only ~/Movies, ≥ 1 GB
python3 cleanup.py compress --crf 26                       # higher quality, larger
python3 cleanup.py compress --max-height 720              # smaller, 720p cap
python3 cleanup.py compress --codec libx264               # max compatibility
```

Lower `--crf` = better quality + bigger files; higher = smaller + lower quality.
28 is a good default for H.265.

## License

[MIT](LICENSE)
