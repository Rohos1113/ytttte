import json

from app.services.plan_cinema.camera_recovery import extract_complete_camera_rows


def payload(rows):
    return json.dumps({"шоты": rows}, ensure_ascii=False)


def test_full_root_array_and_field_order():
    assert extract_complete_camera_rows(payload([{"shot_id": "S1", "ракурс": {"x": "}"}}, {"shot_id": "S2"}])) == [
        {"shot_id": "S1", "ракурс": {"x": "}"}}, {"shot_id": "S2"}
    ]


def test_fenced_and_leading_whitespace():
    assert extract_complete_camera_rows("\n```json\n" + payload([{"shot_id": "S1"}]) + "\n```\n") == [{"shot_id": "S1"}]


def test_truncated_mid_object_returns_only_complete_rows():
    text = '{"шоты":[' + json.dumps({"shot_id": "S1"}, ensure_ascii=False)
    text += ',' + json.dumps({"shot_id": "S2"}, ensure_ascii=False) + ',{"shot_id":"S3"'
    assert extract_complete_camera_rows(text) == [{"shot_id": "S1"}, {"shot_id": "S2"}]
    assert extract_complete_camera_rows('{"шоты":[{"shot_id":"S1"},') == [{"shot_id": "S1"}]


def test_embedded_braces_and_shot_id_strings_not_regex_scanned():
    text = '{"шоты":[{"shot_id":"fake {\\\"shot_id\\\":\\\"S99\\\"}","note":"}"}]}'
    assert extract_complete_camera_rows(text)[0]["shot_id"].startswith("fake {")
    assert extract_complete_camera_rows('{"meta":{"shot_id":"S1"}}') == []


def test_nonrow_nested_values_are_not_promoted():
    assert extract_complete_camera_rows('{"шоты":[{"nested":[{"shot_id":"N"}]}]}') == [{"nested": [{"shot_id": "N"}]}]


def test_gateway_tail_or_missing_prefix_fails_closed():
    assert extract_complete_camera_rows("gateway: " + payload([{"shot_id": "S1"}])) == []
    assert extract_complete_camera_rows(payload([{"shot_id": "S1"}]) + " trailing") == [{"shot_id": "S1"}]
    assert extract_complete_camera_rows('{"шоты": [{"shot_id":"S1"}]') == [{"shot_id": "S1"}]


def test_duplicate_rows_are_returned_for_caller_schema_policy():
    rows = extract_complete_camera_rows(payload([{"shot_id": "S1"}, {"shot_id": "S1"}]))
    assert [row["shot_id"] for row in rows] == ["S1", "S1"]
