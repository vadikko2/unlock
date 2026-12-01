"""Sync the server's wg0.json back to GitHub as a pull request.

Flow (per request): pull the latest master, layer the bot's new configs on top,
open a PR against master. Implemented with the GitHub REST API — no git binary
or clone inside the container.

Required fine-grained PAT permissions on the repo:
  * Contents: Read and write
  * Pull requests: Read and write

If the PR cannot be opened (e.g. the token lacks pull-requests permission), the
branch created for it is deleted again so no orphan branch with keys is left.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

GIT_WG_PATH = "amnezia/wireguard/wg0.json"
API = "https://api.github.com"


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _b64(data: dict) -> str:
    return base64.b64encode(
        json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    ).decode()


def _merge(master: dict, local: dict) -> tuple[dict, int]:
    """Union the local clients into master's document.

    The server block stays master's (the bot never touches it). Returns the
    merged document and how many clients were newly added.
    """
    merged = dict(master)
    master_clients = dict(master.get("clients") or {})
    added = 0
    for cid, cl in (local.get("clients") or {}).items():
        if cid not in master_clients:
            master_clients[cid] = cl
            added += 1
    merged["clients"] = master_clients
    return merged, added


async def _delete_branch(client, repo: str, branch: str, headers: dict) -> None:
    try:
        await client.delete(
            f"{API}/repos/{repo}/git/refs/heads/{branch}", headers=headers
        )
    except Exception:  # noqa: BLE001 — best-effort cleanup
        pass


def _err_msg(status: int, text: str) -> str:
    msg = f"HTTP {status}: {text[:200]}"
    if status == 403:
        msg += "\n(проверь, что у токена есть права Contents: R/W и Pull requests: R/W)"
    return msg


async def sync(cfg: dict) -> tuple[bool, str]:
    token = (cfg.get("TG_GITHUB_TOKEN") or "").strip()
    repo = (cfg.get("TG_GITHUB_REPO") or "").strip()
    if not token or not repo:
        return False, "не заданы TG_GITHUB_TOKEN / TG_GITHUB_REPO"

    branch = cfg.get("TG_GITHUB_BRANCH") or "master"
    local = Path(cfg["WG_JSON_PATH"])
    try:
        local_data = json.loads(local.read_text(encoding="utf-8"))
    except OSError as e:
        return False, f"не прочитал wg0.json: {e}"

    headers = _headers(token)
    new_branch: str | None = None
    async with httpx.AsyncClient(timeout=30) as c:
        try:
            # 1. pull latest master (head sha + current wg0.json)
            ref = await c.get(
                f"{API}/repos/{repo}/git/ref/heads/{branch}", headers=headers
            )
            ref.raise_for_status()
            master_head = ref.json()["object"]["sha"]

            fr = await c.get(
                f"{API}/repos/{repo}/contents/{GIT_WG_PATH}",
                headers=headers,
                params={"ref": branch},
            )
            fr.raise_for_status()
            master_file = fr.json()
            master_sha = master_file["sha"]
            master_data = json.loads(
                base64.b64decode(master_file["content"]).decode("utf-8")
            )

            # 2. layer the bot's configs on top of master
            merged, added = _merge(master_data, local_data)
            if added == 0:
                return True, "изменений нет — PR не нужен"

            # 3. new branch from master
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            new_branch = f"tg-bot/{stamp}"
            nb = await c.post(
                f"{API}/repos/{repo}/git/refs",
                headers=headers,
                json={"ref": f"refs/heads/{new_branch}", "sha": master_head},
            )
            nb.raise_for_status()

            # 4. commit wg0.json onto the branch
            cu = await c.put(
                f"{API}/repos/{repo}/contents/{GIT_WG_PATH}",
                headers=headers,
                json={
                    "message": f"feat: tg-bot — {added} new client(s)",
                    "content": _b64(merged),
                    "sha": master_sha,
                    "branch": new_branch,
                },
            )
            cu.raise_for_status()

            # 5. open the PR
            pr = await c.post(
                f"{API}/repos/{repo}/pulls",
                headers=headers,
                json={
                    "title": f"tg-bot: add {added} VPN config(s)",
                    "head": new_branch,
                    "base": branch,
                    "body": "Новые пиры, добавленные через tg-бота.",
                },
            )
            pr.raise_for_status()
            return True, "PR создан: " + pr.json().get("html_url", new_branch)
        except httpx.HTTPStatusError as e:
            await _delete_branch(c, repo, new_branch, headers)
            return False, _err_msg(e.response.status_code, e.response.text)
        except Exception as e:  # noqa: BLE001
            await _delete_branch(c, repo, new_branch, headers)
            return False, str(e)
