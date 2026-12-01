# ==============================================================================
# HoneyBadger - Production Dockerfile (Alpine Linux)
# ==============================================================================
FROM python:3.12-alpine

# Metadata
LABEL maintainer="HoneyBadger Team"
LABEL description="HoneyBadger Central Patch & Container Management Server"

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HONEYBADGER_HOST=0.0.0.0 \
    HONEYBADGER_PORT=8000 \
    PYTHONPATH=/app

WORKDIR /app

# Install system dependencies required for building C extensions on Alpine (asyncpg, bcrypt, greenlet)
RUN apk add --no-cache --virtual .build-deps \
        gcc \
        musl-dev \
        libffi-dev \
        python3-dev \
        cargo \
        rust \
    && apk add --no-cache \
        bash \
        curl \
        tar \
        libpq

# Install Python requirements
COPY requirements-backend.txt /app/requirements-backend.txt
COPY requirements-agent.txt /app/requirements-agent.txt

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements-backend.txt \
    && pip install --no-cache-dir -r requirements-agent.txt \
    && apk del .build-deps

# Copy application source code
COPY backend /app/backend
COPY agent /app/agent

# Create release bundle for Linux agents at image build time
RUN mkdir -p /app/backend/releases \
    && tar -czf /app/backend/releases/agent_bundle.tar.gz -C /app agent

# Create persistent storage directory
RUN mkdir -p /app/backend/data

# Expose Web & WebSocket port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD curl -f http://127.0.0.1:8000/releases/latest || exit 1

# Start HoneyBadger Server
CMD ["python", "backend/run.py"]
