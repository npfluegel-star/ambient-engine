FROM python:3.12-slim
WORKDIR /srv

# Tailscale binaries (for tailnet-only exposure when TS_AUTHKEY is set).
COPY --from=docker.io/tailscale/tailscale:stable /usr/local/bin/tailscaled /usr/local/bin/tailscaled
COPY --from=docker.io/tailscale/tailscale:stable /usr/local/bin/tailscale /usr/local/bin/tailscale
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir "fastapi>=0.115" "uvicorn>=0.34" "jinja2>=3.1"

COPY app ./app
COPY entrypoint.sh ./entrypoint.sh
RUN chmod +x ./entrypoint.sh

ENV DATA_DIR=/data PORT=8080
EXPOSE 8080
CMD ["./entrypoint.sh"]
