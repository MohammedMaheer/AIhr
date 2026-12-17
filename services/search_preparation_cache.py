"""Short-lived PostgreSQL cache for successful, exact job-description preparation."""

import hashlib
import json
import logging

from psycopg2.extras import Json

from services.llm_cache import PreparationCache

logger = logging.getLogger(__name__)
MAX_BYTES = 65536


class DurablePreparationCache:
    def __init__(self, db):
        self.db = db

    def ensure_schema(self):
        with self.db.get_cursor() as (cur, _):
            cur.execute("SET LOCAL lock_timeout = '2s'")
            cur.execute('SELECT pg_advisory_xact_lock(726342)')
            cur.execute('''CREATE TABLE IF NOT EXISTS search_preparation_cache (
                identity text PRIMARY KEY, response jsonb NOT NULL, expires_at timestamptz NOT NULL)''')
            cur.execute('CREATE INDEX IF NOT EXISTS search_preparation_cache_expiry ON search_preparation_cache(expires_at)')

    @staticmethod
    def identity(operation, query, user, prompt):
        if operation not in ('query', 'keywords'):
            return None
        revision = hashlib.sha256(prompt.encode()).hexdigest()
        content = json.dumps(['durable-preparation-v1', revision, query], ensure_ascii=True)
        return PreparationCache.key(operation, content, user, company_preparation=True)

    def get_or_compute(self, key, compute, cacheable):
        if key is None:
            return compute()
        try:
            with self.db.get_cursor() as (cur, _):
                cur.execute("SET LOCAL statement_timeout = '1500ms'")
                cur.execute('SELECT response FROM search_preparation_cache WHERE identity=%s AND expires_at>now()', (key,))
                row = cur.fetchone()
            if row and cacheable(row['response']):
                return row['response']
        except Exception as exc:
            logger.warning('Search preparation cache read unavailable: %s', type(exc).__name__)
            return compute()
        value = compute()
        if not cacheable(value) or len(json.dumps(value).encode()) > MAX_BYTES:
            return value
        try:
            with self.db.get_cursor() as (cur, _):
                cur.execute("SET LOCAL statement_timeout = '1500ms'")
                cur.execute('DELETE FROM search_preparation_cache WHERE expires_at<=now()')
                cur.execute('''INSERT INTO search_preparation_cache (identity,response,expires_at)
                    VALUES (%s,%s,now()+interval '1 hour')
                    ON CONFLICT (identity) DO UPDATE SET response=EXCLUDED.response, expires_at=EXCLUDED.expires_at
                    WHERE search_preparation_cache.expires_at<=now()''', (key, Json(value)))
        except Exception as exc:
            logger.warning('Search preparation cache write unavailable: %s', type(exc).__name__)
        return value
