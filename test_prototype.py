"""Smoke tests: python test_prototype.py (uses a temp DB/media dir)."""
import io
import os
import tempfile
import zipfile
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ["BARAM_DB"] = str(Path(tmp) / "test.db")
os.environ["BARAM_MEDIA"] = str(Path(tmp) / "media")

import app as baram  # noqa: E402

client = baram.app.test_client()

import re
def csrf():
    page = client.get("/login")
    return re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()

def post(url, **kw):
    data = kw.get("data")
    if isinstance(data, dict):
        data = dict(data); data.setdefault("csrf_token", csrf()); kw["data"] = data
    else:
        kw.setdefault("headers", {})["X-CSRFToken"] = csrf()
    return client.post(url, **kw)

# --- auth: unauthenticated is locked out, first user becomes editor ---
anon = baram.app.test_client()
assert anon.get("/new-media").status_code == 302
assert b"Sign in with Google" not in anon.get("/login").data  # not configured
res = post("/register", data={"username": "testauthor", "display_name": "Test Author",
                              "password": "secret1"})
assert res.status_code == 302, res.data
db = baram.get_db()
row = db.execute("SELECT role, password_hash FROM accounts WHERE username='testauthor'").fetchone()
db.close()
assert row["role"] == "contributor" and row["password_hash"] != "secret1"
assert post("/logout").status_code == 302
assert post("/login", data={"username": "testauthor", "password": "wrong"}).status_code == 401
assert post("/login", data={"username": "testauthor", "password": "secret1"}).status_code == 302
# Contributor cannot upload until the leader assigns an administrator role
assert client.get("/new-media").status_code == 403
assert post("/logout").status_code == 302
assert post("/login", data={"username": "admin", "password": "wrong"}).status_code == 401
assert post("/login", data={"username": "admin",
                            "password": "barammadang-admin"}).status_code == 302
assert b"Leader admin" in client.get("/admin").data
db = baram.get_db()
ta_id = db.execute("SELECT account_id FROM accounts WHERE username='testauthor'").fetchone()[0]
db.close()
assert post("/admin", data={"account_id": ta_id, "role": "editor"}).status_code == 302
# Leader account cannot be demoted
db = baram.get_db()
admin_id = db.execute("SELECT account_id FROM accounts WHERE username='admin'").fetchone()[0]
db.close()
post("/admin", data={"account_id": admin_id, "role": "reader"})
db = baram.get_db()
assert db.execute("SELECT role FROM accounts WHERE username='admin'").fetchone()[0] == "admin"
db.close()
assert post("/logout").status_code == 302
assert post("/login", data={"username": "testauthor", "password": "secret1"}).status_code == 302

# Seeded sample article exists and renders
page = client.get("/")
assert page.status_code == 200 and b"Welcome to the new BaramMadang" in page.data
article = client.get("/article/1")
assert b"img-right" in article.data and b"Download EPUB" in article.data

# Editor page loads
assert client.get("/edit/1").status_code == 200

# Save sanitizes scripts/handlers but keeps figure placement
res = post("/save/1", json={
    "title": "Edited title", "author": "Test Author", "category": "school",
    "publication_date": "2026-12-28", "status": "published",
    "body": ('<p onclick="evil()">Hello <script>alert(1)</script><strong>world</strong></p>'
             '<figure class="img-left"><img src="/media-files/1/images/sample.svg" '
             'alt="x" onerror="evil()"><figcaption>cap</figcaption></figure>'),
})
assert res.status_code == 200
body = baram.fetch_article(1)["body"]
assert "script" not in body and "onclick" not in body and "onerror" not in body
assert 'class="img-left"' in body and "<strong>world</strong>" in body

# Image upload: ok type accepted, bad type rejected
png = io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
res = post("/upload-image/1", data={"image": (png, "pic.png")},
                  content_type="multipart/form-data")
assert res.status_code == 200 and res.get_json()["url"].endswith(".png")
res = post("/upload-image/1", data={"image": (io.BytesIO(b"x"), "evil.exe")},
                  content_type="multipart/form-data")
assert res.status_code == 400

# EPUB export: valid zip, mimetype first, contains chapter/css/image, img rewritten
res = client.get("/article/1.epub")
assert res.status_code == 200
z = zipfile.ZipFile(io.BytesIO(res.data))
names = z.namelist()
assert names[0] == "mimetype", names
assert z.read("mimetype") == b"application/epub+zip"
assert any(n.endswith("article.xhtml") for n in names), names
assert any(n.endswith("images/sample.svg") for n in names), names
chapter = z.read([n for n in names if n.endswith("article.xhtml")][0]).decode()
assert 'src="images/sample.svg"' in chapter and "Edited title" in chapter
assert "/media-files/" not in chapter

