FROM python:3.14-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY ml-analyst/pyproject.toml ./ml-analyst/
RUN uv sync --frozen --package ml-analyst --no-dev --no-install-workspace

COPY ml-analyst/src/ ./ml-analyst/src/

FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY --from=builder /app /app

WORKDIR /app/ml-analyst
CMD ["uv", "run", "--frozen", "--package", "ml-analyst", "python", "-m", "src.main"]
