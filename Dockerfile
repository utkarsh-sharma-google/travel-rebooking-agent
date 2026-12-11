FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

RUN groupadd --system appuser && useradd --system --gid appuser appuser

COPY pyproject.toml requirements.txt README.md ./
COPY src/ ./src/
COPY data/ ./data/

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir . && \
    chown -R appuser:appuser /app

USER appuser

EXPOSE 8080

# Serves the ADK Agent API using the official Google ADK CLI
CMD ["adk", "api_server", "--host", "0.0.0.0", "--port", "8080", "src"]
