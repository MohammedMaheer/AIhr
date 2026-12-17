# Search recovery: December 15, 2026

## What happened

The newest regular search was a candidate name lookup with no folder or metadata filters. It failed during paid keyword preparation, before retrieval. The Uvicorn parent replaced a child on each of the three attempts, approximately seven seconds into each attempt, and the job was marked failed after 363 seconds. The application container did not restart or report a cgroup OOM kill. This is evidence of process loss; it does not prove what prevented the child from answering the supervisor. A small synthetic DeepSeek probe succeeded from the VPS. An exact first-line match was present in the production index.

The last 20 regular search IDs contained that failure and 19 earlier completed searches with metadata filters: eight returned zero, six returned some but fewer than requested, and five filled the request. The newest 20 queue entries overall included prior controlled tests, including intentionally nonexistent scopes and strict mismatch cases. These counts are not an unfiltered measure of search quality.

## Changes

- The VPS queue uses one warm application process by default, without Uvicorn request-count recycling. It loads the cached embedding model offline. DeepSeek client warmup prepares the transport only; it does not send an inference request.
- Job ownership recovers sooner after process loss. The local search execution window is four minutes; DeepSeek has a 40-second request timeout and a 15-second admission wait. If every assessment fails, the job reports a provider/assessment problem instead of a false empty result or repeating paid calls automatically.
- Exact candidate names can be found from the CV heading without inference; use `name: First Last` for explicit name-only lookup. Tenant, folder, tag and date restrictions still apply, and no AI score is presented for a name lookup. The normal job criteria and scoring are unchanged.

## Verified live

- Reran the failed name search: one exact CV result in 3.11 seconds, first attempt, zero provider calls. The successful report was retained.
- Reran a known scoped role with a one-candidate limit: one verified scorecard in 13.25 seconds, first attempt, four successful provider calls. Removed the temporary test report.
- Local retrieval under the same folder, tag and received-date filters returned ten exact candidates. An empty-folder control stayed empty. These two checks made no provider calls; they do not represent a timed ten-scorecard run.
- 1,329 tests and five subtests passed. The deployed patch did not change the logo, ranking code, existing business data, or schema. Deployment checks found no AI health calls, and the previous image was retained for rollback.
