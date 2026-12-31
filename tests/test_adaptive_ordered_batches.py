from pathlib import Path

import pytest

from app.services.adaptive_batching import adaptive_ordered_batches
from app.services.plan_cinema.adaptive_shots import renumber_shots


class ProviderError(RuntimeError):
    def __init__(self, kind):
        self.context = {"error_kind": kind}


async def test_split_merge_and_resume(tmp_path: Path):
    calls = []

    async def call(units, prior):
        calls.append(list(units))
        if len(units) > 2:
            raise ProviderError("provider_response_too_long")
        return list(units)

    expected = [[1, 2], [3, 4]]
    assert await adaptive_ordered_batches([1, 2, 3, 4], call=call, checkpoint_dir=tmp_path) == expected
    assert calls == [[1, 2, 3, 4], [1, 2], [3, 4]]
    calls.clear()
    assert await adaptive_ordered_batches([1, 2, 3, 4], call=call, checkpoint_dir=tmp_path) == expected
    assert calls == []


async def test_successful_child_survives_failed_sibling(tmp_path: Path):
    calls = []
    fail = True

    async def call(units, prior):
        calls.append(units)
        if len(units) > 1:
            raise ProviderError("provider_response_too_long")
        if units == [2] and fail:
            raise RuntimeError("connection interrupted")
        return units

    with pytest.raises(RuntimeError, match="connection interrupted"):
        await adaptive_ordered_batches([1, 2], call=call, checkpoint_dir=tmp_path)
    fail = False
    calls.clear()
    assert await adaptive_ordered_batches([1, 2], call=call, checkpoint_dir=tmp_path) == [[1], [2]]
    assert calls == [[2]]


async def test_safety_filter_is_not_split():
    calls = []

    async def call(units, prior):
        calls.append(units)
        raise ProviderError("provider_content_filter")

    with pytest.raises(ProviderError):
        await adaptive_ordered_batches([1, 2, 3], call=call)
    assert calls == [[1, 2, 3]]


async def test_minimum_unit_has_explicit_failure():
    async def call(units, prior):
        raise ProviderError("provider_response_too_long")

    with pytest.raises(RuntimeError, match="минимальная логическая"):
        await adaptive_ordered_batches([1], call=call)


@pytest.mark.parametrize("error", [ValueError("invalid JSON"), RuntimeError("validator rejected")])
async def test_every_rejected_portion_halves_to_single_units(error):
    calls = []

    async def call(units, prior):
        calls.append(list(units))
        if len(units) > 1:
            raise error
        return list(units)

    result = await adaptive_ordered_batches(list(range(17)), call=call, max_depth=1)
    assert result == [[i] for i in range(17)]
    assert len(calls) == 33
    assert calls[0] == list(range(17))
    assert calls[1] == list(range(9))


async def test_previously_failed_single_unit_is_still_attempted():
    async def call(units, prior):
        return units

    assert await adaptive_ordered_batches([1], call=call, initial_oversize=True) == [[1]]


@pytest.mark.parametrize("kind", ["budget", "no_key", "provider_content_filter"])
async def test_terminal_controls_never_spawn_children(kind):
    calls = []

    async def call(units, prior):
        calls.append(units)
        raise ProviderError(kind)

    with pytest.raises(ProviderError):
        await adaptive_ordered_batches([1, 2], call=call)
    assert calls == [[1, 2]]


async def test_proactive_pairs_are_sequential_and_resume_with_prior(tmp_path):
    calls = []
    fail = True

    async def call(units, prior):
        calls.append((units, prior))
        assert prior == [list(range(start, start + 2)) for start in range(1, units[0], 2)]
        if fail and units == [5, 6]:
            class BudgetExceeded(RuntimeError):
                pass
            raise BudgetExceeded("stop")
        return units

    with pytest.raises(RuntimeError, match="stop"):
        await adaptive_ordered_batches(list(range(1, 7)), call=call, checkpoint_dir=tmp_path,
                                       max_batch_size=2)
    assert [units for units, _ in calls] == [[1, 2], [3, 4], [5, 6]]
    fail = False
    calls.clear()
    assert await adaptive_ordered_batches(list(range(1, 7)), call=call, checkpoint_dir=tmp_path,
                                         max_batch_size=2) == [[1, 2], [3, 4], [5, 6]]
    assert calls == [([5, 6], [[1, 2], [3, 4]])]


@pytest.mark.parametrize("size", [0, -1, True, 1.5])
async def test_invalid_batch_cap_is_rejected(size):
    async def call(units, prior):
        pytest.fail("invalid cap must fail before call")

    with pytest.raises(ValueError, match="positive integer"):
        await adaptive_ordered_batches([1], call=call, max_batch_size=size)


async def test_proactive_pair_rejection_only_splits_that_pair():
    calls = []

    async def call(units, prior):
        calls.append(units)
        if units == [3, 4]:
            raise ValueError("invalid result")
        return units

    assert await adaptive_ordered_batches(list(range(1, 7)), call=call, max_batch_size=2) == [
        [1, 2], [3], [4], [5, 6]]
    assert calls == [[1, 2], [3, 4], [3], [4], [5, 6]]


def test_shot_ids_are_renumbered_without_touching_dialogue_or_logic_ids():
    source = [{"id": "S14-K1", "порядок": 1, "логика_ids": [6], "реплики_ids": [3],
               "съемка": {"стык": {"следующий": "S14-K2"}}},
              {"id": "S14-K2", "порядок": 2, "логика_ids": [7], "реплики_ids": []}]
    result = renumber_shots(source, 14, 5)
    assert [row["id"] for row in result] == ["S14-K6", "S14-K7"]
    assert result[0]["съемка"]["стык"]["следующий"] == "S14-K7"
    assert result[0]["логика_ids"] == [6]
    assert result[0]["реплики_ids"] == [3]
    assert source[0]["id"] == "S14-K1"
