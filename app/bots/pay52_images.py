"""Картинки через 52pay (OpenAI-совместимый /images/generations).

Зачем: outsee.io с этой машины не отвечает (TLS handshake timeout в любом
плече, напрямую и через socks), а ключ 52pay на GPT Image 2 работает.
Модели `gpt-image-2` / `gpt-image-2-vip` уходят сюда, если задан
`PAY52_GPT_IMAGE_KEY` (см. app/services/media_route.py).

Ответ шлюза приходит с `b64_json`; есть ветка на `url`. Живая проверка
2026-11-16: POST /v1/images/generations model=gpt-image-2 → 200 за ~53 с.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import time
import uuid
from datetime import UTC, datetime
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
from loguru import logger

from app.bots.outsee import GenerationResult
from app.settings import settings


class ResponseContractMismatchError(RuntimeError):
    """The provider ignored an explicit model/quality/size selection."""

    abort_location_run = True


_GENERATE_PATH = "/images/generations"
_EDIT_PATH = "/images/edits"

# Legacy non-GPT adapter sizes; GPT Image uses explicit WIDTHxHEIGHT below.
_SIZES = ("1024x1024", "1536x1024", "1024x1536")

#: Seedream на 52pay: свой ключ (``PAY52_SEEDREAM_KEY``), тот же
#: OpenAI-совместимый ``/images/generations``, но id модели другой — шлюз
#: отдаёт семейство ``doubao-seedream-*``. Живая проверка 2026-11-20:
#: ``doubao-seedream-5.0-flash``, размеры 1024x1024 и 1024x1536 → 200.
_SEEDREAM_API_MODELS: dict[str, str] = {
    "seedream-5-pro": "doubao-seedream-5.0-pro",
    "seedream-5-lite": "doubao-seedream-5.0-flash",
    "seedream-4-0": "doubao-seedream-4.0",
}

# Шлюз 52pay режет промты китайской модерацией («提示词包含违规内容»). Один
# повтор со смягчёнными формулировками дешевле, чем падение всей волны героев:
# персонаж и так рисуется по описанию внешности, а не по сцене боя.
_SOFTEN = {
    "кровь": "тёмное пятно на ткани",
    "кровав": "тёмное пятно на ткани",
    "ранен": "уставший",
    "шрам": "след от старой царапины",
    "оружие": "снаряжение",
    "меч": "снаряжение",
    "нож": "инструмент",
    "убийств": "столкновение",
    "труп": "фигура в тени",
    "бой": "столкновение",
    "битв": "столкновение",
    "война": "конфликт",
    "стрел": "движение",
}
_SAFE_PREFIX = (
    "Безопасная иллюстрация персонажа для книги: поясной портрет, нейтральный фон, "
    "никакой крови, оружия и сцен насилия. "
)


def soften_prompt_for_moderation(text: str) -> str:
    """Снять слова, на которых шлюз включает модерацию, и добавить рамку."""
    out = (text or "").strip()
    low = out.lower()
    changed = False
    for bad, safe in _SOFTEN.items():
        idx = low.find(bad)
        while idx >= 0:
            out = out[:idx] + safe + out[idx + len(bad) :]
            low = out.lower()
            idx = low.find(bad, idx + len(safe))
            changed = True
    if not changed:
        return _SAFE_PREFIX + out
    return _SAFE_PREFIX + out


def _slug(model_slug: str | None) -> str:
    return (model_slug or "").strip().lower().replace("_", "-")


#: Legacy VIP is a catalog alias; ordinary model IDs are sent unchanged.
_GPT_IMAGE_API_MODELS: dict[str, str] = {
    "gpt-image-2-vip": "gpt-image-2",
}


def api_model_for(model_slug: str | None) -> str:
    """Slug каталога → id модели шлюза.

    Seedream у 52pay зовётся ``doubao-*``. GPT Image model IDs are sent
    unchanged, except the legacy VIP alias. Resolution never selects a model.
    """
    slug = _slug(model_slug)
    return (
        _SEEDREAM_API_MODELS.get(slug)
        or _GPT_IMAGE_API_MODELS.get(slug)
        or (model_slug or "gpt-image-2").strip()
    )


def seedream_configured() -> bool:
    """Есть ли ключ 52pay под Seedream (отдельный от GPT Image 2)."""
    return bool((getattr(settings, "pay52_seedream_key", "") or "").strip())


def pay52_images_configured() -> bool:
    return bool((settings.pay52_gpt_image_key or "").strip()) or seedream_configured()


def _key_for(model_slug: str | None) -> str:
    """Ключ под конкретную модель: Seedream — свой, остальное — GPT Image 2."""
    if _slug(model_slug) in _SEEDREAM_API_MODELS:
        key = (getattr(settings, "pay52_seedream_key", "") or "").strip()
        if key:
            return key
    return (settings.pay52_gpt_image_key or "").strip()


def _base_url() -> str:
    return (settings.pay52_base_url or "https://api.52pay.com/v1").strip().rstrip("/")


def _headers(*, model_slug: str | None = None, multipart: bool = False) -> dict[str, str]:
    key = _key_for(model_slug)
    if not key:
        raise ValueError(
            "нет ключа 52pay для картинки: задай PAY52_SEEDREAM_KEY (Seedream) "
            "или PAY52_GPT_IMAGE_KEY (GPT Image 2) в .env"
        )
    if multipart:
        return {"Authorization": f"Bearer {key}"}
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}


def native_aspect(aspect_ratio: str | None) -> str:
    """Preserve the selected aspect; unsupported dimensions fail before a request."""
    value = str(aspect_ratio or "3:2").strip().replace("_", ":").replace("x", ":").replace("х", ":")
    if _ratio(value) is None:
        raise ValueError(f"pay52: некорректное соотношение сторон {value!r}")
    return value


def _validate_size(size: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d+)x(\d+)", size)
    if not match:
        raise ValueError("pay52: размер должен быть задан как WIDTHxHEIGHT")
    width, height = map(int, match.groups())
    if (
        min(width, height) < 256
        or max(width, height) > 3840
        or width % 16
        or height % 16
        or width * height > 3840 * 2160
        or not 1 / 3 <= width / height <= 3
    ):
        raise ValueError(f"pay52: неподдерживаемый размер {size}; параметры не подменены")
    return width, height


def response_size_matches(actual: tuple[int, int], expected: tuple[int, int]) -> bool:
    """Allow only provider pixel rounding, never resize or change aspect selection.

    Request dimensions keep their own strict provider validation. Decoded output
    pixels may differ by at most one pixel per axis; larger deviations remain a
    response-contract failure, irrespective of their relative percentage.
    """
    return all(
        got > 0 and want > 0 and abs(got - want) <= 1 for got, want in zip(actual, expected, strict=True)
    )


def size_for_aspect(
    aspect_ratio: str | None,
    *,
    resolution: str | None = None,
    default: str = "1536x1024",
    validate: bool = True,
) -> str:
    """Exact ratio at a 1K/2K pixel budget; 2K 16:9 is 2560x1440."""
    del default  # Invalid selections must not silently fall back to another shape.
    aspect = native_aspect(aspect_ratio) if validate else str(aspect_ratio or "3:2").replace("_", ":")
    left, right = aspect.split(":", 1)
    ratio = Fraction(left) / Fraction(right)
    if validate and not Fraction(1, 3) <= ratio <= 3:
        raise ValueError(f"pay52: неподдерживаемое соотношение {aspect}")
    if resolution is None:
        legacy = {Fraction(1): "1024x1024", Fraction(3, 2): "1536x1024", Fraction(2, 3): "1024x1536"}
        if ratio in legacy:
            return legacy[ratio]
    level = str(resolution or "1K").strip().upper()
    if validate and level not in {"1K", "2K"}:
        raise ValueError(f"pay52: неподдерживаемое разрешение {level!r}; параметры не подменены")
    pixels = (1024 if level == "1K" else 2048) ** 2
    unit = max(1, math.isqrt(pixels // (256 * ratio.numerator * ratio.denominator)))
    width, height = 16 * unit * ratio.numerator, 16 * unit * ratio.denominator
    size = f"{width}x{height}"
    if validate:
        _validate_size(size)
    return size


def _save_rejected_response(out_path: Path, raw: bytes, metadata: dict[str, Any]) -> Path:
    """Retain every paid response; two separate calls never clobber one another."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rejected = out_path.with_name(out_path.name + ".rejected")
    while True:
        manifest = rejected.with_name(rejected.name + ".json")
        if manifest.exists():
            rejected = out_path.with_name(out_path.name + f".{uuid.uuid4().hex}.rejected")
            continue
        try:
            with rejected.open("xb") as handle:
                handle.write(raw)
        except FileExistsError:
            rejected = out_path.with_name(out_path.name + f".{uuid.uuid4().hex}.rejected")
            continue
        break
    record = {
        "version": 1,
        "provider": "pay52",
        "created_at": datetime.now(UTC).isoformat(),
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "raw_bytes": len(raw),
        "raw_path": str(rejected),
        **metadata,
    }
    with manifest.open("x", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=2)
    return rejected


