from app.services.plan_cinema.nodes import _audit_compact_shot


def test_audit_compact_shot_includes_positions_and_poses():
    shot = {
        "id": "S1-K1",
        "действие": "c01 идёт к двери.",
        "кто_где": "c01 — у западной стены, слева от двери.",
        "позы": "c01 стоит лицом к двери, правая рука опущена.",
        "пространство": {"initial": {}, "changes": []},
        "съемка": {"точность": "одна картинка"},
    }
    compact = _audit_compact_shot(shot)
    assert compact["кто_где"] == shot["кто_где"]
    assert compact["позы"] == shot["позы"]
    assert compact["действие"] == shot["действие"]
    assert compact["пространство"] == shot["пространство"]
    assert compact["съемка"] == shot["съемка"]
