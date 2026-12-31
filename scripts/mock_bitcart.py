"""Локальный тестовый Bitcart для студии на 8765.

Не продукт: минимальный шлюз, который умеет ровно то, что читает
`app/services/crypto_payments.py` — создать счёт и отдать его статус.
Через MOCK_AUTO_CONFIRM_SECONDS (по умолчанию 20) счёт сам «оплачивается»
при первом чтении и один раз дёргает вебхук студии, чтобы проверить
зачисление целиком.

Авторизацию и store_id мок не проверяет: это не замена живому Bitcart,
а стенд для контура «счёт → статус → вебхук → зачисление». Изолированный
сквозной прогон на временной БД — `scripts/e2e_crypto_mock.py`.

Запуск:
    .venv\\Scripts\\python.exe scripts\\mock_bitcart.py   # 127.0.0.1:8899
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, Header, HTTPException

AUTO_CONFIRM = float(os.environ.get("MOCK_AUTO_CONFIRM_SECONDS", "20"))
app = FastAPI(title="mock-bitcart")

INVOICES: dict[str, dict[str, Any]] = {}
_NOTIFIED: set[str] = set()


def _methods(price: float) -> list[dict[str, Any]]:
    return [
        {
            "currency": "USDT",
            "amount": f"{price + 0.02:.2f}",
            "payment_address": "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t",
            "payment_url": f"tron:TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t?amount={price + 0.02:.2f}",
            "wallet": {"network": "tron"},
            "required_confirmations": 1,
        },
        {
            "currency": "BTC",
            "amount": f"{price / 60000:.6f}",
            "payment_address": "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq",
            "payment_url": f"bitcoin:bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq?amount={price / 60000:.6f}",
            "wallet": {"network": "bitcoin"},
            "required_confirmations": 1,
        },
        {
            "currency": "USDT",
            "amount": f"{price + 0.01:.2f}",
            "payment_address": "0x742d35Cc6634C0532925a3b844Bc454e4438f44e",
            "payment_url": f"ethereum:0x742d35Cc6634C0532925a3b844Bc454e4438f44e?amount={price + 0.01:.2f}",
            "wallet": {"network": "ethereum"},
            "required_confirmations": 1,
        },
    ]


def _notify(url: str, invoice_id: str) -> None:
    """Дёрнуть вебхук студии один раз. URL содержит секрет — его НЕ печатаем."""
    prefix = invoice_id[:8]

    def run() -> None:
        try:
            res = httpx.post(url, json={"id": invoice_id, "status": "complete"}, timeout=5)
            print(f"mock-bitcart: webhook invoice={prefix} status={res.status_code}", flush=True)
        except Exception:
            # Текст исключения httpx может содержать URL с секретом — только факт.
            print(f"mock-bitcart: webhook invoice={prefix} failed", flush=True)

    threading.Thread(target=run, daemon=True).start()


def _refresh(invoice: dict[str, Any]) -> dict[str, Any]:
    if invoice["status"] != "pending":
        return invoice
    if time.time() - invoice["_created"] < AUTO_CONFIRM:
        return invoice
    invoice["status"] = "complete"
    invoice["effective_price"] = invoice["price"]
    invoice["paid_price"] = invoice["price"]
    invoice["paid_currency"] = "USDT"
    invoice["tx_hashes"] = [uuid.uuid4().hex]
    if invoice.get("_notification") and invoice["id"] not in _NOTIFIED:
        _NOTIFIED.add(invoice["id"])
        _notify(invoice["_notification"], invoice["id"])
    return invoice


def _public(invoice: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in invoice.items() if not k.startswith("_")}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/invoices")
def create_invoice(payload: dict[str, Any], authorization: str | None = Header(default=None)) -> dict[str, Any]:
    price = float(payload.get("price") or 0)
    if price <= 0:
        raise HTTPException(status_code=400, detail="price required")
    invoice = {
        "id": str(uuid.uuid4()),
        "status": "pending",
        "price": f"{price:.2f}",
        "currency": "USD",
        "store_id": payload.get("store_id", ""),
        "order_id": payload.get("order_id", ""),
        "expiration_seconds": int(payload.get("expiration") or 30) * 60,
        "payments": _methods(price),
        "_created": time.time(),
        "_notification": payload.get("notification_url") or "",
    }
    INVOICES[invoice["id"]] = invoice
    return _public(_refresh(invoice))


@app.get("/api/invoices/{invoice_id}")
def get_invoice(invoice_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    invoice = INVOICES.get(invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="not found")
    return _public(_refresh(invoice))


if __name__ == "__main__":
    port = int(os.environ.get("MOCK_PORT", "8899"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
