# claims-review: claims mode of site-contradiction-review

For sites too big for one careful read. A script sorts; models extract claims and judge.
The rules (when to use it, two judge runs, the ledger, why it is advisory for now) are in `../SKILL.md`;
this file only lists commands. Every run judges every group; only extraction of unchanged pages is reused.

    cd skills/site-contradiction-review/claims-review
    pip install -r requirements.txt
    D=site.db
    python -m claims_review.cli $D import EXPORT.md         # stops on bad headers, duplicate or empty pages
    python -m claims_review.cli $D chunk
    python -m claims_review.cli $D extract-jobs JOBS/       # a model reads each job with claims_review/prompts/extract.md
    python -m claims_review.cli $D extract-check JOBS/      # until "complete": true
    python -m claims_review.cli $D extract-load JOBS/       # reports none_found, thin_pages, pages_without_claims
    python -m claims_review.cli $D extract-retry PAGE JOBS2/  # a weak page: extract it again, check and load JOBS2/
    python -m claims_review.cli $D canon
    python -m claims_review.cli $D group                    # values, topic, translation, label, arithmetic, exceptions, entity
    python -m claims_review.cli $D judge-input JUDGE/       # new folder; groups-NNN.md, manifest.json, one input token
    #   two fresh judges, each answers every groups-NNN.md as groups-NNN.json in its own folder (prompts/judge.md),
    #   copying the input token; answers to an older judge input are refused
    python -m claims_review.cli $D merge OUT.json --input JUDGE/ RUN1/ RUN2/
    python -m claims_review.cli $D resolve-input OUT.json CONTEXT.md     # items in to_resolve, prompts/resolve.md
    python -m claims_review.cli $D apply-resolved OUT.json RESOLVED.json
    python -m claims_review.cli $D verify OUT.json
    python -m claims_review.cli $D stats                    # size and a rough token and cost estimate

`crawl --sitemap URL` reads a public site for trying the tool (same host, robots.txt, at least one second
between pages); a crawl is not a review export.

The result is advisory (`"complete": false`, `"advisory": true`): never record it as a site review.
Topic grouping stops above 8,000 subjects (memory): review a bigger site in sections.

A command that fails prints `{"error": ...}` and exits with code 2 without changing the review files.
Job and answer files carry the page version in their name: an answer written for an older page text never loads.

Libraries: rapidfuzz (MIT), scikit-learn (BSD-3), lxml (BSD), optional trafilatura (Apache-2.0).

## Known limits (21.12.2026)

Raised by the two blind reviews of this version and not fixed in it; each is a reason the mode stays advisory.

- Two runs that are not independent (one run copied with small edits) are not detected; the operator states independence.
- Resolver answers are not tied to one review; an answer file from another review is refused only by its ids.
- A crawl into a database that already holds an imported export replaces pages from the other source; use a new database per source.
- Extraction answers are tied to the page text, not to the chunk size or the prompt version.
- Deduplication ignores attribute, kind and section; two different conflicts that share a sentence can be merged into one finding.
- The context step can read the wrong occurrence of a sentence that appears twice on a page.
- Value normalisation can treat version numbers and mixed separators as the same number.
- The judge and resolver prompts carry a short form of the skill's evidence rules, not the full text.
- A failing command can leave a half-written output file; only the database is protected.
- Exceptions groups may be filled with restatements before the one claim that differs.
- Label dates are compared as text; spans count inclusively only; number-word spans and one-year ranges are not computed.
