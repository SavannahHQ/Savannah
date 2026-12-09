#!/bin/sh
# Savannah backups: a pg_dump of the database and a tarball of the media files,
# written to /backups and kept there for BACKUP_KEEP_DAYS days. When
# BACKUP_S3_BUCKET is set, the same files are also sent, encrypted, to
# S3-compatible object storage with restic.
#
#   savannah-backup schedule     run every day at BACKUP_TIME (UTC); the default
#   savannah-backup now          make one backup and exit
#   savannah-backup restic ...   run restic against the off-site repository,
#                                for example "restic snapshots" or "restic restore"
#   savannah-backup restore-db FILE --yes [--force]
#                                restore the dump in FILE as Savannah's database
#
# The database connection comes from the standard PG* variables (PGHOST, PGPORT,
# PGUSER, PGPASSWORD, PGDATABASE), set by compose.yml from deploy/.env; PGUSER is
# PostgreSQL's administrator. SAVANNAH_DB_OWNER is the role Savannah connects as.
set -eu
umask 077

BACKUP_DIR=/backups
MEDIA_DIR=/srv/media
BACKUP_TIME="${BACKUP_TIME:-02:30}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"

: "${PGHOST:?PGHOST is not set}" "${PGUSER:?PGUSER is not set}"
: "${PGPASSWORD:?PGPASSWORD is not set}" "${PGDATABASE:?PGDATABASE is not set}"
export PGHOST PGUSER PGPASSWORD PGDATABASE
export PGPORT="${PGPORT:-5432}"

log() { echo "backup: $(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }

case "$BACKUP_KEEP_DAYS" in
    ''|*[!0-9]*|0) log "BACKUP_KEEP_DAYS is '${BACKUP_KEEP_DAYS}'; set it to a whole number of days, 1 or more"; exit 64 ;;
esac

# Tell a monitoring service how the backup went, if an address is configured.
ping_url() {
    [ -n "${1:-}" ] || return 0
    curl -fsS -m 15 --retry 3 -o /dev/null "$1" || log "could not reach the monitoring address"
}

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
    case "$(echo "${BACKUP_S3_PRUNE:-true}" | tr '[:upper:]' '[:lower:]')" in
        0|false|no|off)
            log "not removing old snapshots: BACKUP_S3_PRUNE is off"
            ;;
        *)
            restic forget --host savannah --tag savannah --prune \
                --keep-daily "${BACKUP_S3_KEEP_DAILY:-14}" \
                --keep-weekly "${BACKUP_S3_KEEP_WEEKLY:-8}" \
                --keep-monthly "${BACKUP_S3_KEEP_MONTHLY:-12}"
            ;;
    esac
    # Once a week, read back a sample of the stored data to check it is intact.
    if [ "$(date -u +%u)" = 7 ] || [ -n "${BACKUP_CHECK_NOW:-}" ]; then
        log "checking the off-site repository (5% of the data)"
        restic check --read-data-subset=5%
    fi
    log "off-site copy done"
}

# One backup. Runs in a shell of its own (see "now"), so that "set -e" stops it at
# the first step that fails.
run_backup() {
    mkdir -p "$BACKUP_DIR"
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    dump="${BACKUP_DIR}/savannah-db-${stamp}.dump"
    media="${BACKUP_DIR}/savannah-media-${stamp}.tar.gz"

    log "dumping database ${PGDATABASE} to ${dump}"
    # Written under a temporary name first, so that a half-written dump is never
    # mistaken for a good one.
    pg_dump --format=custom --no-owner --no-privileges --file="${dump}.partial"
    # Reading the table of contents back catches a truncated or unreadable dump.
    pg_restore --list "${dump}.partial" >/dev/null
    mv "${dump}.partial" "$dump"

    log "archiving media files to ${media}"
    tar -czf "${media}.partial" -C "$MEDIA_DIR" .
    mv "${media}.partial" "$media"

    # Off-site first: local copies are only pruned once the new one is safe.
    offsite_copy "$dump" "$media"

    log "removing local backups older than ${BACKUP_KEEP_DAYS} days"
    find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'savannah-db-*.dump' -o -name 'savannah-media-*.tar.gz' \) \
        -mtime +"$BACKUP_KEEP_DAYS" -print -delete
    find "$BACKUP_DIR" -maxdepth 1 -type f -name '*.partial' -mmin +60 -delete

    log "backup complete: $(du -h "$dump" | cut -f1) database, $(du -h "$media" | cut -f1) media"
}