def _reference_provenance(refs: list[Path]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in refs:
        row: dict[str, Any] = {"path": str(path)}
        try:
            row["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            row.update(sha256=None, error=type(exc).__name__)
        records.append(row)
    return records


async def generate_image(
    prompt: str,
    out_path: Path,
    *,
    model_slug: str = "gpt-image-2",
    aspect_ratio: str = "16:9",
    size: str | None = None,
    resolution: str | None = None,
    quality: str | None = None,
    reference_images: list[Path] | None = None,
    timeout: float = 600.0,
    project_id: int | None = None,
    gen_id: str | None = None,
    moderation_retry: bool = True,
    validate_response: bool = True,
    **_unused: Any,
) -> GenerationResult:
    """Одна картинка: generations (или edits с референсом) → b64/url → файл.

    Референс нужен вариантам персонажа (c09/c11 — «тот же человек в другой
    одежде»): шлюз без картинки отвечает 400 «请重新上传角色参考图».
    """
    is_gpt = _slug(model_slug).startswith("gpt-image-")
    if not validate_response:
        quality = normalize_quality(quality)
        payload_size = size or size_for_aspect(aspect_ratio, resolution=resolution, validate=False)
    elif is_gpt:
        quality = normalize_quality(quality)
        if quality is not None and quality not in {"low", "medium", "high", "auto"}:
            raise ValueError(f"pay52: неподдерживаемое качество {quality!r}; параметры не подменены")
        expected_size = (
            size_for_aspect(aspect_ratio, resolution=resolution) if resolution is not None else None
        )
        if size is not None and expected_size is not None and size != expected_size:
            raise ValueError("pay52: выбранные размер и разрешение не совпадают; параметры не подменены")
        payload_size = size or expected_size or size_for_aspect(aspect_ratio)
        width, height = _validate_size(payload_size)
        ratio = _ratio(aspect_ratio)
        if ratio is None or not math.isclose(width / height, ratio, rel_tol=1e-9):
            raise ValueError("pay52: выбранные размер и аспект не совпадают")
    else:
        if size and size not in _SIZES:
            raise ValueError(f"pay52: неподдерживаемый размер {size}; параметры не подменены")
        payload_size = size or {"1:1": "1024x1024", "3:2": "1536x1024", "2:3": "1024x1536"}.get(
            native_aspect(aspect_ratio), ""
        )
        if not payload_size:
            raise ValueError("pay52: этот адаптер модели не поддерживает выбранный аспект")
    refs = [Path(p) for p in (reference_images or []) if p is not None]
    if validate_response and any(not p.is_file() for p in refs):
        raise ValueError("pay52: переданный референс отсутствует; запрос без него запрещён")
    reference_provenance = _reference_provenance(refs)
    started = time.monotonic()
    logger.info(
        "pay52 images: request route={} model={} size={} resolution={} refs={} → {} project={}",
        _EDIT_PATH if refs else _GENERATE_PATH,
        api_model_for(model_slug),
        payload_size,
        resolution,
        len(refs),
        out_path.name,
        project_id,
    )
    submitted_prompt = prompt
    raw, raw_url = await _post_once(
        prompt=submitted_prompt,
        payload_size=payload_size,
        model_slug=model_slug,
        quality=quality,
        refs=refs,
        timeout=timeout,
        **({"validate_response": False} if not validate_response else {}),
    )
    if len(raw) < 32 and moderation_retry:
        # шлюз ответил 400 по модерации — один повтор со смягчённым текстом
        soft = soften_prompt_for_moderation(prompt)
        if soft.strip() != prompt.strip():
            logger.warning(
                "pay52 images: модерация отбила промт {} — повтор со смягчённым",
                out_path.name,
            )
            submitted_prompt = soft
            raw, raw_url = await _post_once(
                prompt=submitted_prompt,
                payload_size=payload_size,
                model_slug=model_slug,
                quality=quality,
                refs=refs,
                timeout=timeout,
            )
    logger.info(
        "pay52 images: response model={} requested={} bytes={} elapsed={:.1f}s → {}",
        api_model_for(model_slug),
        payload_size,
        len(raw),
        time.monotonic() - started,
        out_path.name,
    )
    if len(raw) < 32:
        # Шлюз отбил промт по модерации (违规内容), и смягчение не помогло.
        # Отдаём это наверх отдельным типом: вызывающий умеет переписать промт
        # через GPT и повторить, а не хоронить проверку как «пустую картинку».
        from app.bots.outsee import OutseeContentRejectedError

        raise OutseeContentRejectedError(
            "pay52 images: модерация отклонила промт (违规内容) — нужен переписанный текст"
        )
    if is_gpt and validate_response:
        from PIL import Image

        with Image.open(BytesIO(raw)) as image:
            image.load()
            expected = _validate_size(payload_size)
            if not response_size_matches(image.size, expected):
                # A paid provider response must not disappear on validation.
                # Keep it separate from the accepted target; never crop or
                # stretch it, and never submit another POST automatically.
                rejected = _save_rejected_response(
                    out_path,
                    raw,
                    {
                        "reason": "response_size_mismatch",
                        "expected": list(expected),
                        "actual": [image.width, image.height],
                        "requested_size": payload_size,
                        "requested_model": model_slug,
                        "api_model": api_model_for(model_slug),
                        "resolution": resolution,
                        "quality": normalize_quality(quality),
                        "aspect_ratio": aspect_ratio,
                        "prompt": submitted_prompt,
                        "original_prompt": prompt,
                        "references": reference_provenance,
                        "project_id": project_id,
                        "gen_id": gen_id,
                        "elapsed_seconds": time.monotonic() - started,
                    },
                )
                raise ResponseContractMismatchError(
                    f"pay52: запрошен {payload_size}, получен {image.width}x{image.height}; "
                    f"изображение не принято, без обрезки и растяжения; исходный ответ сохранён: {rejected.name}"
                )
            if image.size != expected:
                logger.info(
                    "pay52 images: accepted pixel rounding requested={} actual={}x{} tolerance=1px; pixels unchanged",
                    payload_size,
                    image.width,
                    image.height,
                )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw)
    logger.info(
        "pay52 images: ok {} {} refs={} → {} ({} bytes) project={}",
        model_slug,
        payload_size,
        len(refs),
        out_path.name,
        len(raw),
        project_id,
    )
    return GenerationResult(file_path=out_path, gen_id=gen_id, raw_url=raw_url)


def _ratio(text: str | None) -> float | None:
    s = (text or "").strip().replace("_", ":").replace("x", ":").replace("х", ":")
    if ":" not in s:
        return None
    try:
        w_s, h_s = s.split(":", 1)
        w, h = float(w_s), float(h_s)
    except (ValueError, TypeError):
        return None
    if w <= 0 or h <= 0:
        return None
    return w / h


def fit_aspect(raw: bytes, aspect_ratio: str | None, *, tolerance: float = 0.02) -> bytes:
    """Подрезать картинку по центру до запрошенного аспекта (если расходится)."""
    target = _ratio(aspect_ratio)
    if target is None:
        return raw
    try:
        from io import BytesIO

        from PIL import Image

        im: Image.Image = Image.open(BytesIO(raw))
        w, h = im.size
        if w <= 0 or h <= 0:
            return raw
        cur = w / h
        if abs(cur - target) / target <= tolerance:
            return raw
        if cur > target:
            new_w = max(1, round(h * target))
            left = (w - new_w) // 2
            im = im.crop((left, 0, left + new_w, h))
        else:
            new_h = max(1, round(w / target))
            top = (h - new_h) // 2
            im = im.crop((0, top, w, top + new_h))
        buf = BytesIO()
        im.save(buf, format="PNG")
        logger.info(
            "pay52 images: кроп {}x{} → {}x{} под аспект {}",
            w,
            h,
            im.size[0],
            im.size[1],
            aspect_ratio,
        )
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        logger.debug("pay52 images: кроп под аспект не удался", exc_info=True)
        return raw


def normalize_quality(quality: str | None) -> str | None:
    """Translate UI labels without narrowing provider-specific quality values."""
    if quality is None:
        return None
    value = quality.strip()
    return {
        "низкое": "low",
        "среднее": "medium",
        "высокое": "high",
    }.get(value.casefold(), value)


async def _post_once(
    *,
    prompt: str,
    payload_size: str,
    model_slug: str,
    quality: str | None,
    refs: list[Path],
    timeout: float,
    validate_response: bool = True,
) -> tuple[bytes, str]:
    """Один запрос в шлюз. Пустые байты — отказ по модерации (повторят выше)."""
    model = api_model_for(model_slug)
    quality = normalize_quality(quality)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        if refs:
            files = [("image[]", (p.name or "ref.png", p.read_bytes(), "image/png")) for p in refs]
            data: dict[str, Any] = {
                "model": model,
                "prompt": prompt,
                "size": payload_size,
                "n": "1",
            }
            if quality:
                data["quality"] = quality
            r = await client.post(
                f"{_base_url()}{_EDIT_PATH}",
                headers=_headers(model_slug=model_slug, multipart=True),
                files=files,
                data=data,
            )
        else:
            body: dict[str, Any] = {
                "model": model,
                "prompt": prompt,
                "size": payload_size,
                "n": 1,
            }
            if quality:
                body["quality"] = quality
            r = await client.post(
                f"{_base_url()}{_GENERATE_PATH}",
                headers=_headers(model_slug=model_slug),
                json=body,
            )
    if r.status_code >= 400:
        text = r.text or ""
        if "违规内容" in text:
            logger.warning("pay52 images: модерация промта (HTTP 400), текст смягчу")
            return b"", ""
        raise RuntimeError(f"pay52 images HTTP {r.status_code}: {text[:300]}")
    try:
        payload = r.json()
    except Exception:  # noqa: BLE001
        raise RuntimeError("pay52 images: не-JSON ответ шлюза") from None
    if validate_response and isinstance(payload, dict) and model.startswith("gpt-image-"):
        if payload.get("model") and payload["model"] != model:
            raise RuntimeError(f"pay52: запрошена модель {model}, получена {payload['model']}")
    if validate_response and isinstance(payload, dict) and quality and quality != "auto":
        actual_quality = payload.get("quality")
        if actual_quality and actual_quality != quality:
            raise RuntimeError(f"pay52: запрошено качество {quality}, получено {actual_quality}")
    items = payload.get("data") if isinstance(payload, dict) else None
    first = items[0] if isinstance(items, list) and items else {}
    first = first if isinstance(first, dict) else {}
    b64 = first.get("b64_json")
    if isinstance(b64, str) and b64.strip():
        return base64.b64decode(b64), ""
    raw_url = str(first.get("url") or "").strip()
    if not raw_url.startswith("http"):
        raise RuntimeError(f"pay52 images: нет ни b64_json, ни URL ({str(payload)[:200]})")
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, trust_env=False) as client:
        dl = await client.get(raw_url)
    if dl.status_code >= 400 or len(dl.content or b"") < 32:
        raise RuntimeError(f"pay52 images download HTTP {dl.status_code}")
    return dl.content or b"", raw_url
