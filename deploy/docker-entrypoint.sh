#!/bin/sh
# Entrypoint of the Savannah production image.
#
# The web service sets SAVANNAH_RUN_MIGRATIONS=true and SAVANNAH_COLLECTSTATIC=true,
# so that the database schema and the static files on the shared volume match the
# code before gunicorn starts. The scheduler sets neither: it must never migrate,
# and it starts after the web service is healthy (see deploy/compose.yml).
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
case "$(echo "${DJANGO_DEBUG:-}" | tr '[:upper:]' '[:lower:]' | tr -d ' ')" in
    0|false|no|off) ;;
    *)
        if is_true "${SAVANNAH_ALLOW_DEBUG:-false}"; then
            echo "entrypoint: WARNING: DJANGO_DEBUG is '${DJANGO_DEBUG:-}' and SAVANNAH_ALLOW_DEBUG is set; running in debug mode" >&2
        else
            echo "entrypoint: DJANGO_DEBUG is '${DJANGO_DEBUG:-}'. Set DJANGO_DEBUG=false in deploy/.env." >&2
            echo "entrypoint: (SAVANNAH_ALLOW_DEBUG=true starts anyway, for troubleshooting only.)" >&2
            exit 78
        fi
        ;;
esac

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
