# 바람마당 BaramMadang

School newsletter website — local-only, runs on a sandboxed VM.
This is a fresh restart (2026-12-28); the old code lives in git history.

## Prototype: article editor + EPUB export

Articles are edited in the browser and stored as **sanitized HTML in SQLite**,
with images on disk under `media/<id>/images/`. The web page renders that HTML
responsively (floated images stack on narrow screens), and **Download EPUB**
packages the same HTML + CSS + images into an `.epub` via EbookLib. The EPUB
is a generated export, never the source of truth, so re-editing, search, and
author pages stay easy.

Image placement in the editor: **Left / Right / Full** buttons insert a
`<figure>` with an optional caption. One set of CSS classes
(`img-left`, `img-right`, `img-full`) styles both the web page and the EPUB.

## Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
# open http://127.0.0.1:5000
```

A sample article is seeded on first run. Tests: `.venv/bin/python test_prototype.py`

## Layout

- `app.py` — Flask app: routes, HTML sanitizer, EPUB builder
- `schema.sql` — accounts / media / media_authors / media_assets
- `templates/`, `static/` — pages, editor JS, shared article CSS
- `PLAN.md` — full build plan and design decisions
- `barammadang.db`, `media/` — created at runtime, gitignored

## Not yet (see PLAN.md)

Auth (Google sign-in or simple editor login), image/zine media types,
EPUB reader for uploaded zines, LAN hosting + systemd, backups.
Prototype author field is just a typed display name.
