from unittest.mock import AsyncMock

import pytest

from app.services import gpt_api, llm_ledger


@pytest.mark.parametrize('text,kind', [('partial回复过长，这次没有返回。','provider_response_too_long'),('refused','provider_content_filter')])
async def test_transport_stream_result_rejected_before_success_ledger(monkeypatch,text,kind):
    record=AsyncMock()
    monkeypatch.setattr(llm_ledger,'record',record)
    result=gpt_api.GptChatResult(text=text,model='gpt-6.1-sol',finish_reason='content_filter')
    with pytest.raises(gpt_api.GptApiError) as caught:
        await gpt_api._record_transport_call(AsyncMock(return_value=result),url='https://example.test/v1/chat/completions',use_model='gpt-6.1-sol',endpoint='chat')
    assert caught.value.context['error_kind']==kind
    assert caught.value.context['retryable'] is False
    assert record.await_args.kwargs['error_kind']==kind


def test_success_log_does_not_accept_filtered_result():
    with pytest.raises(gpt_api.GptApiError):
        gpt_api._log_chat_finished(provider_label='test',use_model='gpt-6.1-sol',attempt=1,result=gpt_api.GptChatResult(text='回复过长',model='gpt-6.1-sol',finish_reason='content_filter'))
