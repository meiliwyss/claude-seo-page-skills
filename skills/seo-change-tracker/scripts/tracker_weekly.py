"""Weekly run of an SEO change tracker: titles, Google updates and traffic, in one command.

Usage:
  python3 tracker_weekly.py --config site-run.json --data DATA --out OUT [--parts ABC] [--today YYYY-MM-DD]

DATA holds the dashboard's current files, saved byte for byte, and the Sheet:
  titles.json changes.json google.json weekly.json versions.json pages.json   (dashboard datasets)
  sc.xlsx                                                                      (the Search Console Sheet)
  refresh.py compare.py and the page map named in the config                   (dashboard assets)
OUT receives the files to upload, plus summary.json (facts) and summary.md (lines for the message).
Nothing outside OUT is written. The script never logs in anywhere and never changes the website,
Search Console, Analytics, the Sheet or the dashboard: uploading OUT stays with the person or Claude.

Parts (independent; one failing never stops the others):
  A  search titles, descriptions, robots and canonicals of the live pages, against titles.json;
     every real difference is fetched twice before it is logged as a row of changes.json
  B  Google ranking updates from the Search Status Dashboard's own data feed (or copied from
     another tracker's google.json), merged into google.json by incident address
  C  refresh.py and compare.py on the Sheet, after their sha256 is checked, then the safety checks

Rules kept from the seo-change-tracker skill: dates of Google updates come only from Google's own
text; a title, description, indexing or address change always opens a stretch (never "minor");
nothing in the output says that an update or an edit caused a rise or drop.

Needs Python 3.9+ and openpyxl (part C). Published with the seo-change-tracker skill by Meili Wyss,
CC BY 4.0.
"""
import argparse
import datetime as dt
import hashlib
import html
import html.parser
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

UA = "seo-change-tracker weekly check (read-only)"
FEED = "https://status.search.google.com/incidents.json"
STATUS = "https://status.search.google.com/"
MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], 1)}


# ---------- small helpers ----------

