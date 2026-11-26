"""Outbound address checks (SSRF protection) and input sanitising for protocol strings."""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

from . import config

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
MESSAGE_ID_RE = re.compile(r"^<[^\s<>\"\\]{1,500}>$")


class BlockedAddress(ValueError):
    pass


def _private(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved
            or a.is_unspecified)


def check_host(host: str, port: int | None = None, *, allow_private: bool) -> None:
    """Raise BlockedAddress if `host` resolves to an internal address and that is not allowed."""
    if not host or _CTRL.search(host) or len(host) > 253:
        raise BlockedAddress("Geçersiz sunucu adresi")
    if allow_private or config.ALLOW_PRIVATE_HOSTS:
        return
    try:
        infos = socket.getaddrinfo(host, port or 0, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise BlockedAddress(f"Sunucu adı çözülemedi: {host}") from e
    for info in infos:
        if _private(info[4][0]):
            raise BlockedAddress(f"{host} iç ağdaki bir adrese çıkıyor; güvenlik nedeniyle yalnızca yönetici "
                                 "kullanabilir (ya da sunucuda MAILOKUYAN_ALLOW_PRIVATE_HOSTS=true)")


def check_url(url: str, *, allow_private: bool) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedAddress("Adres http:// ya da https:// ile başlamalı")
    check_host(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), allow_private=allow_private)


def clean_folder(name: str) -> str:
    if not name or _CTRL.search(name) or len(name) > 512:
        raise ValueError("Geçersiz klasör adı")
    return name


def safe_message_id(mid: str | None) -> str | None:
    return mid if mid and MESSAGE_ID_RE.match(mid) else None
