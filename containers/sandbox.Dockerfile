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

# Ghidra (NSA, Apache-2.0) for static analysis of native binaries the agents fetch
# from a target (APK .so files, desktop apps, firmware). Kali's package brings its
# own JDK. Adds about 1 GB; build without it with WITH_GHIDRA=0
# (compose: SENKO_SANDBOX_GHIDRA=0 in .env). Agents use it through `ghidra-tool`.
ARG WITH_GHIDRA=1
USER root
COPY containers/ghidra/ /opt/senko/ghidra/
RUN if [ "$WITH_GHIDRA" = "1" ]; then \
        apt-get update && \
        apt-get install -y --no-install-recommends ghidra && \
        rm -rf /var/lib/apt/lists/*; \
    fi && \
    chmod 0755 /opt/senko/ghidra/ghidra-tool && \
    ln -sf /opt/senko/ghidra/ghidra-tool /usr/local/bin/ghidra-tool
USER pentester
