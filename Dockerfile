FROM python:3.11-slim

# Deno: yt-dlp's EJS layer needs an external JS runtime (>=2.3.0) to
# solve YouTube's player JS challenge. Copied from the official bin
# image so we don't drag curl/unzip into the runtime layer. Pinned for
# reproducibility — bump the tag if a future Deno breaks the EJS API.
COPY --from=denoland/deno:bin-2.8.1 /deno /usr/local/bin/deno

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Deno cache on the bind-mounted data dir so compiled EJS scripts
# persist across rebuilds (same persistence pattern as HF_HOME).
ENV DENO_DIR=/app/data/deno_cache

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential libxml2-dev libxslt1-dev git \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Local AI models (CPU torch + sentence-transformers, multi-GB) are OFF by
# default (2026-12-23): LOCAL_RERANKER_ENABLED=0 and EMBED_BACKEND=gemini
# on the VM, and both code paths fall back to Gemini when the import
# fails. Dropping them shrinks the image ~1.5-2GB and removes the
# pytorch.org download from cold builds (the 12-20 disk-full rebuild).
# To bring them back: build with WITH_LOCAL_MODELS=1 (docker-compose
# `build: {context: ., args: {WITH_LOCAL_MODELS: "1"}}`), then re-enable
# the env flags. torch stays BEFORE any COPY so its layer cache survives
# code pushes; CPU index avoids the 1-2GB nvidia-cuda-* wheels.
ARG WITH_LOCAL_MODELS=0
RUN pip install --upgrade pip && \
    if [ "$WITH_LOCAL_MODELS" = "1" ]; then \
        pip install --retries 10 --timeout 180 \
            --index-url https://download.pytorch.org/whl/cpu torch; \
    fi

COPY pyproject.toml ./
# Project deps in their own layer: re-runs when pyproject.toml changes,
# but never re-downloads torch above.
RUN if [ "$WITH_LOCAL_MODELS" = "1" ]; then pip install ".[local-models,finance-tools]"; \
    else pip install ".[finance-tools]"; fi

COPY src ./src

# Best-effort refresh to the latest yt-dlp *nightly* on every deploy.
# YouTube breaks the extractor every few months and the stable channel
# lags by weeks; nightly carries the fix first. This RUN sits AFTER
# `COPY src` so its layer cache busts on every code push — each
# auto-deploy then self-heals YouTube without a manual pin bump.
# `|| true` keeps a transient PyPI hiccup or a yanked nightly from
# failing the whole deploy: we just keep the [default] floor pinned in
# pyproject.toml until the next build succeeds.
RUN pip install -U --pre "yt-dlp[default]" || true

CMD ["python", "-m", "src.bot"]
