import datetime as dt
import json
from unittest.mock import Mock

import pytest

from deploy.vps.mailbox import schedule, intake
from test_folder_tag_e2e import BUCKET, flow, queue_db  # noqa: F401

NOW = dt.datetime(2027, 1, 2, 9, tzinfo=dt.timezone.utc)
IDENTITY = dict(company=4, user=3, bucket="qa", mailbox="hr@example.invalid")


@pytest.fixture
def state(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps(IDENTITY))
    schedule.atomic(tmp_path / "checkpoint.json", dict(identity=IDENTITY, until="2026-12-30T09:00:00Z"))
    return tmp_path


def completed(config, path, preview):
    assert config["start"] == "2026-12-29T09:00:00Z"
    assert config["end"] == "2027-01-02T09:00:00Z"
    return dict(verified=3, attachments=5, review={"hash": "invalid_format"}, duplicates=1)


def test_skip_early_preview_then_commit_once(state):
    runner = Mock(side_effect=completed)
    assert schedule.tick(state, NOW - dt.timedelta(microseconds=1), runner=runner) is None
    runner.assert_not_called()
    schedule.tick(state, NOW, runner=runner, preview=True)
    assert not list(state.glob("receipt-*"))
    result = schedule.tick(state, NOW, runner=runner)
    assert result["verified"] == 3 and result["held"] == 1
    assert schedule.tick(state, NOW + dt.timedelta(hours=71), runner=runner) is None
    assert runner.call_count == 2
    assert len(list(state.glob("receipt-*"))) == 1


def test_timer_jitter_does_not_accumulate(state):
    schedule.tick(state, NOW + dt.timedelta(seconds=52), runner=completed)
    saved = json.loads((state / "checkpoint.json").read_text())
    assert schedule.window(saved, NOW + dt.timedelta(days=3, seconds=2)) == (
        "2027-01-01T09:00:00Z",
        "2027-01-05T09:00:00Z",
        False,
    )


def test_missed_weeks_resume_in_bounded_windows(state):
    future = NOW + dt.timedelta(days=12)
    windows = []

    def run(config, *args):
        windows.append((config["start"], config["end"]))
        return dict(verified=0, attachments=0, review={}, duplicates=0)

    for _ in range(4):
        schedule.tick(state, future, runner=run)
    assert windows == [
        ("2026-12-29T09:00:00Z", "2027-01-06T09:00:00Z"),
        ("2027-01-05T09:00:00Z", "2027-01-13T09:00:00Z"),
        ("2027-01-12T09:00:00Z", "2027-01-14T09:00:00Z"),
    ]


@pytest.mark.parametrize("failure", [TimeoutError(), RuntimeError(), None])
def test_no_checkpoint_on_error_or_partial_batch(state, failure):
    runner = Mock(
        side_effect=failure, return_value=dict(attachments=4, verified=1, review={}, duplicates=1)
    )
    before = (state / "checkpoint.json").read_bytes()
    with pytest.raises((RuntimeError, TimeoutError, ValueError)):
        schedule.tick(state, NOW, runner=runner)
    assert before == (state / "checkpoint.json").read_bytes()
    assert not list(state.glob("job-*"))
    assert schedule.tick(state, NOW, runner=completed)["verified"] == 3


@pytest.mark.parametrize("key", list(IDENTITY))
def test_no_cross_scope_checkpoint(state, key):
    (state / "config.json").write_text(json.dumps({**IDENTITY, key: "changed"}))
    run = Mock()
    with pytest.raises(ValueError):
        schedule.tick(state, NOW, runner=run)
    run.assert_not_called()


def test_excluded_descendants_and_shared_context(monkeypatch):
    def get(session, url, params):
        folder = url.split("/")[-1]
        if params["$select"] == "id":
            return {"id": folder}
        return {"parentFolderId": "sentitems" if folder == "sub" else "msgfolderroot"}

    def pages(session, url, **kwargs):
        if url.endswith("/messages"):
            for key in ("sub", "inbox", "inbox"):
                yield dict(
                    id=key, parentFolderId=key, receivedDateTime="2027-01-01T00:00:00Z", subject="Role"
                )
        else:
            assert "/inbox/" in url
            for name in ("a.pdf", "b.DOCX", "photo.png"):
                yield dict(id=name, name=name)
            yield dict(id="inline", name="logo.pdf", isInline=True)

    monkeypatch.setattr(intake, "_get", get)
    monkeypatch.setattr(intake, "_pages", pages)
    items = list(intake.messages(None, "2027-01-01T00:00:00Z", "2027-01-02T00:00:00Z"))
    assert len(items) == 2
    assert all(item[3]["metadata"]["association"] == "shared_message" for item in items)


