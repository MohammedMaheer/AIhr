# Recruiter pilot acceptance: December 8, 2026

**Recommendation:** Ready for a small recruiter pilot with individual accounts. This is a scoped production workflow check, not an end-to-end disaster recovery, high-load, or model-accuracy certification.

| Workflow | Result |
| --- | --- |
| Outlook catch-up | The authorized HR mailbox was read through December 8, 2026, 2:21 p.m. IST, from the November 20 checkpoint with a one-day overlap. Of 403 supported attachments, 306 new CVs were imported, 81 duplicates were skipped, and 16 ambiguous or low-confidence files were held for review without deletion. No attachment downloads failed. |
| Search index | All 306 originals, extracted text, vectors, receipt dates, workspace scope and email context were verified. 255 of those CVs have at least one recognized tag. The mailbox folder now has 4,379 searchable documents. Forty scoped retrieval checks covered 20 dates and cross-workspace exclusion. |
| Real CV searches | The deployed local search route returned ten recent CVs for a broad request. Software, data and infrastructure criteria returned 6, 6 and 3 exact results respectively, with the requested skill and location present in the document text. An impossible skills/experience case and a future date returned no results. The strict searches reported their shortfalls rather than padding to ten. |
| Shortlisting | A temporary pilot search result pointing to a real, newly imported CV was shortlisted, reloaded, and unshortlisted, then the temporary report was removed. No active hiring decision or real candidate notification was changed. |
| Interview invitation | One fictional branded email was accepted by Microsoft and independently found in the approved recipient's Gmail Inbox. The received message contained the test disclaimer and company logo markup. The local test interview was cancelled with an audit record. No external calendar event or real candidate mail was created. |

## Issue fixed and deployed

The app offered shared email templates in the picker but rejected their explicit IDs for workspace users when sending a candidate email or scheduling an interview. Those two send paths now accept shared templates; other workspaces' templates are still unavailable, and workspace users still cannot modify or delete a shared template. The regression is covered against PostgreSQL and through both API routes.

The staged source passed 1,327 Python tests and five subtests. The production patch was applied to the previously deployed image, with no production schema change. The logo, ranking, and desktop offload setting stayed unchanged. No paid AI calls were made; the search checks used the local index and did not retest paid scorecard inference. The mailbox run is a catch-up, not a new recurring import.
