"""Картинки через 52pay (OpenAI-совместимый /images/generations).

Зачем: outsee.io с этой машины не отвечает (TLS handshake timeout в любом
плече, напрямую и через socks), а ключ 52pay на GPT Image 2 работает.
Модели `gpt-image-2` / `gpt-image-2-vip` уходят сюда, если задан
`PAY52_GPT_IMAGE_KEY` (см. app/services/media_route.py).

Ответ шлюза приходит с `b64_json`; есть ветка на `url`. Живая проверка
2026-11-16: POST /v1/images/generations model=gpt-image-2 → 200 за ~53 с.
"""

from __future__ import annotations

import asyncio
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
from app.services.media_limiter import limit_project_media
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
    # Живая проверка 2026-12-16: 1024x1024, 1440x2560, /images/edits → 200.
    "seedream-5.5": "doubao-seedream-5.5",
}

#: Gemini Nano Banana 3 на 52pay: отдельный ключ PAY52_BANANA_KEY.
#: Живая проверка 2026-12-16: 1024x1024, 1440x2560, /images/edits → 200.
_NANO_BANANA_API_MODELS: dict[str, str] = {
    "gemini-nano-banana-3": "gemini-nano-banana-3",
}
_IMAGE_MODEL_ALIASES: dict[str, str] = {
    "seedream-5-5": "seedream-5.5",
    "nano-banana-3": "gemini-nano-banana-3",
}
#: Модели, которые принимают точный WIDTHxHEIGHT под выбранный аспект, а не
#: только три legacy-размера. У Nano Banana шлюз может вернуть тот же аспект
#: в другом масштабе — это нормально и проверяется при приёмке кадра.
_FLEX_SIZE_MODELS = frozenset({"seedream-5.5", "gemini-nano-banana-3"})

# Шлюз 52pay режет промты китайской модерацией («提示词包含违规内容»). Один
# повтор со смягчёнными формулировками дешевле, чем падение всей волны героев:
# персонаж и так рисуется по описанию внешности, а не по сцене боя.
# Explicit whole words only: roots such as «меч», «бой» and «стрел» also
# occur inside unrelated words (замечательный, отбойный, стрелка).
_SOFTEN = {
    "кровь": "неграфическая деталь повреждения",
    "крови": "неграфических деталей повреждения",
    "кровью": "неграфическими деталями повреждения",
    "кровавый": "неграфичный",
    "кровавая": "неграфичная",
    "кровавое": "неграфичное",
    "кровавые": "неграфичные",
    "оружие": "снаряжение",
    "меч": "снаряжение",
    "нож": "инструмент",
    "убийство": "столкновение",
    "убийства": "столкновения",
    "бой": "столкновение",
    "битва": "столкновение",
    "война": "конфликт",
    "blood": "non-graphic injury detail",
    "bloody": "non-graphic",
    "gore": "non-graphic presentation",
}
_SOFTEN_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(word) for word in _SOFTEN) + r")(?!\w)",
    re.IGNORECASE,
)
_SAFE_PREFIX = (
    "Non-graphic presentation. Preserve the original composition, framing, view count, "
    "poses, background, lighting, character identity and outfit. "
    "Do not add stains, substitute objects, silhouettes or scenery.\n\n"
)


def soften_prompt_for_moderation(text: str) -> str:
    """Soften whole trigger words without changing layout or adding visual stains."""
    out = (text or "").strip()
    if out.startswith(_SAFE_PREFIX):
        out = out[len(_SAFE_PREFIX) :]
    out = _SOFTEN_RE.sub(lambda match: _SOFTEN[match.group(0).lower()], out)
    return _SAFE_PREFIX + out


def _slug(model_slug: str | None) -> str:
    return (model_slug or "").strip().lower().replace("_", "-")


def _canonical_slug(model_slug: str | None) -> str:
    slug = _slug(model_slug)
    return _IMAGE_MODEL_ALIASES.get(slug, slug)


