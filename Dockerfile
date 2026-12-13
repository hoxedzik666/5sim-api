# Delivery Hub image: gunicorn web, RQ worker and scheduler all run from this image.
# Base digest-pinned 2026-12-12 (tag kept for readability; bump tag + digest together).
FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# pg_dump must match the server major version (16) for in-app backups.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg gpg \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client-16 \
 && apt-get purge -y curl gnupg && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin hub \
 && mkdir -p /app/backups /app/sessions && chown hub:hub /app/backups /app/sessions \
 && chmod 700 /app/backups /app/sessions
COPY --chown=hub:hub app ./app
COPY --chown=hub:hub migrations ./migrations
COPY --chown=hub:hub wsgi.py gunicorn.conf.py ./

USER hub
# Gunicorn trusts X-Forwarded-Proto only from these addresses. The app itself honours X-Forwarded-*
# only when TRUSTED_PROXIES > 0 (werkzeug ProxyFix). Set this to your proxy's address if it is not local.
ENV FLASK_APP=wsgi BACKUP_DIR=/app/backups SESSIONS_DIR=/app/sessions FORWARDED_ALLOW_IPS=127.0.0.1
EXPOSE 5000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=3).status == 200 else 1)"
# Bind, workers and the access log (with delivery tokens redacted) are set in gunicorn.conf.py.
CMD ["gunicorn", "--config", "gunicorn.conf.py", "wsgi:app"]
