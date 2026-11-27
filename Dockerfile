# syntax=docker/dockerfile:1
FROM python:3.11-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    PORT=8080

WORKDIR /app

# Install system dependencies including iputils-ping (ICMP ping) and curl (healthcheck)
RUN apt-get update && apt-get install -y --no-install-recommends \
    iputils-ping \
    curl \
    libcap2-bin \
    && rm -rf /var/lib/apt/lists/*

# Grant ping permissions to non-root execution
RUN setcap cap_net_raw+ep /bin/ping

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source code
COPY app/ ./app/

# Create data directory for SQLite persistence
RUN mkdir -p /app/data

# Non-root user setup for production security
RUN useradd -m -u 1000 appuser && \
    chown -R appuser:appuser /app
USER appuser

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -f http://localhost:8080/api/stats || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