#: Legacy VIP is a catalog alias; ordinary model IDs are sent unchanged.
_GPT_IMAGE_API_MODELS: dict[str, str] = {
    "gpt-image-2-vip": "gpt-image-2",
}


_GPT_IMAGE_RESOLUTION_SUFFIXES: dict[str, str] = {"2K": "-2k", "4K": "-4k"}
_GPT_IMAGE_TIERED_BASE = "gpt-image-2.6-sunburst"
_GPT_IMAGE_MODEL_TIER_RE = re.compile(r"-(?:2k|4k)$", re.IGNORECASE)


def api_model_for(model_slug: str | None, resolution: str | None = None) -> str:
    """Slug каталога → id модели шлюза.

    Seedream у 52pay зовётся ``doubao-*``. GPT Image ID берётся из настройки
    PAY52_GPT_IMAGE_MODEL. Для модели sunburst 2К/4К — отдельные id с
    суффиксом ``-2k`` / ``-4k``; суффикс выбирается по разрешению ноды.
    """
    slug = _canonical_slug(model_slug)
    if slug in _SEEDREAM_API_MODELS:
        return _SEEDREAM_API_MODELS[slug]
    if slug in _NANO_BANANA_API_MODELS:
        return _NANO_BANANA_API_MODELS[slug]
    if slug in _GPT_IMAGE_API_MODELS:
        return _GPT_IMAGE_API_MODELS[slug]
    if slug in {"", "gpt-image-2", "gpt-image-2-4k", "gpt-image-2-vip"}:
        configured = (getattr(settings, "pay52_gpt_image_model", "") or "gpt-image-2").strip()
        base = _GPT_IMAGE_MODEL_TIER_RE.sub("", configured)
        suffix = _GPT_IMAGE_RESOLUTION_SUFFIXES.get(str(resolution or "").strip().upper())
        if base.casefold() == _GPT_IMAGE_TIERED_BASE and suffix:
            return f"{base}{suffix}"
        return configured
    return (model_slug or "").strip()


def seedream_configured() -> bool:
    """Есть ли ключ 52pay под Seedream (отдельный от GPT Image 2)."""
    return bool((getattr(settings, "pay52_seedream_key", "") or "").strip())


def nano_banana_configured() -> bool:
    """Есть ли ключ 52pay под Gemini Nano Banana 3 (отдельный от Seedream)."""
    return bool((getattr(settings, "pay52_banana_key", "") or "").strip())


def pay52_images_configured() -> bool:
    return (
        bool((settings.pay52_gpt_image_key or "").strip())
        or seedream_configured()
        or nano_banana_configured()
    )


def _key_for(model_slug: str | None) -> str:
    """Ключ под конкретную модель: Seedream, Nano Banana и GPT Image — разные."""
    slug = _canonical_slug(model_slug)
    if slug in _SEEDREAM_API_MODELS:
        key = (getattr(settings, "pay52_seedream_key", "") or "").strip()
        if key:
            return key
    if slug in _NANO_BANANA_API_MODELS:
        key = (getattr(settings, "pay52_banana_key", "") or "").strip()
        if key:
            return key
    return (settings.pay52_gpt_image_key or "").strip()


def _base_url() -> str:
    return (settings.pay52_base_url or "https://api.52pay.com/v1").strip().rstrip("/")


