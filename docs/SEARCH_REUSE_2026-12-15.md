# Reusing verified search preparation

The VPS now keeps successful preparation results in PostgreSQL for one hour, so a process restart does not discard the exact optimized query and keyword order. The cache is keyed by the exact job description, operation, prompt revision, provider/model and authorized workspace or administrator identity. Failed, empty and fallback preparations are not written to this cache. A cache problem falls back to ordinary preparation.

The app still queries the current index with the full tenant, folder, tag, and date constraints. It reuses only complete scorecards that match the existing document version, provider, model, dated prompt and ordered keyword signature. No models, prompts, scoring weights or rank rules changed.

## Same Ten-Candidate Search

Software Developer, SQL required, `Mailbox 2026`, `Software development`, Outlook received December 9–10, 2026. The original live run returned ten verified exact matches in 35.36 seconds using 85,764 provider tokens.

- Before deployment, a disposable database copy used two preparation calls (1,090 tokens). Two separate candidate processes then returned ten verified matches and unchanged scores in the same order with zero provider calls. The measured application paths took 0.26 and 0.30 seconds, excluding process/model startup. Empty folder, excluded tag and out-of-range date controls all passed without provider calls.
- The live rollout passed health and existing data checks. The live preflight used two preparation calls (1,117 tokens). Its new rewrite differed from the original, so the test stopped before any candidate rescoring. The replay then used the original optimized query retained with the scorecards and verified the full input signature of all ten before reusing them. The live queue returned the same ten verified candidates and scores in 1.60 seconds on the first attempt, with zero provider tokens for the queued search. No candidate outreach was performed, and the temporary report was removed.
- 1,331 tests and five subtests passed. This is a repeat-search improvement; a new job description or changed CV may still require normal paid assessment. The rollout added only the cache table and kept the previous image available for rollback.
