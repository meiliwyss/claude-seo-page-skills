"""SQLite store for pages, chunks, claims and groups."""
import hashlib
import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
  page TEXT PRIMARY KEY,        -- stable id, e.g. "pricing-en" or a URL
  url TEXT, lang TEXT, title TEXT,
  text TEXT NOT NULL,
  hash TEXT NOT NULL,           -- sha256 of text; claims are re-extracted only when it changes
  fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS chunks (
  chunk TEXT PRIMARY KEY,       -- page + "#" + n
  page TEXT NOT NULL REFERENCES pages(page),
  n INTEGER NOT NULL,
  heading TEXT, text TEXT NOT NULL,
  page_hash TEXT NOT NULL,      -- page hash the chunk was cut from
  extracted_hash TEXT           -- page hash its claims were extracted from (NULL = to do)
);
CREATE TABLE IF NOT EXISTS claims (
  id INTEGER PRIMARY KEY,
  chunk TEXT NOT NULL, page TEXT NOT NULL, lang TEXT,
  kind TEXT, subject TEXT, attribute TEXT, value TEXT, quote TEXT, qualifiers TEXT, section TEXT,
  subject_c TEXT, attribute_c TEXT, value_n TEXT,
  quote_found INTEGER            -- 1 if the quote is verbatim (normalised) in the page text
);
CREATE INDEX IF NOT EXISTS claims_subject ON claims(subject_c);
CREATE TABLE IF NOT EXISTS canon (
  field TEXT, name TEXT, canonical TEXT, PRIMARY KEY (field, name)
);
CREATE TABLE IF NOT EXISTS groups (
  id TEXT PRIMARY KEY, reason TEXT, subject TEXT, claim_ids TEXT, signature TEXT
);
CREATE TABLE IF NOT EXISTS alternates (
  page TEXT, lang TEXT, url TEXT, PRIMARY KEY (page, lang)   -- hreflang links: the page in other languages
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY, value TEXT                           -- source (export file or sitemap), its sha256, page count
);
"""


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def connect(path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def upsert_page(con, page, text, url=None, lang=None, title=None, fetched_at=None) -> bool:
    """Store a page. Returns True if it is new or its text changed."""
    h = sha(text)
    row = con.execute("SELECT hash FROM pages WHERE page=?", (page,)).fetchone()
    if row and row["hash"] == h:
        return False
    con.execute(
        "INSERT OR REPLACE INTO pages(page,url,lang,title,text,hash,fetched_at) VALUES (?,?,?,?,?,?,?)",
        (page, url, lang, title, text, h, fetched_at),
    )
    # the old chunks and claims of a changed page are void
    con.execute("DELETE FROM claims WHERE page=?", (page,))
    con.execute("DELETE FROM chunks WHERE page=?", (page,))
    return True


def remove_page(con, page) -> None:
    """A page that is no longer in the source: its text, chunks, claims and language links go."""
    for table in ("claims", "chunks", "alternates", "pages"):
        con.execute(f"DELETE FROM {table} WHERE page=?", (page,))


def set_meta(con, **kv) -> None:
    for k, v in kv.items():
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)", (k, str(v)))


def get_meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def content_hash(con) -> str:
    """sha256 over every page id and page hash: names the exact content a judge run looked at."""
    rows = con.execute("SELECT page, hash FROM pages ORDER BY page").fetchall()
    return sha("\n".join(f"{r['page']} {r['hash']}" for r in rows))


def dump_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
