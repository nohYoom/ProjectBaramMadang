"""BaramMadang prototype: in-browser article editor + EPUB export.

Source of truth is sanitized HTML in SQLite (media.body) with images on disk
under media/<id>/images/. The web page renders that HTML responsively;
"Download EPUB" packages the same HTML + CSS + images with EbookLib.

Prototype scope: no auth yet (author is a typed display name), articles only.
Run:  pip install -r requirements.txt && python app.py
"""
import functools
import html
import json
import os
import secrets
import urllib.parse
import urllib.request
import re
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from ebooklib import epub
from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, send_file, send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("BARAM_DB", BASE_DIR / "barammadang.db"))
MEDIA_DIR = Path(os.environ.get("BARAM_MEDIA", BASE_DIR / "media"))

def load_properties(path=None):
    """Parse site.properties (key=value, # comments). Local-only config:
    school/newsletter names, leader account, server bind. Gitignored."""
    path = path or (BASE_DIR / "site.properties")
    props = {}
    if Path(path).is_file():
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                props[key.strip()] = value.strip()
    return props


PROPERTIES = load_properties()

def load_env():
    env_file = BASE_DIR / ".env"
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


load_env()
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB uploads (zine PDFs)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


def secret_key():
    if os.environ.get("BARAM_SECRET"):
        return os.environ["BARAM_SECRET"]
    key_file = BASE_DIR / ".secret_key"
    if not key_file.is_file():
        key_file.write_text(secrets.token_hex(32))
    return key_file.read_text().strip()


app.secret_key = secret_key()

# Hardcoded founder account, passed from leader to leader of the after-school
# program. It can assign administrator (editor/admin) accounts, which are the
# only accounts allowed to upload. Override the password in .env if the site
# ever leaves the local network: BARAM_ADMIN_PASSWORD=...
ADMIN_USERNAME = PROPERTIES.get("admin.username", "admin")
ADMIN_PASSWORD = (PROPERTIES.get("admin.password")
                  or os.environ.get("BARAM_ADMIN_PASSWORD", "barammadang-admin"))
UPLOAD_ROLES = ("editor", "admin")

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
    cols = [r[1] for r in db.execute("PRAGMA table_info(media)")]
    if "excerpt" not in cols:
        db.execute("ALTER TABLE media ADD COLUMN excerpt TEXT")
    acols = [r[1] for r in db.execute("PRAGMA table_info(accounts)")]
    for col, ddl in [("username", "TEXT"), ("password_hash", "TEXT")]:
        if col not in acols:
            db.execute(f"ALTER TABLE accounts ADD COLUMN {col} {ddl}")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_username "
               "ON accounts(username) WHERE username IS NOT NULL")
    table_sql = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='accounts'"
    ).fetchone()[0]
    if "'admin'" not in table_sql:  # widen the role CHECK on older DBs
        db.execute("PRAGMA foreign_keys = OFF")
        db.executescript("""
            ALTER TABLE accounts RENAME TO accounts_old;
            CREATE TABLE accounts (
                account_id INTEGER PRIMARY KEY,
                google_sub TEXT UNIQUE, username TEXT UNIQUE, password_hash TEXT,
                display_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'contributor'
                    CHECK (role IN ('reader', 'contributor', 'editor', 'admin')),
                created_at TEXT NOT NULL DEFAULT (datetime('now')));
            INSERT INTO accounts (account_id, google_sub, username, password_hash,
                                  display_name, role, created_at)
                SELECT account_id, google_sub, username, password_hash,
                       display_name, role, created_at FROM accounts_old;
            DROP TABLE accounts_old;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_username
                ON accounts(username) WHERE username IS NOT NULL;
        """)
        db.execute("PRAGMA foreign_keys = ON")
    # The hardcoded founder account always exists and is always admin
    db.execute(
        "INSERT INTO accounts (display_name, username, role) VALUES (?, ?, 'admin') "
        "ON CONFLICT(username) DO UPDATE SET role = 'admin'",
        ("BaramMadang Leader", ADMIN_USERNAME))
    db.commit()
    for key, value, desc in [
        ("site_title", "바람마당 BaramMadang", "Shown in the header"),
        ("site_tagline", "School newsletter", "Shown under the title"),
        ("school_name", "", "School name, shown in the header"),
        ("categories", "school,science,arts,sports,opinion", "Comma-separated filter list"),
    ]:
        db.execute("INSERT OR IGNORE INTO constant VALUES (?, ?, ?)", (key, value, desc))
    db.commit()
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
        # Sample image + zine so the grid shows every media type from the diagram
        cur = db.execute(
            """INSERT INTO media (type, title, category, excerpt, file_path, original_name,
                                  status, publication_date)
               VALUES ('image', 'Campus artwork', 'arts', 'Sample image post.',
                       ?, 'sample.svg', 'published', date('now'))""",
            (f"media/{media_id}/images/sample.svg",))
        db.execute("INSERT INTO media_authors VALUES (?, ?)", (cur.lastrowid, author_id))
        cur = db.execute(
            """INSERT INTO media (type, title, category, excerpt, body, status, publication_date)
               VALUES ('zine', 'Welcome issue (EPUB zine)', 'school',
                       'The welcome article packaged as a zine.', '', 'published', date('now'))""")
        zine_id = cur.lastrowid
        db.execute("INSERT INTO media_authors VALUES (?, ?)", (zine_id, author_id))
        db.commit()
        zine = fetch_article(zine_id)
        zine.update(title="Welcome to the new BaramMadang", body=body,
                    authors=["Test Author"])
        epub_path = build_epub(zine)
        db.execute("UPDATE media SET file_path = ?, original_name = 'welcome-issue.epub' "
                   "WHERE media_id = ?",
                   (f"media/{zine_id}/article.epub", zine_id))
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

