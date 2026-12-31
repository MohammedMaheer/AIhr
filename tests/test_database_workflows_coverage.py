"""Synthetic database workflows. Never construct a configured DatabaseManager."""

import json
import sqlite3
from contextlib import closing, contextmanager
from unittest.mock import Mock

import pytest
from psycopg2.extras import Json

from database import DatabaseManager


class MemoryCursor(sqlite3.Cursor):
    """Adapt only driver bindings for queries common to SQLite and Postgres."""

    def execute(self, sql, params=()):
        values = tuple(json.dumps(p.adapted) if isinstance(p, Json) else p for p in params)
        return super().execute(sql.replace("%s", "?"), values)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.delenv("SMARTHR_LOCAL_MODE", raising=False)
    monkeypatch.delenv("GCS_BUCKET_NAME", raising=False)
    monkeypatch.setattr(DatabaseManager, "_cache_table_ensured", False)
    manager = DatabaseManager.__new__(DatabaseManager)
    manager.pool = Mock()
    manager.ensure_integrations_tables = Mock()
    return manager


@pytest.fixture
def memory(db):
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row

        @contextmanager
        def get_cursor():
            with conn, closing(conn.cursor(factory=MemoryCursor)) as cursor:
                yield cursor, conn

        db.get_cursor = get_cursor
        db.ensure_cached_resume_analyses_table = Mock()
        yield conn


def test_cache_updates_only_the_matching_scope_and_job(db, memory):
    memory.execute("""
        CREATE TABLE cached_resume_analyses (
            id INTEGER PRIMARY KEY, file_path, jd_hash, jd_summary, company_id,
            gemini_analysis, match_score, source, created_at DEFAULT CURRENT_TIMESTAMP
        )
    """)
    path = "test/example.pdf"
    job = "a" * 64
    other_job = "b" * 64
    for tenant, key, score in [(None, job, 10), (7, job, 20), (8, job, 30),
                               (7, other_job, 40), (7, job, 50), (None, job, 60)]:
        assert db.save_cached_resume_analysis(
            path, key, {"score": score}, match_score=score, jd_summary=f"role {score}",
            company_id=tenant, source=f"batch-{score}",
        )

    assert memory.execute("SELECT count(*) FROM cached_resume_analyses").fetchone()[0] == 4
    for tenant, key, score in [(None, job, 60), (7, job, 50), (8, job, 30), (7, other_job, 40)]:
        row = db.get_cached_resume_analysis(path, key, tenant)
        assert row["company_id"] == tenant
        assert json.loads(row["gemini_analysis"]) == {"score": score}
        assert row["match_score"] == score
        assert row["jd_summary"] == f"role {score}"
        assert row["source"] == f"batch-{score}"
    assert db.get_cached_resume_analysis(path, job, 9) is None
    assert db.get_cached_resume_analysis(path, other_job) is None


def test_incomplete_cache_keys_and_empty_analysis_never_open_connection(db):
    assert db.get_cached_resume_analysis("", "job") is None
    assert db.get_cached_resume_analysis("example.pdf", None) is None
    assert not db.save_cached_resume_analysis("example.pdf", "job", {})
    db.pool.getconn.assert_not_called()


def test_cache_schema_retries_failed_transaction_then_stops(db):
    conn = db.pool.getconn.return_value
    cursor = conn.cursor.return_value
    cursor.execute.side_effect = RuntimeError("DDL unavailable")
    db.ensure_cached_resume_analyses_table()
    conn.rollback.assert_called_once()
    assert not DatabaseManager._cache_table_ensured

    cursor.execute.side_effect = None
    db.ensure_cached_resume_analyses_table()
    db.ensure_cached_resume_analyses_table()
    conn.commit.assert_called_once()
    assert db.pool.getconn.call_count == 2
    ddl = " ".join(" ".join(call.args[0].split()) for call in cursor.execute.call_args_list)
    assert "(company_id, file_path, jd_hash) WHERE company_id IS NOT NULL" in ddl
    assert "(file_path, jd_hash) WHERE company_id IS NULL" in ddl


