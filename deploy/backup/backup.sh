#!/bin/sh
# Savannah backups: a pg_dump of the database and a tarball of the media files,
# written to /backups and kept for BACKUP_KEEP_DAYS days. When BACKUP_S3_BUCKET is
# set, the same files are also sent, encrypted, to S3-compatible object storage with
# restic.
#
#   savannah-backup schedule     run every day at BACKUP_TIME (UTC); the default
#   savannah-backup now          make one backup and exit
#   savannah-backup restic ...   run restic against the off-site repository,
#                                for example "restic snapshots" or "restic restore"
#   savannah-backup restore-db FILE --yes
#                                replace the database with the dump in FILE; stop
#                                the web and scheduler services first
#
# Connection settings come from the same .env as Savannah: DATABASE_HOST,
# DATABASE_PORT, DATABASE_NAME, DATABASE_USER, DATABASE_PASSWORD.
set -eu

BACKUP_DIR=/backups
MEDIA_DIR=/srv/media
BACKUP_TIME="${BACKUP_TIME:-02:30}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

export PGHOST="${DATABASE_HOST:-db}"
export PGPORT="${DATABASE_PORT:-5432}"
export PGDATABASE="${DATABASE_NAME:?DATABASE_NAME is not set}"
export PGUSER="${DATABASE_USER:?DATABASE_USER is not set}"
export PGPASSWORD="${DATABASE_PASSWORD:?DATABASE_PASSWORD is not set}"

log() { echo "backup: $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }

offsite_configured() { [ -n "${BACKUP_S3_BUCKET:-}" ]; }

restic_env() {
    : "${BACKUP_S3_ENDPOINT:?BACKUP_S3_ENDPOINT is not set}"
    : "${BACKUP_S3_ACCESS_KEY:?BACKUP_S3_ACCESS_KEY is not set}"
    : "${BACKUP_S3_SECRET_KEY:?BACKUP_S3_SECRET_KEY is not set}"
    : "${BACKUP_RESTIC_PASSWORD:?BACKUP_RESTIC_PASSWORD is not set}"
    endpoint="${BACKUP_S3_ENDPOINT%/}"
    case "$endpoint" in http://*|https://*) ;; *) endpoint="https://${endpoint}" ;; esac
    export RESTIC_REPOSITORY="s3:${endpoint}/${BACKUP_S3_BUCKET}/${BACKUP_S3_PREFIX:-savannah}"
    export RESTIC_PASSWORD="$BACKUP_RESTIC_PASSWORD"
    export AWS_ACCESS_KEY_ID="$BACKUP_S3_ACCESS_KEY"
    export AWS_SECRET_ACCESS_KEY="$BACKUP_S3_SECRET_KEY"
    if [ -n "${BACKUP_S3_REGION:-}" ]; then
        export AWS_DEFAULT_REGION="$BACKUP_S3_REGION"
    fi
    export RESTIC_CACHE_DIR="${BACKUP_DIR}/.restic-cache"
}

offsite_copy() {
    if ! offsite_configured; then
        log "off-site copy skipped: BACKUP_S3_BUCKET is not set"
        return 0
    fi
    restic_env
    if ! restic cat config >/dev/null 2>&1; then
        log "initialising restic repository ${RESTIC_REPOSITORY}"
        restic init
    fi
    log "sending $(basename "$1") and $(basename "$2") to ${RESTIC_REPOSITORY}"
    restic backup --no-scan --host savannah --tag savannah "$1" "$2"
    restic forget --host savannah --tag savannah --prune \
        --keep-daily "${BACKUP_S3_KEEP_DAILY:-14}" \
        --keep-weekly "${BACKUP_S3_KEEP_WEEKLY:-8}" \
        --keep-monthly "${BACKUP_S3_KEEP_MONTHLY:-12}"
    log "off-site copy done"
}

backup_now() {
    mkdir -p "$BACKUP_DIR"
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    dump="${BACKUP_DIR}/savannah-db-${stamp}.dump"
    media="${BACKUP_DIR}/savannah-media-${stamp}.tar.gz"

    log "dumping database ${PGDATABASE} to ${dump}"
    # Write to a temporary name first, so that a half-written dump is never mistaken
    # for a good one.
    pg_dump --format=custom --no-owner --no-privileges --file="${dump}.partial"
    mv "${dump}.partial" "$dump"

    log "archiving media files to ${media}"
    tar -czf "${media}.partial" -C "$MEDIA_DIR" .
    mv "${media}.partial" "$media"

    log "removing local backups older than ${BACKUP_KEEP_DAYS} days"
    find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'savannah-db-*.dump' -o -name 'savannah-media-*.tar.gz' \) \
        -mtime +"$BACKUP_KEEP_DAYS" -print -delete
    find "$BACKUP_DIR" -maxdepth 1 -type f -name '*.partial' -mmin +60 -delete

    offsite_copy "$dump" "$media"
    log "backup complete: $(du -h "$dump" | cut -f1) database, $(du -h "$media" | cut -f1) media"
}

seconds_until_next_run() {
    now=$(date -u +%s)
    next=$(date -u -d "today ${BACKUP_TIME}" +%s)
    if [ "$next" -le "$now" ]; then
        next=$(date -u -d "tomorrow ${BACKUP_TIME}" +%s)
    fi
    echo $((next - now))
}

case "${1:-schedule}" in
    now)
        backup_now
        ;;
    schedule)
        date -u -d "today ${BACKUP_TIME}" >/dev/null 2>&1 || { log "BACKUP_TIME '${BACKUP_TIME}' is not a time like 02:30"; exit 64; }
        if offsite_configured; then
            log "off-site copies go to bucket ${BACKUP_S3_BUCKET} at ${BACKUP_S3_ENDPOINT:-?}"
        else
            log "off-site copies are off (BACKUP_S3_BUCKET is not set)"
        fi
        while true; do
            wait_for=$(seconds_until_next_run)
            log "next backup at ${BACKUP_TIME} UTC, in ${wait_for}s"
            sleep "$wait_for" &
            # Waiting on a background sleep lets "docker compose stop" end it at once.
            trap 'kill $! 2>/dev/null; exit 0' TERM INT
            wait $!
            # In a separate shell, so that "set -e" stops the backup at its first
            # failed step. A failed backup is logged and the loop carries on.
            "$0" now || log "BACKUP FAILED with status $?"
        done
        ;;
    restore-db)
        file="${2:-}"
        [ -f "$file" ] || { echo "usage: savannah-backup restore-db /backups/savannah-db-....dump --yes" >&2; exit 64; }
        if [ "${3:-}" != "--yes" ]; then
            echo "This deletes the database ${PGDATABASE} and recreates it from ${file}." >&2
            echo "Stop the web and scheduler services first, then add --yes." >&2
            exit 64
        fi
        log "checking that ${file} is a readable dump"
        pg_restore --list "$file" >/dev/null
        log "dropping and recreating database ${PGDATABASE}"
        dropdb --maintenance-db=postgres --if-exists --force "$PGDATABASE"
        createdb --maintenance-db=postgres "$PGDATABASE"
        log "restoring ${file}"
        pg_restore --no-owner --no-privileges --exit-on-error --dbname="$PGDATABASE" "$file"
        log "restore complete; start web and scheduler again"
        ;;
    restic)
        shift
        restic_env
        exec restic "$@"
        ;;
    *)
        echo "usage: savannah-backup [schedule|now|restic ...|restore-db FILE --yes]" >&2
        exit 64
        ;;
esac
