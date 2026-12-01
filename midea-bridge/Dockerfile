FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY midea-bridge/pyproject.toml ./midea-bridge/
RUN uv sync --frozen --package midea-bridge --no-dev --no-install-workspace

COPY midea-bridge/src/ ./midea-bridge/src/

WORKDIR /app/midea-bridge
CMD ["uv", "run", "--frozen", "--package", "midea-bridge", "python", "-m", "src.main"]
