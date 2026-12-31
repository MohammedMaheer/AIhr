"""Synthetic documents and isolated local mailbox worker workflows."""

import datetime as dt
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from zipfile import ZipFile

import pytest
from PIL import Image

from deploy.vps.mailbox import schedule

TEXT = (
    "Experience as a software developer building tools for testing and reporting. "
    "Education in computer science and practical skills in automated testing. "
    "Created reliable systems for processing incoming reports and tracking progress."
)
DOC = bytes.fromhex("d0cf11e0a1b11ae1") + b"synthetic"


@pytest.fixture
def worker(monkeypatch, tmp_path):
    # Load the container entry point without leaking its sys.path or loading local models.
    spec = importlib.util.spec_from_file_location("offline", schedule.ROOT / "offline.py")
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as imports:
        imports.setattr(sys, "path", sys.path.copy())
        imports.setitem(sys.modules, "word_converter", SimpleNamespace(convert=Mock()))
        imports.setitem(
            sys.modules,
            "vps_local.discovery_shim",
            SimpleNamespace(_embed_query=Mock(return_value=[1.0])),
        )
        imports.setitem(
            sys.modules,
            "vps_local.profile_extractor",
            SimpleNamespace(profile_from_text=Mock(return_value={"role": "developer"})),
        )
        spec.loader.exec_module(module)

    module.Path = lambda path: tmp_path if path == "/app/storage" else Path(path)
    module.os = SimpleNamespace(environ={})
    module.subprocess = SimpleNamespace(
        run=Mock(side_effect=AssertionError("Unexpected external tool")),
        TimeoutExpired=subprocess.TimeoutExpired,
    )
    return module


def source(tmp_path, data, filename="sample.pdf"):
    digest = hashlib.sha256(data).hexdigest()
    (tmp_path / digest).write_bytes(data)
    return {"filename": filename, "source_sha256": digest}


def docx(body, parts=None):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("_rels/.rels", "<Relationships/>")
        archive.writestr("word/document.xml", body)
        for name, xml in (parts or {}).items():
            archive.writestr(name, xml)
    return buffer.getvalue()


