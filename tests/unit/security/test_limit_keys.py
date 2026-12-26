"""Client keys of the write and export limiters (ADR-0031 §3)."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from faststudio.api._limits import limit_client, normalize_client


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        # IPv4 is keyed as its /32.
        ("203.0.113.5", "203.0.113.5/32"),
        ("127.0.0.1", "127.0.0.1/32"),
        # An IPv4-mapped IPv6 address (a dual-stack listener) is the IPv4 client.
        ("::ffff:203.0.113.5", "203.0.113.5/32"),
        ("::FFFF:cb00:7105", "203.0.113.5/32"),
        ("::ffff:203.0.113.5%eth0", "203.0.113.5/32"),
        # IPv6 is keyed as its /64, whatever the spelling.
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:DB8:1:2::ffff", "2001:db8:1:2::/64"),
        ("2001:0db8:0001:0002:0000:0000:0000:0001", "2001:db8:1:2::/64"),
        ("::1", "::/64"),
        # A zone id is dropped.
        ("fe80::1%eth0", "fe80::/64"),
        ("fe80::2%7", "fe80::/64"),
        # Anything else is used as it is.
        ("testclient", "testclient"),
        ("unix:/run/app.sock", "unix:/run/app.sock"),
        ("01.2.3.4", "01.2.3.4"),
        (" 203.0.113.5", " 203.0.113.5"),
        ("203.0.113.5/32", "203.0.113.5/32"),
        ("", ""),
        # No client at all: one shared bucket.
        (None, "unknown"),
    ],
)
def test_clients_are_normalized(host: str | None, expected: str) -> None:
    assert normalize_client(host) == expected


def test_one_ipv6_host_cannot_spread_over_its_64() -> None:
    hosts = [f"2001:db8:aa:bb:{i:x}::{i:x}" for i in range(1, 50)]
    assert {normalize_client(h) for h in hosts} == {"2001:db8:aa:bb::/64"}
    assert normalize_client("2001:db8:aa:bc::1") != normalize_client("2001:db8:aa:bb::1")


def test_neighbouring_ipv4_clients_have_their_own_buckets() -> None:
    assert normalize_client("203.0.113.5") != normalize_client("203.0.113.6")


def test_the_mapped_and_plain_spellings_of_one_client_share_a_bucket() -> None:
    assert normalize_client("::ffff:198.51.100.7") == normalize_client("198.51.100.7")


def _request(client: tuple[str, int] | None) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/", "headers": [], "client": client})


def test_the_client_comes_from_the_request() -> None:
    assert limit_client(_request(("::ffff:10.1.2.3", 5000))) == "10.1.2.3/32"
    assert limit_client(_request(None)) == "unknown"
