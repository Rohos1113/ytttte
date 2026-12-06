import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.plan_cinema.location_geography import GeographyError, load_or_freeze_geography


def test_freezes_canonical_json_and_loads_without_mutation(tmp_path):
    path = tmp_path / "nested" / "geography.json"
    proposed = {"дом": "Окно на севере, дверь на востоке."}
    snapshot = load_or_freeze_geography(path, proposed)
    assert snapshot == {"schema_version": 1, "locations": {
        "дом": {"revision": 1, "facts": proposed["дом"]},
    }}
    assert json.loads(path.read_text(encoding="utf-8")) == snapshot
    before = path.read_bytes()
    assert load_or_freeze_geography(path, {"дом": "Окно на юге", "магазин": "Новый"}) == snapshot
    assert path.read_bytes() == before
    snapshot["locations"]["дом"]["facts"] = "local mutation"
    assert load_or_freeze_geography(path, {})["locations"]["дом"]["facts"] == proposed["дом"]
    assert not list(path.parent.glob("*.tmp"))


@pytest.mark.parametrize("raw", [
    "bad json", "[]", '{}', '{"schema_version":true,"locations":{}}',
    '{"schema_version":2,"locations":{}}',
    '{"schema_version":1,"locations":{"дом":{"revision":true,"facts":"text"}}}',
    '{"schema_version":1,"locations":{"дом":{"revision":1,"facts":[]}}}',
])
def test_corrupt_snapshot_fails_closed_without_overwrite(tmp_path, raw):
    path = tmp_path / "geo.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(GeographyError):
        load_or_freeze_geography(path, {"дом": "replacement"})
    assert path.read_text(encoding="utf-8") == raw


@pytest.mark.parametrize("proposed", [{"": "facts"}, {" x ": "facts"}, {"дом": " "}, {"дом": []}, []])
def test_invalid_proposal_never_publishes(tmp_path, proposed):
    path = tmp_path / "geo.json"
    with pytest.raises(GeographyError):
        load_or_freeze_geography(path, proposed)
    assert not path.exists()


def test_empty_initial_snapshot_stays_frozen(tmp_path):
    path = tmp_path / "geo.json"
    snapshot = load_or_freeze_geography(path, {})
    assert snapshot == {"schema_version": 1, "locations": {}}
    assert load_or_freeze_geography(path, {"new": "facts"}) == snapshot


def test_concurrent_initializers_share_one_complete_snapshot(tmp_path):
    path = tmp_path / "geo.json"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda facts: load_or_freeze_geography(path, {"дом": facts}), ["north", "south"]))
    assert results[0] == results[1]
    assert results[0]["locations"]["дом"]["facts"] in {"north", "south"}
    assert json.loads(path.read_text(encoding="utf-8")) == results[0]
    assert not list(tmp_path.glob("*.tmp"))
