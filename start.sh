#!/bin/bash
set -e

echo "Database connection will be configured based on environment:"
echo "   Local: Direct TCP using DB_HOST/DB_PORT"
echo "   Cloud Run: Unix socket via CLOUD_SQL_CONNECTION_NAME"

echo "Starting FastAPI application..."
workers=${WORKERS:-4}
request_limit=(--limit-max-requests 1000)
case "${SMARTHR_LOCAL_MODE,,}:${USE_CLOUD_TASKS,,}" in
    1:false|1:0|1:no|true:false|true:0|true:no|yes:false|yes:0|yes:no|on:false|on:0|on:no)
        # Keep the VPS queue and embedding model warm without HTTP-request recycling.
        workers=${SMARTHR_VPS_WORKERS:-1}
        request_limit=()
        export HF_HUB_OFFLINE=${HF_HUB_OFFLINE:-1}
        export TRANSFORMERS_OFFLINE=${TRANSFORMERS_OFFLINE:-1}
        ;;
esac
exec uvicorn main:app \
    --host 0.0.0.0 \
    --port ${PORT:-8080} \
    --workers "$workers" \
    --timeout-keep-alive 65 \
    "${request_limit[@]}" \
    --limit-concurrency ${UVICORN_LIMIT_CONCURRENCY:-100} \
    --loop asyncio \
    --log-level info
