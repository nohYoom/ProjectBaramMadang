"""BaramMadang prototype: in-browser article editor + EPUB export.

Source of truth is sanitized HTML in SQLite (media.body) with images on disk
under media/<id>/images/. The web page renders that HTML responsively;
"Download EPUB" packages the same HTML + CSS + images with EbookLib.

Prototype scope: no auth yet (author is a typed display name), articles only.
Run:  pip install -r requirements.txt && python app.py
"""
import html
import os
import re
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from ebooklib import epub
from flask import (Flask, abort, jsonify, redirect, render_template, request,
                   send_file, send_from_directory, url_for)

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("BARAM_DB", BASE_DIR / "barammadang.db"))
MEDIA_DIR = Path(os.environ.get("BARAM_MEDIA", BASE_DIR / "media"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB uploads

ALLOWED_IMAGE_EXTS = {"png", "jpg", "jpeg", "gif", "webp", "svg"}
IMAGE_MEDIA_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml",
}

# ---------------------------------------------------------------- database

def get_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


SAMPLE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="800" height="450">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#f6c177"/><stop offset="1" stop-color="#c4a7e7"/>
</linearGradient></defs>
<rect width="800" height="450" fill="url(#g)"/>
<circle cx="620" cy="110" r="55" fill="#fff7e6" opacity="0.9"/>
<path d="M0 450 L260 240 L430 380 L580 260 L800 450 Z" fill="#3e3a5c" opacity="0.85"/>
<text x="40" y="70" font-family="Georgia,serif" font-size="34" fill="#2b2740">BaramMadang</text>
</svg>
"""


def init_db():
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    db = get_db()
    db.executescript((BASE_DIR / "schema.sql").read_text())
    if db.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 0:
        cur = db.execute(
            "INSERT INTO accounts (display_name, role) VALUES ('Test Author', 'editor')")
        author_id = cur.lastrowid
        cur = db.execute(
            """INSERT INTO media (type, title, category, body, status, publication_date)
               VALUES ('article', ?, 'school', ?, 'published', date('now'))""",
            ("Welcome to the new BaramMadang", ""))  # body filled below, needs id
        media_id = cur.lastrowid
        img_dir = MEDIA_DIR / str(media_id) / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / "sample.svg").write_text(SAMPLE_SVG)
        body = f"""<p>This article was written in the in-browser editor and stored as
HTML in SQLite. The image on the right is floated with a caption; resize the
window and it stacks on narrow screens.</p>
<figure class="img-right"><img src="/media-files/{media_id}/images/sample.svg" alt="Sample artwork"/><figcaption>Sample artwork, floated right.</figcaption></figure>
<p>Press <strong>Download EPUB</strong> and the exact same HTML, CSS, and image
get packaged into an <em>.epub</em> you can open in Apple Books, Calibre, or any
e-reader. Edit the article and the EPUB regenerates.</p>
<h2>Try it</h2>
<p>Open this article in the editor, move the image to the left, add another
one full-width, save, and download the EPUB again.</p>"""
        db.execute("UPDATE media SET body = ? WHERE media_id = ?", (body, media_id))
        db.execute("INSERT INTO media_authors VALUES (?, ?)", (media_id, author_id))
        db.execute(
            "INSERT INTO media_assets (media_id, file_path, alt_text, caption) VALUES (?, ?, ?, ?)",
            (media_id, f"media/{media_id}/images/sample.svg",
             "Sample artwork", "Sample artwork, floated right."))
        db.commit()
    db.close()


def fetch_article(media_id):
    db = get_db()
    row = db.execute("SELECT * FROM media WHERE media_id = ?", (media_id,)).fetchone()
    if row is None:
        db.close()
        abort(404)
    authors = db.execute(
        """SELECT a.display_name FROM accounts a
           JOIN media_authors ma USING (account_id) WHERE ma.media_id = ?""",
        (media_id,)).fetchall()
    db.close()
    article = dict(row)
    article["authors"] = [a["display_name"] for a in authors]
    return article

# ------------------------------------------------------------- sanitizing
# Allowlist sanitizer; output is XHTML-safe so the same body can go into EPUB.

ALLOWED_TAGS = {"p", "br", "strong", "em", "b", "i", "u", "s", "h2", "h3", "h4",
                "blockquote", "ul", "ol", "li", "a", "figure", "figcaption",
                "img", "hr", "div", "span"}
VOID_TAGS = {"br", "hr", "img"}
ALLOWED_FIGURE_CLASSES = {"img-left", "img-right", "img-full"}
DROP_CONTENT_TAGS = {"script", "style", "iframe", "object", "embed", "form"}


class Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.drop_depth = 0

    def _attrs(self, tag, attrs):
        keep = {}
        for name, value in attrs:
            value = value or ""
            if tag == "a" and name == "href" and re.match(
                    r"(https?://|mailto:|/|#)", value):
                keep[name] = value
            elif tag == "img" and name in ("src", "alt") and not (
                    name == "src" and value.lower().startswith(("javascript:", "data:text"))):
                keep[name] = value
            elif tag == "figure" and name == "class" and value in ALLOWED_FIGURE_CLASSES:
                keep[name] = value
        return "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in keep.items())

    def handle_starttag(self, tag, attrs):
        if tag in DROP_CONTENT_TAGS:
            self.drop_depth += 1
            return
        if self.drop_depth or tag not in ALLOWED_TAGS:
            return
        if tag in VOID_TAGS:
            self.out.append(f"<{tag}{self._attrs(tag, attrs)}/>")
        else:
            self.out.append(f"<{tag}{self._attrs(tag, attrs)}>")

    def handle_endtag(self, tag):
        if tag in DROP_CONTENT_TAGS:
            self.drop_depth = max(0, self.drop_depth - 1)
            return
        if self.drop_depth or tag not in ALLOWED_TAGS or tag in VOID_TAGS:
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.drop_depth:
            self.out.append(html.escape(data))


def sanitize(body_html):
    parser = Sanitizer()
    parser.feed(body_html or "")
    parser.close()
    return "".join(parser.out).strip()

# ------------------------------------------------------------------- EPUB

EPUB_CSS = """
body { font-family: Georgia, serif; line-height: 1.6; }
h1 { font-size: 1.6em; } h2 { font-size: 1.3em; } h3 { font-size: 1.1em; }
figure { margin: 1em 0; text-align: center; }
figure img { max-width: 100%; }
figcaption { font-size: 0.85em; color: #555; margin-top: 0.4em; }
.img-left { float: left; width: 45%; margin: 0.4em 1em 0.8em 0; }
.img-right { float: right; width: 45%; margin: 0.4em 0 0.8em 1em; }
.img-full { width: 100%; }
blockquote { border-left: 3px solid #ccc; margin-left: 0; padding-left: 1em; color: #444; }
.byline { color: #666; font-size: 0.9em; }
"""

LOCAL_IMG_RE = re.compile(r'src="/media-files/(\d+)/images/([^"]+)"')


def build_epub(article):
    """Package the article's stored HTML + images into media/<id>/article.epub."""
    media_id = article["media_id"]
    out_path = MEDIA_DIR / str(media_id) / "article.epub"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    book = epub.EpubBook()
    book.set_identifier(f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, 'barammadang-' + str(media_id))}")
    book.set_title(article["title"])
    book.set_language("en")
    for name in article["authors"]:
        book.add_author(name)

    css = epub.EpubItem(uid="style", file_name="style/article.css",
                        media_type="text/css", content=EPUB_CSS)
    book.add_item(css)

    def bundle_image(match):
        img_id, filename = match.group(1), match.group(2)
        path = MEDIA_DIR / img_id / "images" / filename
        if path.is_file():
            ext = filename.rsplit(".", 1)[-1].lower()
            item = epub.EpubItem(
                uid=f"img-{filename}", file_name=f"images/{filename}",
                media_type=IMAGE_MEDIA_TYPES.get(ext, "image/jpeg"),
                content=path.read_bytes())
            book.add_item(item)
            return f'src="images/{filename}"'
        return match.group(0)

    body = LOCAL_IMG_RE.sub(bundle_image, article["body"] or "")
    byline = ", ".join(article["authors"])
    date = article["publication_date"] or ""
    chapter = epub.EpubHtml(title=article["title"], file_name="article.xhtml", lang="en")
    chapter.content = (
        f"<h1>{html.escape(article['title'])}</h1>"
        f'<p class="byline">{html.escape(byline)}'
        f'{" · " + html.escape(date) if date else ""}</p>{body}')
    chapter.add_item(css)
    book.add_item(chapter)
    book.toc = (chapter,)
    book.spine = ["nav", chapter]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    epub.write_epub(str(out_path), book)
    return out_path


def epub_is_fresh(article, path):
    if not path.is_file():
        return False
    try:
        updated = datetime.fromisoformat(article["updated_at"]).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return False
    return path.stat().st_mtime >= updated.timestamp()

# ------------------------------------------------------------------ routes

@app.route("/")
def index():
    db = get_db()
    rows = db.execute(
        """SELECT m.*, GROUP_CONCAT(a.display_name, ', ') AS author_names
           FROM media m
           LEFT JOIN media_authors ma USING (media_id)
           LEFT JOIN accounts a USING (account_id)
           GROUP BY m.media_id ORDER BY m.created_at DESC""").fetchall()
    db.close()
    return render_template("index.html", articles=[dict(r) for r in rows])


@app.route("/new", methods=["POST"])
def new_article():
    db = get_db()
    cur = db.execute(
        """INSERT INTO media (type, title, body, status, publication_date)
           VALUES ('article', 'Untitled article', '<p></p>', 'draft', date('now'))""")
    db.commit()
    media_id = cur.lastrowid
    db.close()
    return redirect(url_for("edit", media_id=media_id))


@app.route("/edit/<int:media_id>")
def edit(media_id):
    return render_template("edit.html", article=fetch_article(media_id))


@app.route("/save/<int:media_id>", methods=["POST"])
def save(media_id):
    data = request.get_json(force=True)
    db = get_db()
    if db.execute("SELECT 1 FROM media WHERE media_id = ?", (media_id,)).fetchone() is None:
        db.close()
        abort(404)
    db.execute(
        """UPDATE media SET title = ?, category = ?, body = ?, status = ?,
           publication_date = ?, updated_at = datetime('now') WHERE media_id = ?""",
        (data.get("title", "Untitled article").strip() or "Untitled article",
         data.get("category", "").strip() or None,
         sanitize(data.get("body", "")),
         "published" if data.get("status") == "published" else "draft",
         data.get("publication_date") or None,
         media_id))
    author_name = data.get("author", "").strip()
    db.execute("DELETE FROM media_authors WHERE media_id = ?", (media_id,))
    if author_name:
        row = db.execute("SELECT account_id FROM accounts WHERE display_name = ?",
                         (author_name,)).fetchone()
        if row is None:
            row = db.execute("INSERT INTO accounts (display_name) VALUES (?)",
                             (author_name,))
            account_id = row.lastrowid
        else:
            account_id = row["account_id"]
        db.execute("INSERT INTO media_authors VALUES (?, ?)", (media_id, account_id))
    db.commit()
    db.close()
    return jsonify(ok=True, saved_at=datetime.now().strftime("%H:%M:%S"))


@app.route("/upload-image/<int:media_id>", methods=["POST"])
def upload_image(media_id):
    fetch_article(media_id)  # 404s for unknown article
    file = request.files.get("image")
    if file is None or "." not in file.filename:
        return jsonify(error="no image"), 400
    ext = file.filename.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        return jsonify(error=f"file type .{ext} not allowed"), 400
    filename = f"{uuid.uuid4().hex[:12]}.{ext}"
    img_dir = MEDIA_DIR / str(media_id) / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    file.save(img_dir / filename)
    db = get_db()
    db.execute(
        "INSERT INTO media_assets (media_id, file_path) VALUES (?, ?)",
        (media_id, f"media/{media_id}/images/{filename}"))
    db.commit()
    db.close()
    return jsonify(url=f"/media-files/{media_id}/images/{filename}")


@app.route("/article/<int:media_id>")
def article(media_id):
    return render_template("article.html", article=fetch_article(media_id))


@app.route("/article/<int:media_id>/delete", methods=["POST"])
def delete_article(media_id):
    fetch_article(media_id)
    db = get_db()
    db.execute("DELETE FROM media WHERE media_id = ?", (media_id,))
    db.commit()
    db.close()
    shutil.rmtree(MEDIA_DIR / str(media_id), ignore_errors=True)
    return redirect(url_for("index"))


@app.route("/article/<int:media_id>.epub")
def download_epub(media_id):
    art = fetch_article(media_id)
    path = MEDIA_DIR / str(media_id) / "article.epub"
    if not epub_is_fresh(art, path):
        path = build_epub(art)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", art["title"]).strip("-").lower() or "article"
    return send_file(path, as_attachment=True, download_name=f"{slug}.epub",
                     mimetype="application/epub+zip")


@app.route("/media-files/<path:relpath>")
def media_files(relpath):
    return send_from_directory(MEDIA_DIR, relpath)


init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
