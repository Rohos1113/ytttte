"""Сторож доступа движка поверх личности WebVideoPipeline.

Своей авторизации здесь нет (users/sessions/web_sessions линии video-pipeline
не переносились). «Вход включён» = режим учётных записей новой линии
(`settings.accounts_enabled`, слой `app/web/identity.py`). В режиме владельца
(секрет не задан) изменяющие запросы принимаются только с localhost напрямую.

CSRF-граница — строгий Host/Origin guard (`SecurityGuardMiddleware`) и CORS
только для loopback-origin: чужой Origin/хост отклоняется до обработчика.
Токен оператора (`X-VP-Operator`) — необязательный второй контур: по умолчанию
выключен (`VP_OPERATOR_TOKEN_ENFORCE=1` включает), потому что SPA новой линии
его не получает и не шлёт (ручки `/api/auth/operator-token` нет). В режиме
учётных записей право на движок даёт роль (`engine_access`/`studio_identity`).

Публичный вебхук Bitcart (`POST /api/crypto/webhook/<секрет>`) — единственное
исключение из «owner-режим только с localhost»: платёжный шлюз шлёт его
снаружи через обратный прокси (peer loopback + `X-Forwarded-For`). Проверки
Host/Origin остаются, аутентификация — секрет в пути и повторная сверка с
Bitcart. Чтобы проксированный Host был принят, публичное имя нужно добавить в
`VP_ALLOWED_HOSTS` или задать `STUDIO_PUBLIC_URL`; остальные `/api/*` за тем же
прокси в owner-режиме по-прежнему получают 403 `local_only`, UI остаётся
локальным.
"""

from __future__ import annotations

import contextvars
import hmac
import ipaddress
import json
import os
import re
import secrets
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from loguru import logger

from app.settings import settings

_IN_PROCESS_HOSTS = {"testclient"}

OPERATOR_HEADER = "X-VP-Operator"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_INTERNAL_HOSTS = frozenset({"action-layer.invalid"})
_FORWARD_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host")
_CRYPTO_WEBHOOK_PREFIX = "/api/crypto/webhook/"

_OPERATOR_TOKEN: str | None = None


def _auth_enabled() -> bool:
    """Вход включён = режим учётных записей новой линии (STUDIO_SESSION_SECRET)."""
    return bool(getattr(settings, "accounts_enabled", False))


def _allow_remote_without_auth() -> bool:
    """Осознанное исключение владельца: удалённый доступ без входа."""
    val = getattr(settings, "orchestrator_allow_remote_without_auth", None)
    if val is None:
        val = (os.environ.get("ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
    return bool(val)


def _scope_identity_is_admin(scope) -> bool:
    """Личность, которую положил `IdentityMiddleware`, и она админ студии."""
    ident = scope.get("studio_identity") if isinstance(scope, dict) else None
    return bool(ident is not None and getattr(ident, "is_admin", False))


operator_token_verified: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "vp_operator_token_verified", default=False
)


def is_loopback_host(host: str | None) -> bool:
    if host is None:
        return True
    h = str(host).strip().lower()
    if h in _IN_PROCESS_HOSTS or h == "localhost":
        return True
    if h.startswith("::ffff:"):
        h = h[7:]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def is_loopback_bind(host: str | None) -> bool:
    return is_loopback_host((host or "").strip() or "127.0.0.1")


def _has_forward_headers(headers) -> bool:
    return any(headers.get(h) for h in _FORWARD_HEADERS)


def _is_crypto_webhook_request(path: str, method: str) -> bool:
    """Публичный вебхук Bitcart: POST только с префиксом и только с секретом в пути."""
    return method.upper() == "POST" and path.startswith(_CRYPTO_WEBHOOK_PREFIX)


def _local_only_check(request: Request) -> None:
    if _auth_enabled() or _allow_remote_without_auth():
        return
    client = request.client
    peer_local = is_loopback_host(client.host if client else None)
    proxied = _has_forward_headers(request.headers)
    if not peer_local or proxied:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "local_only",
                "message": (
                    "Вход выключен (режим владельца): изменяющие запросы принимаются только "
                    "с localhost напрямую (не через обратный прокси). Задайте "
                    "STUDIO_SESSION_SECRET (учётные записи) или "
                    "ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH=true."
                ),
            },
        )


