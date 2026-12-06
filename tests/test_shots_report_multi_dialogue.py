import copy

from app.services.plan_cinema.report import _shots_table


def test_all_source_replicas_and_recipients_render_exact_order_escaped():
    shot = {"реплики": [
        {"кто": "c01", "текст": "  <Да>\nнет  ", "адресат": "c02<script>"},
        {"кто": "c02", "текст": "Ответ & вопрос?", "эмоция": "тихо"},
        {"кто": "c01", "текст": "  <Да>\nнет  "},
    ], "говорит": "STALE", "реплика": "LEGACY STALE"}
    before = copy.deepcopy(shot)
    rendered = _shots_table([shot])
    assert rendered.count("c01") == 2
    assert rendered.count("  &lt;Да&gt;\nнет  ") == 2
    assert "c01 → c02&lt;script&gt;" in rendered
    assert rendered.index("c01") < rendered.index("c02: «Ответ &amp; вопрос?")
    assert "<script>" not in rendered and "LEGACY STALE" not in rendered
    assert 'white-space:pre-wrap' in rendered
    assert shot == before


def test_legacy_single_replica_fallback_preserves_whitespace_and_escaping():
    rendered = _shots_table([{"говорит": "c03", "реплика": "  Старый\nтекст <x> "}])
    assert "c03: «  Старый\nтекст &lt;x&gt; »" in rendered


def test_explicit_empty_replicas_not_replaced_by_stale_legacy_text():
    rendered = _shots_table([{"реплики": [], "говорит": "c99", "реплика": "STALE"}])
    assert "STALE" not in rendered and "c99" not in rendered


def test_malformed_replica_item_does_not_hide_other_source_lines():
    rendered = _shots_table([{"реплики": [None, {"кто": "c01", "текст": "Точно."}]}])
    assert "c01: «Точно.»" in rendered
