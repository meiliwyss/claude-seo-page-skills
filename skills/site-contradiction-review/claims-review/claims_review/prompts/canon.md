# Canonical names

Below is a list of `subject` names a script collected from many pages of one website, with how often
each appears and one example quote. Different pages name the same thing differently ("lumen site",
"lumen website", "website of the yoga studio").

Return JSON: {"map": [{"from": "<name as listed>", "to": "<canonical name>"}]} for every listed name.
- Map names that mean the SAME real thing to one canonical name (pick the clearest existing one).
- Do NOT merge different things that merely share words: "plugin version 1.11.21" and "plugin version 1.11.23"
  stay separate; "us blog" and "all blogs" stay separate (scope differs, and that difference
  may be exactly the contradiction someone needs to find).
- A name that has no synonym maps to itself.
