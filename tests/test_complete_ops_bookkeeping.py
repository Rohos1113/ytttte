import pytest

from app.services.ai_result_io import parse_json_object


def test_complete_ops_before_unfinished_bookkeeping():
    assert parse_json_object('{"ops":[{"frame_uuid":"a","fields":{"text":"a\\nb"}}],"z_end_turn_review":"') == {"ops":[{"frame_uuid":"a","fields":{"text":"a\nb"}}]}


def test_raw_newline_preserves_content_and_quoted_braces():
    assert parse_json_object('{"ops":[{"fields":{"text":"line1\nline2 } {"}}]}')["ops"][0]["fields"]["text"] == 'line1\nline2 } {'


@pytest.mark.parametrize('text', [
    '{"ops":[{"fields":{"text":"unfinished',
    '{"ops":[{"fields": {broken}}],"z_end_turn_review":"',
    '{"ops":[],"unrelated":"unfinished',
    '{"ops":[],"required_output":42,"z_end_turn_review":"',
])
def test_incomplete_ops_or_unrelated_malformed_still_fails(text):
    with pytest.raises(ValueError):
        parse_json_object(text)
