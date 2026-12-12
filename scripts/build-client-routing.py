#!/usr/bin/env python3
"""Compile amnezia/client-routing.yaml into AllowedIPs artifacts for the bot."""

from __future__ import annotations

import argparse
import json
import socket
import sys
import urllib.request
from ipaddress import IPv4Network, collapse_addresses, ip_network
from pathlib import Path

try:
    import yaml
except ImportError:
    print("PyYAML is required: pip install pyyaml", file=sys.stderr)
    raise SystemExit(1)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "amnezia" / "client-routing.yaml"
DEFAULT_OUT = ROOT / "amnezia" / "build"

PRIVATE_V4 = [
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
    IPv4Network("169.254.0.0/16"),
    IPv4Network("127.0.0.0/8"),
]

# Rough WireGuard/Amnezia header size without AllowedIPs (keys + Jc/H* lines).
CONF_OVERHEAD = 700
QR_BUDGET = 2200
# Android Binder ~1MB; tens of thousands of AllowedIPs → TransactionTooLargeException.
DEFAULT_MAX_ALLOWED_CIDRS = 400
IPDENY_URL = "https://www.ipdeny.com/ipblocks/data/aggregated/{cc}-aggregated.zone"


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _parse_cidrs(lines: list[str], *, source: str) -> list[IPv4Network]:
    nets: list[IPv4Network] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            net = ip_network(line, strict=False)
        except ValueError as exc:
            raise SystemExit(f"{source}: bad CIDR {line!r}: {exc}") from exc
        if net.version != 4:
            raise SystemExit(f"{source}: only IPv4 is supported ({line})")
        nets.append(net)  # type: ignore[arg-type]
    return nets


def _read_cidr_file(path: Path) -> list[IPv4Network]:
    if not path.is_file():
        raise SystemExit(f"list file not found: {path}")
    return _parse_cidrs(path.read_text(encoding="utf-8").splitlines(), source=str(path))


def _resolve_domain(name: str) -> list[IPv4Network]:
    nets: list[IPv4Network] = []
    try:
        infos = socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SystemExit(f"domain {name!r} did not resolve: {exc}") from exc
    seen: set[str] = set()
    for info in infos:
        addr = info[4][0]
        if addr in seen:
            continue
        seen.add(addr)
        nets.append(IPv4Network(f"{addr}/32"))
    if not nets:
        raise SystemExit(f"domain {name!r} resolved to no A records")
    return nets


def _fetch_country(cc: str, cache_dir: Path, *, refresh: bool) -> list[IPv4Network]:
    code = cc.strip().lower()
    if len(code) != 2 or not code.isalpha():
        raise SystemExit(f"bad country code: {cc!r}")
    cache_path = cache_dir / f"{code}.zone"
    text = ""
    if refresh or not cache_path.is_file():
        url = IPDENY_URL.format(cc=code)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "unlock-routing/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(text, encoding="utf-8")
            print(f"updated cache {cache_path.name} from {url}")
        except Exception as exc:
            if cache_path.is_file():
                print(f"warn: fetch {url} failed ({exc}); using {cache_path}", file=sys.stderr)
            else:
                raise SystemExit(f"cannot fetch {url} and no cache at {cache_path}: {exc}") from exc
    if not text:
        text = cache_path.read_text(encoding="utf-8")
    return _parse_cidrs(text.splitlines(), source=str(cache_path))


def _expand_entries(
    entries: list | None,
    *,
    base_dir: Path,
    cache_dir: Path,
    refresh: bool,
) -> list[IPv4Network]:
    nets: list[IPv4Network] = []
    for item in entries or []:
        if not isinstance(item, dict) or len(item) != 1:
            raise SystemExit(f"list entry must be a single-key mapping, got {item!r}")
        kind, value = next(iter(item.items()))
        if kind == "cidr":
            nets.extend(_parse_cidrs([str(value)], source="cidr"))
        elif kind == "file":
            nets.extend(_read_cidr_file((base_dir / str(value)).resolve()))
        elif kind == "country":
            nets.extend(_fetch_country(str(value), cache_dir, refresh=refresh))
        elif kind == "domain":
            nets.extend(_resolve_domain(str(value)))
        else:
            raise SystemExit(f"unknown list entry kind: {kind!r}")
    return nets


def _to_ranges(nets: list[IPv4Network]) -> list[tuple[int, int]]:
    ranges = [(int(n.network_address), int(n.broadcast_address)) for n in nets]
    if not ranges:
        return []
    ranges.sort()
    merged: list[tuple[int, int]] = [ranges[0]]
    for start, end in ranges[1:]:
        ps, pe = merged[-1]
        if start <= pe + 1:
            merged[-1] = (ps, max(pe, end))
        else:
            merged.append((start, end))
    return merged


