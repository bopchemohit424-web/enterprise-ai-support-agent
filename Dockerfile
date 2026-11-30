# syntax=docker/dockerfile:1
FROM python:3.14.4-slim-bookworm@sha256:fc74d22ffd0d5ac395a4b7bdda75a4539758862c49ebf3005647084631e63789 AS base
WORKDIR /opt/relay
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1

FROM base AS build
COPY docker/locks/api-linux.txt /tmp/api.txt
COPY docker/locks/rag-linux.txt /tmp/rag.txt
RUN python -m venv /opt/api && python -m venv /opt/rag \
    && /opt/api/bin/pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/api.txt \
    && /opt/rag/bin/pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/rag.txt \
    && /opt/api/bin/pip check && /opt/rag/bin/pip check
COPY app ./app
RUN HF_HOME=/tmp/huggingface SUPPORT_RAG_DIR=/opt/relay-models SUPPORT_RAG_BACKEND=onnx \
    /opt/rag/bin/python -m app.rag download-model \
    && rm -rf /tmp/huggingface /opt/relay-models/onnx/models/*/.cache

FROM base AS runtime
ENV HOME=/tmp HF_HUB_OFFLINE=1 SUPPORT_RAG_BACKEND=onnx SUPPORT_RAG_WORKER=1 \
    SUPPORT_RAG_PYTHON=/opt/rag/bin/python SUPPORT_RAG_DIR=/data/rag \
    SUPPORT_DB_PATH=/data/commerce/support.sqlite3 SUPPORT_LLM_PROVIDER=fake
COPY --from=build /opt/api /opt/api
COPY --from=build /opt/rag /opt/rag
COPY --from=build /opt/relay-models /opt/relay-models
COPY --from=build /opt/relay/app ./app
COPY alembic.ini ./alembic.ini
COPY migrations ./migrations
COPY policies ./policies
COPY evaluations ./evaluations
COPY docker/asgi.py ./relay_container.py
COPY docker/render_seed.py ./relay_render_seed.py
COPY --chmod=0555 docker/entrypoint.sh /usr/local/bin/relay-entrypoint
RUN install -d -m 0700 -o 10001 -g 10001 /data/commerce /data/rag
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["/usr/local/bin/relay-entrypoint"]
CMD ["serve"]

FROM runtime AS test
USER 0:0
COPY docker/locks/test-linux.txt /tmp/test.txt
RUN /opt/api/bin/pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/test.txt \
    && /opt/rag/bin/pip install --no-cache-dir --only-binary=:all: --require-hashes -r /tmp/test.txt \
    && /opt/api/bin/pip check && /opt/rag/bin/pip check
COPY tests ./tests
USER 10001:10001

FROM runtime AS relay
