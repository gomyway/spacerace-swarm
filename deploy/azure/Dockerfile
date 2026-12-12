# Autopilot container for Azure (Container Apps / Container Instances). Stdlib only, no pip install.
# SAFE BY DEFAULT: SPACERACE_HOLD=1 (nothing paid) and data/STOP present unless ARM=1 at start.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . /app
ENV PYTHONPATH=/app SPACERACE_HOLD=1 PYTHONUNBUFFERED=1
# /app/data must be a persistent volume (Azure Files): state.json holds the once-only "fired" record.
VOLUME ["/app/data"]
ENTRYPOINT ["/app/deploy/azure/run.sh"]
