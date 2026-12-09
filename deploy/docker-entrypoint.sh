#!/bin/sh
# Entrypoint of the Savannah production image.
#
# Every command (gunicorn, supercronic, manage.py) first passes two checks of
# deploy/app.env. Then the web service, which sets SAVANNAH_RUN_MIGRATIONS=true and
# SAVANNAH_COLLECTSTATIC=true, brings the database schema and the static files on
# the shared volume up to date with the code before gunicorn starts. The scheduler
# sets neither: it never migrates, and it starts after web is healthy (see
# deploy/compose.yml).
set -eu

is_true() {
    case "$(echo "${1:-}" | tr '[:upper:]' '[:lower:]')" in
        1|true|yes|on) return 0 ;;
        *) return 1 ;;
    esac
}

cd /app

# Savannah runs in debug mode unless DJANGO_DEBUG says otherwise, and debug mode
# shows internal details to anyone who causes an error. So refuse to start unless it
# is explicitly off. SAVANNAH_ALLOW_DEBUG=true overrides this for troubleshooting.
debug_value="$(echo "${DJANGO_DEBUG:-}" | tr '[:upper:]' '[:lower:]' | tr -d ' ')"
case "$debug_value" in
    0|false|no|off) ;;
    *)
        if is_true "${SAVANNAH_ALLOW_DEBUG:-false}"; then
            echo "entrypoint: WARNING: DJANGO_DEBUG is '${DJANGO_DEBUG:-}' and SAVANNAH_ALLOW_DEBUG is set; running in debug mode" >&2
        else
            echo "entrypoint: DJANGO_DEBUG is '${DJANGO_DEBUG:-}'. Set DJANGO_DEBUG=false in deploy/app.env." >&2
            echo "entrypoint: (SAVANNAH_ALLOW_DEBUG=true starts anyway, for troubleshooting only.)" >&2
            exit 78
        fi
        ;;
esac

# A short key is easy to guess. Savannah's settings refuse one shorter than 50
# characters when debug is off; this check also covers starting with debug on
# (SAVANNAH_ALLOW_DEBUG), so the image never runs with a short key.
key_length=$(printf '%s' "${DJANGO_SECRET_KEY:-}" | wc -c | tr -d ' ')
if [ "$key_length" -lt 50 ]; then
    echo "entrypoint: DJANGO_SECRET_KEY in deploy/app.env is ${key_length} characters long; it needs at least 50." >&2
    echo "entrypoint: Generate one with: python3 -c \"import secrets; print(secrets.token_urlsafe(64))\"" >&2
    exit 78
fi

if is_true "${SAVANNAH_RUN_MIGRATIONS:-false}"; then
    # Django's deployment checks run under manage.py only, not when gunicorn loads
    # the application, so run them here: an error stops the start.
    echo "entrypoint: running Django's deployment checks"
    python manage.py check --deploy

    echo "entrypoint: applying database migrations"
    python manage.py migrate --noinput
fi

if is_true "${SAVANNAH_COLLECTSTATIC:-false}"; then
    echo "entrypoint: collecting static files into ${STATIC_ROOT}"
    python manage.py collectstatic --noinput --verbosity 0
fi

exec "$@"
