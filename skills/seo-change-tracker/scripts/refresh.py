"""Rebuilds the traffic files of an SEO change tracker from the weekly Search Console Sheet.

Usage: python3 refresh.py sheet.xlsx tracker.json changes.json versions.json OUTDIR
Writes OUTDIR/weekly.json, OUTDIR/pages.json and OUTDIR/versions.json. Read-only on its inputs.

sheet.xlsx    the Sheet exported as .xlsx, with the tabs status, weekly and daily (and optionally
              ga_landing), as described in the skill's SKILL.md
tracker.json  the site's settings and page groups (see tracker.example.json)
changes.json  the change log, {"rows": [...]}
versions.json the previous output's versions.json, or {"rows": []} on the first run

Needs openpyxl. Published with the seo-change-tracker skill by Meili Wyss, CC BY 4.0.
"""
import datetime as dt
import json
import re
import sys

import openpyxl

D = dt.date.fromisoformat
xlsx, cfg_path, chg, ver, out = sys.argv[1:6]
CFG = json.load(open(cfg_path, encoding="utf-8"))
P = CFG["pages"]
FIRST_WEEK = CFG["first_week"]                      # first week shown; weeks run from this weekday
BASE = CFG["baseline"]                              # {"date", "what"}: the start of measurement
MIN = CFG.get("min_clicks", 20)                     # no percentage below this many clicks on either side
EXCLUDE = tuple(CFG.get("exclude_paths", []))       # paths never counted for a page, e.g. "/wp-content/"
CONV = CFG.get("conversions")                       # optional GA4 part, see tracker.example.json

wb = openpyxl.load_workbook(xlsx, read_only=True)
status = {r[0]: str(r[1]) for r in wb["status"].iter_rows(values_only=True) if r and r[0]}
LAST = D(status["latest_final_day"])
AI_FROM = status.get("ai_coverage_from") or None
AI_TO = status.get("ai_coverage_to") or None


def rows(name):
    it = wb[name].iter_rows(values_only=True)
    header = next(it)
    ai_column = header.index("ai_impressions") if "ai_impressions" in header else None
    return [(str(r[0])[:10], str(r[1]), r[2] or 0, r[3] or 0, r[4] or 0,
             (r[5] or 0) if len(r) > 5 else 0, (r[ai_column] or 0) if ai_column is not None else 0)
            for r in it if r and r[0]], ai_column is not None


(WK, WEEKLY_AI), (DY, DAILY_AI) = rows("weekly"), rows("daily")
assert min(r[0] for r in DY) <= FIRST_WEEK, "the daily tab does not reach back to " + FIRST_WEEK
AI_WEEKS = {row[0] for row in WK if row[1] == "(whole site)"} if WEEKLY_AI else set()
AI_DAYS = {row[0] for row in DY if row[1] == "(whole site)"} if DAILY_AI else set()


def match(rx, path):
    if rx == "WHOLE":
        return path == "(whole site)"
    return path != "(whole site)" and not path.startswith(EXCLUDE) and re.search(rx, path)


def agg(data, rx):
    s = {}
    for d, p, c, i, pos, ac, ai in data:
        if match(rx, p):
            t = s.setdefault(d, [0, 0, 0, 0, 0])
            t[0] += c; t[1] += i; t[2] += pos * i; t[3] += ac; t[4] += ai
    return s


fmt = lambda d: f"{d.day} {d:%b}"
weeks = sorted({r[0] for r in WK if r[0] >= FIRST_WEEK})


