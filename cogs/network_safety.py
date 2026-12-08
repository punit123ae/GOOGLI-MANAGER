"""Candidate defensive image-download primitives. No network access on import."""
from __future__ import annotations
import ipaddress
import socket
from contextlib import asynccontextmanager
from urllib.parse import urljoin, urlsplit
import aiohttp
from aiohttp.abc import AbstractResolver
from aiohttp.resolver import DefaultResolver


def _public_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split('%', 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return _public_ip(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local)


def validate_url(url: str) -> str:
    try:
        if not isinstance(url, str) or any(ord(ch) <= 32 or ch == "\\" for ch in url):
            raise ValueError('Invalid URL characters')
        p = urlsplit(url)
        port = p.port
        if p.scheme not in ('http', 'https') or not p.hostname or p.username is not None or p.password is not None:
            raise ValueError('Invalid HTTP(S) image URL')
        if port not in (None, 80, 443) or '%' in p.hostname:
            raise ValueError('Unsupported image destination')
        try:
            ipaddress.ip_address(p.hostname)
        except ValueError:
            hostname = p.hostname.rstrip('.')
            if '.' not in hostname or all(c.isdigit() or c == '.' for c in hostname):
                raise ValueError('Expected a public host')
        else:
            if not _public_ip(p.hostname):
                raise ValueError('Image destination is not public')
    except (ValueError, TypeError) as exc:
        raise aiohttp.ClientError('Invalid or non-public image destination') from exc
    return url


class PublicResolver(AbstractResolver):
    """Filter the addresses used by the connector, not just a separate preflight lookup."""
    def __init__(self):
        self._resolver = DefaultResolver()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        addresses = await self._resolver.resolve(host, port, family)
        if not addresses or any(not _public_ip(item['host']) for item in addresses):
            raise OSError('Non-public or unresolved image destination')
        return addresses

    async def close(self):
        await self._resolver.close()


def public_connector():
    return aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False, limit=8)


@asynccontextmanager
async def public_get(session, url, max_redirects=5):
    """Validate every redirect and forbid automatic redirects to other URL schemes."""
    url = validate_url(url)
    for i in range(max_redirects + 1):
        async with session.get(url, allow_redirects=False) as response:
            if response.status not in (301, 302, 303, 307, 308):
                yield response
                return
            location = response.headers.get('Location')
            if not location or i == max_redirects:
                raise aiohttp.ClientError('Image redirect limit reached')
            url = validate_url(urljoin(url, location))
    raise aiohttp.ClientError('Image redirect limit reached')


async def read_limited(response, max_bytes):
    if response.content_length is not None and response.content_length > max_bytes:
        raise aiohttp.ClientError('Image is too large')
    body = bytearray()
    async for chunk in response.content.iter_chunked(64 * 1024):
        if len(body) + len(chunk) > max_bytes:
            raise aiohttp.ClientError('Image is too large')
        body.extend(chunk)
    return bytes(body)


def validate_image_bytes(body, max_pixels=16_000_000):
    """Inspect encoded image dimensions and integrity before handing it to OCR."""
    import io
    from PIL import Image
    with Image.open(io.BytesIO(body)) as image:
        if image.width < 1 or image.height < 1 or image.width * image.height > max_pixels:
            raise ValueError('Image dimensions exceed the permitted limit')
        image.verify()
    return body
