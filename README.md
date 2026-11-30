# unlock

Personal VPN (AmneziaWG) and a shared HTTP proxy (GOST) for Cursor, Claude Code, Codex and other AI agents. The VDS may be on 62yun or Timeweb; DNS for the domain always lives in Timeweb.

Everything runs in Docker Compose. The single source of truth for VPN peers is `amnezia/wireguard/wg0.json`, so configs survive a server rebuild. Deployment is automatic on push to `master`.

---

## How it works

The stack is in `docker-compose.yml` and runs on the server in `/opt/unlock`:

1. **`amnezia-wg-easy`** — WireGuard with Amnezia obfuscation (UDP `443`) and a web UI (TCP `51822`). Mounts `./amnezia/wireguard`, which holds `wg0.json`.
2. **`http-proxy`** — a shared GOST proxy (TCP `1080`) with basic auth that tunnels Cursor, Claude Code, Codex and any other agent.

The repository is **private**: `wg0.json` contains client private keys.

---

## Setup from scratch

1. **Server:** a clean Ubuntu VDS. Install Docker and Compose, add your key and the public key from `.deploy-keys/gha_deploy.pub` to `/root/.ssh/authorized_keys`. On 62yun the root password is taken once from the panel, then key-only; the NIC there is `ens192`, not `eth0`.
2. **DNS:** an A record for `DOMAIN` in Timeweb pointing at the server's IPv4 (TTL `300`, no Cloudflare proxy). The VDS host and the DNS host can differ.
3. **GitHub Secrets & Variables:**
   - **Secrets:** `DEPLOY_HOST` (server IP), `DEPLOY_USER` (`root`), `DEPLOY_SSH_KEY` (deploy private key).
   - **Variables:** `WG_HOST` (domain), `AMNEZIA_PASSWORD` (panel password), `PROXY_USER` / `PROXY_PASSWORD` (proxy login/password), `PROXY_PORT` (`1080`), `WG_PORT` (`443`), `AMNEZIA_UI_PORT` (`51822`), `AMNEZIA_LANGUAGE` (`ru`).
4. **Run:** push to `master` generates `.env` from the GitHub variables/secrets, syncs files and starts the stack. Locally: `cp .env.example .env && docker compose up -d`.

---

## VPN peers

Peers live in `amnezia/wireguard/wg0.json` (tracked). Add one, commit and push — the server rebuilds `wg0.conf` from it on the next deploy.

```bash
make add-client NAME="Phone"
git add amnezia/wireguard/wg0.json && git commit -m "feat: add client Phone" && git push
make list-clients
make export-client NAME="Phone"   # rebuild clients/Phone.conf
```

Don't create peers through the web panel.

---

## Connecting AI agents through the proxy

The shared `http-proxy` (basic auth) tunnels any agent's HTTPS traffic. Always use the domain in the proxy URL, never a raw IP — after an IP change only the DNS record is updated and the URL stays the same. `DOMAIN` below = the value of `WG_HOST`.

### Claude Code

In `~/.claude/settings.json`, under `env`:

```json
{
  "env": {
    "HTTPS_PROXY": "http://PROXY_USER:PROXY_PASSWORD@DOMAIN:1080",
    "HTTP_PROXY": "http://PROXY_USER:PROXY_PASSWORD@DOMAIN:1080",
    "NO_PROXY": "localhost,127.0.0.1,::1,.local,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
  }
}
```

- Always include the `http://` scheme.
- `NO_PROXY` keeps local/private traffic off the proxy — Claude Code applies the proxy to its whole HTTP stack (API, WebFetch, MCP, plugins), not just model requests.
- Verify the active proxy with `/status` (the `Proxy` row) or `claude --debug`.

### Cursor

In Cursor settings (`Cmd + Shift + P` → `Preferences: Open User Settings (JSON)`):

```json
"http.proxy": "http://PROXY_USER:PROXY_PASSWORD@DOMAIN:1080",
"http.proxyStrictSSL": true,
"http.proxySupport": "override",
"cursor.general.disableHttp2": true
```

- `cursor.general.disableHttp2: true` is critical — without it AI response streaming hangs.
- Restart Cursor fully after saving.

### Codex (OpenAI Codex CLI)

Export the standard proxy variables before starting `codex`:

```bash
export HTTPS_PROXY="http://PROXY_USER:PROXY_PASSWORD@DOMAIN:1080"
export HTTP_PROXY="http://PROXY_USER:PROXY_PASSWORD@DOMAIN:1080"
export NO_PROXY="localhost,127.0.0.1,::1,.local,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
```

### Other agents

Any agent that honors the standard `HTTPS_PROXY` / `HTTP_PROXY` / `NO_PROXY` variables works the same way — the proxy is generic and doesn't care about the target host.

---

## Deploy / verifying the rename (`cursor-proxy` → `http-proxy`)

Deploy on push to `master` creates `http-proxy` and removes the old `cursor-proxy` (`--remove-orphans`). Port `1080` and the `PROXY_*` variables are unchanged — no VDS firewall changes.

Verify on the server after a green run:

```bash
cd /opt/unlock
docker compose ps                    # should show http-proxy, not cursor-proxy
docker ps -a | grep cursor-proxy     # empty — old container removed
docker logs -f http-proxy            # live agent requests
```

Check the proxy from the server itself (credentials from `/opt/unlock/.env`):

```bash
curl -sS -x http://USER:PASSWORD@127.0.0.1:1080 https://api.ipify.org
```

Manual fallback if the deploy didn't run:

```bash
cd /opt/unlock
docker compose down
docker compose up -d --build --remove-orphans
```

---

## Changing the IP or moving to another VDS

`WG_HOST` and the proxy URL in the agents always stay the domain. What changes is the A record in Timeweb and the `DEPLOY_HOST` secret.

1. Put the new address on the machine (62yun: "Replace IP" in the panel, or a new server; Timeweb: a floating IP in the same zone, added on `eth0` as `/32`).
2. From home, not through the tunnel, confirm the address is reachable before touching DNS.
3. Update the A record in Timeweb (TTL `300`) and `DEPLOY_HOST`; run Deploy to VDS and wait for green.
4. `dig +short DOMAIN` should show the new IP.
5. Toggle the Amnezia tunnel off/on (don't re-issue keys) and restart the agents — live sockets to the old IP don't drop by themselves.

---

## Troubleshooting

### VPN won't connect

```bash
docker compose -f /opt/unlock/docker-compose.yml ps
docker exec amnezia-wg-easy wg show
```

Check TCP `1080` and that UDP `443` reaches the server (from home, not through the tunnel).

### An agent won't work through the proxy

```bash
docker logs -f http-proxy      # look for lines like [http] ... <-> <api host>:443
curl -sS -x http://USER:PASSWORD@127.0.0.1:1080 https://api.ipify.org
```

For Cursor specifically: make sure `cursor.general.disableHttp2: true` and the editor was restarted.

### Config desync or breakage

```bash
cd /opt/unlock
docker compose down
docker compose up -d --build
```

`amnezia-wg-easy` rebuilds a working `wg0.conf` from the mounted `amnezia/wireguard/wg0.json`.