def get_constants():
    db = get_db()
    rows = db.execute("SELECT key, value FROM constant").fetchall()
    db.close()
    consts = {r["key"]: r["value"] for r in rows}
    for prop_key, const_key in [("site.title", "site_title"),
                                ("site.tagline", "site_tagline"),
                                ("school.name", "school_name"),
                                ("site.categories", "categories")]:
        if PROPERTIES.get(prop_key):
            consts[const_key] = PROPERTIES[prop_key]
    consts.setdefault("site_title", "BaramMadang")
    consts.setdefault("school_name", "")
    consts["category_list"] = [c.strip() for c in
                               consts.get("categories", "").split(",") if c.strip()]
    return consts


@app.context_processor
def inject_constants():
    return {"consts": get_constants()}


def media_url(path):
    """'media/3/file.pdf' -> '/media-files/3/file.pdf'"""
    if not path:
        return None
    return "/" + path.replace("media/", "media-files/", 1)


def excerpt_of(article):
    if article.get("excerpt"):
        return article["excerpt"]
    text = re.sub(r"<[^>]+>", " ", article.get("body") or "")
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    return text[:160] + ("…" if len(text) > 160 else "")


def decorate(article):
    article["file_url"] = media_url(article.get("file_path"))
    article["cover_url"] = media_url(article.get("cover_path")) or (
        article["file_url"] if article["type"] == "image" else None)
    article["excerpt_text"] = excerpt_of(article)
    return article


def get_or_create_author(db, display_name):
    row = db.execute("SELECT account_id FROM accounts WHERE display_name = ?",
                     (display_name,)).fetchone()
    if row:
        return row["account_id"]
    return db.execute("INSERT INTO accounts (display_name) VALUES (?)",
                      (display_name,)).lastrowid


def save_upload(file, media_id, stem, allowed_exts):
    if file is None or "." not in (file.filename or ""):
        return None, None
    ext = file.filename.rsplit(".", 1)[-1].lower()
    if ext not in allowed_exts:
        abort(400, f"file type .{ext} not allowed here")
    folder = MEDIA_DIR / str(media_id)
    folder.mkdir(parents=True, exist_ok=True)
    filename = f"{stem}.{ext}"
    file.save(folder / filename)
    return f"media/{media_id}/{filename}", file.filename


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

# -------------------------------------------------------------------- auth