backup_and_report() {
    if "$0" _run; then
        ping_url "${BACKUP_HEARTBEAT_URL:-}"
        return 0
    else
        status=$?
        log "BACKUP FAILED with status ${status}"
        ping_url "${BACKUP_FAILURE_URL:-}"
        return "$status"
    fi
}

seconds_until_next_run() {
    now=$(date -u +%s)
    next=$(date -u -d "today ${BACKUP_TIME}" +%s)
    if [ "$next" -le "$now" ]; then
        next=$(date -u -d "tomorrow ${BACKUP_TIME}" +%s)
    fi
    echo $((next - now))
}

psql_admin() {
    psql -X -v ON_ERROR_STOP=1 --dbname=postgres -tA "$@"
}

restore_db() {
    file="${1:-}"
    shift || true
    yes="" force=""
    for arg in "$@"; do
        case "$arg" in
            --yes) yes=1 ;;
            --force) force=1 ;;
            *) echo "unknown option: $arg" >&2; exit 64 ;;
        esac
    done
    [ -f "$file" ] || { echo "usage: savannah-backup restore-db /backups/savannah-db-....dump --yes [--force]" >&2; exit 64; }
    : "${SAVANNAH_DB_OWNER:?SAVANNAH_DB_OWNER is not set}"
    if [ -z "$yes" ]; then
        echo "This replaces the database ${PGDATABASE} with the contents of ${file}." >&2
        echo "Stop the web and scheduler services first, then add --yes." >&2
        exit 64
    fi

    target="$PGDATABASE"
    staging="${PGDATABASE}_restore"
    previous="${PGDATABASE}_before_restore_$(date -u +%Y%m%dT%H%M%SZ)"

    others=$(psql_admin -v db="$target" <<'SQL'
SELECT count(*) FROM pg_stat_activity WHERE datname = :'db' AND pid <> pg_backend_pid();
SQL
)
    if [ "$others" -gt 0 ] && [ -z "$force" ]; then
        echo "${others} other connection(s) to ${target} are open. Stop web and scheduler" >&2
        echo "(docker compose stop caddy scheduler web) and try again, or add --force to" >&2
        echo "disconnect them." >&2
        exit 75
    fi

    log "checking that ${file} is a readable dump"
    pg_restore --list "$file" >/dev/null

    log "restoring ${file} into a new database ${staging}"
    dropdb --maintenance-db=postgres --if-exists "$staging"
    createdb --maintenance-db=postgres --owner="$SAVANNAH_DB_OWNER" "$staging"
    psql_admin -v db="$staging" -v owner="$SAVANNAH_DB_OWNER" <<'SQL'
REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"db" TO :"owner";
SQL
    # Objects are created as the owner role, so that Savannah owns its tables again.
    if ! pg_restore --no-owner --no-privileges --role="$SAVANNAH_DB_OWNER" \
            --exit-on-error --dbname="$staging" "$file"; then
        log "RESTORE FAILED; ${target} has not been changed. Removing ${staging}."
        dropdb --maintenance-db=postgres --if-exists "$staging"
        exit 1
    fi

    log "swapping: ${target} becomes ${previous}, ${staging} becomes ${target}"
    psql_admin -v target="$target" -v staging="$staging" -v previous="$previous" <<'SQL'
BEGIN;
-- Disconnect anyone still connected (waiting up to 5 seconds each for them to
-- go), then swap the names together: either both renames happen or neither.
SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity
    WHERE datname IN (:'target', :'staging') AND pid <> pg_backend_pid();
ALTER DATABASE :"target" RENAME TO :"previous";
ALTER DATABASE :"staging" RENAME TO :"target";
COMMIT;
SQL
    log "restore complete. The database as it was before is kept as ${previous};"
    log "remove it once you are satisfied: docker compose exec backup dropdb --maintenance-db=postgres ${previous}"
}

case "${1:-schedule}" in
    _run)
        run_backup
        ;;
    now)
        backup_and_report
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
            # A failed backup is logged and reported, and the loop carries on.
            backup_and_report || true
        done
        ;;
    restore-db)
        shift
        restore_db "$@"
        ;;
    restic)
        shift
        restic_env
        exec restic "$@"
        ;;
    *)
        echo "usage: savannah-backup [schedule|now|restic ...|restore-db FILE --yes [--force]]" >&2
        exit 64
        ;;
esac
