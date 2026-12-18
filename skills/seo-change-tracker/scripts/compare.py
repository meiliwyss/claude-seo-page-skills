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

Set compare.candidates to lists of similar page keys, chosen before looking at post-edit data.
Candidates must pass a pre-edit trend check and stay unchanged across both measured stretches.
An existing config without candidates still gets an exploratory comparison.

Fields written on every row:
  cmp_pages, cmp_names   how many comparison pages, and their labels as one text
  cmp_before, cmp_clicks their clicks in the stretch before and in this stretch
  cmp_change             their change in clicks a week, in percent (needs "compare.min_clicks" on both sides)
  rel_low, rel_high      this page against them, as a range in percent (the page needs "min_clicks" on both sides)
  cmp_note               the reason when there is no comparison, otherwise ""
  cmp_method, cmp_rejected   the method and reasons named candidates were excluded
  cmp_final              true once the stretch is closed; a closed stretch is not worked out again

Set compare.ai_impressions to an object to also emit ai_comparison with the edited and comparison
pages' impression counts and the gap in growth rates. This requires configured candidates and
confirmed generative AI coverage. The existing click comparison fields are independent.

The range shows a difference. It does not show what caused it, and real ranges are wider,
because clicks vary more than the sum assumes.

Needs openpyxl. Published with the seo-change-tracker skill by Meili Wyss, CC BY 4.0.
"""
import datetime as dt
import json
import math
import re
import sys
from functools import partial

import openpyxl

D = dt.date.fromisoformat
xlsx, cfg_path, chg_path, ver_path, out_path = sys.argv[1:6]
CFG = json.load(open(cfg_path, encoding="utf-8"))
P = CFG["pages"]
CMP = CFG.get("compare", {})
CANDIDATES = CMP.get("candidates")
AI_COMPARE = CMP.get("ai_impressions")
PRETREND_MAX_GAP = CMP.get("pretrend_max_gap_pp", 25)
MATCHED = "matched_pretrend_v1"
EXPLORATORY = "untouched_pages_exploratory"
LEGACY = "legacy_untouched_pages"
SKIP = set(CMP.get("exclude", []))          # groups that never count as comparison pages
GROUP_MIN = max(1, CMP.get("min_clicks", 50))  # clicks required on both sides for the comparison pages
CLEAN = CMP.get("clean_days", 28)           # no change this many days before the change, nor during the stretch
PAGE_MIN = CFG.get("min_clicks", 20)        # the page itself needs this many clicks on both sides
EXCLUDE = tuple(CFG.get("exclude_paths", []))
FLAGS = re.I if CFG.get("ignore_case") else 0
FIELDS = ("cmp_pages", "cmp_names", "cmp_before", "cmp_clicks", "cmp_change", "rel_low", "rel_high")

wb = openpyxl.load_workbook(xlsx, read_only=True)
status = {r[0]: str(r[1]) for r in wb["status"].iter_rows(values_only=True) if r and r[0]}
LAST = D(status["latest_final_day"])
AI_FROM = status.get("ai_coverage_from") or None
AI_TO = status.get("ai_coverage_to") or None

DAILY = {}                                  # path -> {day: clicks}
AI_DAILY = {}                               # path -> {day: AI impressions}
SITE_DAYS = set()
it = wb["daily"].iter_rows(values_only=True)
header = next(it)
AI_COLUMN = header.index("ai_impressions") if "ai_impressions" in header else None
for r in it:
    if not r or not r[0] or not r[1]:
        continue
    day = str(r[0])[:10]
    if r[1] == "(whole site)":
        SITE_DAYS.add(day)
        continue
    days = DAILY.setdefault(str(r[1]), {})
    days[day] = days.get(day, 0) + (r[2] or 0)
    if AI_COLUMN is not None:
        ai_days = AI_DAILY.setdefault(str(r[1]), {})
        ai_days[day] = ai_days.get(day, 0) + (r[AI_COLUMN] or 0)

log_key = lambda pg: pg.get("log", pg["page"])   # the name a page group has in the change log
is_whole = lambda pg: pg["regex"] == "WHOLE"


def match(rx, path):
    return not path.startswith(EXCLUDE) and re.search(rx, path, FLAGS) is not None


GROUP_PATHS = {pg["page"]: {path for path in DAILY if match(pg["regex"], path)}
               for pg in P if not is_whole(pg)}
GROUPS = {pg["page"]: pg for pg in P}


def count(groups, a, b, data):
    """Count a path once, even if it belongs to more than one comparison group."""
    if b < a:
        return 0
    paths = set().union(*(GROUP_PATHS[g["page"]] for g in groups))
    lo, hi = str(a), str(b)
    return int(sum(n for path in paths for day, n in data.get(path, {}).items() if lo <= day <= hi))


# A packaged follow-up can leave the stretch intact and still invalidate a comparison.
changes = [c for c in json.load(open(chg_path, encoding="utf-8"))["rows"]
           if c.get("date") and c.get("kind") != "Google" and not c.get("minor")]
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


def covers(a, b):
    return b >= a and b <= LAST and all(
        str(a + dt.timedelta(days)) in SITE_DAYS for days in range((b - a).days + 1))


def covers_ai(a, b):
    return (AI_COLUMN is not None and AI_FROM and AI_TO and
            AI_FROM <= str(a) <= str(b) <= AI_TO and covers(a, b))


def related_keys(pg):
    return [q["page"] for q in P if not is_whole(q) and (
        log_key(q) == log_key(pg) or GROUP_PATHS[q["page"]] & GROUP_PATHS[pg["page"]])]


RELATED = {pg["page"]: related_keys(pg) for pg in P if not is_whole(pg)}


def changed(pg, a, b):
    lo, hi = str(a), str(b)
    return any(lo <= day <= hi for key in RELATED[pg["page"]] for day in CHANGED[key])


def pretrend(pg, early, middle, edit, measure, minimum):
    first = measure([pg], early, middle - dt.timedelta(1))
    second = measure([pg], middle, edit - dt.timedelta(1))
    if min(first, second) < minimum:
        return None
    return 100 * (second / first - 1)


def compare(pg, rs, j, ai=False):
    r = rs[j]
    unit = "AI impressions" if ai else "clicks"
    measure = partial(count, data=AI_DAILY if ai else DAILY)
    coverage = covers_ai if ai else covers
    page_minimum = max(1, AI_COMPARE.get("min_page", 50) if ai else PAGE_MIN)
    group_minimum = max(1, AI_COMPARE.get("min_group", 100) if ai else GROUP_MIN)
    out = dict.fromkeys(FIELDS)
    out.update(cmp_note="", cmp_method=MATCHED if CANDIDATES is not None else EXPLORATORY,
               cmp_rejected={})
    if is_whole(pg):
        out["cmp_note"] = "Whole site: the comparison pages are part of it"
        return out
    if j == 0:
        out["cmp_note"] = "First stretch: nothing to compare with"
        return out
    a, b = bounds(rs, j)
    a0, b0 = bounds(rs, j - 1)
    if not coverage(a0, b0) or not coverage(a, b):
        source = "Search Console AI impression" if ai else "daily Search Console"
        out["cmp_note"] = f"No comparison: {source} coverage is incomplete or pending"
        return out
    if ai:
        out.update(page_before=measure([pg], a0, b0), page_after=measure([pg], a, b))
        if CANDIDATES is None:
            out["cmp_note"] = "No comparison: AI visibility needs configured comparison pages"
            return out

    edit = D(r["start"])
    clean_from = min(a0, edit - dt.timedelta(CLEAN))
    keys = GROUPS
    if CANDIDATES is not None:
        keys = CANDIDATES.get(pg["page"], [])
        if not keys:
            out["cmp_note"] = "No comparison: no comparable pages are configured for this page"
            return out
        early, middle = edit - dt.timedelta(56), edit - dt.timedelta(28)
        if not coverage(early, edit - dt.timedelta(1)):
            out["cmp_note"] = "No comparison: eight complete weeks of pre-edit data are needed"
            return out
        clean_from = min(clean_from, early)

    if any(str(clean_from) <= day <= str(b) for day in SITE_DATES):
        out["cmp_note"] = "No comparison: a sitewide change overlaps the comparison"
        return out
    if changed(pg, a0, b0) or changed(pg, a, b) or (
            CANDIDATES is not None and changed(pg, early, edit - dt.timedelta(1))):
        out["cmp_note"] = "No comparison: another change to this page overlaps the comparison"
        return out

    if CANDIDATES is not None:
        page_trend = pretrend(pg, early, middle, edit, measure, page_minimum)
        if page_trend is None:
            out["cmp_note"] = f"No comparison: too few {unit} to check this page's pre-edit trend"
            return out

    members = []
    for key in dict.fromkeys(keys):
        q = GROUPS.get(key)
        reason = ""
        if q is None or is_whole(q) or key in SKIP or key in RELATED[pg["page"]]:
            reason = "Unknown, excluded or overlaps the edited page"
        elif changed(q, clean_from, b):
            reason = "Changed during the comparison or pre-edit check"
        elif CANDIDATES is not None:
            trend = pretrend(q, early, middle, edit, measure, page_minimum)
            if trend is None:
                reason = f"Too few {unit} in a pre-edit block"
            elif abs(trend - page_trend) > PRETREND_MAX_GAP:
                reason = "Pre-edit traffic trended differently"
        if not reason:
            members.append(q)
        elif CANDIDATES is not None:
            out["cmp_rejected"][key] = reason
    out["cmp_pages"] = len(members)
    out["cmp_names"] = ", ".join(q["label"] for q in members)
    if not members:
        out["cmp_note"] = "No comparison: no eligible unchanged pages"
        return out
    g0, g1 = measure(members, a0, b0), measure(members, a, b)
    out["cmp_before"], out["cmp_clicks"] = g0, g1
    if min(g0, g1) < group_minimum:
        out["cmp_note"] = f"No comparison possible: untouched pages have too few {unit} ({g0} before, {g1} after)"
        return out
    d0, d1 = (b0 - a0).days + 1, (b - a).days + 1
    group_growth = 100 * ((g1 / d1) / (g0 / d0) - 1)
    out["cmp_change"] = round(group_growth, 1) if ai else round(group_growth)
    if ai:
        c0, c1 = out["page_before"], out["page_after"]
        if min(c0, c1) < page_minimum:
            out["cmp_note"] = f"No comparison gap: edited page has too few {unit} ({c0} before, {c1} after)"
        else:
            page_growth = 100 * ((c1 / d1) / (c0 / d0) - 1)
            out.update(page_change=round(page_growth, 1), gap_pp=round(page_growth - group_growth, 1))
        return out
    c0, c1 = rs[j - 1].get("clicks"), r.get("clicks")
    if c0 and c1 and min(c0, c1) >= page_minimum:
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
        else:
            r.setdefault("cmp_method", LEGACY)
        if AI_COMPARE is not None and not r.get("ai_comparison", {}).get("final"):
            result = compare(pg, rs, j, ai=True)
            r["ai_comparison"] = dict(
                page_before=result.get("page_before"), page_after=result.get("page_after"),
                control_before=result["cmp_before"], control_after=result["cmp_clicks"],
                control_names=result["cmp_names"], control_change=result["cmp_change"],
                page_change=result.get("page_change"), gap_pp=result.get("gap_pp"),
                note=result["cmp_note"], rejected=result["cmp_rejected"],
                final=j > 0 and j + 1 < len(rs) and covers_ai(bounds(rs, j - 1)[0], b))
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
method = (f"Configured pages must pass a pre-edit trend check (maximum {PRETREND_MAX_GAP} percentage-point gap)."
          if CANDIDATES is not None else "Untouched-page comparisons are exploratory.")
meta.append({"label": "Comparison", "value": (
    f"{method} Only pages unchanged throughout the measured dates and clean period are eligible. "
    f"No figure under {GROUP_MIN} comparison clicks on either side. Older closed results keep their method.")})
json.dump({"rows": done, "meta": meta}, open(out_path, "w", encoding="utf-8"), ensure_ascii=False)
print("ok", LAST, len(done), "stretches,", shown, "with a comparison figure")
if loose:
    print("changes without a stretch of their own:", ", ".join(loose))
for w in warn:
    print("check:", w)
