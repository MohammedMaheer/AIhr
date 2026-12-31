"""Offline reader. Output goes only to the private, temporary result directory."""

import collections
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from xml.etree import ElementTree
import zipfile

import pypdfium2 as pdfium
from PIL import ImageStat

sys.path.insert(0, "/maintenance")
sys.path.insert(0, "/app")
from word_converter import convert
from services.recovery_quality import acceptable_ocr, normalize_text, review_text
from services.resume_filters import tags_from_text
from vps_local.discovery_shim import _embed_query
from vps_local.profile_extractor import profile_from_text

OUT = Path("/output")
MAX_PAGES = 30


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(path)


def xml_word_text(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 5000 or sum(e.file_size for e in entries) > 80 * 1024 * 1024:
            raise ValueError("Word archive exceeds safe extraction limits")
        names = archive.namelist()
        parts = sorted(n for n in names if re.fullmatch(r"word/header\d+\.xml", n))
        parts += ["word/document.xml"]
        parts += sorted(
            n for n in names if re.fullmatch(r"word/(?:footer\d+|footnotes|endnotes)\.xml", n)
        )
        output = []

        def visit(node):
            tag = node.tag.rsplit("}", 1)[-1]
            if tag in ("del", "moveFrom"):
                return
            if tag == "r" and any(child.tag.endswith("}vanish") for child in node.iter()):
                return
            if tag == "t" and node.text:
                output.append(node.text)
            if tag in ("tab", "br"):
                output.append(" " if tag == "tab" else "\n")
            for child in node:
                visit(child)
            if tag in ("p", "tr"):
                output.append("\n")

        for part in parts:
            source = archive.read(part)
            if (
                len(source) > 8 * 1024 * 1024
                or b"<!DOCTYPE" in source.upper()
                or b"<!ENTITY" in source.upper()
            ):
                raise ValueError("Unsafe Word XML")
            visit(ElementTree.fromstring(source))
        return normalize_text("".join(output))


def ocr_page(image, scale_attempt):
    with tempfile.TemporaryDirectory(prefix="resume-ocr-") as temporary:
        source = Path(temporary) / "page.png"
        image.save(source)
        result = subprocess.run(
            [
                "tesseract",
                str(source),
                "stdout",
                "-l",
                "eng+ara",
                "--oem",
                "1",
                "--psm",
                "3" if scale_attempt == 0 else "6",
                "tsv",
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=90,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        if result.returncode:
            raise ValueError("Local OCR failed")
        lines, confidences = collections.OrderedDict(), []
        for word in csv.DictReader(io.StringIO(result.stdout), delimiter="\t"):
            if word.get("level") != "5" or not (word.get("text") or "").strip():
                continue
            confidence = float(word["conf"])
            confidences.append(confidence)
            key = tuple(word.get(k) for k in ("block_num", "par_num", "line_num"))
            lines.setdefault(key, []).append(word["text"])
        return normalize_text("\n".join(" ".join(words) for words in lines.values())), confidences


def extract_pdf(data):
    document = pdfium.PdfDocument(data)
    pages, methods, reviews, quality = [], [], [], []
    try:
        if not 0 < len(document) <= MAX_PAGES:
            raise ValueError("Page count requires manual review")
        for number in range(len(document)):
            page = document[number]
            try:
                textpage = page.get_textpage()
                try:
                    text = normalize_text(textpage.get_text_bounded())
                finally:
                    textpage.close()
                if len(text) >= 200 and "\ufffd" not in text:
                    pages.append(text)
                    methods.append("pdf_text")
                    continue
                best = None
                first_word_count = 0
                for attempt, scale in enumerate((2.5, 3.2)):
                    width, height = page.get_size()
                    if width <= 0 or height <= 0 or max(width, height) > 40_000:
                        raise ValueError("Page dimensions require manual review")
                    scale = min(scale, math.sqrt(12_000_000 / (width * height)))
                    bitmap = page.render(scale=scale)
                    try:
                        image = bitmap.to_pil()
                        gray = image.convert("L")
                        if ImageStat.Stat(gray).stddev[0] < 1:
                            best = ("", [], True)
                            break
                        candidate, confidence = ocr_page(image, attempt)
                        if attempt == 0:
                            first_word_count = len(confidence)
                        coverage_ok = len(confidence) >= first_word_count * 0.8
                        if best is None or (
                            coverage_ok
                            and (sum(confidence) / max(1, len(confidence)))
                            > sum(best[1]) / max(1, len(best[1]))
                        ):
                            best = (candidate, confidence, False)
                        if acceptable_ocr(confidence) and coverage_ok:
                            break
                    finally:
                        bitmap.close()
                text, confidence, blank = best
                if not blank and not acceptable_ocr(confidence):
                    reviews.append(
                        {
                            "page": number + 1,
                            "reason": "ocr_confidence",
                            "mean_confidence": round(sum(confidence) / max(1, len(confidence)), 2),
                        }
                    )
                quality.append(
                    {
                        "page": number + 1,
                        "words": len(confidence),
                        "first_pass_words": first_word_count,
                        "mean_confidence": round(sum(confidence) / max(1, len(confidence)), 2),
                        "blank": blank,
                    }
                )
                pages.append(text)
                methods.append("blank" if blank else "ocr")
            finally:
                page.close()
        return normalize_text("\n\n".join(pages)), {
            "pages": len(document),
            "page_methods": methods,
            "page_reviews": reviews,
            "ocr_quality": quality,
        }
    finally:
        document.close()


def process(row):
    source = Path("/app/storage") / row["source_sha256"]
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != row["source_sha256"]:
        raise RuntimeError("Source changed")
    result = {"source_sha256": row["source_sha256"]}
    try:
        details = {}
        method = ""
        if b"%PDF-" in data[:1024]:
            method = "pdfium_full_text"
            try:
                text, details = extract_pdf(data)
            except pdfium.PdfiumError:
                with tempfile.TemporaryDirectory(prefix="pdf-repair-") as folder:
                    repaired = Path(folder) / "repaired.pdf"
                    repair = subprocess.run(
                        ["qpdf", "--warning-exit-0", str(source), str(repaired)],
                        capture_output=True,
                        timeout=45,
                    )
                    if repair.returncode or not repaired.is_file():
                        raise
                    text, details = extract_pdf(repaired.read_bytes())
                    details["repair_tool"] = "qpdf"
            if "ocr" in details["page_methods"]:
                method = "local_tesseract_ocr"
        elif data.startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
            method = "local_word_conversion"
            derived = convert(data, "doc")
            text, details = extract_pdf(derived)
            if "ocr" in details["page_methods"]:
                method = "local_word_conversion_ocr"
        elif data.startswith(b"PK"):
            method = "local_docx_xml"
            from services.document_validation import validate_docx_archive

            if not validate_docx_archive(data)[0]:
                raise ValueError("Invalid Word document")
            text = xml_word_text(data)
            if review_text(text, row["filename"]) != "accepted":
                derived = convert(data, "docx")
                text, details = extract_pdf(derived)
                method = (
                    "local_docx_conversion_ocr"
                    if "ocr" in details["page_methods"]
                    else "local_docx_conversion"
                )
        else:
            raise ValueError("Unsupported source format; manual review required")
        status = review_text(text, row["filename"])
        if details.get("page_reviews"):
            status = "review_ocr_confidence"
        if details.get("repair_tool"):
            status = "review_repaired_document"
        result.update(
            status=status,
            method=method,
            text=text,
            details=details,
            text_chars=len(text),
            text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        )
    except (OSError, subprocess.TimeoutExpired):
        raise
    except Exception:
        result["status"] = "review_parser_failure"
        return result
    if status == "accepted":
        # Infrastructure or model failures must retry the batch, not bury a CV.
        vector = _embed_query(text)
        result.update(
            vector=vector,
            profile=profile_from_text(text, source="local_resume_recovery"),
            tags=tags_from_text(text),
        )
    return result


if __name__ == "__main__":
    for row in json.loads(Path("/snapshot.json").read_text()):
        atomic_json(OUT / (str(row["id"]) + ".json"), process(row))
