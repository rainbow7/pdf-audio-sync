#!/usr/bin/env python3
"""Local HTTP server for ChildWorld demo.

Features:
- Serves static files with proper HTTP Range (206) support for large MP3 files
- Mirrors the Desktop/Mobile offline lookup architecture:
  1. Per-book patch dictionary (demo/dict_patch.json)
  2. Built-in lean general dictionary SQLite DB (models/ecdict_lite.db)
  3. Lemma map + rule-based lemmatization + contraction & dash/hyphen splitting

Usage:
  python3 tools/server.py
  python3 tools/server.py --port 8000 --host 127.0.0.1
"""

from __future__ import annotations

import argparse
import http.server
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import threading
import urllib.parse
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT_DIR / "models" / "ecdict_lite.db"
DEFAULT_PATCH = ROOT_DIR / "demo" / "dict_patch.json"
DEFAULT_TRANSLATIONS = ROOT_DIR / "demo" / "translations.json"
DEFAULT_SYNC = ROOT_DIR / "demo" / "full.sync.json"
DEFAULT_META = ROOT_DIR / "demo" / "pages_meta_full.json"
DEFAULT_DEMO_DATA = ROOT_DIR / "demo" / "demo_data.js"

COMMON_CONTRACTIONS: dict[str, tuple[str, str, str]] = {
    "am": ("be", "第一人称单数", "是"),
    "is": ("be", "第三人称单数", "是"),
    "are": ("be", "复数/第二人称", "是"),
    "was": ("be", "过去式", "是（过去式）"),
    "were": ("be", "过去式", "是（复数/第二人称过去式）"),
    "i'm": ("I am", "缩略", "我是；我在"),
    "i've": ("I have", "缩略", "我已经；我有"),
    "i'll": ("I will", "缩略", "我将；我要"),
    "i'd": ("I would / I had", "缩略", "我会；我愿意；我曾"),
    "you're": ("you are", "缩略", "你是；你们是"),
    "you've": ("you have", "缩略", "你已经；你有"),
    "you'll": ("you will", "缩略", "你将；你会"),
    "you'd": ("you would / you had", "缩略", "你会；你曾"),
    "he's": ("he is / he has", "缩略", "他是；他已经"),
    "he'll": ("he will", "缩略", "他将；他会"),
    "he'd": ("he would / he had", "缩略", "他会；他曾"),
    "she's": ("she is / she has", "缩略", "她是；她已经"),
    "she'll": ("she will", "缩略", "她将；她会"),
    "she'd": ("she would / she had", "缩略", "她会；她曾"),
    "it's": ("it is / it has", "缩略", "它是；它已经"),
    "it'll": ("it will", "缩略", "它将；它会"),
    "it'd": ("it would / it had", "缩略", "它会；它曾"),
    "we're": ("we are", "缩略", "我们是"),
    "we've": ("we have", "缩略", "我们已经；我们有"),
    "we'll": ("we will", "缩略", "我们将；我们要"),
    "we'd": ("we would / we had", "缩略", "我们会；我们曾"),
    "they're": ("they are", "缩略", "他们是；它们是"),
    "they've": ("they have", "缩略", "他们已经"),
    "they'll": ("they will", "缩略", "他们将"),
    "they'd": ("they would / they had", "缩略", "他们会；他们曾"),
    "there's": ("there is / there has", "缩略", "有；那里有"),
    "there'll": ("there will", "缩略", "将会有"),
    "here's": ("here is", "缩略", "这是；给你"),
    "that's": ("that is", "缩略", "那是；那就是"),
    "that'll": ("that will", "缩略", "那将会"),
    "what's": ("what is", "缩略", "是什么"),
    "who's": ("who is / who has", "缩略", "是谁"),
    "who'll": ("who will", "缩略", "谁将"),
    "where's": ("where is", "缩略", "在哪里"),
    "let's": ("let us", "缩略", "让我们"),
    "don't": ("do not", "否定缩略", "不；不要"),
    "doesn't": ("does not", "否定缩略", "不（第三人称单数）"),
    "didn't": ("did not", "否定缩略", "没有（过去式）"),
    "can't": ("can not", "否定缩略", "不能；不会"),
    "couldn't": ("could not", "否定缩略", "不能（过去式/委婉）"),
    "won't": ("will not", "否定缩略", "不会；不愿"),
    "wouldn't": ("would not", "否定缩略", "不会；不愿（过去式）"),
    "shouldn't": ("should not", "否定缩略", "不应该"),
    "isn't": ("is not", "否定缩略", "不是"),
    "aren't": ("are not", "否定缩略", "不是"),
    "wasn't": ("was not", "否定缩略", "不是（过去式）"),
    "weren't": ("were not", "否定缩略", "不是（过去式）"),
    "haven't": ("have not", "否定缩略", "没有（完成时）"),
    "hasn't": ("has not", "否定缩略", "没有（完成时）"),
    "hadn't": ("had not", "否定缩略", "没有（过去完成时）"),
    "mustn't": ("must not", "否定缩略", "一定不要；禁止"),
}


