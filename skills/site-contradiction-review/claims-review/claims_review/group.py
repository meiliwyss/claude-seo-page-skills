"""Canonical names, grouping and flagging. No model needed except the optional canon pass."""
import hashlib
import json
import re
from collections import defaultdict
from itertools import combinations, groupby

from rapidfuzz import fuzz

from . import db, extract

GROUP_MAX = 30
ATTR_SIM = 82      # attribute names this similar inside one subject are the same attribute
SUBJ_SIM = 90      # subject names this similar (and with the same numbers) are the same subject
RELATED_SIM = 75   # subjects this similar are "related" for rule / limit / label groups


def digits(s):
    return tuple(re.findall(r"\d+(?:\.\d+)*", s))


def same_numbers(a, b):
    return digits(a) == digits(b)


# ---------- canonical names ----------

def _cluster(names, sim):
    """Greedy clustering; the most frequent name in a cluster becomes canonical."""
    names = sorted(names.items(), key=lambda kv: -kv[1])
    canon = {}
    heads = []
    for name, _ in names:
        for h in heads:
            if same_numbers(name, h) and fuzz.token_sort_ratio(name, h) >= sim:
                canon[name] = h
                break
        else:
            heads.append(name)
            canon[name] = name
    return canon


def canon_auto(con) -> dict:
    counts = defaultdict(int)
    for r in con.execute("SELECT subject FROM claims"):
        counts[r["subject"]] += 1
    smap = _cluster(counts, SUBJ_SIM)
    for name, c in smap.items():
        con.execute("INSERT OR REPLACE INTO canon(field,name,canonical) VALUES ('subject',?,?) ", (name, c))
    _apply(con)
    return {"subjects": len(counts), "canonical": len(set(smap.values()))}


def canon_job(con, path) -> int:
    """Write the subject list for the model canon pass (prompts/canon.md)."""
    rows = con.execute("SELECT subject_c AS s, count(*) AS n, min(quote) AS q FROM claims GROUP BY subject_c "
                       "ORDER BY subject_c").fetchall()
    lines = [f"- {r['s']} ({r['n']}x) e.g. \"{r['q'][:90]}\"" for r in rows]
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    return len(rows)


def canon_apply(con, mapping: list[dict]) -> int:
    n = 0
    current = {r["name"]: r["canonical"] for r in con.execute("SELECT name, canonical FROM canon WHERE field='subject'")}
    for m in mapping:
        src, dst = m["from"].strip().lower(), m["to"].strip().lower()
        if not same_numbers(src, dst):
            continue  # never merge different versions or years
        for name, c in current.items():
            if c == src:
                con.execute("UPDATE canon SET canonical=? WHERE field='subject' AND name=?", (dst, name))
                n += 1
    _apply(con)
    return n


def _apply(con):
    con.execute("UPDATE claims SET subject_c = COALESCE((SELECT canonical FROM canon WHERE field='subject' "
                "AND name=claims.subject), subject)")
    # attributes: cluster inside each subject
    by_subj = defaultdict(lambda: defaultdict(int))
    for r in con.execute("SELECT subject_c, attribute FROM claims"):
        by_subj[r["subject_c"]][r["attribute"]] += 1
    for subj, attrs in by_subj.items():
        amap = _cluster(attrs, ATTR_SIM)
        for a, c in amap.items():
            con.execute("UPDATE claims SET attribute_c=? WHERE subject_c=? AND attribute=?", (c, subj, a))
    con.commit()


# ---------- groups ----------

GROUP_VERSION = "2026-12-21.3"   # written into the judge manifest; change it when grouping rules change


def signature(claims) -> str:
    """Identical groups (same claims) built by two reasons are stored once."""
    parts = sorted(str(c["id"]) for c in claims)
    return hashlib.sha256(("\n".join(parts)).encode()).hexdigest()[:16]


def _related(subjects):
    """subject -> set of related subjects (token overlap), for rule/limit/label groups."""
    subs = sorted(subjects)
    rel = {s: {s} for s in subs}
    # block by word to keep this near-linear on big sites
    by_word = defaultdict(set)
    for s in subs:
        for w in set(re.findall(r"[a-z]{4,}", s)):
            by_word[w].add(s)
    for w, ss in by_word.items():
        if len(ss) > 200:   # too common a word to mean anything ("page", "site")
            continue
        for a, b in combinations(sorted(ss), 2):
            if fuzz.token_set_ratio(a, b) >= RELATED_SIM:
                rel[a].add(b)
                rel[b].add(a)
    return rel


