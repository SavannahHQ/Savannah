# syntax=docker/dockerfile:1
#
# Production image for Savannah: the web service (gunicorn) and the scheduler
# (supercronic running the periodic management commands) both run from it.
# Build it from the top of the repository, as deploy/compose.yml does:
#
#   docker build -f deploy/Dockerfile -t savannah-app .
#
# Billing is off: requirements-billing.txt is not installed, so the image sets
# BILLING_ENABLED=false itself. The image also owns the settings module and the
# paths of the static and media files, which match the volumes in compose.yml.

# Python 3.8 is the newest interpreter the pinned dependencies support. It no longer
# receives security fixes from the Python project; moving to a newer Python is
# planned separately.
FROM python:3.8-slim-bookworm

# The Debian packages of the base image as they are today, not as they were when
# the base image was last published.
RUN apt-get update \
    && apt-get -y upgrade \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DJANGO_SETTINGS_MODULE=savannah.settings \
    BILLING_ENABLED=false \
    STATIC_ROOT=/srv/savannah/static \
    MEDIA_ROOT=/srv/savannah/media

# supercronic runs the scheduler's crontab in the foreground, logs every job to
# stdout and does not start a job again while its previous run is still going.
# Pinned by version and SHA-256 (the SHA-1 sums published with the release agree).
ARG TARGETARCH
ARG SUPERCRONIC_VERSION=v0.2.51
ARG SUPERCRONIC_SHA256_AMD64=cc232108374e8e2b537045f2d5eaa1229f619db314c3ba6a14d38b35dc0aa123
ARG SUPERCRONIC_SHA256_ARM64=4ae22576a78223d8ccdf5f3b3660a5cbb5288416bf0ca96afc4a36d195932b94
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in \
      amd64) sum="$SUPERCRONIC_SHA256_AMD64" ;; \
      arm64) sum="$SUPERCRONIC_SHA256_ARM64" ;; \
      *) echo "No supercronic checksum for $arch" >&2; exit 1 ;; \
    esac; \
    python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], '/usr/local/bin/supercronic')" \
      "https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-${arch}"; \
    echo "${sum}  /usr/local/bin/supercronic" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/supercronic

WORKDIR /app

# Every package comes from the hashed locks; pip refuses anything that is not in them.
COPY requirements.txt deploy/requirements-production.txt /tmp/requirements/
RUN pip install --require-hashes \
        -r /tmp/requirements/requirements.txt \
        -r /tmp/requirements/requirements-production.txt \
    && rm -rf /tmp/requirements

RUN useradd --system --uid 10001 --user-group --home-dir /app --no-create-home savannah \
    && mkdir -p /srv/savannah/static /srv/savannah/media \
    && chown -R savannah:savannah /srv/savannah

COPY deploy/docker-entrypoint.sh deploy/bin/savannah-job deploy/bin/healthcheck /usr/local/bin/
COPY deploy/gunicorn.conf.py deploy/crontab /etc/savannah/
COPY --chown=root:root . /app

USER savannah
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD ["healthcheck"]

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["gunicorn", "--config", "/etc/savannah/gunicorn.conf.py", "savannah.wsgi:application"]