def normalize_token(raw: str) -> str:
    if not raw:
        return ""
    s = (
        raw.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .strip()
    )
    # Strip leading/trailing punctuation while keeping internal apostrophes/hyphens/em-dashes
    s = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", s)
    return s


def split_dash_parts(clean: str) -> list[str]:
    if not clean:
        return []
    # Prefer splitting on em-dash / en-dash first (e.g. "there—at" -> ["there", "at"])
    if any(ch in clean for ch in ("—", "–", "--")):
        parts = [normalize_token(p) for p in re.split(r"[—–]+|--+", clean)]
        return [p for p in parts if p]
    if "-" in clean:
        parts = [normalize_token(p) for p in clean.split("-")]
        return [p for p in parts if p]
    return [clean]


def split_zh_lines(raw_trans: str) -> list[str]:
    if not raw_trans:
        return []
    # ECDICT stores literal "\n" sequences inside the CSV translation column
    text = raw_trans.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\r\n", "\n")
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    # Filter out overly technical domain tags (e.g. [计], [医], [法]) for kids' books
    # unless doing so would leave no definitions at all.
    non_tech = [ln for ln in lines if not re.match(r"^\[(计|医|法|化|经|机|电|建|矿|纺|农|物|军|体|地|天|生|航)\]", ln)]
    return non_tech if non_tech else lines


def extract_primary_pos(zh_lines: list[str], raw_pos: str) -> str:
    for ln in zh_lines:
        m = re.match(r"^([a-z]+\.)\s*", ln)
        if m:
            return m.group(1)
    if raw_pos:
        first = raw_pos.split("/")[0].split(":")[0].strip()
        if first:
            return first + ("." if not first.endswith(".") else "")
    return ""