def current_user():
    if "user" not in g:
        g.user = None
        account_id = session.get("account_id")
        if account_id:
            db = get_db()
            row = db.execute("SELECT * FROM accounts WHERE account_id = ?",
                             (account_id,)).fetchone()
            db.close()
            g.user = dict(row) if row else None
    return g.user


@app.context_processor
def inject_user():
    return {"user": current_user(),
            "csrf_token": session.setdefault("csrf_token", secrets.token_hex(16)),
            "google_enabled": bool(os.environ.get("GOOGLE_CLIENT_ID")
                                   and os.environ.get("GOOGLE_CLIENT_SECRET"))}


@app.before_request
def csrf_protect():
    if request.method == "POST":
        sent = request.headers.get("X-CSRFToken") or request.form.get("csrf_token", "")
        if not secrets.compare_digest(sent, session.get("csrf_token", "")):
            abort(400, "bad CSRF token")


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def editor_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect(url_for("login", next=request.path))
        if user["role"] not in UPLOAD_ROLES:
            abort(403, "administrators only")
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect(url_for("login", next=request.path))
        if user["role"] != "admin":
            abort(403, "the leader account only")
        return view(*args, **kwargs)
    return wrapped


# Uploading is for administrator accounts (editor/admin) assigned by the leader
upload_required = editor_required


def can_edit(article):
    user = current_user()
    if user is None:
        return False
    if user["role"] in UPLOAD_ROLES:
        return True
    db = get_db()
    row = db.execute("SELECT 1 FROM media_authors WHERE media_id = ? AND account_id = ?",
                     (article["media_id"], user["account_id"])).fetchone()
    db.close()
    return row is not None


