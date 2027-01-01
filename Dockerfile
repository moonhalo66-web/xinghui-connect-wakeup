FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    XINGHUI_BIND_HOST=0.0.0.0 \
    XINGHUI_BASE_DIR=/app

WORKDIR /app

# Install runtime dependencies first for optimal layer caching
COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

# Copy application source
COPY . .

# Run as a dedicated non-root user and prepare writable data directory
RUN useradd --create-home --uid 10001 xinghui \
    && mkdir -p /app/data /app/plugins \
    && chown -R xinghui:xinghui /app/data /app/plugins

USER xinghui

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.getenv('QQ_WEBHOOK_PORT', '8080'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)"

CMD ["python", "-u", "xinghui_qq_bot.py"]
