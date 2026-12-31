"""Периметр безопасности API: S-01, S-06, S-08, S-09, S-10.

Здесь зафиксированы границы, которые до аудита держались на честном слове:

* S-01 — чужой Origin/Host и запрос снаружи в owner-режиме отсекаются ДО
  обработчика; same-origin/loopback проходит; токен оператора — явный opt-in.
* S-06 — публичный вебхук Bitcart доступен без сессии (только он, не весь
  `/api/crypto/`), в том числе через обратный прокси в owner-режиме; секрет
  в пути остаётся аутентификацией.
* S-08 — owner-режим слушает только loopback; не-loopback bind — отказ старта,
  кроме осознанного `ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH`.
* S-09 — `docs`/`openapi.json` закрыты для участников (проверено в
  `test_identity_middleware.py`), в owner-режиме остаются открыты.
* S-10 — вход ограничен и по email, и по IP; словари счётчиков ограничены по
  размеру и чистятся по TTL.

Реальных команд PowerShell и обращений к Bitcart здесь нет: тело запроса
заведомо неполное (`{}`), поэтому прошедший guard запрос получает 422 от
валидации, а не исполняется.
"""

from __future__ import annotations

import time

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.services import access_guard
from app.settings import settings
from app.web.api import create_app
from app.web.deps import get_session
from tests import accounts_harness as ah

#: S-05 (`security-files`): агентские ручки fleet fail-closed без токена.
#: Здесь он нужен только чтобы пройти до валидации тела (422), а не получить
#: 503/401 от зависимостей fleet; сам guard проверяется раньше.
_FLEET_TOKEN = "perimeter-test-token"
_FLEET_AUTH = {"Authorization": f"Bearer {_FLEET_TOKEN}"}


@pytest.fixture(autouse=True)
def _clean_login_limiters():
    """Счётчики входа — глобальные для процесса; не тащим их между тестами."""
    from app.web.routers import auth as auth_router

    auth_router._FAILURES.clear()
    auth_router._IP_FAILURES.clear()
    yield
    auth_router._FAILURES.clear()
    auth_router._IP_FAILURES.clear()


@pytest_asyncio.fixture
async def owner_app(tmp_path, monkeypatch):
    """Owner-режим на временной SQLite; сессий и учётных записей нет."""
    monkeypatch.setattr(settings, "studio_session_secret", "")
    monkeypatch.setattr(settings, "web_host", "127.0.0.1")
    monkeypatch.setattr(settings, "studio_public_url", "")
    monkeypatch.setattr(settings, "fleet_agent_token", _FLEET_TOKEN)
    monkeypatch.delenv("ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH", raising=False)
    monkeypatch.delenv("VP_OPERATOR_TOKEN_ENFORCE", raising=False)
    monkeypatch.delenv("VP_ALLOWED_HOSTS", raising=False)
    engine, factory = await ah.make_engine(tmp_path / "perimeter-owner.db")
    ah.bind_identity_session(monkeypatch, factory)

    async def _session():
        async with factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = _session
    yield app
    await engine.dispose()


@pytest_asyncio.fixture
async def accounts_app(tmp_path, monkeypatch):
    """Режим учётных записей на временной SQLite: member + admin."""
    ah.configure(monkeypatch)
    monkeypatch.setattr(settings, "web_host", "127.0.0.1")
    monkeypatch.setattr(settings, "studio_public_url", "")
    monkeypatch.delenv("ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH", raising=False)
    monkeypatch.delenv("VP_OPERATOR_TOKEN_ENFORCE", raising=False)
    monkeypatch.delenv("VP_ALLOWED_HOSTS", raising=False)
    engine, factory = await ah.make_engine(tmp_path / "perimeter-accounts.db")
    ah.bind_identity_session(monkeypatch, factory)

    async def _session():
        async with factory() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = _session
    member = await ah.make_account(factory, email="member@studio.local")
    admin = await ah.make_admin(factory)
    yield {"app": app, "factory": factory, "member": member, "admin": admin}
    await engine.dispose()


async def _startup(app) -> None:
    """Провести приложение через lifespan (как в test_startup_guards)."""
    received = [{"type": "lifespan.startup"}]
    sent: list[dict] = []

    async def receive():
        return received.pop(0) if received else {"type": "lifespan.shutdown"}

    async def send(message):
        sent.append(message)

    await app({"type": "lifespan"}, receive, send)
    for message in sent:
        if message.get("type") == "lifespan.startup.failed":
            raise RuntimeError(message.get("message", "старт не удался"))


# ── S-01: Origin / Host / local-only / токен оператора ───────────────────────


