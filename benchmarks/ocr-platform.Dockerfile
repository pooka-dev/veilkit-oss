FROM ghcr.io/astral-sh/uv:0.9.26 AS uv
FROM python:3.12.7-slim-bookworm
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /opt/veilkit
COPY pyproject.toml uv.lock ./
COPY packages/veilkit/ ./packages/veilkit/
RUN uv sync --locked --no-dev --no-editable --package veilkit --extra ocr
ENV PATH=/opt/veilkit/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 OMP_THREAD_LIMIT=1
