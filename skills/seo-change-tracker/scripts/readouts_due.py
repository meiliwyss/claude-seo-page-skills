"""Works out the 4-, 8- and 12-week readouts that are due, for an SEO change tracker.

Usage:
  python3 -I readouts_due.py --check OLD.json NEW.json      (a hand or chat edit of the list: OK or REFUSED)
  python3 -I readouts_due.py --readouts readouts.json --sheet sc.xlsx --pagemap pagemap.json \
      --changes changes.json --google google.json --closures closures.json [--manual] [--today YYYY-MM-DD] --out OUT

--today is for tests only; the weekly run never passes it. A chat run outside the weekly task passes --manual.

Reads the tracker's `readouts` list. Every Planned Early observation (days 1-28 after the change),
Primary evaluation (days 29-56) and Persistence check (days 57-84) row is checked against its study's
one Baseline row and the dates worked out from `change_date` (the change day itself is left out; the
due date is three days after the window). Rows that disagree are reported for a hand check at once,
due or not. For each row that is due and whose Search Console data is complete through the end of its
window, it works out from the Sheet's daily tab:

  - the page's figures (clicks, impressions, CTR, impression-weighted position, AI clicks) in the window
    and in the before window (28 days before the change; for a new page, the previous launch window;
    a new page's first window has no before window),
  - the comparison pages (frozen on the baseline row, or every page group unchanged from 56 days before
    the change to the end of the window; never the whole site, compare.exclude, or a group that shares
    addresses with the page; none for a whole-site study), each tested before the change on its own,
  - movement from the raw figures, evidence (click counts only; impressions are always Descriptive
    only) and a proposed decision (Keep or Watch; never Revert),
  - a historical check on earlier pairs with the same gap and no logged change,
  - every other logged change (page and site-wide) before, on and after the change day up to the window
    end, Google updates and closures.

Writes to OUT (which must be empty or missing):
  readouts.json                    the full list, worked-out rows set to Recorded, all others unchanged
  readout-<row id>-<today>.json    the figures of each recorded row (named in the row's `source`)
  readouts-summary.json / .md      what was recorded, what waits, what needs a hand check
Nothing is written to OUT/readouts.json when no row was recorded, or when the rule check fails.

The figures show what moved, never why. Needs openpyxl. Meili Wyss, CC BY 4.0.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sys

import openpyxl

D = dt.date.fromisoformat
ROLES = {"Early observation": (1, 28, "Week 4"), "Primary evaluation": (29, 56, "Week 8"),
         "Persistence check": (57, 84, "Week 12")}
STATUSES = {"Recorded", "Planned", "Not set", "Not done", "Missing", "Unverified", "Dropped", "Cancelled"}
QUALITIES = {"Original", "Reconstructed", "Derived", "Unverified"}
SC_METRICS = ("clicks", "impressions")
PAGE_MIN = 20      # fixed readout floor: clicks per block before any percentage or counting interval
Z = 1.96
WHOLE_PATH = "(whole site)"
PLAN_FIELDS = ("page", "primary_metric", "primary_default", "search_metric", "controls", "new_page", "change_date",
               "change_ids", "study_id")
FIXED_ROLES = set(ROLES) | {"Baseline"}
DATE_RX = re.compile(r"\d{4}-\d{2}-\d{2}([T ].*)?")
CORR_RX = re.compile(r"Corrected \d{4}-\d{2}-\d{2}: .+ → .+, .+")
CONF_RX = re.compile(r"Confirmed by the operator \d{4}-\d{2}-\d{2}.*")
RUN_FIELDS = {"status", "figures", "source", "evidence_quality", "extracted", "movement", "evidence", "decision",
              "decision_by", "history_check", "changes_in_window", "note", "window"}
ID_RX = re.compile(r"[A-Za-z0-9_.-]+")
WIN_RX = re.compile(r"\s*(\d{1,2})\.(\d{1,2})\.(\d{4})?\s*[–-]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\s*")


def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def dump(obj, p):
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def rows_of(obj):
    return obj["rows"] if isinstance(obj, dict) else obj


def meta_get(obj, label):
    meta = obj.get("meta") if isinstance(obj, dict) else None
    return next((m.get("value") for m in meta or [] if isinstance(m, dict) and m.get("label") == label), None)


def de(d):
    return d.strftime("%d.%m.%Y")


def sd(v):
    """A date from 'YYYY-MM-DD...' or a date cell; None when missing or not readable."""
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if v in (None, ""):
        return None
    if not DATE_RX.fullmatch(str(v)):
        return None
    try:
        return D(str(v)[:10])
    except (ValueError, TypeError):
        return None


def sday(v):
    """A date-only field (due, change_date): exactly YYYY-MM-DD or a date cell; None otherwise."""
    if isinstance(v, (dt.date, dt.datetime)):
        return sd(v)
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()):
        return None
    return sd(v.strip())


def parse_typed_window(text):
    """'18.12.2026–14.01.2027' or '15.01.–11.02.2027' (nothing else) -> (start, end); None if not readable."""
    if not isinstance(text, str):
        return None
    m = WIN_RX.fullmatch(text)
    if not m:
        return None
    d1, m1, y1, d2, m2, y2 = m.groups()
    y2 = int(y2)
    y1 = int(y1) if y1 else (y2 if int(m1) <= int(m2) else y2 - 1)
    try:
        return dt.date(y1, int(m1), int(d1)), dt.date(y2, int(m2), int(d2))
    except ValueError:
        return None


def windows(change_date, role):
    a, b, wk = ROLES[role]
    ws, we = change_date + dt.timedelta(a), change_date + dt.timedelta(b)
    return ws, we, we + dt.timedelta(3), wk


# ---------- Search Console ----------

class Sheet:
    def __init__(self, path, pagemap):
        wb = openpyxl.load_workbook(path, read_only=True)
        st = {str(r[0]): r[1] for r in wb["status"].iter_rows(values_only=True) if r and r[0]}
        self.final = sd(st.get("latest_final_day"))
        if self.final is None:
            raise ValueError("status tab has no readable latest_final_day")
        self.extracted = sd(st.get("last_run_utc"))
        self.first = self.last = None
        self.site_days = set()
        self.daily = {}   # (path, day) -> [clicks, impressions, position*impressions, impressions with position, ai]
        it = wb["daily"].iter_rows(values_only=True)
        head = [str(h) for h in next(it)]
        if len(set(head)) != len(head):
            raise ValueError("daily tab has a header twice")
        ix = {h: i for i, h in enumerate(head)}
        for h in ("date", "path", "clicks", "impressions"):
            if h not in ix:
                raise ValueError(f"daily tab has no {h} column")
        self.has_ai = "ai_clicks" in ix
        for r in it:
            if not r or r[ix["date"]] is None:
                continue
            day = sd(r[ix["date"]])
            if day is None:
                raise ValueError(f"daily tab date not readable: {r[ix['date']]!r}")
            path = str(r[ix["path"]])

            def num(h, blank_ok=True):
                v = r[ix[h]] if h in ix else None
                if v in (None, ""):
                    return None
                x = float(v)
                if not math.isfinite(x) or x < 0:
                    raise ValueError(f"daily tab {h} not a count: {v!r}")
                return x
            c, im, pos = num("clicks") or 0.0, num("impressions") or 0.0, num("position") if "position" in ix else None
            ai = (num("ai_clicks") or 0.0) if self.has_ai else 0.0
            key = (path, day)
            if key in self.daily:
                raise ValueError(f"daily tab lists {path} on {day} twice")
            self.daily[key] = [c, im, (pos * im) if pos is not None else 0.0, im if pos is not None else 0.0, ai]
            self.first = day if self.first is None or day < self.first else self.first
            self.last = day if self.last is None or day > self.last else self.last
            if path == WHOLE_PATH:
                self.site_days.add(day)
        self.paths = sorted({p for p, _ in self.daily})
        self.groups = {}
        excl = tuple(pagemap.get("exclude_paths", []))
        flags = re.I if pagemap.get("ignore_case") else 0
        for g in pagemap["pages"]:
            if g["regex"] == "WHOLE":
                self.groups[g["page"]] = [WHOLE_PATH]
            else:
                rx = re.compile(g["regex"], flags)
                self.groups[g["page"]] = [p for p in self.paths if p != WHOLE_PATH and not p.startswith(excl)
                                          and rx.search(p)]

    def total(self, keys, start, end):
        paths = sorted({p for k in keys for p in self.groups.get(k, [])})
        s = [0.0] * 5
        d = start
        while d <= end:
            for p in paths:
                v = self.daily.get((p, d))
                if v:
                    for i in range(5):
                        s[i] += v[i]
            d += dt.timedelta(1)
        return {"clicks": round(s[0]), "impressions": round(s[1]),
                "ctr_pct": round(100 * s[0] / s[1], 2) if s[1] else None,
                "position": round(s[2] / s[3], 1) if s[3] else None,
                "ai_clicks": round(s[4]) if self.has_ai else None}

    def gap(self, start, end):
        """None when every day start..end is final and has a whole-site row; else what is missing.
        Search Console leaves out page rows with no impressions, so a missing page row on a covered day is 0."""
        if self.first is None or start < self.first:
            return f"the Sheet starts {self.first}, the window starts {start}"
        if end > self.final:
            return f"Search Console final to {self.final}, the window ends {end}"
        if end > self.last:
            return f"the daily tab stops at {self.last}, the window ends {end}"
        d = start
        while d <= end:
            if d not in self.site_days:
                return f"the daily tab has no whole-site row for {d}"
            d += dt.timedelta(1)
        return None

    def used_paths(self, keys, spans):
        return sorted({p for k in keys for p in self.groups.get(k, [])
                       if any(self.daily.get((p, s + dt.timedelta(i))) for s, e in spans
                              for i in range((e - s).days + 1))})


# ---------- statistics ----------

def ci_ln(a, b, c=None, d=None):
    """ln of the rate ratio a/b (or (a/b)/(c/d)) with a 95 % counting interval; None if a count is 0."""
    vals = [a, b] + ([c, d] if c is not None else [])
    if any(v is None or v <= 0 for v in vals):
        return None
    est = math.log(a / b) - (math.log(c / d) if c is not None else 0.0)
    se = math.sqrt(sum(1 / v for v in vals))
    return est, est - Z * se, est + Z * se


def pct(x):
    return round(100 * (math.exp(x) - 1), 1)


# ---------- change log, Google, closures ----------

class Ctx:
    pass


def dated(rows, field_names, bad):
    out = []
    for r in rows:
        v = next((r.get(k) for k in field_names if r.get(k) not in (None, "")), None)
        d = sd(v)
        if d is None:
            bad.append(r.get("id") or "(no id)")
            continue
        out.append((d, r))
    return out


def log_names(pagemap):
    """Change-log page name -> page group keys. A group's `log` is its name in the change log (as in compare.py),
    and several groups may share one (two addresses of one home page). Without `log` the name is the group key.
    A map in which one name could mean two different pages stops the run: a wrong readout is worse than none."""
    if not all(isinstance(g, dict) and isinstance(g.get("page"), str) and isinstance(g.get("regex"), str)
               for g in pagemap["pages"]):
        sys.exit("Page map: every page group needs `page` and `regex`")
    out, whole = {}, {g["page"] for g in pagemap["pages"] if g["regex"] == "WHOLE"}
    for g in pagemap["pages"]:
        name = g.get("log", g["page"])
        if not isinstance(name, str) or not name.strip() or ("log" in g and name != name.strip()):
            sys.exit(f"Page map: `log` of {g['page']} must be a name without spaces around it")
        out.setdefault(name, set()).add(g["page"])
    for name, keys in out.items():
        if keys & whole and keys - whole:
            sys.exit(f"Page map: the log name {name} is used for the whole site and for a page")
    for g in pagemap["pages"]:   # a row that names a group by its key means the page: every group under its log name
        if g["page"] not in out.setdefault(g["page"], out[g.get("log", g["page"])]):
            sys.exit(f"Page map: {g['page']} is a page key and also the log name of another page")
    return out


def groups_of(ctx, row):
    """The page group keys a change-log row is about; empty for a page outside the page map."""
    pg = row.get("page")
    if isinstance(pg, (list, dict)):
        raise TypeError(f"change log row {row.get('id')}: `page` must be one name")
    return ctx.log_names.get(pg, set()) if isinstance(pg, str) else set()


def changes_on(ctx, keys, start, end, site_too=True):
    """Logged changes on the page: under its log name or key, under a group that shares its addresses, or site-wide."""
    groups = ctx.sheet.groups if ctx.sheet else {}
    own = {p for k in keys for p in groups.get(k, [])}

    def hits(row):
        named = groups_of(ctx, row)
        if named & set(keys):
            return True
        if named & ctx.site_keys:
            return site_too
        return bool(own & {p for k in named for p in groups.get(k, [])})
    return [r for d, r in ctx.changes if start <= d <= end and hits(r)]


def overlaps(rows, start, end, open_end=None):
    """Rows whose start..end span meets start..end; a row without an end lasts one day, or until open_end."""
    out = []
    for s, r in rows:
        e = sd(r.get("end") or r.get("to")) or max(s, open_end or s)
        if s <= end and e >= start:
            out.append(r)
    return out


def ids(rows):
    return ", ".join(f"{r.get('id')} {str(r.get('date'))[:10]}" + (f" ({r.get('what')})" if r.get("what") else "")
                     for r in rows)


# ---------- one readout ----------

def validate(row, base, ctx):
    """Checks that do not need the Sheet. Returns (problem, change_date, ws, we, due, wk)."""
    if not base:
        return "no Baseline row for this study_id", None, None, None, None, None
    if base.get("status") in ("Dropped", "Cancelled"):
        return "the study's baseline row is Dropped or Cancelled but this row is still Planned", None, None, None, None, None
    cd = sday(row.get("change_date"))
    if cd is None:
        return f"change_date missing or not readable: {row.get('change_date')!r}", None, None, None, None, None
    if base.get("change_date") and sday(base.get("change_date")) != cd:
        return f"change_date {cd} differs from the baseline row's {base.get('change_date')}", None, None, None, None, None
    ws, we, due, wk = windows(cd, row["role"])
    if row.get("window"):
        typed = parse_typed_window(row.get("window"))
        if typed is None:
            return f"typed window not readable: {row['window']!r} (DD.MM.–DD.MM.YYYY)", cd, ws, we, due, wk
        if typed != (ws, we):
            return (f"typed window {de(typed[0])}-{de(typed[1])} differs from the worked-out {de(ws)}-{de(we)}",
                    cd, ws, we, due, wk)
    if row.get("due") not in (None, ""):
        if sday(row.get("due")) is None:
            return f"due {row['due']!r} not readable (YYYY-MM-DD)", cd, ws, we, due, wk
        if sday(row.get("due")) != due:
            return f"due {row['due']} differs from the worked-out {due}", cd, ws, we, due, wk
    return None, cd, ws, we, due, wk


def work_row(row, base, ctx):
    problem, cd, ws, we, due, wk = validate(row, base, ctx)
    if problem:
        return "check", problem
    if ctx.today < due:
        return "skip", None
    sheet, pagemap = ctx.sheet, ctx.pagemap
    keys = base.get("page")
    if not keys:
        return "check", "no page group key (`page`) on the study's baseline row"
    keys = [keys] if isinstance(keys, str) else list(keys)
    unknown = [k for k in keys if k not in sheet.groups]
    if unknown:
        return "check", f"page key(s) not in the page map: {', '.join(map(str, unknown))}"
    if len(keys) > 1 and set(keys) & ctx.site_keys:
        return "check", "a package cannot mix the whole site with page groups"
    if not any(sheet.groups[k] for k in keys):
        return "check", f"page group {', '.join(keys)} matches no address in the Sheet"

    # the change itself
    if base.get("change_ids"):
        cids = [base["change_ids"]] if isinstance(base["change_ids"], str) else list(base["change_ids"])
        logged = []
        for c in cids:
            m = [(d, r) for d, r in ctx.changes if r.get("id") == c]
            if len(m) != 1:
                return "check", f"change id {c} is in the change log {len(m)} times (expected once)"
            d, r = m[0]
            if d != cd or not groups_of(ctx, r) & set(keys):
                return "check", (f"change id {c} is logged for {r.get('page')} on {d}, not for "
                                 f"{', '.join(keys)} on {cd}")
            logged.append(r)
    else:
        logged = changes_on(ctx, keys, cd, cd, site_too=False)
        if not logged:
            return "check", f"no change on {cd} for {', '.join(keys)} in the change log (not published yet?)"

    # metric
    primary_unset = not base.get("primary_metric")
    primary_default = bool(base.get("primary_default"))
    primary = "clicks" if primary_unset else str(base.get("primary_metric")).strip().lower()
    sm = str(base.get("search_metric") or "").strip().lower()
    if primary in SC_METRICS and sm and sm != primary:
        return "check", (f"search_metric {sm!r} differs from primary_metric {primary!r}: remove search_metric or "
                         f"correct the plan on the baseline row")
    metric = primary if primary in SC_METRICS else sm
    if metric not in SC_METRICS:
        return "check", (f"primary_metric {primary!r} is not in Search Console: set search_metric "
                         f"(clicks or impressions) on the baseline row for the Search Console figures")
    primary_unevaluated = primary not in SC_METRICS

    # windows and data
    new_page = bool(base.get("new_page"))
    first_launch = new_page and row["role"] == "Early observation"
    if new_page and not first_launch:
        bs, be = ws - dt.timedelta(28), ws - dt.timedelta(1)
    else:
        bs, be = cd - dt.timedelta(28), cd - dt.timedelta(1)
    miss = sheet.gap(ws, we)
    if miss:
        return "pending", miss
    if not first_launch:
        miss = sheet.gap(bs, be)
        if miss:
            return "check", f"before window {bs} to {be}: {miss}"
    after = sheet.total(keys, ws, we)
    before = None if first_launch else sheet.total(keys, bs, be)

    # comparison pages
    cmpcfg = pagemap.get("compare", {})
    skip = set(cmpcfg.get("exclude", [])) | set(keys)
    grp_min = cmpcfg.get("min_clicks", 50)
    clean = max(cmpcfg.get("clean_days", 28), 56)   # both pre-change blocks must be free of edits too
    touched = {k for d, r in ctx.changes if cd - dt.timedelta(clean) <= d <= we for k in groups_of(ctx, r)}
    touched |= {s for k in keys for s in ctx.log_names[k]}   # every address of the page itself, however it was logged
    cmp_keys, cmp_source, cmp_note, descriptive_reason = [], "", "", None
    cmp_b = cmp_a = cmp_ci = None
    pre_rows = []
    frozen_all_edited = False
    if new_page:
        cmp_note = "new page: no comparison pages"
    elif set(keys) & ctx.site_keys:
        descriptive_reason = "the whole site has no comparison pages (every page group is part of it)"
        cmp_source = "none: whole-site study"
    else:
        frozen = base.get("controls")
        if frozen is not None:
            frozen = [frozen] if isinstance(frozen, str) else list(frozen)
            bad = [k for k in frozen if k not in sheet.groups or k in skip | ctx.site_keys]
            if bad:
                return "check", ("controls not usable (not a page group key, or the page itself, the whole site or "
                                 f"an excluded group): {', '.join(map(str, bad))}")
            cands = [k for k in frozen if k not in touched and sheet.groups.get(k)]
            dropped = [k for k in frozen if k not in cands]
            frozen_all_edited = bool(frozen) and not cands and all(k in touched for k in frozen)
            cmp_source = ("frozen on the baseline row" if frozen else "none: the plan froze no comparison page") + (
                f"; dropped (changed in these days or no rows): {', '.join(dropped)}" if dropped else "")
            if not frozen:
                descriptive_reason = "the plan froze no comparison page"
        else:
            cands = [g["page"] for g in pagemap["pages"]
                     if g["page"] not in skip | ctx.site_keys | touched and sheet.groups.get(g["page"])]
            cmp_source = (f"tracker comparison group, not frozen in the plan (every page group unchanged from "
                          f"{clean} days before the change)")
        own = {p for k in keys for p in sheet.groups[k]}
        hit = {p for k in touched if k in sheet.groups and k not in ctx.site_keys for p in sheet.groups[k]}
        overlap = [k for k in cands if set(sheet.groups[k]) & (own | hit)]
        cands = [k for k in cands if k not in overlap]
        if overlap:
            cmp_source += f"; left out (shares addresses with the page or a changed page): {', '.join(overlap)}"
        if metric == "clicks" and cands:
            # pre-change check, one comparison page at a time, on the two 28-day blocks before the change
            p1s, p1e = cd - dt.timedelta(56), cd - dt.timedelta(29)
            if sheet.gap(p1s, be):
                cmp_note = "no data for the pre-change check"
                descriptive_reason = descriptive_reason or "the pre-change check was not possible"
                cands = []
            else:
                pg1, pg2 = sheet.total(keys, p1s, p1e)["clicks"], sheet.total(keys, bs, be)["clicks"]
                if pg1 < PAGE_MIN or pg2 < PAGE_MIN:
                    cmp_note = f"pre-change check not possible: page under {PAGE_MIN} clicks in a block before the change"
                    descriptive_reason = descriptive_reason or "the pre-change check was not possible"
                    cands = []
                else:
                    keep, rejected = [], []
                    for k in cands:
                        k1, k2 = sheet.total([k], p1s, p1e)["clicks"], sheet.total([k], bs, be)["clicks"]
                        t = ci_ln(pg2, pg1, k2, k1)
                        pre_rows.append({"page": k, "page_blocks": [pg1, pg2], "comparison_blocks": [k1, k2]})
                        if t is None:
                            rejected.append(f"{k} (no clicks in a block)")
                        elif t[1] > 0 or t[2] < 0:
                            rejected.append(f"{k} (already moved apart: {pct(t[1])} % to {pct(t[2])} %)")
                        else:
                            keep.append(k)
                    if rejected:
                        cmp_source += f"; rejected by the pre-change check: {', '.join(rejected)}"
                    if not keep:
                        cmp_note = "every comparison page failed the pre-change check (already moved apart or no clicks)"
                        descriptive_reason = descriptive_reason or "no comparison page passed the pre-change check"
                    else:
                        agg = ci_ln(pg2, pg1, sheet.total(keep, bs, be)["clicks"], sheet.total(keep, p1s, p1e)["clicks"])
                        if agg is None or agg[1] > 0 or agg[2] < 0:
                            cmp_note = "comparison pages together already moved apart from this page before the change"
                            descriptive_reason = descriptive_reason or "the comparison pages already moved apart"
                            keep = []
                    cands = keep
        cmp_keys = cands
        if cmp_keys:
            cmp_b, cmp_a = sheet.total(cmp_keys, bs, be), sheet.total(cmp_keys, ws, we)
        if not cmp_keys and not descriptive_reason:
            descriptive_reason = cmp_note or "no comparison page was left (changed in these days or sharing addresses)"
            cmp_note = ""

    pa = after[metric]
    pb = before[metric] if before else None
    floor_ok = (metric == "clicks" and not first_launch and before["clicks"] >= PAGE_MIN
                and after["clicks"] >= PAGE_MIN)
    page_ci = ci_ln(pa, pb) if before else None
    if cmp_keys and floor_ok and not descriptive_reason:
        if cmp_b["clicks"] < grp_min or cmp_a["clicks"] < grp_min:
            descriptive_reason = f"comparison pages under {grp_min} clicks on one side"
        else:
            cmp_ci = ci_ln(pa, pb, cmp_a[metric], cmp_b[metric])
    if new_page or metric != "clicks" or not floor_ok or descriptive_reason:
        evidence, basis = "Descriptive only", "none"
        test = None
    else:
        test = cmp_ci or page_ci
        basis = "comparison-adjusted" if cmp_ci else "page only"
        if test is None:
            evidence, basis = "Descriptive only", "none"
        elif test[1] > 0 or test[2] < 0:
            evidence = "Outside counting uncertainty"
        else:
            evidence = "Within counting uncertainty"

    if first_launch:
        movement, diff = "Baseline unavailable", None
    else:
        diff = pa - pb
        movement = "Little change" if abs(diff) <= max(2, 0.05 * pb) else ("Higher" if diff > 0 else "Lower")
    rel_dir = None
    if cmp_ci:
        rel_dir = ("higher" if cmp_ci[1] > 0 else "lower" if cmp_ci[2] < 0 else "about the same")
    gap_pp = None
    if cmp_ci and pb and cmp_b[metric]:
        gap_pp = round(100 * (pa / pb - cmp_a[metric] / cmp_b[metric]), 1)

    # history: earlier pairs with the same gap as this readout, no logged change on the page or site-wide
    if first_launch:
        history = "Not applicable: a new page's first window has no before window"
    else:
        gapd = 0 if new_page else ROLES[row["role"]][0]   # days between before window and window (the change day counts)
        hist, swings, looked = [], [], 0
        for k in range(1, 7):
            h2e = bs - dt.timedelta(1 + 28 * (k - 1))
            h2s = h2e - dt.timedelta(27)
            h1e = h2s - dt.timedelta(1 + gapd)
            h1s = h1e - dt.timedelta(27)
            if sheet.gap(h1s, h2e):
                break
            looked += 1
            if changes_on(ctx, keys, h1s, h2e):
                continue
            v1, v2 = sheet.total(keys, h1s, h1e)[metric], sheet.total(keys, h2s, h2e)[metric]
            if v1 > 0 and v2 > 0:
                swings.append(abs(math.log(v2 / v1)))
                hist.append(f"{de(h1s)}-{de(h1e)} to {de(h2s)}-{de(h2e)}: {v1} to {v2}")
            if len(swings) == 3:
                break
        obs = abs(math.log(pa / pb)) if pa > 0 and pb > 0 else None
        tail = f" (page only, {looked} earlier pair(s) looked at)"
        if obs is None:
            history = "Historical comparison unavailable: a count in this readout is zero" + tail
        elif not swings:
            history = "No valid historical comparison" + tail
        elif max(swings) >= obs:
            history = f"Warning: an earlier swing was as large ({'; '.join(hist)})" + tail
        else:
            history = (f"Earlier swings smaller ({'; '.join(hist)}); this does not show the edit caused the movement"
                       + tail)

    # context
    logged_ids = {r.get("id") for r in logged}
    same_day = [r for r in changes_on(ctx, keys, cd, cd) if r.get("id") not in logged_ids]
    before_changes = [] if first_launch else [r for r in changes_on(ctx, keys, bs, be) if r.get("id") not in logged_ids]
    between = [r for r in changes_on(ctx, keys, cd + dt.timedelta(1), ws - dt.timedelta(1)) if r.get("id") not in logged_ids]
    in_window = [r for r in changes_on(ctx, keys, ws, we) if r.get("id") not in logged_ids]
    if new_page and not first_launch:   # the earlier launch windows are part of the measured period, not a gap
        between = []
    g = overlaps(ctx.google, min(bs, ws - dt.timedelta(28)), we, open_end=ctx.today)
    cl = overlaps(ctx.closures, bs, we)

    reasons = []
    if row["role"] == "Early observation":
        reasons.append("early observation")
    if first_launch:
        reasons.append("first launch window")
    if movement == "Lower":
        reasons.append("lower")
    if pa == 0:
        reasons.append(f"no {metric}")
    if metric != "clicks" and not first_launch and (
            before["clicks"] - after["clicks"] > max(2, 0.05 * before["clicks"])
            or (before["clicks"] > 0 and after["clicks"] == 0)):
        reasons.append("clicks fell")
    if metric == "clicks" and not first_launch and \
            before["impressions"] - after["impressions"] > max(2, 0.25 * before["impressions"]):
        reasons.append("impressions fell by more than a quarter")
    if rel_dir == "lower":
        reasons.append("lower against the comparison pages")
    around = between + in_window + before_changes + same_day
    if [r for r in around if not groups_of(ctx, r) & ctx.site_keys]:
        reasons.append("other edits on the page")
    if [r for r in around if groups_of(ctx, r) & ctx.site_keys] and not (set(keys) & ctx.site_keys):
        reasons.append("site-wide change in or around the windows")
    if frozen_all_edited and metric == "clicks":
        reasons.append("planned comparison pages all dropped")
    if primary_unevaluated:
        reasons.append(f"primary outcome ({primary}) not evaluated")
    if primary_unset:
        reasons.append("primary metric not set in the plan")
    if primary_default and not primary_unset:
        reasons.append("primary metric is a default until the plan names one")
    reasons = list(dict.fromkeys(reasons))
    decision = "Watch" if reasons else "Keep"

    sign = lambda x: ("+" if x >= 0 else "") + str(x)  # noqa: E731
    if first_launch:
        fig = f"Launch progress: {metric.capitalize()} {pa} in the first 28 days (no before window)"
    else:
        fig = (("Launch progress: " if new_page else "") + f"{metric.capitalize()} {pb} → {pa} ({sign(diff)})"
               + (f", {pct(page_ci[0]):+} %" if page_ci and (floor_ok or metric == "impressions") else ""))
    b_ = before or {}
    fig += ((f" · clicks {b_.get('clicks', '–')} → {after['clicks']}" if metric != "clicks" else "")
            + (f" · impressions {b_.get('impressions', '–')} → {after['impressions']}" if metric != "impressions" else "")
            + f" · position {b_.get('position') or '–'} → {after['position'] or '–'}"
            + (f" · AI clicks {b_.get('ai_clicks', '–')} → {after['ai_clicks']}" if sheet.has_ai else ""))
    if cmp_ci:
        fig += (f" · comparison pages ({len(cmp_keys)}) {cmp_b[metric]} → {cmp_a[metric]}; page {rel_dir} against "
                f"the comparison pages: {pct(cmp_ci[0]):+} % (95 % counting interval for the relative rate change "
                f"{pct(cmp_ci[1])} % to {pct(cmp_ci[2])} %; growth gap {sign(gap_pp)} points"
                + ("" if base.get("controls") is not None else "; comparison pages not frozen in the plan") + ")")
    elif cmp_keys and cmp_b:
        fig += (f" · comparison pages ({len(cmp_keys)}) {cmp_b[metric]} → {cmp_a[metric]}"
                + (f" ({cmp_note})" if cmp_note else ""))
    else:
        fig += f" · no comparison pages ({descriptive_reason or cmp_note or 'none'})"

    spans = [(ws, we)] + ([] if first_launch else [(bs, be)])
    detail = {
        "row_id": row["id"], "study_id": row.get("study_id"), "study": row.get("study"), "role": row["role"],
        "readout": wk, "pages": keys, "paths": sheet.used_paths(keys, spans),
        "change_date": cd.isoformat(), "change_rows": [r.get("id") for r in logged],
        "before_window": None if first_launch else [bs.isoformat(), be.isoformat()],
        "window": [ws.isoformat(), we.isoformat()], "due": due.isoformat(), "read": ctx.today.isoformat(),
        "read_delay_days": (ctx.today - due).days, "search_console_final_to": sheet.final.isoformat(),
        "sheet_extracted": sheet.extracted.isoformat() if sheet.extracted else None,
        "primary_metric": primary, "primary_unset": primary_unset, "primary_default": primary_default,
        "search_metric": metric, "new_page": new_page,
        "before_label": (None if first_launch else "previous launch window" if new_page else "28 days before the change"),
        "before": before, "after": after,
        "comparison": {"pages": cmp_keys, "chosen": cmp_source, "before": cmp_b, "after": cmp_a,
                       "note": "; ".join(x for x in (cmp_note, descriptive_reason) if x), "pre_change_check": pre_rows,
                       "rel_change_pct": pct(cmp_ci[0]) if cmp_ci else None,
                       "rel_low_pct": pct(cmp_ci[1]) if cmp_ci else None,
                       "rel_high_pct": pct(cmp_ci[2]) if cmp_ci else None,
                       "interval_label": "95 % counting interval for the relative rate change (independent counts; "
                                         "season, shared demand and other sources not included)" if cmp_ci else None,
                       "growth_gap_pp": gap_pp},
        "page_change_pct": pct(page_ci[0]) if page_ci and (floor_ok or metric == "impressions") else None,
        "page_interval_pct": [pct(page_ci[1]), pct(page_ci[2])] if page_ci and floor_ok else None,
        "movement": movement, "evidence": evidence, "evidence_basis": basis, "relative_direction": rel_dir,
        "decision_proposed": decision, "decision_reasons": reasons, "history_check": history,
        "changes_same_day": [{k: r.get(k) for k in ("id", "date", "page", "what")} for r in same_day],
        "changes_in_before_window": [{k: r.get(k) for k in ("id", "date", "page", "what")} for r in before_changes],
        "changes_between_change_and_window": [{k: r.get(k) for k in ("id", "date", "page", "what")} for r in between],
        "changes_in_window": [{k: r.get(k) for k in ("id", "date", "page", "what")} for r in in_window],
        "google_updates": [{k: r.get(k) for k in ("id", "name", "start", "end")} for r in g],
        "google_list_checked": ctx.google_checked,
        "undated_google_rows": ctx.undated_google,
        "closures": [{k: r.get(k) for k in ("id", "start", "end", "date", "note", "name") if k in r} for r in cl],
        "closures_read": ctx.closures_read, "undated_closure_rows": ctx.undated_closures,
        "inputs": ctx.inputs,
        "not_in_this_run": ["query cohorts and per-query position", "AI answer spot-checks",
                            "GA4 or form enquiries", "bookings", "confirmed indexing date (a caveat on the baseline row)"],
        "figures_text": fig,
    }
    return "record", detail


# ---------- checks of the list ----------

def rule_check(old, new, recorded_ids):
    """The weekly run's own output: only the rows it worked out may change, only Planned to Recorded."""
    errs = []
    oi, ni = [r.get("id") for r in old], [r.get("id") for r in new]
    if oi != ni:
        errs.append("row ids or order changed")
    if len(set(ni)) != len(ni):
        errs.append("duplicate row ids")
    for o, n in zip(old, new):
        rid = n.get("id")
        if o == n:
            continue
        if n.get("status") not in STATUSES:
            errs.append(f"{rid}: unknown status {n.get('status')!r}")
        if rid not in recorded_ids:
            errs.append(f"{rid}: changed but not worked out by this run")
            continue
        if not (o.get("status") == "Planned" and n.get("status") == "Recorded" and o.get("role") in ROLES):
            errs.append(f"{rid}: only a Planned Week 4, 8 or 12 row may change, and only to Recorded")
        changed = {k for k in set(o) | set(n) if o.get(k) != n.get(k)}
        if changed - RUN_FIELDS or ("window" in changed and o.get("window")):
            errs.append(f"{rid}: fields the run may not change: {', '.join(sorted((changed - RUN_FIELDS) | ({'window'} if 'window' in changed and o.get('window') else set())))}")
        if not (n.get("note") or "").startswith(o.get("note") or ""):
            errs.append(f"{rid}: note not only added to")
        if not n.get("figures") or not n.get("source") or n.get("evidence_quality") not in QUALITIES:
            errs.append(f"{rid}: Recorded without figures, source or evidence quality")
        if not str(n.get("decision", "")).startswith("Proposed "):
            errs.append(f"{rid}: the run's decision must read 'Proposed …'")
    return errs


