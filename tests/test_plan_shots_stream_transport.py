import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from app.services import gpt_api
from app.services.shot_stream_context import shot_stream_path, shotstream


def delta(content=None, finish=None):
    return "data: " + json.dumps({"choices": [{"delta": {"content": content}, "finish_reason": finish}]})


async def invoke(folder, monkeypatch, entries, *, observe=None):
    class Response:
        status_code = 200
        headers = {}

        async def aiter_lines(self):
            for entry in entries:
                if observe:
                    observe()
                if isinstance(entry, BaseException):
                    raise entry
                yield entry

    class Client:
        @asynccontextmanager
        async def stream(self, method, url, **kwargs):
            assert kwargs["json"]["stream"] is True
            yield Response()

    @asynccontextmanager
    async def client(**kwargs):
        yield Client()

    async def forbidden(**kwargs):
        pytest.fail("nonstream fallback must not run")

    monkeypatch.setattr(gpt_api, "_async_client", client)
    monkeypatch.setattr(gpt_api, "_chat_completions_nostream", forbidden)
    with shotstream(folder):
        return await gpt_api._chat_completions_stream_impl(
            url="https://test.invalid/chat/completions", headers={}, body={}, timeout=600,
            use_model="test-model",
        )


def state(folder):
    return json.loads(next(folder.glob("*.json")).read_text(encoding="utf-8"))


async def test_done_journals_complete_and_flushes_each_chunk(tmp_path, monkeypatch):
    seen = []

    def observe():
        paths = list(tmp_path.glob("*.txt"))
        if paths:
            seen.append(paths[0].read_text(encoding="utf-8"))

    result = await invoke(tmp_path, monkeypatch, [delta("{\"ops\":"), delta("[]}"), "data: [DONE]"], observe=observe)
    assert result.text == '{"ops":[]}'
    assert '{"ops":' in seen
    assert state(tmp_path)["complete"] is True
    assert "[DONE]" in next(tmp_path.glob("*.sse")).read_text(encoding="utf-8")


@pytest.mark.parametrize("error", [httpx.ReadError("disconnect"), asyncio.CancelledError()])
async def test_interrupt_preserves_partial_never_complete(tmp_path, monkeypatch, error):
    with pytest.raises(type(error)):
        await invoke(tmp_path, monkeypatch, [delta('{"ops":['), error])
    assert state(tmp_path)["complete"] is False
    assert next(tmp_path.glob("*.txt")).read_text(encoding="utf-8") == '{"ops":['
    assert shot_stream_path() is None


@pytest.mark.parametrize("entries", [
    [delta("hello")], [delta('{"ops":['), "data: [DONE]"],
    [delta("hello", "length"), "data: [DONE]"], ["data: [DONE]"],
])
async def test_incomplete_never_accepted(tmp_path, monkeypatch, entries):
    with pytest.raises((gpt_api.GptApiError, ValueError)):
        await invoke(tmp_path, monkeypatch, entries)
    assert state(tmp_path)["complete"] is False


async def test_successful_finish_at_clean_eof(tmp_path, monkeypatch):
    result = await invoke(tmp_path, monkeypatch, [delta("hello", "stop")])
    assert result.text == "hello"
    assert state(tmp_path)["complete"] is True


async def test_repeated_attempts_do_not_overwrite(tmp_path, monkeypatch):
    for _ in range(2):
        await invoke(tmp_path, monkeypatch, [delta("hello"), "data: [DONE]"])
    assert len(list(tmp_path.glob("*.json"))) == 2
    assert len(list(tmp_path.glob("*.sse"))) == 2


@pytest.mark.parametrize("enabled", [False, True])
async def test_pay52_route_opt_in_only(tmp_path, monkeypatch, enabled):
    from app.services.llm_override import NodeLlmOverride, use_override
    from app.settings import settings

    monkeypatch.setattr(settings, "pay52_gpt_key", "not-real")
    monkeypatch.setattr(settings, "pay52_base_url", "https://test.invalid/v1")
    called = []

    async def transport(**kwargs):
        called.append("stream" if shot_stream_path() is not None else "plain")
        return gpt_api.GptChatResult(text="hello", model=kwargs["use_model"], finish_reason="stop", usage={}, raw={})

    async def stream(**kwargs):
        assert enabled
        return await transport(**kwargs)

    async def plain(**kwargs):
        assert not enabled
        return await transport(**kwargs)

    monkeypatch.setattr(gpt_api, "_chat_completions_stream", stream)
    monkeypatch.setattr(gpt_api, "_chat_completions_plain", plain)
    monkeypatch.setattr(gpt_api, "_check_served_model", lambda *a, **kw: None)
    override = NodeLlmOverride(model_id="gpt-6.1-sol", channel="stable", kind="text", provider="52pay", label="test")
    with use_override(override):
        if enabled:
            with shotstream(tmp_path):
                await gpt_api._chat_unscoped(prompt="unchanged", timeout=600, max_retries=0, auto_pack=False, volume_complete=False)
        else:
            await gpt_api._chat_unscoped(prompt="unchanged", timeout=600, max_retries=0, auto_pack=False, volume_complete=False)
    assert called == ["stream" if enabled else "plain"]


def message(content, finish="stop"):
    return "data: " + json.dumps({"id": "final", "model": "test-model", "choices": [{
        "message": {"content": content}, "finish_reason": finish,
    }]})


@pytest.mark.parametrize("snapshot", ['{"ops":[]}', '{"ops":[],"corrected":true}'])
async def test_final_message_is_canonical_snapshot(tmp_path, monkeypatch, snapshot):
    original = '{"ops":[]}'
    lines = [delta(original), message(snapshot), delta(None, "stop"),
             'data: {"choices": [], "usage": {"total_tokens": 42}}', "data: [DONE]"]
    text, finish, metadata = gpt_api.parse_chat_completions_sse_lines(lines)
    assert text == snapshot
    assert json.loads(text)["ops"] == []
    assert finish == "stop"
    assert metadata["id"] == "final"
    assert metadata["usage"]["total_tokens"] == 42
    result = await invoke(tmp_path, monkeypatch, lines)
    assert result.text == snapshot
    assert next(tmp_path.glob("*.txt")).read_text(encoding="utf-8") == snapshot
    assert state(tmp_path)["complete"] is True


def test_standalone_snapshot_and_repeated_deltas():
    assert gpt_api.parse_chat_completions_sse_lines([message("canonical")])[0] == "canonical"
    assert gpt_api.parse_chat_completions_sse_lines([delta("same"), delta("same")])[0] == "samesame"


async def test_shot_stream_decodes_each_line_once(tmp_path, monkeypatch):
    original = gpt_api._chat_sse_obj
    count = 0

    def counted(raw):
        nonlocal count
        count += 1
        return original(raw)

    monkeypatch.setattr(gpt_api, "_chat_sse_obj", counted)
    lines = [delta("x") for _ in range(1000)] + [message("x" * 1000), "data: [DONE]"]
    result = await invoke(tmp_path, monkeypatch, lines)
    assert result.text == "x" * 1000
    assert count == len(lines)


def test_context_nested_and_restored(tmp_path):
    assert shot_stream_path() is None
    with shotstream(tmp_path):
        assert shot_stream_path() == tmp_path
        with shotstream(tmp_path / "scene2"):
            assert shot_stream_path() == tmp_path / "scene2"
        assert shot_stream_path() == tmp_path
    assert shot_stream_path() is None
