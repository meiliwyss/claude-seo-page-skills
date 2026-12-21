"""Check and merge two judge runs, verify quotes, give open items their page context, write the report.

The merge refuses to run unless both runs are complete against the judge manifest: two different run
folders, one answer per input file, every group of a file either in a decision or in its `quiet` list.
Its output has the skill's Output shape (findings CONSISTENCY-SITE-n, decision "open")."""
import json
import os
from pathlib import Path

from . import db, extract

RANK = {"high": 3, "medium": 2, "low": 1}


class RunError(Exception):
    """A judge run is missing, incomplete, stale or the same run twice: nothing was merged."""


def _load_json(f: Path):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise RunError(f"{f}: not JSON ({e})") from e


def check_runs(con, input_dir, run_dirs) -> tuple[dict, list]:
    """Return (manifest, decisions) or raise RunError naming every problem found."""
    inp = Path(input_dir)
    mf = inp / "manifest.json"
    if not mf.exists():
        raise RunError(f"no manifest.json in {inp}: judge input must come from judge-input")
    manifest = _load_json(mf)
    if not isinstance(manifest.get("files"), dict) or not manifest["files"]:
        raise RunError("the judge input holds no judge files: nothing was compared, so there are no judge runs")
    missing_dirs = [str(d) for d in run_dirs if not Path(d).is_dir()]
    if missing_dirs:
        raise RunError(f"run folders that do not exist: {missing_dirs}")
    problems = []
    from .group import claims_hash
    if db.get_meta(con, "grouped_claims") != claims_hash(con):
        problems.append("the claims changed since the groups were built: run canon, group and judge-input again")
    if manifest.get("content_hash") != db.content_hash(con):
        problems.append("the pages changed since the judge input was written: build the groups and judge again")
    if len(run_dirs) != 2:
        problems.append(f"exactly two judge runs are needed, got {len(run_dirs)}")
    real = [os.path.realpath(d) for d in run_dirs]
    if len(set(real)) != len(real):
        problems.append("the same run folder was given twice")
    if os.path.realpath(inp) in real:
        problems.append("a run folder is the judge input folder")
    contents = []
    decisions = []
    claim_ids = {r["id"] for r in con.execute("SELECT id FROM claims")}
    for run, d in enumerate(run_dirs, 1):
        blob = []
        for name, gs in manifest["files"].items():
            f = Path(d) / f"{name}.json"
            if not f.exists():
                problems.append(f"run{run}: no answer for {name}")
                continue
            blob.append(f.read_bytes())
            try:
                data = _load_json(f)
            except RunError as e:
                problems.append(f"run{run}: {e}")
                continue
            if data.get("input") != manifest.get("input_token"):
                problems.append(f"run{run} {name}: answer was not written for this judge input (input token)")
                continue
            quiet = data.get("quiet")
            decs = data.get("decisions")
            if not isinstance(quiet, list) or not isinstance(decs, list):
                problems.append(f"run{run} {name}: needs a 'quiet' list and a 'decisions' list")
                continue
            if any(not isinstance(x, dict) or x.get("verdict") not in ("real", "need_context")
                   or x.get("severity") not in RANK for x in decs):
                problems.append(f"run{run} {name}: a decision without a valid verdict or severity")
                continue
            covered = [str(x) for x in quiet] + [str(x.get("group")) for x in decs if x.get("group") != "cross"]
            if set(map(str, quiet)) & {str(x.get("group")) for x in decs}:
                problems.append(f"run{run} {name}: a group is both quiet and decided")
            missing = set(gs) - set(covered)
            unknown = set(covered) - set(gs)
            if missing:
                problems.append(f"run{run} {name}: groups neither decided nor quiet: {sorted(missing)[:8]}")
            if unknown:
                problems.append(f"run{run} {name}: groups not in this file: {sorted(unknown)[:8]}")
            for x in decs:
                bad = [c for c in x.get("claims", []) if _cid(c) not in claim_ids]
                if bad or not x.get("quotes"):
                    problems.append(f"run{run} {name} {x.get('group')}: unknown claims {bad} or no quotes")
                    continue
                x = dict(x, found_by=[f"run{run}"], file=name)
                decisions.append(x)
            for k in ("evidence_questions", "questions", "instructions_in_data"):
                for v in data.get(k, []) or []:
                    decisions.append({"_extra": k, "value": v, "found_by": [f"run{run}"]})
        extra = sorted(p.name for p in Path(d).glob("*.json") if p.stem not in manifest["files"])
        if extra:
            problems.append(f"run{run}: answers for files not in the manifest: {extra[:5]}")
        contents.append(b"".join(blob))
    if len(contents) == 2 and contents[0] == contents[1] and any("_extra" not in d for d in decisions):
        # identical answers with findings are a copy; identical all-quiet answers can be honest.
        # The tool cannot prove independence: that no context worked for both runs is stated in the report.
        problems.append("both runs are byte-for-byte the same and hold findings: one run copied twice is not two runs")
    if manifest.get("groups_hash") != groups_hash(con):
        problems.append("the groups changed since the judge input was written: write the judge input again")
    if problems:
        raise RunError("; ".join(problems))
    return manifest, decisions


