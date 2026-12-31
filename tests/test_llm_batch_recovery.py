"""Shared LLM recovery: ordered UUID batches, checkpoint resume and refusal separation."""
import asyncio
import hashlib
import json

import pytest

from app.services.gpt_api import GptApiError, GptChatResult
from app.services.llm_batch_recovery import recover_length_error


def size_error():
    return GptApiError("too long", context={"error_kind": "provider_response_too_long", "retryable": False})


def request(tmp_path):
    p = tmp_path / "db_frames.json"
    p.write_text(json.dumps({"frames": [{"uuid": str(i)} for i in range(4)], "characters": []}))
    return {"input_paths": [p], "prompt": "unchanged prompt", "model": "unchanged-model", "xlsx_write_contract": "apply_ops"}


def response(part):
    return GptChatResult(json.dumps({"ops": [{"frame_uuid": f["uuid"], "fields": {"value": f["uuid"]}} for f in reversed(part)]}), "unchanged-model")


async def test_size_split_merge_and_resume_only_missing(tmp_path):
    kw = request(tmp_path)
    called = []
    fail_right = True

    async def invoke(**args):
        nonlocal fail_right
        assert args["prompt"] == kw["prompt"] and args["model"] == kw["model"]
        part = json.loads(args["input_paths"][0].read_text())["frames"]
        ids = [f["uuid"] for f in part]
        called.append(ids)
        if ids == ["3"] and fail_right:
            fail_right = False
            raise RuntimeError("interruption")
        if ids == ["2", "3"]:
            raise ValueError("invalid batch")
        return response(part)

    with pytest.raises(RuntimeError, match="interruption"):
        await recover_length_error(size_error(), kw, invoke)
    result = await recover_length_error(size_error(), kw, invoke)
    assert called == [["0", "1"], ["2", "3"], ["2"], ["3"], ["3"]]
    assert [o["frame_uuid"] for o in json.loads(result.text)["ops"]] == ["0", "1", "2", "3"]
    assert result.finish_reason == "adaptive_batches"


async def test_safety_filter_never_splits(tmp_path):
    async def invoke(**_):
        pytest.fail("must not call provider")
    with pytest.raises(GptApiError, match="filter"):
        await recover_length_error(GptApiError("filter", context={"error_kind": "provider_content_filter"}), request(tmp_path), invoke)


async def test_duplicate_missing_or_foreign_ops_rejected(tmp_path):
    async def invoke(**_):
        return GptChatResult('{"ops":[{"frame_uuid":"0","fields":{}},{"frame_uuid":"0","fields":{}}]}', "unchanged-model")
    with pytest.raises(ValueError, match="missing, duplicate or foreign"):
        await recover_length_error(size_error(), request(tmp_path), invoke)


async def test_single_indivisible_unit_stops(tmp_path):
    kw = request(tmp_path)
    kw["input_paths"][0].write_text('{"frames":[{"uuid":"0"}]}')
    async def invoke(**_):
        pytest.fail("already-failed single unit must not repeat")
    with pytest.raises(GptApiError, match="too long"):
        await recover_length_error(size_error(), kw, invoke)


async def test_no_contract_does_not_guess_semantics(tmp_path):
    kw = request(tmp_path)
    kw.pop("xlsx_write_contract")
    async def invoke(**_):
        pytest.fail("no safe adapter")
    with pytest.raises(GptApiError, match="too long"):
        await recover_length_error(size_error(), kw, invoke)


async def test_common_chat_boundary_uses_adapter(tmp_path, monkeypatch):
    from app.services import gpt_api
    kw = request(tmp_path)
    sizes = []

    async def transport(**args):
        part = json.loads(args["input_paths"][0].read_text())["frames"]
        sizes.append(len(part))
        if len(part) > 2:
            raise size_error()
        return response(part)

    monkeypatch.setattr(gpt_api, "_chat_unscoped", transport)
    async def budget(_kwargs):
        return None, None
    monkeypatch.setattr(gpt_api, "_check_budget_before_call", budget)
    result = await gpt_api.chat(**kw)
    assert sizes == [4, 2, 2]
    assert len(json.loads(result.text)["ops"]) == 4
    again = await gpt_api.chat(**kw)
    assert sizes == [4, 2, 2]
    assert again.text == result.text


async def test_nested_size_splits_and_preserves_order(tmp_path):
    async def invoke(**args):
        part = json.loads(args["input_paths"][0].read_text())["frames"]
        if len(part) > 1:
            raise size_error()
        return response(part)
    result = await recover_length_error(size_error(), request(tmp_path), invoke)
    assert [o["frame_uuid"] for o in json.loads(result.text)["ops"]] == ["0", "1", "2", "3"]


@pytest.mark.parametrize("failure", [ValueError("schema"), RuntimeError("provider"),
    GptApiError("bad envelope", context={"error_kind": "provider_envelope"})])
