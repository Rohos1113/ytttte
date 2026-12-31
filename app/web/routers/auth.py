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
попытка занимает ядро и 64 МиБ. Поэтому счётчик неудач по адресу (email), и
после порога — отказ без единого хеширования. Второй, более высокий порог —
по IP клиента: он ловит перебор по разным адресам и ограничивает ущерб от
ротации email. Оба словаря живут в памяти процесса, чистятся по TTL и имеют
жёсткий предел размера.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.access_guard import is_loopback_host
from app.settings import settings
from app.web.deps import get_session
from app.web.identity import COOKIE_NAME

router = APIRouter(prefix="/auth", tags=["auth"])

#: Сколько неудач подряд по одному адресу до временной блокировки.
MAX_ATTEMPTS = 8

#: Насколько блокируется адрес после порога, секунды.
LOCKOUT_SEC = 300

#: Порог неудач по IP клиента за окно блокировки. Выше порога по email: один
#: человек может ошибиться паролем и не должен запирать весь офис/адрес, но
#: распределённый перебор по разным email с одного IP упирается в этот предел.
MAX_IP_ATTEMPTS = 40

#: Насколько блокируется IP после его порога, секунды.
IP_LOCKOUT_SEC = 300

#: Пределы словарей в памяти процесса: защита от раздувания перебором разных
#: email/IP. Сверх предела сначала выбрасываются протухшие записи, затем самые
#: старые — счётчик не должен расти бесконечно.
MAX_TRACKED_EMAILS = 4096
MAX_TRACKED_IPS = 2048

#: Через сколько секунд запись без новых неудач считается протухшей.
_ENTRY_TTL_SEC = max(LOCKOUT_SEC, IP_LOCKOUT_SEC) * 2

#: Неудачи по адресу: (число, время последней). В памяти процесса намеренно —
#: это защита от потока попыток, а не учёт. Перезапуск сбрасывает счётчик, и
#: это приемлемо: перезапускать сервер на каждой восьмой попытке дороже, чем
#: подобрать пароль. Настоящая граница — стойкость самого пароля.
_FAILURES: dict[str, tuple[int, float]] = {}

#: Неудачи по IP клиента: (число, время последней). Отдельно от email, чтобы
#: не менять форму `_FAILURES`, на которую опираются тесты и разбор инцидентов.
_IP_FAILURES: dict[str, tuple[int, float]] = {}


def _client_ip(request: Request) -> str:
    """IP клиента для счётчика.

    Напрямую из `request.client`. Если запрос пришёл через локальный обратный
    прокси (peer — loopback), берём ПОСЛЕДНИЙ хоп `X-Forwarded-For`: его
    дописывает сам прокси, а присланный клиентом левый адрес остаётся в
    начале списка. Без прокси заголовок не доверяем — иначе лимит обходится
    подделкой. В owner-режиме guard и так отклоняет запросы с forward-заголовками.
    """
    peer = request.client.host if request.client else ""
    candidate = peer
    if is_loopback_host(peer):
        forwarded = request.headers.get("x-forwarded-for") or ""
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops:
            candidate = hops[-1]
    candidate = candidate.strip()[:64]
    return candidate or "unknown"


def _prune_table(table: dict[str, tuple[int, float]], now: float, cap: int) -> None:
    cutoff = now - _ENTRY_TTL_SEC
    for key in [k for k, (_, last) in table.items() if last < cutoff]:
        table.pop(key, None)
    overflow = len(table) - cap
    if overflow > 0:
        for key, _ in sorted(table.items(), key=lambda item: item[1][1])[:overflow]:
            table.pop(key, None)


def _prune(now: float) -> None:
    _prune_table(_FAILURES, now, MAX_TRACKED_EMAILS)
    _prune_table(_IP_FAILURES, now, MAX_TRACKED_IPS)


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


