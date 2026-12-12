# syntax=docker/dockerfile:1
# Immagine del servizio: solo codice e dipendenze. Niente segreti (arrivano da file montati
# in /run/secrets), niente dati (volume), niente configurazione delle aziende (montata in
# sola lettura): vedi .dockerignore e docs/DEPLOY.md.

FROM ghcr.io/astral-sh/uv:0.13.0 AS uv

# --- dipendenze --------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .

# --- esecuzione --------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm
# tzdata: ora di Roma; client di PostgreSQL 17 (PGDG): pg_dump e pg_restore per il backup.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata ca-certificates curl gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] \
https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-17 \
    && apt-get purge -y curl gnupg && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin sollecito
WORKDIR /app
COPY --from=build /app /app
# Dati (archivio dei file importati, caricamenti) e backup: volumi dell'utente del servizio.
RUN install -d -o sollecito -g sollecito /app/data /backup
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 SOLLECITO_LOG=json \
    SOLLECITO_PG_BIN=/usr/lib/postgresql/17/bin TZ=Europe/Rome
USER sollecito
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]
# Il proxy HTTPS è sulla VM e la porta è pubblicata solo su 127.0.0.1 (deploy/compose.yaml):
# le intestazioni del proxy si accettano da chiunque arrivi al container.
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
