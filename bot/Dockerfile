FROM python:3.12-slim

# wireguard-tools provides the `wg` binary (genkey/pubkey/genpsk), the same
# source of keys as scripts/add-amnezia-client.py.
RUN apt-get update \
 && apt-get install -y --no-install-recommends wireguard-tools \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["python", "-m", "main"]
