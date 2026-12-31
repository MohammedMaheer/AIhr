# Scheduled Outlook intake

The VPS runs a systemd oneshot independently of the web application. An hourly persistent timer checks a private UTC checkpoint; no Graph or model work starts until 72 hours have elapsed. Each run scans from the last successful cutoff minus one day through the current hour (exclusive). After extended downtime, it catches up in windows of at most seven new days per tick. A failed run leaves the old cutoff in place for retry at the next tick. A process lock prevents overlapping runs.

## Host setup

- Requires Linux, systemd, Docker, Python 3.11+, the running SmartHR container, its cached MiniLM model, and the approved offline recovery image with PDFium, qpdf, Tesseract, Word conversion and the matching model runtime. Keep this image out of unused-image cleanup. No GPU or paid AI credentials are needed for embedding.
- Install these three scripts and matching copies of services/resume_filters.py and services/recovery_quality.py together in /opt/smarthr/mailbox. Keep the directory root-owned, and scripts readable by the isolated worker UID 999. Do not mount the Docker socket inside a worker.
- Provision /var/lib/smarthr-mailbox as root only (0700). The private config.json contains the approved company and user IDs (company, user), delegated mailbox address (mailbox), storage bucket (bucket) and pinned offline image ID (worker_image). The checkpoint.json contains identity (the same four scope fields), until (the last independently verified exclusive UTC cutoff) and backlog (initially false). Never commit these files. Never derive the checkpoint from the newest CV.
- Run schedule.py --preview when due. This reads Outlook, may rotate the delegated token, processes files offline, validates database writes in a rolled-back transaction and mounts CV storage read-only. Database sequences can advance. It does not move the checkpoint. Review the counts before installing the service and timer under /etc/systemd/system, reloading systemd, starting the oneshot and enabling the timer.
- Check systemctl status smarthr-mailbox.timer and journalctl -u smarthr-mailbox.service. Review private receipt files and investigate if the cutoff is older than 74 hours. To pause future checks, disable and stop the timer; allow any active import to complete. Do not reset a checkpoint to skip a failure.

## Data handling

Only eligible PDF, DOC and DOCX attachments are imported. Sent, deleted, junk, drafts and outbox trees are excluded. The delegated mailbox, active account and workspace bucket must agree. CV text supplies embeddings, tags and profile fields. Cleaned email context is retained separately for retrieval, not as evidence of candidate skills. Files are placed in Mailbox YYYY using the received year in UTC.

The worker runs without a network and with CPU, memory and file limits. Invalid, ambiguous or low-confidence documents remain in Outlook; private receipts retain hashed attachment identities and reasons. Review holds are not automatically reprocessed outside the overlap. A review is not a deletion. Empty tag lists mean no supported tag was evidenced, not that indexing failed.

Upload, embedding, source evidence and audit rows commit together after verification. Originals are written without replacing existing files. A failed database commit may leave an unindexed original; the next run reuses identical bytes and rejects conflicting bytes. A retry after a successful commit deduplicates by original or normalized text. The service does not deduplicate people, erase older versions, send replies or contact candidates.

A run stops on provider errors, model failures, workspace changes, quota issues or unsafe resource limits. Inspect the last successful receipt and service logs before retrying. Do not delete genuine originals or remove an unreconciled batch to force completion.
