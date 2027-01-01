"""Вход в студию: своя форма, свои учётки, свой токен.

До 2026-08-24 этот файл был заглушкой: своей формы входа у студии быть не
должно, личность приходит подписанным токеном из `llm-gateway/billing`, и
`/auth/login` отвечал 410, как только задан общий секрет. Решение владельца
сняло эту связь — платежей студия не принимает, продукт внутренний, — и вход
вернулся сюда вместе с таблицей `studio_users`.

**Токен уезжает и телом, и cookie.** Тело — для фронта: он кладёт токен в
память и ставит `Authorization: Bearer` на каждый запрос. Cookie — для
`EventSource` и WebSocket, которым заголовок поставить нечем, а без них не
работает ни один стрим прогона. Один и тот же токен в двух местах, а не два
разных: второй пришлось бы отзывать отдельно, и однажды не отозвали бы.

**Cookie ставится `HttpOnly` и `SameSite=Lax`.** `HttpOnly` — чтобы XSS на
странице не унёс сессию. `Lax` — чтобы чужой сайт не мог послать браузер с
этой cookie на наши ручки записи; при этом обычный переход по ссылке в студию
работает. `Secure` включается настройкой и по умолчанию выключен: студия
сегодня живёт на `127.0.0.1:8765` без TLS, и cookie с `Secure` там не
установилась бы вовсе — то есть вход выглядел бы сломанным.

**Задержка на подбор.** Пароль проверяется argon2 — это десятки миллисекунд, и
поток попыток дорог не столько для подбирающего, сколько для сервера: каждая
попытка занимает ядро и 64 МиБ. Поэтому счётчик неудач по адресу, и после
порога — отказ без единого хеширования.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import secrets
import time
from urllib.parse import quote, unquote, urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.settings import settings
from app.web.deps import get_session
from app.web.identity import COOKIE_NAME

router = APIRouter(prefix="/auth", tags=["auth"])
LOGGER = logging.getLogger(__name__)

#: Google OAuth 2.0 / OpenID Connect. Токен-обмен идёт только по HTTPS и
#: только с нашим Client Secret; ID-токен проверяет tokeninfo самого Google.
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
#: Короткая cookie, привязывающая state к браузеру, который начал вход.
GOOGLE_OAUTH_COOKIE = "vp_oauth_state"
OAUTH_STATE_TTL_SEC = 600

#: Сколько неудач подряд по одному адресу до временной блокировки.
MAX_ATTEMPTS = 8

#: Насколько блокируется адрес после порога, секунды.
LOCKOUT_SEC = 300

#: Неудачи по адресу: (число, время последней). В памяти процесса намеренно —
#: это защита от потока попыток, а не учёт. Перезапуск сбрасывает счётчик, и
#: это приемлемо: перезапускать сервер на каждой восьмой попытке дороже, чем
#: подобрать пароль. Настоящая граница — стойкость самого пароля.
_FAILURES: dict[str, tuple[int, float]] = {}


class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=1024)


class PasswordBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


class RegisterSendCodeBody(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=8, max_length=1024)
    display_name: str = Field(default="", max_length=120)


class RegisterConfirmBody(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    code: str = Field(min_length=4, max_length=16)
    password: str = Field(min_length=8, max_length=1024)
    display_name: str = Field(default="", max_length=120)


class ResetSendCodeBody(BaseModel):
    email: str = Field(min_length=3, max_length=200)


class ResetConfirmBody(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    code: str = Field(min_length=4, max_length=16)
    new_password: str = Field(min_length=8, max_length=1024)


def _locked(email: str) -> int:
    """Сколько секунд ещё блокирован адрес. Ноль — не блокирован."""
    count, last = _FAILURES.get(email, (0, 0.0))
    if count < MAX_ATTEMPTS:
        return 0
    left = int(LOCKOUT_SEC - (time.time() - last))
    if left <= 0:
        _FAILURES.pop(email, None)
        return 0
    return left


def _note_failure(email: str) -> None:
    count, _ = _FAILURES.get(email, (0, 0.0))
    _FAILURES[email] = (count + 1, time.time())


def _note_success(email: str) -> None:
    _FAILURES.pop(email, None)


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=max(1, int(settings.session_ttl_hours)) * 3600,
        httponly=True,
        samesite="lax",
        secure=bool(settings.session_cookie_secure),
        path="/",
    )


# ── Google OAuth: «Войти через Google» и регистрация в один шаг ─────────────


class GoogleOAuthError(RuntimeError):
    """Поток Google не сложился. `code` — ключ ошибки для страницы входа."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(raw: str) -> bytes:
    return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))


