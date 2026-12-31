"""One scoped mailbox window. Run in the app image, separate from the web worker."""

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import quote

import requests
from psycopg2.extras import Json
from services.email_context import build_context, validated_context
from services.graph_mail import _get, _graph_url, _pages
from services.recovery_quality import review_text
from services.resume_filters import received_date, tags_from_text

WORK = Path("/work")
GRAPH = "https://graph.microsoft.com/v1.0/me"
TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
LIMIT = 16 * 1024**2
MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def require(condition):
    if not condition:
        raise RuntimeError("Mailbox verification failed")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def text_hash(text):
    return digest(" ".join(text.split()).casefold().encode())


def account(cur, config):
    cur.execute(
        """SELECT u.user_type,t.gcs_bucket_name FROM oauth_tokens o JOIN users u ON u.id=o.user_id
        JOIN tenant_companies t ON t.id=%s AND t.is_active
        WHERE o.provider='microsoft' AND o.user_id=%s AND lower(o.email)=%s AND u.is_active
        AND (u.user_type='super_admin' OR EXISTS
        (SELECT 1 FROM user_companies WHERE user_id=u.id AND company_id=t.id))""",
        (config["company"], config["user"], config["mailbox"].casefold()),
    )
    rows = cur.fetchall()
    require(len(rows) == 1 and rows[0]["gcs_bucket_name"] == config["bucket"])
    return rows[0]


def messages(session, start, end):
    def folder(name, field="id"):
        return _get(session, GRAPH + "/mailFolders/" + quote(name, safe=""), {"$select": field})[field]

    excluded = {
        folder(name): True for name in ("deleteditems", "junkemail", "sentitems", "drafts", "outbox")
    }
    excluded[folder("msgfolderroot")] = False

    def skip(node):
        trail = set()
        while node not in excluded:
            require(node and node not in trail and len(trail) < 50)
            trail.add(node)
            node = folder(node, "parentFolderId")
        excluded.update(dict.fromkeys(trail, excluded[node]))
        return excluded[node]

    params = {
        "$filter": f"receivedDateTime ge {start} and receivedDateTime lt {end} and hasAttachments eq true",
        "$orderby": "receivedDateTime desc",
        "$top": 40,
        "$select": "id,receivedDateTime,parentFolderId,subject,from,body",
    }
    seen = set()
    for m in _pages(session, GRAPH + "/messages", params=params, max_pages=200):
        require(received_date(start) <= received_date(m["receivedDateTime"]) < received_date(end))
        if skip(m["parentFolderId"]) or m["id"] in seen:
            continue
        seen.add(m["id"])
        base = GRAPH + "/messages/" + quote(m["id"], safe="") + "/attachments"
        items = [
            a
            for a in _pages(session, base, params={"$select": "id,name,size,isInline"}, max_pages=50)
            if not a.get("isInline")
            and a.get("@odata.type", "#microsoft.graph.fileAttachment")
            == "#microsoft.graph.fileAttachment"
            and Path(a.get("name") or "").suffix.lower() in TYPES
        ]
        if not items:
            continue
        body = m.get("body") or {}
        key = "body_html" if body.get("contentType", "").lower() == "html" else "body_plain"
        context = build_context(
            {
                "id": m["id"],
                "subject": m.get("subject"),
                "date": m["receivedDateTime"],
                "from": ((m.get("from") or {}).get("emailAddress") or {}).get("address"),
                key: body.get("content"),
                "attachments": items,
            }
        )
        validated_context(context)
        for a in items:
            identity = digest((m["id"] + ":" + a["id"]).encode())
            yield identity, base + "/" + quote(a["id"], safe="") + "/$value", a, context


def fetch(session, url):
    with session.get(_graph_url(url), timeout=(5, 45), stream=True, allow_redirects=False) as response:
        require(response.status_code == 200)
        data = bytearray()
        for chunk in response.iter_content(65536):
            if len(data) + len(chunk) > LIMIT:
                return None
            data.extend(chunk)
        return data


