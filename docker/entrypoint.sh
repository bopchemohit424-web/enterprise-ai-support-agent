#!/bin/sh
set -eu
umask 077

# The local container always uses offline intent classification.
unset GROQ_API_KEY
export SUPPORT_LLM_PROVIDER=fake

prepare_paths() {
    mkdir -p "$SUPPORT_RAG_DIR/onnx"
    if [ ! -e "$SUPPORT_RAG_DIR/onnx/models" ]; then
        ln -s /opt/relay-models/onnx/models "$SUPPORT_RAG_DIR/onnx/models"
    fi
}

case "${1:-serve}" in
    prepare)
        prepare_paths
        /opt/api/bin/python -m alembic upgrade head
        exec /opt/rag/bin/python -m app.rag ingest
        ;;
    seed-demo)
        exec /opt/api/bin/python -m app.seed
        ;;
    serve)
        if [ "${RELAY_RENDER_DEMO:-0}" = 1 ]; then
            demo_dir=$(mktemp -d /tmp/relay-render.XXXXXX)
            export SUPPORT_DB_PATH="$demo_dir/commerce/support.sqlite3" SUPPORT_RAG_DIR="$demo_dir/rag"
            export SUPPORT_RAG_BACKEND=onnx SUPPORT_RAG_WORKER=1 HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1
            /opt/api/bin/python -m alembic upgrade head
            /opt/api/bin/python -m relay_render_seed
            unset RELAY_RENDER_NOVA_PASSWORD RELAY_RENDER_RIVER_PASSWORD
            prepare_paths
            /opt/rag/bin/python -m app.rag ingest
            exec /opt/api/bin/python -m uvicorn relay_container:app --host 0.0.0.0 --port "${PORT:-10000}" --workers 1 --no-proxy-headers --limit-concurrency 16
        fi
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
