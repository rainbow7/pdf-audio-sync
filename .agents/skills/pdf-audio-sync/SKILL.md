---
name: pdf-audio-sync
description: >-
  Align an audiobook MP3/audio file with a text-layer PDF picture book or chapter book
  to generate word-level `.sync.json` v2 timestamps, normalized word bounding boxes,
  rendered page PNGs, and an interactive point-reading web demo. Includes a bundled
  offline `faster-whisper-base.en` model and automatic prerequisite checks with friendly
  install guidance. Use this skill when the user wants to sync a PDF book with audio,
  generate `.sync.json` v2, inspect PDF text layers for picture books, or build/verify
  a point-reading (点读) reader demo.
---

# PDF Audio Sync & Point-Reading Workflow

Self-contained skill that turns any `(PDF, MP3)` pair into:
1. **`.sync.json` v2** — time-only word/sentence/page timeline (decoupled from PDF pixels).
2. **`pages_meta.json`** — normalized word bounding boxes (`rect: [x0/W, top/H, w/W, h/H]`) and sentence groups.
3. **Rendered page PNGs** — 2x images under `demo/assets/page_<N>.png` (for offline demos).
4. **Interactive Demo** — sentence/word highlight, screen point-read (click sentence → auto-pause at end), blind listening, word lookup, and manual tap calibration.

The offline `faster-whisper-base.en` model (~141 MB) is **bundled inside this skill** at `models/faster-whisper-base.en/`, so users do not need Hugging Face access.

See [schema.md](./references/schema.md) for the exact JSON specification and [troubleshooting.md](./references/troubleshooting.md) for known macOS/environment pitfalls.

## Workflow

### Step 0: Check Prerequisites (Always Run First)

Run [check_env.py](./scripts/check_env.py) before starting alignment. It checks Python >= 3.10, FFmpeg, required Python packages (`faster-whisper`, `ctranslate2`, `onnxruntime`, `numpy`, `pymupdf`), and the bundled model integrity (`config.json`, `model.bin`, `tokenizer.json`, `vocabulary.txt`):

```bash
.venv/bin/python .agents/skills/pdf-audio-sync/scripts/check_env.py
```

If `.venv` does not exist yet or any check fails, **do not guess** — relay the script's exact install hint to the user (or create `.venv` and install the listed packages with the user's permission).

### Step 1: Inspect the PDF and Audio

Before running alignment, inspect which pages contain body text so you can exclude covers, TOC, previews, blank/full-illustration pages, and trailing promo pages:

```bash
.venv/bin/python -c "
import pymupdf
doc = pymupdf.open('<PATH_TO_PDF>')
print('Total pages:', len(doc))
for i, p in enumerate(doc):
    words = p.get_text('words')
    bottom = [w[4] for w in words if w[1]/p.rect.height > 0.90]
    if i < 6 or i >= len(doc) - 5 or len(words) < 15:
        print(f'p{i+1:02d}: {len(words):3d}w | bottom={bottom} | {\" \".join(w[4] for w in words[:8])[:65]}')
"
```

If the PDF has **0 words on almost every page**, stop and tell the user it is a scanned/image-only PDF and needs OCR before alignment.

### Step 2: Run Offline Alignment & Optional Page Rendering

Run [align_sync.py](./scripts/align_sync.py). It automatically runs `check_env.py`, discovers `ffmpeg` in PATH or standard locations, and loads the bundled `models/faster-whisper-base.en/` model:

```bash
.venv/bin/python .agents/skills/pdf-audio-sync/scripts/align_sync.py \
  --pdf "<PATH_TO_PDF>" \
  --mp3 "<PATH_TO_MP3>" \
  --start-page <FIRST_BODY_PAGE> \
  --end-page <LAST_BODY_PAGE> \
  --full \
  --render-pages \
  --update-demo
```

Key flags:
- `--max-sec 360`: quick subset test on the first 6 minutes before running full audio.
- `--model <dir_or_name>`: override the bundled model (e.g. a larger Whisper model or multilingual model for non-English books).
- `--cache-dir <dir>`: where temporary WAV / ASR / silence cache JSONs are saved (default: `./tools`).
- `--reuse-asr`: reuse cached `_tmp_asr_words.json` and `_tmp_silences.json` when tuning sentence splitting, page ranges, or boundary snapping.
- `--force-asr` / `--force-render`: recompute cached ASR/silences or overwrite existing PNGs.
- `--out-sync` / `--out-meta`: customize output JSON paths (defaults: `demo/full.sync.json`, `demo/pages_meta_full.json`).

**Built-in accuracy features:**
- Em-dash tokens (e.g. `There—at`) are split into sub-tokens during `SequenceMatcher` alignment, then collapsed back to the single PDF word box.
- Standalone ellipses (`…`) are skipped during matching and linearly interpolated afterward.
- Closing quotes followed by a lowercase word (e.g. `“A monster!” said Annie.`) keep the dialogue tag attached as one natural sentence for point-reading.
- Page boundaries are gently snapped to FFmpeg `silencedetect` (`-32dB`, `0.2s`) midpoints within `±240ms`.

### Step 3: Validate the Output

Run [verify_sync.py](./scripts/verify_sync.py) to check JSON schema, monotonic timestamps, non-negative durations, and rendered PNG coverage:

```bash
.venv/bin/python .agents/skills/pdf-audio-sync/scripts/verify_sync.py \
  --sync demo/full.sync.json \
  --assets demo/assets
```

Expect:
- `bad_dur=0`, `non_mono_pages=0`, `non_mono_sents=0`, `missing_imgs=0`.
- Exact token match rate typically **> 95%** for clean English audiobooks. If much lower, verify `--start-page` / `--end-page` match the narrated text and check whether the audio has an intro/outro track.

### Step 4: Preview the Interactive Demo

Serve the workspace explicitly on `127.0.0.1` (avoids Chrome IPv4/IPv6 Range errors on large MP3s):

```bash
python3 -m http.server 8000 --bind 127.0.0.1
```

Open `http://127.0.0.1:8000/demo/` and verify:
- Sentence & word highlights track playback smoothly.
- **屏幕点读** mode: clicking any sentence plays that sentence and auto-pauses at `endMs + 60ms`.
- Page dropdown jumps cleanly across the whole book.
- Exporting `.sync.json` downloads a valid v2 file.