MONTHS = {m: i + 1 for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split())}
MONTHS.update({"mär": 3, "mrz": 3, "mai": 5, "okt": 10, "dez": 12})
RANGE_RE = re.compile(r"([a-zä]{3})[a-zä]*\.? (\d{4})\s*(?:-|to|bis|until)\s*([a-zä]{3})[a-zä]*\.? (\d{4})", re.I)
SPAN_RE = re.compile(r"(\d+)[- ](?:month|monat)", re.I)


def arithmetic_flags(claims):
    """'N-month' next to a month range in the same quote/qualifiers that gives a different N."""
    out = []
    for c in claims:
        text = extract.norm_text(f"{c['quote']} {c['qualifiers']} {c['value']}")
        span, rng = SPAN_RE.search(text), RANGE_RE.search(text)
        if not (span and rng):
            continue
        m1, y1, m2, y2 = rng.group(1).lower(), int(rng.group(2)), rng.group(3).lower(), int(rng.group(4))
        if m1 not in MONTHS or m2 not in MONTHS:
            continue
        n = (y2 - y1) * 12 + MONTHS[m2] - MONTHS[m1] + 1
        if n != int(span.group(1)):
            out.append((c, n))
    return out


STOP = set("the a an of and for to in on at by with from page site".split())
SHEET_MAX = 120     # claims per topic sheet the judge reads in one go


MAX_TOPIC_SUBJECTS = 8000   # average-link clustering holds a subjects x subjects table in memory


def _topic_clusters(by_subj, distance=0.95):
    """Cluster subjects into topics: TF-IDF over the subject name and its attributes, average-link."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.cluster import AgglomerativeClustering
    subs = sorted(by_subj)
    if len(subs) < 2:
        return [subs]
    if len(subs) > MAX_TOPIC_SUBJECTS:
        raise ValueError(f"{len(subs)} subjects: topic grouping is limited to {MAX_TOPIC_SUBJECTS} (memory). "
                         "Review the site in sections (one export per section) instead.")
    docs = [(s + " ") * 3 + " ".join(c["attribute_c"] for c in by_subj[s]) for s in subs]
    X = TfidfVectorizer(token_pattern=r"[a-z0-9.]{2,}", stop_words=list(STOP), sublinear_tf=True).fit_transform(docs)
    labels = AgglomerativeClustering(n_clusters=None, metric="cosine", linkage="average",
                                     distance_threshold=distance).fit_predict(X.toarray())
    out = defaultdict(list)
    for s, l in zip(subs, labels):
        out[l].append(s)
    return list(out.values())


NEIGHBOURS = 5      # claims from other topics shown next to each rule, absolute or cause


def _neighbours(claims, k=NEIGHBOURS):
    """For each rule/absolute/cause claim: the k most similar claims from anywhere on the site
    (TF-IDF over the English subject/attribute/value), so a rule meets its breach on another topic."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.neighbors import NearestNeighbors
    if len(claims) < 3:
        return {}
    docs = [f"{c['subject_c']} {c['attribute_c']} {c['value']} {c['qualifiers']}" for c in claims]
    X = TfidfVectorizer(token_pattern=r"[a-z0-9.]{2,}", stop_words=list(STOP), sublinear_tf=True).fit_transform(docs)
    nn = NearestNeighbors(n_neighbors=min(k * 3, len(claims)), metric="cosine").fit(X)
    probe = [i for i, c in enumerate(claims) if c["kind"] in ("rule", "absolute", "cause")]
    if not probe:
        return {}
    dist, idx = nn.kneighbors(X[probe])
    out = {}
    for row, i in enumerate(probe):
        picked = [claims[j] for j in idx[row] if j != i and claims[j]["subject_c"] != claims[i]["subject_c"]]
        out[claims[i]["id"]] = picked[:k]
    return out


def _attr_key(a):
    a = re.sub(r"[^a-z0-9 ]", " ", a.lower())
    words = [w.rstrip("s") for w in a.split() if w not in STOP]
    return " ".join(sorted(words))