def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump(obj, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


ALLOWED_HOSTS = set()   # filled in main(): the tracker's own site hosts and Google's status host
MAX_BYTES = 5_000_000   # one response
MAX_REQUESTS = 600      # one run
_requests = [0]


def host_ok(url):
    p = urllib.parse.urlsplit(url)
    return p.scheme == "https" and (not ALLOWED_HOSTS or (p.hostname or "").lower() in ALLOWED_HOSTS)


class _SameHosts(urllib.request.HTTPRedirectHandler):
    """Refuses a redirect to a host that is not allowed before the next request is sent."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not host_ok(newurl):
            raise RuntimeError(f"redirected to a host not allowed: {urllib.parse.urlsplit(newurl).hostname}")
        _requests[0] += 1
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SameHosts)


def fetch(url, tries=2):
    """Read-only GET of a public https page on an allowed host; refuses other hosts, also after a redirect."""
    if not host_ok(url):
        raise RuntimeError(f"{url}: host not allowed for this tracker")
    last = None
    for n in range(tries):
        _requests[0] += 1
        if _requests[0] > MAX_REQUESTS:
            raise RuntimeError(f"request budget of {MAX_REQUESTS} used up")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Cache-Control": "no-cache"})
            with _opener.open(req, timeout=30) as r:
                if not host_ok(r.geturl()):
                    raise RuntimeError(f"redirected to a host not allowed: {urllib.parse.urlsplit(r.geturl()).hostname}")
                body = r.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise RuntimeError("response larger than 5 MB")
                return body.decode(r.headers.get_content_charset() or "utf-8", "replace")
        except Exception as e:  # network errors are reported, never raised past a part
            last = e
            time.sleep(2 * (n + 1))
    raise RuntimeError(f"{url}: {last}")


def iso_day(v):
    """'2027-03-01...' -> '2027-03-01' if it is a real date, else None."""
    d = str(v or "")[:10]
    try:
        return dt.date.fromisoformat(d).isoformat()
    except ValueError:
        return None


def bust(url, tag):
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qsl(p.query) + [("nocache", tag)]
    return urllib.parse.urlunsplit(p._replace(query=urllib.parse.urlencode(q)))


def norm_url(u):
    u = (u or "").strip().split("#")[0].split("?")[0]
    return u.rstrip("/").lower()


def meta_set(meta, label, value):
    meta = [m for m in (meta or []) if m.get("label") != label]
    return [{"label": label, "value": value}] + meta


def meta_get(meta, label):
    return next((m.get("value") for m in meta or [] if m.get("label") == label), None)


def plain_date(text):
    """'December 2, 2026' -> '2026-12-02' (only full dates written out in English)."""
    m = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December)"
                  r"\s+(\d{1,2}),\s+(\d{4})", text)
    return f"{m.group(3)}-{MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}" if m else None


# ---------- part A: titles ----------

class Head(html.parser.HTMLParser):
    """Reads <title>, meta description, meta robots and the canonical link from a page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.description, self.robots, self.canonical = None, None, None, None
        self._in_title, self._buf = False, []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title" and self.title is None:
            self._in_title, self._buf = True, []
        elif tag == "meta":
            name = a.get("name", "").lower()
            if name == "description" and self.description is None:
                self.description = a.get("content", "")
            elif name == "robots" and self.robots is None:
                self.robots = a.get("content", "")
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split() and self.canonical is None:
            self.canonical = a.get("href", "")

    def handle_endtag(self, tag):
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = re.sub(r"\s+", " ", "".join(self._buf)).strip()

    def handle_data(self, data):
        if self._in_title:
            self._buf.append(data)


def robots_value(raw, fmt):
    raw = (raw or "").strip()
    if fmt == "index":
        return "noindex" if "noindex" in raw.lower() else "index"
    return raw


def read_html_page(url, tag, fmt):
    h = Head()
    h.feed(fetch(bust(url, tag)))
    return {"title": h.title or "", "description": h.description or "",
            "robots": robots_value(h.robots, fmt), "canonical": h.canonical or ""}


def read_sitemap(url, tag, depth=0, seen=None):
    """Returns {url: lastmod or None}; follows one level of sitemap index, each sitemap once."""
    seen = set() if seen is None else seen
    out = {}
    if url in seen or depth > 1:
        return out
    seen.add(url)
    try:
        text = fetch(bust(url, tag), tries=1)
    except Exception:  # some sitemap plugins (Jetpack) refuse a query string
        text = fetch(url)
    locs = re.findall(r"<(sitemap|url)>\s*(.*?)</\1>", text, re.S)
    for kind, body in locs:
        loc = re.search(r"<loc>\s*(.*?)\s*</loc>", body, re.S)
        mod = re.search(r"<lastmod>\s*(.*?)\s*</lastmod>", body, re.S)
        if not loc:
            continue
        loc = html.unescape(loc.group(1))
        if kind == "sitemap":
            out.update(read_sitemap(loc, tag, depth + 1, seen))
        else:
            out[loc] = mod.group(1) if mod else None
    return out


def live_wp_rest(cfg, tag):
    rows, page = [], 1
    fields = "id,link,modified,yoast_head_json.title,yoast_head_json.description,yoast_head_json.canonical,yoast_head_json.robots"
    while True:
        url = f"{cfg['endpoint']}?per_page=100&page={page}&_fields={fields}&nocache={tag}"
        try:
            data = json.loads(fetch(url))
        except Exception as e:
            if page > 1 and len(rows) % 100 == 0 and "HTTP Error 400" in str(e):  # rest_post_invalid_page_number
                return rows
            raise
        if not isinstance(data, list):
            raise RuntimeError("the page list is not a JSON list")
        for p in data:
            y = p.get("yoast_head_json") or {}
            rb = y.get("robots") or {}
            rows.append({"id": p["id"], "url": p.get("link", ""), "title": y.get("title") or "",
                         "description": y.get("description") or "",
                         "robots": "noindex" if str(rb.get("index", "index")).lower() == "noindex" else "index",
                         "canonical": y.get("canonical") or "", "modified": p.get("modified")})
        if len(data) < 100:
            return rows
        page += 1


def live_html(cfg, old_rows, tag):
    fmt = cfg.get("robots", "raw")
    urls = {r["url"]: r.get("modified") for r in old_rows}
    sitemap = {}
    if cfg.get("sitemap"):
        sitemap = read_sitemap(cfg["sitemap"], tag)
        skip = tuple(cfg.get("sitemap_skip", []))
        for u, mod in sitemap.items():
            if not any(s in u for s in skip) and norm_url(u) not in {norm_url(x) for x in urls}:
                urls[u] = mod
    smap = {norm_url(u): m for u, m in sitemap.items()}
    rows, failed = [], []
    for u in urls:
        try:
            r = read_html_page(u, tag, fmt)
        except Exception as e:
            failed.append(f"{u} ({str(e)[:80]})")
            continue
        r.update(url=u, modified=smap.get(norm_url(u), urls[u]))
        rows.append(r)
    return rows, failed


def page_groups(cfg, data):
    """Page groups of the tracker's page map: [(key, compiled regex)], whole-site row left out."""
    path = os.path.join(data, cfg.get("traffic", {}).get("pagemap", "tracker.json"))
    if not os.path.exists(path):
        return []
    return [(g["page"], re.compile(g["regex"])) for g in load(path).get("pages", []) if g.get("regex") != "WHOLE"]


def part_a(cfg, data, out, today, tag, res, baseline=False):
    tc = cfg["titles"]
    T = load(os.path.join(data, "titles.json"))
    C = load(os.path.join(data, "changes.json"))
    prev_check = iso_day(meta_get(T.get("meta"), "Checked")) or "0000-00-00"
    mode = tc.get("mode", "html")
    key = "id" if mode == "wp-rest" else "url"
    norm = (lambda v: v) if key == "id" else norm_url
    old = {norm(r[key]): r for r in T["rows"]}
    if baseline and old:
        raise RuntimeError("baseline mode refused: titles.json already holds pages. Baseline mode is only for "
                           "a new tracker and never a way past a failed weekly check.")
    want_map = cfg.get("traffic", {}).get("sha256", {}).get("pagemap")
    map_path = os.path.join(data, cfg.get("traffic", {}).get("pagemap", "tracker.json"))
    if want_map and os.path.exists(map_path) and sha256(map_path) != want_map:
        raise RuntimeError("the page map's sha256 differs from the run config; nothing changed in part A.")
    groups = page_groups(cfg, data)

    def map_page(url):
        """The page key of the page map whose expression matches this address, if exactly one does."""
        path = urllib.parse.urlsplit(url or "").path or "/"
        hits = [k for k, rx in groups if rx.search(path)]
        return hits[0] if len(hits) == 1 else ""

    failed = []
    if mode == "wp-rest":
        live_rows = live_wp_rest(tc, tag)
    else:
        live_rows, failed = live_html(tc, T["rows"], tag)
    if len(live_rows) < tc.get("min_pages", 1):
        raise RuntimeError(f"only {len(live_rows)} pages loaded (needs {tc.get('min_pages')}); "
                           f"nothing changed in part A. " + "; ".join(failed[:5]))
    live = {norm(r[key]): r for r in live_rows}

    second = {}

    def reread(k):
        """Second, independent read, so a reading mistake is never logged. WordPress: one second list, reused."""
        if mode == "wp-rest":
            if "rows" not in second:
                second["rows"] = {r["id"]: r for r in live_wp_rest(tc, tag + "b")}
            return second["rows"].get(k)
        try:
            r = read_html_page(live[k]["url"], tag + "b", tc.get("robots", "raw"))
        except Exception:
            return None
        r.update(url=live[k]["url"], modified=live[k].get("modified"))
        return r

    if baseline:
        if failed:
            raise RuntimeError("baseline: could not read " + "; ".join(failed[:5]) + "; nothing saved. Run again later.")
        rows = []
        for k, n in live.items():
            n2 = reread(k)
            if n2 is None or any((n2.get(f) or "") != (n.get(f) or "") for f in ("title", "description", "robots", "canonical")):
                raise RuntimeError(f"baseline: {n['url']} read differently twice; nothing saved. Run again later.")
            r = {"id": n.get("id", page_row_id(n["url"])), "page": map_page(n["url"])}
            r.update({f: n[f] for f in ("url", "title", "description", "robots", "canonical", "modified") if f in n})
            rows.append(r)
        dump({"rows": rows, "meta": meta_set(T.get("meta"), "Checked", today)}, os.path.join(out, "titles.json"))
        res["A"] = {"ok": True, "baseline": True, "pages": len(rows), "unreadable": failed, "added": [], "alerts": [],
                    "unexplained": [], "skipped": [f"{r['url']}: in no page group" for r in rows if not r["page"]],
                    "previous_check": prev_check, "upload": ["titles"]}
        return

    legal = tuple(tc.get("legal", []))
    is_legal = lambda u: any(s in (u or "") for s in legal)
    ids = [c.get("id", "") for c in C["rows"]]
    prefix = tc.get("id_prefix") or re.match(r"[A-Za-z]*", ids[-1] if ids else "c").group(0) or "c"
    nums = [int(m.group(1)) for i in ids for m in [re.fullmatch(re.escape(prefix) + r"(\d+)", str(i))] if m]
    nxt = max(nums, default=0) + 1
    labels = {}
    for c in C["rows"]:
        labels[c.get("page")] = c.get("label", labels.get(c.get("page")))

    alerts, added, unexplained, skipped, unmapped = [], [], [], [], []

    def page_key(row, oldrow):
        if oldrow and oldrow.get("page"):
            return oldrow["page"]
        return map_page((row or oldrow or {}).get("url"))

    def since_check(c):
        d = iso_day(c.get("date"))
        return bool(d) and d >= prev_check

    def change_date(mod):
        """(date, note): the page's own modified date when it falls since the last check, else the day found."""
        d = iso_day(mod)
        if d and prev_check <= d <= today:
            return d, ""
        return today, f" (date = day found; changed after {prev_check})"

    def already_logged(pg, kind, texts):
        """Since the last check: a row written by hand of this kind, or a script row of this kind ending on the new value."""
        for c in C["rows"]:
            if c.get("page") != pg or not since_check(c) or c.get("kind") != kind:
                continue
            if c.get("source") != "Weekly title check":
                return True
            det = (c.get("detail") or "").split(" (date = ")[0]
            if kind in ("New page", "Page removed"):
                if all(t and t in det for t in texts):
                    return True
            elif all(t and det.endswith(" to " + t) for t in texts):
                return True
        return False

    def covers(kind, field):
        """A hand row's kind covers the field when it names it ("Title and text", "Description and text") or is Metadata."""
        k = (kind or "").lower()
        return k == "metadata" or field in k

    def pos(det, text):
        """Last place where det holds text as a whole value, not as part of a longer phrase."""
        if not text:
            return -1
        hits = [m.start(1) for m in re.finditer(
            "(?:^|: | to |" + OPEN_Q + ")(" + re.escape(text) + r")(?=$| \| | to |\. Description: | \(date = |\.$|"
            + CLOSE_Q + ")", det)]
        return hits[-1] if hits else -1

    def field_logged(pg, field, new, old_text):
        """Logged already: the newest row that names either text names the new one last, or a row written by hand
        since the last check covers this field and does not name the old text. A change back is logged."""
        new, old_text = (new or "").strip(), (old_text or "").strip()
        ncore, ocore = new.split(" | ")[0].strip(), old_text.split(" | ")[0].strip()
        needle, was = (ncore, ocore) if ncore and ncore != ocore else (new, old_text)
        mine = [c for c in C["rows"] if c.get("page") == pg]
        last = None
        for _, c in sorted(enumerate(mine), key=lambda ic: (iso_day(ic[1].get("date")) or "", ic[0])):
            det = c.get("detail") or ""
            i, j = pos(det, needle), pos(det, was)
            if i >= 0 or j >= 0:  # the newest row that names either text decides
                last = (i, j)
        if last and last[0] >= 0 and last[1] < last[0]:
            return True
        for c in mine:
            if since_check(c) and covers(c.get("kind"), field) and c.get("source") != "Weekly title check" \
                    and not (old_text and old_text in (c.get("detail") or "")):
                return True
        return False

    def log(pg, row, oldrow, kind, what, detail, texts):
        nonlocal nxt
        if not pg:
            unmapped.append(f"{(row or oldrow or {}).get('url')}: {what}")
            return
        if kind in ("Indexing", "Address", "New page", "Page removed") and already_logged(pg, kind, texts):
            skipped.append(f"{pg}: {what} (already in the log)")
            return
        d, note = change_date(row.get("modified") if row else None)
        r = {"date": d, "page": pg,
             "label": labels.get(pg) or (row or oldrow).get("title", "").split(" | ")[0] or pg,
             "kind": kind, "what": what, "detail": detail + note, "source": "Weekly title check"}
        r.update(tc.get("row_extra", {}))
        r["id"] = f"{prefix}{nxt}"
        nxt += 1
        C["rows"].append(r)
        added.append(r)

    pending_new = set()
    for k in sorted(set(old) | set(live), key=str):
        o, n = old.get(k), live.get(k)
        if o and not n:
            if key == "url":
                continue  # html mode cannot tell a removed page from one that is down: reported as unreadable
            if reread(k) is not None:
                skipped.append(f"{o.get('page') or o.get('url')}: missing from the first page list only, not logged")
                live[k] = dict(o)
                continue
            log(page_key(o, o), None, o, "Page removed", "Page removed", f"{o.get('url')} no longer listed", [o.get("url")])
            continue
        if n and not o:
            n2 = reread(k)
            if n2 is None or any((n2.get(f) or "") != (n.get(f) or "") for f in ("title", "description", "robots", "canonical")):
                skipped.append(f"{n['url']}: new page not confirmed on the second read, not logged")
                pending_new.add(k)
                continue
            pg = page_key(n, None)
            if not pg:
                unmapped.append(n["url"])
                pending_new.add(k)
                continue
            n["page"] = pg
            log(pg, n, None, "New page", "New page", f"{n['url']}: {n.get('title')}", [n["url"]])
            continue
        diffs = [f for f in ("title", "description", "robots", "canonical", "url") if (o.get(f) or "") != (n.get(f) or "")]
        if not diffs:
            m = iso_day(n.get("modified"))
            if key == "url" and m and m > str(o.get("modified") or "") and \
                    not any(c.get("page") == o.get("page") and (iso_day(c.get("date")) or "") >= m for c in C["rows"]):
                unexplained.append(f"{o.get('page') or o['url']} was saved on {m}, what changed is not known.")
            continue
        n2 = reread(k)
        first = diffs
        diffs = [f for f in first if n2 is not None and (n2.get(f) or "") == (n.get(f) or "")]
        loose = [f for f in first if f not in diffs]
        for f in loose:  # not confirmed: keep the saved value, so the next run compares against it again
            n[f] = o.get(f)
        if loose:
            skipped.append(f"{o.get('page') or o.get('url')}: difference not confirmed on the second read "
                           f"({', '.join(loose)})")
        if not diffs:
            continue
        pg = page_key(n, o)
        if is_legal(n["url"]):
            meta = [f for f in diffs if f in ("title", "description")]
            if meta:
                skipped.append(f"{pg}: legal page, not logged ({', '.join(meta)})")
                diffs = [f for f in diffs if f not in meta]
            if not diffs:
                continue
        if "robots" in diffs and ("noindex" in str(o.get("robots")).lower()) != ("noindex" in str(n.get("robots")).lower()):
            log(pg, n, o, "Indexing", "Indexing changed", f"{o.get('robots')} to {n.get('robots')}", [n.get("robots")])
        if "url" in diffs or "canonical" in diffs:
            f = "url" if "url" in diffs else "canonical"
            log(pg, n, o, "Address", "Address changed" if f == "url" else "Canonical changed",
                f"{o.get(f)} to {n.get(f)}", [n.get(f)])
        t = "title" in diffs and not field_logged(pg, "title", n.get("title"), o.get("title"))
        d = "description" in diffs and not field_logged(pg, "description", n.get("description"), o.get("description"))
        for f, flag in (("title", t), ("description", d)):
            if f in diffs and not flag:
                skipped.append(f"{pg}: {f} change already in the log")
        if t and d:
            log(pg, n, o, "Title and description", "Search title and description changed",
                f"Title: {o.get('title')} to {n.get('title')}. Description: {o.get('description')} to {n.get('description')}",
                [n.get("title"), n.get("description")])
        elif t:
            log(pg, n, o, "Search title", "Search title changed", f"{o.get('title')} to {n.get('title')}", [n.get("title")])
        elif d:
            log(pg, n, o, "Description", "Description changed",
                f"{o.get('description')} to {n.get('description')}", [n.get("description")])

    # Alerts from the values that will be saved (confirmed, or the saved value kept).
    for k, n in live.items():
        if k in pending_new:
            continue
        canon = n.get("canonical")
        if not n.get("title"):
            alerts.append(f"Empty search title: {n['url']}")
        if "noindex" in str(n.get("robots", "")).lower() and not is_legal(n["url"]):
            alerts.append(f"noindex: {n['url']}")
        if canon and norm_url(canon) != norm_url(n["url"]):
            alerts.append(f"Canonical points elsewhere: {n['url']} -> {canon}")

    new_titles = [r["detail"] for r in added if r["kind"] in ("Search title", "Title and description")]
    tnew = [live[k]["title"] for k in live if k in old and k not in pending_new
            and (old[k].get("title") or "") != (live[k].get("title") or "")]
    alert_text = (" Alerts: " + "; ".join(alerts[:3]) + ".") if alerts else ""
    dup = sorted(t for t in set(tnew) if tnew.count(t) > 1)
    if dup and new_titles:
        raise RuntimeError(f"{tnew.count(dup[0])} pages now show the same search title ({dup[0][:60]}); "
                           "nothing logged in part A. The site may show a maintenance or bot-check page." + alert_text)
    cap = min(tc.get("max_new_rows", 10), max(1, len(live) // 2))
    if len(added) > cap:  # a flood means the saved list is stale or the site broke: log nothing, report it
        kinds = ", ".join(f"{sum(1 for r in added if r['kind'] == k)} {k}" for k in sorted({r["kind"] for r in added}))
        raise RuntimeError(f"{len(added)} changes found ({kinds}), more than {cap}; nothing logged in part A."
                           + alert_text + " Check titles.json against the live site by hand.")

    # New titles.json: same fields and order as the old rows, read values from the live page.
    rows = []
    for k, n in live.items():
        if k in pending_new:
            continue
        o = old.get(k, {})
        r = dict(o) if o else {"id": n.get("id", page_row_id(n["url"])), "page": n.get("page", "")}
        for f in ("url", "title", "description", "robots", "canonical", "modified"):
            if f in n:
                r[f] = n[f]
        rows.append(r)
    for k, o in old.items():  # pages that could not be read keep their saved row
        if k not in live and key == "url":
            rows.append(o)
    order = {k: i for i, k in enumerate(old)}
    rows.sort(key=lambda r: order.get(norm(r[key]), len(order)))
    dump({"rows": rows, "meta": meta_set(T.get("meta"), "Checked", today)}, os.path.join(out, "titles.json"))
    upload = ["titles"]
    if added:
        dump(C, os.path.join(out, "changes.json"))
        upload.append("changes")
    res["A"] = {"ok": True, "pages": len(live), "unreadable": failed, "added": added, "alerts": alerts,
                "unexplained": unexplained, "skipped": skipped, "unmapped": unmapped,
                "previous_check": prev_check, "upload": upload}


def page_row_id(url):
    return "t-" + (re.sub(r"[^a-z0-9]+", "-", urllib.parse.urlsplit(url).path.lower()).strip("-") or "home")


# ---------- part B: Google updates ----------

def incident_rows(cfg, today):
    feed = json.loads(fetch(FEED + f"?nocache={today}"))
    if not isinstance(feed, list) or not feed:
        raise RuntimeError("Google's status feed is empty or not a list; nothing written in part B.")
    kinds = set(cfg.get("products", ["Ranking", "Crawling", "Indexing", "Serving"]))
    pac = ZoneInfo("America/Los_Angeles")
    out = []
    for x in feed:
        prods = [p.get("title") for p in x.get("affected_products", [])]
        prod = next((p for p in prods if p in kinds), None)
        if not prod:
            continue
        name = x.get("external_desc", "").strip()
        ups = sorted(x.get("updates", []), key=lambda u: u.get("when", ""))
        texts = [u.get("text", "") for u in ups]
        start = None
        for u in ups:
            t = u.get("text", "")
            if re.match(r"\s*Released\b", t):
                m = re.search(r"\bon\s+((?:January|February|March|April|May|June|July|August|September|October|"
                              r"November|December)\s+\d{1,2},\s+\d{4})", t.split(".")[0])
                start = plain_date(m.group(1)) if m else \
                    dt.datetime.fromisoformat(u["when"]).astimezone(pac).date().isoformat()
                break
        end = None
        for t in texts:
            m = re.search(r"rollout was complete as of ([A-Z][a-z]+ \d{1,2}, \d{4})", t)
            if m:
                end = plain_date(m.group(1))
        if prod != "Ranking":  # incidents: Google's own begin and end times, US Pacific dates
            start = dt.datetime.fromisoformat(x["begin"]).astimezone(pac).date().isoformat() if x.get("begin") else None
            end = dt.datetime.fromisoformat(x["end"]).astimezone(pac).date().isoformat() if x.get("end") else None
        low = name.lower()
        typ = "Core" if "core update" in low else "Spam" if "spam update" in low else \
            ("Other" if prod == "Ranking" else prod)
        announced = dt.datetime.fromisoformat(ups[0]["when"]).astimezone(pac).date().isoformat() if ups else None
        out.append({"name": name, "type": typ, "start": start, "end": end, "url": STATUS + x.get("uri", ""),
                    "announced": announced, "begin": x.get("begin") or "", "product": prod})
    return out


def next_letter(ids):
    def num(s):
        n = 0
        for ch in s:
            n = n * 26 + (ord(ch) - 64)
        return n
    def let(n):
        s = ""
        while n:
            n, r = divmod(n - 1, 26)
            s = chr(65 + r) + s
        return s
    letters = [i for i in ids if re.fullmatch(r"[A-Z]+", str(i))]
    return let(max((num(i) for i in letters), default=0) + 1)


NOTE_END = " (Google Search Status Dashboard)."


def neutral_note(r):
    bits = []
    if r.get("announced") and r.get("announced") != r.get("start"):
        bits.append(f"Announced {r['announced']}")
    bits.append(f"released {r['start']}" if r.get("start") else "not released yet")
    bits.append(f"complete {r['end']}" if r.get("end") else ("still rolling out" if r.get("start") else ""))
    s = ", ".join(b for b in bits if b)
    return s[0].upper() + s[1:] + NOTE_END


def refresh_note(r):
    """Rewrite a note the script wrote itself; a note written by a person is never changed."""
    if str(r.get("note") or "").endswith(NOTE_END):
        r["note"] = neutral_note(r)
        return True
    return False


def part_b(cfg, data, out, today, res):
    gc = cfg.get("google", {"mode": "feed"})
    G = load(os.path.join(data, "google.json"))
    rows = G["rows"]
    before_ids = {r["id"] for r in rows}
    events, review = [], []
    if gc.get("mode") == "copy":
        src = load(gc["from"] if os.path.isabs(gc["from"]) else os.path.join(data, gc["from"]))
        checked = iso_day(meta_get(src.get("meta"), "Checked"))
        if checked and checked > today:
            raise RuntimeError("copy mode: the source's Checked date lies in the future; nothing written in part B.")
        if not checked:
            raise RuntimeError("copy mode: the source google.json has no Checked date; nothing written in part B.")
        if not src.get("rows"):
            raise RuntimeError("copy mode: the source google.json is empty; nothing written in part B.")
        surls = [norm_url(x.get("url")) for x in src["rows"] if x.get("url")]
        if len(surls) != len(set(surls)):
            raise RuntimeError("copy mode: the source lists one incident address twice; nothing written in part B.")
        by_url = {norm_url(r.get("url")): r for r in rows if r.get("url")}
        by_id = {r["id"]: r for r in rows}
        matched = set()
        for x in src["rows"]:
            r = by_url.get(norm_url(x.get("url"))) if x.get("url") else None
            if r is None and not x.get("url"):
                cand = by_id.get(x["id"])
                r = cand if cand is not None and not cand.get("url") else None
            if r is not None:  # same incident: fill missing dates only, report a conflict, keep this tracker's note
                matched.add(id(r))
                for f in ("start", "end"):
                    if x.get(f) and not r.get(f):
                        r[f] = x[f]
                        events.append(f"{r['name']}: {'started' if f == 'start' else 'finished'} {x[f]}")
                        review.append(r["id"])
                    elif x.get(f) and r.get(f) and x[f] != r[f]:
                        events.append(f"{r['name']}: the source tracker's {f} date reads {x[f]}, this log has "
                                      f"{r[f]}; check.")
                if review and review[-1] == r["id"]:
                    refresh_note(r)
                continue
            taken = {q["id"] for q in rows}
            new = {k: x.get(k) for k in ("name", "type", "start", "end", "url")}
            new["id"] = x["id"] if x["id"] not in taken else next_letter(list(taken))
            new["note"] = neutral_note(x)
            rows.append(new)
            events.append(f"{x['name']}: new ({x.get('start') or 'not released'} to {x.get('end') or 'open'})")
        if checked < (dt.date.fromisoformat(today) - dt.timedelta(1)).isoformat():
            events.insert(0, f"The source google.json was last checked on {checked}; this week's Google check did "
                             "not run there.")
    else:
        live = incident_rows(gc, today)
        known = {norm_url(r.get("url")) for r in rows if r.get("url")}
        if known and not known & {norm_url(x["url"]) for x in live}:
            raise RuntimeError("Google's status feed lists none of the incidents in this log; nothing written in part B.")
        since = gc.get("from") or min((r["start"] for r in rows if r.get("start")), default="0000")
        by_url = {norm_url(r.get("url")): r for r in rows}
        for x in sorted(live, key=lambda r: r["begin"]):
            r = by_url.get(norm_url(x["url"]))
            if r:
                changed = False
                for f in ("start", "end"):
                    if x[f] and (r.get(f) or None) != x[f]:
                        if r.get(f):  # a stated date changed: report, never overwrite silently
                            events.append(f"{r['name']}: Google's {f} date now reads {x[f]}, the log has {r[f]}; check.")
                        else:
                            r[f] = x[f]
                            changed = True
                            events.append(f"{r['name']}: {'started' if f == 'start' else 'finished'} {x[f]}")
                            review.append(r["id"])
                if changed:
                    refresh_note(r)
                continue
            if (x["start"] or x["announced"] or "") < since and (x["begin"][:10] < since):
                continue  # older than the tracker's record
            if x["product"] != "Ranking" and not gc.get("incidents", True):
                continue
            new = {"id": next_letter([q["id"] for q in rows]), "name": x["name"], "type": x["type"],
                   "start": x["start"], "end": x["end"], "note": neutral_note(x), "url": x["url"]}
            rows.append(new)
            events.append(f"{x['name']}: new ({x['start'] or 'not released yet'}"
                          f"{' to ' + x['end'] if x['end'] else ''})")
        checked = today
    dump({"rows": rows, "meta": meta_set(G.get("meta"), "Checked", checked)}, os.path.join(out, "google.json"))
    notes = sorted({r["id"] for r in rows if r["id"] in review and not str(r.get("note") or "").endswith(NOTE_END)})
    touched = sorted(set(review) | {r["id"] for r in rows if r["id"] not in before_ids})
    res["B"] = {"ok": True, "events": events, "note_review": notes, "touched": touched, "upload": ["google"],
                "rows": [{k: r.get(k) for k in ("id", "name", "start", "end")} for r in rows]}


# ---------- part C: traffic ----------

PROTECTED = ("page", "no", "start", "period", "days", "clicks", "per_week", "impressions")
# Rows written by hand often quote whole values: Old: "A" New: "B", Title 'A' -> 'B'.
OPEN_Q = "[\"'\u201c\u201e\u2018\u00ab]"
CLOSE_Q = "[\"'\u201d\u201c\u2019\u00bb]"


CMP_FIELDS = ("cmp_pages", "cmp_names", "cmp_before", "cmp_clicks", "cmp_change", "rel_low", "rel_high", "cmp_note",
              "cmp_final")


def part_c(cfg, data, out, today, res, changes_path, accept_restated=(), log_unverified=False):
    import openpyxl  # only part C needs it
    tc = cfg["traffic"]
    p = lambda n: os.path.join(data, n)
    want = tc.get("sha256", {})
    files = {"refresh": tc.get("refresh", "refresh.py"), "compare": tc.get("compare", "compare.py"),
             "pagemap": tc.get("pagemap", "tracker.json")}
    missing = sorted(set(files) - set(want))
    if missing:
        raise RuntimeError("the run config names no sha256 for: " + ", ".join(missing) + "; nothing written for part C")
    have = {k: sha256(p(f)) if os.path.exists(p(f)) else "missing" for k, f in files.items()}
    bad = {k: v for k, v in have.items() if v != want[k]}
    if "refresh" in bad or "pagemap" in bad:
        raise RuntimeError("sha256 mismatch: " + ", ".join(f"{k} {v[:12]}" for k, v in bad.items()))
    run_compare = "compare" not in bad

    wb = openpyxl.load_workbook(p("sc.xlsx"), read_only=True)
    st = {str(r[0]): ("" if r[1] is None else str(r[1])) for r in wb["status"].iter_rows(values_only=True) if r and r[0]}
    try:
        raw = st.get("last_run_utc", "")
        if not re.search(r"\d[T ]\d", raw):
            raise ValueError
        last = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        last = last if last.tzinfo else last.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        raise RuntimeError(f"the Sheet's last_run_utc is not a time ({st.get('last_run_utc') or 'empty'})")
    if last.date() > dt.date.fromisoformat(today) + dt.timedelta(1):
        raise RuntimeError(f"the Sheet's last_run_utc lies in the future ({st['last_run_utc']})")
    yesterday = (dt.date.fromisoformat(today) - dt.timedelta(1)).isoformat()
    if last.date().isoformat() < yesterday:
        raise RuntimeError(f"Search Console Sheet not refreshed since {last.date().isoformat()}")
    final = iso_day(st.get("latest_final_day"))
    max_age = tc.get("max_final_age_days", 7)
    if not final or final > today:
        raise RuntimeError(f"the Sheet's latest_final_day is not a past date ({st.get('latest_final_day') or 'empty'})")
    if (dt.date.fromisoformat(today) - dt.date.fromisoformat(final)).days > max_age:
        raise RuntimeError(f"Search Console's final data ends {final}, more than {max_age} days ago "
                           "(the Sheet ran, Google's figures are late)")
    warn = []
    if st.get("ga_error"):
        warn.append("GA4 part of the Sheet failed: " + st["ga_error"][:120])

    tmp = os.path.join(out, "_traffic")
    os.makedirs(tmp, exist_ok=True)
    try:
        _part_c_run(cfg, data, out, today, res, changes_path, accept_restated, log_unverified, tc, p, files, want,
                    bad, run_compare, st, final, warn, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _ai_match(pagemap, ai_cfg):
    """The page match for the AI step: the page map's groups, exclude_paths and ignore_case, which the run
    config's traffic.ai may override, plus null_between [from, to], a span whose weeks are unknown."""
    pm = load(pagemap)
    excl = tuple(ai_cfg.get("exclude_paths", pm.get("exclude_paths", [])))
    flags = re.I if ai_cfg.get("ignore_case", pm.get("ignore_case")) else 0
    nb = ai_cfg.get("null_between")
    if nb is not None and (not isinstance(nb, list) or len(nb) != 2 or not all(isinstance(x, str) for x in nb)):
        raise ValueError("traffic.ai.null_between must be [from, to]")
    for v in list(nb or []) + ([ai_cfg["known_from"]] if "known_from" in ai_cfg else []):
        try:
            ok = isinstance(v, str) and dt.date.fromisoformat(v).isoformat() == v
        except ValueError:
            ok = False
        if not ok:
            raise ValueError("traffic.ai dates must be YYYY-MM-DD")
    if nb and nb[0] > nb[1]:
        raise ValueError("traffic.ai.null_between must be [from, to] with from <= to")
    null_from, null_to = nb or (None, None)

    def match(rx, path):
        if rx == "WHOLE":
            return path == "(whole site)"
        return path != "(whole site)" and not path.startswith(excl) and bool(re.search(rx, path, flags))

    def out_of(w):
        return bool(null_from) and w <= null_to and str(dt.date.fromisoformat(w) + dt.timedelta(6)) >= null_from
    return pm.get("pages", []), match, out_of


def _num(v):
    """A count from a Sheet cell: None when empty, an int when a whole number >= 0, else ValueError."""
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0 or v != int(v):
        raise ValueError(f"not a count: {str(v)[:20]!r}")
    return int(v)


def _four(rows, end):
    """The four weekly rows ending at week `end`, or None unless there is exactly one row for each of them."""
    if not end:
        return None
    want = [str(dt.date.fromisoformat(end) - dt.timedelta(7 * k)) for k in (3, 2, 1, 0)]
    got = {}
    for r in rows:
        if r["week"] in want:
            if r["week"] in got:
                return None
            got[r["week"]] = r
    return [got[w] for w in want] if len(got) == 4 else None


def add_ai(tmp, xlsx, pagemap, ai_cfg, warn):
    """Adds Google AI impressions to weekly.json and pages.json in tmp. Works beside any site's refresh.py: it
    matches paths to page groups itself and proves the match on every row by recomputing clicks, impressions and
    ai_clicks, which refresh.py already wrote (a field refresh.py left empty is not compared); on any mismatch it
    adds nothing. A figure is known only for a week the Sheet holds an ai_impressions value for, from the first
    week with any AI figure (or traffic.ai.known_from), outside null_between, and when no matching row of that
    week left the cell empty; unknown is None, never 0. Both files are replaced together or not at all.
    Returns True when the figures were added."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, read_only=True)
    groups, match, out_of = _ai_match(pagemap, ai_cfg)
    it = wb["weekly"].iter_rows(values_only=True)
    head = [str(h or "").strip() for h in next(it)]
    if any(n not in head for n in ("clicks", "impressions", "ai_clicks", "ai_impressions")):
        warn.append("The Sheet's weekly tab has no ai_impressions column; AI impressions not added.")
        return False
    jk, ji, jc, ja = (head.index(n) for n in ("clicks", "impressions", "ai_clicks", "ai_impressions"))
    wk = [(str(r[0])[:10], str(r[1]), _num(r[jk]) or 0, _num(r[ji]) or 0, _num(r[jc]) or 0, _num(r[ja]))
          for r in it if r and r[0]]
    filled = {d for d, *_, ai in wk if ai is not None}
    nonzero = sorted(d for d, p, c, i, ac, ai in wk if ac or ai)
    known_from = ai_cfg.get("known_from") or (nonzero[0] if nonzero else None)
    sums, blank = {}, set()
    for g in groups:
        for d, p, c, i, ac, ai in wk:
            if match(g["regex"], p):
                t = sums.setdefault((g["page"], d), [0, 0, 0, 0])
                t[0] += c
                t[1] += i
                t[2] += ac
                t[3] += ai or 0
                if ai is None:
                    blank.add((g["page"], d))
    wpath, ppath = os.path.join(tmp, "weekly.json"), os.path.join(tmp, "pages.json")
    W, P = load(wpath), load(ppath)
    if not W["rows"] or any(r.get("clicks") is None for r in W["rows"]):
        warn.append("AI impressions not added: weekly rows carry no clicks to prove the page match.")
        return False
    got = lambda r: sums.get((r["page"], r["week"]), [0, 0, 0, 0])
    bad = [r for r in W["rows"]
           if any(r.get(f) is not None and int(got(r)[j]) != r[f]
                  for j, f in ((0, "clicks"), (1, "impressions"), (2, "ai_clicks")))]
    if bad:
        warn.append(f"AI impressions not added: the page match differs from refresh.py's on {len(bad)} rows "
                    f"(first {bad[0]['page']}, {bad[0]['week']}).")
        return False
    known = lambda r: (r["week"] in filled and bool(known_from) and r["week"] >= known_from
                       and not out_of(r["week"]) and (r["page"], r["week"]) not in blank)
    for r in W["rows"]:
        r["ai_impressions"] = int(got(r)[3]) if known(r) else None
    by_page = {}
    for r in W["rows"]:
        by_page.setdefault(r["page"], []).append(r)
    last = max((r["week"] for r in W["rows"]), default=None)
    prev = str(dt.date.fromisoformat(last) - dt.timedelta(28)) if last else None
    for x in P["rows"]:
        rs = by_page.get(x["page"], [])
        for name, end in (("before", prev), ("latest", last)):
            part = _four(rs, end)
            imp = [r.get("ai_impressions") for r in part] if part else [None]
            clk = [r.get("ai_clicks") for r in part] if part else [None]
            ok = None not in imp   # AI clicks are shown only where AI impressions are known
            x["ai_impressions_" + name] = sum(imp) if ok else None
            x["ai_clicks_" + name] = sum(clk) if ok and None not in clk else None
    dump(W, wpath + ".ai")   # refresh.py's files stay as they are; the caller uploads the .ai pair
    dump(P, ppath + ".ai")   # only when this returns True, so the pair goes up together or not at all
    return True


def add_ai_queries(tmp, xlsx, pagemap, ai_cfg, warn, st):
    """Writes ai_queries.json in tmp from the Sheet's ai_queries tab, only for weeks present in weekly.json.
    A Sheet whose status row ai_queries_error is not empty (a failed or cut-off pull) gives nothing: the
    dashboard keeps its last file. Rows only for a page and week whose ai_impressions in weekly is known.
    The status text is never copied (it can hold a search). Returns True when ai_queries.json was written."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx, read_only=True)
    has_tab = "ai_queries" in wb.sheetnames
    if not has_tab and "ai_queries_error" not in st:
        return False                       # a Sheet script without the per-query pull
    if not has_tab or "ai_queries_error" not in st or str(st.get("ai_queries_error") or "").strip():
        warn.append("The Sheet did not finish its ai_queries tab (see its status row ai_queries_error); "
                    "ai_queries not updated, the dashboard keeps the last one.")
        return False
    groups, match, out_of = _ai_match(pagemap, ai_cfg)
    it = wb["ai_queries"].iter_rows(values_only=True)
    head = [str(h or "").strip() for h in next(it, ())]
    need = ("week_start", "query", "path", "ai_clicks", "ai_impressions")
    if any(n not in head for n in need):
        warn.append("The Sheet's ai_queries tab lacks a column; ai_queries not updated.")
        return False
    j = {n: head.index(n) for n in need}
    W = load(os.path.join(tmp, "weekly.json.ai"))
    weeks = {r["week"] for r in W["rows"]}
    known = {(r["page"], r["week"]) for r in W["rows"] if r.get("ai_impressions") is not None}
    aq = {}
    for r in it:
        if not r or not r[j["week_start"]]:
            continue
        w, q, p = str(r[j["week_start"]])[:10], str(r[j["query"]] or "").strip(), str(r[j["path"]] or "")
        if not q or w not in weeks or out_of(w):
            continue
        ai, ac = _num(r[j["ai_impressions"]]), _num(r[j["ai_clicks"]])
        if ai is None or ac is None:
            raise ValueError("an ai_queries row has an empty count")
        for g in groups:
            if g["regex"] != "WHOLE" and (g["page"], w) in known and match(g["regex"], p):
                t = aq.setdefault((g["page"], q, w), [0, 0])
                t[0] += ai
                t[1] += ac
    rows = [dict(page=k, query=q, week=w, ai_impressions=v[0], ai_clicks=v[1])
            for (k, q, w), v in sorted(aq.items(), key=lambda e: (e[0][0], e[0][2], -e[1][0], e[0][1]))]
    src = next((m["value"] for m in W.get("meta", []) if m.get("label") == "Read from"), "Google Search Console")
    dump({"rows": rows, "meta": [{"label": "Read from", "value": src},
                                 {"label": "Note", "value": "A sample: Search Console leaves out rare queries, "
                                                            "so never add these rows up into a total"}]},
         os.path.join(tmp, "ai_queries.json"))
    return True


def _part_c_run(cfg, data, out, today, res, changes_path, accept_restated, log_unverified, tc, p, files, want,
                bad, run_compare, st, final, warn, tmp):
    py = [sys.executable, "-I"]
    try:
        r = subprocess.run(py + [p(files["refresh"]), p("sc.xlsx"), p(files["pagemap"]), changes_path,
                                 p("versions.json"), tmp], capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise RuntimeError("refresh.py ran longer than 10 minutes")
    if r.returncode:
        raise RuntimeError("refresh.py failed: " + (r.stderr or r.stdout).strip()[-300:])
    V0 = load(p("versions.json"))["rows"]
    if run_compare:
        try:
            r = subprocess.run(py + [p(files["compare"]), p("sc.xlsx"), p(files["pagemap"]), changes_path,
                                     os.path.join(tmp, "versions.json"), os.path.join(tmp, "versions_cmp.json")],
                               capture_output=True, text=True, timeout=600)
            rc, msg = r.returncode, (r.stderr or r.stdout).strip()[-120:]
        except subprocess.TimeoutExpired:
            rc, msg = 1, "ran longer than 10 minutes"
        if rc:
            warn.append("Comparison step failed: " + msg)
            run_compare = False
        else:
            a = load(os.path.join(tmp, "versions.json"))["rows"]
            b = load(os.path.join(tmp, "versions_cmp.json"))["rows"]
            strip = lambda v: {k: x for k, x in v.items() if k not in CMP_FIELDS}
            if [v.get("id") for v in a] == [v.get("id") for v in b] and \
                    all(strip(x) == strip(y) for x, y in zip(a, b)):
                os.replace(os.path.join(tmp, "versions_cmp.json"), os.path.join(tmp, "versions.json"))
            else:
                warn.append("The comparison step changed stretches, not only comparison fields.")
                run_compare = False
    else:
        warn.append("compare.py sha256 differs; comparison skipped.")
    if log_unverified and run_compare:
        run_compare = False
        warn.append("The title check failed, so the change log may be incomplete; comparisons are not stored this week.")
    if not run_compare:
        warn.insert(0, "No comparison this week: versions.json is not updated, the last verified one stays.")

    W0, W1 = load(p("weekly.json"))["rows"], load(os.path.join(tmp, "weekly.json"))["rows"]
    V1 = load(os.path.join(tmp, "versions.json"))["rows"]
    P1 = load(os.path.join(tmp, "pages.json"))["rows"]
    P0 = load(p("pages.json"))["rows"]
    site = tc.get("site_page", "site")
    fails = []
    if tc.get("pages_count") and len(P1) != tc["pages_count"]:
        fails.append(f"pages.json has {len(P1)} rows, expected {tc['pages_count']}")
    pkeys = [x.get("page") for x in P1]
    if len(pkeys) != len(set(pkeys)):
        fails.append("a page appears twice in pages.json")
    map_keys = {g["page"] for g in load(p(files["pagemap"])).get("pages", [])}
    if map_keys and set(pkeys) != map_keys:
        fails.append("pages.json pages differ from the page map: "
                     + ", ".join(sorted(map(str, set(pkeys) ^ map_keys)))[:200])
    wkeys = [(w.get("page"), w.get("week")) for w in W1]
    if len(wkeys) != len(set(wkeys)):
        fails.append("a page and week appear twice in weekly.json")
    weeks0 = {w["week"] for w in W0 if w.get("page") == site}
    weeks1 = {w["week"] for w in W1 if w.get("page") == site}
    srow = next((x for x in P1 if x.get("page") == site), None)
    if not weeks1 or srow is None:
        fails.append(f"no whole-site rows for page key '{site}' in weekly.json or pages.json")
    if weeks0 and weeks1 and max(weeks1) < max(weeks0):
        fails.append(f"newest week {max(weeks1)} is older than before ({max(weeks0)})")
    gone = sorted(weeks0 - weeks1)
    if gone and weeks1:
        fails.append(f"{len(gone)} whole-site weeks present before are missing, first {gone[0]}")
    s0 = {w["week"]: w.get("clicks") or 0 for w in W0 if w.get("page") == site}
    pct, abs_ok = tc.get("max_site_diff_pct", 5), tc.get("max_site_diff_clicks", 0)
    for w in W1:
        if w.get("page") == site and w["week"] in s0:
            a, b = s0[w["week"]], w.get("clicks") or 0
            if (a == 0 and b != 0) or (abs(b - a) > abs_ok and a and abs(b - a) / a * 100 > pct):
                fails.append(f"whole-site clicks for week {w['week']} moved from {a} to {b}")
    ids = [v["id"] for v in V1]
    if len(ids) != len(set(ids)):
        fails.append("an id appears twice in versions.json")
    labels = {pg["page"]: pg["label"] for pg in load(p(files["pagemap"])).get("pages", [])}
    forbid = set(tc.get("forbidden_cmp_names", []))
    restated = []
    if run_compare:
        for v in V1:
            text = str(v.get("cmp_names") or "")
            names = {n.strip() for n in text.split(",") if n.strip()}
            # a label with a comma in it ("Home page, https://") can only be found as text
            hit = {n for n in forbid | {labels.get(v["page"], "\0")} if (n in text if "," in n else n in names)}
            if hit:
                fails.append(f"{v['id']} compares against {', '.join(sorted(hit))}")
        new_by_id = {v["id"]: v for v in V1}
        for v in V0:  # a stretch whose comparison was final keeps it, unless a person accepted the restatement
            if v.get("cmp_final") and v["id"] not in accept_restated:
                w = new_by_id.get(v["id"])
                if w is None or any(v.get(f) != w.get(f) for f in CMP_FIELDS + PROTECTED):
                    restated.append(v["id"])
        if restated:
            fails.append(f"{len(restated)} finished comparisons would change or vanish ({', '.join(restated[:8])}); "
                         "if a change was added to the log by hand, a person reruns with --accept-restated")
    for f in tc.get("required_site_fields", []):
        if f not in (srow or {}):
            fails.append(f"the whole-site row of pages.json has no {f}")
    if fails:
        raise RuntimeError("checks failed, nothing written for part C: " + "; ".join(fails))

    upload = ["weekly", "versions", "pages"] if run_compare else ["weekly", "pages"]
    try:  # AI impressions are an extra: a failure here is a warning, never a stop
        added = add_ai(tmp, p("sc.xlsx"), p(files["pagemap"]), tc.get("ai", {}), warn)
    except Exception as e:  # noqa
        added = False
        warn.append(f"AI impressions not added: {type(e).__name__}: {str(e)[:150]}")
    if added:
        try:
            if add_ai_queries(tmp, p("sc.xlsx"), p(files["pagemap"]), tc.get("ai", {}), warn, st):
                upload.append("ai_queries")
        except Exception as e:  # noqa  (no query text in the message: queries can hold names)
            warn.append(f"ai_queries not updated (AI impressions were added): {type(e).__name__}")
    for n in upload:
        ai = ".ai" if added and n in ("weekly", "pages") else ""
        os.replace(os.path.join(tmp, f"{n}.json{ai}"), os.path.join(out, f"{n}.json"))

    old_final = {v["id"] for v in V0 if v.get("cmp_final")}
    old_ids = {v["id"] for v in V0}
    closed = [v for v in V1 if v.get("cmp_final") and v["id"] not in old_final and v["page"] != site] if run_compare else []
    opened = [v for v in V1 if v["id"] not in old_ids and v.get("no") and v.get("cmp_pages") == 0] if run_compare else []
    batches = {}
    for v in opened:
        batches.setdefault(v["start"], set()).add(v["page"])
    old_p = {x["page"]: x for x in P0}
    movers = [{"page": x["page"], "label": x.get("label"), "before": x.get("before"), "latest": x.get("latest")}
              for x in P1 if x["page"] != site and abs((x.get("latest") or 0) - (x.get("before") or 0)) >= 10]
    res["C"] = {"ok": True, "latest_final_day": final, "last_run_utc": st.get("last_run_utc"),
                "warnings": warn, "site": srow, "movers": movers,
                "closed": [{k: v.get(k) for k in ("id", "page", "period", "cmp_pages", "cmp_change", "rel_low",
                                                   "rel_high", "cmp_note")} for v in closed],
                "batches": [{"date": d, "pages": sorted(ps)} for d, ps in sorted(batches.items())
                            if len(ps) > 1],
                "compare_ran": run_compare, "upload": upload,
                "site_before_run": {k: old_p.get(site, {}).get(k) for k in ("before", "latest")}}


# ---------- summary ----------

def plus28(d):
    return (dt.date.fromisoformat(d) + dt.timedelta(28)).isoformat()


def summary_md(cfg, res, today, changes):
    """Every line the final message may use. A quiet week is marked so; any other week is reported line by line."""
    L = [f"# {cfg.get('site', 'Site')} weekly check, {today}", ""]
    A, B, C = res.get("A", {}), res.get("B", {}), res.get("C", {})
    for k in ("A", "B", "C"):
        if res.get(k, {}).get("error"):
            L.append(f"- **Part {k} failed:** {res[k]['error']}")
    for a in A.get("alerts", []):
        L.append(f"- **Possible error:** {a}")
    for w in C.get("warnings", []):
        L.append(f"- **Warning:** {w}")
    if C.get("ok") and A.get("error"):
        L.append("- **Provisional:** the title check failed, so the log may miss changes; stretches, next-edit "
                 "dates and comparisons below are provisional until the log is checked.")
    if A.get("ok"):
        L.append(f"- **Titles:** {A['pages']} pages read, {len(A['added'])} changes logged"
                 + (" (baseline saved, nothing logged)" if A.get("baseline") else "") + ".")
    for r in A.get("added", []):
        L.append(f"- **{r['label']}:** {r['what']} on {r['date']} ({r['detail'][:200]}). Leave alone until {plus28(r['date'])}.")
    for u in A.get("unreadable", []):
        L.append(f"- **Could not be read (removed or down, not logged):** {u.split(' (')[0]}")
    for u in A.get("unmapped", []):
        L.append(f"- **New page in no page group, not logged:** {u}")
    for s_ in A.get("skipped", []):
        L.append(f"- **Not logged:** {s_}")
    for u in A.get("unexplained", []):
        L.append(f"- **Saved, change unknown:** {u}")
    for e in B.get("events", []):
        L.append(f"- **Google:** {e}")
    rows = {r["id"]: r for r in B.get("rows", [])}
    for gid in B.get("touched", []):
        g = rows.get(gid, {})
        st = iso_day(g.get("start"))
        if not st:
            continue
        lo = (dt.date.fromisoformat(st) - dt.timedelta(28)).isoformat()
        hi = iso_day(g.get("end")) or today
        inside = [c for c in changes if lo <= (iso_day(c.get("date")) or "") <= hi]
        pages = sorted({c.get("label") or c.get("page") for c in inside})
        L.append(f"- **{g.get('name')}, changes from {lo} to {hi}:** "
                 + (f"{len(inside)} ({', '.join(pages[:12])}{' …' if len(pages) > 12 else ''})" if inside else "none"))
    if C.get("ok"):
        s = C["site"]
        line = (f"- **Traffic:** calculated to {C['latest_final_day']}. Whole site {s.get('latest')} clicks in the "
                f"latest four weeks against {s.get('before')} the four before")
        if s.get("last_year") is not None:
            line += f" and {s['last_year']} in the same weeks a year earlier"
        L.append(line + ".")
        for m in C["movers"]:
            L.append(f"  - {m['label']}: {m['before']} to {m['latest']} clicks")
        for c in C["closed"]:
            if c.get("rel_low") is not None:
                L.append(f"- **Stretch closed, {c['page']} ({c['period']}):** untouched pages {c['cmp_change']} % "
                         f"({c['cmp_pages']} pages), this page against them {c['rel_low']} % to {c['rel_high']} %.")
            else:
                L.append(f"- **Stretch closed, {c['page']} ({c['period']}):** {c.get('cmp_note') or 'no comparison'}")
        for b in C["batches"]:
            L.append(f"- **Changed together on {b['date']}:** {', '.join(b['pages'])}; "
                     "no untouched page left to compare with.")
    if B.get("note_review"):
        L.append(f"- **Note to check by hand later (not in this run):** Google update(s) {', '.join(B['note_review'])}.")
    quiet = (all(res.get(k, {}).get("ok", True) for k in "ABC") and not A.get("added") and not A.get("alerts")
             and not A.get("unreadable") and not A.get("unmapped") and not A.get("skipped")
             and not A.get("unexplained") and not B.get("events") and not C.get("warnings") and not C.get("movers")
             and not C.get("closed") and not C.get("batches"))
    L.append("")
    L.append("Upload: " + ", ".join(f"{n}.json" for k in "ABC" for n in res.get(k, {}).get("upload", [])))
    L.append("Quiet week: " + ("yes" if quiet else "no"))
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--parts", default="ABC")
    ap.add_argument("--today", help="tests only; a scheduled run never passes it")
    ap.add_argument("--baseline", action="store_true",
                    help="new tracker only: save the live titles as the first titles.json, log nothing")
    ap.add_argument("--accept-restated", default="",
                    help="comma-separated stretch ids whose finished comparison may change (a person's decision)")
    a = ap.parse_args()
    if os.path.isdir(a.out) and os.listdir(a.out):
        sys.exit("OUT must be a new, empty folder for every run")
    cfg = load(a.config)
    tz = ZoneInfo(cfg.get("tz", "Europe/Berlin"))
    today = a.today or dt.datetime.now(tz).date().isoformat()
    tag = today.replace("-", "")
    os.makedirs(a.out, exist_ok=True)
    tcfg = cfg.get("titles", {})
    hosts = {urllib.parse.urlsplit(u).hostname for u in [tcfg.get("sitemap"), tcfg.get("endpoint")] if u}
    hosts = {h for h in hosts if h}
    hosts |= {("www." + h) if not h.startswith("www.") else h[4:] for h in hosts}  # the site with and without www
    hosts |= set(cfg.get("allowed_hosts", []))
    hosts.add(urllib.parse.urlsplit(FEED).hostname)
    ALLOWED_HOSTS.clear()
    ALLOWED_HOSTS.update(h.lower() for h in hosts if h)
    res = {"site": cfg.get("site"), "today": today, "run_utc": dt.datetime.now(dt.timezone.utc).isoformat()}
    if "A" in a.parts:
        try:
            part_a(cfg, a.data, a.out, today, tag, res, baseline=a.baseline)
        except Exception as e:
            res["A"] = {"ok": False, "error": str(e)[:400]}
    if "B" in a.parts:
        try:
            part_b(cfg, a.data, a.out, today, res)
        except Exception as e:
            res["B"] = {"ok": False, "error": str(e)[:400]}
    if "C" in a.parts:
        chg = os.path.join(a.out, "changes.json")
        chg = chg if os.path.exists(chg) else os.path.join(a.data, "changes.json")
        try:
            part_c(cfg, a.data, a.out, today, res, chg,
                   accept_restated=tuple(x.strip() for x in a.accept_restated.split(",") if x.strip()),
                   log_unverified=("A" in a.parts and not res.get("A", {}).get("ok")))
        except Exception as e:
            res["C"] = {"ok": False, "error": str(e)[:400]}
    res["upload"] = [f"{n}.json" for k in "ABC" for n in res.get(k, {}).get("upload", [])]
    try:
        chg = os.path.join(a.out, "changes.json")
        changes = load(chg if os.path.exists(chg) else os.path.join(a.data, "changes.json"))["rows"]
        md = summary_md(cfg, res, today, changes)
    except Exception as e:  # a broken summary never leaves an upload list behind
        res["upload"], res["summary_error"] = [], str(e)[:300]
        md = f"# {cfg.get('site', 'Site')} weekly check, {today}\n\n- **Summary failed, upload nothing:** {e}\n"
    dump(res, os.path.join(a.out, "summary.json"))
    with open(os.path.join(a.out, "summary.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(open(os.path.join(a.out, "summary.md"), encoding="utf-8").read())
    return 0 if all(res.get(k, {}).get("ok", True) for k in a.parts) else 1


if __name__ == "__main__":
    sys.exit(main())
