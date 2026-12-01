"""Best-effort push of the updated wg0.json back into the GitHub repo.

Uses the GitHub Contents API (a git commit under the hood) with a fine-grained
PAT that has `contents: write` on the repo. If the token/repo are not
configured, sync() reports a reason and the bot tells the user to push by hand.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx

GIT_WG_PATH = "amnezia/wireguard/wg0.json"
API = "https://api.github.com/repos/{repo}/contents/{path}"


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _merge_into_remote(remote: dict, local: dict) -> dict:
    raw = remote.get("content", "") or ""
    remote_data = json.loads(base64.b64decode(raw).decode("utf-8"))
    remote_clients = remote_data.setdefault("clients", {})
    for cid, cl in (local.get("clients") or {}).items():
        if cid not in remote_clients:
            remote_clients[cid] = cl
    return remote_data


def _body(data: dict) -> str:
    return base64.b64encode(
        json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    ).decode()


async def sync(cfg: dict) -> tuple[bool, str]:
    token = (cfg.get("TG_GITHUB_TOKEN") or "").strip()
    repo = (cfg.get("TG_GITHUB_REPO") or "").strip()
    if not token or not repo:
        return False, "не заданы TG_GITHUB_TOKEN / TG_GITHUB_REPO"

    branch = cfg.get("TG_GITHUB_BRANCH") or "master"
    local = Path(cfg["WG_JSON_PATH"])
    try:
        content = local.read_bytes()
    except OSError as e:
        return False, f"не прочитал wg0.json: {e}"

    url = API.format(repo=repo, path=GIT_WG_PATH)
    async with httpx.AsyncClient(timeout=20) as c:
        try:
            r = await c.get(url, headers=_headers(token), params={"ref": branch})
            r.raise_for_status()
            sha = r.json()["sha"]

            payload = {
                "message": "feat: tg-bot — add client",
                "content": base64.b64encode(content).decode(),
                "sha": sha,
                "branch": branch,
            }
            r2 = await c.put(url, headers=_headers(token), json=payload)
            if r2.status_code in (409, 422):
                # Someone changed the file meanwhile: fetch latest, merge our
                # new clients in, retry once.
                r3 = await c.get(url, headers=_headers(token), params={"ref": branch})
                r3.raise_for_status()
                remote = r3.json()
                merged = _merge_into_remote(remote, json.loads(content))
                payload2 = {
                    "message": "feat: tg-bot — add client",
                    "content": _body(merged),
                    "sha": remote["sha"],
                    "branch": branch,
                }
                r4 = await c.put(url, headers=_headers(token), json=payload2)
                r4.raise_for_status()
            else:
                r2.raise_for_status()
            return True, ""
        except httpx.HTTPStatusError as e:
            return False, f"HTTP {e.response.status_code}"
        except Exception as e:  # noqa: BLE001 — report any failure to the user
            return False, str(e)
