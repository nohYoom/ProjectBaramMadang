# School Newsletter Website — Build Plan

Local-only site on a sandboxed VM. No sensitive data, so keep it simple:
one server process, one SQLite file, uploaded files on disk.

## Recommended stack

- **Flask + SQLite + Jinja templates** (server-rendered pages, vanilla CSS)
- No React SPA / separate API — a newsletter is read-mostly CRUD; a SPA only
  adds build steps and auth/upload plumbing.
- JS alternative with the same shape: Express + better-sqlite3 + EJS.

## Fix these in the diagram first

1. **Don't store "list of articles contributed" on account.** Derive it:
   `SELECT ... FROM media JOIN media_authors USING (media_id) WHERE account_id = ?`
   A stored list will desync the first time something is deleted.
2. **Don't name files `title.[ext]`.** Titles duplicate, contain spaces/slashes,
   and change on rename. Store `media/<media_id>/file.<ext>` (or a UUID name),
   keep the title and original filename in the DB only.
3. **Account needs `display_name`** (you said only display name shows on site,
   but the diagram never stores it) and a `role` (reader/contributor/editor).
4. **Use a `media_authors` join table** instead of one author column —
   newsletters have co-authors, and it makes the contributed-list query trivial.
5. **Store relative paths** (`media/12/file.pdf`), never absolute VM paths,
   so the folder can move.
6. Articles may be text, not files: `body` (markdown/text) nullable +
   `file_path` nullable, at least one present. Add `cover_path` for grid thumbnails.
7. Add `status` (draft/published) and `created_at`/`updated_at` next to
   `publication_date`.
8. "filter" = one `category` column to start; add a tags table only if
   one category per item turns out to be too limiting.
9. "constant" box: put site constants (site name, categories) in a config
   file, not the DB, unless editors need to change them from the site.

## Google sign-in caveat (decide access first)

Google OAuth redirect URIs work on `http://localhost:<port>/...` but not on a
LAN IP like `http://192.168.1.50:5000`. So:

- Only you, on the VM itself → Google sign-in works.
- Classmates on the LAN → either a real domain + HTTPS, or skip Google for v1:
  pick author from a dropdown / one shared editor password. Security is low
  priority and there's no sensitive data, so this is a fine v1.

## Steps

1. **Decide:** who reads, who uploads, how they reach the VM (localhost vs LAN).
   This decides the auth route above.
2. **Skeleton:** project folder (`app.py`, `templates/`, `static/`, `media/`,
   `newsletter.db`), git repo, `.gitignore` for `*.db` and `media/`.
3. **Schema + seed:** create tables from `schema.sql`, insert 3 fake accounts
   and ~6 fake media items (one article, one image, one zine PDF).
4. **Read-only site first:** home grid (newest first), filter by type/category,
   detail page (PDF embed / image view / article text), author page with
   contributed list. Verify against seed data.
5. **Upload/edit/delete:** one form (title, type, category, authors, date,
   file or body text, cover image). Validate extension + size, save under
   `media/<id>/`, write the row. Delete removes row + folder.
6. **Auth:** Google sign-in or the simple v1 route; only contributor/editor
   roles see upload/edit. Readers need no account.
7. **Run it on the VM:** bind `0.0.0.0:5000` for LAN or `127.0.0.1` for
   localhost-only; a systemd unit (or gunicorn) so it survives reboot.
8. **Backup:** copy `newsletter.db` + `media/` together (they're only
   consistent as a pair). Test one restore before real content goes in.

## Routes (v1)

- `GET /` — grid, `?type=article|image|zine&category=...`
- `GET /media/<id>` — detail
- `GET /authors/<id>` — profile + contributed list
- `GET|POST /upload`, `GET|POST /media/<id>/edit`, `POST /media/<id>/delete`
- `GET /files/<id>` — serve the uploaded file (or static-serve `media/`)

## Even with low security priority, keep these three

- Parameterized SQL queries (never string-format user input into SQL).
- Upload allowlist (pdf/png/jpg/webp) + size cap; never trust the filename.
- Escape titles/body in templates (Jinja autoescape does this by default).

## EPUB articles (added 2026-12-28)

Yes, an EPUB editor can live in the site — but don't store the `.epub` as the
source of truth. An EPUB is just a zip of XHTML + CSS + images; editing inside
the zip makes search, excerpts, re-editing, and author pages painful. Instead:

```
Editor (TinyMCE or TipTap, restricted toolbar)
  -> sanitized HTML in media.body + images in media/<id>/images/
  -> web detail page renders that HTML responsively (best scaling/placement)
  -> "Download EPUB" packages the same HTML+CSS+images with EbookLib,
     cached at media/<id>/article.epub, regenerated when updated_at changes
```

- Image placement: editor buttons insert `<figure class="img-left|img-right|img-full">`
  with caption; one shared CSS file styles both web and EPUB versions.
  Note reflowable EPUB readers may ignore floats — placement is approximate
  there, exact on the web page. Fixed-layout zines stay PDF.
- Uploaded EPUBs (zines) are read in-browser with epub.js or foliate-js;
  foliate-js is more modern but explicitly unstable/no releases yet.
- Full platforms (Ketty/Editoria, Pressbooks) are separate heavy services,
  not embeddable editors; Coko (Ketty) was reported sunsetting in 2025.
  Sigil/Calibre editors are desktop apps. Building the editor above is
  smaller than adopting any of them.
- Sanitizing editor HTML (allowlist tags/classes, e.g. bleach) replaces the
  plain autoescape rule for article bodies.