def test_cache_read_and_insert_failure_are_nonfatal_and_skip_profile(db, caplog):
    db.ensure_cached_resume_analyses_table = Mock()
    db.update_resume_search_profile_from_analysis = Mock()
    conn = db.pool.getconn.return_value
    cursor = conn.cursor.return_value
    cursor.rowcount = 0
    cursor.execute.side_effect = [RuntimeError("read failed"), None, RuntimeError("insert failed")]
    assert db.get_cached_resume_analysis("example.pdf", "job", 7) is None
    assert not db.save_cached_resume_analysis("example.pdf", "job", {"score": 70}, company_id=7)
    assert "read failed" in caplog.text and "insert failed" in caplog.text
    assert conn.rollback.call_count == 2
    conn.commit.assert_not_called()
    db.update_resume_search_profile_from_analysis.assert_not_called()


def test_saved_scorecard_refreshes_local_profile_in_tenant_bucket(db, monkeypatch):
    monkeypatch.setenv("SMARTHR_LOCAL_MODE", "true")
    monkeypatch.setenv("GCS_BUCKET_NAME", "default-test")
    db.get_company_by_id = Mock(return_value={"gcs_bucket_name": "tenant-test"})
    db.ensure_cached_resume_analyses_table = Mock()
    conn = db.pool.getconn.return_value
    cache, profile = Mock(rowcount=1), Mock(rowcount=1)
    conn.cursor.side_effect = [cache, profile]
    profile.fetchone.return_value = {"table_name": "resume_embeddings"}
    analysis = {"hr_scorecard": {
        "candidate_overview": {"location": "Dubai", "skills": ["Python", "SQL"]},
        "detailed_analysis": {"languages": ["English"]},
    }}
    assert db.save_cached_resume_analysis(
        "/test/example.pdf", "job", analysis, company_id=7, source="scorecard"
    )
    db.get_company_by_id.assert_called_once_with(7)
    sql, values = profile.execute.call_args.args
    assert "company_id IS NOT DISTINCT FROM %s" in sql
    assert "storage_bucket = %s" in sql
    assert values == (
        None, "dubai", ["english"], ["english"], ["python", "sql"], ["python", "sql"],
        "cache:scorecard", "test/example.pdf", 7, "tenant-test",
    )
    assert conn.commit.call_count == 2


def test_profile_missing_bucket_or_table_never_writes(db, monkeypatch):
    monkeypatch.setenv("SMARTHR_LOCAL_MODE", "1")
    assert not db.update_resume_search_profile_from_analysis("example.pdf", {})
    db.pool.getconn.assert_not_called()
    monkeypatch.setenv("GCS_BUCKET_NAME", "default-test")
    cursor = db.pool.getconn.return_value.cursor.return_value
    cursor.fetchone.return_value = {"table_name": None}
    assert not db.update_resume_search_profile_from_analysis("example.pdf", {})
    cursor.execute.assert_called_once()
    assert "to_regclass" in cursor.execute.call_args.args[0]


def test_profile_failure_does_not_undo_committed_cache(db, monkeypatch):
    monkeypatch.setenv("SMARTHR_LOCAL_MODE", "yes")
    monkeypatch.setenv("GCS_BUCKET_NAME", "default-test")
    db.ensure_cached_resume_analyses_table = Mock()
    cache, profile = Mock(), Mock()
    db.pool.getconn.side_effect = [cache, profile]
    cache.cursor.return_value.rowcount = 1
    profile.cursor.return_value.execute.side_effect = RuntimeError("profile unavailable")
    assert db.save_cached_resume_analysis("example.pdf", "job", {"score": 70})
    cache.commit.assert_called_once()
    cache.rollback.assert_not_called()
    profile.rollback.assert_called_once()