def scan(db, config):
    from services.calendar_service import _get_valid_token

    with db.get_cursor() as (cur, _):
        account(cur, config)
    token, actor = _get_valid_token("microsoft", config["user"], db, delegated_actor=True)
    require(token and actor == "me")
    rows = []
    seen = set()
    hashes = set()
    review = {}
    total = 0
    with requests.Session() as session:
        session.headers.update(Authorization="Bearer " + token, Prefer='IdType="ImmutableId"')
        me = _get(session, GRAPH, {"$select": "mail,userPrincipalName"})
        require(
            config["mailbox"].casefold()
            in {(me.get(k) or "").casefold() for k in ("mail", "userPrincipalName")}
        )
        for identity, url, item, context in messages(session, config["start"], config["end"]):
            if identity in seen:
                continue
            seen.add(identity)
            require(len(seen) <= 2500 and shutil.disk_usage(WORK).free > 4 * 1024**3)
            data = fetch(session, url) if int(item.get("size") or 0) <= LIMIT else None
            if not data:
                review[identity] = "oversized_or_empty"
                continue
            total += len(data)
            require(total <= 2 * 1024**3)
            sha = digest(data)
            if sha in hashes:
                continue
            hashes.add(sha)
            suffix = Path(item["name"]).suffix.lower()
            if not data.startswith(
                {".pdf": b"%PDF-", ".doc": bytes.fromhex("d0cf11e0a1b11ae1"), ".docx": b"PK"}[suffix]
            ):
                review[identity] = "invalid_format"
                continue
            (WORK / "downloads" / sha).write_bytes(data)
            rows.append(
                dict(
                    id=len(rows),
                    identity=identity,
                    filename=item["name"],
                    source_sha256=sha,
                    size=len(data),
                    context=context,
                )
            )
    (WORK / "manifest.json").write_text(
        json.dumps(dict(rows=rows, review=review, attachments=len(seen), window=config))
    )
    (WORK / "snapshot.json").write_text(
        json.dumps([{k: row[k] for k in ("id", "filename", "source_sha256")} for row in rows])
    )


def verified_record(row, result):
    require(result["source_sha256"] == row["source_sha256"])
    if result["status"] != "accepted":
        require(re.fullmatch(r"review_[a-z_]+", result["status"]))
        return result["status"]
    text = result["text"]
    require(
        review_text(text, row["filename"]) == "accepted"
        and digest(text.encode()) == result["text_sha256"]
    )
    require(tags_from_text(text) == result["tags"] and not result["details"].get("page_reviews"))
    vector = result["vector"]
    require(
        len(vector) == 384
        and all(math.isfinite(x) for x in vector)
        and abs(sum(x * x for x in vector) - 1) < 1e-4
    )
    if re.search(
        r"(?im)^.{0,25}(?:synthetic candidate|fictional candidate|dummy candidate|smoke test resume)",
        text[:1000],
    ) or re.match(r"smoke_", row["filename"], re.I):
        return "review_test_document"
    return None


def target_name(row):
    path = Path(row["filename"])
    suffix = path.suffix.lower()
    require(suffix in TYPES)
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", path.stem).strip(" .") or "resume"
    return row["source_sha256"][:24] + "_" + stem.encode()[:180].decode(errors="ignore") + suffix


def store_file(path, data):
    # A crash before commit may leave our exact original. Never replace another file.
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)
    require(path.read_bytes() == data)


def insert(cur, cfg, row, result, bucket, preview):
    body, meta = validated_context(row["context"])
    received = received_date(meta["received_at"])
    require(received_date(cfg["start"]) <= received < received_date(cfg["end"]))
    folder = f"Mailbox {received.year}"
    name = target_name(row)
    key = folder + "/" + name
    mime = TYPES[Path(name).suffix]
    data = (WORK / "downloads" / row["source_sha256"]).read_bytes()
    require(len(data) == row["size"] and digest(data) == row["source_sha256"])
    path = bucket.blob(key)._path
    company = cfg["company"]
    if not preview:
        store_file(path, data)
    cur.execute(
        """INSERT INTO resume_uploads(file_name,file_path,file_size,mime_type,uploaded_by_user_id,company_id)
        VALUES (%s,%s,%s,%s,%s,%s)""",
        (row["filename"][:255], key, len(data), mime, cfg["user"], company),
    )
    profile = result["profile"]
    cur.execute(
        """INSERT INTO resume_embeddings(filename,folder,company_id,storage_bucket,file_size,content_type,
        extracted_text,text_length,embedding,candidate_years,candidate_location,candidate_languages,candidate_skills,
        profile_source,profile_updated_at,embedded_at,embed_model,search_tags,source_uploaded_at,source_received_at,
        source_email_context,source_email_metadata)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),now(),%s,%s,now(),%s,%s,%s) RETURNING id""",
        (
            name,
            folder,
            company,
            cfg["bucket"],
            len(data),
            mime,
            result["text"],
            len(result["text"]),
            json.dumps(result["vector"]),
            profile.get("candidate_years"),
            profile.get("candidate_location") or None,
            profile.get("candidate_languages") or [],
            profile.get("candidate_skills") or [],
            f"local_mailbox_import_{received.year}",
            MODEL,
            result["tags"],
            received,
            body,
            Json(meta),
        ),
    )
    identifier = cur.fetchone()["id"]
    details = {
        **result["details"],
        "mail_attachment_identity": row["identity"],
        "paid_ai_calls": 0,
        "original_preserved": True,
        "source_received_at": received.isoformat(),
        "source": "Scheduled Microsoft Graph",
    }
    cur.execute(
        """INSERT INTO resume_text_recoveries(resume_embedding_id,source_sha256,text_sha256,extraction_method,quality_status,details)
        VALUES (%s,%s,%s,%s,'accepted',%s)""",
        (identifier, row["source_sha256"], result["text_sha256"], result["method"], Json(details)),
    )
    cur.execute(
        """INSERT INTO audit_logs(user_id,company_id,action,entity_type,entity_id,new_values,user_agent)
        VALUES (%s,%s,'IMPORT_MAILBOX_RESUME','resume_embedding',%s,%s,'Scheduled local intake')""",
        (
            cfg["user"],
            company,
            str(identifier),
            Json(
                {"source_sha256": row["source_sha256"], "paid_ai_calls": 0, "method": result["method"]}
            ),
        ),
    )
    cur.execute(
        """SELECT id FROM resume_embeddings WHERE id=%s AND company_id=%s AND storage_bucket=%s
        AND folder=%s AND filename=%s AND source_received_at=%s AND source_email_context=%s AND search_tags=%s::text[]
        AND extracted_text=%s AND vector_dims(embedding)=384 AND (embedding <=> %s::vector)<0.00001""",
        (
            identifier,
            company,
            cfg["bucket"],
            folder,
            name,
            received,
            body,
            result["tags"],
            result["text"],
            json.dumps(result["vector"]),
        ),
    )
    require(cur.fetchone())


