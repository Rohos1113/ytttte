"""Проверка публичных http(s) URL и загрузка без SSRF.

Зачем: ручки, которые по пользовательскому URL сами ходят в сеть (скачивание
медиа, rehost кадра для Outsee), иначе позволяют достучаться до loopback,
частных сетей и метаданных облака. Проверяем не только строку URL, но и
результат DNS-резолва; редиректы разбираем вручную и проверяем каждый хоп.

Остаточный риск — DNS rebinding между проверкой и соединением: соединение
делает httpx по имени, а не по проверенному IP. Для локальной студии это
приемлемо; полное закрытие требует пиннинга IP на уровне транспорта.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Имена, которые нельзя резолвить даже ради проверки: внутренние/метаданные.
_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "metadata",
        "metadata.google.internal",
        "instance-data",
        "instance-data.ec2.internal",
    }
)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa", ".lan", ".corp")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class UnsafeUrl(ValueError):
    """URL не прошёл проверку публичности."""


class PublicFetchError(RuntimeError):
    """Не удалось безопасно скачать публичный URL."""


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True только для глобально маршрутизируемого адреса.

    ``is_global`` уже отсекает private/loopback/link-local/reserved/multicast/
    unspecified. Дополнительно разворачиваем вложенные IPv4 (mapped/6to4/
    Teredo/NAT64), иначе ``::ffff:127.0.0.1`` выглядел бы глобальным IPv6.
    """
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if ip in _NAT64:
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    for cand in candidates:
        if not cand.is_global:
            return False
        if (
            cand.is_private
            or cand.is_loopback
            or cand.is_link_local
            or cand.is_reserved
            or cand.is_multicast
            or cand.is_unspecified
        ):
            return False
    return True


def _normalize_host(host: str) -> str:
    h = host.strip().rstrip(".").lower()
    if not h:
        raise UnsafeUrl("URL без хоста")
    if "%" in h:
        raise UnsafeUrl("URL с zone-id не допускается")
    try:
        return h.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise UnsafeUrl("некорректное имя хоста") from exc


def _looks_numeric_host(host: str) -> bool:
    """`0x7f000001`, `2130706433`, `0177.0.0.1` — необычные записи IP.

    Такие имена libc резолвит в IP, поэтому даже в режиме без общего DNS
    (KIE-ссылки) их обязательно резолвим и проверяем результат.
    """
    compact = host.strip(".")
    if not compact:
        return False
    return all(ch in "0123456789abcdefx." for ch in compact)


def _resolve_host_ips(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        raw = info[4][0]
        try:
            ip = ipaddress.ip_address(str(raw).split("%", 1)[0])
        except ValueError:
            continue
        if ip not in ips:
            ips.append(ip)
    return ips


def validate_public_url_sync(url: str, *, resolve_dns: bool = True) -> str:
    """Синхронная проверка. Возвращает нормализованный URL или бросает UnsafeUrl."""
    if not isinstance(url, str):
        raise UnsafeUrl("URL должен быть строкой")
    u = url.strip()
    if not u or len(u) > 4096:
        raise UnsafeUrl("пустой или слишком длинный URL")
    try:
        parts = urlsplit(u)
    except ValueError as exc:
        raise UnsafeUrl("некорректный URL") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise UnsafeUrl("разрешены только http/https")
    if not parts.netloc or not parts.hostname:
        raise UnsafeUrl("URL без хоста")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrl("URL с логином/паролем не допускается")
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeUrl("некорректный порт") from exc
    host = _normalize_host(parts.hostname)
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        raise UnsafeUrl(f"внутренний хост {host!r} запрещён")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if not _is_public_ip(literal):
            raise UnsafeUrl(f"адрес {literal} не является публичным")
        return u

    if not resolve_dns and not _looks_numeric_host(host):
        return u

    try:
        ips = _resolve_host_ips(host, port or (443 if scheme == "https" else 80))
    except OSError as exc:
        raise UnsafeUrl(f"не удалось проверить DNS для {host!r}") from exc
    if not ips:
        raise UnsafeUrl(f"DNS не вернул адресов для {host!r}")
    for ip in ips:
        if not _is_public_ip(ip):
            raise UnsafeUrl(f"хост {host!r} резолвится в непубличный адрес {ip}")
    return u


async def validate_public_http_url(url: str, *, resolve_dns: bool = True) -> str:
    """Асинхронная обёртка: DNS-резолв уходит в пул потоков."""
    u = (url or "").strip() if isinstance(url, str) else ""
    if not u or len(u) > 4096:
        raise UnsafeUrl("пустой или слишком длинный URL")
    # Быстрые проверки без сети — до to_thread.
    try:
        parts = urlsplit(u)
    except ValueError as exc:
        raise UnsafeUrl("некорректный URL") from exc
    scheme = (parts.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise UnsafeUrl("разрешены только http/https")
    if not parts.hostname:
        raise UnsafeUrl("URL без хоста")
    if parts.username is not None or parts.password is not None:
        raise UnsafeUrl("URL с логином/паролем не допускается")
    host = _normalize_host(parts.hostname)
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        raise UnsafeUrl(f"внутренний хост {host!r} запрещён")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not _is_public_ip(literal):
            raise UnsafeUrl(f"адрес {literal} не является публичным")
        return u
    if not resolve_dns and not _looks_numeric_host(host):
        return u
    return await asyncio.to_thread(validate_public_url_sync, u, resolve_dns=True)


async def fetch_public_bytes(
    url: str,
    *,
    max_bytes: int,
    timeout: float = 30.0,
    max_redirects: int = 4,
    headers: dict[str, str] | None = None,
) -> tuple[bytes, str, str | None]:
    """Скачать публичный URL, проверяя каждый редирект.

    Возвращает ``(bytes, final_url, content_type)``. Никаких автоматических
    редиректов: каждый ``Location`` проходит ту же проверку, что исходный URL.
    Превышение ``max_bytes`` — ошибка, а не обрезка.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    current = (url or "").strip()
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            headers=headers or {},
        ) as client:
            for _hop in range(max_redirects + 1):
                await validate_public_http_url(current)
                async with client.stream("GET", current, follow_redirects=False) as resp:
                    if resp.status_code in _REDIRECT_STATUSES:
                        location = (resp.headers.get("location") or "").strip()
                        if not location:
                            raise PublicFetchError(f"редирект HTTP {resp.status_code} без Location")
                        current = urljoin(current, location)
                        continue
                    if resp.status_code >= 400:
                        raise PublicFetchError(f"HTTP {resp.status_code}")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise PublicFetchError(f"ответ больше лимита {max_bytes} байт")
                        chunks.append(chunk)
                    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower() or None
                    return b"".join(chunks), current, ctype
    except httpx.HTTPError as exc:
        raise PublicFetchError(f"ошибка сети: {exc}") from exc
    raise PublicFetchError("слишком много редиректов")
