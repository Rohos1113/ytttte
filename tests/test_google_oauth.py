"""Вход и регистрация через Google: OAuth-поток, проверка ID-токена, аккаунты.

Сеть не используется: обмен code и tokeninfo подменяются на уровне
`_google_profile_from_code` или httpx-клиента. Проверяем именно нашу логику:
подписанный state + cookie, проверки `aud`/`iss`/`exp`/`email_verified`,
создание passwordless-аккаунта со счётом, вход в существующую учётку,
отказ отключённой учётке и публичность путей без токена.
"""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.models import CreditAccount, StudioUser
from app.web.api import create_app
from app.web.deps import get_session
from tests import accounts_harness as ah

CLIENT_ID = "test-client-id.apps.googleusercontent.com"
CLIENT_SECRET = "test-client-secret-not-real"  # gitleaks:allow — фикстура
REDIRECT_URI = "https://via-film.com/api/auth/google/callback"


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> dict:
        return self._payload


def _install_fake_google(
    monkeypatch,
    *,
    token_payload: dict | None = None,
    info_payload: dict | None = None,
    token_status: int = 200,
    info_status: int = 200,
) -> dict:
    """Подменить httpx-клиент Google: вернуть журнал вызовов и полезные данные."""
    from app.web.routers import auth as auth_router

    state = {
        "token_status": token_status,
        "info_status": info_status,
        "token_payload": token_payload or {"id_token": "fake-id-token", "access_token": "fake-access"},
        "info_payload": info_payload
        or {
            "aud": CLIENT_ID,
            "iss": "https://accounts.google.com",
            "sub": "google-sub-1",
            "email": "New.Google@Gmail.com",
            "email_verified": "true",
            "name": "Новый Человек",
            "exp": str(int(time.time()) + 3600),
        },
        "post_calls": [],
        "get_calls": [],
    }

    class _FakeGoogleClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc) -> bool:
            return False

        async def post(self, url, **kwargs):
            state["post_calls"].append((url, kwargs))
            return _FakeResponse(state["token_status"], state["token_payload"])

        async def get(self, url, **kwargs):
            state["get_calls"].append((url, kwargs))
            return _FakeResponse(state["info_status"], state["info_payload"])

    monkeypatch.setattr(auth_router.httpx, "AsyncClient", lambda *a, **kw: _FakeGoogleClient())
    return state


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    ah.configure(monkeypatch)
    from app.settings import settings

    monkeypatch.setattr(settings, "google_oauth_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "google_oauth_client_secret", CLIENT_SECRET)
    monkeypatch.setattr(settings, "google_oauth_redirect_uri", REDIRECT_URI)

    engine, factory = await ah.make_engine(tmp_path / "google.db")
    ah.bind_identity_session(monkeypatch, factory)

    from app.web.routers import auth as auth_router

    auth_router._FAILURES.clear()

    async def _gen():
        async with factory() as s:
            yield s

    app = create_app()
    app.dependency_overrides[get_session] = _gen
    member = await ah.make_account(factory, email="existing@studio.local")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield {
            "client": c,
            "app": app,
            "member": member,
            "factory": factory,
            "auth_router": auth_router,
            "monkeypatch": monkeypatch,
        }
    await engine.dispose()


async def _start(client, *, intent: str = "login", next_path: str = "/"):
    res = await client.get("/api/auth/google/start", params={"intent": intent, "next": next_path})
    assert res.status_code == 302
    loc = urlsplit(res.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == "https://accounts.google.com/o/oauth2/v2/auth"
    return res, parse_qs(loc.query)


def _fake_profile(email: str = "new.google@gmail.com", name: str = "Новый Человек"):
    async def _profile(code: str) -> dict:
        assert code == "test-code"
        return {"sub": "google-sub-1", "email": email, "name": name}

    return _profile


# ── статус и старт потока ────────────────────────────────────────────────────


async def test_status_reports_google_enabled(env) -> None:
    res = await env["client"].get("/api/auth/status")
    assert res.status_code == 200
    assert res.json()["google_oauth"] is True


async def test_status_reports_google_disabled_when_keys_missing(env) -> None:
    from app.settings import settings

    env["monkeypatch"].setattr(settings, "google_oauth_client_secret", "")
    res = await env["client"].get("/api/auth/status")
    assert res.status_code == 200
    assert res.json()["google_oauth"] is False


async def test_start_redirects_to_google_and_sets_state_cookie(env) -> None:
    res, query = await _start(env["client"], intent="register", next_path="/profile?tab=1")
    assert query["response_type"] == ["code"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [REDIRECT_URI]
    assert query["scope"] == ["openid email profile"]
    assert query["state"][0]
    assert "vp_oauth_state" in env["client"].cookies

    payload = env["auth_router"]._verify_state(query["state"][0])
    assert payload is not None
    assert payload["intent"] == "register"
    assert payload["next"] == "/profile?tab=1"
    assert payload["nonce"] == env["client"].cookies["vp_oauth_state"]


async def test_start_sanitizes_next_and_intent(env) -> None:
    from app.settings import settings

    for bad in ("//evil.example", "https://evil.example/x", "/\\evil", "%2F%2Fevil"):
        _, query = await _start(env["client"], next_path=bad)
        payload = env["auth_router"]._verify_state(query["state"][0])
        assert payload is not None
        assert payload["next"] == "/"

    _, query = await _start(env["client"], intent="evil", next_path="/ok")
    payload = env["auth_router"]._verify_state(query["state"][0])
    assert payload is not None
    assert payload["intent"] == "login"

    env["monkeypatch"].setattr(settings, "google_oauth_client_id", "")
    res = await env["client"].get("/api/auth/google/start", params={"intent": "register"})
    assert res.status_code == 302
    assert res.headers["location"] == "/register?oauth_error=google_unavailable"


# ── callback: новая учётка, существующая, ошибки ─────────────────────────────


async def test_callback_creates_passwordless_account_and_signs_in(env) -> None:
    env["monkeypatch"].setattr(env["auth_router"], "_google_profile_from_code", _fake_profile())
    client = env["client"]
    _, query = await _start(client, intent="register", next_path="/profile?tab=1")
    state = query["state"][0]

    res = await client.get("/api/auth/google/callback", params={"code": "test-code", "state": state})
    assert res.status_code == 302
    assert res.headers["location"] == "/profile?tab=1"
    assert "vp_session" in client.cookies
    assert "vp_oauth_state" not in client.cookies

    async with env["factory"]() as session:
        users = (
            (await session.execute(select(StudioUser).where(StudioUser.email == "new.google@gmail.com")))
            .scalars()
            .all()
        )
        assert len(users) == 1
        user = users[0]
        assert user.password_hash == ""
        assert user.role == "member"
        assert user.email_verified is True
        assert user.is_active is True
        assert user.display_name == "Новый Человек"
        assert user.last_login_at is not None
        accounts = (
            await session.execute(
                select(func.count()).select_from(CreditAccount).where(CreditAccount.tenant_id == str(user.id))
            )
        ).scalar_one()
        assert accounts == 1

        # Пароль у Google-учётки не задан: вход по паролю обязан отказать.
        login = await client.post(
            "/api/auth/login", json={"email": "new.google@gmail.com", "password": ah.PASSWORD}
        )
        assert login.status_code == 401

    # Cookie сессии работает на продуктовых ручках (слой личности пропускает).
    projects = await client.get("/api/projects")
    assert projects.status_code == 200
    me = await client.get("/api/me")
    assert me.status_code == 200
    body = me.json()
    assert body["email"] == "new.google@gmail.com"
    assert body["role"] == "member"
    assert body["display_name"] == "Новый Человек"


async def test_callback_existing_account_signs_in_and_keeps_role(env) -> None:
    admin = await ah.make_admin(env["factory"], email="admin@studio.local")
    env["monkeypatch"].setattr(
        env["auth_router"], "_google_profile_from_code", _fake_profile("admin@studio.local", "Админ")
    )
    client = env["client"]
    _, query = await _start(client, next_path="/admin")
    state = query["state"][0]

    res = await client.get("/api/auth/google/callback", params={"code": "test-code", "state": state})
    assert res.status_code == 302
    assert res.headers["location"] == "/admin"
    assert "vp_session" in client.cookies

    async with env["factory"]() as session:
        rows = (
            (await session.execute(select(StudioUser).where(StudioUser.email == "admin@studio.local")))
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].id == admin.user_id
        assert rows[0].role == "admin"
        assert rows[0].last_login_at is not None


async def test_callback_rejects_tampered_state_and_missing_cookie(env) -> None:
    client = env["client"]
    _, query = await _start(client)
    state = query["state"][0]
    bad_state = state[:-2] + ("AA" if not state.endswith("AA") else "BB")

    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://test") as fresh:
        res = await fresh.get("/api/auth/google/callback", params={"code": "x", "state": state})
        assert res.status_code == 302
        assert res.headers["location"] == "/login?oauth_error=google_state"
        assert "vp_session" not in fresh.cookies

    res = await client.get("/api/auth/google/callback", params={"code": "x", "state": bad_state})
    assert res.status_code == 302
    assert res.headers["location"] == "/login?oauth_error=google_state"

    async with env["factory"]() as session:
        count = (await session.execute(select(func.count()).select_from(StudioUser))).scalar_one()
    assert count == 1  # только заведённый фикстурой member


async def test_callback_provider_denied_returns_register_error(env) -> None:
    client = env["client"]
    _, query = await _start(client, intent="register")
    res = await client.get(
        "/api/auth/google/callback",
        params={"error": "access_denied", "state": query["state"][0]},
    )
    assert res.status_code == 302
    assert res.headers["location"] == "/register?oauth_error=google_denied"
    assert "vp_session" not in client.cookies


async def test_callback_unverified_email_is_rejected(env) -> None:
    async def _unverified(_code: str) -> dict:
        raise env["auth_router"].GoogleOAuthError("google_email_unverified")

    env["monkeypatch"].setattr(env["auth_router"], "_google_profile_from_code", _unverified)
    client = env["client"]
    _, query = await _start(client)
    res = await client.get("/api/auth/google/callback", params={"code": "test-code", "state": query["state"][0]})
    assert res.status_code == 302
    assert res.headers["location"] == "/login?oauth_error=google_email_unverified"
    assert "vp_session" not in client.cookies

    async with env["factory"]() as session:
        count = (await session.execute(select(func.count()).select_from(StudioUser))).scalar_one()
    assert count == 1


async def test_callback_inactive_account_is_denied(env) -> None:
    async with env["factory"]() as session:
        user = (await session.execute(select(StudioUser).where(StudioUser.email == "existing@studio.local"))).scalar_one()
        user.is_active = False
        await session.commit()

    env["monkeypatch"].setattr(
        env["auth_router"], "_google_profile_from_code", _fake_profile("existing@studio.local")
    )
    client = env["client"]
    _, query = await _start(client)
    res = await client.get("/api/auth/google/callback", params={"code": "test-code", "state": query["state"][0]})
    assert res.status_code == 302
    assert res.headers["location"] == "/login?oauth_error=google_disabled"
    assert "vp_session" not in client.cookies


async def test_callback_missing_code_is_rejected(env) -> None:
    client = env["client"]
    _, query = await _start(client)
    res = await client.get("/api/auth/google/callback", params={"state": query["state"][0]})
    assert res.status_code == 302
    assert res.headers["location"] == "/login?oauth_error=google_failed"
    assert "vp_session" not in client.cookies


# ── проверка ID-токена у Google ──────────────────────────────────────────────


async def test_profile_from_code_exchanges_code_and_validates_id_token(env) -> None:
    state = _install_fake_google(env["monkeypatch"])
    profile = await env["auth_router"]._google_profile_from_code("test-code")

    assert profile == {"sub": "google-sub-1", "email": "new.google@gmail.com", "name": "Новый Человек"}
    post_url, post_kwargs = state["post_calls"][0]
    assert post_url == "https://oauth2.googleapis.com/token"
    assert post_kwargs["data"]["code"] == "test-code"
    assert post_kwargs["data"]["client_secret"] == CLIENT_SECRET
    assert post_kwargs["data"]["redirect_uri"] == REDIRECT_URI
    get_url, get_kwargs = state["get_calls"][0]
    assert get_url == "https://oauth2.googleapis.com/tokeninfo"
    assert get_kwargs["params"]["id_token"] == "fake-id-token"


async def test_profile_from_code_rejects_wrong_audience_or_unverified_email(env) -> None:
    base = {
        "aud": CLIENT_ID,
        "iss": "accounts.google.com",
        "sub": "1",
        "email": "a@gmail.com",
        "email_verified": "true",
        "name": "A",
        "exp": str(int(time.time()) + 3600),
    }
    for patch, expected in (
        ({"aud": "other-client"}, "google_failed"),
        ({"iss": "https://evil.example"}, "google_failed"),
        ({"email_verified": "false"}, "google_email_unverified"),
        ({"email_verified": False}, "google_email_unverified"),
        ({"exp": str(int(time.time()) - 7200)}, "google_failed"),
        ({"exp": None}, "google_failed"),
        ({"exp": "not-a-number"}, "google_failed"),
    ):
        _install_fake_google(env["monkeypatch"], info_payload={**base, **patch})
        with pytest.raises(env["auth_router"].GoogleOAuthError) as exc:
            await env["auth_router"]._google_profile_from_code("test-code")
        assert exc.value.code == expected


async def test_profile_from_code_fails_closed_on_http_errors(env) -> None:
    _install_fake_google(env["monkeypatch"], token_status=400)
    with pytest.raises(env["auth_router"].GoogleOAuthError) as exc:
        await env["auth_router"]._google_profile_from_code("test-code")
    assert exc.value.code == "google_failed"

    _install_fake_google(env["monkeypatch"], token_payload={"access_token": "no-id-token"})
    with pytest.raises(env["auth_router"].GoogleOAuthError) as exc:
        await env["auth_router"]._google_profile_from_code("test-code")
    assert exc.value.code == "google_failed"


# ── публичность путей и безопасность next ────────────────────────────────────


async def test_google_paths_are_public_without_token(env) -> None:
    from app.web import identity

    assert identity.path_requires_identity("/api/auth/google/start") is False
    assert identity.path_requires_identity("/api/auth/google/callback") is False

    # Без cookie/state это не 401 от слоя личности, а честный возврат на форму.
    res = await env["client"].get("/api/auth/google/callback")
    assert res.status_code == 302
    assert res.headers["location"] == "/login?oauth_error=google_state"

    start = await env["client"].get("/api/auth/google/start")
    assert start.status_code == 302
    assert start.headers["location"].startswith("https://accounts.google.com/o/oauth2/v2/auth?")


def test_safe_next_mirrors_frontend_rules() -> None:
    from app.web.routers.auth import _safe_next

    assert _safe_next("/profile") == "/profile"
    assert _safe_next("/profile?tab=1#x") == "/profile?tab=1#x"
    for bad in (
        None,
        "",
        "//evil.example",
        "https://evil.example/x",
        "/\\evil",
        "/bad\\path",
        "%2F%2Fevil.example",
        "/%5Cevil",
        "/ok\u0000",
    ):
        assert _safe_next(bad) == "/"