async def test_any_recoverable_exception_splits(tmp_path, failure):
    sizes = []

    async def invoke(**args):
        part = json.loads(args["input_paths"][0].read_text())["frames"]
        sizes.append(len(part))
        if len(part) > 1:
            raise failure
        return response(part)

    result = await recover_length_error(failure, request(tmp_path), invoke)
    assert sizes == [2, 1, 1, 2, 1, 1]
    assert len(json.loads(result.text)["ops"]) == 4


async def test_successful_parent_malformed_json_splits(tmp_path, monkeypatch):
    from app.services import gpt_api
    sizes = []

    async def transport(**args):
        part = json.loads(args["input_paths"][0].read_text())["frames"]
        sizes.append(len(part))
        return GptChatResult("not JSON", "model") if len(part) > 1 else response(part)

    monkeypatch.setattr(gpt_api, "_chat_unscoped", transport)
    result = await gpt_api.chat(**request(tmp_path))
    assert sizes == [4, 2, 1, 1, 2, 1, 1]
    assert len(json.loads(result.text)["ops"]) == 4


async def test_explicit_adapter_validates_parent_and_ignores_depth_cap(tmp_path, monkeypatch):
    from app.services import gpt_api
    from app.services.llm_batch_recovery import BatchAdapter, use_batch_adapter
    sizes = []

    def validate(units, result):
        assert json.loads(result.text) == units

    async def transport(**args):
        units = json.loads(args["prompt"])
        sizes.append(len(units))
        return GptChatResult(json.dumps(units if len(units) == 1 else []), "model")

    adapter = BatchAdapter(list(range(16)),
        lambda units, original: {**original, "prompt": json.dumps(units), "auto_pack": False},
        validate,
        lambda results: GptChatResult(json.dumps([u for r in results for u in json.loads(r.text)]), "model"),
        checkpoint_dir=tmp_path, identity="explicit", max_depth=0)
    monkeypatch.setattr(gpt_api, "_chat_unscoped", transport)
    with use_batch_adapter(adapter):
        result = await gpt_api.chat(prompt=json.dumps(adapter.units))
    assert json.loads(result.text) == list(range(16))
    assert sizes.count(1) == 16
    assert sizes[0] == 16


@pytest.mark.parametrize("error", [asyncio.CancelledError(),
    GptApiError("auth", context={"status_code": 401}),
    GptApiError("filter", context={"error_kind": "provider_content_filter"})])
async def test_control_failures_do_not_split(tmp_path, error):
    async def invoke(**_):
        pytest.fail("control failures must not invoke transport")

    with pytest.raises(type(error)):
        await recover_length_error(error, request(tmp_path), invoke)


async def test_singleton_split_marker_never_recurses(tmp_path):
    from app.services.llm_batch_recovery import batch_adapter
    kw = request(tmp_path)
    kw["input_paths"][0].write_text('{"frames":[{"uuid":"0"}]}')
    adapter = batch_adapter(kw)
    digest = hashlib.sha256(json.dumps({"identity": adapter.identity, "units": adapter.units},
        ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    adapter.checkpoint_dir.mkdir(parents=True)
    (adapter.checkpoint_dir / f"result-{digest}.json").write_text('{"split":true}')

    async def invoke(**_):
        pytest.fail("singleton split marker must not recurse")

    with pytest.raises(ValueError, match="leaf"):
        await recover_length_error(ValueError("leaf"), kw, invoke)


async def test_recovery_children_keep_provider_route(tmp_path, monkeypatch):
    from app.services import gpt_api

    async def transport(**_):
        raise GptApiError("provider down", context={"retryable": True})

    def fallback(*_):
        pytest.fail("semantic children must not change provider route")

    monkeypatch.setattr(gpt_api, "_chat_unscoped", transport)
    monkeypatch.setattr(gpt_api, "provider_fallback", fallback)
    with pytest.raises(GptApiError, match="provider down"):
        await gpt_api.chat(**request(tmp_path))


async def test_conflicting_global_json_is_not_merged(tmp_path):
    async def invoke(**args):
        part = json.loads(args["input_paths"][0].read_text())["frames"]
        result = response(part)
        payload = json.loads(result.text)
        payload["scenes"] = [part[0]["uuid"]]
        result.text = json.dumps(payload)
        return result

    with pytest.raises(ValueError, match="conflicting global output scenes"):
        await recover_length_error(ValueError("parent"), request(tmp_path), invoke)


async def test_legacy_helper_singleton_has_one_transport_attempt(tmp_path, monkeypatch):
    from app.services import gpt_api
    kw = request(tmp_path)
    kw["input_paths"][0].write_text('{"frames":[{"uuid":"0"}]}')
    calls = []

    async def transport(**args):
        calls.append(args)
        raise ValueError("singleton invalid")

    monkeypatch.setattr(gpt_api, "_chat_unscoped", transport)
    with pytest.raises(ValueError, match="singleton invalid"):
        await gpt_api._chat_adaptive_1_2_4(**kw, accompanying="", system=None,
            history=None, temperature=None, timeout=None, max_retries=None, pack_kind=None)
    assert len(calls) == 1
