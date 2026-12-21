"""claims-review: the claims mode of site-contradiction-review, for sites too big to read whole.
Every run judges every group; only claim extraction is reused, for pages whose text did not change.

  python -m claims_review.cli <db> import EXPORT.md         read a review export (checks headers, duplicates; removes pages it no longer holds)
  python -m claims_review.cli <db> crawl --sitemap URL      advisory only: same host, robots.txt, >= 1 s between pages
  python -m claims_review.cli <db> chunk
  python -m claims_review.cli <db> extract-jobs DIR         one job file per chunk to extract (prompts/extract.md)
  python -m claims_review.cli <db> extract-check DIR        before loading: missing, bad, empty or stale answers
  python -m claims_review.cli <db> extract-load DIR         load <job name>.json answers for the current page text
  python -m claims_review.cli <db> extract-retry PAGE DIR   extract one weak page again (new, empty folder)
  python -m claims_review.cli <db> canon [--map MAP.json]   canonical subject names (auto, then optional model map)
  python -m claims_review.cli <db> canon-job FILE           subject list for the model canon pass
  python -m claims_review.cli <db> group                    build the groups (stops while extraction is incomplete)
  python -m claims_review.cli <db> judge-input DIR          groups as judge files + manifest.json, into a new folder
  python -m claims_review.cli <db> merge OUT.json --input DIR RUN1 RUN2   check both runs against the manifest, merge
  python -m claims_review.cli <db> resolve-input OUT.json CONTEXT.md     page context for items to resolve
  python -m claims_review.cli <db> apply-resolved OUT.json RESOLVED.json
  python -m claims_review.cli <db> verify OUT.json          every quote verbatim (whole words) on its page
  python -m claims_review.cli <db> stats                    sizes and a token and cost estimate
"""
import argparse
import json
import sys
from pathlib import Path

from . import db, extract, group, ingest, report

# USD per million tokens, Anthropic list prices (cached 3 Nov 2026); batch = half price.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}


def tokens(chars: int) -> int:
    return chars // 4  # rough: ~4 characters per token for English/German prose


CLAIMS_PER_1000_CHARS = 16   # measured on the 155-page synthetic test site (1,144 claims, ~71k characters)