def _sign_state(payload: dict) -> str:
    """Подписать state тем же секретом, что и сессию: подделать нельзя."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    signature = hmac.new(settings.studio_session_secret.encode("utf-8"), raw, hashlib.sha256).digest()
    return f"{_b64e(raw)}.{_b64e(signature)}"


def _verify_state(raw: str) -> dict | None:
    """Проверить подпись и срок state; вернуть payload или None."""
    try:
        encoded, signature = raw.split(".", 1)
        payload_raw = _b64d(encoded)
        got = _b64d(signature)
    except (ValueError, TypeError, binascii.Error):
        return None
    expected = hmac.new(settings.studio_session_secret.encode("utf-8"), payload_raw, hashlib.sha256).digest()
    if not hmac.compare_digest(got, expected):
        return None
    try:
        payload = json.loads(payload_raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    issued = payload.get("iat")
    if not isinstance(issued, (int, float)) or abs(time.time() - float(issued)) > OAUTH_STATE_TTL_SEC:
        return None
    if not isinstance(payload.get("nonce"), str) or not payload["nonce"]:
        return None
    return payload


def _safe_next(raw: str | None, fallback: str = "/") -> str:
    """Только свой относительный путь — зеркало `web/src/lib/safe-next.ts`."""
    value = (raw or "").strip()
    for _ in range(3):
        if "%" not in value:
            break
        try:
            decoded = unquote(value)
        except Exception:  # noqa: BLE001 — битое кодирование не должно ронять вход
            return fallback
        if decoded == value:
            break
        value = decoded
    if not value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return fallback
    if not value.startswith("/") or value.startswith("//") or value.startswith("/\\"):
        return fallback
    if "\\" in value or "://" in value:
        return fallback
    try:
        parts = urlsplit(value)
    except ValueError:
        return fallback
    if parts.scheme or parts.netloc:
        return fallback
    result = parts.path or "/"
    if parts.query:
        result += "?" + parts.query
    if parts.fragment:
        result += "#" + parts.fragment
    if result.startswith("//") or result.startswith("/\\"):
        return fallback
    return result


def _oauth_error_page(intent: str) -> str:
    return "/register" if intent == "register" else "/login"


def _oauth_deny(intent: str, code: str) -> RedirectResponse:
    """Вернуть человека на форму с понятной ошибкой и погасить state-cookie."""
    response = RedirectResponse(f"{_oauth_error_page(intent)}?oauth_error={quote(code, safe='')}", status_code=302)
    response.delete_cookie(GOOGLE_OAUTH_COOKIE, path="/api/auth/google")
    return response


def _oauth_state_cookie(response: Response, nonce: str) -> None:
    response.set_cookie(
        GOOGLE_OAUTH_COOKIE,
        nonce,
        max_age=OAUTH_STATE_TTL_SEC,
        httponly=True,
        samesite="lax",
        secure=bool(settings.session_cookie_secure),
        path="/api/auth/google",
    )


async def _google_profile_from_code(code: str) -> dict:
    """Обменять code на ID-токен и проверить его у Google.

    Возвращает только подтверждённые данные: `sub`, `email`, `name`. Токены
    и Client Secret не логируются и наружу не отдаются. Проверки `aud`, `iss`,
    `exp` и `email_verified` обязательны: без них чужой ID-токен или
    неподтверждённая почта открыли бы вход в чужую учётку.
    """
    client_id = (settings.google_oauth_client_id or "").strip()
    client_secret = (settings.google_oauth_client_secret or "").strip()
    redirect_uri = settings.google_oauth_redirect
    if not (client_id and client_secret and redirect_uri):
        raise GoogleOAuthError("google_unavailable")

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
                headers={"Accept": "application/json"},
            )
            if token_resp.status_code != 200:
                raise GoogleOAuthError("google_failed")
            token_data = token_resp.json()
            id_token = token_data.get("id_token") if isinstance(token_data, dict) else None
            if not isinstance(id_token, str) or not id_token:
                raise GoogleOAuthError("google_failed")
            info_resp = await client.get(
                GOOGLE_TOKENINFO_URL,
                params={"id_token": id_token},
                headers={"Accept": "application/json"},
            )
            if info_resp.status_code != 200:
                raise GoogleOAuthError("google_failed")
            info = info_resp.json()
    except GoogleOAuthError:
        raise
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        # Ни текста ответа, ни токена: только класс сбоя.
        LOGGER.warning("google oauth: token exchange failed (%s)", type(exc).__name__)
        raise GoogleOAuthError("google_failed") from exc

    if not isinstance(info, dict):
        raise GoogleOAuthError("google_failed")
    if str(info.get("aud") or "") != client_id:
        LOGGER.warning("google oauth: id_token audience mismatch")
        raise GoogleOAuthError("google_failed")
    if str(info.get("iss") or "") not in {"accounts.google.com", "https://accounts.google.com"}:
        LOGGER.warning("google oauth: id_token issuer mismatch")
        raise GoogleOAuthError("google_failed")
    verified = info.get("email_verified")
    if not (verified is True or str(verified).lower() == "true"):
        raise GoogleOAuthError("google_email_unverified")
    exp = info.get("exp")
    if exp is None:
        LOGGER.warning("google oauth: id_token has no expiry")
        raise GoogleOAuthError("google_failed")
    try:
        expires_at = float(exp)
    except (TypeError, ValueError):
        LOGGER.warning("google oauth: id_token expiry is malformed")
        raise GoogleOAuthError("google_failed") from None
    if expires_at + int(settings.session_leeway_sec) < time.time():
        LOGGER.warning("google oauth: id_token expired")
        raise GoogleOAuthError("google_failed")

    email = str(info.get("email") or "").strip().lower()
    if not email or "@" not in email:
        raise GoogleOAuthError("google_failed")
    name = str(info.get("name") or "").strip()[:120]
    return {
        "sub": str(info.get("sub") or ""),
        "email": email,
        "name": name or email.split("@", 1)[0],
    }


@router.post("/login")
async def login(
    body: LoginBody,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Проверить пару адрес/пароль и выдать сессионный токен."""
    from app.services import studio_users
    from app.services.studio_auth import issue_token

    if not settings.accounts_enabled:
        raise HTTPException(
            status_code=410,
            detail=(
                "учётных записей в этой установке нет: STUDIO_SESSION_SECRET не задан, "
                "студия работает в режиме владельца"
            ),
        )

    email = studio_users.normalize_email(body.email)
    left = _locked(email)
    if left:
        raise HTTPException(
            status_code=429,
            detail=f"слишком много неудачных попыток, подождите {left} с",
            headers={"Retry-After": str(left)},
        )

    try:
        result = await studio_users.authenticate(session, email=email, password=body.password)
    except studio_users.UserError as exc:
        _note_failure(email)
        # 401 и один общий текст: различать «нет адреса» и «не тот пароль»
        # значит превратить форму входа в справочник заведённых аккаунтов.
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    _note_success(email)
    await session.commit()

    token = issue_token(result.identity)
    _set_cookie(response, token)
    return {
        "ok": True,
        "token": token,
        "email": result.identity.email,
        "role": result.identity.role,
        "expires_in": max(1, int(settings.session_ttl_hours)) * 3600,
    }


