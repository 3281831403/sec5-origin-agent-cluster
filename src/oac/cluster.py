"""Origin-Agent-Cluster header handling for a shared front-end cache.

The module answers three questions for a request: which agent cluster key the
response must be cached under, whether an explicit opt-in was silently
downgraded, and how a deployment policy should rewrite the header before the
response leaves the edge.

Contract summary
----------------
* Header names compare case-insensitively and ignore surrounding whitespace.
* Only ``?1`` (origin-keyed) and ``?0`` (site-keyed) are valid values, after
  stripping surrounding whitespace.  Every other value, including an empty
  one, is invalid and reported with ``oac-invalid-value``.
* Multiple values are de-duplicated first.  One common meaning wins; differing
  meanings are a conflict (``oac-conflict``); any invalid value wins over a
  conflict and downgrades to site keying.
* A missing header, an empty value, an invalid value and a conflict all key by
  site.  Only an explicit, valid ``?1`` keys by origin.
* Origin key: ``scheme://host`` with default ports (http 80, https 443)
  omitted and non-default ports kept.
* Site key: ``scheme://`` plus the registrable domain (last two labels, or the
  last three when the last two are a known multi-label suffix).  Suffixes are
  compared label by label, never as a raw string suffix.
* Error messages contain only the fixed error code.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple
from urllib.parse import urlsplit

HEADER_NAME = "Origin-Agent-Cluster"

DEFAULT_PORTS = {"http": 80, "https": 443}
MULTI_LABEL_SUFFIXES = ("co.uk", "com.cn", "co.jp")

ERR_INVALID_VALUE = "oac-invalid-value"
ERR_INVALID_URL = "oac-invalid-url"
ERR_INVALID_POLICY = "oac-invalid-policy"
ERR_CONFLICT = "oac-conflict"

_ERROR_CODES = frozenset(
    {ERR_INVALID_VALUE, ERR_INVALID_URL, ERR_INVALID_POLICY, ERR_CONFLICT}
)

_POLICY_MODES = ("site-keyed", "origin-keyed")

_STATE_MISSING = "missing"
_STATE_ENABLED = "enabled"
_STATE_DISABLED = "disabled"
_STATE_INVALID = "invalid"
_STATE_CONFLICT = "conflict"


class _HeaderState(NamedTuple):
    """Resolved state of the OAC header values of one response."""

    status: str
    enabled: bool
    issues: Tuple[str, ...]


def _is_oac_name(name: Any) -> bool:
    """Compare a header name case-insensitively, ignoring edge whitespace."""
    return isinstance(name, str) and name.strip().lower() == HEADER_NAME.lower()


def _normalise_token(value: Any) -> str:
    """Return the header token with surrounding whitespace removed."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("latin-1").strip()
    return str(value).strip()


def _header_items(headers: Any) -> Iterable[Tuple[Any, Any]]:
    if headers is None:
        return ()
    try:
        return headers.items()
    except AttributeError:
        try:
            return dict(headers).items()
        except Exception:  # pragma: no cover - defensive
            return ()


def _header_values(headers: Any) -> List[str]:
    """Return every value of the OAC header, in the order it was supplied."""
    values: List[str] = []
    for name, value in _header_items(headers):
        if not _is_oac_name(name):
            continue
        if isinstance(value, str) or isinstance(value, (bytes, bytearray)):
            values.append(_normalise_token(value))
            continue
        try:
            items = list(value)
        except TypeError:
            values.append(_normalise_token(value))
            continue
        for item in items:
            values.append(_normalise_token(item))
    return values


def parse_header(value: str) -> bool:
    """Return ``True`` for an origin-keyed opt-in, ``False`` for an opt-out.

    Values other than ``?1`` and ``?0`` (after stripping whitespace) are
    invalid and rejected with :data:`ERR_INVALID_VALUE`.
    """
    token = _normalise_token(value)
    if token == "?1":
        return True
    if token == "?0":
        return False
    raise ValueError(ERR_INVALID_VALUE)


def _header_state(headers: Any) -> _HeaderState:
    """Collapse the header values of one response into a single state."""
    values = _header_values(headers)
    if not values:
        return _HeaderState(_STATE_MISSING, False, ())

    meanings = set()
    invalid = False
    for token in values:
        if token == "?1":
            meanings.add(True)
        elif token == "?0":
            meanings.add(False)
        else:
            invalid = True

    # An invalid value always wins over a conflict and downgrades to site key.
    if invalid:
        return _HeaderState(_STATE_INVALID, False, (ERR_INVALID_VALUE,))

    if len(meanings) == 1:
        (enabled,) = meanings
        status = _STATE_ENABLED if enabled else _STATE_DISABLED
        return _HeaderState(status, enabled, ())

    return _HeaderState(_STATE_CONFLICT, False, (ERR_CONFLICT,))


