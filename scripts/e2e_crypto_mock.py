"""Изолированный E2E крипто-пополнения на моке Bitcart (без живой БД).

Запуск из корня репозитория:

    .venv\\Scripts\\python.exe scripts\\e2e_crypto_mock.py
    .venv\\Scripts\\python.exe scripts\\e2e_crypto_mock.py --run-dir D:\\tmp\\e2e

Что делает:

1. создаёт временный каталог (SQLite, DATA_DIR, LOGS_DIR); живая `data/state.db`
   и `.env` не изменяются;
2. поднимает `scripts/mock_bitcart.py` отдельным процессом на 127.0.0.1:8898
   (не 8899: этот порт может занимать живой мок из `.env`; при занятом порте скрипт откажется;
   `MOCK_AUTO_CONFIRM_SECONDS=3` — счёт «оплачивается» при первом чтении);
3. поднимает минимальное приложение на 127.0.0.1:8791: настоящие
   `IdentityMiddleware`, роутер `crypto_payments`, миграции до head и
   `crypto_sync_loop`. Остальные подсистемы студии (воркер, флот, промты)
   намеренно не поднимаются — проверяется только денежный контур;
4. POST `/api/billing/topup/crypto` на $5 → счёт и методы оплаты;
5. ждёт `credited` (поллинг раз в 2 с; после 30 с поллинг сам идёт в шлюз);
6. проверяет SQLite: `credited`, 500 кредитов, ровно одна проводка, баланс 500;
7. шлёт вебхук повторно (идемпотентность) и с неверным секретом (404) и
   убеждается, что вторая проводка не появилась;
8. проверяет историю `/api/billing/topup/crypto` и что мок реально доставил
   вебхук со статусом 200;
9. гасит процессы, пишет `result.json` (без секретов) и печатает итог.

Секреты (webhook secret, Bitcart token) генерируются на прогон, живут только в
переменных окружения дочерних процессов и не печатаются и не пишутся в файлы.
Access-лог стенда выключен: путь вебхука содержит секрет.

Режим `--serve` — внутренний: дочерний процесс стенда, не запускать руками.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OWNER_TENANT = "00000000-0000-0000-0000-000000000001"
AMOUNT_USD = "5.00"
EXPECTED_USD_MICRO = 5_000_000
EXPECTED_CREDITS_MICRO = 500_000_000
EXPECTED_CREDITS = "500"


# ── общие утилиты ────────────────────────────────────────────────────────────


def _norm_uuid(value: Any) -> str | None:
    """UUID в каноническом виде. SQLite хранит Uuid по-разному — не полагаемся."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("ascii", "ignore")
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return None


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _tail(path: Path, lines: int = 40) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(text.splitlines()[-lines:])


def _wait_http(url: str, timeout: float, proc: subprocess.Popen[Any] | None = None) -> bool:
    import httpx

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with httpx.Client(timeout=2.0, trust_env=False) as client:
                if client.get(url).status_code == 200:
                    return True
        except Exception:  # noqa: BLE001 — сервер ещё стартует
            pass
        time.sleep(0.4)
    return False


# ── дочерний стенд: минимальное приложение с настоящим крипто-контуром ──────