def test_originals_never_overwritten(tmp_path):
    path = tmp_path / "Mailbox 2027" / "cv.pdf"
    intake.store_file(path, b"first")
    intake.store_file(path, b"first")
    with pytest.raises(RuntimeError):
        intake.store_file(path, b"other")
    assert path.read_bytes() == b"first"
    assert intake.text_hash("FOO\n bar") == intake.text_hash("foo   bar")


def test_private_import_roundtrip_and_duplicate_retry(flow, tmp_path, monkeypatch):
    db = flow.db
    with db.get_cursor() as (cur, _):
        cur.execute(
            """
            CREATE TABLE oauth_tokens(user_id int, provider text, email text);
            INSERT INTO oauth_tokens VALUES (7,'microsoft','hr@example.invalid');
            CREATE TABLE audit_logs(user_id int, company_id int, action text, entity_type text,
                                    entity_id text, new_values jsonb, user_agent text);
            CREATE TABLE resume_text_recoveries(resume_embedding_id int, source_sha256 text,
                text_sha256 text, extraction_method text, quality_status text, details jsonb);
            ALTER TABLE resume_embeddings ALTER COLUMN embedding TYPE vector(384);
            INSERT INTO resume_embeddings(filename,folder,company_id,storage_bucket,embed_model,embedding)
            VALUES ('old.pdf','Mailbox 2026',1,%s,%s,%s)""",
            (BUCKET, intake.MODEL, json.dumps([1] + [0] * 383)),
        )
    monkeypatch.setattr(intake, "WORK", tmp_path)
    config = dict(
        IDENTITY,
        company=1,
        user=7,
        bucket=BUCKET,
        start="2026-12-31T00:00:00Z",
        end="2027-01-02T00:00:00Z",
    )
    source = b"%PDF-demo"
    sha = intake.digest(source)
    text = "Skills and education. Software developer with experience creating applications. " * 4
    context = intake.build_context(
        dict(
            id="one",
            attachments=[{}],
            date="2027-01-01T00:00:00Z",
            body_plain="Application for project Phoenix",
        )
    )
    row = dict(
        filename="qa.pdf", source_sha256=sha, id=0, size=len(source), context=context, identity="one"
    )
    result = dict(
        status="accepted",
        method="pdfium_full_text",
        source_sha256=sha,
        text=text,
        text_sha256=intake.digest(text.encode()),
        details={},
        tags=["Software development"],
        vector=[0, 1] + [0] * 382,
        profile={},
    )
    (tmp_path / "downloads").mkdir()
    (tmp_path / "results").mkdir()
    (tmp_path / "downloads" / sha).write_bytes(source)
    (tmp_path / "results" / "0.json").write_text(json.dumps(result))
    (tmp_path / "manifest.json").write_text(
        json.dumps(dict(window=config, rows=[row], review={}, attachments=1))
    )
    assert intake.publish(db, config, True)["verified"] == 1
    original = tmp_path / BUCKET / "Mailbox 2027" / intake.target_name(row)
    assert not original.exists()
    assert intake.publish(db, config, False)["verified"] == 1
    assert original.read_bytes() == source
    assert intake.publish(db, config, False)["duplicates"] == 1
    with db.get_cursor() as (cur, _):
        cur.execute("""SELECT source_email_context,vector_dims(embedding) AS dims FROM resume_embeddings
            WHERE company_id=1 AND folder='Mailbox 2027' AND source_received_at='2027-01-01T00:00:00Z'
            AND 'Software development'=ANY(search_tags)""")
        assert cur.fetchall() == [dict(source_email_context=context["text"], dims=384)]
        for table in ("audit_logs", "resume_uploads", "resume_text_recoveries"):
            cur.execute("SELECT count(*) AS n FROM " + table)
            assert cur.fetchone()["n"] == 1
        cur.execute("DELETE FROM user_companies WHERE user_id=7")
    with pytest.raises(RuntimeError):
        intake.publish(db, config, False)


@pytest.mark.parametrize(
    "change",
    [
        {"vector": [0] * 384},
        {"vector": [1] * 384},
        {"vector": [1]},
        {"vector": [float("nan")] * 384},
        {"text_sha256": "wrong"},
        {"source_sha256": "different"},
        {"tags": ["Data and AI"]},
        {"details": {"page_reviews": [1]}},
    ],
)
def test_publication_requires_complete_offline_proof(change):
    row = dict(filename="qa.docx", source_sha256="0" * 64)
    text = "Skills and education. Experience maintaining systems and writing reports. " * 5
    result = dict(
        status="accepted",
        source_sha256=row["source_sha256"],
        text=text,
        text_sha256=intake.digest(text.encode()),
        details={},
        tags=[],
        vector=[1] + [0] * 383,
    )
    assert intake.verified_record(row, result) is None
    with pytest.raises(RuntimeError):
        intake.verified_record(row, {**result, **change})