def groups_hash(con) -> str:
    rows = con.execute("SELECT id, claim_ids FROM groups ORDER BY id").fetchall()
    return db.sha("\n".join(f"{r['id']} {r['claim_ids']}" for r in rows))


def _cid(c) -> int:
    try:
        return int(str(c).lstrip("c"))
    except ValueError:
        return -1


def _qkey(q):
    return (q.get("page"), extract.norm_text(q.get("quote") or q.get("text") or ""))


def merge(decisions):
    """Same conflict = two or more shared quotes, or two or more shared claim ids. Two conflicts that share
    only one claim stay separate. Keeps every quote, the higher severity, every run, and any run's
    need_context (the item then also goes to the context step)."""
    merged = []
    for d in decisions:
        k = {_qkey(q) for q in d.get("quotes", [])}
        ids = {_cid(c) for c in d.get("claims", [])}
        for m in merged:
            if (len(k & m["_k"]) >= 2 or len(ids & m["_ids"]) >= 2
                    or (k and k == m["_k"]) or (ids and ids == m["_ids"])):
                m["_k"] |= k
                m["_ids"] |= ids
                m["found_by"] = sorted(set(m["found_by"]) | set(d["found_by"]))
                known = {_qkey(q) for q in m["quotes"]}
                m["quotes"] += [q for q in d.get("quotes", []) if _qkey(q) not in known]
                if RANK.get(d.get("severity"), 0) > RANK.get(m.get("severity"), 0):
                    m["severity"] = d["severity"]
                verdicts = {m.get("verdict"), d.get("verdict")}
                m["verdict"] = "real" if "real" in verdicts else "need_context"
                m["needs_context"] = m.get("needs_context") or d.get("verdict") == "need_context"
                if d.get("context_needed"):
                    m["context_needed"] = (m.get("context_needed", "") + " | " + d["context_needed"]).strip(" |")
                if d.get("confidence") == "low":
                    m["confidence"] = "low"
                m["groups"] = sorted(set(m["groups"]) | {str(d.get("group"))})
                m["why_alt"].append(d.get("why", ""))
                break
        else:
            d = dict(d)
            d["_k"], d["_ids"] = k, ids
            d["needs_context"] = d.get("verdict") == "need_context"
            d["groups"] = [str(d.get("group"))]
            d["why_alt"] = []
            merged.append(d)
    for m in merged:
        m["claims"] = sorted(m.pop("_ids"))
        m.pop("_k")
    return merged