class DictEngine:
    def __init__(self, db_path: Path, patch_path: Path) -> None:
        self.db_path = db_path
        self.patch_path = patch_path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._patch: dict[str, dict[str, Any]] = {}
        self._patch_mtime: float = 0.0
        self.entry_count = 0
        self.lemma_count = 0
        self._init_db()
        self._reload_patch_if_needed()

    def _init_db(self) -> None:
        if not self.db_path.exists():
            return
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self.entry_count = self._conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            self.lemma_count = self._conn.execute("SELECT COUNT(*) FROM lemma_map").fetchone()[0]

    def _reload_patch_if_needed(self) -> None:
        if not self.patch_path.exists():
            self._patch = {}
            self._patch_mtime = 0.0
            return
        try:
            mtime = self.patch_path.stat().st_mtime
            if mtime == self._patch_mtime:
                return
            data = json.loads(self.patch_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._patch = {
                    normalize_token(k).lower(): v
                    for k, v in data.items()
                    if isinstance(v, dict) and not k.startswith("_")
                }
                self._patch_mtime = mtime
        except Exception:
            pass

    def _query_entry(self, word: str) -> sqlite3.Row | None:
        if not self._conn or not word:
            return None
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM entries WHERE word = ? LIMIT 1", (word,)
            ).fetchone()

    def _query_lemma(self, form: str) -> sqlite3.Row | None:
        if not self._conn or not form:
            return None
        with self._lock:
            return self._conn.execute(
                "SELECT form, lemma, kind FROM lemma_map WHERE form = ? LIMIT 1", (form,)
            ).fetchone()

    def _format_db_row(
        self,
        row: sqlite3.Row,
        query: str,
        display_word: str,
        lemma: str = "",
        lemma_hint: str = "",
        source: str = "ecdict_lite",
    ) -> dict[str, Any]:
        zh_lines = split_zh_lines(row["translation"] or "")
        pos = extract_primary_pos(zh_lines, row["pos"] or "")
        zh_compact = "；".join(zh_lines[:3])
        return {
            "query": query,
            "clean": display_word,
            "found": True,
            "source": source,
            "word": row["word"],
            "displayWord": display_word,
            "lemma": lemma or row["word"],
            "lemmaHint": lemma_hint,
            "phonetic": (row["phonetic"] or "").strip(),
            "pos": pos,
            "zh": zh_compact,
            "zhLines": zh_lines,
            "collins": row["collins"] or 0,
            "oxford": row["oxford"] or 0,
            "tag": row["tag"] or "",
        }

    def _format_patch(self, raw_key: str, entry: dict[str, Any], display_word: str) -> dict[str, Any]:
        zh = entry.get("zh") or entry.get("translation") or ""
        zh_lines = entry.get("zhLines") or split_zh_lines(zh)
        return {
            "query": raw_key,
            "clean": display_word,
            "found": True,
            "source": "dict_patch",
            "word": entry.get("word") or display_word,
            "displayWord": display_word,
            "lemma": entry.get("lemma") or display_word,
            "lemmaHint": entry.get("hint") or "",
            "phonetic": entry.get("phonetic") or entry.get("uk") or entry.get("us") or "",
            "pos": entry.get("pos") or "",
            "zh": zh or "；".join(zh_lines),
            "zhLines": zh_lines,
            "isName": bool(entry.get("isName", False)),
        }

    def _rule_candidates(self, w: str) -> list[tuple[str, str]]:
        """Generate (candidate_base, human_hint) pairs for rule-based lemmatization."""
        cands: list[tuple[str, str]] = []
        if w.endswith("'s") and len(w) > 2:
            cands.append((w[:-2], f"{w[:-2]} 的所有格"))
        if w.endswith("s'") and len(w) > 2:
            cands.append((w[:-1], f"{w[:-1]} 的复数所有格"))
        if w.endswith("ies") and len(w) > 4:
            cands.append((w[:-3] + "y", "复数 / 第三人称单数"))
        if w.endswith("ves") and len(w) > 4:
            cands.append((w[:-3] + "f", "复数"))
            cands.append((w[:-3] + "fe", "复数"))
        if w.endswith("es") and len(w) > 3:
            cands.append((w[:-2], "复数 / 第三人称单数"))
            cands.append((w[:-1], "复数 / 第三人称单数"))
        if w.endswith("s") and len(w) > 2 and not w.endswith("ss"):
            cands.append((w[:-1], "复数 / 第三人称单数"))
        if w.endswith("ied") and len(w) > 4:
            cands.append((w[:-3] + "y", "过去式 / 过去分词"))
        if w.endswith("ed") and len(w) > 3:
            base = w[:-2]
            cands.append((base, "过去式 / 过去分词"))
            cands.append((w[:-1], "过去式 / 过去分词"))
            if len(base) >= 2 and base[-1] == base[-2]:
                cands.append((base[:-1], "过去式 / 过去分词"))
        if w.endswith("ing") and len(w) > 4:
            base = w[:-3]
            cands.append((base, "现在分词 / 动名词"))
            cands.append((base + "e", "现在分词 / 动名词"))
            if len(base) >= 2 and base[-1] == base[-2]:
                cands.append((base[:-1], "现在分词 / 动名词"))
        if w.endswith("er") and len(w) > 4:
            base = w[:-2]
            cands.append((base, "比较级"))
            cands.append((w[:-1], "比较级"))
            if len(base) >= 2 and base[-1] == base[-2]:
                cands.append((base[:-1], "比较级"))
        if w.endswith("est") and len(w) > 5:
            base = w[:-3]
            cands.append((base, "最高级"))
            cands.append((w[:-2], "最高级"))
            if len(base) >= 2 and base[-1] == base[-2]:
                cands.append((base[:-1], "最高级"))
        return cands

    def lookup_single(self, raw: str) -> dict[str, Any]:
        self._reload_patch_if_needed()
        clean = normalize_token(raw)
        lower = clean.lower()
        if not lower:
            return {"query": raw, "clean": "", "found": False, "source": "none"}

        # 1. Book patch override (highest priority)
        if lower in self._patch:
            return self._format_patch(raw, self._patch[lower], clean)

        # 2. Possessive handling (check base in patch first, e.g. "monster's" or "Annie's")
        if lower.endswith("'s") and len(lower) > 2:
            base = lower[:-2]
            if base in self._patch:
                res = self._format_patch(raw, self._patch[base], clean)
                res["lemma"] = self._patch[base].get("lemma") or base
                res["lemmaHint"] = f"{clean[:-2]} 的所有格"
                return res

        # 3. Common contractions (kid-friendly clear hints)
        if lower in COMMON_CONTRACTIONS:
            expanded, kind, zh = COMMON_CONTRACTIONS[lower]
            return {
                "query": raw,
                "clean": clean,
                "found": True,
                "source": "contraction",
                "word": clean,
                "displayWord": clean,
                "lemma": expanded,
                "lemmaHint": f"{expanded} 的{kind}",
                "phonetic": "",
                "pos": "abbr.",
                "zh": zh,
                "zhLines": [f"= {expanded}：{zh}"],
            }

        # 4. Exact match in general SQLite dictionary
        row = self._query_entry(lower)
        if row:
            return self._format_db_row(row, raw, clean)

        # 5. Exact match in ECDICT lemma_map (covers irregulars like went->go, saw->see)
        lem = self._query_lemma(lower)
        if lem:
            target = self._query_entry(lem["lemma"])
            if target:
                hint = f"{lem['lemma']} 的{lem['kind']}"
                return self._format_db_row(target, raw, clean, lemma=lem["lemma"], lemma_hint=hint)

        # 6. Rule-based lemmatization
        for cand, hint in self._rule_candidates(lower):
            row = self._query_entry(cand)
            if row:
                return self._format_db_row(
                    row,
                    raw,
                    clean,
                    lemma=row["word"],
                    lemma_hint=hint if "所有格" in hint else f"{row['word']} 的{hint}",
                )
            lem = self._query_lemma(cand)
            if lem:
                target = self._query_entry(lem["lemma"])
                if target:
                    return self._format_db_row(
                        target,
                        raw,
                        clean,
                        lemma=lem["lemma"],
                        lemma_hint=f"{lem['lemma']} 的{hint}",
                    )

        # 7. De-hyphenated form (e.g. "an-nie" -> "annie")
        if "-" in lower:
            joined = lower.replace("-", "")
            if joined in self._patch:
                res = self._format_patch(raw, self._patch[joined], clean)
                res["lemmaHint"] = res.get("lemmaHint") or f"连读/拉长拼写（{joined}）"
                return res
            row = self._query_entry(joined)
            if row:
                return self._format_db_row(row, raw, clean, lemma=row["word"], lemma_hint=f"连读拼写（{joined}）")

        return {
            "query": raw,
            "clean": clean,
            "found": False,
            "source": "none",
            "word": clean,
            "displayWord": clean,
            "lemma": clean,
            "lemmaHint": "",
            "phonetic": "",
            "pos": "",
            "zh": "",
            "zhLines": [],
        }

    def lookup(self, raw: str) -> dict[str, Any]:
        clean = normalize_token(raw)
        parts = split_dash_parts(clean)
        result = self.lookup_single(clean)
        result["parts"] = parts
        result["subResults"] = []

        if len(parts) > 1:
            subs = [self.lookup_single(p) for p in parts]
            result["subResults"] = subs
            if not result["found"]:
                first_found = next((s for s in subs if s["found"]), None)
                if first_found:
                    result = {
                        **first_found,
                        "query": raw,
                        "clean": clean,
                        "displayWord": clean,
                        "parts": parts,
                        "subResults": subs,
                    }
        return result


