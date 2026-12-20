# DIB-Watch container image. Build:  docker build -t dib-watch .   (podman works the same; add --format docker to keep
# the HEALTHCHECK below, which podman's default image format drops. Kubernetes uses its own probes and ignores it.)
# The code is read-only at /app and runs as an unprivileged user; everything it writes goes to the volume at /data.

# Base: Red Hat's Universal Base Image 10 with Python 3.12, the minimal variant. It is free to use and redistribute,
# and Red Hat ships fixes for it promptly. It is pinned by build tag and digest so a rebuild gets the same layers; to
# take fixes, move both to the newest build listed at
# https://catalog.redhat.com/software/containers/ubi10/python-312-minimal and rebuild.
ARG BASE=registry.access.redhat.com/ubi10/python-312-minimal:10.3-1797495075@sha256:c081d776c8b0be3f9c6353229e3ba66cfceaf34a6683f78cf9dd18269302a8ea

FROM ${BASE} AS deps
COPY requirements.lock /tmp/requirements.lock
# every package is checked against the hash recorded in the lock file, and nothing is compiled from source
RUN pip install --no-cache-dir --no-compile --require-hashes --only-binary=:all: --target /tmp/deps -r /tmp/requirements.lock

FROM ${BASE}
LABEL org.opencontainers.image.title="DIB-Watch" \
      org.opencontainers.image.description="Defense industrial base risk, county by county, from public data" \
      org.opencontainers.image.source="https://github.com/shawnmittal/dib-watch" \
      org.opencontainers.image.licenses="MIT"
USER 0
# pip is not needed at run time, and leaving it out removes its own advisories from the image
RUN pip uninstall -y pip && rm -rf /opt/app-root/src/.cache && mkdir /data && chown 10001:10001 /data
COPY --from=deps /tmp/deps /deps
WORKDIR /app
COPY LICENSE ./
COPY dibwatch ./dibwatch
COPY web ./web
COPY data/replay ./data/replay
# /app is on the path so the code is found from any working directory (an exec with another one, a debugger, a job)
ENV PYTHONPATH=/app:/deps PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DIB_DATA=/data HOME=/data
USER 10001:10001
VOLUME /data
EXPOSE 8600
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8600/healthz', timeout=4).status == 200 else 1)"]
# One process: it owns the DuckDB file. --proxy-headers reads the client address and https from the proxy in front, for
# the proxies named in FORWARDED_ALLOW_IPS (default 127.0.0.1).
ENTRYPOINT ["python", "-m", "uvicorn", "dibwatch.app:app", "--host", "0.0.0.0", "--port", "8600", "--proxy-headers", "--no-server-header", "--timeout-graceful-shutdown", "10"]
