# Mock hub/panels image for infra/deploy/tests (project v2dep). Local test only.
ARG PYTHON_IMAGE=python:3.13-slim-bookworm
FROM ${PYTHON_IMAGE}
ARG MODE=good
ARG VERSION=dev
ENV MODE=${MODE} PYTHONDONTWRITEBYTECODE=1
RUN mkdir -p /srv && echo "${VERSION}" > /srv/version
COPY app.py /srv/app.py
USER 65534:65534
CMD ["python", "/srv/app.py"]