@router.post("/logout")
async def logout(response: Response) -> dict:
    """Забыть cookie на этом устройстве.

    Токен при этом остаётся действительным до истечения срока: погасить
    подписанный токен нечем, и делать вид, что выход что-то отзывает, — хуже,
    чем сказать правду. Отзыв всех сессий разом — смена пароля
    (`POST /auth/password`), она поднимает `token_epoch`.
    """
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True, "revoked_all": False}


@router.post("/password")
async def change_password(
    body: PasswordBody,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Сменить свой пароль. Все прочие сессии при этом гаснут."""
    from app.services import studio_users
    from app.services.studio_auth import identity_of, issue_token

    identity = request.scope.get("studio_identity")
    if identity is None:
        raise HTTPException(status_code=401, detail="нужен вход")

    user = await studio_users.find_by_email(session, identity.email)
    if user is None:
        raise HTTPException(status_code=401, detail="учётной записи больше нет")

    try:
        await studio_users.authenticate(session, email=user.email, password=body.current_password)
    except studio_users.UserError as exc:
        raise HTTPException(status_code=401, detail="текущий пароль не подошёл") from exc

    try:
        await studio_users.set_password(session, user, body.new_password)
    except studio_users.UserError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()

    # Свою сессию не рвём: человек только что доказал, что это он. Новый токен
    # несёт новое поколение, старый — вместе со всеми остальными — мёртв.
    token = issue_token(identity_of(user))
    _set_cookie(response, token)
    return {"ok": True, "token": token, "revoked_others": True}


@router.post("/register/send-code")
async def register_send_code(
    body: RegisterSendCodeBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Проверить доступность email и стойкость пароля, отправить проверочный код."""
    from app.services import email_service, passwords, studio_users, verification_codes

    if not settings.accounts_enabled:
        raise HTTPException(status_code=410, detail="Учётные записи отключены")

    email = studio_users.normalize_email(body.email)
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Некорректный адрес электронной почты")

    existing = await studio_users.find_by_email(session, email)
    if existing is not None and existing.is_active:
        raise HTTPException(status_code=400, detail="Учётная запись с таким адресом уже зарегистрирована")

    try:
        passwords.assert_strong(body.password)
    except passwords.WeakPasswordError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        code = await verification_codes.issue_code(session, email, purpose="register")
    except verification_codes.RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    sent = await email_service.send_verification_code(email, code, purpose="register")
    await session.commit()

    if not sent and settings.smtp_configured:
        raise HTTPException(status_code=502, detail="Не удалось отправить письмо с кодом. Попробуйте позже.")

    return {
        "ok": True,
        "email": email,
        "message": "Проверочный код отправлен на почту",
    }


@router.post("/register/confirm")
async def register_confirm(
    body: RegisterConfirmBody,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Проверить проверочный код и завершить регистрацию аккаунта."""
    from app.services import studio_users, verification_codes
    from app.services.studio_auth import ROLE_MEMBER, identity_of, issue_token

    if not settings.accounts_enabled:
        raise HTTPException(status_code=410, detail="Учётные записи отключены")

    email = studio_users.normalize_email(body.email)

    try:
        await verification_codes.verify_code(session, email, body.code, purpose="register")
    except verification_codes.VerificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    existing = await studio_users.find_by_email(session, email)
    if existing is not None and existing.is_active:
        raise HTTPException(status_code=400, detail="Учётная запись с таким адресом уже зарегистрирована")

    try:
        user = await studio_users.create_user(
            session,
            email=email,
            password=body.password,
            role=ROLE_MEMBER,
            display_name=body.display_name,
        )
    except studio_users.UserError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await session.commit()

    token = issue_token(identity_of(user))
    _set_cookie(response, token)
    return {
        "ok": True,
        "token": token,
        "email": user.email,
        "role": user.role,
        "expires_in": max(1, int(settings.session_ttl_hours)) * 3600,
    }


@router.post("/reset-password/send-code")
async def reset_password_send_code(
    body: ResetSendCodeBody,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Отправить код сброса пароля.

    Если аккаунт не существует, намеренно не отдаём 404 во избежание сбора базы адресов.
    """
    from app.services import email_service, studio_users, verification_codes

    if not settings.accounts_enabled:
        raise HTTPException(status_code=410, detail="Учётные записи отключены")

    email = studio_users.normalize_email(body.email)
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Некорректный адрес электронной почты")

    user = await studio_users.find_by_email(session, email)
    if user is not None and user.is_active:
        try:
            code = await verification_codes.issue_code(session, email, purpose="reset_password")
            await email_service.send_verification_code(email, code, purpose="reset_password")
            await session.commit()
        except verification_codes.RateLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc

    return {
        "ok": True,
        "email": email,
        "message": "Если учётная запись существует, код отправлен на почту",
    }


@router.post("/reset-password/confirm")
async def reset_password_confirm(
    body: ResetConfirmBody,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Проверить код сброса и установить новый пароль."""
    from app.services import passwords, studio_users, verification_codes
    from app.services.studio_auth import identity_of, issue_token

    if not settings.accounts_enabled:
        raise HTTPException(status_code=410, detail="Учётные записи отключены")

    email = studio_users.normalize_email(body.email)

    try:
        passwords.assert_strong(body.new_password)
    except passwords.WeakPasswordError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        await verification_codes.verify_code(session, email, body.code, purpose="reset_password")
    except verification_codes.VerificationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        user = await studio_users.reset_user_password(session, email=email, new_password=body.new_password)
    except studio_users.UserError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await session.commit()

    token = issue_token(identity_of(user))
    _set_cookie(response, token)
    return {
        "ok": True,
        "token": token,
        "email": user.email,
        "role": user.role,
        "expires_in": max(1, int(settings.session_ttl_hours)) * 3600,
    }


@router.get("/google/start")
async def google_start(
    next_path: str = Query("/", alias="next", max_length=2048),
    intent: str = Query("login", max_length=16),
) -> RedirectResponse:
    """Увести браузер на согласие Google и запомнить, куда вернуть человека.

    `state` подписан и привязан к короткой HttpOnly-cookie: без неё чужой
    сайт не сможет подсунуть свой code в чужой браузер (login CSRF).
    """
    mode = intent if intent in {"login", "register"} else "login"
    if not settings.google_oauth_enabled:
        return _oauth_deny(mode, "google_unavailable")

    nonce = secrets.token_urlsafe(24)
    state = _sign_state(
        {
            "nonce": nonce,
            "next": _safe_next(next_path, "/"),
            "intent": mode,
            "iat": int(time.time()),
        }
    )
    query = urlencode(
        {
            "client_id": settings.google_oauth_client_id.strip(),
            "redirect_uri": settings.google_oauth_redirect,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "access_type": "online",
            "prompt": "select_account",
        }
    )
    response = RedirectResponse(f"{GOOGLE_AUTH_URL}?{query}", status_code=302)
    _oauth_state_cookie(response, nonce)
    return response


@router.get("/google/callback")
async def google_callback(
    request: Request,
    code: str = Query("", max_length=4096),
    state: str = Query("", max_length=4096),
    error: str = Query("", max_length=200),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Вернуть человека с Google: проверить state, обменять code, выдать сессию.

    Существующая учётка с подтверждённой Google почтой просто входит (роль и
    баланс сохраняются). Новый адрес заводит member-аккаунт со счётом и
    стартовыми кредитами — регистрация через Google в один шаг.
    """
    from sqlalchemy.exc import IntegrityError

    from app.models import _now
    from app.services import studio_users
    from app.services.studio_auth import identity_of, issue_token

    if not settings.google_oauth_enabled:
        return _oauth_deny("login", "google_unavailable")

    payload = _verify_state(state) if state else None
    intent = "register" if payload and payload.get("intent") == "register" else "login"
    if payload is None:
        LOGGER.warning("google oauth: state rejected")
        return _oauth_deny(intent, "google_state")
    cookie_nonce = request.cookies.get(GOOGLE_OAUTH_COOKIE, "")
    if not cookie_nonce or not hmac.compare_digest(cookie_nonce, str(payload.get("nonce") or "")):
        LOGGER.warning("google oauth: state cookie mismatch")
        return _oauth_deny(intent, "google_state")
    if error:
        LOGGER.info("google oauth: provider returned error=%s", error[:80])
        return _oauth_deny(intent, "google_denied" if error == "access_denied" else "google_failed")
    if not code:
        return _oauth_deny(intent, "google_failed")

    try:
        profile = await _google_profile_from_code(code)
    except GoogleOAuthError as exc:
        LOGGER.warning("google oauth: %s", exc.code)
        return _oauth_deny(intent, exc.code)

    email = studio_users.normalize_email(profile["email"])
    next_url = _safe_next(str(payload.get("next") or "/"), "/")
    try:
        existing = await studio_users.find_by_email(session, email)
        if existing is not None:
            if not existing.is_active:
                LOGGER.warning("google oauth: account is deactivated")
                return _oauth_deny(intent, "google_disabled")
            existing.last_login_at = _now()
            if not existing.email_verified:
                existing.email_verified = True
            user = existing
        else:
            try:
                user = await studio_users.create_external_user(
                    session,
                    email=email,
                    display_name=profile.get("name", ""),
                )
            except studio_users.UserError:
                # Адрес успели завести параллельным запросом — входим в него.
                await session.rollback()
                raced = await studio_users.find_by_email(session, email)
                if raced is None:
                    raise
                if not raced.is_active:
                    return _oauth_deny(intent, "google_disabled")
                raced.last_login_at = _now()
                user = raced
            else:
                user.last_login_at = _now()
        identity = identity_of(user)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raced = await studio_users.find_by_email(session, email)
        if raced is None:
            return _oauth_deny(intent, "google_failed")
        if not raced.is_active:
            return _oauth_deny(intent, "google_disabled")
        raced.last_login_at = _now()
        identity = identity_of(raced)
        await session.commit()
    except studio_users.UserError:
        await session.rollback()
        LOGGER.warning("google oauth: could not provision account")
        return _oauth_deny(intent, "google_failed")

    token = issue_token(identity)
    response = RedirectResponse(next_url, status_code=302)
    _set_cookie(response, token)
    response.delete_cookie(GOOGLE_OAUTH_COOKIE, path="/api/auth/google")
    return response


@router.get("/status")
async def auth_status() -> dict:
    """Какой режим входа действует. Единственная ручка до токена.

    Фронт обязан различать два состояния, и они не сводятся к «вошёл или нет»:
    вход по учётной записи и работа без личностей вовсе (режим владельца на
    одной машине). В первом случае надо показать форму, во втором — сразу всё.
    """
    return {
        "auth_required": settings.accounts_enabled,
        "accounts": settings.accounts_enabled,
        "sso": settings.accounts_enabled,
        "smtp_configured": settings.smtp_configured,
        "google_oauth": settings.google_oauth_enabled,
    }
