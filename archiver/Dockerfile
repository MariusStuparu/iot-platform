FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY archiver/pyproject.toml ./archiver/
RUN uv sync --frozen --package archiver --no-dev --no-install-workspace

COPY archiver/src/ ./archiver/src/

WORKDIR /app/archiver
CMD ["uv", "run", "--frozen", "--package", "archiver", "python", "-m", "src.main"]
