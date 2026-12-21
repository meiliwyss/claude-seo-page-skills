"""Claim extraction: write job files for subagents that read each chunk, check and load their answers."""
import json
import re
import unicodedata
from pathlib import Path

from . import db

PROMPTS = Path(__file__).parent / "prompts"
EXTRACT_MODEL = "claude-haiku-5-5"

CLAIM_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["figure", "date", "event", "status", "cause", "rule",
                                                        "absolute", "limit", "place", "offer", "name"]},
                    "subject": {"type": "string"},
                    "attribute": {"type": "string"},
                    "value": {"type": "string"},
                    "quote": {"type": "string"},
                    "qualifiers": {"type": "string"},
                    "section": {"type": "string"},
                },
                "required": ["kind", "subject", "attribute", "value", "quote", "qualifiers", "section"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["claims"],
    "additionalProperties": False,
}


def pending_chunks(con):
    return con.execute(
        "SELECT c.chunk, c.page, c.heading, c.text, c.page_hash, p.lang, p.url FROM chunks c JOIN pages p USING(page) "
        "WHERE c.extracted_hash IS NULL OR c.extracted_hash != c.page_hash ORDER BY c.page, c.n").fetchall()


def unchunked_pages(con) -> list:
    """Pages that have no chunk cut from their current text (chunk was skipped or interrupted)."""
    return [r["page"] for r in con.execute(
        "SELECT p.page FROM pages p WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.page=p.page AND c.page_hash=p.hash)")]


def retry_page(con, page, outdir) -> int:
    """Extract one page again: its chunks become pending and get new job files in a new folder."""
    if not con.execute("SELECT 1 FROM pages WHERE page=?", (page,)).fetchone():
        raise ValueError(f"no page {page}")
    if Path(outdir).exists() and any(Path(outdir).iterdir()):
        raise FileExistsError(f"{outdir} is not empty: use a new folder")
    con.execute("DELETE FROM claims WHERE page=?", (page,))
    con.execute("UPDATE chunks SET extracted_hash=NULL WHERE page=?", (page,))
    con.commit()
    return write_jobs(con, outdir)


def chunk_message(row) -> str:
    return (f"Page: {row['page']} (language: {row['lang'] or 'unknown'})\n"
            f"Section: {row['heading'] or '-'}\n\n<page_text>\n{row['text']}\n</page_text>")


def safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


def job_stem(chunk: str, page_hash: str) -> str:
    """File stem for one chunk's job and answer: bound to the page text it was cut from, so an answer
    written for an older version of the page never loads onto the new one."""
    return f"{safe(chunk)}.{page_hash[:12]}"


def job_names(con) -> dict:
    """stem -> (chunk, page_hash) for every current chunk. Two chunks with one stem stop the run."""
    names = {}
    for r in con.execute("SELECT chunk, page_hash FROM chunks"):
        stem = job_stem(r["chunk"], r["page_hash"])
        if stem in names:
            raise ValueError(f"two chunks share the file name {stem}: {names[stem][0]} and {r['chunk']}")
        names[stem] = (r["chunk"], r["page_hash"])
    return names


def write_jobs(con, outdir) -> int:
    """One text file per pending chunk, for agents that run the extraction prompt (prompts/extract.md).
    The answer goes next to it as <same name>.json."""
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    job_names(con)  # collision check before writing anything
    rows = pending_chunks(con)
    for r in rows:
        (out / (job_stem(r["chunk"], r["page_hash"]) + ".txt")).write_text(chunk_message(r), encoding="utf-8")
    return len(rows)


# ---------- normalising and loading ----------

QUOTE_MAP = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201c": '"', "\u201d": '"',
                           "\u201e": '"', "\u00ab": '"', "\u00bb": '"', "\u2013": "-", "\u2014": "-",
                           "\u2212": "-", "\u00a0": " ", "\u202f": " ", "\u2009": " ", "\u2026": "..."})


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").translate(QUOTE_MAP)
    return re.sub(r"\s+", " ", s).strip().lower()


NUM_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
NUM_WORDS.update({w: str(i) for i, w in enumerate(
    "null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf".split())})
NUM_WORDS.update({"ein": "1", "eine": "1", "a dozen": "12", "dutzend": "12"})


THOUSANDS = {"en": ",", "de": "."}   # the other sign is the decimal mark
def _grouped(sep: str) -> str:
    return r"(?<![\d.,])\d{1,3}(?:" + re.escape(sep) + r"\d{3})+(?![\d]|[.,]\d)"


