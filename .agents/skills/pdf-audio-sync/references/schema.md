# Data Schema Reference

## 1. `.sync.json` v2 (Time-Only Timeline)

**Design principle:** Store only timestamps and text — never PDF pixel coordinates. Decoupling time from space makes sync files small, editable, and resolution-independent.

```json
{
  "sync": {
    "version": 2,
    "type": "word",
    "pages": [
      {
        "index": 5,
        "startMs": 41640,
        "endMs": 80520,
        "sentences": [
          {
            "startMs": 41640,
            "endMs": 42400,
            "text": "“Help!",
            "words": [
              { "word": "“Help!", "startMs": 41640, "endMs": 42400 }
            ]
          }
        ]
      }
    ]
  }
}
```

### Fields

- `sync.version`: Always `2`.
- `sync.type`: `"page"` | `"sentence"` | `"word"` (backward compatible when `words` or `sentences` are omitted).
- `pages[].index`: 1-indexed PDF page number. Pages with no body text (covers, full-page illustrations) are omitted.
- `pages[].startMs` / `endMs`: Integer milliseconds in the audio file. Adjacent page boundaries may be snapped to nearby silence midpoints (`±240ms`).
- `sentences[].text`: Original display text joined by single spaces.
- `words[].word`: Original PDF token text.

## 2. `pages_meta.json` (Normalized Spatial Index)

Generated per book (or extracted at runtime by `pdf.js` / `PDFium` / `PDFKit`).

```json
[
  {
    "index": 5,
    "width": 419.5,
    "height": 595.25,
    "image": "assets/page_5.png",
    "words": [
      {
        "text": "“Help!",
        "norm": "help",
        "rect": [0.11642, 0.21800, 0.11013, 0.02680]
      }
    ],
    "sentences": [
      {
        "text": "“Help!",
        "wordIndices": [0]
      }
    ]
  }
]
```

### Fields

- `rect`: `[x0 / W, top / H, width / W, height / H]`, each normalized to `[0, 1]`.
- `sentences[].wordIndices`: 0-based indices into `pages_meta[p].words`, guaranteed to align 1-to-1 with `sync.pages[p].sentences`.