def _serve() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    import asyncio
    from contextlib import asynccontextmanager, suppress

    import uvicorn
    from fastapi import FastAPI

    from app.db_migrations import upgrade_to_head
    from app.services.crypto_payments import crypto_sync_loop
    from app.settings import settings
    from app.web.identity import IdentityMiddleware
    from app.web.routers import crypto_payments

    # Проверяем, что окружение изолировано, а не подхватило живой `.env`.
    expected_sqlite = Path(os.environ["SQLITE_PATH"]).resolve()
    if settings.sqlite_path.resolve() != expected_sqlite:
        print(
            f"E2E: SQLITE_PATH не применился: {settings.sqlite_path} != {expected_sqlite}",
            file=sys.stderr,
        )
        return 2
    if settings.accounts_enabled:
        print("E2E: неожиданный режим учётных записей — ожидался режим владельца", file=sys.stderr)
        return 2
    if not settings.crypto_topup_enabled:
        print("E2E: CRYPTO_TOPUP_ENABLED не применился", file=sys.stderr)
        return 2
    expected_public = os.environ["STUDIO_PUBLIC_URL"].rstrip("/")
    if settings.studio_public_base != expected_public:
        print("E2E: STUDIO_PUBLIC_URL не применился", file=sys.stderr)
        return 2
    if settings.crypto_webhook_secret != os.environ["CRYPTO_WEBHOOK_SECRET"]:
        print("E2E: CRYPTO_WEBHOOK_SECRET не применился", file=sys.stderr)
        return 2
    if settings.bitcart_url.strip() != os.environ["BITCART_URL"].strip():
        print("E2E: BITCART_URL не применился", file=sys.stderr)
        return 2

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await upgrade_to_head()
        task = asyncio.create_task(crypto_sync_loop(), name="e2e-crypto-sync")
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task

    app = FastAPI(lifespan=lifespan, docs_url=None, openapi_url=None, redoc_url=None)
    app.add_middleware(IdentityMiddleware)
    app.include_router(crypto_payments.router, prefix="/api")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "mode": "e2e-crypto"}

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(settings.web_port),
        log_level="warning",
        access_log=False,
    )
    return 0


# ── чтение временной БД (только чтение) ─────────────────────────────────────


def _db_state(db_path: Path, invoice_id: str) -> dict[str, Any]:
    """Снимок трёх таблиц, относящихся к платежу. Соединение read-only."""
    con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        invoices = [dict(row) for row in con.execute("select * from crypto_invoices").fetchall()]
        entries = [dict(row) for row in con.execute("select * from credit_entries").fetchall()]
        accounts = [dict(row) for row in con.execute("select * from credit_accounts").fetchall()]
    finally:
        con.close()

    wanted = _norm_uuid(invoice_id)
    invoice = next((row for row in invoices if _norm_uuid(row.get("id")) == wanted), None)
    if invoice is None:
        raise AssertionError(f"в crypto_invoices нет счёта {invoice_id}")

    topups = []
    for row in entries:
        if row.get("kind") != "topup" or row.get("ref_table") != "crypto_invoices":
            continue
        refs = row.get("ref_ids")
        if isinstance(refs, str):
            refs = json.loads(refs or "[]")
        refs = [r for r in (refs or []) if _norm_uuid(r) is not None]
        topups.append({"row": row, "refs": [_norm_uuid(r) for r in refs]})

    account = next(
        (row for row in accounts if _norm_uuid(row.get("tenant_id")) == OWNER_TENANT),
        None,
    )
    return {
        "invoice_count": len(invoices),
        "invoices": invoices,
        "invoice": invoice,
        "topup_count": len(topups),
        "topups": topups,
        "accounts_count": len(accounts),
        "account": account,
        "entries_count": len(entries),
    }