def to_output(con, manifest, merged, extras) -> dict:
    """The skill's Output shape. Quotes that are not verbatim (as whole words) on their page send the item to
    cannot_verify; need_context items wait in to_resolve until apply-resolved."""
    texts = {r["page"]: (extract.norm_page(r["text"]), r["lang"]) for r in con.execute("SELECT page, text, lang FROM pages")}
    out = {"reviewer": "", "run_id": "merged", "mode": "claims", "export_file": manifest.get("source"),
           "export_hash": manifest.get("source_hash"), "content_hash": manifest.get("content_hash"),
           "group_version": manifest.get("group_version"), "runs": 2,
           # claims mode is not validated: its output is never a complete review (SKILL.md, Which mode)
           "complete": False, "advisory": True, "recordable": False,
           "judge_runs_complete": manifest.get("reason_filter") is None,
           "findings": [], "to_resolve": [], "suppressed": [], "cannot_verify": [], "dropped": [],
           "evidence_questions": [], "questions": [], "instructions_in_data": []}
    for e in extras:
        out[e["_extra"]].append({"value": e["value"], "found_by": e["found_by"]})
    n = 0
    for m in merged:
        quotes, bad = [], []
        for q in m.get("quotes", []):
            text = q.get("quote") or q.get("text") or ""
            norm, lang = texts.get(q.get("page"), ("", ""))
            item = {"page": q.get("page"), "lang": lang, "text": text, "context": ""}
            (quotes if extract.quote_in(text, norm) else bad).append(item)
        n += 1
        f = {"id": f"CONSISTENCY-SITE-{n}", "severity": m.get("severity"), "type": m.get("type"),
             "claim": m.get("claim") or m.get("why", ""), "quotes": quotes,
             "why": m.get("why", ""), "proposed_fix": m.get("fix", ""), "confidence": m.get("confidence", "high"),
             "found_by": m["found_by"], "decision": "open", "decided_by": "", "why_ok": "", "match": "",
             "claim_ids": m["claims"], "groups": m["groups"], "verdict": m.get("verdict"),
             "needs_context": bool(m.get("needs_context")), "context_needed": m.get("context_needed", ""),
             "why_alt": [w for w in m["why_alt"] if w]}
        if bad or len(quotes) < 1:
            f["reason"] = f"quote not verbatim on its page: {[b['page'] + ': ' + b['text'] for b in bad]}"
            f["quotes"] = quotes + bad
            out["cannot_verify"].append(f)
        elif f["needs_context"] or f["verdict"] == "need_context":
            out["to_resolve"].append(f)
        else:
            out["findings"].append(f)
    return out


def context(con, items, lines_around=4) -> str:
    """For items to resolve: each quote with the lines around it on its page."""
    texts = {r["page"]: r["text"].splitlines() for r in con.execute("SELECT page, text FROM pages")}
    out = []
    for d in items:
        out.append(f"## {d['id']} ({d.get('type')}, {d.get('severity')}, judge said {d.get('verdict')}): {d.get('why')}\n"
                   f"To check: {d.get('context_needed') or d.get('why')}")
        for q in d.get("quotes", []):
            lines = texts.get(q["page"], [])
            nq = extract.norm_text(q["text"])
            hit = next((i for i, l in enumerate(lines) if nq[:60] in extract.norm_text(l)), None)
            if hit is None:
                out.append(f"- {q['page']}: «{q['text']}» (line not found)")
                continue
            block = "\n".join(lines[max(0, hit - lines_around): hit + lines_around + 1])
            out.append(f"- {q['page']}:\n```\n{block}\n```")
        out.append("")
    return "\n".join(out)


