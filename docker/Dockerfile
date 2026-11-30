# One image for backend, dashboard and pi-worker (different commands) -> one build, less disk on the Pi.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2

RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client curl tini \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 sip

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY --chown=sip:sip . .
USER sip
ENV PYTHONPATH=/app
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