def hand_check(old, new):
    """Checks a hand or chat edit of the readouts list (old file against new file); returns the problems."""
    errs = []
    ids_ = [r.get("id") for r in new]
    if any(i in (None, "") for i in ids_):
        errs.append("row without an id")
    if len(set(ids_)) != len(ids_):
        errs.append("duplicate row ids")
    old_ids = [r.get("id") for r in old]
    gone = set(old_ids) - set(ids_)
    if gone:
        errs.append(f"rows deleted: {', '.join(sorted(map(str, gone)))}")
    common = set(old_ids) & set(ids_)
    if [i for i in ids_ if i in common] != [i for i in old_ids if i in common]:
        errs.append("row order changed")
    nb = {}
    for n in new:
        if n.get("role") == "Baseline":
            nb.setdefault(n.get("study_id"), []).append(n.get("id"))
    for sid, b in nb.items():
        if len(b) > 1:
            errs.append(f"study {sid}: more than one Baseline row ({', '.join(map(str, b))})")
    recorded_studies = {r.get("study_id") for r in old if r.get("status") == "Recorded" and r.get("role") in ROLES}
    o = {r.get("id"): r for r in old}
    for n in new:
        rid, st = n.get("id"), n.get("status")
        before = o.get(rid)
        if before == n:
            continue
        if st not in STATUSES:
            errs.append(f"{rid}: unknown status {st!r}")
        if st == "Planned" and not n.get("due"):
            errs.append(f"{rid}: Planned without a due date")
        if st == "Planned" and n.get("role") in ROLES:
            cd = sday(n.get("change_date"))
            if cd is None:
                errs.append(f"{rid}: change_date missing or not readable")
            else:
                ws, we, due, _ = windows(cd, n["role"])
                if sday(n.get("due")) != due:
                    errs.append(f"{rid}: due should be {due}")
                if n.get("window") and parse_typed_window(n.get("window")) != (ws, we):
                    errs.append(f"{rid}: window should be {de(ws)[:6]}–{de(we)}")
        if st == "Recorded" and (not n.get("figures") or not n.get("source") or n.get("evidence_quality") not in QUALITIES):
            errs.append(f"{rid}: Recorded without figures, source or evidence quality")
        if st == "Recorded" and n.get("role") in ROLES and (before is None or before.get("status") != "Recorded"):
            errs.append(f"{rid}: Week 4, 8 and 12 rows are recorded only by the weekly run "
                        f"(a legacy import is a separate, approved migration)")
        if st == "Planned" and n.get("due") and sday(n.get("due")) is None:
            errs.append(f"{rid}: due not readable (YYYY-MM-DD)")
        if before is None:
            continue
        if before.get("role") != n.get("role") and (before.get("role") in FIXED_ROLES or n.get("role") in FIXED_ROLES):
            errs.append(f"{rid}: the role of a Baseline or Week 4, 8 or 12 row never changes, and no row becomes one "
                        f"(set the row to Dropped with the reason and add a new row)")
        old_note, new_note = before.get("note") or "", n.get("note") or ""
        new_corr = new_note.startswith(old_note) and bool(CORR_RX.search(new_note[len(old_note):]))
        if before.get("status") == "Recorded":
            if st != "Recorded":
                errs.append(f"{rid}: a stored readout may not leave Recorded (now {st!r})")
            for k in ("study_id", "role"):
                if before.get(k) != n.get(k):
                    errs.append(f"{rid}: {k} of a stored row never changes")
            if not new_note.startswith(old_note):
                errs.append(f"{rid}: the note of a stored row may only be added to")
            changed = {k for k in set(before) | set(n) if k not in ("note", "status") and before.get(k) != n.get(k)}
            confirm = (changed <= {"decision", "decision_by"} and "decision" in changed
                       and str(before.get("decision", "")).startswith("Proposed ")
                       and n.get("decision") in ("Keep", "Watch", "Revert")
                       and bool(CONF_RX.fullmatch(str(n.get("decision_by", "")))))
            if changed and not confirm and not new_corr:
                errs.append(f"{rid}: stored row changed ({', '.join(sorted(changed))}) without a new "
                            f"'Corrected <date>: old → new, source' note")
        if before.get("role") == "Baseline" and before.get("study_id") in recorded_studies:
            for k in PLAN_FIELDS:
                if before.get(k) != n.get(k) and not new_corr:
                    errs.append(f"{rid}: plan field {k} changed after a readout was recorded, without a new Corrected note")
    return errs


