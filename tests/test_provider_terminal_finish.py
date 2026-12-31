"""Provider-declared stops cannot be accepted as successful JSON responses."""
import pytest

from app.services.gpt_api import GptApiError, _parse_choice


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ('{"кадры":[{"id":"S14-K13"}回复过长，这次没有返回。', "provider_response_too_long"),
        ('{"кадры":[', "provider_content_filter"),
        ("", "provider_content_filter"),
    ],
)
def test_provider_terminal_finish_is_not_success_or_generic_json(text, kind):
    with pytest.raises(GptApiError) as caught:
        _parse_choice({"choices": [{"message": {"content": text}, "finish_reason": "content_filter"}]})
    assert caught.value.context["error_kind"] == kind
    assert caught.value.context["finish_reason"] == "content_filter"
    assert caught.value.retryable is False
    assert caught.value.context["partial_chars"] == len(text)


def test_normal_finish_still_returns_text():
    assert _parse_choice({"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}) == ("{}", "stop")
