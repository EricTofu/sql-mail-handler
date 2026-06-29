FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml ./
# Install runtime + dev deps into /opt/venv (outside /app so a runtime
# bind-mount of the source tree does not hide them). --no-install-project
# avoids needing a build backend for our flat-module project.
RUN uv sync --no-install-project --group dev