# ---------- main ----------

def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--check":
        errs = hand_check(rows_of(load(sys.argv[2])), rows_of(load(sys.argv[3])))
        print("OK" if not errs else "REFUSED: " + "; ".join(errs))
        return 1 if errs else 0
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    for a in ("readouts", "sheet", "pagemap", "changes", "google", "out"):
        ap.add_argument("--" + a, required=True)
    ap.add_argument("--closures")
    ap.add_argument("--today")
    ap.add_argument("--manual", action="store_true", help="a chat run outside the weekly task")
    a = ap.parse_args()
    if os.path.isdir(a.out) and os.listdir(a.out):
        sys.exit("OUT must be empty")
    os.makedirs(a.out, exist_ok=True)

    ctx = Ctx()
    ctx.today = D(a.today) if a.today else dt.date.today()
    raw = load(a.readouts)
    old = rows_of(raw)
    new = json.loads(json.dumps(old))
    ctx.pagemap = load(a.pagemap)
    ctx.log_names = log_names(ctx.pagemap)
    ctx.site_keys = {g["page"] for g in ctx.pagemap["pages"] if g["regex"] == "WHOLE"}
    bad_dates = []
    ctx.changes = dated(rows_of(load(a.changes)), ("date",), bad_dates)
    graw = load(a.google)
    ctx.undated_google = []
    ctx.google = dated(rows_of(graw), ("start", "date", "from"), ctx.undated_google)
    ctx.google_checked = meta_get(graw, "Checked")
    ctx.closures_read = bool(a.closures and os.path.exists(a.closures))
    ctx.undated_closures = []
    ctx.closures = (dated(rows_of(load(a.closures)), ("start", "date", "from"), ctx.undated_closures)
                    if ctx.closures_read else [])
    ctx.inputs = {n: sha(p) for n, p in (("readouts", a.readouts), ("sheet", a.sheet), ("pagemap", a.pagemap),
                                          ("changes", a.changes), ("google", a.google),
                                          ("closures", a.closures if ctx.closures_read else None)) if p}
    sheet_err = None
    ctx.sheet = None
    try:
        ctx.sheet = Sheet(a.sheet, ctx.pagemap)
    except Exception as e:  # noqa: BLE001 - reported, nothing recorded
        sheet_err = f"Sheet not readable: {str(e)[:200]}"

    bases, dup_base = {}, set()
    for r in old:
        if r.get("role") == "Baseline":
            if r.get("study_id") in bases:
                dup_base.add(r.get("study_id"))
            bases[r.get("study_id")] = r
    per_role = {}
    for r in old:
        if r.get("role") in ROLES and r.get("status") not in ("Dropped", "Cancelled"):
            per_role.setdefault((r.get("study_id"), r.get("role")), []).append(r.get("id"))

    res = {"today": ctx.today.isoformat(), "recorded": [], "pending": [], "check": [], "error": sheet_err,
           "search_console_final_to": ctx.sheet.final.isoformat() if ctx.sheet else None,
           "unreadable_change_dates": bad_dates, "undated_google_rows": ctx.undated_google,
           "closures_read": ctx.closures_read, "undated_closure_rows": ctx.undated_closures,
           "google_list_checked": ctx.google_checked, "baseline_backfill": [], "unknown_status_rows": []}
    for r in old:
        if r.get("status") not in STATUSES:
            res["unknown_status_rows"].append(r.get("id"))
    for r in old:
        if r.get("role") == "Baseline" and r.get("status") in ("Planned", "Unverified") and sd(r.get("due")) \
                and sd(r.get("due")) <= ctx.today:
            res["baseline_backfill"].append(r.get("id"))

    for i, row in enumerate(old):
        if row.get("status") != "Planned" or row.get("role") not in ROLES:
            continue
        rid = row.get("id")
        label = f"{row.get('study') or row.get('study_id')}, {ROLES[row['role']][2]}"
        if not isinstance(rid, str) or not ID_RX.fullmatch(rid):
            res["check"].append({"id": rid, "label": label, "why": "row id missing or not usable as a file name"})
            continue
        sid = row.get("study_id")
        try:
            if sid in dup_base:
                kind, info = "check", "more than one Baseline row for this study_id"
            elif len(per_role.get((sid, row["role"]), [])) > 1:
                kind, info = "check", f"more than one {row['role']} row in this study"
            else:
                problem = validate(row, bases.get(sid), ctx)[0]
                if problem:
                    kind, info = "check", problem
                elif ctx.sheet is None:
                    due = validate(row, bases.get(sid), ctx)[4]
                    kind, info = ("skip", None) if ctx.today < due else ("pending", sheet_err)
                else:
                    kind, info = work_row(row, bases.get(sid), ctx)
        except Exception as e:  # noqa: BLE001 - one bad row never stops the others
            kind, info = "check", f"row could not be worked out ({type(e).__name__}: {str(e)[:120]})"
        if kind == "record":
            src = f"readout-{rid}-{ctx.today}.json"
            path = os.path.join(a.out, src)
            dump(info, path)
            n = new[i]
            others = info["changes_same_day"] + info["changes_in_before_window"] + \
                info["changes_between_change_and_window"] + info["changes_in_window"]
            n.update({
                "status": "Recorded", "figures": info["figures_text"], "source": f"{src} sha256 {sha(path)[:16]}",
                "evidence_quality": "Derived",
                "extracted": ctx.sheet.extracted.isoformat() if ctx.sheet.extracted else "",
                "movement": info["movement"], "evidence": info["evidence"],
                "decision": "Proposed " + info["decision_proposed"],
                "decision_by": f"Proposed by {'a chat run' if a.manual else 'the weekly run'} {ctx.today}",
                "history_check": info["history_check"],
                "changes_in_window": ids(info["changes_in_window"]) or "No other logged change in the window",
            })
            if not n.get("window"):
                ws, we = (D(x) for x in info["window"])
                n["window"] = f"{de(ws)[:6]}–{de(we)}"
            gnames = [g.get("name") or g.get("id") or "unnamed" for g in info["google_updates"]]
            checked = ctx.google_checked or "never"
            cl = [c.get("name") or c.get("note") or str(c.get("start") or c.get("date")) for c in info["closures"]]
            parts = [f"Recorded by readouts_due.py {ctx.today}; the run proposed {info['decision_proposed']} "
                     f"({', '.join(info['decision_reasons']) or 'no warning sign'}); a proposal until the operator "
                     f"confirms it."]
            if not ctx.sheet.extracted:
                parts.append("Sheet extraction date not in its status tab.")
            if info["primary_unset"]:
                parts.append("Primary metric not set in the plan; clicks used.")
            elif info["primary_default"]:
                parts.append("Primary metric is a default until the plan names one.")
            if info["primary_metric"] != info["search_metric"]:
                parts.append(f"Primary outcome ({info['primary_metric']}) not evaluated in this run; "
                             f"Search Console {info['search_metric']} only.")
            for lbl, key in (("Same day also", "changes_same_day"), ("Before window also holds", "changes_in_before_window"),
                             ("Between the change and the window", "changes_between_change_and_window"),
                             ("Inside the window", "changes_in_window")):
                if info[key]:
                    parts.append(f"{lbl}: {ids(info[key])}.")
            parts.append(f"Google updates: {', '.join(gnames) if gnames else 'none listed'} (Google list checked {checked}).")
            parts.append(f"Closures: {', '.join(cl) if cl else 'none listed'}"
                         + (" (some rows had unreadable dates)" if ctx.undated_closures else "") + "."
                         if ctx.closures_read else "Closures not read in this run.")
            parts.append("Not in this run: query cohorts, AI spot-checks, enquiries, bookings, indexing date.")
            prev = n.get("note") if isinstance(n.get("note"), str) else ""
            n["note"] = prev + (" " if prev and not prev[-1].isspace() else "") + " ".join(parts)
            res["recorded"].append({"id": rid, "label": label, "file": src, "figures": info["figures_text"],
                                    "movement": info["movement"], "evidence": info["evidence"],
                                    "decision": "Proposed " + info["decision_proposed"],
                                    "other_changes": [f"{r['id']} {str(r['date'])[:10]}" for r in others],
                                    "google_updates": gnames, "closures": cl})
        elif kind == "pending":
            res["pending"].append({"id": rid, "label": label, "why": info})
        elif kind == "check":
            res["check"].append({"id": rid, "label": label, "why": info})

    rec_ids = {r["id"] for r in res["recorded"]}
    errs = rule_check(old, new, rec_ids)
    res["rule_check"] = errs or "passed"
    res["upload"] = []
    if res["recorded"] and not errs:
        out_obj = dict(raw, rows=new) if isinstance(raw, dict) else new
        dump(out_obj, os.path.join(a.out, "readouts.json"))
        res["upload"] = [r["file"] for r in res["recorded"]] + ["readouts.json"]   # the list last
    elif errs:
        for r in res["recorded"]:
            os.remove(os.path.join(a.out, r["file"]))
        res["recorded_but_not_written"] = res.pop("recorded")
        res["recorded"] = []

    L = [f"# Readouts, {ctx.today}", ""]
    if sheet_err:
        L.append(f"- **Readouts not run:** {sheet_err}")
    if errs:
        L.append(f"- **Rule check failed, nothing written:** {'; '.join(errs)}")
    for r in res["recorded"]:
        L.append(f"- **{r['label']}:** {r['figures']}. {r['movement']}, {r['evidence'].lower()}; "
                 f"{r['decision'].lower()}. Other changes: {', '.join(r['other_changes']) or 'none logged'}; "
                 f"Google: {', '.join(r['google_updates']) or 'none listed'}"
                 + (f"; closures: {', '.join(r['closures'])}" if r["closures"] else "") + ".")
    for r in res["pending"]:
        L.append(f"- **Waits, {r['label']}:** {r['why']}. Next weekly run.")
    for r in res["check"]:
        L.append(f"- **Needs a hand check, {r['label']}:** {r['why']}.")
    if res["baseline_backfill"]:
        L.append(f"- **Baselines still waiting for figures:** {', '.join(map(str, res['baseline_backfill']))}.")
    if bad_dates:
        L.append(f"- **Change log rows with unreadable dates, not counted:** {', '.join(map(str, bad_dates))}.")
    if ctx.undated_google:
        L.append(f"- **Google rows without a start date, not counted:** {', '.join(map(str, ctx.undated_google))}.")
    if ctx.undated_closures:
        L.append(f"- **Closure rows with unreadable dates, not counted:** {', '.join(map(str, ctx.undated_closures))}.")
    if res["unknown_status_rows"]:
        L.append(f"- **Needs a hand check, rows with an unknown status:** "
                 f"{', '.join(map(str, res['unknown_status_rows']))}.")
    if len(L) == 2:
        L.append("- No readouts due.")
    if not ctx.closures_read and (res["recorded"] or res["pending"]):
        L.append("- Closures not read in this run.")
    dump(res, os.path.join(a.out, "readouts-summary.json"))
    with open(os.path.join(a.out, "readouts-summary.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    print("\n".join(L))
    return 1 if (errs or sheet_err) else 0


if __name__ == "__main__":
    sys.exit(main())
