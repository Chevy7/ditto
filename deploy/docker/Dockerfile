# Renovate updates tags and digests together; builds always consume immutable multi-arch bases.
FROM ghcr.io/astral-sh/uv:0.12.7@sha256:95f2aa1fe59274951cfe9b0cbc7972e879ff1004bc8945d130a32eb0dbd85945 AS uv
FROM docker.io/library/python:3.13.14-slim-trixie@sha256:9662417aace5ae7b8e2609cce472b72a8958e134ba372808abe9cc1a0c0125e6 AS builder

WORKDIR /opt/ditto
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_PREFERENCE=only-system UV_PYTHON_DOWNLOADS=never
COPY uv.lock pyproject.toml .python-version README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --python /usr/local/bin/python \
    && UV_PROJECT_ENVIRONMENT=/opt/build-venv \
       uv sync --locked --only-group build --no-install-project --python /usr/local/bin/python
COPY packages/ ./packages/
COPY apps/backend/ ./apps/backend/
# Build the single first-party wheel offline using locked hatchling (zero PyPI access).
RUN --mount=type=cache,target=/root/.cache/uv \
    uv build --wheel --offline --no-build-isolation --python /opt/build-venv/bin/python --out-dir /tmp/dist \
    && uv pip install --offline --no-deps --python /opt/ditto/.venv/bin/python /tmp/dist/ditto-*.whl \
    && rm -rf /tmp/dist /opt/build-venv \
    && mkdir -p /runtime/var/lib/ditto /runtime/var/cache/ditto /runtime/var/log/ditto \
    && chown -R 65532:65532 /runtime/var \
    && rm -rf /usr/local/lib/python3.13/ensurepip \
    && find /usr/local/lib/python3.13/site-packages -maxdepth 1 \
         \( -name 'pip*' -o -name 'setuptools*' -o -name 'wheel*' \) -exec rm -rf {} +

FROM docker.io/library/python:3.13.14-slim-trixie@sha256:9662417aace5ae7b8e2609cce472b72a8958e134ba372808abe9cc1a0c0125e6 AS python-runtime
RUN rm -rf /usr/local/lib/python3.13/ensurepip \
    && find /usr/local/lib/python3.13/site-packages -maxdepth 1 \
         \( -name 'pip*' -o -name 'setuptools*' -o -name 'wheel*' \) -exec rm -rf {} +

FROM gcr.io/distroless/python3-debian13@sha256:d8a7b1a5a8bacc87574b8e37fafaa834f87acfca20ee2cbeddda6f4c8fa4764d AS debian-libraries

FROM gcr.io/distroless/base-debian13@sha256:923cd61432dc06a56a66d41059814c462411d341c2e5aec92f3f281667a6dd69 AS runtime

# Local `docker build` defaults to development so cohort metadata defaults do not crash startup;
# release and artifact-gate builds pass `--build-arg ENVIRONMENT=production` with verified identity.
ARG ENVIRONMENT=development
ARG DITTO_PRODUCT_VERSION=0+unknown
ARG DITTO_GIT_SHA=unknown
ARG DITTO_API_CONTRACT_VERSION=v1
ARG DITTO_API_CONTRACT_SHA256=
ARG DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH=

ENV DITTO_CONFIG_ROOT=/opt/ditto \
    DITTO_STATE_ROOT=/var/lib/ditto \
    DITTO_CACHE_ROOT=/var/cache/ditto \
    DITTO_LOG_DIR=/var/log/ditto \
    DITTO_WEB_DIST_DIR=/opt/ditto/web \
    DITTO_PRODUCT_VERSION=${DITTO_PRODUCT_VERSION} \
    DITTO_GIT_SHA=${DITTO_GIT_SHA} \
    DITTO_RESEARCH_CODE_VERSION=${DITTO_GIT_SHA} \
    DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH=${DITTO_RESEARCH_ENVIRONMENT_LOCK_HASH} \
    DITTO_API_CONTRACT_VERSION=${DITTO_API_CONTRACT_VERSION} \
    DITTO_API_CONTRACT_SHA256=${DITTO_API_CONTRACT_SHA256} \
    ENVIRONMENT=${ENVIRONMENT} \
    HOME=/tmp \
    PYTHON_VERSION=3.13.14 \
    PYTHONPATH=/opt/ditto/.venv/lib/python3.13/site-packages \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONNOUSERSITE=1 \
    PYTHONUNBUFFERED=1

LABEL org.opencontainers.image.title="Ditto" \
    org.opencontainers.image.source="https://github.com/Chevy7/ditto" \
    org.opencontainers.image.version="${DITTO_PRODUCT_VERSION}" \
    org.opencontainers.image.revision="${DITTO_GIT_SHA}" \
    io.ditto.api-contract.version="${DITTO_API_CONTRACT_VERSION}" \
    io.ditto.api-contract.sha256="${DITTO_API_CONTRACT_SHA256}"

# Debian 13 is usrmerged (/lib -> usr/lib), so copy /usr/lib once.
COPY --from=debian-libraries /usr/lib /usr/lib
COPY --from=python-runtime /usr/local /usr/local
COPY --from=builder --chown=65532:65532 /opt/ditto/.venv /opt/ditto/.venv
COPY --from=builder --chown=65532:65532 /runtime/var /var
COPY --chown=65532:65532 config/ /opt/ditto/config/
COPY --chown=65532:65532 apps/web/dist/ /opt/ditto/web/

USER 65532:65532
WORKDIR /opt/ditto

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["/usr/local/bin/python", "-c", "import urllib.request; response = urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=3); raise SystemExit(0 if response.status == 200 else 1)"]

ENTRYPOINT ["/usr/local/bin/python", "-m", "ditto_apps.cli.main"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
