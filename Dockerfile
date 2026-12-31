# syntax=docker/dockerfile:1
# Linux MCP introspection container for sworks-mcp (Glama Firecracker MicroVM & CI).
# SolidWorks 3D/2D COM execution requires a Windows host with SolidWorks 2021-2026;
# this container exposes the full Stdio/HTTP MCP server contract, JSON Schema validator,
# and tool definitions on Linux.

FROM rust:1-slim-bookworm AS builder

WORKDIR /build

COPY Cargo.toml Cargo.lock spec.schema.json ./
COPY src/ ./src/

RUN cargo build --release --locked

FROM debian:bookworm-slim

LABEL org.opencontainers.image.title="sworks-mcp" \
      org.opencontainers.image.description="Spec-First Rust MCP server and CLI for SolidWorks 2021-2026 3D CAD modeling, assembly verification, and GB/ISO/ANSI 2D engineering drawings" \
      org.opencontainers.image.source="https://github.com/rime187/sworks-mcp" \
      org.opencontainers.image.licenses="MIT"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        python3 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 sworks \
    && useradd --uid 10001 --gid sworks --home-dir /app --no-create-home --shell /usr/sbin/nologin sworks \
    && mkdir -p /app/.cad /app/runs

WORKDIR /app

COPY --from=builder /build/target/release/sworks-mcp /usr/local/bin/sworks-mcp
COPY sworks.json spec.schema.json ./
COPY sw_kit/ ./sw_kit/

RUN chown -R sworks:sworks /app

ENV SWORKS_MCP_ROOT=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER sworks

ENTRYPOINT ["sworks-mcp"]
CMD ["serve", "--stdio"]
