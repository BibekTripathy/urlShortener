"""Custom domains: hostname validation, Host header parsing and DNS verification.

The DNS resolver is a small protocol so tests (and the app) can inject a fake one.
"""

import ipaddress
import re
import secrets
from typing import Protocol
from urllib.parse import urlsplit

TXT_PREFIX = "_shrt-verify"
LABEL_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
TLD_RE = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$")


class DomainError(ValueError):
    pass


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def request_host(raw: str | None) -> str:
    """The Host header as a bare lowercase hostname (port and trailing dot removed)."""
    if not raw:
        return ""
    try:
        host = urlsplit(f"//{raw.strip()}").hostname or ""
    except ValueError:
        return ""
    return host.rstrip(".").lower()


def normalize_hostname(value: str, primary_host: str) -> str:
    """Validate a user-supplied custom domain. Returns the lowercase ASCII hostname."""
    host = value.strip().rstrip(".").lower()
    if not host:
        raise DomainError("hostname is required")
    if "://" in host or any(c in host for c in "/:?#@ \t"):
        raise DomainError("hostname only: no scheme, port, path or credentials")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise DomainError("hostname must be a domain name, not an IP address")
    try:
        host = host.encode("idna").decode("ascii")  # internationalized names -> punycode
    except UnicodeError:
        raise DomainError("invalid hostname") from None
    labels = host.split(".")
    if len(host) > 253 or len(labels) < 2 or not all(LABEL_RE.fullmatch(lb) for lb in labels):
        raise DomainError("invalid hostname")
    if not TLD_RE.fullmatch(labels[-1]):
        raise DomainError("invalid hostname")
    if host == primary_host:
        raise DomainError("that is this service's own host")
    return host


def new_token() -> str:
    return f"shrt-{secrets.token_hex(16)}"


def txt_name(hostname: str) -> str:
    return f"{TXT_PREFIX}.{hostname}"


class Resolver(Protocol):
    async def txt(self, name: str) -> list[str]: ...
    async def cname(self, name: str) -> list[str]: ...
    async def addresses(self, name: str) -> set[str]: ...


class DnsResolver:
    """dnspython's async resolver. Missing records / NXDOMAIN / timeouts give empty results."""

    def __init__(self, lifetime: float = 5.0) -> None:
        self.lifetime = lifetime

    async def _query(self, name: str, rtype: str):
        import dns.asyncresolver
        import dns.exception
        import dns.resolver

        try:
            return list(await dns.asyncresolver.resolve(name, rtype, lifetime=self.lifetime))
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers,
                dns.exception.Timeout, dns.resolver.YXDOMAIN):
            return []

    async def txt(self, name: str) -> list[str]:
        return [
            b"".join(r.strings).decode("utf-8", "replace") for r in await self._query(name, "TXT")
        ]

    async def cname(self, name: str) -> list[str]:
        return [str(r.target).rstrip(".").lower() for r in await self._query(name, "CNAME")]

    async def addresses(self, name: str) -> set[str]:
        out: set[str] = set()
        for rtype in ("A", "AAAA"):
            out |= {r.address for r in await self._query(name, rtype)}
        return out


async def check_dns(resolver: Resolver, hostname: str, token: str, target: str) -> str | None:
    """None when `hostname` proves ownership (TXT) and points at `target` (CNAME, or an
    A/AAAA address shared with it); otherwise a message saying what is missing."""
    name = txt_name(hostname)
    values = [v.strip().strip('"') for v in await resolver.txt(name)]
    if not values:
        return f"TXT record {name} not found"
    if token not in values:
        return f"TXT record {name} does not contain the verification token"
    if target in await resolver.cname(hostname):
        return None
    mine = await resolver.addresses(hostname)
    if mine and mine & await resolver.addresses(target):
        return None
    return f"{hostname} must be a CNAME to {target} (or have an A/AAAA record of {target})"