def _invalid_url() -> ValueError:
    return ValueError(ERR_INVALID_URL)


def _normalise_host(raw_host: Optional[str]) -> Optional[str]:
    """Lower-case and validate a host, returning ``None`` when malformed."""
    if not raw_host:
        return None
    host = raw_host.lower()
    if host.endswith("."):
        host = host[:-1]
    if not host:
        return None

    if ":" in host:  # IPv6 literal (urllib strips the brackets)
        if not all(ch.isalnum() or ch in ":._%" for ch in host):
            return None
        return host

    labels = host.split(".")
    if any(not label for label in labels):
        return None
    if any(
        any(not (ch.isalnum() or ch in "-_") for ch in label) for label in labels
    ):
        return None
    return host


def _split_url(url: Any) -> Tuple[str, str, Optional[int]]:
    if not isinstance(url, str):
        raise _invalid_url()
    candidate = url.strip()
    if not candidate:
        raise _invalid_url()

    try:
        parts = urlsplit(candidate)
        scheme = (parts.scheme or "").lower()
        if scheme not in DEFAULT_PORTS:
            raise _invalid_url()
        host = _normalise_host(parts.hostname)
        if host is None:
            raise _invalid_url()
        port = parts.port
    except ValueError:
        raise _invalid_url() from None

    if port is not None and port == DEFAULT_PORTS[scheme]:
        port = None
    return scheme, host, port


def _origin(scheme: str, host: str, port: Optional[int]) -> str:
    if port is None:
        return "%s://%s" % (scheme, host)
    return "%s://%s:%d" % (scheme, host, port)


def _registrable_domain(host: str) -> str:
    """Return the registrable domain of ``host``.

    The last two labels form the domain unless they are a known multi-label
    public suffix, in which case the last three labels are kept.  The suffix
    check joins whole labels, so ``notexample.com`` never matches a suffix and
    ``notco.uk`` is not treated as ``co.uk``.
    """
    labels = host.split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in MULTI_LABEL_SUFFIXES:
        return ".".join(labels[-3:])
    if len(labels) > 2:
        return ".".join(labels[-2:])
    return host


def _site(scheme: str, host: str) -> str:
    return "%s://%s" % (scheme, _registrable_domain(host))


def agent_cluster_key(url: str, headers: Mapping[str, Sequence[str]]) -> str:
    """Return the agent cluster key that must be used for ``url``."""
    scheme, host, port = _split_url(url)
    if _header_state(headers).enabled:
        return _origin(scheme, host, port)
    return _site(scheme, host)


def check_downgrade(headers: Mapping[str, Sequence[str]]) -> List[str]:
    """Return the downgrade codes for an explicit but unhonoured opt-in.

    Invalid values report :data:`ERR_INVALID_VALUE`; conflicting meanings
    report :data:`ERR_CONFLICT`.  Invalid values take priority over conflicts.
    Valid values and a missing header report nothing.
    """
    return list(_header_state(headers).issues)


def _validate_policy(policy: Any) -> Tuple[str, bool]:
    if not isinstance(policy, Mapping):
        raise ValueError(ERR_INVALID_POLICY)
    mode = policy.get("default", "site-keyed")
    if not isinstance(mode, str) or mode not in _POLICY_MODES:
        raise ValueError(ERR_INVALID_POLICY)
    return mode, bool(policy.get("enforce", False))


def apply_policy(
    policy: Mapping[str, object], headers: Mapping[str, Sequence[str]]
) -> Dict[str, object]:
    """Return a new header mapping with the OAC header resolved by policy.

    The input mapping is never modified.  When enforcement is on the canonical
    value is always written, whether or not the original header was valid.
    Without enforcement a valid value is normalised and written; an invalid or
    missing value is left out of the result.
    """
    mode, enforce = _validate_policy(policy)
    state = _header_state(headers)

    if state.status in (_STATE_ENABLED, _STATE_DISABLED):
        enabled = state.enabled
        write = True
    else:
        enabled = mode == "origin-keyed"
        write = enforce

    result: Dict[str, object] = {
        name: value
        for name, value in _header_items(headers)
        if not _is_oac_name(name)
    }
    if write:
        result[HEADER_NAME] = "?1" if enabled else "?0"
    return result


def batch_key(
    items: Sequence[Tuple[str, Mapping[str, Sequence[str]]]]
) -> Dict[int, str]:
    """Return the cluster key of every item, each handled independently."""
    results: Dict[int, str] = {}
    for index, (url, headers) in enumerate(items):
        results[index] = agent_cluster_key(url, headers)
    return results
