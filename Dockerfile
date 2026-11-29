# Upstream outlook-ews-mcp at a pinned commit, built from its own uv.lock, plus ews-gate on top.
ARG UPSTREAM_SHA=74a85a5c6da01d43d0ae07ba9a3159d8d4d2c8b4
FROM ghcr.io/astral-sh/uv:latest@sha256:4a1f3666816dafadd20ceb71eac9a7d56d7ef30279f7d64048519ab901ada336 AS uv
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS builder
ARG UPSTREAM_SHA
COPY --from=uv /uv /bin/
ADD https://github.com/viartemev/outlook-ews-mcp.git#${UPSTREAM_SHA} /upstream
WORKDIR /upstream
RUN uv sync --frozen --no-dev --no-editable
COPY pyproject.toml /gate/
COPY ews_gate /gate/ews_gate
RUN uv pip install --python /upstream/.venv/bin/python --no-deps /gate

FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
LABEL org.opencontainers.image.source="https://github.com/jamin-peckham/ews-gate" \
      org.opencontainers.image.description="Multi-denizen gateway for outlook-ews-mcp" \
      org.opencontainers.image.licenses="MIT"
RUN groupadd --gid 1000 gate && useradd --uid 1000 --gid gate --no-create-home gate \
 && mkdir /data && chown gate:gate /data
COPY --from=builder /upstream/.venv /upstream/.venv
COPY --from=builder /upstream/LICENSE /licenses/outlook-ews-mcp.LICENSE
COPY LICENSE /licenses/ews-gate.LICENSE
ENV PATH="/upstream/.venv/bin:${PATH}" PYTHONDONTWRITEBYTECODE=1
USER gate
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["ews-gate"]
