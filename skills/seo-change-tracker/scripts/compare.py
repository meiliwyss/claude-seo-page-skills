"""Adds the comparison group to the stretches of an SEO change tracker.

Usage: python3 compare.py sheet.xlsx settings.json changes.json versions.json OUT.json
Run it after refresh.py, on the versions.json that refresh.py has just written. Writes OUT.json:
the same rows, each with the comparison fields below. Read-only on its inputs.

sheet.xlsx     the Sheet exported as .xlsx, with the tabs status and daily
settings.json  the site's settings: the page groups under "pages" and, optionally,
               "compare": {"exclude": ["home"], "min_clicks": 50, "clean_days": 28},
               "min_clicks" (for the page itself, default 20), "exclude_paths" and "ignore_case"
changes.json   the change log, {"rows": [...]}
versions.json  the stretches between changes, {"rows": [...], "meta": [...]}

For a stretch of one page that follows a change, the comparison pages are all other page groups
that had no change from "clean_days" days before that change to the end of the stretch. The
whole-site row and the groups under "exclude" never count. Their clicks are added up over the days
of the stretch and over the days of the page's stretch before it.

Fields written on every row:
  cmp_pages, cmp_names   how many comparison pages, and their labels as one text
  cmp_before, cmp_clicks their clicks in the stretch before and in this stretch
  cmp_change             their change in clicks a week, in percent (needs "compare.min_clicks" on both sides)
  rel_low, rel_high      this page against them, as a range in percent (the page needs "min_clicks" on both sides)
  cmp_note               the reason when there is no comparison, otherwise ""
  cmp_final              true once the stretch is closed; a closed stretch is not worked out again

The range shows a difference. It does not show what caused it, and real ranges are wider,
because clicks vary more than the sum assumes.

Needs openpyxl. Published with the seo-change-tracker skill by Meili Wyss, CC BY 4.0.
"""
import datetime as dt
import json
import math
import re
import sys

import openpyxl

D = dt.date.fromisoformat
xlsx, cfg_path, chg_path, ver_path, out_path = sys.argv[1:6]
CFG = json.load(open(cfg_path, encoding="utf-8"))
P = CFG["pages"]
CMP = CFG.get("compare", {})
SKIP = set(CMP.get("exclude", []))          # groups that never count as comparison pages
GROUP_MIN = CMP.get("min_clicks", 50)       # the comparison pages need this many clicks on both sides
CLEAN = CMP.get("clean_days", 28)           # no change this many days before the change, nor during the stretch
PAGE_MIN = CFG.get("min_clicks", 20)        # the page itself needs this many clicks on both sides
EXCLUDE = tuple(CFG.get("exclude_paths", []))
FLAGS = re.I if CFG.get("ignore_case") else 0
FIELDS = ("cmp_pages", "cmp_names", "cmp_before", "cmp_clicks", "cmp_change", "rel_low", "rel_high", "cmp_note")

wb = openpyxl.load_workbook(xlsx, read_only=True)
status = {r[0]: str(r[1]) for r in wb["status"].iter_rows(values_only=True) if r and r[0]}
LAST = D(status["latest_final_day"])

DAILY = {}                                  # path -> {day: clicks}
it = wb["daily"].iter_rows(values_only=True)
next(it)
for r in it:
    if r and r[0] and str(r[1]) != "(whole site)":
        days = DAILY.setdefault(str(r[1]), {})
        day = str(r[0])[:10]
        days[day] = days.get(day, 0) + (r[2] or 0)
FIRST_DAY = min(d for days in DAILY.values() for d in days)

log_key = lambda pg: pg.get("log", pg["page"])   # the name a page group has in the change log
is_whole = lambda pg: pg["regex"] == "WHOLE"


def match(rx, path):
    return not path.startswith(EXCLUDE) and re.search(rx, path, FLAGS) is not None


def clicks(groups, a, b):
    """Clicks of all paths in these page groups from day a to day b; a path in two groups counts once."""
    if b < a:
        return 0
    rxs = [g["regex"] for g in groups]
    lo, hi = str(a), str(b)
    return int(sum(n for path, days in DAILY.items() if any(match(rx, path) for rx in rxs)
                   for day, n in days.items() if lo <= day <= hi))


changes = [c for c in json.load(open(chg_path, encoding="utf-8"))["rows"]
           if c.get("kind") != "Google" and not c.get("minor") and not c.get("package_of")]
V = json.load(open(ver_path, encoding="utf-8"))
rows_of = {}
for r in V["rows"]:
    rows_of.setdefault(r["page"], []).append(r)
for rs in rows_of.values():
    rs.sort(key=lambda r: r["no"])

SITE_DATES = {c["date"] for c in changes if c["page"] in {log_key(pg) for pg in P if is_whole(pg)}}


