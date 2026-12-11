"""Sync server configs back to GitHub as a pull request.

Flow (per request): pull the latest master, layer the bot's new Amnezia peers
and VLESS clients on top, open a PR against master. Implemented with the
GitHub REST API — no git binary or clone inside the container.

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
GIT_VLESS_PATH = "xray/clients.json"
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


async def _delete_branch(client, repo: str, branch: str | None, headers: dict) -> None:
    if not branch:
        return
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


def _read_local(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


async def _get_json(client, repo: str, path: str, branch: str, headers: dict, *, allow_missing: bool = False):
    """Return (sha, data). A missing file is (None, {"clients": {}}) when allowed."""
    fr = await client.get(
        f"{API}/repos/{repo}/contents/{path}",
        headers=headers,
        params={"ref": branch},
    )
    if fr.status_code == 404 and allow_missing:
        return None, {"clients": {}}
    fr.raise_for_status()
    body = fr.json()
    data = json.loads(base64.b64decode(body["content"]).decode("utf-8"))
    return body["sha"], data


async def _put_json(client, repo: str, path: str, branch: str, headers: dict, sha, data: dict, message: str) -> None:
    payload: dict = {
        "message": message,
        "content": _b64(data),
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha
    cu = await client.put(
        f"{API}/repos/{repo}/contents/{path}",
        headers=headers,
        json=payload,
    )
    cu.raise_for_status()


async def sync(cfg: dict) -> tuple[bool, str]:
    token = (cfg.get("TG_GITHUB_TOKEN") or "").strip()
    repo = (cfg.get("TG_GITHUB_REPO") or "").strip()
    if not token or not repo:
        return False, "не заданы TG_GITHUB_TOKEN / TG_GITHUB_REPO"

    branch = cfg.get("TG_GITHUB_BRANCH") or "master"
    try:
        local_wg = _read_local(Path(cfg["WG_JSON_PATH"]))
    except (OSError, json.JSONDecodeError) as e:
        return False, f"не прочитал wg0.json: {e}"
    if local_wg is None:
        return False, "не нашёл wg0.json"

    vless_path = Path(cfg.get("VLESS_CLIENTS_PATH") or "/opt/unlock/xray/clients.json")
    try:
        local_vless = _read_local(vless_path)
    except (OSError, json.JSONDecodeError) as e:
        return False, f"не прочитал clients.json: {e}"

    headers = _headers(token)
    new_branch: str | None = None
    async with httpx.AsyncClient(timeout=30) as c:
        try:
            ref = await c.get(
                f"{API}/repos/{repo}/git/ref/heads/{branch}", headers=headers
            )
            ref.raise_for_status()
            master_head = ref.json()["object"]["sha"]

            wg_sha, master_wg = await _get_json(c, repo, GIT_WG_PATH, branch, headers)
            merged_wg, wg_added = _merge(master_wg, local_wg)

            vless_added = 0
            vless_sha = None
            merged_vless = None
            if local_vless is not None:
                vless_sha, master_vless = await _get_json(
                    c, repo, GIT_VLESS_PATH, branch, headers, allow_missing=True
                )
                merged_vless, vless_added = _merge(master_vless, local_vless)

            if wg_added == 0 and vless_added == 0:
                return True, "изменений нет — PR не нужен"

            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            new_branch = f"tg-bot/{stamp}"
            nb = await c.post(
                f"{API}/repos/{repo}/git/refs",
                headers=headers,
                json={"ref": f"refs/heads/{new_branch}", "sha": master_head},
            )
            nb.raise_for_status()

            parts: list[str] = []
            if wg_added:
                await _put_json(
                    c, repo, GIT_WG_PATH, new_branch, headers, wg_sha, merged_wg,
                    f"feat: tg-bot — {wg_added} Amnezia client(s)",
                )
                parts.append(f"{wg_added} Amnezia")
            if vless_added and merged_vless is not None:
                await _put_json(
                    c, repo, GIT_VLESS_PATH, new_branch, headers, vless_sha, merged_vless,
                    f"feat: tg-bot — {vless_added} VLESS client(s)",
                )
                parts.append(f"{vless_added} VLESS")

            summary = ", ".join(parts)
            pr = await c.post(
                f"{API}/repos/{repo}/pulls",
                headers=headers,
                json={
                    "title": f"tg-bot: add {summary}",
                    "head": new_branch,
                    "base": branch,
                    "body": "Новые конфиги, добавленные через tg-бота.",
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