@pytest.mark.parametrize("failure", [None, "sessions", "audit_logs"])
def test_retention_commits_each_prune_independently(db, failure):
    sessions, audit = Mock(), Mock()
    db.pool.getconn.side_effect = [sessions, audit]
    sessions.cursor.return_value.rowcount = 3
    audit.cursor.return_value.rowcount = 8
    expected = {"sessions": 3, "audit_logs": 8}
    if failure:
        failed = sessions if failure == "sessions" else audit
        failed.cursor.return_value.execute.side_effect = RuntimeError("unavailable")
        expected[failure] = 0

    assert db.cleanup_stale_data(audit_log_days=90, expired_session_grace_days=5) == expected
    for name, conn, predicate, days in [
        ("sessions", sessions, "user_sessions WHERE expires_at <", 5),
        ("audit_logs", audit, "audit_logs WHERE created_at <", 90),
    ]:
        sql, params = conn.cursor.return_value.execute.call_args.args
        assert predicate in sql
        assert params == (days,)
        assert conn.commit.call_count == int(name != failure)
        assert conn.rollback.call_count == int(name == failure)
        db.pool.putconn.assert_any_call(conn)


def test_template_visibility_and_mutations_are_scoped_to_owner(db, memory):
    memory.executescript("""
        CREATE TABLE email_templates (
            id INTEGER PRIMARY KEY, company_id, kind, name, subject, body,
            is_default, created_by, created_at, updated_at
        );
        CREATE UNIQUE INDEX template_key
            ON email_templates (COALESCE(company_id, 0), kind, name);
    """)
    shared = db.upsert_email_template(None, "invite", "Base", "Shared", "Default")
    owned = db.upsert_email_template(7, "invite", "Base", "Local", "Text", created_by=4)
    preferred = db.upsert_email_template(7, "reply", "Reply", "Hi", "Body", is_default=True)
    assert db.upsert_email_template(7, "invite", "Base", "Retry", "Other") == owned
    assert [r["id"] for r in db.list_email_templates(7)] == [preferred, owned]
    assert [r["id"] for r in db.list_email_templates(7, "invite")] == [owned]
    assert [r["id"] for r in db.list_email_templates(None)] == [shared]
    assert db.get_email_template(shared, 7) is None
    assert db.get_email_template(shared, 7, allow_shared=True)["subject"] == "Shared"

    for template, outsider in [(shared, 7), (owned, 8), (owned, None)]:
        assert db.upsert_email_template(
            outsider, "invite", "Base", "Blocked", "Edit", template_id=template
        ) is None
        assert not db.delete_email_template(template, outsider)
    assert db.get_email_template(owned, 7)["subject"] == "Local"
    assert db.upsert_email_template(
        7, "invite", "Base", "Updated", "Revised", template_id=owned
    ) == owned
    row = db.get_email_template(owned, 7)
    assert (row["subject"], row["body"], row["created_by"]) == ("Updated", "Revised", 4)
    assert db.delete_email_template(owned, 7)
    assert db.list_email_templates(7, "invite") == []
    assert db.get_email_template(shared, None)["subject"] == "Shared"


def test_interview_calendar_filters_and_chronological_order(db, memory):
    memory.executescript("""
        CREATE TABLE scheduled_interviews (
            id INTEGER PRIMARY KEY, created_by, company_id, interview_date, interview_time
        );
        INSERT INTO scheduled_interviews VALUES
            (1, 4, 7, '2000-01-01', '09:00'),
            (2, 4, 7, '2099-01-01', '10:00'),
            (3, 4, 7, CURRENT_DATE, '16:00'),
            (4, 4, 7, CURRENT_DATE, '12:00'),
            (5, 4, 8, CURRENT_DATE, '11:00'),
            (6, 5, 7, CURRENT_DATE, '13:00');
    """)

    def ids(**filters):
        return [r["id"] for r in db.get_scheduled_interviews(**filters)]

    assert ids(user_id=4, company_id=7) == [4, 3, 2]
    assert ids(company_id=7, include_past=True) == [1, 4, 6, 3, 2]
    assert ids(user_id=4) == [5, 4, 3, 2]
    assert ids(include_past=True) == [1, 5, 4, 6, 3, 2]