# New draft + delete
res = post("/new")
assert res.status_code == 302 and "/edit/" in res.headers["Location"]
new_id = int(res.headers["Location"].rsplit("/", 1)[1])
assert post(f"/article/{new_id}/delete").status_code == 302
assert client.get(f"/article/{new_id}").status_code == 404

print("ALL TESTS PASSED")

# --- v1: full diagram (media types, accounts, filter, constant) ---
# Seed has article + image + zine; grid + filters work
home = client.get("/")
assert b"Campus artwork" in home.data and b"Welcome issue" in home.data
assert b"Campus artwork" in client.get("/?type=image").data
assert b"Campus artwork" not in client.get("/?type=article").data
assert b"Welcome issue" in client.get("/?q=welcome").data
assert b"Campus artwork" in client.get("/?category=arts").data

# Create image media with upload
res = post("/new-media", data={
    "type": "image", "title": "Robotics photo", "author": "Test Author",
    "category": "science", "excerpt": "Our robot.", "status": "published",
    "file": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 32), "robot.png"),
}, content_type="multipart/form-data")
assert res.status_code == 302
img_id = int(res.headers["Location"].rsplit("/", 1)[1])
detail = client.get(f"/media/{img_id}")
assert b"Robotics photo" in detail.data and b"file.png" in detail.data

# Create zine media (PDF), detail embeds it
res = post("/new-media", data={
    "type": "zine", "title": "May issue", "author": "New Writer",
    "category": "school", "status": "published",
    "file": (io.BytesIO(b"%PDF-1.4 fake"), "may.pdf"),
}, content_type="multipart/form-data")
zine_id = int(res.headers["Location"].rsplit("/", 1)[1])
assert b"zine-frame" in client.get(f"/media/{zine_id}").data
# Bad zine type rejected
res = post("/new-media", data={
    "type": "zine", "title": "Bad", "status": "published",
    "file": (io.BytesIO(b"x"), "bad.exe"),
}, content_type="multipart/form-data")
assert res.status_code == 400

# Author page lists contributions (derived, not stored)
authors_page = client.get("/authors")
assert b"Test Author" in authors_page.data and b"New Writer" in authors_page.data
author_page = client.get(f"/authors/{ta_id}")
assert b"contribution" in author_page.data and b"Robotics photo" in author_page.data
assert b"google" not in author_page.data.lower().split(b"edit account")[0]

# Constants via settings (clear properties overrides first)
baram.PROPERTIES.pop("site.title", None); baram.PROPERTIES.pop("site.categories", None)
post("/settings", data={"site_title": "바람마당 Test", "site_tagline": "Tag",
                               "categories": "school,arts"})
assert "바람마당 Test".encode() in client.get("/").data
assert baram.get_constants()["category_list"] == ["school", "arts"]

# Edit metadata
post(f"/media/{img_id}/edit-meta", data={
    "title": "Robotics photo v2", "author": "Test Author", "category": "arts",
    "excerpt": "Updated.", "status": "published"})
assert b"Robotics photo v2" in client.get(f"/media/{img_id}").data

print("V1 TESTS PASSED")


# --- auth: contributor limits ---
assert post("/logout").status_code == 302
assert post("/register", data={"username": "second", "display_name": "Second Writer",
                               "password": "secret2"}).status_code == 302
assert client.get("/settings").status_code == 403
assert client.get("/edit/1").status_code == 403  # not their article
res = post("/new-media", data={"type": "article", "title": "Second post",
                               "status": "published"})
assert res.status_code == 403  # contributors cannot upload
# Leader promotes them to editor (administrator), then upload works
assert post("/logout").status_code == 302
assert post("/login", data={"username": "admin",
                            "password": "barammadang-admin"}).status_code == 302
db = baram.get_db()
second_id = db.execute("SELECT account_id FROM accounts WHERE username='second'").fetchone()[0]
db.close()
assert post("/admin", data={"account_id": second_id, "role": "editor"}).status_code == 302
assert post("/logout").status_code == 302
assert post("/login", data={"username": "second", "password": "secret2"}).status_code == 302
res = post("/new-media", data={"type": "article", "title": "Second post",
                               "status": "published"})
assert res.status_code == 302
own_id = int(res.headers["Location"].rsplit("/", 1)[1])
assert baram.fetch_article(own_id)["authors"] == ["Second Writer"]
print("AUTH TESTS PASSED")

# --- site.properties ---
import tempfile as _tf
with _tf.NamedTemporaryFile("w", suffix=".properties", delete=False) as f:
    f.write("# comment\nsite.title=Test News\nschool.name=Test School\nadmin.password=x\n")
    _path = f.name
props = baram.load_properties(_path)
assert props["site.title"] == "Test News" and props["school.name"] == "Test School"
baram.PROPERTIES["school.name"] = "Override School"
assert baram.get_constants()["school_name"] == "Override School"
del baram.PROPERTIES["school.name"]
print("PROPERTIES TESTS PASSED")
