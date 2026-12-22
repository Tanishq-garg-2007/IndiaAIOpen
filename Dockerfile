FROM python:3.13-slim
WORKDIR /app
RUN addgroup --system app && adduser --system --ingroup app app
COPY pyproject.toml /app/pyproject.toml
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt
COPY backend/ /app/backend/
COPY data/ /app/data/
COPY evals/ /app/evals/
RUN chown -R app:app /app
USER app
ENV PYTHONPATH=/app/backend
ENV APP_ENV=production
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\",\"8000\")}/health', timeout=3)"
CMD ["sh", "-c", "python -m app.db.migrate && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