def change_dates(pg):
    """Every day this page group changed: from the change log, and from its own stretches."""
    return ({c["date"] for c in changes if c["page"] == log_key(pg)}
            | {r["start"] for r in rows_of.get(pg["page"], []) if r["no"] > 0})


CHANGED = {pg["page"]: change_dates(pg) for pg in P}


def bounds(rs, j):
    a = D(rs[j]["start"]) + dt.timedelta(1 if rs[j]["no"] else 0)
    b = D(rs[j + 1]["start"]) - dt.timedelta(1) if j + 1 < len(rs) else LAST
    return a, b


def compare(pg, rs, j):
    r = rs[j]
    out = dict.fromkeys(FIELDS)
    out["cmp_note"] = ""
    if is_whole(pg):
        out["cmp_note"] = "Whole site: the comparison pages are part of it"
        return out
    if j == 0:
        out["cmp_note"] = "First stretch: nothing to compare with"
        return out
    a, b = bounds(rs, j)
    a0, b0 = bounds(rs, j - 1)
    lo, hi = str(D(r["start"]) - dt.timedelta(CLEAN)), str(max(b, D(r["start"])))   # the change day itself counts
    hit = lambda days: any(lo <= d <= hi for d in days)
    members = [] if hit(SITE_DATES) else [
        q for q in P if not is_whole(q) and q["page"] not in SKIP and log_key(q) != log_key(pg)
        and not hit(CHANGED[q["page"]])]
    out["cmp_pages"] = len(members)
    out["cmp_names"] = ", ".join(q["label"] for q in members)
    if not members:
        out["cmp_note"] = "No comparison possible: every comparable page changed"
        return out
    if str(a0) < FIRST_DAY:
        out["cmp_note"] = f"No comparison possible: daily figures start on {FIRST_DAY}"
        return out
    g0, g1 = clicks(members, a0, b0), clicks(members, a, b)
    out["cmp_before"], out["cmp_clicks"] = g0, g1
    if g0 < GROUP_MIN or g1 < GROUP_MIN:
        out["cmp_note"] = f"No comparison possible: untouched pages have too few clicks ({g0} before, {g1} after)"
        return out
    d0, d1 = (b0 - a0).days + 1, (b - a).days + 1
    out["cmp_change"] = round(100 * ((g1 / d1) / (g0 / d0) - 1))
    c0, c1 = rs[j - 1].get("clicks"), r.get("clicks")
    if c0 and c1 and c0 >= PAGE_MIN and c1 >= PAGE_MIN:
        ratio = (c1 * g0) / (c0 * g1)       # the days cancel out: page and group use the same days
        spread = math.exp(1.96 * math.sqrt(1 / c0 + 1 / c1 + 1 / g0 + 1 / g1))
        out["rel_low"], out["rel_high"] = round(100 * (ratio / spread - 1)), round(100 * (ratio * spread - 1))
    return out


done, shown, warn = [], 0, []
for pg in P:
    rs = rows_of.get(pg["page"], [])
    for j, r in enumerate(rs):
        a, b = bounds(rs, j)
        if r.get("days") is not None and b >= a and r["days"] != (b - a).days + 1:
            warn.append(f"{r['id']}: {r['days']} days in the file, {(b - a).days + 1} from its dates")
        if not r.get("cmp_final"):
            r.update(compare(pg, rs, j))
            r["cmp_final"] = j + 1 < len(rs) and b <= LAST
        shown += r.get("cmp_change") is not None
        done.append(r)
known = {id(r) for r in done}
done += [r for r in V["rows"] if id(r) not in known]    # rows of pages that are no longer in the settings

# Changes that opened no stretch of their own. They still take a page out of the comparison group.
starts = {}
for pg in P:
    starts.setdefault(log_key(pg), set()).update(r["start"] for r in rows_of.get(pg["page"], []))
loose = [c.get("id", c["date"]) for c in changes if c["page"] in starts and c["date"] not in starts[c["page"]]]

meta = [m for m in V.get("meta", []) if m.get("label") != "Comparison"]
meta.append({"label": "Comparison", "value": (
    f"Each stretch is set against the pages nobody changed from {CLEAN} days before the change to the end of the "
    f"stretch. The whole site{' and ' + ', '.join(sorted(SKIP)) if SKIP else ''} never count. "
    f"No figure under {GROUP_MIN} clicks on either side. A difference, not a cause.")})
json.dump({"rows": done, "meta": meta}, open(out_path, "w", encoding="utf-8"), ensure_ascii=False)
print("ok", LAST, len(done), "stretches,", shown, "with a comparison figure")
if loose:
    print("changes without a stretch of their own:", ", ".join(loose))
for w in warn:
    print("check:", w)
