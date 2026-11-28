# syntax=docker/dockerfile:1
# Kestrel IT Equipment Assistant: one image, two containers (compose.yaml).
#   build:  docker build -t kestrel-it-assistant .
#   check:  docker run --rm -e KESTREL_MCP_SIGNING_KEY=... -e KESTREL_LLM_PROVIDER=fake \
#             kestrel-it-assistant python -m kestrel.check
# CPU-only torch on Linux comes from the lock (pyproject's pytorch-cpu index). The two
# retrieval models are fetched at their pinned commits here, so nothing downloads at run time.

ARG PYTHON=python:3.12-slim
ARG UV=ghcr.io/astral-sh/uv:0.12.24

FROM ${UV} AS uv

FROM ${PYTHON} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    HF_HOME=/opt/hf
WORKDIR /app
# Dependencies first, so a source change doesn't reinstall torch.
COPY pyproject.toml uv.lock .python-version README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev
COPY config ./config
COPY scripts/fetch_models.py ./scripts/
RUN /app/.venv/bin/python scripts/fetch_models.py && chmod -R a+rX /opt/hf

FROM ${PYTHON}
RUN useradd --system --uid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin kestrel \
    && mkdir /data && chown kestrel /data
WORKDIR /app
COPY --from=build /app/.venv ./.venv
COPY --from=build /opt/hf /opt/hf
COPY src ./src
COPY app ./app
COPY config ./config
COPY data ./data
COPY policy ./policy
COPY prompts ./prompts
COPY scripts/reindex.py scripts/verify_ledger.py ./scripts/
COPY .streamlit ./.streamlit
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    KESTREL_DATA_DIR=/data \
    KESTREL_DOTENV=/dev/null
USER kestrel
VOLUME ["/data"]
CMD ["python", "-m", "kestrel.check"]
