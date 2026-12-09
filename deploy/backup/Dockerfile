# syntax=docker/dockerfile:1
#
# Backup service: pg_dump from the same PostgreSQL major version as the db service,
# plus restic for the optional encrypted copy to S3-compatible object storage.
FROM postgres:16-bookworm

RUN apt-get update \
    && apt-get -y upgrade \
    && apt-get install -y --no-install-recommends ca-certificates curl bzip2 \
    && rm -rf /var/lib/apt/lists/*

# restic, pinned by version and SHA-256 (the values in the release's SHA256SUMS).
ARG TARGETARCH
ARG RESTIC_VERSION=0.19.1
ARG RESTIC_SHA256_AMD64=f415415624dcc452f2a02b8c33641791a8c6d6d3b65bbb3543fcf9a25151585c
ARG RESTIC_SHA256_ARM64=a5f64aaab53d51e311fa3829124c5b703f2d14cf187d8640b6be3b2b49376465
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in \
      amd64) sum="$RESTIC_SHA256_AMD64" ;; \
      arm64) sum="$RESTIC_SHA256_ARM64" ;; \
      *) echo "No restic checksum for $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/restic.bz2 \
      "https://github.com/restic/restic/releases/download/v${RESTIC_VERSION}/restic_${RESTIC_VERSION}_linux_${arch}.bz2"; \
    echo "${sum}  /tmp/restic.bz2" | sha256sum -c -; \
    bunzip2 -c /tmp/restic.bz2 > /usr/local/bin/restic; \
    chmod 0755 /usr/local/bin/restic; \
    rm /tmp/restic.bz2

COPY backup.sh /usr/local/bin/savannah-backup

# Runs as the image's unprivileged postgres user. /backups is created here so that
# the backups volume starts out owned by it; the media volume is mounted read-only.
RUN mkdir -p /backups && chown postgres:postgres /backups && chmod 0700 /backups
USER postgres
ENTRYPOINT ["savannah-backup"]
CMD ["schedule"]