def _check_state(state: dict[str, Any], invoice_id: str, secret: str, token: str) -> dict[str, Any]:
    """Проверить деньги, проводку, баланс и отсутствие секретов в raw."""
    invoice = state["invoice"]
    assert state["invoice_count"] == 1, f"счетов в temp-БД: {state['invoice_count']}, ожидался 1"
    assert invoice["status"] == "credited", f"статус счёта: {invoice['status']!r}"
    assert invoice["invoice_status"] == "complete", f"статус шлюза: {invoice['invoice_status']!r}"
    assert invoice["amount_usd_micro"] == EXPECTED_USD_MICRO, invoice["amount_usd_micro"]
    assert invoice["credits_micro"] == EXPECTED_CREDITS_MICRO, invoice["credits_micro"]
    assert not invoice.get("last_error"), f"last_error: {invoice.get('last_error')!r}"
    assert _norm_uuid(invoice["tenant_id"]) == OWNER_TENANT, invoice["tenant_id"]
    assert invoice.get("external_id"), "у счёта нет external_id"
    assert invoice.get("credited_entry_id"), "у счёта нет credited_entry_id"
    assert invoice.get("settled_at"), "у счёта нет settled_at"

    tx_hashes = invoice.get("tx_hashes")
    if isinstance(tx_hashes, str):
        tx_hashes = json.loads(tx_hashes or "[]")
    assert tx_hashes, "tx_hashes пуст — оплата не похожа на подтверждённую"

    raw = invoice.get("raw")
    raw_text = raw if isinstance(raw, str) else json.dumps(raw or {}, ensure_ascii=False)
    assert "notification_url" not in raw_text, "notification_url (секрет вебхука) сохранён в raw"
    assert secret not in raw_text, "секрет вебхука найден в raw"
    assert token not in raw_text, "токен Bitcart найден в raw"

    methods = invoice.get("methods")
    if isinstance(methods, str):
        methods = json.loads(methods or "[]")
    pairs = {(str(m.get("asset", "")).lower(), str(m.get("network", "")).lower()) for m in methods}
    assert ("usdt", "tron") in pairs, f"нет USDT-TRON в методах: {pairs}"
    assert ("btc", "bitcoin") in pairs, f"нет BTC в методах: {pairs}"
    assert ("usdt", "ethereum") in pairs, f"нет USDT-ERC20 в методах: {pairs}"

    assert state["topup_count"] == 1, f"topup-проводок: {state['topup_count']}, ожидалась 1"
    assert state["entries_count"] == 1, f"всего проводок: {state['entries_count']}, ожидалась 1"
    topup = state["topups"][0]
    entry = topup["row"]
    assert _norm_uuid(invoice_id) in topup["refs"], f"проводка не ссылается на счёт: {topup['refs']}"
    assert entry["delta_micro"] == EXPECTED_CREDITS_MICRO, entry["delta_micro"]
    assert entry["tenant_id"] is not None and _norm_uuid(entry["tenant_id"]) == OWNER_TENANT
    assert _norm_uuid(entry["id"]) == _norm_uuid(invoice["credited_entry_id"]), (
        "credited_entry_id не совпадает с id проводки"
    )

    account = state["account"]
    assert state["accounts_count"] == 1, f"счетов кассы: {state['accounts_count']}, ожидался 1"
    assert account is not None, "нет credit_accounts для системного арендатора"
    assert account["balance_micro"] == EXPECTED_CREDITS_MICRO, account["balance_micro"]

    return {
        "invoice_id": _norm_uuid(invoice["id"]),
        "external_id": str(invoice["external_id"]),
        "status": invoice["status"],
        "invoice_status": invoice["invoice_status"],
        "amount_usd_micro": invoice["amount_usd_micro"],
        "credits_micro": invoice["credits_micro"],
        "credits": EXPECTED_CREDITS,
        "tx_hashes": tx_hashes,
        "credited_entry_id": _norm_uuid(invoice["credited_entry_id"]),
        "entry_count": state["topup_count"],
        "entries_total": state["entries_count"],
        "entry_delta_micro": entry["delta_micro"],
        "balance_micro": account["balance_micro"],
        "methods": [
            {
                "asset": m.get("asset"),
                "network": m.get("network"),
                "label": m.get("label"),
                "amount": m.get("amount"),
                "address_present": bool(m.get("address")),
                "uri_present": bool(m.get("uri")),
            }
            for m in methods
        ],
    }


# ── остановка процессов ──────────────────────────────────────────────────────


def _stop(proc: subprocess.Popen[Any] | None, name: str) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            print(f"E2E: процесс {name} не завершился", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"E2E: ошибка остановки {name}: {exc}", file=sys.stderr)


