#!/usr/bin/env python3
"""
Extract text layer & normalized word coordinates from a PDF, run (or reuse cached)
local faster-whisper word-level ASR on the audiobook MP3, align monotonically to
produce a standard `.sync.json` v2, and optionally render page PNGs & update
`demo/demo_data.js`.

Examples:
  # Full book (p5-p63) using local models/faster-whisper-base.en and caching ASR:
  .venv/bin/python tools/align_sync.py --full --render-pages

  # Re-run alignment using cached ASR without transcribing again:
  .venv/bin/python tools/align_sync.py --full --reuse-asr

  # Quick subset test (e.g. p5-p9, first 360s):
  .venv/bin/python tools/align_sync.py --start-page 5 --end-page 9 --max-sec 360
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import wave
from difflib import SequenceMatcher
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from check_env import check_environment  # noqa: E402

ROOT = Path.cwd()
BUNDLED_MODEL_DIR = SKILL_DIR / "models" / "faster-whisper-base.en"
WORKSPACE_MODEL_DIR = ROOT / "models" / "faster-whisper-base.en"

DEMO_DIR = ROOT / "demo"
DEMO_DATA_JS = DEMO_DIR / "demo_data.js"
FULL_SYNC_JSON = DEMO_DIR / "full.sync.json"
FULL_META_JSON = DEMO_DIR / "pages_meta_full.json"

FFMPEG_BIN = "ffmpeg"  # overwritten after check_environment()
ASR_CACHE_JSON = ROOT / "tools" / "_tmp_asr_words.json"
SILENCE_CACHE_JSON = ROOT / "tools" / "_tmp_silences.json"

ABBREVS = {"mr.", "mrs.", "ms.", "dr.", "st.", "jr.", "sr.", "vs.", "p.", "pp.", "etc."}


def norm_word(w: str) -> str:
    w = w.lower().replace("’", "'").replace("‘", "'").replace("“", "").replace("”", "")
    w = w.replace("—", " ").replace("–", " ").replace("-", "")
    return re.sub(r"[^a-z0-9]", "", w)


def split_align_tokens(w: str) -> list[str]:
    """Split em-dash/en-dash joined words into individual alignment tokens."""
    cleaned = w.lower().replace("’", "'").replace("‘", "'").replace("“", "").replace("”", "")
    parts = re.split(r"[—–]+", cleaned)
    tokens = []
    for p in parts:
        p = p.replace("-", "")
        t = re.sub(r"[^a-z0-9]", "", p)
        if t:
            tokens.append(t)
    return tokens


def build_sentences(words: list[dict]) -> list[dict]:
    """Group PDF words into natural sentences for highlighting & point-reading."""
    sentences: list[dict] = []
    cur_indices: list[int] = []
    n = len(words)

    for i, w in enumerate(words):
        cur_indices.append(i)
        text = w["text"]
        bare = text.rstrip("”’\"')]")
        low_bare = bare.lower()

        is_end_punct = bool(re.search(r"[.!?]$", bare))
        is_ellipsis = text in ("…", "...") or bare.endswith("…") or bare.endswith("...")
        is_abbrev = low_bare in ABBREVS

        should_split = False
        if is_end_punct and not is_abbrev and not is_ellipsis:
            if i == n - 1:
                should_split = True
            else:
                next_text = words[i + 1]["text"].lstrip("“‘\"'([")
                # Keep dialogue attribution tags (e.g. '“A monster!” said Annie.') attached
                # when a closing quote is followed by a lowercase word.
                has_closing_quote = text.endswith(("”", '"', "’", "'"))
                if has_closing_quote and next_text and next_text[0].islower():
                    should_split = False
                else:
                    should_split = True

        if should_split and cur_indices:
            sentences.append({
                "text": " ".join(words[idx]["text"] for idx in cur_indices),
                "wordIndices": cur_indices,
            })
            cur_indices = []

    if cur_indices:
        sentences.append({
            "text": " ".join(words[idx]["text"] for idx in cur_indices),
            "wordIndices": cur_indices,
        })
    return sentences


def extract_pdf_pages(
    pdf_path: Path,
    start_page: int,
    end_page: int,
    footer_y: float = 0.90,
) -> list[dict]:
    """Extract normalized word rects and sentences directly from the PDF text layer."""
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    total = len(doc)
    start_p = max(1, start_page)
    end_p = min(total, end_page)

    pages_meta: list[dict] = []
    for p_idx in range(start_p, end_p + 1):
        page = doc[p_idx - 1]
        W = float(page.rect.width)
        H = float(page.rect.height)
        raw_words = page.get_text("words", sort=True)
        # Keep natural reading order: block_no, line_no, word_no (PyMuPDF sort=False)
        raw_words = page.get_text("words")
        raw_words.sort(key=lambda r: (r[5], r[6], r[7]))

        words: list[dict] = []
        for x0, y0, x1, y1, text, *_ in raw_words:
            t = text.strip()
            if not t:
                continue
            top_norm = y0 / H
            # Skip bottom page numbers
            if top_norm > footer_y and t.isdigit():
                continue
            words.append({
                "text": t,
                "norm": norm_word(t),
                "rect": [
                    round(x0 / W, 5),
                    round(y0 / H, 5),
                    round((x1 - x0) / W, 5),
                    round((y1 - y0) / H, 5),
                ],
            })

        if not words:
            continue

        sentences = build_sentences(words)
        pages_meta.append({
            "index": p_idx,
            "width": round(W, 2),
            "height": round(H, 2),
            "image": f"assets/page_{p_idx}.png",
            "words": words,
            "sentences": sentences,
        })

    doc.close()
    return pages_meta


def render_pdf_pages(
    pdf_path: Path,
    page_indices: list[int],
    assets_dir: Path,
    scale: float = 2.0,
    force: bool = False,
) -> int:
    """Render selected PDF pages to PNG files under assets_dir."""
    import pymupdf

    assets_dir.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(str(pdf_path))
    mat = pymupdf.Matrix(scale, scale)
    rendered = 0
    for p_idx in page_indices:
        out_path = assets_dir / f"page_{p_idx}.png"
        if out_path.exists() and not force:
            continue
        pix = doc[p_idx - 1].get_pixmap(matrix=mat, alpha=False)
        pix.save(str(out_path))
        rendered += 1
    doc.close()
    return rendered


def slice_audio_wav(mp3_path: Path, out_wav: Path, max_sec: float | None):
    cmd = [FFMPEG_BIN, "-y", "-i", str(mp3_path)]
    if max_sec:
        cmd += ["-t", str(max_sec)]
    cmd += ["-ac", "1", "-ar", "16000", str(out_wav)]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def detect_silences(audio_path: Path, noise_db: int = -32, min_dur: float = 0.2) -> list[tuple[int, int]]:
    cmd = [
        FFMPEG_BIN, "-i", str(audio_path),
        "-af", f"silencedetect=noise={noise_db}dB:d={min_dur}",
        "-f", "null", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    silences: list[tuple[int, int]] = []
    cur_start: int | None = None
    for line in res.stderr.splitlines():
        m_s = re.search(r"silence_start:\s*([0-9.]+)", line)
        m_e = re.search(r"silence_end:\s*([0-9.]+)", line)
        if m_s:
            cur_start = int(float(m_s.group(1)) * 1000)
        elif m_e and cur_start is not None:
            end_ms = int(float(m_e.group(1)) * 1000)
            silences.append((cur_start, end_ms))
            cur_start = None
    return silences


def snap_to_silence(ms: int, silences: list[tuple[int, int]], window_ms: int = 240) -> int:
    best = ms
    best_dist = window_ms + 1
    for s_start, s_end in silences:
        if s_start - window_ms <= ms <= s_end + window_ms:
            mid = (s_start + s_end) // 2
            dist = abs(ms - mid)
            if dist < best_dist:
                best_dist = dist
                best = mid
    return best


def load_wav_float32(wav_path: Path):
    import numpy as np
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getnchannels() == 1, "Expected mono WAV"
        assert wf.getframerate() == 16000, "Expected 16kHz WAV"
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe_words(wav_path: Path, model_path: str) -> list[dict]:
    from faster_whisper import WhisperModel

    t0 = time.time()
    print(f"Loading faster-whisper model '{model_path}' (CPU int8)...", flush=True)
    model = WhisperModel(model_path, device="cpu", compute_type="int8")
    audio_np = load_wav_float32(wav_path)
    duration_sec = len(audio_np) / 16000.0
    print(f"Audio length: {duration_sec:.1f}s ({duration_sec/60:.1f} min). Transcribing...", flush=True)

    segments, info = model.transcribe(
        audio_np,
        language="en",
        word_timestamps=True,
        vad_filter=False,
    )
    print(f"Detected language: {info.language}, duration: {info.duration:.1f}s", flush=True)
    words: list[dict] = []
    last_log = 0.0
    for seg in segments:
        if seg.end - last_log >= 180.0:
            pct = (seg.end / max(1.0, info.duration)) * 100
            elapsed = time.time() - t0
            print(f"  progress: {seg.end/60:5.1f} / {info.duration/60:.1f} min ({pct:5.1f}%) | words={len(words)} | elapsed={elapsed:.0f}s", flush=True)
            last_log = seg.end
        if not seg.words:
            continue
        for w in seg.words:
            token = w.word.strip()
            parts = split_align_tokens(token)
            if not parts:
                continue
            s_ms = int(round(w.start * 1000))
            e_ms = int(round(w.end * 1000))
            if len(parts) == 1:
                words.append({"word": token, "norm": parts[0], "startMs": s_ms, "endMs": e_ms})
            else:
                dur = max(1, e_ms - s_ms)
                for k, pt in enumerate(parts):
                    ps = s_ms + int(dur * k / len(parts))
                    pe = s_ms + int(dur * (k + 1) / len(parts))
                    words.append({"word": pt, "norm": pt, "startMs": ps, "endMs": max(ps + 20, pe)})

    print(f"Transcribed {len(words)} tokens in {time.time() - t0:.1f}s.", flush=True)
    return words


def align_pdf_to_asr(pages_meta: list[dict], asr_words: list[dict]) -> dict:
    """Monotonic sequence alignment from PDF words -> ASR word timestamps."""
    # Expand PDF words (e.g. "There—at") into alignable sub-tokens
    align_tokens: list[dict] = []
    pdf_word_token_ranges: list[tuple[int, int]] = []  # per PDF word across all pages
    flat_words: list[tuple[int, int, str]] = []

    for p in pages_meta:
        for wi, w in enumerate(p["words"]):
            flat_words.append((p["index"], wi, w["text"]))
            parts = split_align_tokens(w["text"])
            start_i = len(align_tokens)
            for pt in parts:
                align_tokens.append({"norm": pt})
            end_i = len(align_tokens)
            pdf_word_token_ranges.append((start_i, end_i))

    pdf_norms = [x["norm"] for x in align_tokens]
    asr_norms = [x["norm"] for x in asr_words]

    sm = SequenceMatcher(a=pdf_norms, b=asr_norms, autojunk=False)
    mapped_tok: list[tuple[int, int] | None] = [None] * len(align_tokens)
    matched_count = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                mapped_tok[i1 + k] = (asr_words[j1 + k]["startMs"], asr_words[j1 + k]["endMs"])
                matched_count += 1
        elif tag == "replace" and (j2 - j1) > 0:
            span_start = asr_words[j1]["startMs"]
            span_end = asr_words[j2 - 1]["endMs"]
            n_pdf = i2 - i1
            dur = max(1, span_end - span_start)
            for k in range(n_pdf):
                s = span_start + int(dur * k / n_pdf)
                e = span_start + int(dur * (k + 1) / n_pdf)
                mapped_tok[i1 + k] = (s, max(s + 40, e))

    pct = matched_count / max(1, len(align_tokens)) * 100
    print(f"Exact token matches: {matched_count}/{len(align_tokens)} ({pct:.1f}%)")

    # Fill any gaps in mapped_tok by linear interpolation
    last_known = -1
    for i in range(len(mapped_tok)):
        if mapped_tok[i] is not None:
            last_known = i
            continue
        nxt = None
        for j in range(i + 1, len(mapped_tok)):
            if mapped_tok[j] is not None:
                nxt = j
                break
        if last_known >= 0 and nxt is not None:
            t0 = mapped_tok[last_known][1]
            t1 = mapped_tok[nxt][0]
            gap_n = nxt - last_known
            pos = i - last_known
            s = t0 + int((t1 - t0) * (pos - 1) / gap_n)
            e = t0 + int((t1 - t0) * pos / gap_n)
            mapped_tok[i] = (s, max(s + 40, e))
        elif last_known >= 0:
            t0 = mapped_tok[last_known][1]
            mapped_tok[i] = (t0 + 40, t0 + 280)
        elif nxt is not None:
            t1 = mapped_tok[nxt][0]
            mapped_tok[i] = (max(0, t1 - 280), max(40, t1 - 40))
        else:
            mapped_tok[i] = (0, 200)

    # Collapse token timestamps back to PDF word timestamps
    mapped_words: list[tuple[int, int] | None] = []
    for s_i, e_i in pdf_word_token_ranges:
        if e_i > s_i:
            mapped_words.append((mapped_tok[s_i][0], mapped_tok[e_i - 1][1]))
        else:
            mapped_words.append(None)

    # Interpolate empty-norm PDF words (e.g. standalone '…')
    last_known = -1
    for i in range(len(mapped_words)):
        if mapped_words[i] is not None:
            last_known = i
            continue
        nxt = None
        for j in range(i + 1, len(mapped_words)):
            if mapped_words[j] is not None:
                nxt = j
                break
        if last_known >= 0 and nxt is not None:
            t0 = mapped_words[last_known][1]
            t1 = mapped_words[nxt][0]
            mid = (t0 + t1) // 2
            mapped_words[i] = (mid, max(mid + 40, min(t1, mid + 120)))
        elif last_known >= 0:
            t0 = mapped_words[last_known][1]
            mapped_words[i] = (t0 + 20, t0 + 140)
        elif nxt is not None:
            t1 = mapped_words[nxt][0]
            mapped_words[i] = (max(0, t1 - 140), max(40, t1 - 20))
        else:
            mapped_words[i] = (0, 120)

    # Reassemble into .sync.json v2 pages -> sentences -> words
    sync_pages: list[dict] = []
    offset = 0
    for p in pages_meta:
        n_words = len(p["words"])
        p_times = mapped_words[offset : offset + n_words]
        sync_sents: list[dict] = []
        for s in p["sentences"]:
            w_objs = []
            for wi in s["wordIndices"]:
                s_ms, e_ms = p_times[wi]
                w_objs.append({
                    "word": p["words"][wi]["text"],
                    "startMs": s_ms,
                    "endMs": e_ms,
                })
            if w_objs:
                sync_sents.append({
                    "startMs": w_objs[0]["startMs"],
                    "endMs": w_objs[-1]["endMs"],
                    "text": s["text"],
                    "words": w_objs,
                })
        if sync_sents:
            sync_pages.append({
                "index": p["index"],
                "startMs": sync_sents[0]["startMs"],
                "endMs": sync_sents[-1]["endMs"],
                "sentences": sync_sents,
            })
        offset += n_words

    return {"sync": {"version": 2, "type": "word", "pages": sync_pages}}


def main():
    global FFMPEG_BIN, ASR_CACHE_JSON, SILENCE_CACHE_JSON

    parser = argparse.ArgumentParser(
        description="Align a text-layer PDF and audiobook MP3 into .sync.json v2"
    )
    parser.add_argument("--pdf", type=Path, required=True, help="Path to input PDF (with text layer)")
    parser.add_argument("--mp3", type=Path, required=True, help="Path to input audio file (MP3/M4A/WAV)")
    parser.add_argument("--start-page", type=int, default=1, help="1-indexed first body page (default: 1)")
    parser.add_argument("--end-page", type=int, default=9999, help="1-indexed last body page (default: last page)")
    parser.add_argument("--full", action="store_true", help="Process full audio (ignore --max-sec)")
    parser.add_argument("--max-sec", type=float, default=None, help="Limit audio length in seconds")
    parser.add_argument("--model", type=str, default=None, help="Path or name of faster-whisper model (default: bundled)")
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "tools", help="Directory for WAV/ASR/silence cache")
    parser.add_argument("--reuse-asr", action="store_true", help="Reuse cached _tmp_asr_words.json")
    parser.add_argument("--force-asr", action="store_true", help="Force re-running ASR even if cache exists")
    parser.add_argument("--render-pages", action="store_true", help="Render PDF pages to demo/assets/page_N.png")
    parser.add_argument("--render-scale", type=float, default=2.0)
    parser.add_argument("--force-render", action="store_true")
    parser.add_argument("--out-sync", type=Path, default=FULL_SYNC_JSON)
    parser.add_argument("--out-meta", type=Path, default=FULL_META_JSON)
    parser.add_argument("--update-demo", action="store_true", help="Write demo/demo_data.js")
    args = parser.parse_args()

    # Friendly prerequisite check before doing heavy work
    env = check_environment(model_override=args.model, verbose=True)
    if not env["ok"]:
        sys.exit(1)
    FFMPEG_BIN = env["ffmpeg"]
    model_path = env["model"]

    if not args.pdf.exists():
        print(f"\n[错误] 找不到 PDF 文件：{args.pdf}\n  请检查文件路径是否正确。", file=sys.stderr)
        sys.exit(1)
    if not args.mp3.exists():
        print(f"\n[错误] 找不到音频文件：{args.mp3}\n  请检查文件路径是否正确。", file=sys.stderr)
        sys.exit(1)

    args.cache_dir.mkdir(parents=True, exist_ok=True)
    ASR_CACHE_JSON = args.cache_dir / "_tmp_asr_words.json"
    SILENCE_CACHE_JSON = args.cache_dir / "_tmp_silences.json"
    args.out_sync.parent.mkdir(parents=True, exist_ok=True)
    args.out_meta.parent.mkdir(parents=True, exist_ok=True)

    max_sec = None if args.full else args.max_sec

    print(f"\nExtracting PDF pages {args.start_page}..{args.end_page} from {args.pdf.name}...")
    pages_meta = extract_pdf_pages(args.pdf, args.start_page, args.end_page)
    if not pages_meta:
        print(
            "\n[错误] 在指定页码范围内没有提取到任何正文文字。\n"
            "  可能原因：\n"
            "  1. 这是一本纯扫描图片版 PDF（不含可选文本层），目前流程需要原生文本层或先做 OCR。\n"
            "  2. --start-page / --end-page 选到了空白页或纯页码页，请先检查 PDF 各页文字数量。",
            file=sys.stderr,
        )
        sys.exit(1)
    total_words = sum(len(p["words"]) for p in pages_meta)
    total_sents = sum(len(p["sentences"]) for p in pages_meta)
    print(f"Extracted {len(pages_meta)} text pages, {total_words} words, {total_sents} sentences.")

    if args.render_pages:
        assets_dir = args.out_sync.parent / "assets"
        p_indices = [p["index"] for p in pages_meta]
        rendered = render_pdf_pages(args.pdf, p_indices, assets_dir, scale=args.render_scale, force=args.force_render)
        print(f"Rendered {rendered} new page PNGs to {assets_dir} (skipped {len(p_indices) - rendered} existing).")

    tmp_wav = args.cache_dir / ("_tmp_full.wav" if max_sec is None else f"_tmp_clip_{int(max_sec)}.wav")

    use_cache = args.reuse_asr and not args.force_asr and ASR_CACHE_JSON.exists()
    if use_cache:
        print(f"Reusing cached ASR tokens from {ASR_CACHE_JSON}...")
        asr_words = json.loads(ASR_CACHE_JSON.read_text(encoding="utf-8"))
        print(f"Loaded {len(asr_words)} cached ASR tokens.")
    else:
        label = "full audio" if max_sec is None else f"first {max_sec:.0f}s"
        print(f"Extracting {label} to 16kHz mono WAV ({tmp_wav.name})...", flush=True)
        slice_audio_wav(args.mp3, tmp_wav, max_sec)
        asr_words = transcribe_words(tmp_wav, model_path)
        ASR_CACHE_JSON.write_text(json.dumps(asr_words, ensure_ascii=False), encoding="utf-8")
        print(f"Cached ASR tokens to {ASR_CACHE_JSON}")

    # Silence detection (cached alongside audio)
    if args.reuse_asr and SILENCE_CACHE_JSON.exists() and not args.force_asr:
        silences = [tuple(x) for x in json.loads(SILENCE_CACHE_JSON.read_text(encoding="utf-8"))]
        print(f"Loaded {len(silences)} cached silence intervals.")
    else:
        if not tmp_wav.exists():
            label = "full audio" if max_sec is None else f"first {max_sec:.0f}s"
            print(f"Extracting {label} to 16kHz mono WAV for silence detection...", flush=True)
            slice_audio_wav(args.mp3, tmp_wav, max_sec)
        print("Running FFmpeg silence detection (-32dB / 0.2s)...", flush=True)
        silences = detect_silences(tmp_wav, noise_db=-32, min_dur=0.2)
        SILENCE_CACHE_JSON.write_text(json.dumps(silences), encoding="utf-8")
        print(f"Found {len(silences)} silence intervals.")

    sync_v2 = align_pdf_to_asr(pages_meta, asr_words)

    # Snap page boundaries gently to nearby silence midpoints
    pages = sync_v2["sync"]["pages"]
    snapped_count = 0
    for i in range(len(pages) - 1):
        b = (pages[i]["endMs"] + pages[i + 1]["startMs"]) // 2
        snapped = snap_to_silence(b, silences, window_ms=240)
        if snapped != b:
            pages[i]["endMs"] = snapped
            pages[i + 1]["startMs"] = snapped
            snapped_count += 1
    print(f"Snapped {snapped_count}/{max(0, len(pages)-1)} page boundaries to silence midpoints.")

    # Save outputs
    args.out_sync.write_text(json.dumps(sync_v2, ensure_ascii=False, indent=2), encoding="utf-8")
    args.out_meta.write_text(json.dumps(pages_meta, ensure_ascii=False), encoding="utf-8")
    print(f"Saved {args.out_sync} and {args.out_meta}")

    if args.update_demo:
        js_content = (
            "window.DEMO_PAGES = "
            + json.dumps(pages_meta, ensure_ascii=False)
            + ";\nwindow.INITIAL_SYNC = "
            + json.dumps(sync_v2, ensure_ascii=False)
            + ";\n"
        )
        DEMO_DATA_JS.parent.mkdir(parents=True, exist_ok=True)
        DEMO_DATA_JS.write_text(js_content, encoding="utf-8")
        print(f"Updated {DEMO_DATA_JS} ({len(js_content)/1024:.1f} KB)")

    print("\n=== Aligned Page Ranges (first 5 & last 5) ===")
    preview = pages if len(pages) <= 10 else pages[:5] + pages[-5:]
    for p in preview:
        s0 = p["sentences"][0]
        print(
            f"  p{p['index']:02d}: {p['startMs']/1000:7.2f}s -> {p['endMs']/1000:7.2f}s"
            f"  ({len(p['sentences']):2d} sents)  first: {s0['text'][:55]}"
        )


if __name__ == "__main__":
    main()
