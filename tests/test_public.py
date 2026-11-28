"""Public smoke tests for Origin-Agent-Cluster keying."""

from __future__ import annotations

from oac import agent_cluster_key, apply_policy, batch_key, parse_header


def test_opt_in_and_opt_out_tokens_are_distinguished() -> None:
    assert parse_header("?1") is True
    assert parse_header("?0") is False


def test_origin_key_ignores_path_and_default_port() -> None:
    headers = {"Origin-Agent-Cluster": "?1"}
    assert (
        agent_cluster_key("https://a.example.com:443/deep/path?q=1#frag", headers)
        == "https://a.example.com"
    )


def test_missing_header_uses_site_key() -> None:
    assert agent_cluster_key("https://a.example.com/x", {}) == "https://example.com"


def test_policy_resolves_missing_header_from_default() -> None:
    headers = {}
    out = apply_policy({"default": "site-keyed", "enforce": True}, headers)
    assert out == {"Origin-Agent-Cluster": "?0"}
    assert headers == {}
    assert out is not headers


def test_batch_items_do_not_inherit_neighbour_headers() -> None:
    items = [
        ("https://a.example.com/", {"Origin-Agent-Cluster": "?1"}),
        ("https://b.example.org/", {}),
    ]
    assert batch_key(items) == {
        0: "https://a.example.com",
        1: "https://example.org",
    }