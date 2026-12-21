"""Get pages in: from a site's sitemap (crawl) or from a review export file."""
import re
import time
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from . import db

UA = "claims-review/0.1 (site contradiction review)"
SKIP = re.compile(r"\.(jpe?g|png|gif|webp|svg|pdf|zip|mp4|css|js)(\?|$)", re.I)


class _SameSiteRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to the same scheme and host; anything else is refused, not fetched."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl))
        if new[:2] != urllib.parse.urlsplit(req.full_url)[:2]:
            raise CrawlRefused(f"redirect leaves the site: {req.full_url} -> {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SameSiteRedirects)


def _get(url, timeout=30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with _OPENER.open(req, timeout=timeout) as r:
        return r.read()


def sitemap_urls(url, seen=None, delay=1.0) -> list[str]:
    """All page URLs in a sitemap or sitemap index (recursive), one request per `delay` seconds."""
    seen = seen if seen is not None else set()
    if url in seen:
        return []
    if seen:
        time.sleep(delay)
    seen.add(url)
    root = ET.fromstring(_get(url))
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    out = []
    if root.tag.endswith("sitemapindex"):
        for loc in root.iter(ns + "loc"):
            child = loc.text.strip()
            if urllib.parse.urlsplit(child)[:2] != urllib.parse.urlsplit(url)[:2]:
                raise CrawlRefused(f"sitemap index points to another host: {child}")
            out += sitemap_urls(child, seen, delay)
    else:
        for u in root.findall(ns + "url"):
            loc = u.find(ns + "loc")
            if loc is not None and not SKIP.search(loc.text):
                out.append(loc.text.strip())
    return list(dict.fromkeys(out))


class CrawlRefused(Exception):
    """The crawl would leave the site, break robots.txt or go faster than one page a second."""


def page_id(url: str) -> str:
    p = re.sub(r"^https?://[^/]+", "", url).strip("/")
    return p or "home"


BLOCKS = ("h1", "h2", "h3", "h4", "h5", "p", "li", "td", "th", "summary", "figcaption", "dt", "dd", "blockquote", "caption")


def main_text(html: str) -> str:
    """Every text block inside <main> (or <article>, or <body>), in order: headings, paragraphs, list
    items, table cells, figure captions and <details> bodies. Keeps more than a readability extractor,
    which drops tables, captions and collapsed sections: the places contradictions like to hide."""
    import lxml.html
    doc = lxml.html.fromstring(html)
    for bad in doc.xpath("//script|//style|//noscript|//svg|//form|//template"):
        bad.drop_tree()
    root = (doc.xpath("//main") or doc.xpath("//article") or doc.xpath("//body") or [doc])[0]
    # site navigation, header and footer go; a <header> inside <main>/<article> often holds the H1 and stays
    keep_inside = root.tag in ("main", "article")
    for bad in root.xpath(".//nav|.//header|.//footer"):
        if keep_inside and bad.tag == "header":
            continue
        bad.drop_tree()
    out = []
    for el in root.iter(*BLOCKS):
        if any(d is not el for d in el.iter(*BLOCKS)):
            continue  # a container of other blocks: its children are taken one by one
        t = re.sub(r"\s+", " ", el.text_content()).strip()
        if t:
            prefix = "#" * int(el.tag[1]) + " " if el.tag in ("h1", "h2", "h3", "h4", "h5") else ""
            out.append(prefix + t)
    return "\n".join(out)


class _NoRobots:
    def can_fetch(self, *_):
        return True


def check_urls(sitemap, urls, delay, robots=None):
    """Same host and scheme as the sitemap, allowed by robots.txt, at most one request a second."""
    if delay < 1.0:
        raise CrawlRefused("delay must be at least 1 second")
    base = urllib.parse.urlsplit(sitemap)
    if base.scheme not in ("http", "https"):
        raise CrawlRefused(f"sitemap scheme {base.scheme!r} is not http(s)")
    off = [u for u in urls if urllib.parse.urlsplit(u)[:2] != base[:2]]
    if off:
        raise CrawlRefused(f"{len(off)} sitemap URLs are on another host or scheme, e.g. {off[0]}")
    if robots is None:
        robots = urllib.robotparser.RobotFileParser(f"{base.scheme}://{base.netloc}/robots.txt")
        try:
            robots.read()
        except Exception as e:  # noqa: BLE001
            raise CrawlRefused(f"robots.txt could not be read: {e}") from e
    blocked = [u for u in urls if not robots.can_fetch(UA, u)]
    return [u for u in urls if u not in set(blocked)], blocked


def crawl(con, sitemap, delay=1.0, limit=None, extractor="main", log=print, robots=None) -> dict:
    """Fetch every sitemap URL, keep its text (collapsed sections included). Polite: one at a time.
    Advisory only: a crawl is not a review export (see SKILL.md, claims mode)."""

    check_urls(sitemap, [], delay, robots=robots or _NoRobots())   # delay and scheme before any request
    if robots is None:   # robots.txt first: the sitemap itself is fetched only if robots.txt allows it
        base = urllib.parse.urlsplit(sitemap)
        robots = urllib.robotparser.RobotFileParser(f"{base.scheme}://{base.netloc}/robots.txt")
        try:
            robots.read()
        except Exception as e:  # noqa: BLE001
            raise CrawlRefused(f"robots.txt could not be read: {e}") from e
        time.sleep(delay)
    if not robots.can_fetch(UA, sitemap):
        raise CrawlRefused(f"robots.txt does not allow the sitemap {sitemap}")
    urls, blocked = check_urls(sitemap, sitemap_urls(sitemap, delay=delay), delay, robots)
    urls = urls[: limit or None]
    stats = {"urls": len(urls), "changed": 0, "unchanged": 0, "failed": [], "robots_blocked": blocked, "removed": []}
    seen = set()
    for i, url in enumerate(urls):
        if i:
            time.sleep(delay)   # also after a failed fetch: a failing site is not hit faster
        try:
            html = _get(url).decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001  (an off-site redirect lands here too: recorded, not fetched)
            stats["failed"].append((url, str(e)))
            continue
        if extractor == "trafilatura":
            import trafilatura
            text = trafilatura.extract(html, include_tables=True, include_comments=False,
                                       favor_recall=True, deduplicate=False) or ""
        else:
            text = main_text(html)
        lang = (re.search(r'<html[^>]*\slang="([a-zA-Z-]+)"', html) or [None, None])[1]
        title = (re.search(r"<title>(.*?)</title>", html, re.S) or [None, None])[1]
        changed = db.upsert_page(con, page_id(url), text, url=url, lang=(lang or "")[:2],
                                 title=title, fetched_at=datetime.now(timezone.utc).isoformat())
        for m in re.finditer(r"<link[^>]+>", html):
            tag = m.group(0)
            if 'rel="alternate"' in tag and "hreflang=" in tag:
                hl = re.search(r'hreflang="([^"]+)"', tag).group(1)
                href = (re.search(r'href="([^"]+)"', tag) or [None, None])[1]
                if href and hl != "x-default":
                    con.execute("INSERT OR REPLACE INTO alternates(page,lang,url) VALUES (?,?,?)",
                                (page_id(url), hl[:2], href))
        if page_id(url) in seen:
            raise CrawlRefused(f"two URLs give the page id {page_id(url)}: crawl cannot tell them apart")
        seen.add(page_id(url))
        stats["changed" if changed else "unchanged"] += 1
    if not limit and not stats["failed"]:
        for r in con.execute("SELECT page FROM pages").fetchall():
            if r["page"] not in seen:
                db.remove_page(con, r["page"])
                stats["removed"].append(r["page"])
    db.set_meta(con, source="crawl " + sitemap, source_hash="not computed (crawl)", pages=len(seen))
    con.commit()
    log(f"crawl: {stats['urls']} urls, {stats['changed']} new/changed, "
        f"{stats['unchanged']} unchanged, {len(stats['failed'])} failed")
    return stats


PAGE_RE = re.compile(r"^=+ PAGE (\S+) · (\S+) =+[ \t]*$", re.M)
HEADER_LIKE = re.compile(r"^=+ *PAGE\b.*$", re.M)


class ExportError(Exception):
    """The export cannot be read as one page per header; nothing was imported."""


def import_export(con, path, log=print) -> dict:
    """Read a site-review export (pages separated by '==== PAGE <id> · <lang> ===='). Checks first, writes
    after: every header-like line must parse, page ids must be unique, no page may be empty. Pages in the
    database that the export no longer holds are removed. The export's sha256 is stored."""
    raw = open(path, "rb").read()
    text = raw.decode("utf-8-sig")   # a byte-order mark would otherwise hide the first page header
    headers = HEADER_LIKE.findall(text)
    parts = PAGE_RE.split(text)
    found = (len(parts) - 1) // 3
    if found != len(headers):
        bad = [h for h in headers if not PAGE_RE.match(h)]
        raise ExportError(f"{len(headers)} header-like lines, {found} parse; first bad: {bad[:1]}")
    pages, dups, empty = {}, [], []
    for i in range(1, len(parts), 3):
        pid, lang, body = parts[i], parts[i + 1], parts[i + 2].strip()
        key = f"{pid}-{lang}"
        if key in pages:
            dups.append(key)
        if not body:
            empty.append(key)
        pages[key] = (lang, body)
    if dups or empty or not pages:
        raise ExportError(f"duplicate pages {dups}, empty pages {empty}, pages {len(pages)}")
    stats = {"pages": len(pages), "changed": 0, "removed": []}
    for key, (lang, body) in pages.items():
        stats["changed"] += db.upsert_page(con, key, body, lang=lang)
    for r in con.execute("SELECT page FROM pages").fetchall():
        if r["page"] not in pages:
            db.remove_page(con, r["page"])
            stats["removed"].append(r["page"])
    stats["export_hash"] = db.sha(text)
    db.set_meta(con, source=str(path), source_hash=stats["export_hash"], pages=len(pages))
    con.commit()
    log(f"import: {stats['pages']} pages, {stats['changed']} new/changed, {len(stats['removed'])} removed")
    return stats


def chunk_pages(con, max_chars=6000) -> int:
    """Cut changed pages into chunks on blank lines, carrying the nearest heading."""
    made = 0
    for p in con.execute("SELECT page, text, hash FROM pages").fetchall():
        if con.execute("SELECT 1 FROM chunks WHERE page=? AND page_hash=?", (p["page"], p["hash"])).fetchone():
            continue
        con.execute("DELETE FROM chunks WHERE page=?", (p["page"],))
        blocks, cur, heading, cur_heading = [], [], "", ""
        size = 0
        for para in [x for x in re.split(r"\n\s*\n|\n", p["text"]) if x.strip()]:
            first = para.strip().splitlines()[0] if para.strip() else ""
            if first.startswith("#"):
                heading = first.lstrip("# ").strip()
            if size + len(para) > max_chars and cur:
                blocks.append((cur_heading, "\n".join(cur)))
                cur, size = [], 0
            if not cur:
                cur_heading = heading
            cur.append(para)
            size += len(para) + 1
        if cur:
            blocks.append((cur_heading, "\n".join(cur)))
        for n, (h, t) in enumerate(blocks):
            con.execute("INSERT INTO chunks(chunk,page,n,heading,text,page_hash) VALUES (?,?,?,?,?,?)",
                        (f"{p['page']}#{n}", p["page"], n, h, t, p["hash"]))
            made += 1
    con.commit()
    return made
