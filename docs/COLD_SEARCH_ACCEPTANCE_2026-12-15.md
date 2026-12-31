# First-time AI search optimization

For strict local DeepSeek searches, the worker can now stop after the full-CV assessment if an explicit location, experience, or language requirement was not met. It uses the existing criteria evaluator, and those fields cannot be changed by the keyword pass. A skill-only miss cannot take the shortcut: keyword assessment might supply additional valid evidence. Candidates who can qualify still receive the full, unchanged assessment and keyword prompts. The score weights, candidate ordering rules, and authorized folder, tag, and date retrieval are unchanged.

## Acceptance

The new role was Backend Developer, 1–20 years of experience, SQL required. The scope was `Mailbox 2026`, the `Software development` tag, and the December 9–10 received dates within the 104-CV import. Twelve CVs met the metadata scope. The full paid baseline ran in a disposable database copy, returned ten candidates in 35.50 seconds, and used 99,752 tokens.

The same captured model responses were then replayed against both code paths, with the same limited provider slots and recorded response delays scaled to keep the test short. All ten candidate identities, scores, ordering, and complete scorecards were identical. The optimized version omitted two keyword calls, reducing usage from 26 calls and 99,752 tokens to 24 calls and 97,225 tokens. Controlled timing fell from 9.39 to 8.74 seconds. The folder, tag, and date controls returned zero candidates without provider calls. The 35.50-second baseline is a live-provider measurement; the 6.9% improvement is a controlled replay result, not a live latency guarantee.

All 1,337 Python tests and five subtests passed. After the replay gate passed, the VPS patch was enabled with `SMARTHR_EARLY_CRITERIA_REJECTION=1`. The deployment verified the existing data and index, logo, static assets, and provider usage ledger were unchanged. The switch can be rolled back independently. The shortcut does not save calls when no candidate is eliminated by a fixed requirement. No work was done to shorten the scoring prompt, switch providers, or relax matching rules.