def apply_resolved(con, data, resolved) -> dict:
    """Fold the context step back in. `false_alarm` needs a reconciling quote that is verbatim on the page it
    names, else the item goes to cannot_verify. Severity is never lowered here. Items the resolver did not
    decide go to cannot_verify."""
    texts = {r["page"]: extract.norm_page(r["text"]) for r in con.execute("SELECT page, text FROM pages")}
    ids = [r.get("id") for r in resolved]
    wanted = {f["id"] for f in data["to_resolve"]}
    bad = sorted({i for i in ids if ids.count(i) > 1}) + sorted(set(ids) - wanted)
    bad += [r.get("id") for r in resolved if r.get("verdict") not in ("real", "false_alarm", "cannot_verify")]
    if bad:
        raise RunError(f"resolutions with a duplicate, unknown id or unknown verdict: {bad}")
    by = {r.get("id"): r for r in resolved}
    left = []
    for f in data["to_resolve"]:
        r = by.get(f["id"])
        if not r:
            data["cannot_verify"].append(dict(f, reason="the context step did not decide it"))
            continue
        f = dict(f, resolved=True, resolve_why=r.get("why", ""))
        if r.get("verdict") == "real":
            if RANK.get(r.get("severity"), 0) > RANK.get(f.get("severity"), 0):
                f["severity"] = r["severity"]
            if r.get("confidence") == "low":
                f["confidence"] = "low"
            f["verdict"], f["needs_context"] = "real", False
            data["findings"].append(f)
        elif r.get("verdict") == "false_alarm":
            rq = r.get("reconciling_quote") or {}
            own = {q.get("page") for q in f.get("quotes", [])}
            ok = (isinstance(rq, dict) and rq.get("page") in own
                  and len(extract.norm_text(rq.get("text", "")).split()) >= 3
                  and extract.quote_in(rq.get("text", ""), texts.get(rq.get("page"), "")))
            if ok:
                data["dropped"].append({"claim": f["claim"], "reason": r.get("why", ""),
                                        "evidence": f"{rq['page']}: «{rq['text']}»", "id": f["id"]})
            else:
                data["cannot_verify"].append(dict(f, reason="false alarm claimed without a verbatim reconciling quote "
                                                         "of 3+ words on one of the finding's own pages"))
        else:
            data["cannot_verify"].append(dict(f, reason=r.get("why") or "context did not settle it"))
    data["to_resolve"] = left
    return data


def write_report(data, path):
    sev = {"high": 0, "medium": 1, "low": 2}
    real = sorted(data["findings"], key=lambda f: sev.get(f.get("severity"), 3))
    lines = [f"# Site contradiction review (claims mode)\n",
             "**Advisory.** Claims mode is not validated: this is not a complete review, opens no gate on any site "
             "and is never recorded.\n",
             f"Content {data.get('content_hash', '')[:12]} · source {data.get('export_file')} · groups {data.get('group_version')}\n",
             f"Findings: {len(real)} · still to resolve: {len(data['to_resolve'])} · cannot verify: "
             f"{len(data['cannot_verify'])} · dropped: {len(data['dropped'])}\n"]

    def block(f):
        lines.append(f"### {f['id']} · {f.get('severity')} · {f.get('type')}"
                     f"{' · low confidence' if f.get('confidence') == 'low' else ''} · {', '.join(f['found_by'])}")
        lines.append(f.get("why", ""))
        for q in f.get("quotes", []):
            lines.append(f"- {q['page']}: «{q['text']}»")
        if f.get("proposed_fix"):
            lines.append(f"Fix: {f['proposed_fix']}")
        if f.get("reason"):
            lines.append(f"Why not verified: {f['reason']}")
        lines.append("")

    for f in real:
        block(f)
    for title, key in (("Still to resolve", "to_resolve"), ("Cannot verify", "cannot_verify")):
        if data[key]:
            lines.append(f"## {title}\n")
            for f in data[key]:
                block(f)
    if data["dropped"]:
        lines.append("## Dropped (a quoted qualifier reconciles them)\n")
        for d in data["dropped"]:
            lines.append(f"- {d['id']}: {d['claim']} ({d['evidence']})")
    for k in ("evidence_questions", "questions", "instructions_in_data"):
        if data[k]:
            lines.append(f"\n## {k}\n")
            lines += [f"- {x['value']} ({', '.join(x['found_by'])})" for x in data[k]]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
