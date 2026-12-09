# The harness backend: one image for the API, the Celery worker and Celery Beat (the command
# picks which). Build from the repository root:
#   docker build -f docs/deployment/docker/api.Dockerfile -t t2s-api:<tag> .
# Settings come from the environment (every .env key) and secrets from SECRETS_DIR (P10.4);
# nothing is baked in. See docs/deployment/docker-commands.md.

FROM python:3.14-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
# dependencies first, so a code change reuses this layer
COPY pyproject.toml uv.lock ./
COPY adapters/ ./adapters/
RUN uv sync --frozen --all-packages --no-dev --no-install-workspace --no-editable
COPY harness/ ./harness/
COPY app/ ./app/
COPY README.md ./
# installed as packages, not editable links into /src (which the final image does not have)
RUN uv sync --frozen --all-packages --no-dev --no-editable
# FastEmbed models (VECTOR_DENSE_MODEL, VECTOR_SPARSE_MODEL) are fetched once here, so the
# VM needs no internet access at run time. Keep the names in step with the settings.
ARG DENSE_MODEL=BAAI/bge-small-en-v1.5
ARG SPARSE_MODEL=Qdrant/bm25
RUN /opt/venv/bin/python -c "from fastembed import TextEmbedding, SparseTextEmbedding; \
TextEmbedding(model_name='${DENSE_MODEL}', cache_dir='/opt/fastembed'); \
SparseTextEmbedding(model_name='${SPARSE_MODEL}', cache_dir='/opt/fastembed')"

FROM python:3.14-slim
RUN useradd --system --uid 10001 --home /app t2s
COPY --from=build /opt/venv /opt/venv
COPY --from=build /opt/fastembed /opt/fastembed
WORKDIR /app
# what the app reads at run time: prices, policies, rules, skills, forecast series and the
# semantic store (mounted as a volume in production, because certification writes to it)
COPY config/ ./config/
COPY governance/ ./governance/
COPY insights/ ./insights/
COPY laya/ ./laya/
COPY forecast/ ./forecast/
COPY skills/ ./skills/
COPY semantic/ ./semantic/
RUN mkdir -p /app/.cache /app/semantic/cube_model && chown -R t2s /app
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    API_HOST=0.0.0.0 \
    VECTOR_MODEL_CACHE_DIR=/opt/fastembed
USER t2s
EXPOSE 8080
# the API; the worker and Beat override the command (docker-commands.md)
CMD ["python", "-m", "app"]
