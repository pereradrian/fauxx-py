# fauxx-py in a container: Playwright's image already carries Chromium and its system libraries.
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp \
    FAUXX_DATA=/data FAUXX_HOST=0.0.0.0 FAUXX_PORT=5280

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip3 install --no-cache-dir --break-system-packages "playwright==1.49.1" . \
 && useradd -u 10001 -M -d /tmp fauxx \
 && mkdir -p /data && chown 10001 /data

USER 10001
EXPOSE 5280
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5280/health', timeout=5)"
CMD ["python3", "-m", "fauxx_py", "run"]
