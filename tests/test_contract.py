"""Contract regression tests for Origin-Agent-Cluster keying."""

from __future__ import annotations

import pytest

from oac import (
    ERR_CONFLICT,
    ERR_INVALID_POLICY,
    ERR_INVALID_URL,
    ERR_INVALID_VALUE,
    agent_cluster_key,
    apply_policy,
    batch_key,
    check_downgrade,
    parse_header,
)


def oac(value):
    return {"Origin-Agent-Cluster": value}


def oac_many(*values):
    return {"Origin-Agent-Cluster": list(values)}


# -- header parsing -------------------------------------------------------


def test_parse_header_accepts_only_canonical_tokens() -> None:
    assert parse_header("?1") is True
    assert parse_header(" ?1 ") is True
    assert parse_header("?0") is False
    assert parse_header("\t?0\n") is False


@pytest.mark.parametrize("value", ["", "  ", "?2", "true", "false", "?1, ?0"])
def test_parse_header_rejects_everything_else(value: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        parse_header(value)
    assert str(excinfo.value) == ERR_INVALID_VALUE


def test_header_name_is_case_and_whitespace_insensitive() -> None:
    headers = {"  oRiGiN-aGeNt-ClUsTeR  ": " ?1 "}
    assert agent_cluster_key("https://a.example.com/", headers) == "https://a.example.com"


# -- keying ---------------------------------------------------------------


def test_origin_key_drops_default_ports_and_keeps_custom_ones() -> None:
    url = "HTTPS://A.Example.COM:443/deep/path?q=1#frag"
    assert agent_cluster_key(url, oac("?1")) == "https://a.example.com"
    assert agent_cluster_key("http://a.example.com:80/", oac("?1")) == "http://a.example.com"
    assert agent_cluster_key("https://a.example.com:80/", oac("?1")) == "https://a.example.com:80"
    assert (
        agent_cluster_key("http://a.example.com:8443/", oac("?1"))
        == "http://a.example.com:8443"
    )


def test_optout_missing_and_empty_values_all_key_by_site() -> None:
    url = "https://a.example.com/x"
    assert agent_cluster_key(url, {}) == "https://example.com"
    assert agent_cluster_key(url, oac("?0")) == "https://example.com"
    assert agent_cluster_key(url, oac("")) == "https://example.com"
    assert agent_cluster_key(url, oac("bogus")) == "https://example.com"


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://a.b.example.com/", "https://example.com"),
        ("https://a.b.example.co.uk/", "https://example.co.uk"),
        ("https://a.b.example.com.cn/", "https://example.com.cn"),
        ("https://a.b.example.co.jp/", "https://example.co.jp"),
        ("https://x.notexample.com/", "https://notexample.com"),
        ("https://x.notco.uk/", "https://notco.uk"),
        ("https://x.co.uk/", "https://x.co.uk"),
        ("https://a.example.co.uk.evil.com/", "https://evil.com"),
    ],
)
def test_site_key_uses_whole_label_suffix_comparison(url: str, expected: str) -> None:
    assert agent_cluster_key(url, {}) == expected


def test_origin_and_site_keys_ignore_writing_form() -> None:
    headers = oac("?1")
    assert (
        agent_cluster_key("https://A.Example.com:443/p?q#f", headers)
        == agent_cluster_key("https://a.example.com/", headers)
    )
    assert agent_cluster_key("https://a.example.com/", oac("?0")) == agent_cluster_key(
        "https://A.EXAMPLE.COM/x", {}
    )


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/",
        "example.com/path",
        "https:///path",
        "https://example.com:abc/",
        "https://example.com:99999/",
        "https://[::1/",
        "",
    ],
)
def test_invalid_urls_are_rejected_without_echoing_input(url: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        agent_cluster_key(url, oac("?1"))
    assert str(excinfo.value) == ERR_INVALID_URL
    if url:
        assert url not in str(excinfo.value)


# -- multiple values ------------------------------------------------------


def test_duplicate_values_collapse_to_one_meaning() -> None:
    assert agent_cluster_key("https://a.example.com/", oac_many("?1", "?1")) == "https://a.example.com"
    assert agent_cluster_key("https://a.example.com/", oac_many("?0", " ?0 ")) == "https://example.com"
    assert check_downgrade(oac_many("?1", "?1")) == []


def test_conflicting_values_downgrade_to_site_key() -> None:
    headers = oac_many("?1", "?0")
    assert agent_cluster_key("https://a.example.com/", headers) == "https://example.com"
    assert check_downgrade(headers) == [ERR_CONFLICT]


def test_invalid_value_takes_priority_over_conflict() -> None:
    headers = oac_many("bogus", "?1", "?0")
    assert agent_cluster_key("https://a.example.com/", headers) == "https://example.com"
    assert check_downgrade(headers) == [ERR_INVALID_VALUE]


def test_valid_or_missing_header_never_alerts() -> None:
    assert check_downgrade({}) == []
    assert check_downgrade(oac("?1")) == []
    assert check_downgrade(oac("?0")) == []


# -- policy ---------------------------------------------------------------


def test_policy_does_not_mutate_input_and_returns_new_mapping() -> None:
    headers = {"Server": "edge", "origin-agent-cluster": " ?1 "}
    out = apply_policy({"default": "site-keyed"}, headers)
    assert out == {"Server": "edge", "Origin-Agent-Cluster": "?1"}
    assert out is not headers
    assert headers == {"Server": "edge", "origin-agent-cluster": " ?1 "}


def test_policy_without_enforcement_keeps_only_valid_values() -> None:
    assert apply_policy({"default": "origin-keyed"}, oac("bogus")) == {}
    assert apply_policy({"default": "site-keyed"}, oac("?0")) == {"Origin-Agent-Cluster": "?0"}
    assert apply_policy({"default": "origin-keyed"}, {}) == {}


def test_policy_with_enforcement_always_writes_canonical_value() -> None:
    assert apply_policy({"default": "origin-keyed", "enforce": True}, oac("bogus")) == {
        "Origin-Agent-Cluster": "?1"
    }
    assert apply_policy({"default": "site-keyed", "enforce": True}, oac_many("?1", "?0")) == {
        "Origin-Agent-Cluster": "?0"
    }
    assert apply_policy({"default": "site-keyed", "enforce": True}, oac(" ?0 ")) == {
        "Origin-Agent-Cluster": "?0"
    }


@pytest.mark.parametrize("policy", [{"default": "bogus"}, {"default": None}, "site-keyed"])
def test_invalid_policy_mode_is_rejected(policy) -> None:
    with pytest.raises(ValueError) as excinfo:
        apply_policy(policy, {})
    assert str(excinfo.value) == ERR_INVALID_POLICY


# -- batch ----------------------------------------------------------------


def test_batch_items_are_independent_and_deterministic() -> None:
    items = [
        ("https://a.example.com/", oac("?1")),
        ("https://b.example.org/", {}),
        ("https://c.example.net/", oac("?0")),
    ]
    expected = {
        0: "https://a.example.com",
        1: "https://example.org",
        2: "https://example.net",
    }
    assert batch_key(items) == expected
    assert batch_key(items) == expected
