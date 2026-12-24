# Troubleshooting & Known Pitfalls

## Environment (macOS arm64)

1. **pip 26 Keychain SSL error (`OSStatus -26276`)**: Use the pip bundled inside a Python 3.12 venv (e.g. `.venv/bin/pip`) rather than a globally upgraded pip 26.
2. **Hugging Face download drops (`UNEXPECTED_EOF_WHILE_READING`)**: Download `faster-whisper-base.en` manually into `models/faster-whisper-base.en/` (`config.json`, `model.bin`, `tokenizer.json`, `vocabulary.txt`) and run fully offline.
3. **Corrupted `tokenizer.json`**: Check with `python -c "import json; json.load(open('models/faster-whisper-base.en/tokenizer.json'))"`. Terminal escape sequences (e.g. `\x1b[O`) have appeared during manual copy/download.
4. **`av 19.1.0` incompatibility with `faster-whisper`**: `faster_whisper.audio.decode_audio` calls `av.open(..., metadata_errors="ignore")` which fails on `av >= 19`. `align_sync.py` bypasses this by decoding MP3 to 16 kHz mono WAV via FFmpeg and loading it with stdlib `wave` + `numpy` as `float32`.

## Alignment Quality

- **Low exact match rate (< 90%)**:
  - Verify `--start-page` and `--end-page` exclude non-narrated front/back matter (cover, TOC, series previews).
  - Check whether the audiobook skips or adds chapter titles/intros (small gaps of 2–8s are normal and handled by `SequenceMatcher`).
- **Em-dash or hyphen mismatches**: `split_align_tokens()` splits on `—` / `–` and strips `-` for matching.
- **Full-page illustrations with only a page number**: Automatically skipped when `top / H > 0.90` and token is digits only.

## Browser Demo

- **`audio.currentTime` ignored on startup**: Seek only inside the `loadedmetadata` event callback, and guard initial `requestAnimationFrame` ticks with `!didInitialSeek`.
- **Highlight flicker in pauses**: Keep short grace windows when locating active sentence (`1200ms`) and word (`350ms`).
- **Stale `demo_data.js` cache**: Bump the `?v=N` query parameter in `demo/index.html` after regenerating `demo_data.js`.
- **Chrome `CLOSED` errors on large MP3 Range requests**: Bind Python's static server explicitly to IPv4 loopback:
  ```bash
  /opt/homebrew/bin/python3.12 -m http.server 8000 --bind 127.0.0.1
  ```
