FROM rust:1.94.1-slim-bookworm AS rust
FROM python:3.12.7-slim-bookworm AS native
COPY --from=rust /usr/local/cargo /usr/local/cargo
COPY --from=rust /usr/local/rustup /usr/local/rustup
ENV CARGO_HOME=/usr/local/cargo RUSTUP_HOME=/usr/local/rustup PATH=/usr/local/cargo/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir maturin==1.13.3
WORKDIR /native
COPY native/xlsx/ ./
RUN maturin build --release --locked --features python --compatibility off --out /wheels

FROM ghcr.io/astral-sh/uv:0.9.26 AS uv
FROM python:3.12.7-slim-bookworm
COPY --from=uv /uv /usr/local/bin/uv
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-kor \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/veilkit
COPY pyproject.toml uv.lock ./
COPY packages/veilkit/ ./packages/veilkit/
COPY --from=native /wheels/ /wheels/
RUN uv sync --locked --no-dev --no-editable --package veilkit --extra all --extra rocksdb \
    && uv pip install --python .venv/bin/python --no-deps /wheels/*.whl
ENV PATH=/opt/veilkit/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 OMP_THREAD_LIMIT=1
