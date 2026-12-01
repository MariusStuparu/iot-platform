FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY weather-bridge/pyproject.toml ./weather-bridge/
RUN uv sync --frozen --package weather-bridge --no-dev --no-install-workspace

COPY weather-bridge/src/ ./weather-bridge/src/
RUN uv sync --frozen --package weather-bridge --no-dev

WORKDIR /app/weather-bridge
CMD ["uv", "run", "--frozen", "--no-sync", "--package", "weather-bridge", "python", "-m", "src.main"]
