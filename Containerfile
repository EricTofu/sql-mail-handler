FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# pyminizip is a C extension with no wheels on PyPI; it compiles from source,
# so a C toolchain (and the Python headers shipped in this image) are needed.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*

ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml ./
# Install runtime + dev deps into /opt/venv (outside /app so a runtime
# bind-mount of the source tree does not hide them). --no-install-project
# avoids needing a build backend for our flat-module project.
RUN uv sync --no-install-project --group dev
