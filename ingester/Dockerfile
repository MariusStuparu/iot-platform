FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY ingester/pyproject.toml ./ingester/
RUN uv sync --frozen --package ingester --no-dev --no-install-workspace

COPY ingester/src/ ./ingester/src/

WORKDIR /app/ingester
CMD ["uv", "run", "--frozen", "--package", "ingester", "python", "-m", "src.main"]