async def test_evil_origin_is_blocked_before_the_handler(owner_app) -> None:
    """Чужой Origin отсекается guard'ом до handler'а и не получает ACAO."""
    async with AsyncClient(
        transport=ASGITransport(app=owner_app), base_url="http://127.0.0.1:8765"
    ) as client:
        post = await client.post(
            "/api/fleet/local/powershell",
            headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
            json={"command": "Write-Output SHOULD_NEVER_RUN"},
        )
        assert post.status_code == 403
        assert post.json()["detail"]["code"] == "bad_origin"
        assert "access-control-allow-origin" not in post.headers

        preflight = await client.options(
            "/api/fleet/local/powershell",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert preflight.status_code == 403
        assert preflight.json()["detail"]["code"] == "bad_origin"
        assert "access-control-allow-origin" not in preflight.headers

        # Guard стоит снаружи Identity: даже GET схемы с чужим Origin — 403,
        # а не обычный ответ/401.
        get = await client.get("/api/openapi.json", headers={"Origin": "https://evil.example"})
        assert get.status_code == 403
        assert get.json()["detail"]["code"] == "bad_origin"


async def test_same_origin_and_local_dev_origins_pass_the_guard(owner_app) -> None:
    """Same-origin 8765 и dev-origin 3000 проходят guard; до handler'а доходит 422."""
    async with AsyncClient(
        transport=ASGITransport(app=owner_app), base_url="http://127.0.0.1:8765"
    ) as client:
        same = await client.post(
            "/api/fleet/local/powershell",
            headers={"Origin": "http://127.0.0.1:8765", **_FLEET_AUTH},
            json={},
        )
        assert same.status_code == 422
        assert "command" in same.text
        assert same.headers.get("access-control-allow-origin") == "http://127.0.0.1:8765"

        for origin in ("http://localhost:3000", "http://localhost:8765", "http://[::1]:3000"):
            res = await client.post(
                "/api/fleet/local/powershell",
                headers={"Origin": origin, **_FLEET_AUTH},
                json={},
            )
            assert res.status_code == 422, (origin, res.text)
            assert res.headers.get("access-control-allow-origin") == origin

        # Не-браузерный loopback-клиент без Origin тоже допускается.
        no_origin = await client.post(
            "/api/fleet/local/powershell", headers=_FLEET_AUTH, json={}
        )
        assert no_origin.status_code == 422


def test_origin_and_host_suffix_spoofing_are_rejected() -> None:
    """Подделки вида localhost.evil / 127.0.0.1.evil не проходят как loopback."""
    assert access_guard.origin_allowed("http://127.0.0.1.evil.example", "127.0.0.1:8765") is False
    assert access_guard.origin_allowed("http://localhost.evil.example", "127.0.0.1:8765") is False
    assert access_guard.origin_allowed("http://127.0.0.1:9999", "127.0.0.1:8765") is True
    assert access_guard.origin_allowed("null", "127.0.0.1:8765") is False
    assert access_guard.host_allowed("evil.example") is False


async def test_evil_host_is_rejected_before_the_handler(owner_app) -> None:
    async with AsyncClient(
        transport=ASGITransport(app=owner_app), base_url="http://evil.example"
    ) as client:
        res = await client.post(
            "/api/fleet/local/powershell",
            headers={"Origin": "http://evil.example"},
            json={},
        )
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "bad_host"


async def test_owner_mode_blocks_remote_and_proxied_requests(owner_app, monkeypatch) -> None:
    """Owner-режим: не-loopback peer или forward-заголовок — 403 local_only."""
    remote = ASGITransport(app=owner_app, client=("192.0.2.50", 44444))
    async with AsyncClient(transport=remote, base_url="http://127.0.0.1:8765") as client:
        res = await client.post("/api/fleet/local/powershell", json={})
        assert res.status_code == 403
        assert res.json()["detail"]["code"] == "local_only"

    async with AsyncClient(
        transport=ASGITransport(app=owner_app), base_url="http://127.0.0.1:8765"
    ) as client:
        proxied = await client.post(
            "/api/fleet/local/powershell",
            headers={"X-Forwarded-For": "203.0.113.10"},
            json={},
        )
        assert proxied.status_code == 403
        assert proxied.json()["detail"]["code"] == "local_only"

        # Осознанный remote-флаг снимает local_only (но не Host/Origin).
        monkeypatch.setenv("ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH", "true")
        allowed = await client.post(
            "/api/fleet/local/powershell",
            headers={"X-Forwarded-For": "203.0.113.10", **_FLEET_AUTH},
            json={},
        )
        assert allowed.status_code == 422


async def test_operator_token_is_opt_in_and_default_off(owner_app, monkeypatch) -> None:
    """По умолчанию токен не требуется (SPA его не шлёт), но контур включается явно."""
    token = access_guard.get_operator_token()
    async with AsyncClient(
        transport=ASGITransport(app=owner_app), base_url="http://127.0.0.1:8765"
    ) as client:
        headers = {"Origin": "http://127.0.0.1:8765", **_FLEET_AUTH}
        assert access_guard.operator_token_enforced() is False
        default = await client.post("/api/fleet/local/powershell", headers=headers, json={})
        assert default.status_code == 422

        monkeypatch.setenv("VP_OPERATOR_TOKEN_ENFORCE", "1")
        assert access_guard.operator_token_enforced() is True
        no_token = await client.post("/api/fleet/local/powershell", headers=headers, json={})
        assert no_token.status_code == 403
        assert no_token.json()["detail"]["code"] == "operator_token_required"

        wrong = await client.post(
            "/api/fleet/local/powershell",
            headers={**headers, "X-VP-Operator": "not-the-token"},
            json={},
        )
        assert wrong.status_code == 403
        assert wrong.json()["detail"]["code"] == "operator_token_required"

        good = await client.post(
            "/api/fleet/local/powershell",
            headers={**headers, "X-VP-Operator": token},
            json={},
        )
        assert good.status_code == 422


# ── S-06: публичный вебхук ───────────────────────────────────────────────────


async def test_accounts_mode_webhook_is_public_but_rest_of_crypto_is_not(accounts_app) -> None:
    """Без сессии вебхук доходит до проверки секрета; прочие /api/crypto — 401."""
    app = accounts_app["app"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        hook = await client.post("/api/crypto/webhook/wrong-secret", json={})
        assert hook.status_code == 404

        quote = await client.post("/api/crypto/topup/quote", json={})
        assert quote.status_code == 401

        # Префикс без завершающего слэша не становится публичным.
        bare = await client.post("/api/crypto/webhook", json={})
        assert bare.status_code in (401, 404, 405)
        assert bare.status_code != 200


@pytest.mark.parametrize(
    ("host_env", "public_url"),
    [
        ("VP_ALLOWED_HOSTS", ""),
        ("", "https://studio.example.com"),
    ],
)
async def test_proxied_webhook_passes_owner_guard_but_other_api_does_not(
    owner_app, monkeypatch, host_env, public_url
) -> None:
    """Публичный вебхук через прокси — 404 по секрету; остальной API — 403 local_only.

    Host должен быть разрешён: именем в VP_ALLOWED_HOSTS либо публичным адресом
    в STUDIO_PUBLIC_URL. X-Forwarded-For и loopback-peer имитируют обратный прокси.
    """
    if host_env:
        monkeypatch.setenv(host_env, "studio.example.com")
    if public_url:
        monkeypatch.setattr(settings, "studio_public_url", public_url)

    async with AsyncClient(
        transport=ASGITransport(app=owner_app), base_url="https://studio.example.com"
    ) as client:
        headers = {"X-Forwarded-For": "203.0.113.10"}
        hook = await client.post(
            "/api/crypto/webhook/wrong-secret", headers=headers, json={}
        )
        assert hook.status_code == 404, hook.text

        # Остальные ручки за тем же прокси в owner-режиме закрыты.
        projects = await client.get("/api/projects", headers=headers)
        assert projects.status_code == 403
        assert projects.json()["detail"]["code"] == "local_only"

        quote = await client.post("/api/crypto/topup/quote", headers=headers, json={})
        assert quote.status_code == 403
        assert quote.json()["detail"]["code"] == "local_only"


async def test_proxied_webhook_keeps_host_and_origin_checks(owner_app, monkeypatch) -> None:
    """Исключение из local_only не отменяет проверку Host и Origin."""
    monkeypatch.setenv("VP_ALLOWED_HOSTS", "studio.example.com")
    async with AsyncClient(
        transport=ASGITransport(app=owner_app), base_url="https://studio.example.com"
    ) as client:
        evil_origin = await client.post(
            "/api/crypto/webhook/wrong-secret",
            headers={"X-Forwarded-For": "203.0.113.10", "Origin": "https://evil.example"},
            json={},
        )
        assert evil_origin.status_code == 403
        assert evil_origin.json()["detail"]["code"] == "bad_origin"

    async with AsyncClient(
        transport=ASGITransport(app=owner_app), base_url="https://other.example"
    ) as client:
        bad_host = await client.post(
            "/api/crypto/webhook/wrong-secret",
            headers={"X-Forwarded-For": "203.0.113.10"},
            json={},
        )
        assert bad_host.status_code == 403
        assert bad_host.json()["detail"]["code"] == "bad_host"


# ── S-08: loopback-инвариант и remote-флаг ───────────────────────────────────


async def test_specific_network_bind_without_accounts_refuses_to_start(monkeypatch) -> None:
    """Конкретный сетевой IP (не 0.0.0.0) в owner-режиме тоже отказ старта."""
    monkeypatch.setattr(settings, "studio_session_secret", "")
    monkeypatch.setattr(settings, "web_host", "192.168.1.50")
    monkeypatch.setattr(settings, "studio_public_url", "")
    monkeypatch.delenv("ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH", raising=False)

    with pytest.raises(RuntimeError, match="не только этот компьютер"):
        await _startup(create_app())


def test_safe_bind_loopback_and_explicit_remote_flag(monkeypatch) -> None:
    monkeypatch.setattr(settings, "studio_session_secret", "")
    monkeypatch.setattr(settings, "studio_public_url", "")
    monkeypatch.delenv("ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH", raising=False)
    monkeypatch.setattr(settings, "web_host", "127.0.0.1")
    access_guard.assert_safe_bind()

    monkeypatch.setattr(settings, "web_host", "192.168.1.50")
    with pytest.raises(access_guard.UnsafeBindError):
        access_guard.assert_safe_bind()

    monkeypatch.setenv("ORCHESTRATOR_ALLOW_REMOTE_WITHOUT_AUTH", "true")
    access_guard.assert_safe_bind()  # только предупреждение в лог


# ── S-10: лимит входа по IP, TTL и ограничение памяти ────────────────────────


def test_client_ip_uses_last_forwarded_hop_only_behind_local_proxy() -> None:
    from starlette.requests import Request

    from app.web.routers.auth import _client_ip

    def _request(peer: str, xff: str | None = None) -> Request:
        headers = [(b"host", b"test")]
        if xff is not None:
            headers.append((b"x-forwarded-for", xff.encode("latin-1")))
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/login",
            "headers": headers,
            "client": (peer, 12345),
            "scheme": "http",
            "server": ("test", 80),
            "query_string": b"",
            "root_path": "",
        }
        return Request(scope)

    assert _client_ip(_request("127.0.0.1", "198.51.100.1, 203.0.113.9")) == "203.0.113.9"
    assert _client_ip(_request("203.0.113.50", "198.51.100.1")) == "203.0.113.50"
    assert _client_ip(_request("127.0.0.1")) == "127.0.0.1"


async def test_login_is_locked_by_client_ip_even_for_correct_password(accounts_app) -> None:
    """Перебор по разным email с одного IP упирается в общий IP-порог."""
    from app.web.routers import auth as auth_router

    app = accounts_app["app"]
    member = accounts_app["member"]
    auth_router._IP_FAILURES["127.0.0.1"] = (auth_router.MAX_IP_ATTEMPTS - 1, time.time())

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        fail = await client.post(
            "/api/auth/login",
            json={"email": "another@studio.local", "password": "не тот"},
        )
        assert fail.status_code == 401

        locked = await client.post(
            "/api/auth/login",
            json={"email": member.email, "password": ah.PASSWORD},
        )
        assert locked.status_code == 429
        assert int(locked.headers["retry-after"]) > 0

    # Другой IP не страдает от чужого перебора.
    other_transport = ASGITransport(app=app, client=("203.0.113.50", 5555))
    async with AsyncClient(transport=other_transport, base_url="http://test") as other:
        ok = await other.post(
            "/api/auth/login",
            json={"email": member.email, "password": ah.PASSWORD},
        )
        assert ok.status_code == 200


def test_login_failure_maps_are_pruned_and_bounded() -> None:
    from app.web.routers import auth as auth_router

    now = time.time()
    auth_router._FAILURES["old@studio.local"] = (
        1,
        now - auth_router._ENTRY_TTL_SEC - 1,
    )
    auth_router._IP_FAILURES["198.51.100.1"] = (
        auth_router.MAX_IP_ATTEMPTS,
        now - auth_router.IP_LOCKOUT_SEC - 1,
    )
    auth_router._prune(now)
    assert "old@studio.local" not in auth_router._FAILURES
    assert auth_router._ip_locked("198.51.100.1") == 0
    assert "198.51.100.1" not in auth_router._IP_FAILURES

    for i in range(auth_router.MAX_TRACKED_IPS + 10):
        auth_router._IP_FAILURES[f"10.1.{i // 250}.{i % 250}"] = (1, now)
    auth_router._note_failure("fresh@studio.local", "192.0.2.7")
    assert len(auth_router._IP_FAILURES) <= auth_router.MAX_TRACKED_IPS
    assert len(auth_router._FAILURES) <= auth_router.MAX_TRACKED_EMAILS
