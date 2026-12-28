"""
discovery_shim — drop-in for `google.cloud.discoveryengine_v1`.

Replaces Discovery Engine's vector + keyword search with pgvector queries
against the local `resume_embeddings` table.

Surface implemented (only what main.py touches):
  - SearchServiceClient / DocumentServiceClient / DataStoreServiceClient
  - SearchRequest, SearchRequest.ContentSearchSpec.* (no-op kept for arg compat)
  - SearchRequest.QueryExpansionSpec, SearchRequest.SpellCorrectionSpec
  - Document, DataStore, IndustryVertical, SolutionType, CreateDocumentRequest
  - search() → response.results[*].document.{struct_data, derived_struct_data, name}
  - response.summary  (left empty)
"""
from __future__ import annotations
import os
import json
import logging
import math
import mimetypes
import re
import threading
from contextlib import nullcontext
from dataclasses import dataclass, field
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

# We rely on the same vertexai_shim embedder so query and corpus use the same model.
from . import vertexai_shim
from services.gulf_search import retrieval_text
from .profile_extractor import evaluate_profile, profile_from_row, profile_from_text
from search_criteria import (
    _skill_pattern,
    LOCATION_COUNTRY_CITIES,
    LOCATION_SYNONYMS,
    parse_search_criteria,
)
from services import requirements_logic
from services.document_validation import validate_docx_archive


ADVANCED_SEARCH_ENABLED = os.environ.get("SMARTHR_ADVANCED_SEARCH", "1").lower() in (
    "1", "true", "yes", "on"
)
ADVANCED_SEARCH_POOL_MIN = int(os.environ.get("SMARTHR_ADVANCED_SEARCH_POOL_MIN", "150"))
ADVANCED_SEARCH_POOL_MULTIPLIER = int(os.environ.get("SMARTHR_ADVANCED_SEARCH_POOL_MULTIPLIER", "12"))
ADVANCED_SEARCH_POOL_MAX = int(os.environ.get("SMARTHR_ADVANCED_SEARCH_POOL_MAX", "700"))
QUERY_EMBED_CACHE_MAX = int(os.environ.get("SMARTHR_QUERY_EMBED_CACHE_MAX", "512"))


# ---------- Constants / enums (kept for arg compatibility only) ----------

class IndustryVertical:
    GENERIC = "GENERIC"


class SolutionType:
    SOLUTION_TYPE_SEARCH = "SOLUTION_TYPE_SEARCH"


# ---------- Document / DataStore / requests ----------

@dataclass
class _ContentInner:
    uri: str = ""
    mime_type: str = ""


@dataclass
class Document:
    id: str = ""
    struct_data: Optional[Dict[str, Any]] = None
    derived_struct_data: Optional[Dict[str, Any]] = None
    content: Optional[_ContentInner] = None
    name: str = ""

    Content = _ContentInner  # nested type used by callers


@dataclass
class DataStore:
    display_name: str = ""
    industry_vertical: str = IndustryVertical.GENERIC
    content_config: str = "CONTENT_REQUIRED"
    solution_types: List[str] = field(default_factory=list)
    name: str = ""

    class ContentConfig:
        CONTENT_REQUIRED = "CONTENT_REQUIRED"


@dataclass
class CreateDocumentRequest:
    parent: str = ""
    document: Optional[Document] = None
    document_id: str = ""


# Nested SearchRequest.* compatibility classes
class SearchRequest:
    def __init__(self, *, serving_config: str = "", query: str = "",
                 page_size: int = 10, content_search_spec=None,
                 query_expansion_spec=None, spell_correction_spec=None,
                 filter: str = "", folder_filters=None, resume_filters=None,
                 criteria_query=None, email_context_query=None, **kwargs):
        self.serving_config = serving_config
        self.query = query
        self.criteria_query = criteria_query
        if email_context_query is not None and (not isinstance(email_context_query, str) or len(email_context_query) > 250):
            raise ValueError('Invalid email context query')
        self.email_context_query = email_context_query
        self.page_size = page_size
        self.content_search_spec = content_search_spec
        self.query_expansion_spec = query_expansion_spec
        self.spell_correction_spec = spell_correction_spec
        self.filter = filter
        from services.resume_folders import normalize_folders
        self.folder_filters = normalize_folders(folder_filters)
        from services.resume_filters import normalize_filters
        self.resume_filters = normalize_filters(resume_filters)

    class ContentSearchSpec:
        class SnippetSpec:
            def __init__(self, return_snippet: bool = True, **kwargs):
                self.return_snippet = return_snippet

        class SummarySpec:
            class ModelPromptSpec:
                def __init__(self, preamble: str = "", **kwargs):
                    self.preamble = preamble

            class ModelSpec:
                def __init__(self, version: str = "", **kwargs):
                    self.version = version

            def __init__(self, summary_result_count: int = 3, **kwargs):
                self.summary_result_count = summary_result_count

        class ExtractiveContentSpec:
            def __init__(self, **kwargs):
                pass

        def __init__(self, snippet_spec=None, summary_spec=None,
                     extractive_content_spec=None, **kwargs):
            self.snippet_spec = snippet_spec
            self.summary_spec = summary_spec
            self.extractive_content_spec = extractive_content_spec

    class QueryExpansionSpec:
        class Condition:
            AUTO = "AUTO"
            DISABLED = "DISABLED"

        def __init__(self, condition=None, **kwargs):
            self.condition = condition

    class SpellCorrectionSpec:
        class Mode:
            AUTO = "AUTO"

        def __init__(self, mode=None, **kwargs):
            self.mode = mode