def _page_pairs(con):
    """Pages that are translations of each other: same id apart from the language suffix,
    or linked by hreflang (pages.alt holds the other-language URL when the crawl found one)."""
    base = defaultdict(list)
    for r in con.execute("SELECT page, lang FROM pages"):
        p, lang = r["page"], r["lang"] or ""
        b = p[: -len(lang) - 1] if lang and p.endswith("-" + lang) else re.sub(r"-[a-zA-Z]{2}$", "", p)
        base[b].append(p)
    pairs = {pair for v in base.values() for pair in combinations(sorted(v), 2)}   # every language with every other
    by_url = {r["url"].rstrip("/"): r["page"] for r in con.execute("SELECT page, url FROM pages WHERE url IS NOT NULL")}
    for r in con.execute("SELECT page, url FROM alternates"):
        other = by_url.get(r["url"].rstrip("/"))
        if other and other != r["page"]:
            pairs.add(tuple(sorted((r["page"], other))))
    return sorted(pairs)


EXC_K = 8           # distinct dissenting values shown next to each rule / absolute


def _exceptions(claims, k=EXC_K):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
    probe = [c for c in claims if c["kind"] in ("rule", "absolute")]
    if not probe:
        return {}
    docs = [f"{c['attribute_c']} {c['attribute_c']} {c['value']}" for c in claims]
    vec = TfidfVectorizer(token_pattern=r"[a-z0-9.]{2,}", stop_words=list(STOP), sublinear_tf=True)
    X = vec.fit_transform(docs)
    pos = {c["id"]: i for i, c in enumerate(claims)}
    out = {}
    for r in probe:
        sims = cosine_similarity(X[pos[r["id"]]], X).ravel()
        order = sims.argsort()[::-1]
        picked, vals = [], {r["value_n"]}
        for j in order:
            c = claims[j]
            if sims[j] < 0.2 or len(picked) >= k:
                break
            if c["id"] == r["id"] or c["page"] == r["page"] or c["value_n"] in vals:
                continue
            vals.add(c["value_n"])
            picked.append(c)
        if picked:
            out[r["id"]] = picked
    by_id = {c["id"]: c for c in claims}
    return [(by_id[i], v) for i, v in out.items()]


YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def _entity_dates(claims):
    pages = {c["page"] for c in claims}
    tok_pages = defaultdict(set)
    for c in claims:
        for w in set(re.findall(r"[a-z]{4,}", c["subject_c"] + " " + c["page"])):
            if w not in STOP:
                tok_pages[w].add(c["page"])
    limit = max(3, int(len(pages) * 0.15))
    ents = {w for w, ps in tok_pages.items() if 2 <= len(ps) <= limit}
    dated = [c for c in claims if YEAR_RE.search(f"{c['value_n']} {c['quote']}")]
    out = defaultdict(list)
    for c in dated:
        for w in set(re.findall(r"[a-z]{4,}", c["subject_c"] + " " + c["quote"].lower())) & ents:
            out[w].append(c)
    res = {}
    for w, cs in out.items():
        years = {m.group(0) for c in cs for m in YEAR_RE.finditer(f"{c['value_n']} {c['quote']}")}
        if len({c["page"] for c in cs}) >= 2 and len(years) >= 2:
            res[w] = cs   # split_group cuts long timelines into parts that keep the different years
    return res


def claims_hash(con) -> str:
    """sha256 over every claim the groups are built from; stored by group, checked by judge-input and merge."""
    rows = con.execute("SELECT id, chunk, subject_c, attribute_c, value_n, quote, qualifiers FROM claims ORDER BY id").fetchall()
    return db.sha("\n".join("\x1f".join(str(v) for v in tuple(r)) for r in rows))


