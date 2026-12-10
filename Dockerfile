FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY shared ./shared
COPY services ./services
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
RUN uv sync --frozen --extra inference --no-editable --no-cache

RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin indywatch
USER 1000:1000
EXPOSE 8080 8081 8082