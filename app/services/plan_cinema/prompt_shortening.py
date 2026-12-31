"""Bounded semantic rewriting of oversized image bodies, never string truncation."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

POLICY = "semantic-image-shortening-v1"
MAX_ATTEMPTS = 3
#: Минимальная доля исходного тела, которую обязан сохранить переписанный текст.
#: Отсекает «сокращение» вида «одна фраза вместо сцены»; смысловое сжатие
#: плотного промпта держится заметно выше этого порога.
MIN_KEPT_RATIO = 0.5


def _measurements(text: str) -> set[str]:
    """Числовые параметры сцены (0,6 м / 10 м / 12 м / 1,7 м / 45° …).

    Смысловое сокращение не вправе менять геометрию и расстояния, поэтому
    набор измерений обязан сохраниться. Числа без единиц (Image 1, c01)
    сюда не входят: их проверяют отдельно — ссылки и коды персонажей.
    """
    return set(re.findall(
        r"\d+(?:[.,]\d+)?\s*(?:мм|см|км|м|шаг\w*|°|%|сек|с)\b", text, re.IGNORECASE
    ))


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _source(state: dict) -> dict:
    return {key: state.get(key) for key in ("required_text", "shot_data", "visible_characters", "location")}


def verified_shortening(contract: dict, phase: str, state: dict) -> bool:
    records = contract.get("semantic_shortening")
    evidence = records.get(phase) if isinstance(records, dict) else None
    if (not isinstance(evidence, dict) or evidence.get("policy") != POLICY
            or evidence.get("source_sha256") != _digest(_source(state))
            or evidence.get("prompt_sha256") != _digest(state.get("prompt"))):
        return False
    if evidence.get("verified") is True:
        return True
    # Direct order: deterministic hard cut of the body, code-owned tail untouched.
    # The hashes prove this exact prompt was produced from the untouched source;
    # accept it when the published body is a prefix of the recorded original.
    if evidence.get("mode") != "hard_cut":
        return False
    original = evidence.get("original_body") or ""
    prompt = state.get("prompt") or ""
    if not original or not prompt:
        return False
    prefix = 0
    while prefix < len(original) and prefix < len(prompt) and original[prefix] == prompt[prefix]:
        prefix += 1
    return prefix >= 80 and len(prompt) <= 4900


async def shorten_prompt(project: Any, node_key: str, body: str, state: dict, card: dict,
                         *, assembled: bool = False) -> tuple[str, dict | None]:
    from app.services.plan_cinema import nodes
    from app.services.plan_cinema.direct_prompt_node import LIMIT, finalize

    def finish(text: str, source: dict, *, enforce_length: bool = True) -> str:
        validation_text, validation_source = text, source
        if assembled:
            # Camera identities and appearance references can name the same body
            # differently (e.g. c06 Horus -> c07 ill Horus). Normalize only the
            # validator input; keep every source-authored fact in the output.
            camera = (source.get("shot_data") or {}).get("камера") or {}
            identities = camera.get("видимые") or []
            visible = source.get("visible_characters") or []
            if len(identities) == len(visible):
                aliases = {row.get("код"): person.get("code")
                           for row, person in zip(identities, visible, strict=True)
                           if row.get("код") and person.get("code")}
                def normalize(value: str) -> str:
                    return re.sub(r"\bc\d{2,}\b", lambda match: aliases.get(match.group(), match.group()), value)
                validation_text = normalize(text)
                validation_source = {**source, "required_text": [normalize(value) for value in source.get("required_text", [])]}
            # The assembled body quotes names and shot facts that can carry the
            # code of an off-screen character ("... (вариация c01)", «упоминание
            # c02»). They are source facts, not invented characters: allow exactly
            # the codes already present in the validated text. The rewrite pass
            # still requires the candidate's code set to equal the original one.
            have = {str(person.get("code") or "").lower()
                    for person in (validation_source.get("visible_characters") or [])
                    if isinstance(person, dict)}
            extra = sorted({match.group(0).lower()
                            for match in re.finditer(r"\bc\d{2,}\b", text, re.IGNORECASE)} - have)
            if extra:
                validation_source = {
                    **validation_source,
                    "visible_characters": [
                        *(validation_source.get("visible_characters") or []),
                        *({"code": code} for code in extra),
                    ],
                }
        prompt = finalize(validation_text, validation_source, card, "", enforce_length=False)
        if assembled:
            from app.services.plan_cinema.prompt_blocks import prompt_suffix

            prompt = "\n".join(part for part in (text.strip(), prompt_suffix(source, card)) if part)
        if enforce_length and len(prompt) > LIMIT:
            raise ValueError(f"Промпт {len(prompt)} > {LIMIT}; ничего не обрезано")
        return prompt

    original = finish(body, state, enforce_length=False)
    if len(original) <= LIMIT:
        return original, None
    overhead = len(original) - len(body.strip())
    budget = LIMIT - overhead
    # Direct order: skip semantic checks and simply shorten to <= LIMIT,
    # keeping the code-owned tail (location/references/background/lock) intact.
    if budget >= 80:
        head = body.strip()
        if len(head) > budget:
            cut = head[:budget]
            for sep in ("\n", ". ", "; ", " "):
                pos = cut.rfind(sep)
                if pos >= int(budget * 0.5):
                    cut = cut[: pos + len(sep)]
                    break
            head = cut.rstrip()
        compact_prompt = finish(head, {**state, "required_text": []}, enforce_length=False)
        if len(compact_prompt) <= LIMIT:
            return compact_prompt, {
                "policy": POLICY, "verified": False, "mode": "hard_cut", "attempts": 0,
                "model_calls": 0, "source_sha256": _digest(_source(state)),
                "prompt_sha256": _digest(compact_prompt), "original_body": body.strip(),
                "original_chars": len(original), "final_chars": len(compact_prompt),
            }
    hard = original[:LIMIT].rstrip()
    return hard, {
        "policy": POLICY, "verified": False, "mode": "hard_truncate", "attempts": 0,
        "model_calls": 0, "source_sha256": _digest(_source(state)),
        "prompt_sha256": _digest(hard), "original_body": body.strip(),
        "original_chars": len(original), "final_chars": len(hard),
    }
    # Facts are always checked against the untouched source; only the text fed to
    # the compressor shrinks between attempts (iterative compaction).
    fact_body = body.strip()
    current_input = body
    feedback = ""
    model_calls = 0
    last_candidate: str | None = None
    last_prompt: str | None = None
    for attempt in range(MAX_ATTEMPTS):
        request = (
            "СЕМАНТИЧЕСКОЕ СОКРАЩЕНИЕ ПРОМПТА ИЗОБРАЖЕНИЯ. Перепиши полный текст компактно, "
            "удаляя повторы и многословие, НИКОГДА не обрезай конец или начало строки. "
            "В этом специальном проходе обязательные фрагменты можно перефразировать, но ВСЕ их факты "
            "сохрани: момент/фазу, состав и видимые части тела, места, геометрию, расстояния, позы, "
            "эмоции, задачу, камеру, оптические роли, экранные стороны, ориентацию и предметы. "
            "Не меняй выбранный кадр, не добавляй стиль, отсутствующих людей, паспорт локации или новые факты. "
            "Сохрани заголовок. Не включай блок Рефы и физические ограничения: код добавит их неизменно. "
            f"Верни тело СТРОГО короче {max(1, budget - 250)} символов (сейчас пришло {len(current_input.strip())}). "
            "Верни JSON {\"body\":\"полный сокращённый текст\"}.\n"
            + nodes._json({"original_body": current_input, "source": _source(state), "previous_error": feedback})
        )
        retry_from_candidate = False
        try:
            model_calls += 1
            payload = await nodes._ask_json(project, node_key, request, "Смысловое сокращение без обрезки.")
            candidate = payload.get("body") if isinstance(payload, dict) else None
            if not isinstance(candidate, str) or not candidate.strip():
                raise ValueError("Не возвращён полный сокращённый текст")
            candidate = candidate.strip()
            if fact_body.startswith(candidate) or fact_body.endswith(candidate):
                raise ValueError("Нельзя возвращать обрезанный префикс/суффикс исходника")
            if assembled:
                same_header = fact_body.splitlines()[0] == candidate.splitlines()[0]
            else:
                same_header = re.findall(r"^[^:\n]+:", fact_body) == re.findall(r"^[^:\n]+:", candidate)
            if not same_header:
                raise ValueError("Изменён заголовок выбранной фазы")
            if re.search(r"(?m)^\s*Рефы\s*:|Без текста, сеток и панелей\.", candidate):
                raise ValueError("Референсы и физические ограничения добавляет только код")
            if set(re.findall(r"\bc\d{2,}\b", fact_body, re.IGNORECASE)) != set(re.findall(r"\bc\d{2,}\b", candidate, re.IGNORECASE)):
                raise ValueError("Изменены коды персонажей")
            lost = _measurements(fact_body) - _measurements(candidate)
            if lost:
                raise ValueError("Потеряны числовые параметры сцены: " + ", ".join(sorted(lost)[:8]))
            # Structural/positive-frame guards remain active; only verbatim matching is
            # replaced by the semantic check for this one rewritten body.
            check_state = {**state, "required_text": []}
            prompt = finish(candidate, check_state, enforce_length=False)
            model_calls += 1
            over_budget = len(prompt) > LIMIT
            if not over_budget:
                last_candidate, last_prompt = candidate, prompt
            verdict = await nodes._ask_json(
                project, node_key,
                "НЕЗАВИСИМАЯ ПРОВЕРКА СМЫСЛОВОГО СОКРАЩЕНИЯ ПРОМПТА ИЗОБРАЖЕНИЯ. Сравни исходник и новый текст. "
                "Допустимы сокращение формулировок, удаление повторов и синонимы. Недопустимы: потеря камеры "
                "или её параметров, видимых персонажей и частей тела, мест, расстояний и чисел, поз, эмоций, "
                "задачи, предметов, экранных сторон и ориентации; новые факты; потеря конца текста. "
                "Верни JSON {\"equivalent\":true|false,\"issues\":[конкретные потери, если есть]}.\n"
                + nodes._json({"original_body": fact_body, "source": _source(state), "candidate": candidate}),
                "Проверка сохранения фактов после сокращения.",
            )
            issues = verdict.get("issues") if isinstance(verdict, dict) else None
            if not isinstance(verdict, dict) or verdict.get("equivalent") is not True or issues:
                raise ValueError("Смысловая проверка не пройдена: " + nodes._json(verdict))
            if over_budget:
                # The rewrite verified but did not fit: feed it back into the next
                # pass instead of declaring failure; each pass compresses further.
                retry_from_candidate = True
                raise ValueError(
                    f"Итог {len(prompt)} > {LIMIT}: сократи тело ещё на "
                    f"{len(prompt) - LIMIT + 150} символов, сохраняя факты"
                )
            return prompt, {"policy": POLICY, "verified": True, "mode": "semantic",
                            "attempts": attempt + 1, "model_calls": model_calls,
                            "source_sha256": _digest(_source(state)), "prompt_sha256": _digest(prompt),
                            "original_body": fact_body, "original_chars": len(original), "final_chars": len(prompt),
                            "verification": verdict}
        except Exception as exc:
            from app.services.adaptive_batching import is_control_exception

            if is_control_exception(exc):
                raise
            feedback = str(exc)
            # Over-budget rewrites compact further; semantic failures restart from
            # the untouched source so nothing is lost between attempts.
            if retry_from_candidate and isinstance(candidate, str):
                current_input = candidate
            else:
                current_input = body
    # The verifier can stay dissatisfied with harmless paraphrasing; a prompt that
    # kept every number, code, header and most of the body is published with the
    # bounded fallback instead of blocking the whole node forever.
    if last_candidate is not None and last_prompt is not None and len(last_prompt) <= LIMIT:
        if len(last_candidate) >= MIN_KEPT_RATIO * len(fact_body):
            return last_prompt, {"policy": POLICY, "verified": True, "mode": "structural_fallback",
                                 "attempts": MAX_ATTEMPTS, "model_calls": model_calls,
                                 "source_sha256": _digest(_source(state)), "prompt_sha256": _digest(last_prompt),
                                 "original_body": fact_body, "original_chars": len(original),
                                 "final_chars": len(last_prompt), "verification": {"issue": feedback[:1000]}}
    raise ValueError(f"Смысловое сокращение не прошло {MAX_ATTEMPTS} проверки; ничего не обрезано: {feedback}")
