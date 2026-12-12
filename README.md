# unlock

Personal VPN (AmneziaWG) and a shared HTTP proxy (GOST) for Cursor, Claude Code, Codex and other AI agents. The VDS may be on 62yun or Timeweb; DNS for the domain always lives in Timeweb.

Everything runs in Docker Compose. Amnezia peers live in `amnezia/wireguard/wg0.json`, VLESS clients in `xray/clients.json`. The REALITY private key stays in GitHub secrets and is written to `.env` on deploy. Deployment is automatic on push to `master`.

---

## How it works

The stack is in `docker-compose.yml` and runs on the server in `/opt/unlock`:

1. **`amnezia-wg-easy`** — WireGuard with Amnezia obfuscation (UDP `443`) and a web UI (TCP `51822`). Mounts `./amnezia/wireguard`, which holds `wg0.json`.
2. **`http-proxy`** — a shared GOST proxy (TCP `1080`) with basic auth that tunnels Cursor, Claude Code, Codex and any other agent.
3. **`xray`** — VLESS + REALITY on TCP `443` (Amnezia keeps UDP `443`). `xray/clients.json` is the client list; `xray/config.json` is rendered on the server and is not committed.
4. **`tg-bot`** — a whitelist-only Telegram bot that issues AmneziaWG and VLESS configs and reports VPN status. Commands and queries go through a `python-cqrs` mediator. Replies are rich messages (headings, tables, code, buttons inside the text). The two config actions are blue, a device is picked from buttons (or typed), and the menu stays on the latest message.

The repository is **private**: `wg0.json` contains client private keys, and `xray/clients.json` contains VLESS UUIDs.

---

## Setup from scratch

1. **Server:** a clean Ubuntu VDS. Install Docker and Compose, add your key and the public key from `.deploy-keys/gha_deploy.pub` to `/root/.ssh/authorized_keys`. On 62yun the root password is taken once from the panel, then key-only; the NIC there is `ens192`, not `eth0`.
2. **DNS:** an A record for `DOMAIN` in Timeweb pointing at the server's IPv4 (TTL `300`, no Cloudflare proxy). The VDS host and the DNS host can differ.
3. **GitHub Secrets & Variables:**
   - **Secrets:** `DEPLOY_HOST` (server IP), `DEPLOY_USER` (`root`), `DEPLOY_SSH_KEY` (deploy private key), `TG_BOT_TOKEN` (Telegram bot token from `@BotFather`), `TG_GITHUB_TOKEN` (optional — fine-grained PAT with `contents: write` **and** `pull-requests: write` on this repo, so the bot opens a PR with new peers), `VLESS_UUID`, `VLESS_PRIVATE_KEY`, `VLESS_PUBLIC_KEY`.
   - **Variables:** `WG_HOST` (domain), `AMNEZIA_PASSWORD` (panel password), `PROXY_USER` / `PROXY_PASSWORD` (proxy login/password), `PROXY_PORT` (`1080`), `WG_PORT` (`443`), `AMNEZIA_UI_PORT` (`51822`), `AMNEZIA_LANGUAGE` (`ru`), `TG_WHITELIST` (comma-separated Telegram usernames/ids, e.g. `vadkoz`), `TG_GITHUB_REPO` (e.g. `owner/repo`), `TG_GITHUB_BRANCH` (`master`), `VLESS_PORT` (`443`), `VLESS_SHORT_ID`, `VLESS_SNI`, `VLESS_DEST`.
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

### Client routing profiles

Bot-issued Amnezia configs get `AllowedIPs` / DNS / MTU from [`amnezia/client-routing.yaml`](amnezia/client-routing.yaml), not from `WG_ALLOWED_IPS` in `.env`. Profiles support include/exclude lists (`cidr`, `file`, `country`, optional `domain`). Country zones are cached under `amnezia/cache/` (e.g. `ru.zone`).

```bash
make build-client-routing                 # writes amnezia/build/ (gitignored)
# or: docker compose build tg-bot         # bakes /app/routing into the image
```

Only **new** issues pick up YAML changes; already-imported clients must re-import. IPv6 is not in `AllowedIPs` today. `domain:` entries are resolved at compile time and can go stale.

---

## Telegram bot

The `tg-bot` service issues AmneziaWG and VLESS configs. Anyone can use it after an owner confirms that the bot was added to that chat. Send `/start`, then:

- **Конфиг Amnezia** — blue button. First asks for a **routing mode** from `amnezia/client-routing.yaml` (baked into the bot image): **Повседневный** (foreign traffic via VPN; banks/VK/MAX/shops stay on the home ISP) or **Весь трафик** (everything via the VPS, with a nudge toward everyday mode). Then offers iPhone, Android, Mac, or a custom name, creates a peer, and sends the `.conf`. Everyday mode configs are large (many routes), so import is by **file**; QR/copy are skipped when they would not fit Telegram limits. On the server the peer is `login-name-uuid`. The menu sits under that message.

- **Конфиг VLESS** — same device buttons, appends a UUID to `xray/clients.json`, re-renders `config.json`, restarts `xray`, and sends one rich message in this order: the connection link, the app buttons, then the QR. The link is shown in a short form (`vless://uuid@host:port`) with the line «Нажми на ссылку, чтобы скопировать»; the tap copies the full link. Telegram's copy action holds 256 characters, so a very long profile name is omitted from the copied link, while the QR still carries it. The login lives only in `clients.json` and the Xray email.
- **Статус** — a compact striped table: `wg0.json` client count, panel reachability, online devices (handshake < 2 min via the wg-easy API), VLESS client count and whether Xray is listening, and the proxy egress IP. Each row is marked ✅, ⚠️, or ❌, the first line says whether anything is wrong, and «Обновить» runs the check again.
- **Подключиться к proxy** — a rich message with the proxy URL as a code block, a copy button and Проверка / Claude / Codex / Cursor inside the text. Each of those opens its own highlighted snippet. The menu stays under the message.
- **Синхронизировать с git** — not on the main menu. After a new config the owner gets a separate message with this button. It pulls latest master, layers the bot's new Amnezia peers and VLESS clients on top and opens a **PR** against master. Needs `TG_GITHUB_TOKEN` (fine-grained PAT with `contents: write` **and** `pull-requests: write`); on failure it deletes the temporary branch and reports why. Until that PR is merged, the next deploy restores the client list from `master`. The button is disabled while the sync runs.

If a client rejects a rich message, the bot sends the same content as ordinary text, a file and a photo.

`TG_WHITELIST` (usernames without `@`, or numeric ids, comma-separated) lists the owners. An owner is allowed immediately and receives an approve/deny prompt when someone else starts the bot or adds it to a group. Allow is green, deny is red; after the choice the buttons stay on the message and do nothing. Approved chats can request configs, status, and the proxy setup. Git sync stays with the owners. Approvals are stored in `data/bot/access.json` on the server and are not committed.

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

## Deploy

Deployment runs on every push to `master` via GitHub Actions: it syncs `docker-compose.yml`, `amnezia/` and `.env.example` to `/opt/unlock`, writes `.env` from the GitHub variables/secrets, then runs `docker compose up -d --build --remove-orphans`.

Verify on the server after a green run:

```bash
cd /opt/unlock
docker compose ps         # amnezia-wg-easy + http-proxy, both Up
docker logs -f http-proxy # live agent requests
```

Check the proxy from the server itself (credentials in `/opt/unlock/.env`):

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