def _invert_ranges(blocked: list[tuple[int, int]]) -> list[tuple[int, int]]:
    lo, hi = 0, 2**32 - 1
    out: list[tuple[int, int]] = []
    cursor = lo
    for start, end in blocked:
        if cursor < start:
            out.append((cursor, start - 1))
        cursor = max(cursor, end + 1)
    if cursor <= hi:
        out.append((cursor, hi))
    return out


def _range_to_cidrs(start: int, end: int) -> list[IPv4Network]:
    nets: list[IPv4Network] = []
    cur = start
    while cur <= end:
        host_bits = 0
        while host_bits < 32:
            size = 1 << (host_bits + 1)
            if cur & (size - 1):
                break
            if cur + size - 1 > end:
                break
            host_bits += 1
        size = 1 << host_bits
        prefix = 32 - host_bits
        nets.append(IPv4Network((cur, prefix)))
        cur += size
    return nets


def _union(nets: list[IPv4Network]) -> list[IPv4Network]:
    return list(collapse_addresses(nets))


def _coarsen(nets: list[IPv4Network], prefix: int) -> list[IPv4Network]:
    """Expand networks to at most `prefix` (larger blocks), then collapse.

    Over-approximates excludes so the AllowedIPs complement stays small enough
    for AmneziaWG on Android (TransactionTooLargeException otherwise).
    """
    if prefix < 0 or prefix > 32:
        raise SystemExit(f"exclude_coarsen_prefix out of range: {prefix}")
    out: list[IPv4Network] = []
    for net in nets:
        if net.prefixlen > prefix:
            out.append(net.supernet(new_prefix=prefix))
        else:
            out.append(net)
    return _union(out)


def _subtract(base: list[IPv4Network], remove: list[IPv4Network]) -> list[IPv4Network]:
    if not base:
        return []
    if not remove:
        return _union(base)
    kept = _invert_ranges(_to_ranges(remove))
    base_ranges = _to_ranges(base)
    # Intersect kept with base by walking both sorted range lists.
    out_ranges: list[tuple[int, int]] = []
    i = j = 0
    while i < len(base_ranges) and j < len(kept):
        bs, be = base_ranges[i]
        ks, ke = kept[j]
        start = max(bs, ks)
        end = min(be, ke)
        if start <= end:
            out_ranges.append((start, end))
        if be < ke:
            i += 1
        else:
            j += 1
    nets: list[IPv4Network] = []
    for start, end in out_ranges:
        nets.extend(_range_to_cidrs(start, end))
    return _union(nets)


