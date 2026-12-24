#!/usr/bin/env python3
"""Build a lean, mobile-ready SQLite dictionary (ecdict_lite.db) from ECDICT CSV.

Usage:
  python3 tools/build_ecdict_db.py \
    --csv tools/_tmp_ecdict.csv \
    --out models/ecdict_lite.db
"""

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
import sys
import time
from pathlib import Path

EXCHANGE_LABELS = {
    "p": "过去式",
    "d": "过去分词",
    "i": "现在分词",
    "3": "第三人称单数",
    "r": "比较级",
    "t": "最高级",
    "s": "复数",
}


def parse_int(val: str) -> int:
    try:
        return int(val) if val else 0
    except ValueError:
        return 0


def should_keep(row: dict[str, str], freq_limit: int, include_all: bool) -> bool:
    word = (row.get("word") or "").strip()
    trans = (row.get("translation") or "").strip()
    if not word or not trans:
        return False
    # Skip overly long phrases unless they are short common expressions
    if include_all:
        return True
    if " " in word:
        return False
    if len(word) > 32:
        return False

    collins = parse_int(row.get("collins", ""))
    oxford = parse_int(row.get("oxford", ""))
    tag = (row.get("tag") or "").strip()
    bnc = parse_int(row.get("bnc", ""))
    frq = parse_int(row.get("frq", ""))

    if oxford == 1 or collins >= 1 or tag:
        return True
    if 0 < bnc <= freq_limit or 0 < frq <= freq_limit:
        return True
    # Keep entries that declare a base lemma ('0:...') when their frequency or exchange matters
    return False


def build_db(csv_path: Path, out_path: Path, freq_limit: int, include_all: bool) -> None:
    if not csv_path.exists():
        print(f"Error: CSV file not found: {csv_path}", file=sys.stderr)
        sys.exit(1)

    t0 = time.time()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".db.tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    conn = sqlite3.connect(str(tmp_path))
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode = OFF;")
    cur.execute("PRAGMA synchronous = OFF;")
    cur.execute(
        """
        CREATE TABLE entries (
          word TEXT PRIMARY KEY COLLATE NOCASE,
          phonetic TEXT,
          translation TEXT,
          pos TEXT,
          collins INTEGER,
          oxford INTEGER,
          tag TEXT,
          bnc INTEGER,
          frq INTEGER,
          exchange TEXT
        );
        """
    )
    cur.execute(
        """
        CREATE TABLE lemma_map (
          form TEXT PRIMARY KEY COLLATE NOCASE,
          lemma TEXT NOT NULL,
          kind TEXT NOT NULL
        );
        """
    )

    entries_batch: list[tuple] = []
    lemmas_batch: list[tuple[str, str, str]] = []
    kept_words: set[str] = set()
    total_rows = 0

    # Increase CSV field size limit just in case
    csv.field_size_limit(min(sys.maxsize, 10_000_000))

    with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total_rows += 1
            if not should_keep(row, freq_limit=freq_limit, include_all=include_all):
                continue
            word = row["word"].strip()
            w_lower = word.lower()
            phonetic = (row.get("phonetic") or "").strip()
            translation = (row.get("translation") or "").strip()
            pos = (row.get("pos") or "").strip()
            collins = parse_int(row.get("collins", ""))
            oxford = parse_int(row.get("oxford", ""))
            tag = (row.get("tag") or "").strip()
            bnc = parse_int(row.get("bnc", ""))
            frq = parse_int(row.get("frq", ""))
            exchange = (row.get("exchange") or "").strip()

            entries_batch.append(
                (word, phonetic, translation, pos, collins, oxford, tag, bnc, frq, exchange)
            )
            kept_words.add(w_lower)

            if exchange:
                # Forward mapping: base -> inflected form
                parts = [p for p in exchange.split("/") if ":" in p]
                base_lemma = None
                for p in parts:
                    k, v = p.split(":", 1)
                    if k == "0" and v.strip():
                        base_lemma = v.strip()
                for p in parts:
                    k, v = p.split(":", 1)
                    v = v.strip()
                    if not v:
                        continue
                    if k in EXCHANGE_LABELS and v.lower() != w_lower:
                        lemmas_batch.append((v, word, EXCHANGE_LABELS[k]))
                    elif k == "1" and base_lemma:
                        # Map current word -> base lemma with concise readable label
                        labels = [EXCHANGE_LABELS[c] for c in v if c in EXCHANGE_LABELS]
                        if labels:
                            lemmas_batch.append((word, base_lemma, " / ".join(labels)))

            if len(entries_batch) >= 5000:
                cur.executemany(
                    "INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?,?,?,?,?)",
                    entries_batch,
                )
                entries_batch.clear()

    if entries_batch:
        cur.executemany(
            "INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?,?,?,?,?)",
            entries_batch,
        )
        entries_batch.clear()

    # Keep only lemma mappings whose target lemma exists in entries
    filtered_lemmas = [
        (form, lemma, kind)
        for form, lemma, kind in lemmas_batch
        if lemma.lower() in kept_words
    ]
    cur.executemany(
        "INSERT OR IGNORE INTO lemma_map (form, lemma, kind) VALUES (?,?,?)",
        filtered_lemmas,
    )

    cur.execute("CREATE INDEX IF NOT EXISTS idx_lemma_target ON lemma_map (lemma);")
    conn.commit()
    cur.execute("VACUUM;")
    conn.commit()

    entry_count = cur.execute("SELECT COUNT(*) FROM entries;").fetchone()[0]
    lemma_count = cur.execute("SELECT COUNT(*) FROM lemma_map;").fetchone()[0]
    conn.close()

    if out_path.exists():
        out_path.unlink()
    os.replace(tmp_path, out_path)

    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(
        f"Done in {time.time() - t0:.1f}s | scanned {total_rows:,} rows | "
        f"kept {entry_count:,} entries, {lemma_count:,} lemma links | "
        f"output: {out_path} ({size_mb:.2f} MB)"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Build ecdict_lite.db from ECDICT CSV")
    parser.add_argument("--csv", required=True, type=Path, help="Path to ecdict.csv")
    parser.add_argument(
        "--out",
        default=Path("models/ecdict_lite.db"),
        type=Path,
        help="Output SQLite DB path (default: models/ecdict_lite.db)",
    )
    parser.add_argument(
        "--freq-limit",
        type=int,
        default=60000,
        help="Keep words with BNC or FRQ <= freq-limit (default: 60000)",
    )
    parser.add_argument(
        "--include-all",
        action="store_true",
        help="Include all rows with Chinese translation (larger DB)",
    )
    args = parser.parse_args()
    build_db(args.csv, args.out, freq_limit=args.freq_limit, include_all=args.include_all)


if __name__ == "__main__":
    main()
