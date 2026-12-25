# syntax=docker/dockerfile:1
#
# PotLuck API — FastAPI under uvicorn.
#
# The image carries api/ and solver/pack/ and nothing else from the repo:
# api/play_solver.py reads the immutable solve pack from
# <repo root>/solver/pack/<spot>/, resolved relative to its own file, so the two
# directories must sit side by side under /app. Secrets arrive at runtime as
# environment variables (DATABASE_URL, SUPABASE_URL); none are baked in.

ARG PYTHON_VERSION=3.13

FROM python:${PYTHON_VERSION}-slim AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY api/requirements.txt ./api/requirements.txt
RUN pip install -r api/requirements.txt

FROM python:${PYTHON_VERSION}-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH
WORKDIR /app
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
COPY --from=deps /opt/venv /opt/venv
# Tests and the local lifecycle verifier are not part of the service.
COPY --chown=root:root api/ ./api/
RUN find api -name 'test_*.py' -delete && rm -f api/verify_play_lifecycle.py
COPY --chown=root:root solver/pack/ ./solver/pack/
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "api.index:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
