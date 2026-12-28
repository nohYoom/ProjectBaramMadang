-- School newsletter schema (SQLite)
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    account_id   INTEGER PRIMARY KEY,
    google_sub   TEXT UNIQUE,              -- Google account id; NULL for local-only accounts
    username     TEXT UNIQUE,              -- local login; NULL for placeholder/Google-only accounts
    password_hash TEXT,
    display_name TEXT NOT NULL,            -- the only name shown on the site
    role         TEXT NOT NULL DEFAULT 'contributor'
                 CHECK (role IN ('reader', 'contributor', 'editor', 'admin')),
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS media (
    media_id         INTEGER PRIMARY KEY,
    type             TEXT NOT NULL CHECK (type IN ('article', 'image', 'zine')),
    title            TEXT NOT NULL,
    category         TEXT,                 -- the diagram's "filter"
    excerpt          TEXT,
    body             TEXT,                 -- article text/markdown, if not a file
    file_path        TEXT,                 -- relative, e.g. 'media/12/file.pdf'
    original_name    TEXT,                 -- uploaded filename, for downloads
    cover_path       TEXT,                 -- optional thumbnail for the grid
    status           TEXT NOT NULL DEFAULT 'published'
                     CHECK (status IN ('draft', 'published')),
    publication_date TEXT,                 -- ISO date shown on site
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (body IS NOT NULL OR file_path IS NOT NULL)
);

-- Co-authors + "articles contributed" list, derived instead of stored
CREATE TABLE IF NOT EXISTS media_authors (
    media_id   INTEGER NOT NULL REFERENCES media(media_id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES accounts(account_id) ON DELETE CASCADE,
    PRIMARY KEY (media_id, account_id)
);

-- Images embedded in an article body (EPUB export bundles these)
CREATE TABLE IF NOT EXISTS media_assets (
    asset_id   INTEGER PRIMARY KEY,
    media_id   INTEGER NOT NULL REFERENCES media(media_id) ON DELETE CASCADE,
    file_path  TEXT NOT NULL,              -- relative, e.g. 'media/12/images/3.jpg'
    alt_text   TEXT,
    caption    TEXT
);

CREATE INDEX IF NOT EXISTS idx_media_type_date ON media(type, publication_date DESC);
CREATE INDEX IF NOT EXISTS idx_media_category  ON media(category);
CREATE INDEX IF NOT EXISTS idx_media_authors_account ON media_authors(account_id);

-- Site-wide constants from the diagram (site title, categories, ...)
CREATE TABLE IF NOT EXISTS constant (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    description TEXT
);