def require_can_edit(article):
    if not can_edit(article):
        abort(403, "only the author or an editor can change this")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        display = request.form.get("display_name", "").strip()
        password = request.form.get("password", "")
        if not username or not display or len(password) < 6:
            flash("Username, display name, and a 6+ character password are required.")
            return render_template("register.html"), 400
        db = get_db()
        if username == ADMIN_USERNAME or db.execute(
                "SELECT 1 FROM accounts WHERE username = ?", (username,)).fetchone():
            db.close(); flash("That username is taken.")
            return render_template("register.html"), 400
        role = "contributor"
        # Claim a placeholder account with the same display name (e.g. seed author)
        row = db.execute("SELECT account_id FROM accounts WHERE display_name = ? "
                         "AND username IS NULL AND google_sub IS NULL", (display,)).fetchone()
        if row:
            account_id = row["account_id"]
            db.execute("UPDATE accounts SET username = ?, password_hash = ?, role = ? "
                       "WHERE account_id = ?",
                       (username, generate_password_hash(password), role, account_id))
        else:
            account_id = db.execute(
                "INSERT INTO accounts (display_name, username, password_hash, role) "
                "VALUES (?, ?, ?, ?)",
                (display, username, generate_password_hash(password), role)).lastrowid
        db.commit(); db.close()
        session["account_id"] = account_id
        return redirect(url_for("index"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        db = get_db()
        row = db.execute("SELECT * FROM accounts WHERE username = ?", (username,)).fetchone()
        db.close()
        hardcoded = (username == ADMIN_USERNAME
                     and secrets.compare_digest(password, ADMIN_PASSWORD))
        if row and (hardcoded or (username != ADMIN_USERNAME and row["password_hash"]
                    and check_password_hash(row["password_hash"], password))):
            session["account_id"] = row["account_id"]
            nxt = request.form.get("next", "")
            return redirect(nxt if nxt.startswith("/") else url_for("index"))
        flash("Wrong username or password.")
        return render_template("login.html"), 401
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.pop("account_id", None)
    return redirect(url_for("index"))


@app.route("/login/google")
def login_google():
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    if not client_id:
        abort(404, "Google sign-in not configured")
    state = secrets.token_urlsafe(16)
    session["oauth_state"] = state
    params = {
        "client_id": client_id,
        "redirect_uri": url_for("google_callback", _external=True),
        "response_type": "code", "scope": "openid email profile", "state": state,
    }
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?"
                    + urllib.parse.urlencode(params))


@app.route("/auth/google/callback")
def google_callback():
    if request.args.get("state") != session.pop("oauth_state", None):
        abort(400, "bad OAuth state")
    data = urllib.parse.urlencode({
        "code": request.args.get("code", ""),
        "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
        "redirect_uri": url_for("google_callback", _external=True),
        "grant_type": "authorization_code",
    }).encode()
    try:
        with urllib.request.urlopen(
                "https://oauth2.googleapis.com/token", data=data, timeout=10) as res:
            token = json.load(res)["access_token"]
        req = urllib.request.Request(
            "https://openidconnect.googleapis.com/v1/userinfo",
            headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as res:
            info = json.load(res)
    except Exception:
        flash("Google sign-in failed.")
        return redirect(url_for("login"))
    db = get_db()
    row = db.execute("SELECT account_id FROM accounts WHERE google_sub = ?",
                     (info["sub"],)).fetchone()
    if row:
        account_id = row["account_id"]
    else:
        account_id = db.execute(
            "INSERT INTO accounts (display_name, google_sub, role) VALUES (?, ?, ?)",
            (info.get("name") or info.get("email", "Google user").split("@")[0],
             info["sub"], "contributor")).lastrowid
        db.commit()
    db.close()
    session["account_id"] = account_id
    return redirect(url_for("index"))


# ------------------------------------------------------------------ routes

@app.route("/")
def index():
    type_filter = request.args.get("type", "")
    category = request.args.get("category", "")
    query = request.args.get("q", "").strip()
    show_drafts = request.args.get("drafts") == "1" and current_user() is not None
    sql = """SELECT m.*, GROUP_CONCAT(a.display_name, ', ') AS author_names
             FROM media m
             LEFT JOIN media_authors ma USING (media_id)
             LEFT JOIN accounts a USING (account_id)
             WHERE 1 = 1"""
    params = []
    if not show_drafts:
        sql += " AND m.status = 'published'"
    if type_filter in ("article", "image", "zine"):
        sql += " AND m.type = ?"; params.append(type_filter)
    if category:
        sql += " AND m.category = ?"; params.append(category)
    if query:
        sql += " AND (m.title LIKE ? OR m.body LIKE ? OR m.excerpt LIKE ?)"
        params += [f"%{query}%"] * 3
    sql += " GROUP BY m.media_id ORDER BY m.publication_date DESC, m.created_at DESC"
    db = get_db()
    rows = db.execute(sql, params).fetchall()
    db.close()
    articles = [decorate(dict(r)) for r in rows]
    if query:  # also match author names
        articles = [a for a in articles
                    if query.lower() in (a["title"] + (a["body"] or "") +
                                         (a["author_names"] or "")).lower()]
    return render_template("index.html", articles=articles,
                           type_filter=type_filter, category=category,
                           query=query, show_drafts=show_drafts)


@app.route("/new", methods=["POST"])
@upload_required
def new_article():
    db = get_db()
    cur = db.execute(
        """INSERT INTO media (type, title, body, status, publication_date)
           VALUES ('article', 'Untitled article', '<p></p>', 'draft', date('now'))""")
    media_id = cur.lastrowid
    db.execute("INSERT INTO media_authors VALUES (?, ?)",
               (media_id, current_user()["account_id"]))
    db.commit()
    db.close()
    return redirect(url_for("edit", media_id=media_id))


@app.route("/edit/<int:media_id>")
@login_required
def edit(media_id):
    art = fetch_article(media_id)
    require_can_edit(art)
    return render_template("edit.html", article=art)


@app.route("/save/<int:media_id>", methods=["POST"])
@login_required
def save(media_id):
    require_can_edit(fetch_article(media_id))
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
    if current_user()["role"] not in UPLOAD_ROLES:
        author_name = current_user()["display_name"]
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
@login_required
def upload_image(media_id):
    require_can_edit(fetch_article(media_id))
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
@app.route("/media/<int:media_id>")
def article(media_id):
    art = fetch_article(media_id)
    if art["status"] == "draft" and not can_edit(art):
        abort(404)
    return render_template("media.html", article=decorate(art))


@app.route("/article/<int:media_id>/delete", methods=["POST"])
@login_required
def delete_article(media_id):
    require_can_edit(fetch_article(media_id))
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


ZINE_EXTS = {"pdf", "epub"}


@app.route("/new-media", methods=["GET", "POST"])
@upload_required
def new_media():
    if request.method == "GET":
        db = get_db()
        authors = db.execute("SELECT * FROM accounts ORDER BY display_name").fetchall()
        db.close()
        return render_template("new_media.html", authors=[dict(a) for a in authors])
    form = request.form
    media_type = form.get("type", "article")
    if media_type not in ("article", "image", "zine"):
        abort(400, "unknown media type")
    db = get_db()
    cur = db.execute(
        """INSERT INTO media (type, title, category, excerpt, body, status, publication_date)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (media_type, form.get("title", "").strip() or "Untitled",
         form.get("category", "").strip() or None,
         form.get("excerpt", "").strip() or None,
         "<p></p>" if media_type == "article" else "",
         "published" if form.get("status") == "published" else "draft",
         form.get("publication_date") or None))
    media_id = cur.lastrowid
    author_name = form.get("author", "").strip()
    if current_user()["role"] not in UPLOAD_ROLES or not author_name:
        author_name = current_user()["display_name"]
    db.execute("INSERT INTO media_authors VALUES (?, ?)",
               (media_id, get_or_create_author(db, author_name)))
    db.commit(); db.close()
    allowed = ALLOWED_IMAGE_EXTS if media_type == "image" else ZINE_EXTS
    file_path, original = save_upload(request.files.get("file"), media_id, "file", allowed)
    cover_path, _ = save_upload(request.files.get("cover"), media_id, "cover",
                                ALLOWED_IMAGE_EXTS)
    if file_path or cover_path:
        db = get_db()
        db.execute("UPDATE media SET file_path = COALESCE(?, file_path), "
                   "original_name = COALESCE(?, original_name), "
                   "cover_path = COALESCE(?, cover_path) WHERE media_id = ?",
                   (file_path, original, cover_path, media_id))
        db.commit(); db.close()
    if media_type == "article":
        return redirect(url_for("edit", media_id=media_id))
    return redirect(url_for("article", media_id=media_id))


@app.route("/media/<int:media_id>/edit-meta", methods=["GET", "POST"])
@login_required
def edit_meta(media_id):
    art = fetch_article(media_id)
    require_can_edit(art)
    if request.method == "GET":
        return render_template("edit_meta.html", article=decorate(art))
    form = request.form
    db = get_db()
    db.execute(
        """UPDATE media SET title = ?, category = ?, excerpt = ?, status = ?,
           publication_date = ?, updated_at = datetime('now') WHERE media_id = ?""",
        (form.get("title", "").strip() or art["title"],
         form.get("category", "").strip() or None,
         form.get("excerpt", "").strip() or None,
         "published" if form.get("status") == "published" else "draft",
         form.get("publication_date") or None, media_id))
    author_name = form.get("author", "").strip()
    if current_user()["role"] in UPLOAD_ROLES and author_name:
        db.execute("DELETE FROM media_authors WHERE media_id = ?", (media_id,))
        db.execute("INSERT INTO media_authors VALUES (?, ?)",
                   (media_id, get_or_create_author(db, author_name)))
    db.commit(); db.close()
    allowed = ALLOWED_IMAGE_EXTS if art["type"] == "image" else ZINE_EXTS
    file_path, original = save_upload(request.files.get("file"), media_id, "file", allowed)
    cover_path, _ = save_upload(request.files.get("cover"), media_id, "cover",
                                ALLOWED_IMAGE_EXTS)
    if file_path or cover_path:
        db = get_db()
        db.execute("UPDATE media SET file_path = COALESCE(?, file_path), "
                   "original_name = COALESCE(?, original_name), "
                   "cover_path = COALESCE(?, cover_path) WHERE media_id = ?",
                   (file_path, original, cover_path, media_id))
        db.commit(); db.close()
    return redirect(url_for("article", media_id=media_id))


@app.route("/authors", methods=["GET", "POST"])
def authors():
    db = get_db()
    if request.method == "POST":
        if current_user() is None:
            db.close(); return redirect(url_for("login"))
        if current_user()["role"] not in UPLOAD_ROLES:
            db.close(); abort(403, "administrators only")
        name = request.form.get("display_name", "").strip()
        if name:
            db.execute(
                "INSERT OR IGNORE INTO accounts (display_name, google_sub, role) "
                "VALUES (?, ?, ?)",
                (name, request.form.get("google_account_id", "").strip() or None,
                 request.form.get("role", "contributor")))
            db.commit()
        db.close()
        return redirect(url_for("authors"))
    rows = db.execute(
        """SELECT a.*, COUNT(ma.media_id) AS contribution_count
           FROM accounts a LEFT JOIN media_authors ma USING (account_id)
           GROUP BY a.account_id ORDER BY a.display_name""").fetchall()
    db.close()
    return render_template("authors.html", authors=[dict(r) for r in rows])


@app.route("/authors/<int:account_id>", methods=["GET", "POST"])
def author_page(account_id):
    db = get_db()
    account = db.execute("SELECT * FROM accounts WHERE account_id = ?",
                         (account_id,)).fetchone()
    if account is None:
        db.close(); abort(404)
    if request.method == "POST":
        user = current_user()
        if user is None:
            db.close(); return redirect(url_for("login"))
        if user["role"] not in UPLOAD_ROLES and user["account_id"] != account_id:
            db.close(); abort(403, "you can only edit your own account")
        new_role = (request.form.get("role", account["role"])
                    if user["role"] == "admin" else account["role"])
        if account["username"] == ADMIN_USERNAME:
            new_role = "admin"  # the founder account can never be demoted
        db.execute(
            "UPDATE accounts SET display_name = ?, google_sub = ?, role = ? "
            "WHERE account_id = ?",
            (request.form.get("display_name", "").strip() or account["display_name"],
             request.form.get("google_account_id", "").strip() or None,
             new_role, account_id))
        db.commit(); db.close()
        return redirect(url_for("author_page", account_id=account_id))
    rows = db.execute(
        """SELECT m.* FROM media m JOIN media_authors ma USING (media_id)
           WHERE ma.account_id = ?
           ORDER BY m.publication_date DESC, m.created_at DESC""",
        (account_id,)).fetchall()
    db.close()
    return render_template("author.html", account=dict(account),
                           articles=[decorate(dict(r)) for r in rows])


@app.route("/admin", methods=["GET", "POST"])
@admin_required
def admin_panel():
    db = get_db()
    if request.method == "POST":
        account_id = request.form.get("account_id", type=int)
        role = request.form.get("role", "")
        if role in ("reader", "contributor", "editor", "admin"):
            db.execute(
                "UPDATE accounts SET role = ? WHERE account_id = ? AND username != ?",
                (role, account_id, ADMIN_USERNAME))
            db.commit()
        db.close()
        return redirect(url_for("admin_panel"))
    rows = db.execute(
        """SELECT a.*, COUNT(ma.media_id) AS contribution_count
           FROM accounts a LEFT JOIN media_authors ma USING (account_id)
           GROUP BY a.account_id ORDER BY a.role, a.display_name""").fetchall()
    db.close()
    return render_template("admin.html", accounts=[dict(r) for r in rows],
                           admin_username=ADMIN_USERNAME)


@app.route("/settings", methods=["GET", "POST"])
@editor_required
def settings():
    if request.method == "POST":
        db = get_db()
        for key in ("site_title", "site_tagline", "school_name", "categories"):
            if key in request.form:
                db.execute("INSERT INTO constant (key, value) VALUES (?, ?) "
                           "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                           (key, request.form[key].strip()))
        db.commit(); db.close()
        return redirect(url_for("settings"))
    return render_template("settings.html")


@app.route("/media-files/<path:relpath>")
def media_files(relpath):
    return send_from_directory(MEDIA_DIR, relpath)


init_db()

if __name__ == "__main__":
    app.run(host=PROPERTIES.get("server.host", "127.0.0.1"),
            port=int(PROPERTIES.get("server.port", "5000")), debug=True)