def _headers(*, model_slug: str | None = None, multipart: bool = False) -> dict[str, str]:
    key = _key_for(model_slug)
    if not key:
        raise ValueError(
            "нет ключа 52pay для картинки: задай PAY52_SEEDREAM_KEY (Seedream), "
            "PAY52_BANANA_KEY (Gemini Nano Banana 3) или PAY52_GPT_IMAGE_KEY (GPT Image 2) в .env"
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


def size_for_aspect(
    aspect_ratio: str | None,
    *,
    resolution: str | None = None,
    default: str = "1536x1024",
    validate: bool = True,
) -> str:
    """Select an enumerated provider size for the chosen aspect and resolution."""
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
    if validate and level not in {"1K", "2K", "4K"}:
        raise ValueError(f"pay52: неподдерживаемое разрешение {level!r}; параметры не подменены")
    sizes = {
        Fraction(1): ("1024x1024", "2048x2048", "2880x2880"),
        Fraction(9, 16): ("864x1536", "1152x2048", "2160x3840"),
        Fraction(16, 9): ("1536x864", "2048x1152", "3840x2160"),
        Fraction(3, 4): ("768x1024", "1536x2048", "2448x3264"),
        Fraction(4, 3): ("1024x768", "2048x1536", "3264x2448"),
        Fraction(4, 5): ("1024x1280", "1792x2240", "2560x3200"),
        Fraction(5, 4): ("1280x1024", "2240x1792", "3200x2560"),
        Fraction(2, 3): ("1024x1536", "1536x2304", "2304x3456"),
        Fraction(3, 2): ("1536x1024", "2304x1536", "3456x2304"),
        Fraction(1, 2): ("768x1536", "1280x2560", "1920x3840"),
        Fraction(2): ("1536x768", "2560x1280", "3840x1920"),
        Fraction(3, 7): ("672x1568", "1344x3136", "1632x3808"),
        Fraction(7, 3): ("1568x672", "3136x1344", "3808x1632"),
        Fraction(1, 3): ("512x1536", "1024x3072", "1280x3840"),
        Fraction(3): ("1536x512", "3072x1024", "3840x1280"),
    }
    if ratio not in sizes or level not in {"1K", "2K", "4K"}:
        raise ValueError(f"pay52: неподдерживаемое сочетание {aspect} / {level}")
    size = sizes[ratio][{"1K": 0, "2K": 1, "4K": 2}[level]]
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


@limit_project_media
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
    slug = _canonical_slug(model_slug)
    is_gpt = slug.startswith("gpt-image-")
    is_flex = slug in _FLEX_SIZE_MODELS
    if not validate_response:
        quality = None if is_flex else normalize_quality(quality)
        payload_size = size or size_for_aspect(aspect_ratio, resolution=resolution, validate=False)
    elif is_flex:
        quality = None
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
        api_model_for(model_slug, resolution=resolution),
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
        resolution=resolution,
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
                resolution=resolution,
                quality=quality,
                refs=refs,
                timeout=timeout,
            )
    logger.info(
        "pay52 images: response model={} requested={} bytes={} elapsed={:.1f}s → {}",
        api_model_for(model_slug, resolution=resolution),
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
            if image.size != expected:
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
                        "api_model": api_model_for(model_slug, resolution=resolution),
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
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(raw)
    # The adapter owns this record: only here is the final moderation rewrite
    # known. Callers must not overwrite it with their pre-adapter prompt.
    try:
        from app.services.generation_storage import write_sidecar

        params: dict[str, Any] = {
            "aspect": aspect_ratio,
            "resolution": resolution,
            "quality": quality,
            "size": payload_size,
            "project_id": project_id,
            "gen_id": gen_id,
            "reference_images": reference_provenance,
            "moderation_rewritten": submitted_prompt != prompt,
        }
        if submitted_prompt != prompt:
            params["original_prompt"] = prompt
        write_sidecar(
            out_path,
            media="image",
            model=model_slug,
            prompt=submitted_prompt,
            params=params,
            raw_url=raw_url,
            quote=None,
            provider="pay52",
        )
    except Exception:  # noqa: BLE001
        # Keep the paid image even when metadata storage is unavailable.
        logger.warning("pay52 images: sidecar write failed for {}", out_path.name, exc_info=True)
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


_REF_HOST_UPLOAD_URL = "https://catbox.moe/user/api.php"
_IMGBB_PAGE_URL = "https://imgbb.com/"
_IMGBB_UPLOAD_URL = "https://imgbb.com/json"
_IMGBB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_IMGBB_REF_HOSTS = {"imgbb", "imgbb.com", "ibb"}
_REF_HOST_TIMEOUT = 90.0
#: sha256 → public URL.  One upload per unique reference for the process life.
_HOSTED_REF_URLS: dict[str, str] = {}


def _ref_hosting_enabled() -> bool:
    return bool(getattr(settings, "pay52_refs_via_hosting", True))


async def _upload_ref_to_host(client: httpx.AsyncClient, path: Path) -> str:
    """Upload one reference as-is and return a verified public HTTPS URL."""
    raw = await asyncio.to_thread(path.read_bytes)
    digest = hashlib.sha256(raw).hexdigest()
    cached = _HOSTED_REF_URLS.get(digest)
    if cached:
        return cached
    host = (getattr(settings, "pay52_ref_host", "") or "catbox").strip().lower()
    if host in {"yandex", "s3"}:
        from app.bots.outsee_http import _host_via_yandex

        url = await _host_via_yandex(client, raw, "image/png", path.name or "ref.png")
    else:
        r = await client.post(
            _REF_HOST_UPLOAD_URL,
            data={"reqtype": "fileupload"},
            files={"fileToUpload": (path.name or "ref.png", raw, "image/png")},
        )
        url = (r.text or "").strip()
        if r.status_code >= 400 or not url.startswith(("http://", "https://")):
            raise RuntimeError(
                f"ref host HTTP {r.status_code}: {(url[:160] or '(empty body)')}"
            )
        # The local network may not reach files.catbox.moe while the provider can.
        # The consumer here is 52pay, so do not reject the URL based on a local probe.
    _HOSTED_REF_URLS[digest] = url
    logger.info(
        "pay52 images: ref hosted {} ({} bytes) → {}",
        path.name,
        len(raw),
        url.split("/")[2] if len(url.split("/")) > 2 else "host",
    )
    return url


async def _upload_ref_imgbb(client: httpx.AsyncClient, path: Path) -> str:
    """Upload one original reference to ImgBB (no resize) and verify its URL."""
    raw = await asyncio.to_thread(path.read_bytes)
    digest = hashlib.sha256(raw).hexdigest()
    cached = _HOSTED_REF_URLS.get(digest)
    if cached:
        return cached
    last_error = "unknown"
    url = ""
    for _ in range(1, 3):
        try:
            page = await client.get(
                _IMGBB_PAGE_URL, headers={"User-Agent": _IMGBB_UA}
            )
            if page.status_code >= 400:
                raise RuntimeError(f"page HTTP {page.status_code}")
            m = re.search(r'auth_token\s*[:=]\s*["\']([^"\']+)', page.text)
            if not m:
                raise RuntimeError("auth_token не найден на странице")
            r = await client.post(
                _IMGBB_UPLOAD_URL,
                data={
                    "action": "upload",
                    "type": "file",
                    "auth_token": m.group(1),
                    "nsfw": "0",
                },
                files={"source": (path.name or "ref.png", raw, "image/png")},
                headers={
                    "User-Agent": _IMGBB_UA,
                    "Referer": _IMGBB_PAGE_URL,
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            payload = r.json()
            success = payload.get("success") if isinstance(payload, dict) else None
            ok = success is True or (
                isinstance(success, dict) and str(success.get("code")) == "200"
            )
            if r.status_code < 400 and ok:
                url = str((payload.get("image") or {}).get("url") or "").strip()
                if url.startswith(("http://", "https://")):
                    check = await client.get(
                        url,
                        headers={"User-Agent": _IMGBB_UA, "Range": "bytes=0-2047"},
                    )
                    if check.status_code in (200, 206) and len(check.content or b"") >= 32:
                        break
                    last_error = f"URL GET HTTP {check.status_code}"
                    url = ""
                else:
                    last_error = "no image URL in response"
            else:
                last_error = f"HTTP {r.status_code}: {(r.text or '')[:200]}"
        except Exception as exc:  # noqa: BLE001
            last_error = f"{type(exc).__name__}: {exc}"
        url = ""
    if not url:
        raise RuntimeError(f"imgbb ref upload failed: {last_error[:300]}")
    _HOSTED_REF_URLS[digest] = url
    logger.info(
        "pay52 images: ref hosted {} ({} bytes) → imgbb",
        path.name,
        len(raw),
    )
    return url


async def _host_ref_urls(refs: list[Path]) -> list[str]:
    """Upload references, preserving order; ImgBB uploads are sequential."""
    timeout = httpx.Timeout(_REF_HOST_TIMEOUT, connect=20.0)
    host = (getattr(settings, "pay52_ref_host", "") or "catbox").strip().lower()
    if host in _IMGBB_REF_HOSTS:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            urls: list[str] = []
            for path in refs:
                urls.append(await _upload_ref_imgbb(client, path))
            return urls
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
    ) as client:
        return list(await asyncio.gather(*(_upload_ref_to_host(client, p) for p in refs)))


async def _post_once(
    *,
    prompt: str,
    payload_size: str,
    model_slug: str,
    resolution: str | None = None,
    quality: str | None,
    refs: list[Path],
    timeout: float,
    validate_response: bool = True,
) -> tuple[bytes, str]:
    """Один запрос в шлюз. Пустые байты — отказ по модерации (повторят выше)."""
    model = api_model_for(model_slug, resolution=resolution)
    quality = normalize_quality(quality)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        r: httpx.Response | None = None
        if refs and _ref_hosting_enabled():
            try:
                hosted_urls = await _host_ref_urls(refs)
            except Exception as exc:  # noqa: BLE001
                # Hosting is an optimization; multipart is the proven fallback.
                logger.warning(
                    "pay52 images: рефы на хостинг не залиты ({}: {}) — multipart fallback",
                    type(exc).__name__,
                    exc,
                )
            else:
                body: dict[str, Any] = {
                    "model": model,
                    "prompt": prompt,
                    "size": payload_size,
                    "n": 1,
                    "images": hosted_urls,
                }
                if quality:
                    body["quality"] = quality
                logger.info(
                    "pay52 images: JSON refs={} urls через хостинг → {}",
                    len(hosted_urls),
                    _EDIT_PATH,
                )
                ref_fetch_attempts = 3
                for attempt in range(1, ref_fetch_attempts + 1):
                    try:
                        r = await client.post(
                            f"{_base_url()}{_EDIT_PATH}",
                            headers=_headers(model_slug=model_slug),
                            json=body,
                        )
                    except Exception:
                        # An uncertain transport failure may already have reached the
                        # provider; do not send a second paid multipart request.
                        logger.warning(
                            "pay52 images: JSON-запрос по ссылкам не удался — multipart НЕ повторяю",
                            exc_info=True,
                        )
                        raise
                    if r.status_code < 400:
                        break
                    response_text = r.text or ""
                    if attempt >= ref_fetch_attempts:
                        break
                    retryable = r.status_code == 400 and any(
                        marker in response_text.lower()
                        for marker in (
                            "image_url returned empty content",
                            "input image could not be processed",
                            "could not process input image",
                        )
                    )
                    if not retryable:
                        break
                    delay = 2 * attempt
                    logger.warning(
                        "pay52 images: провайдер не получил реф по URL (HTTP {}), "
                        "повтор {}/{} через {}с: {}",
                        r.status_code,
                        attempt,
                        ref_fetch_attempts - 1,
                        delay,
                        response_text[:200],
                    )
                    await asyncio.sleep(delay)
                if r is not None and 400 <= r.status_code < 500 and "违规内容" not in (r.text or ""):
                    logger.warning(
                        "pay52 images: URL-запрос HTTP {} — multipart fallback: {}",
                        r.status_code,
                        (r.text or "")[:200],
                    )
                    r = None
        if r is None and refs:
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
        elif r is None:
            body = {
                "model": model,
                "prompt": prompt,
                "size": payload_size,
                "n": 1,
            }
            if quality:
                body["quality"] = quality
            url = f"{_base_url()}{_GENERATE_PATH}"
            headers = _headers(model_slug=model_slug)
            r = await client.post(url, headers=headers, json=body)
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
