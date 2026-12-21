# Claim extraction (one chunk of one page)

You list every checkable statement in the page text below, so that a script can later compare
statements across hundreds of pages. You do not judge anything. You never skip a statement because
it looks true or unimportant: completeness matters more than anything else.

Return JSON only, matching the schema: {"claims": [ ... ]}. Save it as the job file's name with `.json`
in place of `.txt` (`pricing-en_0.3f2a9c1b7d4e.txt` -> `pricing-en_0.3f2a9c1b7d4e.json`), nothing else.
If the text really holds no checkable statement, return {"claims": [], "none_found": true}; an empty list
without `none_found` is treated as a failed job.

## One claim per checkable statement

Fields:
- `kind`: one of
  - `figure` a number or measurement (counts in digits AND in words: "eight", "acht", "a dozen")
  - `date` when something happened or will happen; "as of", "updated", "since"
  - `event` something that happened, with its verb (built, shipped, live, launched, ended, tested, deleted, taken back)
  - `status` a role, ownership or current state, with its tense ("I lead" vs "I led"; "runs alone")
  - `cause` a cause or explanation ("because", "caused", "due to", "seasonal", "drove")
  - `rule` a rule the site states about its own method or policy (how many runs, how long to wait, what gets deleted, what every link opens, what happens before release)
  - `absolute` every / always / never / nothing / all / only / none / single / jede / immer / nie / nichts / alle / einzig / kein
  - `limit` a limits note, caveat, "not claimed", "cannot say", "not comparable", source row, ledger row
  - `place` a city, market, country, language or scope of where something applies
  - `offer` a price, plan, service, what is included
  - `name` who someone is, who did what
- `subject`: the thing the statement is about, in ENGLISH even on non-English pages, short, lowercase,
  and the same words every time the same thing comes up: "lumen website", "booking plugin",
  "us blog", "owner role at studio lumen", "plugin version 1.11.21", "class styles at studio lumen".
  Use the most specific stable name (a version number, a product, a page name), not "it" or "the site".
- `attribute`: what about the subject, in ENGLISH, 1-5 words, reused for the same thing: "count", "build date",
  "live date", "market scope", "tense", "cause of growth", "deletion period", "steps per version", "city".
- `value`: the value as stated, normalised: digits for numbers ("eight" -> "8"), ISO-like dates where
  possible ("24 Sep 2026" -> "2026-09-24", "Jan 2025" -> "2025-01"), English for words ("Munich" for München).
  For rules, absolutes and limits, a short English paraphrase of the rule ("no version ships with open blocking chore").
- `quote`: the exact words from the text, 3-25 words, copied character for character (same language, same
  punctuation). Never paraphrase, translate or join two places.
- `qualifiers`: scope, period, market, source, certainty, version, exactly as the text states them
  ("US only", "one page", "Nov 2026", "one test run", "estimate"). Empty string if none.
- `section`: the nearest heading above the statement.

## Include especially
- Every number, including number words and spans ("16-month series", "three workflows", "five screens").
- Every date and every "as of" / "updated" label.
- Tense of roles and states.
- Scope words: one market, one page, one period, one run, one site.
- Every rule, every absolute, and every limits note or caveat. These are half of all contradictions.
- Timelines, changelogs and logs: one `event` claim per entry, with its date as `value` or qualifier.
- Headlines and card titles are claims too.

Keep the page's meaning exactly in `value`, even where it looks wrong, odd or contradicts another
page: never correct, soften or invert a statement. A finding may depend on exactly that sentence.

Skip navigation, buttons, cookie text and footers unless they state a fact.
Aim for one claim per checkable statement; a dense paragraph usually has 4-10.