async def local_only_when_no_auth(request: Request) -> None:
    _local_only_check(request)


async def local_only_for_mutations(request: Request) -> None:
    if request.method.upper() in SAFE_METHODS:
        return
    _local_only_check(request)


LocalOnlyDep = Depends(local_only_when_no_auth)
LocalOnly = Annotated[None, Depends(local_only_when_no_auth)]
MutationLocalOnlyDep = Depends(local_only_for_mutations)


def _env_list(name: str) -> list[str]:
    raw = os.environ.get(name) or ""
    return [p.strip() for p in raw.split(",") if p.strip()]


def operator_token_enforced() -> bool:
    """Требовать ли ``X-VP-Operator``. По умолчанию — нет.

    Ручки выдачи токена в API нет, а фронт новой линии заголовок не шлёт;
    включать проверку по умолчанию — значит запереть same-origin интерфейс.
    Основная граница — Origin/Host guard ниже; для сред, где клиент умеет
    присылать токен, контур включается явно ``VP_OPERATOR_TOKEN_ENFORCE=1``.
    """
    return (os.environ.get("VP_OPERATOR_TOKEN_ENFORCE") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _norm_origin(origin: str) -> str | None:
    try:
        parts = urlsplit(origin.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}" + (f":{port}" if port else "")


def _public_origin() -> str | None:
    """Origin публичного адреса студии из ``STUDIO_PUBLIC_URL`` (вебхук/UI за прокси)."""
    base = (getattr(settings, "studio_public_base", "") or "").strip()
    return _norm_origin(base) if base else None


def allowed_origins() -> list[str]:
    port = int(getattr(settings, "web_port", 8765) or 8765)
    out: list[str] = []
    for host in ("localhost", "127.0.0.1", "[::1]"):
        for p in (3000, port):
            out.append(f"http://{host}:{p}")
    web_host = (getattr(settings, "web_host", "") or "").strip()
    if web_host and web_host not in ("0.0.0.0", "::", "[::]") and not is_loopback_bind(web_host):
        out.append(f"http://{web_host}:{port}")
    public = _public_origin()
    if public:
        out.append(public)
    for extra in _env_list("VP_ALLOWED_ORIGINS"):
        norm = _norm_origin(extra)
        if norm is None:
            logger.warning("VP_ALLOWED_ORIGINS: значение {!r} пропущено (нужен схема://хост[:порт])", extra)
            continue
        out.append(norm)
    seen: set[str] = set()
    uniq: list[str] = []
    for o in out:
        if o in seen:
            continue
        seen.add(o)
        uniq.append(o)
    return uniq


def allowed_hostnames() -> set[str]:
    hosts = {"localhost"}
    web_host = (getattr(settings, "web_host", "") or "").strip().lower()
    if web_host and web_host not in ("0.0.0.0", "::", "[::]"):
        hosts.add(web_host.strip("[]"))
    public = _public_origin()
    if public:
        public_host = (urlsplit(public).hostname or "").strip("[]")
        if public_host:
            hosts.add(public_host)
    hosts.update(h.lower().strip("[]") for h in _env_list("VP_ALLOWED_HOSTS"))
    return hosts


def _split_host_header(value: str) -> tuple[str, str]:
    v = (value or "").strip().lower()
    if v.startswith("["):
        end = v.find("]")
        if end == -1:
            return "", ""
        rest = v[end + 1 :]
        return v[1:end], rest[1:] if rest.startswith(":") else ""
    if v.count(":") == 1:
        h, _, p = v.partition(":")
        return h, p
    return v, ""


def host_allowed(host_header: str | None) -> bool:
    name, _port = _split_host_header(host_header or "")
    if not name:
        return False
    if name in _INTERNAL_HOSTS or name in allowed_hostnames() or name.endswith(".localhost"):
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    return "." not in name


def _is_loopback_origin(norm: str) -> bool:
    """Origin с loopback-хостом (localhost, 127.0.0.1, ::1 и их поддомены)."""
    parts = urlsplit(norm)
    host = (parts.hostname or "").strip().lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    return is_loopback_host(host)


def origin_allowed(origin: str | None, host_header: str | None) -> bool:
    if not origin or origin.strip().lower() == "null":
        return False
    norm = _norm_origin(origin)
    if norm is None:
        return False
    if norm in allowed_origins():
        return True
    # Локальные варианты (dev на другом порту, https на localhost, [::1]):
    # их не перечислить списком, а чужой сайт такой Origin подделать не может.
    if _is_loopback_origin(norm):
        return True
    parts = urlsplit(norm)
    host_name, host_port = _split_host_header(host_header or "")
    if not host_name or not host_allowed(host_header):
        return False
    origin_host = (parts.hostname or "").lower()
    origin_port = str(parts.port or (443 if parts.scheme == "https" else 80))
    default_host_port = "443" if parts.scheme == "https" else "80"
    return origin_host == host_name and origin_port == (host_port or default_host_port)


def get_operator_token() -> str:
    global _OPERATOR_TOKEN
    if _OPERATOR_TOKEN is None:
        _OPERATOR_TOKEN = secrets.token_urlsafe(32)
    return _OPERATOR_TOKEN


def rotate_operator_token() -> str:
    global _OPERATOR_TOKEN
    _OPERATOR_TOKEN = secrets.token_urlsafe(32)
    return _OPERATOR_TOKEN


def check_operator_token(candidate: str | None) -> bool:
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), get_operator_token().encode("utf-8"))