def split_group(members, size):
    """Deduplicate, then cut a big group into parts of about `size`. Every part repeats the first claim and
    one claim for each different value (up to a third of the part), so a claim whose value differs from
    all the others is never left alone in a part, or in a part without the claims it differs from."""
    seen, uniq = set(), []
    for m in members:
        if m["id"] not in seen:
            seen.add(m["id"])
            uniq.append(m)
    if len(uniq) < 2:
        return []
    if len(uniq) <= size:
        return [uniq]
    # repeated claims ("reps"): the first claim and one claim per different value, up to a third of a part.
    # A rep brings the other claims about its subject when they fit, so a repeated claim is never shown in
    # a part without the claims about the same thing.
    cohort = defaultdict(list)
    for m in uniq:
        cohort[m.get("subject_c") or ""].append(m)
    cap = max(2, size // 3)
    reps, vals, taken = [], set(), set()
    for m in uniq:
        if m["id"] in taken or (reps and m["value_n"] in vals):
            continue
        if len(reps) >= cap:
            break
        mates = [c for c in cohort[m.get("subject_c") or ""] if c["id"] not in taken]
        add = mates if len(reps) + len(mates) <= cap else [m]
        for c in add:
            taken.add(c["id"])
            reps.append(c)
            vals.add(c["value_n"])
    rep_ids = {m["id"] for m in reps}
    # the rest is cut by subject, so claims about one thing stay in one part (a price on a course page and
    # the same course's row on a price list); only a subject larger than a part is itself cut
    rest = sorted((m for m in uniq if m["id"] not in rep_ids),
                  key=lambda m: (m.get("subject_c") or "", m.get("attribute_c") or "", m["id"]))
    step = size - len(reps)
    parts, cur = [], []
    for _, run in groupby(rest, key=lambda m: m.get("subject_c") or ""):
        run = list(run)
        if cur and len(cur) + len(run) > step:
            parts.append(reps + cur)
            cur = []
        while len(run) > step:
            parts.append(reps + run[:step])
            run = run[step:]
        cur += run
    if cur:
        parts.append(reps + cur)
    return parts or [reps]


def build_groups(con) -> dict:
    con.execute("DELETE FROM groups")
    claims = [dict(r) for r in con.execute("SELECT * FROM claims")]
    by_subj = defaultdict(list)
    for c in claims:
        by_subj[c["subject_c"]].append(c)
    groups = []

    split = 0

    def add(reason, subject, members):
        nonlocal split
        uniq = split_group(members, SHEET_MAX * 2 if reason in ("topic", "translation") else GROUP_MAX)
        split += len(uniq) > 1
        for part in uniq:
            groups.append((reason, subject, part))

    # 1. one attribute, different values, on subjects that may be the same thing
    #    (same attribute words; subjects share a word or are near-identical)
    by_attr = defaultdict(list)
    for c in claims:
        if c["kind"] not in ("rule", "absolute", "limit", "cause"):
            by_attr[_attr_key(c["attribute_c"])].append(c)
    for akey, cs in by_attr.items():
        if not akey or len({c["value_n"] for c in cs}) < 2:
            continue
        # link claims whose subjects overlap; each connected part is one candidate group
        parent = list(range(len(cs)))
        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        words = [set(w for w in re.findall(r"[a-z0-9.]{3,}", c["subject_c"]) if w not in STOP) for c in cs]
        for i, j in combinations(range(len(cs)), 2):
            if (words[i] & words[j]) or fuzz.token_set_ratio(cs[i]["subject_c"], cs[j]["subject_c"]) >= RELATED_SIM:
                parent[find(i)] = find(j)
        parts = defaultdict(list)
        for i in range(len(cs)):
            parts[find(i)].append(cs[i])
        if len(cs) <= 12:
            parts = {0: cs}   # small: let the judge decide whether the subjects are the same thing
        for part in parts.values():
            vals = {c["value_n"] for c in part}
            if len(vals) > 1 and len({c["page"] for c in part}) >= 1:
                add("values", akey, part)

    # 2. topic sheets: every claim, grouped by topic, so the judge sees rules, logs, limits,
    #    causes, stories and translations of one topic side by side
    nbrs = _neighbours(claims)
    for subs in _topic_clusters(by_subj):
        members = sorted((c for s in subs for c in by_subj[s]),
                         key=lambda c: (c["subject_c"], c["attribute_c"], c["page"]))
        own = {c["id"] for c in members}
        foreign = []
        for c in members:
            if c["kind"] in ("rule", "absolute", "cause"):
                foreign += [n for n in nbrs.get(c["id"], []) if n["id"] not in own]
        members = members + foreign
        if len({c["page"] for c in members}) >= 1 and len(members) >= 2:
            add("topic", ", ".join(subs[:4]) + (" ..." if len(subs) > 4 else ""), members)

    # 2b. translation sheets: a page next to its other-language version, in aligned windows
    for a, b in _page_pairs(con):
        ca = [c for c in claims if c["page"] == a]
        cb = [c for c in claims if c["page"] == b]
        if not ca or not cb:
            continue
        ca.sort(key=lambda c: c["id"]); cb.sort(key=lambda c: c["id"])
        k = max(1, -(-max(len(ca), len(cb)) // 45))
        for i in range(k):
            def win(cs):
                n = len(cs)
                lo, hi = int(n * i / k), int(n * (i + 1) / k)
                pad = max(2, n // (k * 10))
                return cs[max(0, lo - pad): min(n, hi + pad)]
            add("translation", f"{a} vs {b} part {i + 1}/{k}", win(ca) + win(cb))

    # 3. "updated" / "as of" labels against newer dated readings on related subjects
    rel = _related(by_subj.keys())
    for subj, cs in by_subj.items():
        labels = [c for c in cs if c["kind"] == "date" and re.search(r"updat|as of|stand|aktualis|results", c["attribute"] + " " + c["quote"], re.I)]
        if not labels:
            continue
        dated = [c for s in rel[subj] for c in by_subj[s] if c["kind"] in ("date", "event") and re.match(r"\d{4}-\d{2}", c["value_n"])]
        for lab in labels:
            newer = [c for c in dated if c["value_n"][:10] > lab["value_n"][:10]]
            if newer:
                add("label", subj, [lab] + sorted(newer, key=lambda c: c["value_n"], reverse=True)[:GROUP_MAX - 1])

    # 4. spans the script can compute: "N-month" on one claim, a month range on the same or a related subject
    for c, n in arithmetic_flags(claims):
        groups.append(("arithmetic", f"{c['subject_c']} (computed span {n} months)", [c, c]))
    def ntext(c, *f):
        return extract.norm_text(" ".join(c[k] for k in f))
    ranges = [c for c in claims if RANGE_RE.search(ntext(c, "quote", "value", "qualifiers"))]
    rng_by_subj = defaultdict(list)
    for c in ranges:
        rng_by_subj[c["subject_c"]].append(c)
    for c in claims:
        m = SPAN_RE.search(ntext(c, "quote", "value"))
        if not m:
            continue
        for s2 in rel.get(c["subject_c"], {c["subject_c"]}):
            for r in rng_by_subj.get(s2, []):
                mm = RANGE_RE.search(ntext(r, "quote", "value", "qualifiers"))
                a, b = mm.group(1).lower(), mm.group(3).lower()
                if a in MONTHS and b in MONTHS:
                    n = (int(mm.group(4)) - int(mm.group(2))) * 12 + MONTHS[b] - MONTHS[a] + 1
                    if n != int(m.group(1)):
                        groups.append(("arithmetic", f"{c['subject_c']}: {m.group(1)} months stated, range gives {n}", [c, r]))

    # 5. exceptions: each rule/absolute next to the claims site-wide whose attribute is close but whose
    #    value differs; identical values collapse to one line, so one dissenting page stands out
    #    even when forty pages repeat the common value
    for rule, cands in _exceptions(claims):
        add("exceptions", f"{rule['subject_c']} / {rule['attribute_c']}", [rule] + cands)

    # 6. entity timelines: every dated claim that names the same place, person or thing (a word that
    #    appears in a few page ids or subjects), across pages, when they give different years
    for ent, cs in _entity_dates(claims).items():
        add("entity", ent, cs)

    stored, seen = 0, set()
    for reason, subject, members in groups:
        sig = signature(members) + reason[:1] if reason == "arithmetic" else signature(members)
        if sig in seen:
            continue
        seen.add(sig)
        con.execute("INSERT INTO groups(id,reason,subject,claim_ids,signature) VALUES (?,?,?,?,?)",
                    (f"G{stored + 1:04d}", reason, subject, json.dumps([m["id"] for m in members]), sig))
        stored += 1
    db.set_meta(con, grouped_claims=claims_hash(con))
    con.commit()
    by_reason = defaultdict(int)
    sizes = defaultdict(int)
    for r in con.execute("SELECT reason, claim_ids FROM groups"):
        by_reason[r["reason"]] += 1
        sizes[r["reason"]] += len(json.loads(r["claim_ids"]))
    return {"claims": len(claims), "groups": stored, "split_groups": split, "group_version": GROUP_VERSION, "by_reason": dict(by_reason), "claims_in": dict(sizes)}


def judge_line(c) -> str:
    qual = f" ({c['qualifiers']})" if c["qualifiers"] else ""
    also = f" (also on: {', '.join(c['also_on'])})" if c["also_on"] else ""
    subj = c["subject"] if c["subject"] == c["subject_c"] else f"{c['subject']} [grouped as: {c['subject_c']}]"
    return (f"c{c['claim']} {c['page']}{also} {c['kind']}: {subj} / {c['attribute']} = "
            f"{c['value']}{qual} \u00ab{c['quote']}\u00bb")


def judge_batches(con, outdir, max_claims=450, reason=None) -> dict:
    """Write flagged groups as groups-NNN.md files for the judge (about max_claims claim lines each) and
    manifest.json: which groups are in which file, which were left out and why, and the content they
    were built from. merge checks every judge run against this manifest."""
    from pathlib import Path
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.glob("groups-*.md")) or (out / "manifest.json").exists():
        raise FileExistsError(f"{out} already holds judge input: use a new, empty folder")
    from .report import groups_hash
    if extract.pending_chunks(con) or extract.unchunked_pages(con):
        raise ValueError("pages without chunks or chunks without loaded claims: finish steps 2 to 4 first")
    if db.get_meta(con, "grouped_claims") != claims_hash(con):
        raise ValueError("the claims changed since the groups were built: run canon and group again")
    import secrets
    stamp = db.sha(db.content_hash(con) + groups_hash(con) + secrets.token_hex(8))[:12]
    files, batch, size = [], [], 0
    manifest = {"content_hash": db.content_hash(con), "source": db.get_meta(con, "source"),
                "source_hash": db.get_meta(con, "source_hash"), "group_version": GROUP_VERSION,
                "reason_filter": reason, "files": {}, "left_out": {}, "input_token": stamp}

    def flush():
        nonlocal batch, size
        if batch:
            name = f"groups-{len(files) + 1:03d}"
            files.append(name)
            lines = [f"# judge input {stamp} · {name}: your answer must include \"input\": \"{stamp}\"", ""]
            for it in batch:
                lines.append(f"## {it['group']} [{it['reason']}] {it['subject']}")
                lines += [judge_line(c) for c in it["claims"]]
                lines.append("")
            (out / f"{name}.md").write_text("\n".join(lines), encoding="utf-8")
            manifest["files"][name] = [it["group"] for it in batch]
        batch, size = [], 0

    rows = con.execute("SELECT * FROM groups ORDER BY reason, id").fetchall()
    for g in [r for r in rows if reason is None or r["reason"] == reason]:
        ids = list(dict.fromkeys(json.loads(g["claim_ids"])))
        q = ",".join("?" * len(ids))
        cs = {r["id"]: r for r in con.execute(f"SELECT * FROM claims WHERE id IN ({q})", ids)}
        # the same sentence with the same value on many pages (template blocks, footers) is shown once
        rows_, seen_q = [], {}
        for k in ids:
            if k not in cs:
                raise ValueError(f"group {g['id']} names claim {k}, which no longer exists: run group again")
            # same sentence, value, subject and qualifiers only: a different qualifier keeps its own line
            qk = (extract.norm_text(cs[k]["quote"]), cs[k]["value_n"], cs[k]["subject_c"], extract.norm_text(cs[k]["qualifiers"]))
            if qk in seen_q:
                r = seen_q[qk]
                if cs[k]["page"] != r["page"] and cs[k]["page"] not in r["also_on"]:
                    r["also_on"].append(cs[k]["page"])
                continue
            r = {"claim": k, "page": cs[k]["page"], "also_on": [], "kind": cs[k]["kind"],
                 "subject": cs[k]["subject"], "subject_c": cs[k]["subject_c"],
                 "attribute": cs[k]["attribute"], "value": cs[k]["value"], "qualifiers": cs[k]["qualifiers"],
                 "quote": cs[k]["quote"]}
            seen_q[qk] = r
            rows_.append(r)
        if len(rows_) < 2 and g["reason"] != "arithmetic":
            manifest["left_out"][g["id"]] = "every claim is the same sentence with the same value"
            continue
        item = {"group": g["id"], "reason": g["reason"], "subject": g["subject"], "claims": rows_}
        if size and size + len(rows_) > max_claims:
            flush()
        batch.append(item)
        size += len(rows_)
    flush()
    manifest["groups_hash"] = groups_hash(con)
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"files": len(files), "groups": sum(len(v) for v in manifest["files"].values()),
            "left_out": len(manifest["left_out"]), "content_hash": manifest["content_hash"]}
