CREATE TABLE IF NOT EXISTS interview_booking_links (
    application_id BIGINT PRIMARY KEY REFERENCES job_applications(id) ON DELETE CASCADE,
    application_version INTEGER NOT NULL,
    company_id BIGINT NOT NULL,
    organizer_id BIGINT NOT NULL,
    account_id TEXT NOT NULL,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    zone TEXT NOT NULL CHECK (zone IN ('Asia/Dubai','Asia/Riyadh')),
    slot TIMESTAMPTZ,
    interview_id BIGINT,
    UNIQUE (account_id, slot)
);

ALTER TABLE interview_booking_links
    ADD COLUMN IF NOT EXISTS code_digest TEXT,
    ADD COLUMN IF NOT EXISTS code_sent_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS code_count INTEGER NOT NULL DEFAULT 0;