def _numbers(s: str, lang: str) -> str:
    """Thousands separators go, decimal commas become points, but only where the page language says which
    sign is which. Versions (2.0.105) and unknown languages are left as written."""
    sep = THOUSANDS.get((lang or "")[:2].lower())
    if not sep:
        return s
    s = re.sub(_grouped(sep), lambda m: m.group(0).replace(sep, ""), s)
    if sep == ".":
        s = re.sub(r"(?<![\d.,])(\d+),(\d+)(?![\d]|[.,]\d)", r"\1.\2", s)   # 1,25 -> 1.25
    return s


def norm_value(v: str, lang: str = "") -> str:
    s = norm_text(v)
    s = _numbers(s, lang)
    s = re.sub(r"(?<=\d) (?=%)", "", s)                    # 91 % -> 91%
    for w, d in NUM_WORDS.items():
        s = re.sub(rf"\b{re.escape(w)}\b", d, s)
    s = re.sub(r"[\"'.]+$", "", s).strip()
    # currency written before or after, as a sign or a word: "€9", "9 €", "9 eur", "9 euros" -> "9 eur"
    s = re.sub(r"(?:€|\beur(?:o|os)?\b)\s*(\d[\d.,]*)", r"\1 eur", s)
    s = re.sub(r"(\d[\d.,]*)\s*(?:€|\beur(?:o|os)?\b)", r"\1 eur", s)
    s = re.sub(r"(?<![\d.,])(\d+)[.,]00(?= eur\b)", r"\1", s)   # 9,00 eur / 9.00 eur -> 9 eur (two decimals: never thousands)
    return s


EVIDENCE_MAP = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201c": '"', "\u201d": '"',
                              "\u201e": '"', "\u00ab": '"', "\u00bb": '"', "\u2013": "-", "\u2014": " - ",
                              "\u2010": "-", "\u2011": "-", "\u00a0": " ", "\u202f": " ", "\u2009": " ",
                              "\u2026": "...", "\u00ad": "", "\u200b": ""})
MARKUP_RE = re.compile(r"</?[a-zA-Z][^<>\n]*>|\*\*|__|`|\[([^\]\n]+)\]\([^)\n]*\)")


def norm_evidence(s: str) -> str:
    """For the quote check only: NFC, Markdown and HTML markup removed, quote marks, dashes, soft hyphens and
    spaces made equal. Case, signs, digits and units are kept exactly (10 MW is not 10 mW)."""
    s = unicodedata.normalize("NFC", s or "")
    s = MARKUP_RE.sub(lambda m: m.group(1) or "", s).translate(EVIDENCE_MAP)
    s = s.replace("\u2212", "-")
    return re.sub(r"[ \t]+", " ", s).strip()


def quote_in(quote: str, page_norm: str) -> bool:
    """A quote counts as found only inside one block (line) of the page, as whole words and whole numbers:
    "€9" is not in "€90", "15%" not in "-15%" or "- 15%", "328" not in "1,328" or "1 328", "opens at 9" not in
    "9:30", "groups of 8" not in "8-12", "15" not in "15%". 1 to 25 words, never empty. `page_norm` comes from
    norm_page."""
    q = norm_evidence(quote)
    if not q or len(q.split()) > 25:
        return False
    start = r"(?<![\w\-+])(?<!\d[.,:/])"
    if q[0].isdigit():
        start += r"(?<!\d )(?<![-+] )"
    pat = re.compile(start + re.escape(q) + r"(?![\w%])(?![.,:/\-]\d)")
    return any(pat.search(line) for line in page_norm.split("\n"))


def norm_page(text: str) -> str:
    """Page text for the quote check, line by line: each line is one block."""
    return "\n".join(norm_evidence(l) for l in (text or "").splitlines())


KINDS = set(CLAIM_SCHEMA["properties"]["claims"]["items"]["properties"]["kind"]["enum"])
FIELDS = CLAIM_SCHEMA["properties"]["claims"]["items"]["required"]


def bad_claims(claims) -> list:
    """Indexes of claims that miss a field, have a wrong type or an unknown kind."""
    out = []
    for i, c in enumerate(claims):
        if (not isinstance(c, dict) or any(not isinstance(c.get(f), str) for f in FIELDS) or c["kind"] not in KINDS
                or not all(c[f].strip() for f in ("subject", "attribute", "quote"))):
            out.append(i)
    return out


