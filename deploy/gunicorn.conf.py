# gunicorn settings for the Savannah web service. Values can be changed per
# deployment with the environment variables named below, set in deploy/app.env.
import os

bind = "0.0.0.0:8000"
# The threaded worker class, with one thread per worker by default: the same as
# gunicorn's plain workers, but GUNICORN_THREADS can be raised later without
# changing anything else.
worker_class = "gthread"
workers = int(os.environ.get("GUNICORN_WORKERS", "3"))
threads = int(os.environ.get("GUNICORN_THREADS", "1"))
# Some dashboard and report pages run long queries.
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
# Restart workers now and then so that a slow leak cannot grow without limit.
max_requests = 1000
max_requests_jitter = 100
worker_tmp_dir = "/dev/shm"

# Django learns that a request arrived over HTTPS from the X-Forwarded-Proto header
# that Caddy sets (SECURE_PROXY_SSL_HEADER in savannah/settings.py).

# Caddy keeps the access log; gunicorn logs only its own errors.
accesslog = None
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info").lower()