def compile_profile(
    profile_id: str,
    profile: dict,
    defaults: dict,
    *,
    base_dir: Path,
    cache_dir: Path,
    refresh: bool,
) -> dict:
    merged = _deep_merge(defaults, profile)
    client = merged.get("client") or {}
    routing = merged.get("routing") or {}
    start = str(routing.get("start") or "all").lower()
    if start not in {"all", "none"}:
        raise SystemExit(f"profile {profile_id}: routing.start must be all|none")

    include = _expand_entries(
        routing.get("include"), base_dir=base_dir, cache_dir=cache_dir, refresh=refresh
    )
    exclude_raw = _expand_entries(
        routing.get("exclude"), base_dir=base_dir, cache_dir=cache_dir, refresh=refresh
    )
    if routing.get("exclude_private", True):
        exclude_raw = list(exclude_raw) + list(PRIVATE_V4)

    if start == "all":
        base = [IPv4Network("0.0.0.0/0")]
    else:
        base = []

    max_cidrs = routing.get("max_allowed_cidrs")
    if max_cidrs is None:
        max_cidrs = DEFAULT_MAX_ALLOWED_CIDRS if start == "all" and exclude_raw else 0
    max_cidrs = int(max_cidrs)

    coarsen_prefix = routing.get("exclude_coarsen_prefix")
    if coarsen_prefix is None and max_cidrs and exclude_raw:
        coarsen_prefix = 12
    coarsen_prefix = int(coarsen_prefix) if coarsen_prefix is not None else None

    exclude = (
        _coarsen(exclude_raw, coarsen_prefix) if coarsen_prefix is not None else exclude_raw
    )
    # Include always wins: needed after coarsen, which over-excludes (e.g. Telegram DCs).
    allowed = _union(_subtract(_union(base), exclude) + include)

    # If still too many routes for Android, coarsen excludes further (larger blocks).
    used_prefix = coarsen_prefix
    while max_cidrs and len(allowed) > max_cidrs and used_prefix is not None and used_prefix > 8:
        used_prefix -= 1
        exclude = _coarsen(exclude_raw, used_prefix)
        allowed = _union(_subtract(_union(base), exclude) + include)
        print(
            f"warn: {profile_id}: coarsened excludes to /{used_prefix} "
            f"→ {len(allowed)} AllowedIPs (cap {max_cidrs})",
            file=sys.stderr,
        )

    if max_cidrs and len(allowed) > max_cidrs:
        raise SystemExit(
            f"profile {profile_id}: AllowedIPs still {len(allowed)} after coarsen "
            f"(cap {max_cidrs}); raise max_allowed_cidrs or change routing"
        )

    if not allowed and start == "all":
        raise SystemExit(f"profile {profile_id}: AllowedIPs empty after exclude")
    if not allowed and start == "none" and not include:
        raise SystemExit(f"profile {profile_id}: start=none needs non-empty include")

    allowed_text = ",".join(str(n) for n in allowed)
    dns = str(client.get("dns") or "1.1.1.1")
    mtu = int(client.get("mtu") or 1280)
    keepalive = int(client.get("persistent_keepalive") or 25)
    est_conf = CONF_OVERHEAD + len(allowed_text)
    return {
        "id": profile_id,
        "label": str(profile.get("label") or profile_id),
        "description": str(profile.get("description") or ""),
        "suggest_profile": profile.get("suggest_profile") or None,
        "allowed_ips": allowed_text,
        "dns": dns,
        "mtu": mtu,
        "persistent_keepalive": keepalive,
        "cidr_count": len(allowed),
        "qr_ok": est_conf <= QR_BUDGET,
        "copy_ok": est_conf <= 256,
        "est_conf_bytes": est_conf,
        "exclude_coarsen_prefix": used_prefix,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--refresh-countries",
        action="store_true",
        help="re-download country zones even when cache exists",
    )
    args = parser.parse_args()
    config_path = args.config.resolve()
    if not config_path.is_file():
        raise SystemExit(f"config not found: {config_path}")

    doc = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if int(doc.get("version") or 1) != 1:
        raise SystemExit("unsupported client-routing.yaml version")
    profiles = doc.get("profiles") or {}
    if not isinstance(profiles, dict) or not profiles:
        raise SystemExit("client-routing.yaml needs a non-empty profiles map")
    defaults = doc.get("defaults") or {}
    default_profile = doc.get("default_profile") or next(iter(profiles))
    if default_profile not in profiles:
        raise SystemExit(f"default_profile {default_profile!r} missing from profiles")

    base_dir = config_path.parent
    cache_dir = base_dir / "cache"
    out_dir = args.out_dir.resolve()
    profiles_dir = out_dir / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)

    manifest: list[dict] = []
    # Put default_profile first for the bot keyboard.
    order = [default_profile] + [pid for pid in profiles if pid != default_profile]
    for profile_id in order:
        compiled = compile_profile(
            profile_id,
            profiles[profile_id],
            defaults,
            base_dir=base_dir,
            cache_dir=cache_dir,
            refresh=args.refresh_countries,
        )
        dest = profiles_dir / profile_id
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "allowed-ips.txt").write_text(compiled["allowed_ips"] + "\n", encoding="utf-8")
        meta = {
            "id": compiled["id"],
            "label": compiled["label"],
            "description": compiled["description"],
            "suggest_profile": compiled["suggest_profile"],
            "dns": compiled["dns"],
            "mtu": compiled["mtu"],
            "persistent_keepalive": compiled["persistent_keepalive"],
            "cidr_count": compiled["cidr_count"],
            "qr_ok": compiled["qr_ok"],
            "copy_ok": compiled["copy_ok"],
            "est_conf_bytes": compiled["est_conf_bytes"],
            "exclude_coarsen_prefix": compiled.get("exclude_coarsen_prefix"),
        }
        (dest / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        manifest.append(
            {
                "id": compiled["id"],
                "label": compiled["label"],
                "description": compiled["description"],
                "suggest_profile": compiled["suggest_profile"],
                "qr_ok": compiled["qr_ok"],
                "copy_ok": compiled["copy_ok"],
                "cidr_count": compiled["cidr_count"],
            }
        )
        print(
            f"{profile_id}: {compiled['cidr_count']} CIDRs, "
            f"~{compiled['est_conf_bytes']} B, qr_ok={compiled['qr_ok']}"
        )

    (out_dir / "profiles.json").write_text(
        json.dumps(
            {"default_profile": default_profile, "profiles": manifest},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {out_dir}")


if __name__ == "__main__":
    main()