def week_of(d):
    n = (D(d) - D(FIRST_WEEK)).days
    return str(D(FIRST_WEEK) + dt.timedelta(n // 7 * 7))


def ai_impressions(data, buckets, available, days_per_bucket=1):
    if not (buckets and AI_FROM and AI_TO):
        return None
    first, last = D(buckets[0]), D(buckets[-1])
    end = last + dt.timedelta(days_per_bucket - 1)
    expected = range(0, (last - first).days + 1, days_per_bucket)
    if (AI_FROM <= str(first) and str(end) <= min(AI_TO, str(LAST)) and
            all(str(first + dt.timedelta(n)) in available for n in expected)):
        return int(sum(data[x][4] for x in buckets if x in data))
    return None


# Conversions from Google search visitors, by landing page (GA4, consenting visitors only).
GA, GA_START = [], None
if CONV and "ga_landing" in wb.sheetnames:
    it = wb["ga_landing"].iter_rows(values_only=True)
    next(it)
    for r in it:
        if not r or not r[0] or r[2] != CONV.get("channel", "Organic Search") or r[3] not in CONV["events"]:
            continue
        p = str(r[1])
        if p == "(not set)":
            continue
        p = p if p.endswith("/") or "." in p.rsplit("/", 1)[-1] else p + "/"
        GA.append((str(r[0])[:10], p, int(r[4] or 0), r[3]))
    if GA:
        GA_START = week_of(min(g[0] for g in GA))   # first week with a recorded conversion


def conversions(rx, only=None):
    b = {}
    for d, p, n, ev in GA:
        if (only is None or ev == only) and (rx == "WHOLE" or match(rx, p)):
            b[week_of(d)] = b.get(week_of(d), 0) + n
    return b


changes = [c for c in json.load(open(chg, encoding="utf-8"))["rows"] if c.get("kind") != "Google"]
changes = [c for c in changes if not c.get("minor") and not c.get("package_of")]  # listed, but open no new stretch
weekly, pages = [], []
PRIMARY = CONV.get("primary") if CONV else None
for pg in P:
    k, rx = pg["page"], pg["regex"]
    w = agg(WK, rx)
    has_ly = any(w.get(str(D(x) - dt.timedelta(364)), [0])[0] for x in weeks)
    cv = conversions(rx) if GA else {}
    pr = conversions(rx, PRIMARY) if GA and PRIMARY else {}
    for x in weeks:
        c, i, ps, ac, _ = w.get(x, [0, 0, 0, 0, 0])
        ly = str(D(x) - dt.timedelta(364))
        weekly.append(dict(
            page=k, week=x, clicks=int(c), impressions=int(i),
            ctr=round(100 * c / i, 1) if i else None, position=round(ps / i, 1) if i else None, ai_clicks=int(ac),
            ai_impressions=ai_impressions(w, [x], AI_WEEKS, 7),
            conversions=(cv.get(x, 0) if x >= GA_START else None) if GA else None,
            primary=(pr.get(x, 0) if x >= GA_START else None) if GA and PRIMARY else None,
            clicks_last_year=int(w[ly][0]) if has_ly and ly in w else (0 if has_ly and ly >= min(r[0] for r in WK) else None)))
    b4, l4 = weeks[-8:-4], weeks[-4:]
    sm = lambda ws, j: int(sum(w[x][j] for x in ws if x in w))
    a, b = sm(b4, 0), sm(l4, 0)
    ly = int(sum(w.get(str(D(x) - dt.timedelta(364)), [0])[0] for x in l4)) if has_ly else None
    own = [c for c in changes if c["page"] == k]
    if k == "site":
        own = [c for c in changes if c["page"] == "site"]
    last = own[-1] if own else BASE
    span = lambda ws: f"{fmt(D(ws[0]))} – {fmt(D(ws[-1]) + dt.timedelta(6))}"
    full = bool(GA) and b4[0] >= GA_START
    pages.append(dict(
        page=k, label=pg["label"], before=a, latest=b, diff=b - a,
        change=round(100 * (b / a - 1)) if a >= MIN and b >= MIN else None,
        last_year=ly, impr_before=sm(b4, 1), impr_latest=sm(l4, 1), last_date=last["date"], last_what=last["what"],
        ai_impr_before=ai_impressions(w, b4, AI_WEEKS, 7),
        ai_impr_latest=ai_impressions(w, l4, AI_WEEKS, 7),
        before_label=span(b4), latest_label=span(l4), data_to=f"{LAST.day} {LAST:%B %Y}",
        cv_before=(sum(cv.get(x, 0) for x in b4) if full else None), cv_latest=(sum(cv.get(x, 0) for x in l4) if GA else None),
        pr_before=(sum(pr.get(x, 0) for x in b4) if full and PRIMARY else None),
        pr_latest=(sum(pr.get(x, 0) for x in l4) if GA and PRIMARY else None)))

# Stretches between changes. Stretches closed before the last refresh stay frozen, the open one is
# recounted, and each new change opens a new stretch. The change day itself is left out.
V = json.load(open(ver, encoding="utf-8"))
old_to = D(next((m["value"] for m in V.get("meta", []) if m["label"] == "Data to"), BASE["date"]))
vers = []
for pg in P:
    k, rx = pg["page"], pg["regex"]
    mine = sorted([r for r in V["rows"] if r["page"] == k], key=lambda r: r["no"])
    if not mine:                                    # first run, or a page added later
        mine = [dict(id=f"{k}-0", page=k, no=0, start=BASE["date"], what=BASE["what"], clicks=None)]
    known = {r["start"] for r in mine}
    for c in changes:
        if c["page"] == k and c["date"] > max(known) and c["date"] not in known:
            nx = max(r["no"] for r in mine) + 1
            mine.append(dict(id=f"{k}-{nx}", page=k, no=nx, start=c["date"], what=c["what"], clicks=None))
            known.add(c["date"])
        elif c["page"] == k and c["date"] == mine[-1]["start"] and mine[-1]["clicks"] is None and c["what"] not in mine[-1]["what"]:
            mine[-1]["what"] += "; " + c["what"]
    d = agg(DY, rx)
    for j, r in enumerate(mine):
        a = D(r["start"]) + dt.timedelta(1 if r["no"] else 0)
        b = D(mine[j + 1]["start"]) - dt.timedelta(1) if j + 1 < len(mine) else LAST
        days = [str(a + dt.timedelta(n)) for n in range((b - a).days + 1)]
        ai = ai_impressions(d, days, AI_DAYS)
        if (r.get("clicks") is not None and b <= old_to and j + 1 < len(mine)
                and D(mine[j + 1]["start"]) <= old_to + dt.timedelta(1)):
            if r.get("ai_impressions") is None:
                r["ai_impressions"] = ai
            vers.append(r)
            continue
        if b < a:
            vers.append(dict(r, period=f"from {fmt(D(r['start']))}", days=None, clicks=None, per_week=None, change=None,
                             impressions=None, ctr=None, position=None, ai_clicks=None, ai_impressions=None))
            continue
        totals = [d[x] for x in days if x in d]
        c, i, ps, ac = (sum(row[index] for row in totals) for index in range(4))
        pw = round(c / len(days) * 7, 1)
        prev = vers[-1] if vers and vers[-1]["page"] == k else None
        ch = (round(100 * (pw / prev["per_week"] - 1))
              if prev and prev.get("clicks") and prev["clicks"] >= MIN and c >= MIN and prev["per_week"] else None)
        vers.append(dict(r, period=f"{fmt(a)} – {fmt(b)}", days=len(days), clicks=int(c), per_week=pw, change=ch,
                         impressions=int(i), ctr=round(100 * c / i, 1) if i else None,
                         position=round(ps / i, 1) if i else None, ai_clicks=int(ac), ai_impressions=ai))

src = f"Google Search Console via the Sheet \"{CFG.get('sheet_name', 'Search Console weekly')}\", web search, final data to {LAST}"
for name, rs in [("weekly", weekly), ("pages", pages)]:
    json.dump({"rows": rs, "meta": [{"label": "Read from", "value": src}]},
              open(f"{out}/{name}.json", "w", encoding="utf-8"), ensure_ascii=False)
json.dump({"rows": vers, "meta": [{"label": "Read from", "value": src}, {"label": "Data to", "value": str(LAST)}]},
          open(f"{out}/versions.json", "w", encoding="utf-8"), ensure_ascii=False)
print("ok", LAST, len(weekly), len(vers), len(pages))
