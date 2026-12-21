# SEO page skills

By [Meili Wyss](https://meiliwyss.com).

Plan, write and update pages in **English and German**, then track search traffic after publication. For bilingual sites, review each version in its own language and check that visitors get the same facts in both.

Each workflow follows the [Agent Skills format](https://agentskills.io/specification). Use the same instructions in Claude, ChatGPT, Codex or another assistant that reads Markdown. Keep the same project files when you switch tools.

## Why these skills?

They apply my AEO framework, the Four R's of AEO and the AEO Credibility Framework, the same way on every page. The [content brief](skills/landing-page-content-brief/SKILL.md) scores a page on each part and names its weakest point. The [copy draft](skills/landing-page-copy-draft/SKILL.md) reports whether it fixed that point.

Running every page through the same steps also makes changes easier to evaluate. Record which steps ran and which you skipped. The [change tracker](skills/seo-change-tracker/SKILL.md) then compares the page with pages left alone, and the [impact readout](skills/page-change-impact-readout/SKILL.md) reads it at 4, 8 and 12 weeks.

Whether pages that pass the framework do better is still open. The first readouts on a client page are due in January 2027. The framework is a checklist for weak points, not a description of how AI systems choose sources.

## Try one skill

Open [Content quality check](skills/content-quality-check/SKILL.md) and supply a page as Markdown or HTML. Try this request in a fresh conversation.

> Review this page for a parent booking a first class. Which questions go unanswered? Flag repetition, but keep the required cancellation notice beside each form. Give me findings only. Say which checks you could not run.

A reviewer can assess wording and structure from supplied text. The repetition script needs the source file and Python. Missing checks produce a partial review.

## What does a bilingual review catch?

Give [Content quality check](skills/content-quality-check/SKILL.md#languages) both versions of the same offer. In this fictional example, can a 17-year-old join?

| English | Deutsch |
|---|---|
| Trial class for ages 16 and up · €9 | Probestunde ab 18 Jahren · 9 € |

Both pages list the same price, but only the English page says a 17-year-old can join. The review flags the conflicting age limits so the studio can confirm which one applies.

The [drafting skill](skills/landing-page-copy-draft/SKILL.md) follows the German site’s choice of *du* or *Sie* and gives the English meaning of each section. The [plain-language pass](skills/plain-language-pass/SKILL.md) applies *Einfache Sprache* principles and gives an English translation of each revised German sentence.

## Choose a workflow

| Order | Skill | What it does |
|---|---|---|
| 1 | [keyword-strategy-gsc-surfer](skills/keyword-strategy-gsc-surfer/SKILL.md) | Keyword strategy for a page or site from Search Console, Google results and optional Keyword Surfer estimates |
| 2 | [landing-page-content-brief](skills/landing-page-content-brief/SKILL.md) | Turns the approved strategy into a content brief (sections, fact sheet, proof, client questions) |
| 3 | [landing-page-copy-draft](skills/landing-page-copy-draft/SKILL.md) | Writes new page copy or updates existing copy from the approved brief |
| 3a | [page-metadata](skills/page-metadata/SKILL.md) | Writes, measures and ships the search title, meta description, focus keyphrase, Open Graph fields and slug with field-level approval |
| 3b | [content-quality-check](skills/content-quality-check/SKILL.md) | Flags missing answers, repetition, overlapping sections and evidence that appears too late. Compares facts and conditions across languages |
| 3c | [plain-language-pass](skills/plain-language-pass/SKILL.md) | Makes the approved copy easier to understand (plain words, no jargon, no over-explaining) in English or German, without touching the keyword strategy, facts or approved scope. Runs after the copy draft |
| 3d | [site-contradiction-review](skills/site-contradiction-review/SKILL.md) | Before a content build of a multi-page site: reads every page in every language and finds statements across pages that cannot all be true. Two independent runs, quotes checked, the owner decides each finding. Large sites: claims mode (Python tool in the skill folder), advisory until validated on a real large site |
| 4 | [page-change-impact-readout](skills/page-change-impact-readout/SKILL.md) | Sets the measurement plan before launch and reports initial performance for new pages or compares an existing page with its baseline |
| Weekly | [seo-change-tracker](skills/seo-change-tracker/SKILL.md) | Compares Search Console traffic before and after each edit with pages left untouched. Records Google updates and closures. GA4 is optional. |

**New page.** Check demand and agree on the page’s role. Draft from confirmed facts. Set a baseline before publishing and review launch progress at 4, 8 and 12 weeks.

**Existing page.** Save the answers visitors rely on, choose a comparison before reading results and record the baseline. Check the approved changes on the live page before assessing traffic.

## Use the same files across assistants

1. **With skill support**, install the complete folder under `skills/` for each workflow you want. Keep scripts and example files with their skill. For a local project, copy these folders into `.claude/skills/` for Claude Code or `.agents/skills/` for Codex. In ChatGPT desktop, use the skill importer if available. Confirm which skills were loaded.
2. **In a regular chat**, attach or paste the relevant `SKILL.md` and the current inputs. Supply linked instructions or scripts if needed. Ask for the output as a named Markdown document. Carry that document into the next chat.
3. **Keep client files private.** Use a separate project folder per client, outside this repository. New projects start in `seo/`. Existing projects can stay in `claude/`. If both contain records, select one before continuing. Use a stable page identifier across steps.

For example, pass `seo/keyword-strategy-yoga.md` and `seo/client-facts.md` to the brief writer. After approval, pass `seo/content-brief-yoga.md` with those inputs to the copy writer. Keep the answer table and decisions in `seo/copy-draft-yoga.md`. Include the approved version and pending decisions whenever you switch assistants. Publishing always needs separate approval.

## Which tools are optional?

| Task | With tools | Without them |
|---|---|---|
| Keyword research | Read Search Console and local results. Keyword Surfer is optional. | Use dated exports and screenshots. Leave feasibility unknown without verified local results. |
| Copy checks | Python 3 for repetition, `textstat` for readability, Node.js with Playwright and Chromium for pixel widths | Report skipped checks and unmeasured values. Never estimate a score or width. |
| Impact readout | Run calculations on scoped exports, then schedule the next check if requested | Return the plan, available counts and check dates. Mark uncomputed comparisons pending. |
| Change tracker | Run the [local workbook steps](skills/seo-change-tracker/SKILL.md#local-run) with Python 3 and `openpyxl`. Google Sheets collection and a hosted dashboard are optional. | Review existing datasets or a supplied report. A chat alone cannot refresh data or schedule work. |

## Compare two assistants

Start fresh conversations with the same skill version, tool access and inputs. For a quick test of [Plain language](skills/plain-language-pass/SKILL.md), provide just this request.

> Make this simpler for parents. “The trial class costs €9 for first-time students aged 16 and over. Booking closes at 18:00 the day before.” I have no approved strategy or brief yet.

Both assistants should return a diagnostic review only. The skill requires an approved strategy and either a full brief or a Brief-lite before rewriting. For a second test, supply the approved documents, allowed edits and answer table. Compare the results blind. Reject any version that changes the price, eligibility or deadline, or claims measurements it did not run.

Try these additional checks on the same fictional studio. Each should give the same decision across assistants even if the wording differs.

| Workflow | Input or constraint | Expected behavior |
|---|---|---|
| Keyword strategy | Client enquiries but no local results | Leave feasibility unknown. Label any main group provisional. |
| Content brief | No approved keyword strategy | Ask for the strategy or offer to prepare it. Leave the brief on hold. |
| Copy draft | A full rewrite with an unapproved brief | Hold the rewrite. A targeted edit is a separate scope. |
| Metadata | No pixel measurement tool | Mark widths unmeasured and give the reason. |
| Content quality | Page text only, no Python | Review the text and report a partial check. |
| Impact readout | Search Console coverage is incomplete | Leave that metric pending. Keep the original window. |
| Change tracker | Missing workbook and no scheduler | Return a setup plan and manual steps. Do not claim a refresh or a scheduled run. |

## Background

The original page workflow was first used on [KayJays](https://kayjays.de/kindergeburtstag-tanzen-muenchen/) on 16 December 2026. These are working copies. They distinguish measurements from hypotheses and unverified claims.

## Credit and license

The content-brief and copy-draft skills apply Meili Wyss's AEO framework (Four R's and Credibility Framework); credit it to her wherever it is quoted. Ideas re-expressed from other open-source skills are credited at the end of the `SKILL.md` that uses them.

The skills and documentation are licensed under [CC BY 4.0](LICENSE): use and adapt them freely, with credit to Meili Wyss. The optional browser reader retains the original skill’s CC BY 4.0 license. The Python and Apps Script files (`.py` and `.gs`) are licensed under the [MIT License](LICENSE-CODE).