def load_claims(con, chunk, claims) -> int:
    row = con.execute("SELECT c.page, p.lang, p.text, c.page_hash FROM chunks c JOIN pages p USING(page) "
                      "WHERE c.chunk=?", (chunk,)).fetchone()
    if row is None:
        raise KeyError(chunk)
    page_norm = norm_page(row["text"])
    con.execute("DELETE FROM claims WHERE chunk=?", (chunk,))
    n = 0
    for c in claims:
        q = c.get("quote", "")
        found = int(quote_in(q, page_norm))
        con.execute(
            "INSERT INTO claims(chunk,page,lang,kind,subject,attribute,value,quote,qualifiers,section,"
            "subject_c,attribute_c,value_n,quote_found) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (chunk, row["page"], row["lang"], c.get("kind"), c.get("subject", "").strip().lower(),
             c.get("attribute", "").strip().lower(), c.get("value", ""), q, c.get("qualifiers", ""),
             c.get("section", ""), c.get("subject", "").strip().lower(),
             c.get("attribute", "").strip().lower(), norm_value(c.get("value", ""), row["lang"]), found))
        n += 1
    con.execute("UPDATE chunks SET extracted_hash=page_hash WHERE chunk=?", (chunk,))
    return n


def _read_answer(f: Path):
    """(claims, problem). An answer is {"claims": [...]} with at least one claim, or
    {"claims": [], "none_found": true} for a chunk that really states nothing checkable."""
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None, "not JSON"
    if not isinstance(data, dict) or not isinstance(data.get("claims"), list):
        return None, "no claims list"
    if not data["claims"] and data.get("none_found") is not True:
        return None, "empty without none_found"
    bad = bad_claims(data["claims"])
    if bad:
        return None, f"claims {bad[:5]} miss a field or have an unknown kind"
    return data["claims"], None


def check_dir(con, indir) -> dict:
    """Before loading: which pending chunks have a usable answer, which are missing, stale or bad."""
    names = job_names(con)
    pending = {job_stem(r["chunk"], r["page_hash"]) for r in pending_chunks(con)}
    stats = {"pending": len(pending), "ready": [], "missing": [], "bad": {}, "stale_or_unknown": []}
    files = {f.stem: f for f in Path(indir).glob("*.json")}
    for stem, f in files.items():
        if stem not in names:
            stats["stale_or_unknown"].append(f.name)   # an older page version, or a name typed by hand
            continue
        _, problem = _read_answer(f)
        if problem:
            stats["bad"][f.name] = problem
        elif stem in pending:
            stats["ready"].append(f.name)
    stats["missing"] = sorted(s + ".json" for s in pending if s not in files)
    stats["complete"] = not stats["missing"] and not stats["bad"]
    return stats


def load_dir(con, indir) -> dict:
    """Load <job name>.json answers written by outside agents. Only answers for the current page text load;
    bad, empty or stale answers are reported and leave their chunk pending."""
    names = job_names(con)
    stats = {"files": 0, "claims": 0, "bad": {}, "stale_or_unknown": []}
    for f in sorted(Path(indir).glob("*.json")):
        if f.stem not in names:
            stats["stale_or_unknown"].append(f.name)
            continue
        claims, problem = _read_answer(f)
        if problem:
            stats["bad"][f.name] = problem
            continue
        stats["claims"] += load_claims(con, names[f.stem][0], claims)
        stats["files"] += 1
    con.commit()
    stats["still_pending"] = len(pending_chunks(con))
    rows = con.execute("SELECT page, count(*) n, sum(quote_found) f FROM claims GROUP BY page").fetchall()
    have = {r["page"] for r in rows}
    stats["pages_without_claims"] = [r["page"] for r in con.execute("SELECT page FROM pages") if r["page"] not in have]
    stats["pages_below_95pct_quotes"] = {r["page"]: f"{r['f']}/{r['n']}" for r in rows if r["f"] < 0.95 * r["n"]}
    # answered "none_found", or fewer than 2 claims per 1,000 characters: a model may have skimmed
    thin = []
    for r in con.execute("SELECT p.page, length(p.text) n, (SELECT count(*) FROM claims c WHERE c.page=p.page) k FROM pages p"):
        if r["k"] < 2 * r["n"] / 1000:
            thin.append(r["page"])
    stats["thin_pages"] = thin
    return stats
