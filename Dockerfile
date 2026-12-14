# OCI image targeting linux/amd64 for Sim Hours sandbox execution
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PORT=8000 \
    HOST=0.0.0.0 \
    SIMHOURS_WORKDIR=/tmp/simhours-workdir \
    SIMHOURS_EXAMINER_DIR=/tmp/simhours-examiner-vault

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 --retries=5 -r /app/requirements.txt \
    && git config --system --add safe.directory '*'

COPY pyproject.toml README.md DESIGN.md /app/
COPY src /app/src
COPY scripts /app/scripts

RUN mkdir -p /app/ledger /app/conversations /app/deliveries /tmp/simhours-workdir /tmp/simhours-examiner-vault

EXPOSE 8000

CMD ["sh", "-c", "uvicorn harness.server:app --host 0.0.0.0 --port ${PORT:-8000}"]
