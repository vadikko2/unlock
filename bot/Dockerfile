FROM python:3.12-slim

# wireguard-tools provides the `wg` binary (genkey/pubkey/genpsk), the same
# source of keys as scripts/add-amnezia-client.py.
RUN apt-get update \
 && apt-get install -y --no-install-recommends wireguard-tools \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Build context is the repo root (see docker-compose.yml).
COPY bot/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && pip install --no-cache-dir pyyaml

COPY bot/ ./
COPY scripts/build-client-routing.py /tmp/build-client-routing.py
COPY amnezia/client-routing.yaml /tmp/routing/client-routing.yaml
COPY amnezia/lists /tmp/routing/lists
COPY amnezia/cache /tmp/routing/cache

# Bake AllowedIPs / DNS profiles into the image. Network is optional: cache/*.zone
# is committed for offline builds; --refresh-countries updates when reachable.
RUN python /tmp/build-client-routing.py \
      --config /tmp/routing/client-routing.yaml \
      --out-dir /app/routing \
 && rm -f /tmp/build-client-routing.py

ENV CLIENT_ROUTING_DIR=/app/routing

CMD ["python", "-m", "main"]
