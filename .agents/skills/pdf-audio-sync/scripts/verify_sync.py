#!/usr/bin/env python3
"""
Validate a `.sync.json` v2 file for structural integrity, monotonic timestamps,
non-negative durations, and optional rendered page PNG existence.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sync", type=Path, required=True, help="Path to .sync.json v2")
    parser.add_argument("--assets", type=Path, default=None, help="Optional dir containing page_<N>.png")
    args = parser.parse_args()

    if not args.sync.exists():
        print(f"ERROR: sync file not found: {args.sync}", file=sys.stderr)
        sys.exit(1)

    data = json.loads(args.sync.read_text(encoding="utf-8"))
    sync = data.get("sync", {})
    assert sync.get("version") == 2, f"Expected version 2, got {sync.get('version')}"
    assert sync.get("type") in ("page", "sentence", "word"), f"Unexpected type: {sync.get('type')}"
    pages = sync.get("pages", [])
    assert pages, "No pages found in sync.pages"

    bad_dur = 0
    non_mono_pages = 0
    non_mono_sents = 0
    missing_imgs = []
    prev_page_end = -1
    total_sents = 0
    total_words = 0

    for p in pages:
        if args.assets:
            img = args.assets / f"page_{p['index']}.png"
            if not img.exists():
                missing_imgs.append(str(img))
        if p["startMs"] < prev_page_end:
            non_mono_pages += 1
        prev_page_end = p["endMs"]
        prev_s = -1
        for s in p.get("sentences", []):
            total_sents += 1
            if s["endMs"] < s["startMs"]:
                bad_dur += 1
            if s["startMs"] < prev_s:
                non_mono_sents += 1
            prev_s = s["startMs"]
            total_words += len(s.get("words", []))

    print(f"Pages: {len(pages)} (p{pages[0]['index']}..p{pages[-1]['index']})")
    print(f"Sentences: {total_sents}, Words: {total_words}")
    print(f"Span: {pages[0]['startMs']/1000:.2f}s -> {pages[-1]['endMs']/1000:.2f}s")
    print(
        f"bad_dur={bad_dur}, non_mono_pages={non_mono_pages}, "
        f"non_mono_sents={non_mono_sents}, missing_imgs={len(missing_imgs)}"
    )
    if missing_imgs:
        print("Missing images (first 10):", missing_imgs[:10])
    if bad_dur or non_mono_pages or non_mono_sents or missing_imgs:
        sys.exit(2)


if __name__ == "__main__":
    main()