# ── основной сценарий ───────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Изолированный E2E крипто-пополнения на моке Bitcart")
    parser.add_argument("--run-dir", default="", help="каталог прогона (по умолчанию — temp)")
    parser.add_argument("--studio-port", type=int, default=8791, help="порт стенда студии")
    parser.add_argument("--mock-port", type=int, default=8898, help="порт мока Bitcart (temp, не 8899)")
    parser.add_argument("--auto-confirm", type=float, default=3.0, help="через сколько секунд мок «оплатит» счёт")
    parser.add_argument("--timeout", type=float, default=150.0, help="ожидание credited, секунд")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    if args.studio_port == args.mock_port:
        print("E2E: порты студии и мока должны различаться", file=sys.stderr)
        return 2
    for port, name in ((args.studio_port, "стенда"), (args.mock_port, "мока")):
        if _port_in_use(port):
            print(
                f"E2E: порт {port} ({name}) уже занят — остановите процесс или выберите другой порт",
                file=sys.stderr,
            )
            return 2

    run_dir = (
        Path(args.run_dir).resolve()
        if args.run_dir
        else Path(tempfile.mkdtemp(prefix="vp-crypto-e2e-"))
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    db_path = run_dir / "state.db"
    live_data = (ROOT / "data").resolve()
    if db_path == live_data / "state.db" or live_data in db_path.parents:
        print("E2E: отказ работать внутри живого data/ — выберите другой --run-dir", file=sys.stderr)
        return 2
    if db_path.exists():
        print(f"E2E: {db_path} уже существует — выберите пустой --run-dir", file=sys.stderr)
        return 2

    secret = secrets.token_urlsafe(24)
    token = secrets.token_urlsafe(24)
    studio_port = args.studio_port
    mock_port = args.mock_port
    public_url = f"http://127.0.0.1:{studio_port}"

    env = os.environ.copy()
    env.update(
        {
            "PYTHONPATH": str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""),
            "PYTHONUNBUFFERED": "1",
            "SQLITE_PATH": str(db_path),
            "DATA_DIR": str(run_dir / "data"),
            "LOGS_DIR": str(run_dir / "logs"),
            # Пробел, а не пусто: env_ignore_empty не даст `.env` подменить значения
            # (поле strip() → пусто → SQLite / режим владельца).
            "DATABASE_URL": " ",
            "STUDIO_SESSION_SECRET": " ",
            "ALLOW_UNISOLATED_TENANTS": "false",
            "WEB_HOST": "127.0.0.1",
            "WEB_PORT": str(studio_port),
            "STUDIO_PUBLIC_URL": public_url,
            "BITCART_URL": f"http://127.0.0.1:{mock_port}",
            "BITCART_STORE_ID": "mock-store",
            "BITCART_TOKEN": token,
            "CRYPTO_WEBHOOK_SECRET": secret,
            "CRYPTO_TOPUP_ENABLED": "true",
            "CRYPTO_TOPUP_MIN_USD": "5",
            "CRYPTO_TOPUP_MAX_USD": "500",
            "CRYPTO_TOPUP_EXPIRATION_MIN": "30",
            "CRYPTO_TOPUP_MAX_OPEN": "10",
            "CRYPTO_BITCART_TIMEOUT_S": "10",
            "CREDIT_USD_RATE": "0.01",
        }
    )
    mock_env = {
        **env,
        "MOCK_AUTO_CONFIRM_SECONDS": str(args.auto_confirm),
        "MOCK_PORT": str(mock_port),
    }

    mock_log_path = run_dir / "mock.log"
    studio_log_path = run_dir / "studio.log"
    mock_log = open(mock_log_path, "w", encoding="utf-8")  # noqa: SIM115
    studio_log = open(studio_log_path, "w", encoding="utf-8")  # noqa: SIM115
    mock_proc: subprocess.Popen[Any] | None = None
    studio_proc: subprocess.Popen[Any] | None = None
    result: dict[str, Any] = {}
    failure: str | None = None

    try:
        mock_proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "mock_bitcart.py")],
            cwd=str(ROOT),
            env=mock_env,
            stdout=mock_log,
            stderr=subprocess.STDOUT,
        )
        if not _wait_http(f"http://127.0.0.1:{mock_port}/health", 20.0, mock_proc):
            raise RuntimeError(f"мок Bitcart не поднялся:\n{_tail(mock_log_path)}")

        studio_proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--serve"],
            cwd=str(ROOT),
            env=env,
            stdout=studio_log,
            stderr=subprocess.STDOUT,
        )
        if not _wait_http(f"{public_url}/health", max(60.0, args.timeout), studio_proc):
            raise RuntimeError(f"стенд студии не поднялся:\n{_tail(studio_log_path)}")

        import httpx

        base = public_url
        with httpx.Client(timeout=30.0, trust_env=False) as client:
            # 1. Счёт на $5.
            created = client.post(
                f"{base}/api/billing/topup/crypto", json={"amount_usd": AMOUNT_USD}
            )
            if created.status_code != 200:
                raise RuntimeError(
                    f"POST /api/billing/topup/crypto → {created.status_code}: {created.text[:500]}"
                )
            invoice = created.json()["invoice"]
            invoice_id = invoice["id"]
            if invoice.get("credits") != EXPECTED_CREDITS:
                raise RuntimeError(f"в ответе на создание credits={invoice.get('credits')!r}")
            if invoice.get("status") != "new":
                raise RuntimeError(f"новый счёт должен быть new, а не {invoice.get('status')!r}")
            if len(invoice.get("methods") or []) < 3:
                raise RuntimeError(f"методов оплаты меньше трёх: {invoice.get('methods')}")
            print(f"E2E: счёт {invoice_id[:8]}… открыт на ${AMOUNT_USD} → {EXPECTED_CREDITS} кр.")

            # 2. Ждём credited. До 30 с поллинг читает БД; после — сам идёт в шлюз,
            #    шлюз «оплачивает» счёт и шлёт вебхук.
            started = time.monotonic()
            deadline = started + args.timeout
            polls = 0
            last_status = ""
            last_stale = None
            while time.monotonic() < deadline:
                polls += 1
                got = client.get(f"{base}/api/billing/topup/crypto/{invoice_id}")
                if got.status_code != 200:
                    raise RuntimeError(
                        f"GET /api/billing/topup/crypto/{{id}} → {got.status_code}: {got.text[:500]}"
                    )
                current = got.json()["invoice"]
                status_now = str(current.get("status", ""))
                stale_now = bool(current.get("stale"))
                if status_now != last_status or stale_now != last_stale:
                    print(
                        f"E2E: статус={status_now} stale={stale_now} "
                        f"(t={time.monotonic() - started:.1f} c)"
                    )
                    last_status, last_stale = status_now, stale_now
                if status_now == "credited":
                    break
                time.sleep(2.0)
            else:
                raise RuntimeError(
                    f"не дождались credited за {args.timeout:.0f} с; последний статус: {last_status!r}"
                )
            credit_elapsed = time.monotonic() - started
            if current.get("credited_credits") != EXPECTED_CREDITS:
                raise RuntimeError(
                    f"credited_credits={current.get('credited_credits')!r}, ожидалось {EXPECTED_CREDITS}"
                )

            # 3. Снимок БД: деньги, одна проводка, баланс, raw без секретов.
            state1 = _db_state(db_path, invoice_id)
            summary = _check_state(state1, invoice_id, secret, token)
            external_id = summary["external_id"]
            print(
                "E2E: БД: status=credited, "
                f"credits_micro={summary['credits_micro']}, topup-проводок={summary['entry_count']}, "
                f"баланс_micro={summary['balance_micro']}"
            )

            # 4. Мок обязан был сам доставить вебхук и получить 200.
            auto_webhook_line = ""
            wait_line = time.monotonic() + 8.0
            marker = f"webhook invoice={external_id[:8]}"
            while time.monotonic() < wait_line:
                text = mock_log_path.read_text(encoding="utf-8", errors="replace")
                found = next((line for line in text.splitlines() if marker in line), "")
                if found:
                    auto_webhook_line = found.strip()
                    break
                time.sleep(0.3)
            if not auto_webhook_line:
                raise RuntimeError(
                    f"мок не залогировал доставку вебхука ({marker}):\n{_tail(mock_log_path)}"
                )
            if "status=200" not in auto_webhook_line:
                raise RuntimeError(f"вебхук мока получил не 200: {auto_webhook_line}")
            print(f"E2E: авто-вебхук мока: {auto_webhook_line}")

            # 5. Повторный вебхук (идемпотентность) и неверный секрет.
            duplicate_statuses = []
            for _ in range(2):
                again = client.post(
                    f"{base}/api/crypto/webhook/{secret}",
                    json={"id": external_id, "status": "complete"},
                )
                duplicate_statuses.append(again.status_code)
            if duplicate_statuses != [200, 200]:
                raise RuntimeError(f"повторный вебхук: {duplicate_statuses}, ожидалось [200, 200]")
            wrong = client.post(
                f"{base}/api/crypto/webhook/wrong-secret-e2e",
                json={"id": external_id, "status": "complete"},
            )
            if wrong.status_code != 404:
                raise RuntimeError(f"вебхук с неверным секретом → {wrong.status_code}, ожидалось 404")
            time.sleep(2.0)

            state2 = _db_state(db_path, invoice_id)
            _check_state(state2, invoice_id, secret, token)
            unchanged = (
                state2["topup_count"] == 1
                and state2["entries_count"] == 1
                and state2["account"]["balance_micro"] == EXPECTED_CREDITS_MICRO
                and state2["invoice"]["status"] == "credited"
            )
            if not unchanged:
                raise RuntimeError("после повторных вебхуков состояние БД изменилось")
            print("E2E: повторные вебхуки → 200, 200; неверный секрет → 404; проводка всё ещё одна")

            # 6. История своих счетов.
            history_res = client.get(f"{base}/api/billing/topup/crypto")
            if history_res.status_code != 200:
                raise RuntimeError(f"GET истории → {history_res.status_code}: {history_res.text[:500]}")
            history = history_res.json().get("invoices") or []
            if len(history) != 1:
                raise RuntimeError(f"в истории {len(history)} счетов, ожидался 1")
            h0 = history[0]
            if h0.get("status") != "credited" or h0.get("credited_credits") != EXPECTED_CREDITS:
                raise RuntimeError(
                    f"история: status={h0.get('status')!r}, credited_credits={h0.get('credited_credits')!r}"
                )
            if not h0.get("settled_at"):
                raise RuntimeError("история: settled_at пуст")

            result = {
                "ok": True,
                "run_dir": str(run_dir),
                "db": str(db_path),
                "studio_port": studio_port,
                "mock_port": mock_port,
                "amount_usd": AMOUNT_USD,
                "poll_interval_s": 2.0,
                "polls": polls,
                "credited_after_s": round(credit_elapsed, 2),
                **summary,
                "duplicate_webhooks": {"sent": 2, "statuses": duplicate_statuses},
                "wrong_secret_status": wrong.status_code,
                "state_after_duplicate_unchanged": unchanged,
                "mock_auto_webhook": auto_webhook_line,
                "history": {
                    "count": len(history),
                    "status": h0.get("status"),
                    "credited_credits": h0.get("credited_credits"),
                    "settled_at_present": bool(h0.get("settled_at")),
                },
                "logs": {"studio": str(studio_log_path), "mock": str(mock_log_path)},
            }
    except Exception as exc:  # noqa: BLE001 — отчёт должен быть всегда
        failure = f"{type(exc).__name__}: {exc}"
    finally:
        _stop(studio_proc, "стенда")
        _stop(mock_proc, "мока")
        mock_log.close()
        studio_log.close()

    if failure is not None:
        print(f"E2E: ПРОВАЛ — {failure}", file=sys.stderr)
        print("--- studio.log (хвост) ---", file=sys.stderr)
        print(_tail(studio_log_path), file=sys.stderr)
        print("--- mock.log (хвост) ---", file=sys.stderr)
        print(_tail(mock_log_path), file=sys.stderr)
        (run_dir / "failure.txt").write_text(failure + "\n", encoding="utf-8")
        return 1

    # 7. Секреты не должны оказаться ни в логах, ни в результате.
    studio_text = studio_log_path.read_text(encoding="utf-8", errors="replace")
    mock_text = mock_log_path.read_text(encoding="utf-8", errors="replace")
    leaks = []
    if secret in studio_text:
        leaks.append("webhook secret в studio.log")
    if secret in mock_text:
        leaks.append("webhook secret в mock.log")
    if token in studio_text or token in mock_text:
        leaks.append("Bitcart token в логах")
    result_text = json.dumps(result, ensure_ascii=False, indent=2)
    if secret in result_text or token in result_text:
        leaks.append("секрет в result.json")
    if leaks:
        print(f"E2E: ПРОВАЛ — утечка: {', '.join(leaks)}", file=sys.stderr)
        return 1

    result["secret_leaks"] = []
    result_path = run_dir / "result.json"
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("E2E: УСПЕХ")
    print(result_text)
    print(f"E2E: evidence: {run_dir}")
    return 0


if __name__ == "__main__":
    if "--serve" in sys.argv[1:]:
        raise SystemExit(_serve())
    raise SystemExit(main())
