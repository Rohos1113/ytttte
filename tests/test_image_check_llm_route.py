"""Маршрут vision-проверки картинок: провайдер/модель из настроек, ключ Qwen → 52pay.

Проверяем три вещи, на которых кнопка проверки ломается тише всего:
1) имя модели, которое зовёт владелец («qwen3.8-omni-flash»), ведёт на живой id
   каталога 52pay и берёт ключ ТОЛЬКО группы Qwen (чужой ключ релей отбивает);
2) ``check_model_spec`` не роняет проверку, когда ключа нет, — уходит в общий маршрут;
3) вызов листа правда идёт под override 52pay+qwen, а не в глобальный провайдер.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import gpt_api, montage_check_images
from app.services.llm_override import current_override
from app.services.pay52_routes import resolve_text
from app.settings import settings


def _pin_qwen(monkeypatch: pytest.MonkeyPatch, key: str = "test-qwen-key") -> None:
    monkeypatch.setattr(settings, "pay52_qwen_key", key)
    monkeypatch.setattr(settings, "pay52_base_url", "https://api.52pay.com/v1")
    monkeypatch.setattr(settings, "image_check_provider", "52pay")
    monkeypatch.setattr(settings, "image_check_model", "qwen3.8-flash")


def _sheet() -> montage_check_images.Sheet:
    cells = [
        montage_check_images.FrameCtx(
            number=number, frame_id=number, scene_no=1, prompt=f"промт кадра {number}", image=None
        )
        for number in (6, 7, 8, 9)
    ]
    return montage_check_images.Sheet(
        scene_no=1, index=1, path=Path("sheet_001_01.png"), cells=cells
    )


def test_owner_model_name_maps_to_qwen3_8_flash(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_qwen(monkeypatch)
    route = resolve_text("qwen3.8-omni-flash")
    assert route is not None
    assert route.api_model == "qwen3.8-flash"
    assert route.url == "https://api.52pay.com/v1/chat/completions"
    assert route.headers()["Authorization"] == "Bearer test-qwen-key"


def test_qwen_does_not_borrow_gpt_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_qwen(monkeypatch, key="")
    monkeypatch.setattr(settings, "pay52_gpt_key", "gpt-key")
    assert resolve_text("qwen3.8-flash") is None


def test_check_model_spec_reads_settings_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_qwen(monkeypatch)
    assert montage_check_images.check_model_spec() == ("52pay", "qwen3.8-flash")

    monkeypatch.setattr(settings, "pay52_qwen_key", "")
    assert montage_check_images.check_model_spec() is None

    _pin_qwen(monkeypatch)
    monkeypatch.setattr(settings, "image_check_model", "")
    assert montage_check_images.check_model_spec() is None

    # Не-52pay провайдер: override не ставим, работает общий маршрут текста.
    assert montage_check_images.check_model_spec("gpt-6.1-sol", "kie") is None


def test_pay52_route_picks_qwen_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_qwen(monkeypatch)
    with montage_check_images.check_llm_override():
        route = gpt_api._pay52_override()
    assert route is not None
    assert route.api_model == "qwen3.8-flash"
    assert gpt_api.is_responses_mode() is False


async def test_ask_sheet_sends_sheet_under_qwen_override(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_qwen(monkeypatch)
    seen: dict[str, object] = {}

    class FakeClient:
        async def ask_with_files(self, text: str, files: list[Path], **kwargs: object) -> str:
            seen["override"] = current_override()
            seen["files"] = list(files)
            return (
                '{"cells":[{"frame":1,"verdict":"pass","score":0.9,"prompt_match":true,'
                '"problems":[]}],"summary":"ok"}'
            )

    monkeypatch.setattr("app.services.gpt_client.get_gpt_client", lambda: FakeClient())
    sheet = _sheet()
    report = await montage_check_images._ask_sheet(0, "промт", sheet)

    assert [cell.frame for cell in report.cells] == [1]
    override = seen["override"]
    assert override is not None
    assert override.provider == "52pay"
    assert override.model_id == "qwen3.8-flash"
    assert seen["files"] == [sheet.path]


async def test_ask_sheet_without_key_uses_common_route(monkeypatch: pytest.MonkeyPatch) -> None:
    _pin_qwen(monkeypatch, key="")
    seen: dict[str, object] = {}

    class FakeClient:
        async def ask_with_files(self, text: str, files: list[Path], **kwargs: object) -> str:
            seen["override"] = current_override()
            return '{"cells":[{"frame":1,"verdict":"pass","score":0.9,"prompt_match":true,"problems":[]}],"summary":"ok"}'

    monkeypatch.setattr("app.services.gpt_client.get_gpt_client", lambda: FakeClient())
    await montage_check_images._ask_sheet(0, "промт", _sheet())
    assert seen["override"] is None


def test_map_report_sets_action_skip_or_wait() -> None:
    report = SimpleNamespace(
        cells=[
            SimpleNamespace(frame=1, verdict="pass", score=0.9, prompt_match=True, problems=[]),
            SimpleNamespace(frame=2, verdict="fail", score=0.2, prompt_match=False, problems=["нет героя"]),
        ]
    )
    verdicts = montage_check_images._map_report(_sheet(), report)
    assert verdicts[6]["action"] == montage_check_images.ACTION_SKIP
    assert verdicts[7]["action"] == montage_check_images.ACTION_WAIT
    # Клеток 3–4 в ответе нет — тоже «ждём команды», а не молчаливый pass.
    assert verdicts[8]["action"] == montage_check_images.ACTION_WAIT