def test_visible_word_text_becomes_verified_recovery(worker, tmp_path):
    data = docx(
        '<w:p xmlns:w="urn:word"><w:del><w:t>deleted</w:t></w:del>'
        "<w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden</w:t></w:r>"
        "<w:moveFrom><w:t>moved</w:t></w:moveFrom>"
        f"<w:t>Profile</w:t><w:tab/><w:t>Summary</w:t><w:br/><w:t>{TEXT}</w:t></w:p>",
        {"word/footer1.xml": "<p><t>End</t></p>", "word/header1.xml": "<p><t>Resume</t></p>"},
    )
    row = source(tmp_path, data, "sample.docx")
    expected = f"Resume\nProfile Summary\n{TEXT}\nEnd"
    result = worker.process(row)
    assert result["status"] == "accepted"
    assert result["method"] == "local_docx_xml"
    assert result["text"] == expected
    assert result["text_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
    assert result["text_chars"] == len(expected)
    assert result["tags"] == ["Software development"]
    assert result["vector"] == [1.0]
    assert result["profile"] == {"role": "developer"}
    worker.profile_from_text.assert_called_once_with(expected, source="local_resume_recovery")
    worker._embed_query.assert_called_once_with(expected)
    worker.convert.assert_not_called()


@pytest.mark.parametrize(
    "data",
    [
        b"unknown format",
        b"PK corrupt zip",
        docx("<p>unclosed"),
        docx("<!DOCTYPE p><p/>"),
        docx("<p/>", {"../outside.xml": "<p/>"}),
    ],
    ids=["unsupported", "bad-zip", "malformed-xml", "doctype", "unsafe-member"],
)
def test_bad_documents_are_held_without_conversion_or_indexing(worker, tmp_path, data):
    row = source(tmp_path, data, "sample.docx")
    assert worker.process(row) == {
        "status": "review_parser_failure",
        "source_sha256": row["source_sha256"],
    }
    worker.convert.assert_not_called()
    worker._embed_query.assert_not_called()
    worker.profile_from_text.assert_not_called()


def test_changed_download_aborts_batch_before_conversion(worker, tmp_path):
    row = source(tmp_path, DOC)
    (tmp_path / row["source_sha256"]).write_bytes(DOC + b"changed")
    with pytest.raises(RuntimeError, match="Source changed"):
        worker.process(row)
    worker.convert.assert_not_called()


@pytest.mark.parametrize("error", [OSError("disk"), subprocess.TimeoutExpired("convert", 5)])
def test_conversion_infrastructure_failures_propagate(worker, tmp_path, error):
    worker.convert.side_effect = error
    with pytest.raises(type(error)):
        worker.process(source(tmp_path, DOC, "sample.doc"))
    worker.convert.assert_called_once_with(DOC, "doc")
    worker._embed_query.assert_not_called()


def test_model_failure_does_not_turn_into_document_review(worker, tmp_path):
    worker._embed_query.side_effect = RuntimeError("model unavailable")
    row = source(tmp_path, docx(f"<p><t>{TEXT}</t></p>"), "sample.docx")
    with pytest.raises(RuntimeError, match="model unavailable"):
        worker.process(row)


def pdf_pages(worker, *texts):
    document = MagicMock()
    pages = []
    for text in texts:
        page = Mock()
        page.get_textpage.return_value.get_text_bounded.return_value = text
        page.get_size.return_value = (300, 400)
        image = Image.new("L", (8, 8), 255)
        image.putpixel((0, 0), 0)
        page.render.return_value.to_pil.return_value = image
        pages.append(page)
    document.__len__.return_value = len(pages)
    document.__getitem__.side_effect = pages.__getitem__
    worker.pdfium = SimpleNamespace(
        PdfDocument=Mock(return_value=document), PdfiumError=worker.pdfium.PdfiumError
    )
    return document, pages


@pytest.mark.parametrize(
    "data,kind,method",
    [
        (DOC, "doc", "local_word_conversion_ocr"),
        (docx("<p><t>scan</t></p>"), "docx", "local_docx_conversion_ocr"),
    ],
)
def test_converted_word_retries_ocr_and_keeps_native_pages(worker, tmp_path, data, kind, method):
    document, (native, scan) = pdf_pages(worker, TEXT, "")
    worker.convert.return_value = b"%PDF-converted"
    worker.ocr_page = Mock(side_effect=[("unclear", [60] * 5), ("More skills", [95] * 4)])
    result = worker.process(source(tmp_path, data, "sample." + kind))
    worker.convert.assert_called_once_with(data, kind)
    worker.pdfium.PdfDocument.assert_called_once_with(b"%PDF-converted")
    assert result["status"] == "accepted"
    assert result["method"] == method
    assert result["text"] == TEXT + "\n\nMore skills"
    assert result["details"]["page_methods"] == ["pdf_text", "ocr"]
    assert result["details"]["ocr_quality"] == [
        dict(page=2, words=4, first_pass_words=5, mean_confidence=95, blank=False)
    ]
    native.render.assert_not_called()
    assert scan.render.return_value.close.call_count == 2
    document.close.assert_called_once()


def test_confident_but_incomplete_retry_cannot_clear_review(worker, tmp_path):
    pdf_pages(worker, "")
    worker.ocr_page = Mock(side_effect=[(TEXT, [70] * 5), ("fragment", [98] * 3)])
    result = worker.process(source(tmp_path, b"%PDF-scan"))
    assert result["status"] == "review_ocr_confidence"
    assert result["text"] == TEXT
    assert result["details"]["page_reviews"] == [
        dict(page=1, reason="ocr_confidence", mean_confidence=70)
    ]
    worker._embed_query.assert_not_called()


def test_ocr_uses_word_rows_and_preserves_block_boundaries(worker):
    tsv = (
        "level\tblock_num\tpar_num\tline_num\tconf\ttext\n"
        "4\t1\t1\t1\t-1\tignored\n"
        "5\t1\t1\t1\t95.5\tWork\n"
        "5\t1\t1\t1\t90\thistory\n"
        "5\t1\t1\t1\t0\t  \n"
        "5\t2\t1\t1\t87\tEducation\n"
    )
    worker.subprocess.run.side_effect = None
    worker.subprocess.run.return_value = SimpleNamespace(returncode=0, stdout=tsv)
    assert worker.ocr_page(Image.new("L", (8, 8)), 1) == ("Work history\nEducation", [95.5, 90, 87])
    command = worker.subprocess.run.call_args.args[0]
    assert command[command.index("--psm") + 1] == "6"
    assert not Path(command[1]).exists()


def test_ocr_failure_holds_document_and_closes_render(worker, tmp_path):
    document, (page,) = pdf_pages(worker, "")
    worker.subprocess.run.side_effect = None
    worker.subprocess.run.return_value = SimpleNamespace(returncode=1)
    result = worker.process(source(tmp_path, b"%PDF-scan"))
    assert result["status"] == "review_parser_failure"
    worker.subprocess.run.assert_called_once()
    page.render.return_value.close.assert_called_once()
    document.close.assert_called_once()
    worker._embed_query.assert_not_called()


def test_blank_pdf_avoids_ocr_and_is_held(worker, tmp_path):
    document = worker.pdfium.PdfDocument.new()
    document.new_page(100, 100).close()
    buffer = io.BytesIO()
    document.save(buffer)
    document.close()
    result = worker.process(source(tmp_path, buffer.getvalue()))
    assert result["status"] == "review_insufficient_text"
    assert result["details"]["page_methods"] == ["blank"]
    assert result["details"]["ocr_quality"][0]["blank"] is True
    worker.subprocess.run.assert_not_called()


def test_unsafe_page_dimensions_stop_before_render_and_release_resources(worker, tmp_path):
    document, (page,) = pdf_pages(worker, "")
    page.get_size.return_value = (40001, 100)
    result = worker.process(source(tmp_path, b"%PDF-huge"))
    assert result["status"] == "review_parser_failure"
    page.render.assert_not_called()
    page.get_textpage.return_value.close.assert_called_once()
    page.close.assert_called_once()
    document.close.assert_called_once()
    worker.subprocess.run.assert_not_called()


@pytest.mark.parametrize("count", [0, 31])
def test_page_count_limit_applies_before_reading_any_pages(worker, count):
    document, _ = pdf_pages(worker)
    document.__len__.return_value = count
    with pytest.raises(ValueError, match="Page count"):
        worker.extract_pdf(b"%PDF")
    document.__getitem__.assert_not_called()
    document.close.assert_called_once()


@pytest.mark.parametrize("repaired", [True, False])
def test_pdf_repair_never_auto_accepts_even_with_good_text(worker, tmp_path, repaired):
    original = b"%PDF-damaged"
    row = source(tmp_path, original)
    worker.extract_pdf = Mock(
        side_effect=[worker.pdfium.PdfiumError("broken"), (TEXT, {"page_methods": ["pdf_text"]})]
    )

    def repair(command, **kwargs):
        assert command[:2] == ["qpdf", "--warning-exit-0"]
        assert Path(command[2]).read_bytes() == original
        if repaired:
            Path(command[3]).write_bytes(b"%PDF-fixed")
        return SimpleNamespace(returncode=0)

    worker.subprocess.run.side_effect = repair
    result = worker.process(row)
    if repaired:
        assert result["status"] == "review_repaired_document"
        assert result["details"]["repair_tool"] == "qpdf"
        assert worker.extract_pdf.call_args.args == (b"%PDF-fixed",)
    else:
        assert result["status"] == "review_parser_failure"
        worker.extract_pdf.assert_called_once_with(original)
    worker._embed_query.assert_not_called()


@pytest.fixture
def docker(monkeypatch):
    live = {
        "Image": "app-image",
        "State": {"Health": {"Status": "healthy"}},
        "Config": {"User": "appuser", "Env": ["DB_PASSWORD=fake=value", "OTHER=excluded"]},
        "Mounts": [
            {"Destination": "/app/" + name, "Source": "/synthetic/" + name}
            for name in ("storage", ".st_cache", "config.json")
        ],
        "NetworkSettings": {"Networks": {"test-net": {}}},
    }
    fake = SimpleNamespace(
        live=live,
        image={"Id": "worker-image", "Config": {"User": "appuser"}},
        snapshot=[{"id": 1}],
        phases={},
        removed=[],
        fail=None,
        report=dict(attachments=1, verified=1, duplicates=0, review={}),
    )

    def run(command, **kwargs):
        assert command[0] == "docker"
        if command[1] == "inspect":
            output = json.dumps([live])
        elif command[1:3] == ["image", "inspect"]:
            output = json.dumps([fake.image])
        elif command[1:3] == ["rm", "-f"]:
            fake.removed.append(command[-1])
            output = ""
        else:
            assert command[1] == "run"
            name = "offline" if command[-1] == "/worker.py" else command[-1]
            fake.phases[name] = (command, kwargs)
            if name == fake.fail:
                raise subprocess.CalledProcessError(
                    1, command, stderr='File "/worker.py", line 42\nprivate document contents'
                )
            if name == "scan":
                work = next(arg for arg in command if ",dst=/work" in arg)
                folder = Path(work.split("src=", 1)[1].split(",dst=")[0])
                (folder / "snapshot.json").write_text(json.dumps(fake.snapshot))
            output = "worker output\nREPORT " + json.dumps(fake.report)
        return SimpleNamespace(stdout=output)

    monkeypatch.setattr(schedule, "os", SimpleNamespace(environ={}, chown=Mock()))
    monkeypatch.setattr(
        schedule,
        "subprocess",
        SimpleNamespace(run=run, CalledProcessError=subprocess.CalledProcessError),
    )
    return fake


def test_publish_isolates_offline_inputs_and_limits_storage_writes(docker, tmp_path):
    result = schedule.run({"worker_image": "worker", "bucket": "test"}, tmp_path, False)
    assert result == docker.report
    assert list(docker.phases) == ["scan", "offline", "publish"]
    scan, offline, publish = docker.phases.values()
    for cmd, options in (scan, publish):
        assert cmd[cmd.index("--network") + 1] == "test-net"
        assert options["env"] == {"DB_PASSWORD": "fake=value"}
        assert json.loads(options["input"]) == {"bucket": "test"}
        assert "fake=value" not in " ".join(cmd)
    storage = "type=bind,src=/synthetic/storage,dst=/app/storage"
    assert storage + ",readonly" in scan[0]
    assert storage in publish[0]
    assert f"type=bind,src={tmp_path},dst=/work,readonly" in publish[0]
    cmd, options = offline
    assert cmd[cmd.index("--network") + 1] == "none"
    assert options["input"] == "" and options["env"] == {}
    assert "--env" not in cmd
    assert "/synthetic/storage" not in " ".join(cmd)
    assert f"type=bind,src={tmp_path / 'downloads'},dst=/app/storage,readonly" in cmd
    assert f"type=bind,src={tmp_path / 'snapshot.json'},dst=/snapshot.json,readonly" in cmd
    assert f"type=bind,src={tmp_path / 'results'},dst=/output" in cmd
    assert docker.removed == [cmd[cmd.index("--name") + 1] for cmd, _ in docker.phases.values()]


def test_empty_scan_skips_offline_and_keeps_preview_read_only(docker, tmp_path):
    docker.snapshot = []
    docker.report.update(attachments=0, verified=0)
    assert schedule.run({"worker_image": "worker"}, tmp_path, True) == docker.report
    assert list(docker.phases) == ["scan", "preview"]
    cmd, _ = docker.phases["preview"]
    assert "type=bind,src=/synthetic/storage,dst=/app/storage,readonly" in cmd
    assert f"type=bind,src={tmp_path},dst=/work,readonly" in cmd


@pytest.mark.parametrize("problem", ["unhealthy", "app-user", "worker-user"])
def test_preflight_rejects_unhealthy_or_changed_service_identity(docker, tmp_path, problem):
    if problem == "unhealthy":
        docker.live["State"]["Health"]["Status"] = "unhealthy"
    else:
        image = docker.live if problem == "app-user" else docker.image
        image["Config"]["User"] = "root"
    message = "Application unavailable" if problem == "unhealthy" else "Service identity changed"
    with pytest.raises(RuntimeError, match=message):
        schedule.run({"worker_image": "worker"}, tmp_path, False)
    assert not docker.phases
    assert not list(tmp_path.iterdir())


def test_offline_failure_redacts_logs_cleans_up_and_preserves_checkpoint(docker, tmp_path, monkeypatch):
    # The standalone timer runs outside the API process and its global print filter.
    messages = Mock()
    monkeypatch.setattr(schedule, "print", messages, raising=False)
    identity = dict(company=1, user=2, mailbox="demo@example.invalid", bucket="test")
    (tmp_path / "config.json").write_text(json.dumps(dict(identity, worker_image="worker")))
    checkpoint = tmp_path / "checkpoint.json"
    before = json.dumps(dict(identity=identity, until="2027-01-01T00:00:00Z"))
    checkpoint.write_text(before)
    docker.fail = "offline"
    with pytest.raises(RuntimeError, match="Intake phase failed") as exc:
        schedule.tick(tmp_path, dt.datetime(2027, 1, 5, tzinfo=dt.timezone.utc))
    assert list(docker.phases) == ["scan", "offline"]
    assert len(docker.removed) == 2
    logs = str(messages.call_args_list)
    assert "('worker', '42')" in logs
    assert "private document contents" not in logs + str(exc.value)
    assert checkpoint.read_text() == before
    assert not list(tmp_path.glob("receipt-*"))
    assert not list(tmp_path.glob("job-*"))


def test_future_checkpoint_rejected_even_with_backlog():
    now = dt.datetime(2027, 1, 1, 9, 59, tzinfo=dt.timezone.utc)
    with pytest.raises(ValueError, match="Invalid checkpoint"):
        schedule.window({"until": "2027-01-01T10:00:00Z", "backlog": True}, now)
