# 바람마당 BaramMadang

School newsletter website — local-only, runs on a sandboxed VM.
This is a fresh restart (2026-12-28); the old code lives in git history.

## What works (v1, from the diagram)

- **Media**: articles (in-browser editor + EPUB export), images, zines
  (PDF embed, EPUB reader via epub.js CDN with download fallback)
- **Home grid** with type/category filter, search, drafts toggle, covers
- **Accounts**: display name shown publicly, Google account ID stored but
  never displayed, role, derived contributed list on each author page
- **Constant table**: site title, tagline, category list — editable in Settings
- Files under `media/<id>/` (`file.<ext>`, `cover.<ext>`, `images/…`),
  relative paths in SQLite, drafts vs published

## Article editor + EPUB export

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

## Login

Local username/password accounts (`/register`, `/login`). The **first**
registered account becomes the editor; later accounts are contributors who
can only edit their own media. Editors can edit anything, manage authors,
and change Settings. Registering with the display name of a placeholder
author (like the seeded "Test Author") claims that account and its posts.

Optional **Google sign-in**: copy `.env.example` to `.env`, create OAuth
credentials in Google Cloud Console, and set the redirect URI to
`http://127.0.0.1:5000/auth/google/callback`. The Google button appears only
when both keys are set. Note Google only allows localhost redirect URIs
(unless you have a real domain + HTTPS), so local login is the one that
works over LAN.

## Not yet (see PLAN.md)

LAN hosting + systemd, backups, comments/reactions, password reset.
