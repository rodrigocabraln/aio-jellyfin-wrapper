FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data PORT=8098
WORKDIR /app
RUN groupadd --system wrapper && useradd --system --gid wrapper --home-dir /app wrapper
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && mkdir -p /data && chown -R wrapper:wrapper /app /data
USER wrapper
VOLUME ["/data"]
# Documents the default only; the healthcheck and the process both follow $PORT.
EXPOSE 8098
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8098') + '/health', timeout=2)"
CMD ["aio-jellyfin-wrapper"]
