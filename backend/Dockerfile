# S0-T2-1 API image. Build context is backend/ (see infra/docker-compose.yml and render.yaml).
# S2-M5-07: Alembic files, $PORT support (Render), optional migrations on start, non-root user.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# alembic.ini + app/db/migrations are needed to run "alembic upgrade" inside the container.
COPY alembic.ini start.sh ./
COPY app ./app

RUN useradd --create-home --uid 10001 appuser && chown -R appuser /app
USER appuser

# Render injects PORT (default 10000). Locally it falls back to 8000.
ENV PORT=8000
EXPOSE 8000

CMD ["sh", "/app/start.sh"]
