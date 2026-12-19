# SEO page skills

By [Meili Wyss](https://meiliwyss.com).

Eight Claude skills: four for **creating a new SEO page or improving an existing one**, from keyword research and content planning to approved copy and post-launch measurement, one for **page metadata** (search title, meta description, focus keyphrase, Open Graph fields and slug), one **content quality check** (repetition and structure across a page), one for **plain language** (making approved copy easier to understand in English or German), and a change tracker for the whole site.

The [SEO change tracker](skills/seo-change-tracker/SKILL.md) maps weekly Search Console traffic by page against a log of site changes. It includes a fictional example configuration, a Google Sheets Apps Script, a Python refresh script, and a comparison script that sets each change against the pages nobody edited. GA4 is optional.

| Order | Skill | What it does |
|---|---|---|
| 1 | `keyword-strategy-gsc-surfer` | Keyword strategy for a page or site from Search Console, Google results and Keyword Surfer |
| 2 | `landing-page-content-brief` | Turns the approved strategy into a content brief (sections, fact sheet, proof, client questions) |
| 3 | `landing-page-copy-draft` | Writes new page copy or updates existing copy from the approved brief |
| 3a | `page-metadata` | Writes, measures and ships the search title, meta description, focus keyphrase, Open Graph fields and slug; called by the brief and the copy draft, or run alone for a metadata-only change or audit |
| 3b | `content-quality-check` | Checks the whole page for missing answers, the same idea told more than once, sections doing the same job and late proof; reports findings for approval, with a repetition script; runs after the copy draft |
| 3c | `plain-language-pass` | Makes the approved copy easier to understand (plain words, no jargon, no over-explaining) in English or German, without touching the keyword strategy, facts or approved scope; runs after the copy draft |
| 4 | `page-change-impact-readout` | Sets the measurement plan before launch and reports initial performance for new pages or compares an existing page with its baseline |

**New page.** Validate demand and the page's role, build the brief from confirmed client facts, write the page, then verify and measure the launch at 4, 8 and 12 weeks.

**Existing page.** Record the live answers and baseline, make the approved edits, then measure what changed against a suitable comparison when available.

First used on kayjays.de `/kindergeburtstag-tanzen-muenchen/` (16.12.2026).

## How it is meant to be used

- Each skill is `skills/<name>/SKILL.md`. Install the folders as Claude skills. Run the four page skills in order; each one reads the previous one's output from a `claude/` folder in the project. The change tracker runs on its own, weekly, for the whole site.
- The skills are written for one operator and name her ("Meili approves the draft"). Read that as the person who runs the skill, or replace the name.
- Every step ends in a document the operator approves. Copy goes onto a site only after a separate ruling.
- `keyword-strategy-gsc-surfer` needs Search Console access, Chrome with the Keyword Surfer extension, and Claude in Chrome. It includes a script that reads Google results pages in that browser. Google's spam policies prohibit automated queries, so the skill caps the script at 8 searches per strategy, and it can be skipped.

## Status

Working copies, first written in December 2026. The skills label what is measured, what is a hypothesis and what is unverified, and none of them promises a ranking or an AI citation. This repository holds the published copies; the working versions live in a Claude account and may be ahead.

## Credit and license

The content-brief and copy-draft skills apply Meili Wyss's AEO framework (Four R's and Credibility Framework); credit it to her wherever it is quoted. Ideas re-expressed from other open-source skills are credited at the end of the `SKILL.md` that uses them.

The skills and documentation are licensed under [CC BY 4.0](LICENSE): use and adapt them freely, with credit to Meili Wyss. The scripts (`.py` and `.gs` files) are licensed under the [MIT License](LICENSE-CODE).
