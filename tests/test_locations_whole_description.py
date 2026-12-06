from app.services.plan_cinema.spatial_planning import plan_problems


def test_whole_location_description_without_zones_is_accepted():
    plan = {"locations": {"shop": {
        "id": "shop", "revision": 1,
        "description": "Весь магазин сверху: вход внизу, прилавок напротив, полки слева; между ними свободный проход.",
    }}, "scenes": {"1": {"location_id": "shop", "initial_state": {}}}}
    assert plan_problems(plan, [{"номер": 1}]) == []
    plan["locations"]["shop"]["zones"] = []
    assert plan_problems(plan, [{"номер": 1}])


def test_empty_whole_location_description_is_rejected():
    plan = {"locations": {"shop": {"id": "shop", "revision": 1, "description": " "}},
            "scenes": {"1": {"location_id": "shop", "initial_state": {}}}}
    assert plan_problems(plan, [{"номер": 1}])
