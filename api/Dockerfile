FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY api/pyproject.toml ./api/
RUN uv sync --frozen --package api --no-dev --no-install-workspace

COPY api/alembic.ini ./api/
COPY api/alembic/ ./api/alembic/
COPY api/app/ ./api/app/

WORKDIR /app/api
CMD ["sh", "-c", "uv run --frozen --package api alembic upgrade head && uv run --frozen --package api uvicorn app.main:app --host 0.0.0.0 --port 8000"]
