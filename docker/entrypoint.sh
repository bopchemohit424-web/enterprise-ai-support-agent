#!/bin/sh
set -eu
umask 077

# The local container always uses offline intent classification.
unset GROQ_API_KEY
export SUPPORT_LLM_PROVIDER=fake

case "${1:-serve}" in
    prepare)
        mkdir -p "$SUPPORT_RAG_DIR/onnx"
        if [ ! -e "$SUPPORT_RAG_DIR/onnx/models" ]; then
            ln -s /opt/relay-models/onnx/models "$SUPPORT_RAG_DIR/onnx/models"
        fi
        /opt/api/bin/python -m alembic upgrade head
        exec /opt/rag/bin/python -m app.rag ingest
        ;;
    seed-demo)
        exec /opt/api/bin/python -m app.seed
        ;;
    serve)
        if [ ! -f "$SUPPORT_DB_PATH" ] || [ ! -f "$SUPPORT_RAG_DIR/onnx/active-index" ]; then
            echo 'Run docker compose run --rm relay prepare before starting Relay.' >&2
            exit 1
        fi
        exec /opt/api/bin/python -m uvicorn relay_container:app --host 0.0.0.0 --port 8000 --workers 1 --no-proxy-headers
        ;;
    benchmark)
        exec /opt/rag/bin/python -m app.rag evaluate
        ;;
    verify)
        SUPPORT_RAG_WORKER=0 SUPPORT_ONNX_CHAT_TEST=1 /opt/api/bin/python -m pytest -q -p no:cacheprovider
        exec /opt/rag/bin/python -m pytest -q -p no:cacheprovider tests/test_rag_integration.py
        ;;
    *)
        echo 'Expected one of: prepare, seed-demo, serve, benchmark, verify' >&2
        exit 2
        ;;
esac
