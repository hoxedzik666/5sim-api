"""IP helpers: parsing, D5 truncation, allowlist floors and the Cloudflare export predicate (pure)."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

#: Same floors as `waf.apps` (ALLOWLIST_MIN_PREFIX / ALLOWLIST_FORBIDDEN): a public allowlist entry
#: is at least /24 (IPv4) or /48 (IPv6) and never overlaps private, loopback, link-local, CGNAT or
#: WireGuard ranges.
MIN_PREFIX = {4: 24, 6: 48}
TRUNCATE_PREFIX = {4: 24, 6: 48}
FORBIDDEN = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "10.66.0.0/24", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16",
              "100.64.0.0/10", "0.0.0.0/8", "fc00::/7", "fe80::/10", "::1/128", "::/128")
)


def parse_ip(value: Any) -> IPAddress | None:
    if not isinstance(value, str) or not 2 <= len(value) <= 64 or "%" in value:
        return None
    try:
        ip = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return ip.ipv4_mapped
    return ip


def parse_network(value: Any) -> IPNetwork | None:
    if not isinstance(value, str) or not 2 <= len(value) <= 64:
        return None
    try:
        net = ipaddress.ip_network(value.strip(), strict=True)
    except ValueError:
        return None
    if isinstance(net, ipaddress.IPv6Network) and net.network_address.ipv4_mapped:
        mapped = net.network_address.ipv4_mapped
        return ipaddress.ip_network(f"{mapped}/{max(0, net.prefixlen - 96)}")
    return net


def truncate(ip: IPAddress) -> IPNetwork:
    return ipaddress.ip_network(f"{ip}/{TRUNCATE_PREFIX[ip.version]}", strict=False)


def allowlist_problem(entry: Any) -> str | None:
    """i18n key for why `entry` may not be allowlisted, or None."""
    net = parse_network(entry)
    if net is None:
        return "config.error.cidr_invalid"
    if net.prefixlen < MIN_PREFIX[net.version]:
        return "config.error.cidr_too_wide"
    for bad in FORBIDDEN:
        if bad.version == net.version and (net.subnet_of(bad) or bad.subnet_of(net)):  # type: ignore[arg-type]
            return "config.error.cidr_private"
    return None


def covered(ip: IPAddress, networks: Iterable[IPNetwork]) -> bool:
    return any(ip.version == n.version and ip in n for n in networks)


def is_exportable(
    row: Mapping[str, Any],
    allow_networks: Iterable[IPNetwork],
    cleared_at: Mapping[str, datetime],
) -> bool:
    """Cloudflare export predicate (D6; INFRA_V2 6.6: only `confirmed` IPs can ever be exported).

    `row` has `ip` (str), `state`, `last_seen` (datetime). Exportable when: state is confirmed; the
    value is one full public host address (not a truncated network, not private/reserved); it is
    not covered by any allowlist (settings.ip_allow or an app allowlist); and it was not cleared
    in the panel after its last signal.
    """
    if row.get("state") != "confirmed":
        return False
    raw = str(row.get("ip") or "")
    ip = None if "/" in raw else parse_ip(raw)  # "/" = a network (truncated after 7 days), never exported
    if ip is None or not ip.is_global or ip.is_multicast:
        return False
    if covered(ip, allow_networks):
        return False
    cleared = cleared_at.get(str(ip))
    last_seen = row.get("last_seen")
    return not (cleared is not None and isinstance(last_seen, datetime) and cleared >= last_seen)
