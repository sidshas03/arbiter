FROM python:3.12-slim

# Run as a non-root user and keep the durable claim journal on a dedicated
# volume mount, so a container restart does not lose the system of record.
RUN useradd --create-home --uid 10001 arbiter \
    && mkdir -p /data && chown arbiter:arbiter /data

WORKDIR /app
COPY pyproject.toml .
COPY src/ src/
RUN pip install --no-cache-dir '.[web]'

# Durable by default inside the container. The image ships the NARA GRS CSV as
# package data; on first boot the journal at ARBITER_DB_PATH is seeded from it,
# and thereafter hydrated from the journal.
ENV ARBITER_DB_PATH=/data/arbiter.db \
    ARBITER_AUTH_DB_PATH=/data/arbiter-auth.db \
    ARBITER_LOG_LEVEL=INFO \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8000
USER arbiter

# python:slim ships no curl, so the previous curl-based HEALTHCHECK always
# failed. Probe with the interpreter the image already has.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).getcode()==200 else 1)"]

# create_app is a factory: it reads ARBITER_* at startup, so configuration is
# entirely through the environment (see docs/DEPLOY.md).
CMD ["python", "-m", "uvicorn", "arbiter.web.app:create_app", \
     "--host", "0.0.0.0", "--port", "8000", "--factory"]