def _ip_locked(ip: str) -> int:
    """Сколько секунд ещё блокирован IP клиента. Ноль — не блокирован."""
    count, last = _IP_FAILURES.get(ip, (0, 0.0))
    if count < MAX_IP_ATTEMPTS:
        return 0
    left = int(IP_LOCKOUT_SEC - (time.time() - last))
    if left <= 0:
        _IP_FAILURES.pop(ip, None)
        return 0
    return left


def _bump(table: dict[str, tuple[int, float]], key: str, cap: int, now: float) -> None:
    count = table.get(key, (0, 0.0))[0]
    table[key] = (count + 1, now)
    if len(table) > cap:
        _prune_table(table, now, cap)


def _note_failure(email: str, ip: str) -> None:
    now = time.time()
    _bump(_FAILURES, email, MAX_TRACKED_EMAILS, now)
    _bump(_IP_FAILURES, ip, MAX_TRACKED_IPS, now)


def _note_success(email: str, ip: str) -> None:
    # Успех снимает счётчик email и обнуляет счётчик IP: человек доказал, что
    # он не перебирает пароль. Ошибки с других email на том же IP до этого
    # момента остаются в _IP_FAILURES и учитываются.
    _FAILURES.pop(email, None)
    _IP_FAILURES.pop(ip, None)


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


@router.post("/login")
async def login(
    body: LoginBody,
    request: Request,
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
    ip = _client_ip(request)
    _prune(time.time())
    left = _locked(email)
    if not left:
        left = _ip_locked(ip)
    if left:
        raise HTTPException(
            status_code=429,
            detail=f"слишком много неудачных попыток, подождите {left} с",
            headers={"Retry-After": str(left)},
        )

    try:
        result = await studio_users.authenticate(session, email=email, password=body.password)
    except studio_users.UserError as exc:
        _note_failure(email, ip)
        # 401 и один общий текст: различать «нет адреса» и «не тот пароль»
        # значит превратить форму входа в справочник заведённых аккаунтов.
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    _note_success(email, ip)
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


#: В режиме учётных записей почта обязана быть настроена: иначе «код отправлен» —
#: ложь, и пользователь ждёт письмо, которого не будет.
EMAIL_NOT_CONFIGURED_DETAIL = (
    "Отправка писем не настроена: не задан RESEND_API_KEY или SMTP_HOST/SMTP_USER"
)

#: Транспорт настроен, но письмо не ушло.
EMAIL_SEND_FAILED_DETAIL = "Не удалось отправить письмо с кодом. Попробуйте позже."


def _require_email_transport() -> None:
    """Отказать явно, если реальный транспорт писем не настроен."""
    if not settings.email_configured:
        raise HTTPException(status_code=503, detail=EMAIL_NOT_CONFIGURED_DETAIL)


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

    _require_email_transport()

    try:
        code = await verification_codes.issue_code(session, email, purpose="register")
    except verification_codes.RateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    sent = await email_service.send_verification_code(email, code, purpose="register")
    if not sent:
        # Письмо не ушло: код не считается выданным. Откат снимает и запись,
        # и рейт-лимит, чтобы пользователь мог повторить попытку сразу.
        await session.rollback()
        raise HTTPException(status_code=502, detail=EMAIL_SEND_FAILED_DETAIL)

    await session.commit()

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

    # Проверяем транспорт до поиска учётки: без почты ответ «код отправлен»
    # был бы ложью для любого адреса, а не только для существующего.
    _require_email_transport()

    user = await studio_users.find_by_email(session, email)
    if user is not None and user.is_active:
        try:
            code = await verification_codes.issue_code(session, email, purpose="reset_password")
        except verification_codes.RateLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc

        sent = await email_service.send_verification_code(email, code, purpose="reset_password")
        if not sent:
            # Не доставлено — не считаем код выданным и не даём ложный успех.
            await session.rollback()
            raise HTTPException(status_code=502, detail=EMAIL_SEND_FAILED_DETAIL)

        await session.commit()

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
        # Общий признак «письма можно отправлять»: Resend или SMTP.
        "email_configured": settings.email_configured,
        # Оставлено для совместимости: старые клиенты спрашивали только SMTP.
        "smtp_configured": settings.smtp_configured,
    }