@pytest.mark.parametrize("field, message, params", [
    ("search_result_id", "Candidate record", (21, 7, 7)),
    ("job_application_id", "Application", (21, 7)),
])
def test_invalid_booking_reference_rolls_back_before_insert(db, field, message, params):
    db.log_audit = Mock()
    conn = db.pool.getconn.return_value
    cursor = conn.cursor.return_value
    cursor.fetchone.return_value = None
    with pytest.raises(ValueError, match=message + " is outside the workspace"):
        db.schedule_interview({"company_id": 7, field: 21})
    cursor.execute.assert_called_once()
    sql, bindings = cursor.execute.call_args.args
    assert "FOR UPDATE" in sql and "company_id" in sql
    assert bindings == params
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()
    db.log_audit.assert_not_called()


def test_booking_survives_audit_outage_after_application_lock(db, caplog):
    conn = db.pool.getconn.return_value
    cursor = conn.cursor.return_value
    cursor.fetchone.side_effect = [{"id": 21}, {"id": 34}]
    db.log_audit = Mock(side_effect=RuntimeError("audit unavailable"))
    booking = {
        "job_application_id": 21, "candidate_name": "Test Applicant",
        "candidate_email": "test@example.invalid", "interview_type": "screen",
        "interview_date": "2099-01-01", "interview_time": "12:00", "duration": "45",
        "location": "Room A", "interviewer": "Test User", "notes": "",
        "created_by": "4", "company_id": 7,
    }
    assert db.schedule_interview(booking) == 34
    lock, insert = cursor.execute.call_args_list
    assert "status NOT IN ('erased','processing')" in lock.args[0]
    assert lock.args[1] == (21, 7)
    assert insert.args[1][5] == 45
    assert insert.args[1][-1] == 21
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()
    db.log_audit.assert_called_once_with(
        4, 7, "SCHEDULE_INTERVIEW", "scheduled_interviews", 34, None, booking
    )
    assert "Interview audit write unavailable" in caplog.text


def test_upload_lookup_and_legacy_search_ownership_do_not_cross_companies(db, memory):
    memory.executescript("""
        CREATE TABLE tenant_companies (id, gcs_bucket_name);
        CREATE TABLE users (id, full_name);
        CREATE TABLE resume_uploads (
            id INTEGER PRIMARY KEY, file_name, file_path, file_size, mime_type,
            uploaded_by_user_id, company_id, upload_timestamp
        );
        CREATE TABLE search_history (id, company_id);
        CREATE TABLE search_results (search_id, file_path);
        INSERT INTO tenant_companies VALUES (7, 'test-seven'), (8, 'test-eight');
        INSERT INTO users VALUES (4, 'Test User'), (5, 'Other User');
        INSERT INTO search_history VALUES (9, 8);
        INSERT INTO search_results VALUES (9, 'legacy.pdf');
    """)
    path = "gs://test-seven/test/example.pdf"
    first = db.track_resume_upload("example.pdf", path, 22, "application/pdf", 4, 7)
    db.track_resume_upload("other.pdf", "other.pdf", 24, "application/pdf", 5, 8)
    assert db.get_resume_upload_id(7, path) == first
    assert db.get_resume_upload_id(8, path) is None
    assert [r["id"] for r in db.get_user_uploads(4)] == [first]
    assert [(r["id"], r["uploaded_by_name"]) for r in db.get_company_uploads(7)] == [
        (first, "Test User")
    ]
    assert db.resume_belongs_to_company("test/example.pdf", 7)
    assert not db.resume_belongs_to_company("test/example.pdf", 8)
    assert db.resume_belongs_to_company("legacy.pdf", 8)
    assert not db.resume_belongs_to_company("legacy.pdf", 7)
