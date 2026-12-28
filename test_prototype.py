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

# Seeded sample article exists and renders
page = client.get("/")
assert page.status_code == 200 and b"Welcome to the new BaramMadang" in page.data
article = client.get("/article/1")
assert b"img-right" in article.data and b"Download EPUB" in article.data

# Editor page loads
assert client.get("/edit/1").status_code == 200

# Save sanitizes scripts/handlers but keeps figure placement
res = client.post("/save/1", json={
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
res = client.post("/upload-image/1", data={"image": (png, "pic.png")},
                  content_type="multipart/form-data")
assert res.status_code == 200 and res.get_json()["url"].endswith(".png")
res = client.post("/upload-image/1", data={"image": (io.BytesIO(b"x"), "evil.exe")},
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
res = client.post("/new")
assert res.status_code == 302 and "/edit/" in res.headers["Location"]
new_id = int(res.headers["Location"].rsplit("/", 1)[1])
assert client.post(f"/article/{new_id}/delete").status_code == 302
assert client.get(f"/article/{new_id}").status_code == 404

print("ALL TESTS PASSED")
