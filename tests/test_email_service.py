"""Unit tests for email_service (Resend API & SMTP transports)."""

from __future__ import annotations

import email
import logging
import smtplib

import httpx
import pytest

from app.services import email_service
from app.settings import settings


@pytest.mark.asyncio
async def test_email_service_dev_mode(monkeypatch):
    """Owner/dev mode: no transport configured → code goes to the log and returns True."""
    monkeypatch.setattr(settings, "studio_session_secret", "")
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_user", "")

    ok = await email_service.send_verification_code("test@example.com", "123456", purpose="register")
    assert ok is True


@pytest.mark.asyncio
async def test_email_service_no_transport_in_accounts_mode_returns_false(monkeypatch, caplog):
    """Accounts mode (production): no transport is a failure, not a fake success.

    The OTP must not be printed to the log in this mode either.
    """
    monkeypatch.setattr(settings, "studio_session_secret", "x" * 40)
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_user", "")

    with caplog.at_level(logging.ERROR, logger="app.services.email_service"):
        ok = await email_service.send_verification_code("test@example.com", "123456", purpose="register")

    assert ok is False
    assert "123456" not in caplog.text


@pytest.mark.asyncio
async def test_email_service_resend_success(monkeypatch):
    """When Resend is configured, send_verification_code sends via Resend HTTPS API."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test_key_12345")
    monkeypatch.setattr(settings, "resend_from", "Видеостудия <noreply@zukiemi.space>")

    captured_requests = []

    def mock_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(200, json={"id": "msg_123456789"})

    transport = httpx.MockTransport(mock_handler)
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport))

    ok = await email_service.send_verification_code("recipient@example.com", "654321", purpose="register")
    assert ok is True
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert str(req.url) == "https://api.resend.com/emails"
    assert req.headers["authorization"] == "Bearer re_test_key_12345"


@pytest.mark.asyncio
async def test_email_service_resend_error(monkeypatch):
    """When Resend returns an error status code, it logs and returns False."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test_key_12345")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"statusCode": 400, "message": "Domain not verified"})

    transport = httpx.MockTransport(mock_handler)
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport))

    ok = await email_service.send_verification_code(
        "recipient@example.com", "654321", purpose="reset_password"
    )
    assert ok is False


@pytest.mark.asyncio
async def test_email_service_resend_network_error(monkeypatch):
    """A transport exception (timeout, DNS, TLS) is a failed send, not an exception."""
    monkeypatch.setattr(settings, "resend_api_key", "re_test_key_12345")

    def mock_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection failed", request=request)

    transport = httpx.MockTransport(mock_handler)
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: orig_client(transport=transport))

    ok = await email_service.send_verification_code("recipient@example.com", "654321", purpose="register")
    assert ok is False


def _configure_smtp(monkeypatch) -> None:
    monkeypatch.setattr(settings, "resend_api_key", "")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_port", 465)
    monkeypatch.setattr(settings, "smtp_user", "robot@example.com")
    monkeypatch.setattr(settings, "smtp_password", "smtp-test-password")  # gitleaks:allow
    monkeypatch.setattr(settings, "smtp_from", "Видеостудия <robot@example.com>")
    monkeypatch.setattr(settings, "smtp_ssl", True)


@pytest.mark.asyncio
async def test_email_service_smtp_success(monkeypatch):
    """When only SMTP is configured, send_verification_code sends via SMTP."""
    _configure_smtp(monkeypatch)
    servers = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
            self.host = host
            self.port = port
            self.logged_in: tuple[str, str] | None = None
            self.sent: list[tuple[str, list[str], str]] = []
            servers.append(self)

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def login(self, user: str, password: str) -> None:
            self.logged_in = (user, password)

        def sendmail(self, sender: str, recipients: list[str], message: str) -> None:
            self.sent.append((sender, recipients, message))

    monkeypatch.setattr(email_service.smtplib, "SMTP_SSL", FakeSMTP)

    ok = await email_service.send_verification_code("recipient@example.com", "654321", purpose="register")
    assert ok is True
    assert len(servers) == 1
    server = servers[0]
    assert (server.host, server.port) == ("smtp.example.com", 465)
    assert server.logged_in == ("robot@example.com", "smtp-test-password")
    assert len(server.sent) == 1
    sender, recipients, raw_message = server.sent[0]
    assert sender == "robot@example.com"
    assert recipients == ["recipient@example.com"]

    # MIME-части кодируются (обычно base64), поэтому проверяем декодированный текст.
    parsed = email.message_from_string(raw_message)
    plain_parts = [
        part.get_payload(decode=True)
        for part in parsed.walk()
        if part.get_content_type() == "text/plain"
    ]
    assert len(plain_parts) == 1
    payload = plain_parts[0]
    assert isinstance(payload, bytes)
    assert "654321" in payload.decode("utf-8")


@pytest.mark.asyncio
async def test_email_service_smtp_failure(monkeypatch):
    """SMTP errors are swallowed into False so the caller can report a clear failure."""
    _configure_smtp(monkeypatch)

    class FailingSMTP:
        def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
            pass

        def __enter__(self) -> FailingSMTP:
            return self

        def __exit__(self, *exc_info: object) -> bool:
            return False

        def login(self, user: str, password: str) -> None:
            pass

        def sendmail(self, sender: str, recipients: list[str], message: str) -> None:
            raise smtplib.SMTPException("smtp is down")

    monkeypatch.setattr(email_service.smtplib, "SMTP_SSL", FailingSMTP)

    ok = await email_service.send_verification_code(
        "recipient@example.com", "654321", purpose="reset_password"
    )
    assert ok is False
