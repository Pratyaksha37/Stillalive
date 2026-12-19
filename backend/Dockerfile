FROM python:3.12-slim

# pg_dump / pg_restore for backups and migrations
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 stillalive
WORKDIR /app
COPY pyproject.toml alembic.ini ./
COPY alembic ./alembic
COPY stillalive ./stillalive
RUN pip install --no-cache-dir ".[mongo,kms]"

USER stillalive
ENV STILLALIVE_BACKUP_DIR=/data/backups
EXPOSE 8000
CMD ["stillalive", "api"]
