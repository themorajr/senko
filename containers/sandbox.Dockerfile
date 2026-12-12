# Senko tool sandbox: the container the engine starts for each run (nmap, httpx,
# browser, proxy, ...). By default it is the upstream Strix sandbox under the
# Senko name, so it builds in seconds. For a fully local build from source use:
#   docker build -f containers/Dockerfile -t senko-sandbox:latest .
ARG UPSTREAM_SANDBOX=ghcr.io/usestrix/strix-sandbox:1.4.2
FROM ${UPSTREAM_SANDBOX}
LABEL org.opencontainers.image.title="senko-sandbox" \
      org.opencontainers.image.vendor="Kaolat" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.source="https://github.com/themorajr/senko" \
      org.opencontainers.image.description="Senko tool sandbox (based on the Strix sandbox, OmniSecure Inc.)"
