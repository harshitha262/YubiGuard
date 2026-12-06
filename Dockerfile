# syntax=docker/dockerfile:1
# ---- stage 1: build the React dashboard (lockfile-pinned via npm ci)
FROM node:22.12-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- stage 2: python base (all runtime deps pinned in requirements.txt; --no-deps proves the pin list is complete)
FROM python:3.12.8-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-deps -r requirements.txt
COPY src/ ./src/

# ---- stage 3: test image (docker compose --profile test run --rm tests)
FROM base AS test
COPY requirements-dev.txt pyproject.toml ./
RUN pip install --no-deps -r requirements-dev.txt
COPY tests/ ./tests/
COPY benchmarks/ ./benchmarks/
COPY docs/INVARIANTS.md ./docs/INVARIANTS.md
CMD ["python", "-m", "pytest"]

# ---- stage 4 (default / last): runtime image
FROM base AS runtime
RUN useradd --system --uid 10001 yubiguard
COPY sample_data/ ./sample_data/
COPY --from=ui /ui/dist ./frontend/dist
RUN mkdir -p /out && chown yubiguard /out
USER yubiguard
EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=3s --retries=20 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/v1/health').status==200 else 1)"
CMD ["python", "-m", "yubiguard.api"]