class ChildWorldHandler(http.server.SimpleHTTPRequestHandler):
    dict_engine: DictEngine | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/sync":
            self._send_json({"ok": False, "error": "Not found"}, 404)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 20 * 1024 * 1024:
            self._send_json({"ok": False, "error": "Invalid Content-Length"}, 400)
            return

        try:
            raw_body = self.rfile.read(length)
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, 400)
            return

        if not isinstance(payload, dict) or not isinstance(payload.get("sync"), dict):
            self._send_json({"ok": False, "error": "Missing 'sync' object"}, 400)
            return
        pages = payload["sync"].get("pages")
        if not isinstance(pages, list) or not pages:
            self._send_json({"ok": False, "error": "Missing 'sync.pages' list"}, 400)
            return

        try:
            # Automatic backup of previous full.sync.json
            if DEFAULT_SYNC.exists():
                bak_path = DEFAULT_SYNC.with_suffix(".json.bak")
                shutil.copy2(DEFAULT_SYNC, bak_path)

            sync_text = json.dumps(payload, ensure_ascii=False, indent=2)
            tmp_sync = DEFAULT_SYNC.with_suffix(".json.tmp")
            tmp_sync.write_text(sync_text, encoding="utf-8")
            os.replace(tmp_sync, DEFAULT_SYNC)

            # Keep demo/demo_data.js in sync so page refreshes show saved edits
            if DEFAULT_META.exists():
                meta_text = DEFAULT_META.read_text(encoding="utf-8").strip()
                demo_js = f"window.DEMO_PAGES = {meta_text};\nwindow.INITIAL_SYNC = {sync_text};\n"
                tmp_js = DEFAULT_DEMO_DATA.with_suffix(".js.tmp")
                tmp_js.write_text(demo_js, encoding="utf-8")
                os.replace(tmp_js, DEFAULT_DEMO_DATA)

            locked_count = sum(
                1
                for p in pages
                for s in (p.get("sentences") or [])
                if s.get("locked")
            )
            self._send_json(
                {
                    "ok": True,
                    "pages": len(pages),
                    "lockedSentences": locked_count,
                    "backup": str(DEFAULT_SYNC.with_suffix(".json.bak").name),
                }
            )
        except Exception as exc:
            self._send_json({"ok": False, "error": f"Write failed: {exc}"}, 500)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/health":
            engine = self.dict_engine
            self._send_json(
                {
                    "ok": True,
                    "dbExists": bool(engine and engine.db_path.exists()),
                    "dbEntries": engine.entry_count if engine else 0,
                    "dbLemmas": engine.lemma_count if engine else 0,
                    "patchCount": len(engine._patch) if engine else 0,
                    "translationsExists": DEFAULT_TRANSLATIONS.exists(),
                }
            )
            return

        if parsed.path == "/api/dict":
            qs = urllib.parse.parse_qs(parsed.query)
            word = (qs.get("word") or [""])[0]
            if not self.dict_engine:
                self._send_json({"found": False, "error": "Dictionary engine not initialized"}, 500)
                return
            self._send_json(self.dict_engine.lookup(word))
            return

        # Support HTTP Range requests for large MP3 seeking
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            self._serve_range_request(parsed.path, range_header)
            return

        super().do_GET()

    def _serve_range_request(self, url_path: str, range_header: str) -> None:
        fs_path = Path(self.translate_path(url_path))
        if not fs_path.is_file():
            self.send_error(404, "File not found")
            return
        file_size = fs_path.stat().st_size
        match = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
        if not match:
            self.send_error(416, "Requested Range Not Satisfiable")
            return
        start_str, end_str = match.groups()
        if start_str == "" and end_str == "":
            self.send_error(416, "Requested Range Not Satisfiable")
            return
        if start_str == "":
            length = int(end_str)
            start = max(0, file_size - length)
            end = file_size - 1
        else:
            start = int(start_str)
            end = int(end_str) if end_str else file_size - 1
        end = min(end, file_size - 1)
        if start > end or start >= file_size:
            self.send_error(416, "Requested Range Not Satisfiable")
            return

        ctype = mimetypes.guess_type(str(fs_path))[0] or "application/octet-stream"
        content_length = end - start + 1
        self.send_response(206)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.send_header("Content-Length", str(content_length))
        self.end_headers()

        with fs_path.open("rb") as f:
            f.seek(start)
            remaining = content_length
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except BrokenPipeError:
                    break
                remaining -= len(chunk)

    def log_message(self, format: str, *args) -> None:
        # Keep logs concise; skip noisy /favicon.ico
        if "/favicon.ico" in (args[0] if args else ""):
            return
        super().log_message(format, *args)


def main() -> None:
    parser = argparse.ArgumentParser(description="ChildWorld local server (static + Range + offline dict API)")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="Path to ecdict_lite.db")
    parser.add_argument("--patch", type=Path, default=DEFAULT_PATCH, help="Path to dict_patch.json")
    args = parser.parse_args()

    engine = DictEngine(db_path=args.db, patch_path=args.patch)
    ChildWorldHandler.dict_engine = engine

    print(
        f"ChildWorld server listening at http://{args.host}:{args.port}/demo/\n"
        f"  Dictionary DB : {args.db} ({engine.entry_count:,} entries, {engine.lemma_count:,} lemma links)\n"
        f"  Book Patch    : {args.patch} ({len(engine._patch):,} overrides)"
    )

    server = http.server.ThreadingHTTPServer((args.host, args.port), ChildWorldHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
        server.server_close()


if __name__ == "__main__":
    main()