def stats(con) -> dict:
    pages = con.execute("SELECT count(*) n, sum(length(text)) c FROM pages").fetchone()
    chunks = con.execute("SELECT count(*) n FROM chunks").fetchone()["n"]
    claims = con.execute("SELECT count(*) n, sum(quote_found) f, sum(length(quote)+length(value)+length(qualifiers)"
                         "+length(subject)+length(attribute)+60) c FROM claims").fetchone()
    groups = con.execute("SELECT count(*) n FROM groups").fetchone()["n"]
    gchars = 0
    for g in con.execute("SELECT claim_ids FROM groups"):
        ids = json.loads(g["claim_ids"])
        gchars += 200 + 230 * len(ids)
    prompt = len((extract.PROMPTS / "extract.md").read_text())
    estimated = not claims["n"]
    if estimated:   # before extraction: claims and groups from the page size, as measured on the test site
        n_claims = int((pages["c"] or 0) / 1000 * CLAIMS_PER_1000_CHARS)
        claims = {"n": n_claims, "f": 0, "c": n_claims * 230}
        groups = max(1, n_claims // 4)
        gchars = groups * 200 + n_claims * 2 * 230
    ext_in = tokens(pages["c"] or 0) + max(chunks, pages["n"] or 0) * tokens(prompt)
    ext_out = tokens(claims["c"] or 0)
    judge_in = tokens(gchars) + tokens(len((extract.PROMPTS / "judge.md").read_text())) * max(1, groups // 25)
    judge_out = groups * 150
    hi, ho = PRICES["claude-haiku-5-5"]
    oi, oo = PRICES["claude-opus-5-5"]
    ext_cost = (ext_in * hi + ext_out * ho) / 1e6
    judge_cost = (judge_in * oi + judge_out * oo) / 1e6
    n = pages["n"] or 1
    return {
        "estimate_before_extraction": estimated,
        "note": "rough: ~4 characters per token; agent overhead not included (in the test it was ~2x)",
        "pages": pages["n"], "chunks": chunks, "claims": claims["n"],
        "quotes_verbatim": f"{claims['f'] or 0}/{claims['n']}", "groups": groups,
        "extract_tokens_in_out": [ext_in, ext_out], "judge_tokens_in_out": [judge_in, judge_out],
        "usd_extract_haiku": round(ext_cost, 3), "usd_judge_opus_two_runs": round(2 * judge_cost, 3),
        "usd_per_1000_pages": round((ext_cost + 2 * judge_cost) / n * 1000, 2),
    }


def verify(con, path) -> dict:
    data = json.load(open(path, encoding="utf-8"))
    texts = {r["page"]: extract.norm_page(r["text"]) for r in con.execute("SELECT page, text FROM pages")}
    bad, total = [], 0
    for key in ("findings", "to_resolve"):
        for f in data.get(key, []):
            for q in f.get("quotes", []):
                total += 1
                if not extract.quote_in(q.get("text", ""), texts.get(q.get("page"), "")):
                    bad.append((f.get("id"), q.get("page"), q.get("text")))
    return {"quotes": total, "not_found": bad}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="claims_review", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("db")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("crawl"); s.add_argument("--sitemap", required=True)
    s.add_argument("--delay", type=float, default=1.0); s.add_argument("--limit", type=int)
    s = sub.add_parser("import"); s.add_argument("export")
    s = sub.add_parser("chunk"); s.add_argument("--max-chars", type=int, default=6000)
    s = sub.add_parser("extract-jobs"); s.add_argument("dir")
    s = sub.add_parser("extract-check"); s.add_argument("dir")
    s = sub.add_parser("extract-load"); s.add_argument("dir")
    s = sub.add_parser("extract-retry"); s.add_argument("page"); s.add_argument("dir")
    s = sub.add_parser("canon"); s.add_argument("--map")
    s = sub.add_parser("canon-job"); s.add_argument("file")
    sub.add_parser("group")
    s = sub.add_parser("judge-input"); s.add_argument("dir"); s.add_argument("--max-claims", type=int, default=450)
    s.add_argument("--reason", help="only one group reason (a partial run: merge marks it incomplete)")
    s = sub.add_parser("verify"); s.add_argument("findings")
    sub.add_parser("stats")
    s = sub.add_parser("merge"); s.add_argument("out"); s.add_argument("--input", required=True); s.add_argument("runs", nargs="+")
    s = sub.add_parser("apply-resolved"); s.add_argument("findings"); s.add_argument("resolved")
    s = sub.add_parser("resolve-input"); s.add_argument("findings"); s.add_argument("out")
    a = ap.parse_args(argv)
    con = db.connect(a.db)
    out = None
    try:
        out = run(con, a)
    except (ingest.ExportError, ingest.CrawlRefused, report.RunError, ValueError, FileExistsError,
            OSError, KeyError, TypeError, AttributeError, MemoryError) as e:
        # a stop is always printed as one JSON error and exit code 2, never as a half-written result
        print(json.dumps({"error": type(e).__name__, "message": str(e)}, ensure_ascii=False, indent=1))
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


def _write(data, path):
    p = Path(path)
    json.dump(data, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    report.write_report(data, p.with_suffix(".md"))


def run(con, a):
    if a.cmd == "crawl":
        return ingest.crawl(con, a.sitemap, delay=a.delay, limit=a.limit)
    if a.cmd == "import":
        return ingest.import_export(con, a.export)
    if a.cmd == "chunk":
        return {"new_chunks": ingest.chunk_pages(con, a.max_chars)}
    if a.cmd == "extract-jobs":
        return {"jobs": extract.write_jobs(con, a.dir)}
    if a.cmd == "extract-retry":
        return {"page": a.page, "jobs": extract.retry_page(con, a.page, a.dir)}
    if a.cmd == "extract-check":
        return extract.check_dir(con, a.dir)
    if a.cmd == "extract-load":
        return extract.load_dir(con, a.dir)
    if a.cmd == "canon":
        out = group.canon_auto(con)
        if a.map:
            data = json.load(open(a.map, encoding="utf-8"))
            out["model_merges"] = group.canon_apply(con, data["map"] if isinstance(data, dict) else data)
        return out
    if a.cmd == "canon-job":
        return {"subjects": group.canon_job(con, a.file)}
    if a.cmd == "group":
        pending = len(extract.pending_chunks(con))
        if pending:
            raise ValueError(f"{pending} chunks still have no loaded claims: run extract-check")
        return group.build_groups(con)
    if a.cmd == "judge-input":
        return group.judge_batches(con, a.dir, a.max_claims, a.reason)
    if a.cmd == "verify":
        return verify(con, a.findings)
    if a.cmd == "merge":
        manifest, decs = report.check_runs(con, a.input, a.runs)
        extras = [d for d in decs if "_extra" in d]
        merged = report.merge([d for d in decs if "_extra" not in d])
        data = report.to_output(con, manifest, merged, extras)
        _write(data, a.out)
        return {k: len(data[k]) for k in ("findings", "to_resolve", "cannot_verify")} | {"complete": data["complete"]}
    if a.cmd == "resolve-input":
        data = json.load(open(a.findings, encoding="utf-8"))
        open(a.out, "w", encoding="utf-8").write(report.context(con, data["to_resolve"]))
        return {"to_resolve": len(data["to_resolve"])}
    if a.cmd == "apply-resolved":
        data = json.load(open(a.findings, encoding="utf-8"))
        r = json.load(open(a.resolved, encoding="utf-8"))["resolved"]
        data = report.apply_resolved(con, data, r)
        _write(data, a.findings)
        return {k: len(data[k]) for k in ("findings", "cannot_verify", "dropped")}
    if a.cmd == "stats":
        return stats(con)
    raise ValueError(a.cmd)


if __name__ == "__main__":
    sys.exit(main())
