"""Тесты регистрации и сброса пароля через одноразовый код (OTP)."""

from __future__ import annotations

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.models import EmailVerification
from app.services import email_service
from app.settings import settings
from app.web.api import create_app
from app.web.deps import get_session
from tests import accounts_harness as ah

STRONG_PWD = "mK8#vL2$xP9!qW4@"  # gitleaks:allow
NEW_STRONG_PWD = "zR7*tB3&yN5^vX1#"  # gitleaks:allow


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    ah.configure(monkeypatch)
    engine, factory = await ah.make_engine(tmp_path / "reg.db")
    ah.bind_identity_session(monkeypatch, factory)

    from app.web.routers import auth as auth_router

    auth_router._FAILURES.clear()

    # Транспорт считается настроенным (Resend), а сам вызов отправки подменён:
    # тесты проверяют контракт ручек, не завися от сети. Отдельные тесты ниже
    # снимают транспорт и/или заставляют отправку вернуть False.
    monkeypatch.setattr(settings, "resend_api_key", "re_test_key_12345")
    monkeypatch.setattr(settings, "resend_from", "Видеостудия <noreply@example.com>")
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_user", "")
    sent: list[dict[str, str]] = []

    async def fake_send(email_addr: str, code: str, purpose: str = "register") -> bool:
        sent.append({"email": email_addr, "code": code, "purpose": purpose})
        return True

    monkeypatch.setattr(email_service, "send_verification_code", fake_send)

    async def _gen():
        async with factory() as s:
            yield s

    app = create_app()
    app.dependency_overrides[get_session] = _gen
    member = await ah.make_account(factory, email="existing@studio.local")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield {"client": c, "member": member, "factory": factory, "sent": sent}
    await engine.dispose()


