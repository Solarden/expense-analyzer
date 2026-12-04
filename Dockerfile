# Multi-stage build using uv. Final image runs on linux/arm64 (Raspberry Pi)
# as well as amd64 dev machines.
# trixie, not bookworm: its OpenSSL 3.5 offers the hybrid post-quantum key exchange
# (X25519MLKEM768) on every outbound TLS connection; bookworm's 3.0 has none.
FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim AS base

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

WORKDIR /app

# pg_dump/pg_restore for backup.py against the PostgreSQL server (backups run
# inside this image — the host needs only docker). From PGDG:
# Debian ships an older major, and pg_dump refuses a server NEWER than itself, so
# pin the newest stable major — it dumps any server up to its own version.
# Bump the pin if your server ever moves past it. (DL3008 ignored:
# the major IS pinned; exact deb revisions would rot on every PGDG point release.)
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
         https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc]" \
         "https://apt.postgresql.org/pub/repos/apt trixie-pgdg main" \
         > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-18 \
    && apt-get purge -y curl \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

# Install dependencies FIRST, WITHOUT the project itself, so a later app-source change
# doesn't re-run this or the ~470 MB model bake below. uv.lock pins them for a cached,
# reproducible layer (busted only when pyproject.toml / uv.lock change).
COPY pyproject.toml uv.lock ./
COPY README.md LICENSE ./
RUN uv sync --no-install-project --no-dev

ENV PATH="/app/.venv/bin:$PATH"

# Categorization layer 3: bake the sentence-transformers model into the
# image at build time so the running Pi never reaches the network for it (the
# Chart.js-vendoring principle — fetch once at build, zero egress at runtime). The
# build is the only step allowed to download it; HF_HUB_OFFLINE below makes a
# missing model fail fast at runtime instead of silently phoning home. Pinned to an
# exact commit so the build is reproducible and the weights can't change under us —
# keep the ARGs in sync with EA_EMBEDDINGS_MODEL / EA_EMBEDDINGS_MODEL_REVISION
# (config defaults). Sits ABOVE the app-source COPY (depends only on the synced deps)
# so an alembic or app-source change below doesn't invalidate this ~470 MB layer.
ARG EA_EMBEDDINGS_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
ARG EA_EMBEDDINGS_MODEL_REVISION=e8f8c211226b894fcb81acc59f3b34ba3efd5f42
ENV EA_EMBEDDINGS_MODEL=${EA_EMBEDDINGS_MODEL} \
    EA_EMBEDDINGS_MODEL_REVISION=${EA_EMBEDDINGS_MODEL_REVISION} \
    HF_HOME=/app/.hf-cache
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('${EA_EMBEDDINGS_MODEL}', revision='${EA_EMBEDDINGS_MODEL_REVISION}')"
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

# App source + migrations LAST — the only layers a normal code deploy rebuilds. Deps are
# already synced above, so installing the project itself here is a fast, tiny layer.
COPY src ./src
COPY alembic.ini ./
COPY alembic ./alembic

# Unprivileged at runtime. /data is where the volume mounts; owning the empty directory makes
# a fresh named volume writable, while a bind mount keeps its host owner and needs a chown there.
RUN uv sync --no-dev \
    && install -d -o 10001 -g 10001 /data
USER 10001:10001

EXPOSE 8000

CMD ["uvicorn", "expense_analyzer.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--no-server-header"]