_TOKEN_PATHS = [
    re.compile(p)
    for p in (
        r"^/action-layer/",
        r"^/change-control/",
        r"^/projects/[^/]+/observations/kill-switch",
        r"^/projects/[^/]+/media-recovery/",
        r"^/projects/[^/]+/stop$",
        r"^/projects/[^/]+/steps/[^/]+/run$",
        r"^/projects/[^/]+/spend-approval$",
        r"^/projects/[^/]+/(resume|continue)$",
        r"^/hitl/[^/]+/decision$",
        r"^/projects/[^/]+/mass-lanes/start$",
        r"^/runs/[^/]+/cancel$",
        r"^/projects/[^/]+/publications/",
        r".*publish.*",
        r"^/projects/[^/]+/finish/",
        r"^/projects/[^/]+/montage-board/(queue|montage|recover-outsee)$",
        r"^/projects/[^/]+/montage-board/check/(run|settings|apply-image|cancel)$",
        r"^/projects/[^/]+/montage-board/frames/[^/]+/scene-(action-generate|generate-with-images|variants|improve)$",
        r"^/projects/[^/]+/observations/(launch|auto)?$",
        r"^/projects/[^/]+/observations/[^/]+/actions/(start|retry)$",
        r"^/outsee/generate$",
        r"^/kie-create/generate$",
        r"^/sidebar-layout/gen-queue/(enqueue|bulk-enqueue)$",
        r"^/runs/from-workflow/",
        r"^/prompt-studio/projects/[^/]+/gpt-verdict/[^/]+/run$",
        r"^/fleet/(local|nodes/[^/]+)/powershell",
        r"^/db/projects/[^/]+/orchestrator/",
    )
]


def path_needs_operator_token(path: str, method: str) -> bool:
    if method.upper() in SAFE_METHODS:
        return False
    p = path[4:] if path.startswith("/api/") else path
    return any(rx.match(p) for rx in _TOKEN_PATHS)


def _hdr(scope, name: bytes) -> str | None:
    for k, v in scope.get("headers") or ():
        if k == name:
            return v.decode("latin-1")
    return None


class SecurityGuardMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        path = scope.get("path", "")
        if kind not in ("http", "websocket") or not (path.startswith("/api") or path.startswith("/ws")):
            await self.app(scope, receive, send)
            return
        verdict = self._verdict(scope, path)
        if verdict is not None:
            await self._deny(scope, send, *verdict)
            return
        # Guard стоит снаружи Identity, поэтому `scope["studio_identity"]` здесь
        # ещё не выставлен. Админ-обход в accounts-режиме делают зависимости
        # движка (`engine_access._verified_operator`); здесь фиксируем только
        # явный заголовок оператора.
        marker = operator_token_verified.set(check_operator_token(_hdr(scope, b"x-vp-operator")))
        try:
            await self.app(scope, receive, send)
        finally:
            operator_token_verified.reset(marker)

    @staticmethod
    def _verdict(scope, path: str) -> tuple[str, str] | None:
        method = (scope.get("method") or "GET").upper()
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in (scope.get("headers") or ())
            if isinstance(k, bytes) and isinstance(v, bytes)
        }
        host = headers.get("host")
        if not host_allowed(host):
            return (
                "bad_host",
                "Запрос с чужим именем хоста отклонён (защита от DNS-rebinding). "
                "Откройте Studio по адресу http://localhost:8765 или добавьте имя в VP_ALLOWED_HOSTS.",
            )
        origin = headers.get("origin")
        # Origin проверяем на любом методе, а не только на изменяющем: чужой
        # preflight тоже должен отсекаться до CORS, а не получать ACAO.
        if origin is not None and not origin_allowed(origin, host):
            return (
                "bad_origin",
                "Запрос со страницы с чужим адресом (Origin) отклонён: "
                "Studio отвечает только своему интерфейсу.",
            )
        # Owner-режим без явного remote-флага — только прямой loopback:
        # обратный прокси на localhost не должен превращать внешний запрос в «свой».
        # Исключение — публичный вебхук Bitcart: он по определению приходит
        # снаружи через прокси. Аутентифицирует его секрет в пути (+ сверка с
        # Bitcart в роутере); Host/Origin выше уже проверены, а остальные
        # /api/* за тем же прокси по-прежнему отклоняются.
        if (
            not _auth_enabled()
            and not _allow_remote_without_auth()
            and not _is_crypto_webhook_request(path, method)
        ):
            client = scope.get("client")
            peer = client[0] if client else None
            if not is_loopback_host(peer) or _has_forward_headers(headers):
                return (
                    "local_only",
                    "Вход выключен (режим владельца): запросы принимаются только с localhost "
                    "напрямую (не через обратный прокси). Задайте STUDIO_SESSION_SECRET "
                    "(учётные записи) или ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH=true.",
                )
        mutating = scope.get("type") == "websocket" or method not in SAFE_METHODS
        if origin is None and mutating and (headers.get("sec-fetch-site") or "").lower() == "cross-site":
            return ("bad_origin", "Межсайтовый запрос без Origin отклонён.")
        if (
            scope.get("type") == "http"
            and operator_token_enforced()
            and not _auth_enabled()
            and path_needs_operator_token(path, method)
            and not check_operator_token(headers.get(OPERATOR_HEADER.lower()))
        ):
            return (
                "operator_token_required",
                "Нужен токен оператора: обновите страницу Studio и повторите действие.",
            )
        return None

    @staticmethod
    async def _deny(scope, send, code: str, message: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"detail": {"code": code, "message": message}}, ensure_ascii=False).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def warn_if_exposed_without_auth() -> bool:
    if _auth_enabled() or is_loopback_bind(settings.web_host):
        return False
    logger.warning(
        "SECURITY: accounts mode is OFF and WEB_HOST={} is not loopback (allowed only because "
        "ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH is set). "
        "Set STUDIO_SESSION_SECRET or bind to 127.0.0.1.",
        settings.web_host,
    )
    return True


class UnsafeBindError(RuntimeError):
    pass


def assert_safe_bind() -> None:
    if _auth_enabled() or is_loopback_bind(settings.web_host):
        return
    if _allow_remote_without_auth():
        warn_if_exposed_without_auth()
        return
    raise UnsafeBindError(
        f"Отказ старта: WEB_HOST={settings.web_host!r} слушает не только этот компьютер, а вход "
        "выключен. Задайте STUDIO_SESSION_SECRET (учётные записи), либо верните WEB_HOST=127.0.0.1. "
        "Осознанное исключение: ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH=true."
    )
