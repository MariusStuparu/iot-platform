FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY mailer/pyproject.toml ./mailer/
RUN uv sync --frozen --package mailer --no-dev --no-install-workspace

COPY mailer/src/ ./mailer/src/

WORKDIR /app/mailer
CMD ["uv", "run", "--frozen", "--package", "mailer", "python", "-m", "src.main"]