def publish(db, config, preview):
    from vps_local.storage_shim import Client

    manifest = json.loads((WORK / "manifest.json").read_text())
    require(manifest["window"] == config)
    review = manifest["review"]
    prepared = []
    for row in manifest["rows"]:
        result = json.loads((WORK / "results" / (str(row["id"]) + ".json")).read_text())
        reason = verified_record(row, result)
        if reason:
            review[row["identity"]] = reason
        else:
            prepared.append((row, result))
    with db.get_cursor() as (cur, conn):
        account(cur, config)
        company = config["company"]
        bucket = Client().bucket(config["bucket"])
        cur.execute(
            "SELECT max_resumes FROM tenant_companies WHERE id=%s AND is_active FOR UPDATE", (company,)
        )
        maximum = cur.fetchone()["max_resumes"]
        cur.execute("SELECT count(*) as n FROM resume_uploads WHERE company_id=%s", (company,))
        capacity = maximum - cur.fetchone()["n"]
        cur.execute(
            "SELECT DISTINCT embed_model FROM resume_embeddings WHERE company_id=%s AND embedding IS NOT NULL",
            (company,),
        )
        require({x["embed_model"] for x in cur.fetchall()} == {MODEL})
        cur.execute(
            "SELECT extracted_text FROM resume_embeddings WHERE company_id=%s AND embedding IS NOT NULL",
            (company,),
        )
        texts = {text_hash(r["extracted_text"]) for r in cur if r["extracted_text"]}
        cur.execute(
            """SELECT filename,folder FROM resume_embeddings WHERE company_id=%s AND storage_bucket=%s
            AND file_size=ANY(%s) AND embedding IS NOT NULL""",
            (company, config["bucket"], [row["size"] for row, _ in prepared]),
        )
        hashes = set()
        for existing in cur.fetchall():
            original = bucket.blob(existing["folder"] + "/" + existing["filename"])._path
            if original.is_file() and original.stat().st_size <= LIMIT:
                hashes.add(digest(original.read_bytes()))
        imported = tagged = 0
        for row, result in prepared:
            fingerprint = text_hash(result["text"])
            if fingerprint in texts or row["source_sha256"] in hashes:
                continue
            require(imported < capacity)
            insert(cur, config, row, result, bucket, preview)
            texts.add(fingerprint)
            hashes.add(row["source_sha256"])
            imported += 1
            tagged += bool(result["tags"])
        if preview:
            conn.rollback()
    total = manifest["attachments"]
    return dict(
        attachments=total,
        verified=imported,
        tagged=tagged,
        duplicates=total - imported - len(review),
        review=review,
    )


if __name__ == "__main__":
    from database import DatabaseManager
    from psycopg2.pool import ThreadedConnectionPool

    db = DatabaseManager.__new__(DatabaseManager)
    db.pool = ThreadedConnectionPool(
        1,
        3,
        host=os.environ["DB_HOST"],
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        options="-c statement_timeout=30000 -c lock_timeout=5000",
        connect_timeout=8,
    )
    db.ensure_integrations_tables = lambda: None
    config = json.load(sys.stdin)
    try:
        if sys.argv[1] == "scan":
            scan(db, config)
        elif sys.argv[1] in ("preview", "publish"):
            report = publish(db, config, sys.argv[1] == "preview")
            print("REPORT " + json.dumps(report))
        else:
            raise ValueError("Unknown phase")
    finally:
        db.pool.closeall()