# ---------- Search response shapes ----------

@dataclass
class _Result:
    id: str = ""
    document: Optional[Document] = None
    relevance_score: float = 0.0


@dataclass
class _SearchResponse:
    results: List[_Result] = field(default_factory=list)
    summary: Any = None
    total_size: int = 0

    def __iter__(self):
        return iter(self.results)


# ---------- DB access ----------

_db_pool_singleton = None
_db_pool_lock = threading.Lock()
_advanced_schema_ensured = False
_schema_lock = threading.Lock()
_query_embedding_cache: OrderedDict[str, List[float]] = OrderedDict()
_query_embedding_cache_lock = threading.Lock()


def _get_pool():
    """Lazy pool, separate from main.py's, so the shim is import-safe."""
    global _db_pool_singleton
    if _db_pool_singleton is not None:
        return _db_pool_singleton
    import psycopg2
    from psycopg2 import pool as pg_pool
    cfg = dict(
        host=os.environ.get("DB_HOST", "smarthr-postgres"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ.get("DB_NAME", "recruitment"),
        user=os.environ.get("DB_USER", "smarthr"),
        password=os.environ.get("DB_PASSWORD", ""),
    )
    with _db_pool_lock:
        if _db_pool_singleton is None:
            _db_pool_singleton = pg_pool.ThreadedConnectionPool(
                1, max(1, int(os.getenv("VECTOR_DB_POOL_MAX", "5"))), connect_timeout=10, **cfg)
    return _db_pool_singleton


def _embed_query(text: str) -> List[float]:
    key = re.sub(r"\s+", " ", (text or "").strip().lower())
    if key and QUERY_EMBED_CACHE_MAX > 0:
        with _query_embedding_cache_lock:
            cached = _query_embedding_cache.get(key)
            if cached is not None:
                _query_embedding_cache.move_to_end(key)
                return cached
    model = vertexai_shim.language_models.TextEmbeddingModel.from_pretrained("all-MiniLM-L6-v2")
    values = model.get_embeddings([text])[0].values
    if key and QUERY_EMBED_CACHE_MAX > 0:
        with _query_embedding_cache_lock:
            _query_embedding_cache[key] = values
            _query_embedding_cache.move_to_end(key)
            while len(_query_embedding_cache) > QUERY_EMBED_CACHE_MAX:
                _query_embedding_cache.popitem(last=False)
    return values


def warm_search_runtime() -> None:
    """Load heavyweight local search dependencies before the first user query."""
    _get_pool()
    _embed_query("startup warmup query")


def initialize_search_schema() -> None:
    """Run bounded schema setup before serving requests, not during retrieval."""
    global _advanced_schema_ensured
    with _schema_lock:
        if _advanced_schema_ensured:
            return
        pool = _get_pool()
        conn = pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '5000ms'")
                cur.execute("SET LOCAL statement_timeout = '30000ms'")
                _ensure_advanced_search_schema(cur)
            conn.commit()
            _advanced_schema_ensured = True
        except Exception:
            _advanced_schema_ensured = False
            conn.rollback()
            raise
        finally:
            pool.putconn(conn)


def _vec_lit(vec: List[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def _ensure_advanced_search_schema(cur) -> None:
    """Ensure optional structured-search columns/indexes exist."""
    global _advanced_schema_ensured
    if _advanced_schema_ensured:
        return
    statements = [
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS candidate_years NUMERIC(5,2)",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS candidate_location TEXT",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS candidate_languages TEXT[]",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS candidate_skills TEXT[]",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS profile_source TEXT",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS profile_updated_at TIMESTAMP",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS search_tags TEXT[] NOT NULL DEFAULT '{}'",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS source_uploaded_at TIMESTAMP",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS source_received_at TIMESTAMPTZ",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS source_email_context TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE resume_embeddings ADD COLUMN IF NOT EXISTS source_email_metadata JSONB",
        "CREATE INDEX IF NOT EXISTS idx_resume_emb_candidate_years ON resume_embeddings(candidate_years)",
        "CREATE INDEX IF NOT EXISTS idx_resume_emb_candidate_location ON resume_embeddings(candidate_location)",
        "CREATE INDEX IF NOT EXISTS idx_resume_emb_candidate_languages ON resume_embeddings USING gin(candidate_languages)",
        "CREATE INDEX IF NOT EXISTS idx_resume_emb_candidate_skills ON resume_embeddings USING gin(candidate_skills)",
        "CREATE INDEX IF NOT EXISTS idx_resume_emb_text_fts ON resume_embeddings USING gin(to_tsvector('simple', coalesce(extracted_text, '')))",
        "CREATE INDEX IF NOT EXISTS idx_resume_emb_email_fts ON resume_embeddings USING gin(to_tsvector('simple', source_email_context)) WHERE source_email_metadata->>'association' = 'single_resume' AND source_email_metadata->>'purpose' = 'retrieval_only'",
    ]
    for stmt in statements:
        cur.execute(stmt)
    _advanced_schema_ensured = True


def _candidate_pool_size(page_size: int, has_criteria: bool) -> int:
    page_size = max(1, int(page_size or 10))
    if not has_criteria:
        return page_size
    return min(
        ADVANCED_SEARCH_POOL_MAX,
        max(page_size, ADVANCED_SEARCH_POOL_MIN, page_size * ADVANCED_SEARCH_POOL_MULTIPLIER),
    )


def _location_sql_terms(location: str) -> list[str]:
    terms: list[str] = []
    wanted = (location or "").strip().lower()
    if not wanted:
        return terms
    terms.append(wanted)
    for aliases in LOCATION_SYNONYMS:
        if wanted in aliases:
            terms.extend(sorted(aliases))
    terms.extend(sorted(LOCATION_COUNTRY_CITIES.get(wanted, set())))
    out: list[str] = []
    for term in terms:
        if term and term not in out:
            out.append(term)
    return out


def _criteria_sql_where(criteria) -> tuple[str, list[Any]]:
    clauses = ["embedding IS NOT NULL"]
    params: list[Any] = []

    if criteria.min_years is not None:
        comparator = ">" if criteria.min_years_exclusive else ">="
        clauses.append(f"candidate_years IS NOT NULL AND candidate_years {comparator} %s")
        params.append(criteria.min_years)
    if criteria.max_years is not None:
        comparator = "<" if criteria.max_years_exclusive else "<="
        clauses.append(f"candidate_years IS NOT NULL AND candidate_years {comparator} %s")
        params.append(criteria.max_years)

    location_terms: list[str] = []
    for location in criteria.all_locations():
        location_terms.extend(_location_sql_terms(location))
    if location_terms:
        loc_clauses = []
        for term in location_terms:
            loc_clauses.append("(candidate_location ILIKE %s OR left(coalesce(extracted_text,''),800) ILIKE %s)")
            params.extend([f"%{term}%", f"%{term}%"])
        clauses.append("(" + " OR ".join(loc_clauses) + ")")

    if criteria.language_expression is not None:
        clause,values=requirements_logic.sql(criteria.language_expression,
            lambda term:('%s = ANY(candidate_languages)',[term]))
        clauses.append(clause);params.extend(values)
    else:
        for language in criteria.required_languages:
            clauses.append("%s = ANY(candidate_languages)")
            params.append(language)

    skill_sql = "(EXISTS (SELECT 1 FROM unnest(candidate_skills) s WHERE s ~* %s) OR extracted_text ~* %s)"
    if criteria.skill_expression is not None:
        clause,values=requirements_logic.sql(criteria.skill_expression,
            lambda term:(skill_sql,[_skill_pattern(term), _skill_pattern(term)]))
        clauses.append(clause);params.extend(values)
    else:
        for skill in criteria.required_skills:
            clauses.append(skill_sql)
            params.extend([_skill_pattern(skill), _skill_pattern(skill)])

    return " AND ".join(clauses), params


def _row_tuple_to_dict(r) -> Dict[str, Any]:
    return {
        "id": str(r[0]),
        "filename": r[1],
        "folder": r[2],
        "file_size": r[3],
        "content_type": r[4],
        "text": r[5] or "",
        "text_length": r[6] or 0,
        "score": float(r[7] or 0.0),
        "lexical_score": float(r[8] or 0.0),
        "candidate_years": float(r[9]) if r[9] is not None else None,
        "candidate_location": r[10] or "",
        "candidate_languages": list(r[11] or []),
        "candidate_skills": list(r[12] or []),
        "profile_source": r[13] or "",
        "storage_bucket": r[14],
        "email_context_match": bool(r[15]) if len(r) > 15 else False,
    }


_HEADER_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.\w{2,}")
_HEADER_PHONE = re.compile(r"(?<!\w)\+?\d(?:[ ().-]*\d){8,14}(?!\w)")
_SHARED_ADDRESSES = {"admin", "careers", "contact", "hr", "info", "jobs", "recruitment", "support"}


def _contact_key(row):
    """Only collapse CV versions with two matching header contacts, never names alone."""
    header = (row.get("text") or "")[:900].lower()
    email = _HEADER_EMAIL.search(header)
    if not email or email[0].split("@")[0] in _SHARED_ADDRESSES:
        return None
    phone = _HEADER_PHONE.search(_HEADER_EMAIL.sub(" ", header))
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone[0]).removeprefix("00")
    if len(set(digits)) < 4:
        return None
    return row.get("storage_bucket"), email[0], digits


def _rank_rows(rows: list[Dict[str, Any]], query: str, page_size: int,
               criteria_query=None, *, criteria=None) -> list[Dict[str, Any]]:
    if criteria is None:
        criteria = parse_search_criteria(query if criteria_query is None else criteria_query)
    if criteria.is_empty():
        if any(row.get('email_context_match') for row in rows):
            for row in rows:
                row['vector_score'] = float(row.get('score') or 0.0)
                row['score'] = _hybrid_score(row['vector_score'], row.get('lexical_score') or 0.0)
            rows.sort(key=lambda row: (row['score'], row['vector_score']), reverse=True)
        return rows[:page_size]

    ranked = []
    for row in rows:
        profile = profile_from_row(row, required_skills=criteria.required_skills)
        ev, status = evaluate_profile(profile, criteria)
        row["candidate_profile"] = profile
        row["criteria_match_preview"] = ev
        row["criteria_profile_status"] = status

        vector_score = float(row.get("score") or 0.0)
        lexical_score = min(float(row.get("lexical_score") or 0.0), 1.0)
        profile_bonus = {
            "exact": 1.0,
            "unknown": 0.15,
            "known_fail": -1.0,
            "no_criteria": 0.0,
        }.get(status, 0.0)
        if ev.get("hard_fail"):
            profile_bonus = -1.25

        row["score"] = _hybrid_score(vector_score, lexical_score, profile_bonus)
        row["vector_score"] = vector_score
        row["hybrid_lexical_score"] = lexical_score
        ranked.append(row)

    ranked.sort(
        key=lambda item: (
            1 if item.get("criteria_profile_status") == "exact" else 0,
            item.get("score") or 0.0,
            item.get("vector_score") or 0.0,
        ),
        reverse=True,
    )
    exact = [r for r in ranked if r.get("criteria_profile_status") == "exact"]
    unknown = [r for r in ranked if r.get("criteria_profile_status") == "unknown"]
    # Filter before deduplication so an out-of-scope or ineligible version can
    # never displace a qualifying one. Keep the best ranked version in this pool.
    distinct, seen = [], set()
    for row in exact + unknown:
        key = _contact_key(row)
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        distinct.append(row)
        if len(distinct) >= page_size:
            break
    return distinct


def _hybrid_score(vector_score, lexical_score, profile_bonus=0.0):
    return (0.68 * vector_score) + (0.20 * min(float(lexical_score), 1.0)) + (0.12 * profile_bonus)


def _add_email_context_rows(cur, rows, *, query, qvec, scope_sql, scope_params, limit, email_query=None):
    # Email text only broadens retrieval. Profiles, snippets and final scorecards
    # remain CV-only; quoted/shared-message text cannot establish eligibility.
    context_query = email_query.strip() if isinstance(email_query, str) else ''
    if context_query.casefold() in {'', 'position', 'the role', 'candidate', 'candidates'}:
        context_query = query
    context_query = context_query[:1000]
    cur.execute(
        f"""SELECT id, filename, folder, file_size, content_type,
                   extracted_text, text_length, 1 - (embedding <=> %s::vector) AS vector_score,
                   GREATEST(ts_rank_cd(to_tsvector('simple', coalesce(extracted_text, '')),
                                       websearch_to_tsquery('simple', %s)),
                            ts_rank_cd(to_tsvector('simple', source_email_context),
                                       websearch_to_tsquery('simple', %s)),
                            ts_rank_cd(to_tsvector('simple', source_email_context),
                                       websearch_to_tsquery('simple', %s))) AS lexical_score,
                   candidate_years, candidate_location, candidate_languages,
                   candidate_skills, profile_source, storage_bucket, TRUE AS email_context_match
            FROM resume_embeddings
            WHERE embedding IS NOT NULL AND {scope_sql}
              AND source_email_metadata->>'association' = 'single_resume'
              AND source_email_metadata->>'purpose' = 'retrieval_only'
              AND to_tsvector('simple', source_email_context) @@
                  (websearch_to_tsquery('simple', %s) || websearch_to_tsquery('simple', %s))
            ORDER BY GREATEST(ts_rank_cd(to_tsvector('simple', source_email_context),
                                        websearch_to_tsquery('simple', %s)),
                              ts_rank_cd(to_tsvector('simple', source_email_context),
                                        websearch_to_tsquery('simple', %s))) DESC,
                     embedding <=> %s::vector, id
            LIMIT %s""",
        (_vec_lit(qvec), query[:1000], query[:1000], context_query, *scope_params,
         query[:1000], context_query, query[:1000], context_query, _vec_lit(qvec), int(limit)),
    )
    by_id = {row['id']: row for row in rows}
    for value in cur.fetchall():
        row = _row_tuple_to_dict(value)
        existing = by_id.get(row['id'])
        if existing is None:
            rows.append(row)
            by_id[row['id']] = row
        else:
            existing['email_context_match'] = True
            existing['lexical_score'] = max(float(existing.get('lexical_score') or 0), row['lexical_score'])
    return rows


def _extract_text_from_file(path: Path) -> str:
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            try:
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    return "\n".join((p.extract_text() or "") for p in pdf.pages)[:80_000]
            except Exception:
                from pypdf import PdfReader
                reader = PdfReader(str(path))
                return "\n".join((p.extract_text() or "") for p in reader.pages)[:80_000]
        if ext in (".docx", ".doc"):
            if not validate_docx_archive(path)[0]:
                return ""
            from docx import Document as DocxDocument
            doc = DocxDocument(str(path))
            parts = [paragraph.text for paragraph in doc.paragraphs]
            length = sum(len(part) + 1 for part in parts)
            for table in doc.tables:
                for row in table.rows:
                    if length >= 80_000:
                        break
                    text = ' | '.join(cell.text for cell in row.cells if cell.text.strip())
                    parts.append(text)
                    length += len(text) + 1
                if length >= 80_000:
                    break
            return "\n".join(parts)[:80_000]
        if ext in (".txt", ".md"):
            return path.read_text(encoding="utf-8", errors="ignore")[:80_000]
    except Exception:
        return ""
    return ""


def _paths_for_uri(uri: str) -> tuple[str, list[Path]]:
    parsed = urlparse(uri or "")
    storage_root = Path(os.environ.get("SMARTHR_STORAGE_ROOT", "/app/storage")).resolve()
    from .storage_shim import _contained_path
    if parsed.scheme != "gs" or not parsed.netloc:
        raise ValueError("Indexed documents require a bucket-qualified gs:// URI.")
    bucket = _contained_path(storage_root, parsed.netloc)
    key = parsed.path.lstrip("/")
    return key, [_contained_path(bucket, key)]


@dataclass(frozen=True)
class IndexOperation:
    name: str
    indexed: bool = False
    error_code: str = ""


MAX_RESUME_EMBED_BATCH = 8


@dataclass(frozen=True)
class _IndexEntry:
    path: Path
    filename: str
    folder: str
    storage_bucket: str
    content_type: str
    company_id: Optional[int]
    text: str
    email_context: Any

    @property
    def searchable(self) -> bool:
        return bool(self.text and len(self.text) >= 30)


def _prepare_document_embedding(document: Document) -> Optional[_IndexEntry]:
    content = getattr(document, "content", None)
    uri = getattr(content, "uri", "") if content else ""
    key, candidates = _paths_for_uri(uri)
    path = next((p for p in candidates if p.is_file()), None)
    if path is None:
        return None

    text = _extract_text_from_file(path)
    struct = document.struct_data or {}
    email_context = None
    if struct.get('source_email') is not None:
        from services.email_context import validated_context
        email_context = validated_context(struct['source_email'])
    # This column is storage identity, not a label: metadata joins, conflict keys
    # and search-result URIs must all refer to the actual stored object.
    filename = Path(key or path.name).name
    folder = Path(key).parent.as_posix() if key and len(Path(key).parts) > 1 else ""
    storage_bucket = urlparse(uri).netloc
    ctype = (getattr(content, "mime_type", "") if content else "") or mimetypes.guess_type(str(path))[0] or path.suffix.lstrip(".")

    company_id = None
    try:
        raw_company_id = struct.get("company_id")
        if raw_company_id and str(raw_company_id).lower() != "system":
            company_id = int(raw_company_id)
    except Exception:
        company_id = None

    return _IndexEntry(path, filename, folder, storage_bucket, ctype, company_id, text, email_context)


def _write_document_embedding(entry: _IndexEntry, vec: Optional[List[float]], document_id: str = "", *, cursor=None) -> IndexOperation:
    path, filename, folder = entry.path, entry.filename, entry.folder
    storage_bucket, ctype, company_id = entry.storage_bucket, entry.content_type, entry.company_id
    text, email_context = entry.text, entry.email_context
    profile = profile_from_text(text, source="text_incremental")

    pool = _get_pool() if cursor is None else None
    conn = pool.getconn() if pool is not None else None
    try:
        with (conn.cursor() if conn is not None else nullcontext(cursor)) as cur:
            _ensure_advanced_search_schema(cur)
            if vec is not None:
                cur.execute(
                    """
                    INSERT INTO resume_embeddings
                        (filename, folder, company_id, storage_bucket, file_size, content_type,
                         extracted_text, text_length, embedding,
                         candidate_years, candidate_location,
                         candidate_languages, candidate_skills, profile_source,
                         profile_updated_at, embedded_at, embed_model)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector,
                            %s, NULLIF(%s, ''), %s, %s, %s, NOW(), NOW(), %s)
                    ON CONFLICT (storage_bucket, folder, filename, (COALESCE(company_id, 0))) DO UPDATE SET
                        folder = EXCLUDED.folder,
                        company_id = EXCLUDED.company_id,
                        file_size = EXCLUDED.file_size,
                        content_type = EXCLUDED.content_type,
                        extracted_text = EXCLUDED.extracted_text,
                        text_length = EXCLUDED.text_length,
                        embedding = EXCLUDED.embedding,
                        candidate_years = EXCLUDED.candidate_years,
                        candidate_location = EXCLUDED.candidate_location,
                        candidate_languages = EXCLUDED.candidate_languages,
                        candidate_skills = EXCLUDED.candidate_skills,
                        profile_source = EXCLUDED.profile_source,
                        profile_updated_at = NOW(),
                        embedded_at = NOW(),
                        embed_model = EXCLUDED.embed_model,
                        extraction_error = NULL
                    """,
                    (
                        filename, folder, company_id, storage_bucket, path.stat().st_size, ctype,
                        text.replace("\x00", ""), len(text),
                        _vec_lit(vec),
                        profile.get("candidate_years"),
                        profile.get("candidate_location") or "",
                        profile.get("candidate_languages") or [],
                        profile.get("candidate_skills") or [],
                        profile.get("profile_source") or "text_incremental",
                        os.environ.get("SMARTHR_EMBED_MODEL", "all-MiniLM-L6-v2"),
                    ),
                )
            else:
                cur.execute(
                    """
                    INSERT INTO resume_embeddings
                        (filename, folder, company_id, storage_bucket, file_size, content_type,
                         extracted_text, text_length, extraction_error,
                         profile_source, profile_updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, '', 0, 'no_text_extracted',
                            'text_incremental', NOW())
                    ON CONFLICT (storage_bucket, folder, filename, (COALESCE(company_id, 0))) DO UPDATE SET
                        folder = EXCLUDED.folder,
                        company_id = EXCLUDED.company_id,
                        file_size = EXCLUDED.file_size,
                        content_type = EXCLUDED.content_type,
                        extracted_text = '',
                        text_length = 0,
                        embedding = NULL,
                        candidate_years = NULL,
                        candidate_location = NULL,
                        candidate_languages = NULL,
                        candidate_skills = NULL,
                        extraction_error = EXCLUDED.extraction_error,
                        profile_updated_at = NOW()
                    """,
                    (filename, folder, company_id, storage_bucket, path.stat().st_size, ctype),
                )
            from services.resume_filters import tags_from_text
            cur.execute('''UPDATE resume_embeddings SET search_tags=%s
                WHERE storage_bucket=%s AND folder=%s AND filename=%s AND company_id IS NOT DISTINCT FROM %s''',
                        (tags_from_text(text), storage_bucket, folder, filename, company_id))
            if email_context is not None:
                context_text, metadata = email_context
                cur.execute('''UPDATE resume_embeddings SET source_email_context=%s,source_email_metadata=%s::jsonb
                    WHERE storage_bucket=%s AND folder=%s AND filename=%s AND company_id IS NOT DISTINCT FROM %s''',
                            (context_text, json.dumps(metadata), storage_bucket, folder, filename, company_id))
        if conn is not None:
            conn.commit()
    except Exception:
        if conn is not None:
            conn.rollback()
        raise
    finally:
        if pool is not None:
            pool.putconn(conn)
    return IndexOperation(
        f"local/operations/create_document_{document_id or filename}",
        indexed=vec is not None,
        error_code="" if vec is not None else "no_searchable_text",
    )


def _index_failure(code: str) -> IndexOperation:
    return IndexOperation(f"local/operations/create_document_{code}", error_code=code)


def _upsert_document_embedding(document: Document, document_id: str = "") -> IndexOperation:
    entry = _prepare_document_embedding(document)
    if entry is None:
        return IndexOperation("local/operations/create_document_missing_file", error_code="source_missing")
    return _write_document_embedding(entry, _embed_query(entry.text) if entry.searchable else None, document_id)


def _batch_embeddings(texts):
    model = vertexai_shim.language_models.TextEmbeddingModel.from_pretrained('all-MiniLM-L6-v2')
    results = [result.values for result in model.get_embeddings(texts)]
    if len(results) != len(texts) or any(len(vec) != 384 or not all(map(math.isfinite, vec)) for vec in results):
        raise ValueError('Invalid resume embedding batch output')
    return results


def embed_resume_entries(entries):
    """Canonical embeddings before an atomic managed-worker fallback commit."""
    ready = [i for i, entry in enumerate(entries) if entry is not None and entry.searchable]
    vectors = [None] * len(entries)
    if len(ready) > 1:
        try:
            for i, vector in zip(ready, _batch_embeddings([entries[i].text for i in ready]), strict=True):
                vectors[i] = vector
            return vectors
        except Exception as exc:
            logging.getLogger(__name__).warning('Resume batch embedding fell back: %s', type(exc).__name__)
    for i in ready:
        vectors[i] = _embed_query(entries[i].text)
    return vectors


def index_resume_batch(documents: list[Document]) -> list[IndexOperation]:
    """Embed a bounded group while retaining independent results and writes."""
    if not 1 <= len(documents) <= MAX_RESUME_EMBED_BATCH:
        raise ValueError('Invalid local resume batch size')
    outcomes = [_index_failure('indexing_failed')] * len(documents)
    entries = {}
    for i, document in enumerate(documents):
        try:
            entry = _prepare_document_embedding(document)
            if entry is None:
                outcomes[i] = _index_failure('source_missing')
            else:
                entries[i] = entry
        except Exception as exc:
            logging.getLogger(__name__).warning('Batch resume preparation failed: %s', type(exc).__name__)

    ready = [i for i, entry in entries.items() if entry.searchable]
    vectors = {}
    if len(ready) > 1:
        try:
            results = _batch_embeddings([entries[i].text for i in ready])
            vectors = dict(zip(ready, results, strict=True))
        except Exception as exc:
            logging.getLogger(__name__).warning('Resume batch embedding fell back: %s', type(exc).__name__)

    for i, entry in entries.items():
        try:
            vec = vectors[i] if i in vectors else _embed_query(entry.text) if entry.searchable else None
            outcomes[i] = _write_document_embedding(entry, vec, documents[i].id)
        except Exception as exc:
            logging.getLogger(__name__).warning('Batch resume indexing failed: %s', type(exc).__name__)
    return outcomes


def _tenant_scope(filter_str: str) -> tuple[str, list]:
    if not filter_str:
        return "TRUE", []  # Internal/default datastore and super-admin access.
    match = re.fullmatch(r'company_id: ANY\("([1-9][0-9]*)"\)', filter_str)
    if not match:
        raise ValueError("Unsupported search filter; refusing an unscoped query.")
    return "company_id = %s", [int(match.group(1))]


def _vector_search(query: str, page_size: int = 10,
                   filter_str: str = "", folder_filters=None, resume_filters=None,
                   criteria_query=None, profile_preview=False, email_context_query=None) -> List[Dict[str, Any]]:
    """Run pgvector ANN search; return list of dicts shaped like Discovery results."""
    scope_sql, scope_params = _tenant_scope(filter_str)
    from services.resume_folders import folder_sql
    selected_sql, selected_params = folder_sql(folder_filters)
    scope_sql = f'({scope_sql}) AND {selected_sql}'
    scope_params.extend(selected_params)
    from services.resume_filters import filters_sql
    filtered_sql, filtered_params = filters_sql(resume_filters)
    scope_sql += f' AND ({filtered_sql})'
    scope_params.extend(filtered_params)
    email_scope_sql, email_scope_params = scope_sql, tuple(scope_params)
    source_sql, source_params = 'resume_embeddings', []
    scoped_scan = bool(folder_filters or resume_filters or profile_preview)
    if scoped_scan:
        # Rank the complete selected subset. An ANN index can otherwise filter
        # after its global nearest-neighbour pool and miss eligible folder CVs.
        source_sql = f'(SELECT * FROM resume_embeddings WHERE {scope_sql} OFFSET 0) AS scoped_resumes'
        source_params, scope_params, scope_sql = scope_params, [], 'TRUE'
    if not query.strip():
        return []
    qvec = _embed_query(retrieval_text(query))
    if isinstance(email_context_query, str) and email_context_query:
        email_context_query = retrieval_text(email_context_query)
    criteria = parse_search_criteria(query if criteria_query is None else criteria_query)
    pool_size = _candidate_pool_size(page_size, not criteria.is_empty())
    pool = _get_pool()
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            if profile_preview:
                cur.execute("SET LOCAL statement_timeout = '10000ms'")
            # Keep the lightweight path for semantic-only searches, but hard
            # criteria require profile evaluation even when hybrid ranking is off.
            if not ADVANCED_SEARCH_ENABLED and criteria.is_empty() and not profile_preview:
                cur.execute(
                    f"""
                    SELECT id, filename, folder, file_size, content_type,
                           extracted_text, text_length,
                           1 - (embedding <=> %s::vector) AS score, storage_bucket
                      FROM {source_sql}
                     WHERE embedding IS NOT NULL AND {scope_sql}
                     ORDER BY embedding <=> %s::vector
                     LIMIT %s
                    """,
                    (_vec_lit(qvec), *source_params, *scope_params, _vec_lit(qvec), int(page_size or 10)),
                )
                rows = cur.fetchall()
                light_rows = [
                    {
                        "id": str(r[0]),
                        "filename": r[1],
                        "folder": r[2],
                        "file_size": r[3],
                        "content_type": r[4],
                        "text": r[5] or "",
                        "text_length": r[6] or 0,
                        "score": float(r[7] or 0.0),
                        "storage_bucket": r[8],
                    }
                    for r in rows
                ]
                light_rows = _add_email_context_rows(cur, light_rows, query=query, qvec=qvec,
                    scope_sql=email_scope_sql, scope_params=email_scope_params, limit=pool_size,
                    email_query=email_context_query)
                return _rank_rows(light_rows, query, int(page_size or 10), criteria=criteria)

            # Cosine distance uses the HNSW vector_cosine_ops index. In
            # advanced mode we pull a deeper semantic pool, add full-text rank
            # and structured-profile signals, then trim in Python.
            cur.execute(
                f"""
                WITH semantic AS (
                    SELECT id, filename, folder, file_size, content_type,
                           extracted_text, text_length,
                           1 - (embedding <=> %s::vector) AS vector_score,
                           candidate_years, candidate_location,
                           candidate_languages, candidate_skills, profile_source, storage_bucket
                      FROM {source_sql}
                     WHERE embedding IS NOT NULL AND {scope_sql}
                     ORDER BY embedding <=> %s::vector
                     LIMIT %s
                )
                SELECT id, filename, folder, file_size, content_type,
                       extracted_text, text_length,
                       vector_score,
                       CASE WHEN %s THEN 0::real ELSE ts_rank_cd(
                           to_tsvector('simple', coalesce(extracted_text, '')),
                           websearch_to_tsquery('simple', %s)
                       ) END AS lexical_score,
                       candidate_years, candidate_location,
                       candidate_languages, candidate_skills, profile_source, storage_bucket
                  FROM semantic
                """,
                (_vec_lit(qvec), *source_params, *scope_params, _vec_lit(qvec), int(pool_size),
                 profile_preview and criteria.is_empty(), query[:1000]),
            )
            rows = cur.fetchall()
            # OFFSET 0 forces the scoped subset to be ranked in full. If it
            # didn't fill the pool, the supplemental query could only repeat
            # these IDs. Never assume this for a global approximate scan.
            exhausted_scope = scoped_scan and len(rows) < pool_size
            if not criteria.is_empty() and not exhausted_scope:
                where_sql, where_params = _criteria_sql_where(criteria)
                supplemental_limit = max(pool_size, page_size * 20)
                cur.execute(
                    f"""
                    SELECT id, filename, folder, file_size, content_type,
                           extracted_text, text_length,
                           1 - (embedding <=> %s::vector) AS vector_score,
                           ts_rank_cd(
                               to_tsvector('simple', coalesce(extracted_text, '')),
                               websearch_to_tsquery('simple', %s)
                           ) AS lexical_score,
                           candidate_years, candidate_location,
                           candidate_languages, candidate_skills, profile_source, storage_bucket
                      FROM {source_sql}
                     WHERE {where_sql} AND {scope_sql}
                     ORDER BY embedding <=> %s::vector
                     LIMIT %s
                    """,
                    (
                        _vec_lit(qvec),
                        query[:1000],
                        *source_params,
                        *where_params,
                        *scope_params,
                        _vec_lit(qvec),
                        int(supplemental_limit),
                    ),
                )
                seen_ids = {r[0] for r in rows}
                rows = list(rows)
                for row in cur.fetchall():
                    if row[0] not in seen_ids:
                        rows.append(row)
                        seen_ids.add(row[0])
            row_dicts = [_row_tuple_to_dict(r) for r in rows]
            if not profile_preview:
                row_dicts = _add_email_context_rows(cur, row_dicts, query=query, qvec=qvec,
                    scope_sql=email_scope_sql, scope_params=email_scope_params, limit=pool_size,
                    email_query=email_context_query)
        return _rank_rows(row_dicts, query, int(page_size or 10), criteria=criteria)
    finally:
        conn.rollback()
        pool.putconn(conn)


def _row_to_result(row: Dict[str, Any]) -> _Result:
    file_key = "/".join(part for part in (row.get("folder", "legacy"), row.get("filename", "")) if part)
    bucket = row.get("storage_bucket") or os.environ.get("GCS_BUCKET_NAME", "smarthr-prod-2026-resume-storage")
    gs_uri = f"gs://{bucket}/{file_key}"
    text = row.get("text") or ""
    snippet = (text[:300] + "…") if len(text) > 300 else text
    derived = {
        "link": gs_uri,
        "snippets": [{"snippet": snippet, "snippet_status": "SUCCESS"}],
        "extractive_segments": [{"content": snippet}] if snippet else [],
    }
    struct = {
        "filename": row.get("filename"),
        "file_path": file_key,
        "gcs_uri": gs_uri,
        "candidate_profile": row.get("candidate_profile") or {},
        "criteria_match_preview": row.get("criteria_match_preview") or {},
        "criteria_profile_status": row.get("criteria_profile_status") or "",
        "email_context_match": bool(row.get('email_context_match')),
    }
    doc = Document(
        id=row["id"],
        name=f"local/documents/{row['id']}",
        struct_data=struct,
        derived_struct_data=derived,
        content=_ContentInner(uri=gs_uri, mime_type=row.get("content_type") or ""),
    )
    return _Result(id=row["id"], document=doc, relevance_score=row.get("score", 0.0))


# ---------- Clients ----------

class SearchServiceClient:
    def __init__(self, *args, **kwargs):
        pass

    def search(self, request: SearchRequest, **kwargs) -> _SearchResponse:
        rows = _vector_search(query=request.query, page_size=request.page_size,
                              filter_str=getattr(request, "filter", "") or "",
                              folder_filters=getattr(request, 'folder_filters', None),
                              resume_filters=getattr(request, 'resume_filters', None),
                              criteria_query=getattr(request, 'criteria_query', None),
                              email_context_query=getattr(request, 'email_context_query', None))
        return _SearchResponse(
            results=[_row_to_result(r) for r in rows],
            total_size=len(rows),
            summary=None,
        )


class DocumentServiceClient:
    def __init__(self, *args, **kwargs):
        pass

    def create_document(self, request: CreateDocumentRequest = None, **kwargs):
        try:
            if request and request.document:
                return _upsert_document_embedding(
                    request.document,
                    document_id=getattr(request, "document_id", "") or getattr(request.document, "id", ""),
                )
        except Exception:
            return IndexOperation("local/operations/create_document_failed", error_code="indexing_failed")
        return IndexOperation("local/operations/create_document_invalid", error_code="invalid_document")


class DataStoreServiceClient:
    def __init__(self, *args, **kwargs):
        pass

    def list_data_stores(self, parent: str = "", **kwargs):
        # Return a single "local" datastore.
        return [DataStore(name=f"{parent}/dataStores/smarthr-local",
                          display_name="smarthr-local")]

    def create_data_store(self, parent: str = "", data_store: DataStore = None,
                          data_store_id: str = "", **kwargs):
        class _LRO:
            name = f"local/operations/create_datastore_{data_store_id}"

            def result(self, timeout=None):
                return DataStore(name=f"{parent}/dataStores/{data_store_id}",
                                 display_name=data_store_id)
        return _LRO()
