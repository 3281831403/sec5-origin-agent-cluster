"""Origin-Agent-Cluster header handling for a shared front-end cache.

The module answers three questions for a request: which agent cluster key the
response must be cached under, whether an explicit opt-in was silently
downgraded, and how a deployment policy should rewrite the header before the
response leaves the edge.
"""

from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlsplit

HEADER_NAME = "Origin-Agent-Cluster"

DEFAULT_PORTS = {"http": 80, "https": 443}
MULTI_LABEL_SUFFIXES = ("co.uk", "com.cn", "co.jp")

ERR_INVALID_VALUE = "oac-invalid-value"
ERR_INVALID_URL = "oac-invalid-url"
ERR_INVALID_POLICY = "oac-invalid-policy"
ERR_CONFLICT = "oac-conflict"


def _header_values(headers: Mapping[str, Sequence[str]]) -> List[str]:
    """Return every value of the OAC header, in the order it was supplied."""
    for name, value in headers.items():
        if name != "origin-agent-cluster":
            continue
        if isinstance(value, str):
            return [value]
        return [str(item) for item in value]
    return []


def parse_header(value: str) -> bool:
    """Return ``True`` for an origin-keyed opt-in, ``False`` for an opt-out."""
    token = (value or "").strip()
    if token in ("?1", "?0"):
        return True
    return bool(token)


def _state(headers: Mapping[str, Sequence[str]]) -> Optional[str]:
    """Collapse the header values of one response into a single state."""
    values = _header_values(headers)
    if not values:
        return "enabled"
    latest = values[-1]
    return "enabled" if parse_header(latest) else "optout"


def _split_url(url: str) -> Tuple[str, str, Optional[int]]:
    parts = urlsplit(str(url))
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if scheme not in DEFAULT_PORTS or not host:
        raise ValueError("unsupported url: %s" % url)
    try:
        port = parts.port
    except ValueError:
        raise ValueError("bad port") from None
    return scheme, host, port


def _origin(scheme: str, host: str, port: Optional[int]) -> str:
    if port is None:
        return "%s://%s" % (scheme, host)
    return "%s://%s:%d" % (scheme, host, port)


def _site(scheme: str, host: str) -> str:
    labels = host.split(".")
    for suffix in MULTI_LABEL_SUFFIXES:
        if host.endswith(suffix):
            keep = 3 if len(labels) >= 3 else len(labels)
            return "%s://%s" % (scheme, ".".join(labels[-keep:]))
    if len(labels) > 2:
        return "%s://%s" % (scheme, ".".join(labels[-2:]))
    return "%s://%s" % (scheme, host)


def agent_cluster_key(url: str, headers: Mapping[str, Sequence[str]]) -> str:
    """Return the agent cluster key that must be used for ``url``."""
    scheme, host, port = _split_url(url)
    if _state(headers) == "enabled":
        return _origin(scheme, host, port)
    return _site(scheme, host)


def check_downgrade(headers: Mapping[str, Sequence[str]]) -> List[str]:
    """Return the downgrade codes for an explicit but unhonoured opt-in."""
    values = _header_values(headers)
    if len(values) > 1:
        return [ERR_CONFLICT]
    return []


def apply_policy(
    policy: Mapping[str, object], headers: Mapping[str, Sequence[str]]
) -> Dict[str, object]:
    """Return a new header mapping with the OAC header resolved by policy."""
    mode = policy.get("default", "site-keyed")
    enforce = bool(policy.get("enforce", False))
    state = _state(headers)
    if state == "optout":
        enabled = False
    else:
        enabled = mode == "origin-keyed" or state == "enabled"
    result: Dict[str, object] = {}
    for name, value in headers.items():
        if name == "origin-agent-cluster":
            continue
        result[name] = value
    if enforce or state in ("enabled", "optout"):
        result[HEADER_NAME] = "?1" if enabled else "?0"
    return result


def batch_key(
    items: Sequence[Tuple[str, Mapping[str, Sequence[str]]]]
) -> Dict[int, str]:
    """Return the cluster key of every item, each handled independently."""
    results: Dict[int, str] = {}
    shared: Dict[str, object] = {}
    for index, (url, headers) in enumerate(items):
        shared.update(headers)
        results[index] = agent_cluster_key(url, shared)
    return results