async def test_register_send_code_and_confirm_success(env) -> None:
    client = env["client"]
    factory = env["factory"]
    email = "newuser@studio.local"

    # 1. Запрос кода
    res = await client.post(
        "/api/auth/register/send-code",
        json={"email": email, "password": STRONG_PWD, "display_name": "Тестовый Юзер"},
    )
    assert res.status_code == 200
    assert res.json()["ok"] is True
    assert len(env["sent"]) == 1
    assert env["sent"][0]["email"] == email
    assert env["sent"][0]["purpose"] == "register"

    # 2. Достаем проверочный код из базы
    async with factory() as session:
        records = (
            (
                await session.execute(
                    select(EmailVerification).where(
                        EmailVerification.email == email, EmailVerification.purpose == "register"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(records) == 1

        # Для подтверждения нужен открытый код, но в базе он захеширован.
        # В тестах или при симуляции генерируем и проверяем хеш или задаем известный код:
        from app.services.verification_codes import hash_otp

        # Заменим хеш на хеш известного кода "123456"
        records[0].code_hash = hash_otp("123456")
        await session.commit()

    # 3. Подтверждаем регистрацию
    confirm_res = await client.post(
        "/api/auth/register/confirm",
        json={
            "email": email,
            "code": "123456",
            "password": STRONG_PWD,
            "display_name": "Тестовый Юзер",
        },
    )
    assert confirm_res.status_code == 200
    data = confirm_res.json()
    assert data["ok"] is True
    assert data["email"] == email
    token = data["token"]
    assert token

    # 4. Проверяем, что токен работает и пользователь создан
    me = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == email

    # 5. Проверяем, что код удален (нельзя переиспользовать)
    async with factory() as session:
        left = (
            (
                await session.execute(
                    select(EmailVerification).where(
                        EmailVerification.email == email, EmailVerification.purpose == "register"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(left) == 0


async def test_register_duplicate_email_rejected(env) -> None:
    client = env["client"]
    res = await client.post(
        "/api/auth/register/send-code",
        json={"email": "existing@studio.local", "password": STRONG_PWD},
    )
    assert res.status_code == 400
    assert "уже зарегистрирована" in res.json()["detail"]


async def test_register_weak_password_rejected(env) -> None:
    client = env["client"]
    # 1. Слишком короткий пароль (< 8 символов) отсекается Pydantic (422)
    res_short = await client.post(
        "/api/auth/register/send-code",
        json={"email": "weak@studio.local", "password": "1234567"},
    )
    assert res_short.status_code == 422

    # 2. Пароль из списка запрещенных отсекается assert_strong (400)
    res_weak = await client.post(
        "/api/auth/register/send-code",
        json={"email": "weak@studio.local", "password": "12345678"},
    )
    assert res_weak.status_code == 400
    assert "списках подбора" in res_weak.json()["detail"]


async def test_register_wrong_code_rejected(env) -> None:
    client = env["client"]
    email = "wrongcode@studio.local"

    await client.post(
        "/api/auth/register/send-code",
        json={"email": email, "password": STRONG_PWD},
    )

    confirm_res = await client.post(
        "/api/auth/register/confirm",
        json={"email": email, "code": "000000", "password": STRONG_PWD},
    )
    assert confirm_res.status_code == 400
    assert "Неверный код" in confirm_res.json()["detail"]


async def test_register_rate_limit(env) -> None:
    client = env["client"]
    email = "ratelimit@studio.local"

    first = await client.post(
        "/api/auth/register/send-code",
        json={"email": email, "password": STRONG_PWD},
    )
    assert first.status_code == 200

    second = await client.post(
        "/api/auth/register/send-code",
        json={"email": email, "password": STRONG_PWD},
    )
    assert second.status_code == 429
    assert "через" in second.json()["detail"]


async def test_reset_password_flow(env) -> None:
    client = env["client"]
    factory = env["factory"]
    email = "existing@studio.local"

    # 1. Запрос сброса пароля
    res = await client.post(
        "/api/auth/reset-password/send-code",
        json={"email": email},
    )
    assert res.status_code == 200
    assert len(env["sent"]) == 1
    assert env["sent"][0]["email"] == email
    assert env["sent"][0]["purpose"] == "reset_password"

    # 2. Подменяем хеш на известный код в тестовой базе
    async with factory() as session:
        from app.services.verification_codes import hash_otp

        record = (
            await session.execute(
                select(EmailVerification).where(
                    EmailVerification.email == email, EmailVerification.purpose == "reset_password"
                )
            )
        ).scalar_one()
        record.code_hash = hash_otp("654321")
        await session.commit()

    # 3. Подтверждаем сброс пароля
    confirm_res = await client.post(
        "/api/auth/reset-password/confirm",
        json={"email": email, "code": "654321", "new_password": NEW_STRONG_PWD},
    )
    assert confirm_res.status_code == 200
    assert confirm_res.json()["ok"] is True

    # 4. Вход со старым паролем больше не работает
    login_old = await client.post(
        "/api/auth/login",
        json={"email": email, "password": ah.PASSWORD},
    )
    assert login_old.status_code == 401

    # 5. Вход с новым паролем работает
    login_new = await client.post(
        "/api/auth/login",
        json={"email": email, "password": NEW_STRONG_PWD},
    )
    assert login_new.status_code == 200
    assert login_new.json()["token"]


async def _verification_rows(factory, email: str, purpose: str) -> list[EmailVerification]:
    async with factory() as session:
        return list(
            (
                await session.execute(
                    select(EmailVerification).where(
                        EmailVerification.email == email,
                        EmailVerification.purpose == purpose,
                    )
                )
            )
            .scalars()
            .all()
        )


async def test_register_send_code_send_failure_returns_502_and_keeps_no_code(env, monkeypatch) -> None:
    """Resend настроен, но отправка упала: 502, а не ложное «код отправлен».

    Регрессия: раньше ручка проверяла только `smtp_configured`, поэтому при
    Resend-only конфигурации ошибка отправки возвращала 200.
    """
    client = env["client"]
    factory = env["factory"]
    email = "sendfail@studio.local"

    assert settings.email_configured is True
    assert settings.smtp_configured is False

    async def failing_send(email_addr: str, code: str, purpose: str = "register") -> bool:
        return False

    monkeypatch.setattr(email_service, "send_verification_code", failing_send)

    res = await client.post(
        "/api/auth/register/send-code",
        json={"email": email, "password": STRONG_PWD},
    )
    assert res.status_code == 502
    assert "код отправлен" not in res.json()["detail"].lower()
    assert "ok" not in res.json()

    # Письмо не ушло — код не считается выданным.
    assert await _verification_rows(factory, email, "register") == []

    # Неудачная отправка не блокирует повтор рейт-лимитом.
    async def ok_send(email_addr: str, code: str, purpose: str = "register") -> bool:
        return True

    monkeypatch.setattr(email_service, "send_verification_code", ok_send)
    retry = await client.post(
        "/api/auth/register/send-code",
        json={"email": email, "password": STRONG_PWD},
    )
    assert retry.status_code == 200
    assert len(await _verification_rows(factory, email, "register")) == 1


async def test_register_send_code_without_transport_returns_503(env, monkeypatch) -> None:
    """В режиме учётных записей без почты — явная ошибка, а не «отправлено»."""
    client = env["client"]
    factory = env["factory"]
    email = "notransport@studio.local"
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_user", "")
    assert settings.email_configured is False

    res = await client.post(
        "/api/auth/register/send-code",
        json={"email": email, "password": STRONG_PWD},
    )
    assert res.status_code == 503
    assert "не настроена" in res.json()["detail"].lower()
    assert "код отправлен" not in res.json()["detail"].lower()
    assert env["sent"] == []
    assert await _verification_rows(factory, email, "register") == []


async def test_reset_password_send_code_failure_returns_502_and_keeps_no_code(env, monkeypatch) -> None:
    """Ошибка отправки при сбросе — 502; код не считается доставленным."""
    client = env["client"]
    factory = env["factory"]
    email = "existing@studio.local"

    async def failing_send(email_addr: str, code: str, purpose: str = "register") -> bool:
        return False

    monkeypatch.setattr(email_service, "send_verification_code", failing_send)

    res = await client.post("/api/auth/reset-password/send-code", json={"email": email})
    assert res.status_code == 502
    assert "код отправлен" not in res.json()["detail"].lower()

    # Не доставлено — записи нет, подтвердить сброс нечем.
    assert await _verification_rows(factory, email, "reset_password") == []
    confirm = await client.post(
        "/api/auth/reset-password/confirm",
        json={"email": email, "code": "123456", "new_password": NEW_STRONG_PWD},
    )
    assert confirm.status_code == 400

    # Повтор после сбоя не упирается в рейт-лимит.
    async def ok_send(email_addr: str, code: str, purpose: str = "register") -> bool:
        return True

    monkeypatch.setattr(email_service, "send_verification_code", ok_send)
    retry = await client.post("/api/auth/reset-password/send-code", json={"email": email})
    assert retry.status_code == 200
    assert len(await _verification_rows(factory, email, "reset_password")) == 1


async def test_reset_password_without_transport_returns_503(env, monkeypatch) -> None:
    """Без почты сброс пароля отвечает явной ошибкой для любого адреса."""
    client = env["client"]
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_user", "")
    assert settings.email_configured is False

    for email in ("existing@studio.local", "nobody@studio.local"):
        res = await client.post("/api/auth/reset-password/send-code", json={"email": email})
        assert res.status_code == 503
        assert "не настроена" in res.json()["detail"].lower()
    assert env["sent"] == []


async def test_auth_status_reports_email_configured(env, monkeypatch) -> None:
    """Статус отдаёт общий признак «почта настроена» (Resend или SMTP)."""
    client = env["client"]

    resend_only = await client.get("/api/auth/status")
    assert resend_only.status_code == 200
    assert resend_only.json()["email_configured"] is True
    assert resend_only.json()["smtp_configured"] is False

    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_user", "robot@example.com")
    smtp_only = await client.get("/api/auth/status")
    assert smtp_only.json()["email_configured"] is True
    assert smtp_only.json()["smtp_configured"] is True

    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_user", "")
    none = await client.get("/api/auth/status")
    assert none.json()["email_configured"] is False
    assert none.json()["smtp_configured"] is False
