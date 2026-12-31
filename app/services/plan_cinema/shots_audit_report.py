"""HTML-отчёт ноды «Проверка Шотов» (код, без GPT)."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

REPORT_NAME = "shots-audit-report.html"


def report_path(project: Any) -> Path:
    return Path(project.data_dir) / "reports" / REPORT_NAME


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _angle_parts(angle: Any) -> tuple[str, str]:
    if not isinstance(angle, dict):
        return "—", "—"
    return str(angle.get("горизонтальный") or "—"), str(angle.get("вертикальный") or "—")


def _angle_inline(angle: Any) -> str:
    h, v = _angle_parts(angle)
    parts = []
    if h and h != "не применяется":
        parts.append(h)
    if v and v != "на уровне объекта":
        parts.append(v)
    return " / ".join(parts)


def _movement_short(value: Any) -> str:
    text = _text(value)
    if not text:
        return "—"
    if text.lower().startswith("удержание"):
        return "неподвижна"
    return text if len(text) <= 110 else text[:107] + "…"


def _visible_text(shot: dict[str, Any]) -> str:
    cam = shot.get("съемка") or {}
    start = cam.get("начало") or {}
    end = cam.get("конец") or {}
    a = [str(x.get("код")) for x in (start.get("видимые") or []) if isinstance(x, dict)]
    b = [str(x.get("код")) for x in (end.get("видимые") or []) if isinstance(x, dict)]
    if a or b:
        return (" / ".join(a) if a else "—") + " → " + (" / ".join(b) if b else "—")
    return "—"


def _action_short(value: Any) -> str:
    text = _text(value)
    return text if len(text) <= 190 else text[:187] + "…"


def _shot_short(shot: dict[str, Any]) -> str:
    cam = shot.get("съемка") or {}
    start = cam.get("начало") or {}
    kid = str(shot.get("id") or "").split("-")[-1]
    text = f"{kid} {start.get('план') or '—'}"
    angle = _angle_inline(start.get("ракурс"))
    if angle:
        text += f" [{angle}]"
    if cam.get("точность") == "старт/конец":
        end = cam.get("конец") or {}
        text += f" → {end.get('план') or '—'}"
        end_angle = _angle_inline(end.get("ракурс"))
        if end_angle:
            text += f" [{end_angle}]"
    return text


def _items_table(scenes: list[dict[str, Any]]) -> str:
    names: dict[str, str] = {}
    scenes_by_code: dict[str, set[int]] = {}
    shots_by_code: dict[str, int] = {}
    for scene in scenes:
        for card in scene.get("пространственные_кадры") or []:
            for side in ("до", "после"):
                for item in ((card.get(side) or {}).get("предметы") or []):
                    if isinstance(item, dict) and item.get("код"):
                        code = str(item["код"])
                        names.setdefault(code, _text(item.get("название")) or code)
                        scenes_by_code.setdefault(code, set()).add(int(scene.get("номер") or 0))
        for shot in scene.get("кадры") or []:
            for code in shot.get("предметы") or []:
                code = str(code)
                shots_by_code[code] = shots_by_code.get(code, 0) + 1
                scenes_by_code.setdefault(code, set()).add(int(scene.get("номер") or 0))
    if not names:
        return '<p class="muted">Кодов предметов в карточках нет.</p>'
    rows = []
    for code in sorted(names):
        rows.append(
            "<tr><td class=\"id\">{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                _esc(code),
                _esc(names[code]),
                _esc(", ".join(str(x) for x in sorted(scenes_by_code.get(code, set())))),
                shots_by_code.get(code, 0),
            )
        )
    return (
        "<table><thead><tr><th>Код</th><th>Название</th><th>Сцены</th>"
        "<th>Кадров с кодом</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _repairs_table(repairs: list[dict[str, Any]]) -> str:
    if not repairs:
        return '<p class="muted">Исправлений нет.</p>'
    rows = []
    for row in repairs:
        rows.append(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                _esc(row.get("сцена") or "—"),
                _esc(row.get("кадр") or "—"),
                _esc(row.get("поле") or "—"),
                _esc(row.get("было") or "—"),
                _esc(row.get("стало") or "—"),
                _esc(row.get("почему") or "—"),
            )
        )
    return (
        "<table><thead><tr><th>Сцена</th><th>Кадр</th><th>Поле</th>"
        "<th>Было</th><th>Стало</th><th>Почему</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _unresolved_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return '<p class="muted">Нерешённых замечаний нет.</p>'
    html_rows = []
    for row in rows:
        html_rows.append(
            "<tr><td>{}</td><td>{}</td></tr>".format(
                _esc(row.get("сцена") or "—"),
                _esc(row.get("проблема") or row.get("причина") or json.dumps(row, ensure_ascii=False)),
            )
        )
    return (
        "<table><thead><tr><th>Сцена</th><th>Замечание</th></tr></thead><tbody>"
        + "".join(html_rows)
        + "</tbody></table>"
    )


def _scene_camera(scene: dict[str, Any]) -> str:
    shots = scene.get("кадры") or []
    if not shots:
        return '<p class="muted">Кадров нет.</p>'
    sequence = " → ".join(_shot_short(shot) for shot in shots)
    rows = []
    for shot in shots:
        cam = shot.get("съемка") or {}
        start = cam.get("начало") or {}
        end = cam.get("конец") or {}
        h, v = _angle_parts(start.get("ракурс"))
        eh, ev = _angle_parts(end.get("ракурс")) if end else ("—", "—")
        pair = cam.get("точность") == "старт/конец"
        splice = cam.get("стык") or {}
        next_id = splice.get("следующий")
        cut = (
            f"→ {_esc(next_id)}<br><span class=\"angle\">{_esc(splice.get('тип') or '—')}</span>"
            if next_id else "конец сцены"
        )
        rows.append(
            "<tr{cls}><td class=\"id\">{id}</td><td>{logic}</td><td>{badge}</td>"
            "<td><b>{plan}</b><br><span class=\"angle\">{h} / {v}</span></td>"
            "<td>{end}</td><td title=\"{movement}\">{movement_short}</td>"
            "<td>{visible}</td><td>{cut}</td><td class=\"act\" title=\"{action}\">{action_short}</td></tr>".format(
                cls=' class="pairrow"' if pair else "",
                id=_esc(shot.get("id")),
                logic=_esc(", ".join(str(x) for x in (shot.get("логика_ids") or []))),
                badge='<span class="badge pair">старт/конец</span>' if pair else '<span class="badge single">одна картинка</span>',
                plan=_esc(start.get("план") or "—"),
                h=_esc(h),
                v=_esc(v),
                end=(
                    "<b>{}</b><br><span class=\"angle\">{} / {}</span>".format(
                        _esc(end.get("план") or "—"), _esc(eh), _esc(ev)
                    ) if end else "—"
                ),
                movement=_esc(_text(cam.get("движение"))),
                movement_short=_esc(_movement_short(cam.get("движение"))),
                visible=_esc(_visible_text(shot)),
                cut=cut,
                action=_esc(_text(shot.get("действие"))),
                action_short=_esc(_action_short(shot.get("действие"))),
            )
        )
    return (
        f'<p class="seq"><b>Последовательность:</b> {_esc(sequence)}</p>'
        '<div class="table-wrap"><table class="shots"><thead><tr>'
        "<th>Кадр</th><th>Логика</th><th>Точность</th><th>Старт: план / ракурс</th>"
        "<th>Конец</th><th>Движение</th><th>Видимые</th><th>Стык</th><th>Акцент</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
    )


def build_report(project: Any, payload: dict[str, Any]) -> str:
    scenes = payload.get("сцены") or []
    before = payload.get("итоги_до") or {}
    after = payload.get("итоги_после") or {}
    title = getattr(project, "title", None) or f"Проект {getattr(project, 'id', '?')}"
    created = payload.get("создан") or datetime.now().isoformat()
    cards = f"""
<div class="cards">
<div class="card"><b>{after.get('кадров', 0)}</b><span>кадров / {len(scenes)} сцен</span></div>
<div class="card"><b>{before.get('пар', 0)} → {after.get('пар', 0)}</b><span>пар «старт/конец»</span></div>
<div class="card"><b>{before.get('статичных', 0)} → {after.get('статичных', 0)}</b><span>статичных кадров</span></div>
<div class="card"><b>{before.get('движущихся', 0)} → {after.get('движущихся', 0)}</b><span>кадров с движением</span></div>
<div class="card"><b>{payload.get('исправлений', 0)}</b><span>исправлений</span></div>
<div class="card"><b>{payload.get('нерешённых', 0)}</b><span>нерешённых замечаний</span></div>
</div>"""
    findings = f"""
<div class="callout"><b>До проверки:</b> пар {before.get('пар', 0)}, статичных {before.get('статичных', 0)}, движущихся {before.get('движущихся', 0)}, непрерывных переходов {before.get('непрерывных_переходов', 0)}. Дубли надетых предметов: {before.get('дублей_надетых_предметов', 0)}. Недостающих переходов: {before.get('недостающих_переходов', 0)}.</div>
<div class="callout good"><b>После проверки:</b> пар {after.get('пар', 0)}, статичных {after.get('статичных', 0)}, движущихся {after.get('движущихся', 0)}, непрерывных переходов {after.get('непрерывных_переходов', 0)}. Дубли надетых предметов: {after.get('дублей_надетых_предметов', 0)}. Недостающих переходов: {after.get('недостающих_переходов', 0)}.</div>"""
    scene_sections = []
    for scene in scenes:
        n = scene.get("номер")
        scene_sections.append(
            f'<section class="scene" id="scene-{n}"><h3>Сцена {n} — {_esc(scene.get("место") or "")}'
            f' <span class="muted">({len(scene.get("кадры") or [])} кадров)</span></h3>'
            f'{_scene_camera(scene)}</section>'
        )
    body = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Проверка Шотов — {_esc(title)}</title>
<style>
:root{{--ink:#1d2320;--muted:#6c756f;--line:#d8d5cc;--paper:#f7f4ec;--card:#fffdf7;--good:#2f5d3a;--bad:#8f1d1d;}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--paper);color:var(--ink);font-family:Georgia,'Times New Roman',serif;line-height:1.45}}
header{{background:#1d2320;color:#f7f4ec;padding:26px 32px 20px}}
header h1{{margin:0 0 8px;font-size:26px;font-weight:600}}
header p{{margin:4px 0;color:#cfc9bb;font-family:'Segoe UI',Arial,sans-serif;font-size:13px}}
main{{max-width:1500px;margin:0 auto;padding:22px 28px 60px}}
h2{{font-size:22px;margin:30px 0 10px;border-bottom:2px solid var(--line);padding-bottom:6px}}
h3{{font-size:18px;margin:24px 0 8px}}
code{{font-family:Consolas,monospace;font-size:.92em;background:#ece8dd;padding:1px 5px;border-radius:4px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:14px 0 16px}}
.card{{background:var(--card);border:1px solid var(--line);padding:10px 12px;border-radius:8px}}
.card b{{display:block;font-size:23px;line-height:1.1}}
.card span{{display:block;font-family:'Segoe UI',Arial,sans-serif;font-size:12px;color:var(--muted);margin-top:4px}}
.callout{{background:#fff8e8;border-left:4px solid #8a4b12;padding:10px 14px;margin:10px 0;border-radius:0 6px 6px 0;font-family:'Segoe UI',Arial,sans-serif;font-size:13px}}
.callout.good{{background:#eef7ee;border-left-color:var(--good)}}
table{{border-collapse:collapse;width:100%;background:var(--card);font-family:'Segoe UI',Arial,sans-serif;font-size:13px}}
th,td{{border:1px solid var(--line);padding:7px 8px;vertical-align:top;text-align:left}}
th{{background:#ebe6d9;position:sticky;top:0;z-index:2;font-size:12px;text-transform:uppercase}}
tr:nth-child(even) td{{background:#fbf8ef}}
tr.pairrow td{{background:#fff5df}}
td.id{{font-family:Consolas,monospace;white-space:nowrap;font-weight:600}}
td.act{{max-width:360px}}
.angle{{color:var(--muted);font-size:12px}}
.muted{{color:var(--muted);font-weight:400;font-size:14px}}
.badge{{display:inline-block;padding:2px 7px;border-radius:999px;font-size:11.5px;white-space:nowrap}}
.badge.single{{background:#e6efe6;color:#2f5d3a}}
.badge.pair{{background:#f6e2bd;color:#6d3a08}}
.table-wrap{{overflow-x:auto;margin:10px 0 24px;border:1px solid var(--line);border-radius:6px}}
.scene{{margin:28px 0 8px}}
.seq{{font-family:Consolas,monospace;font-size:12.5px;background:#eeeadd;border:1px solid var(--line);padding:8px 10px;border-radius:6px}}
footer{{margin-top:30px;color:var(--muted);font-family:'Segoe UI',Arial,sans-serif;font-size:12px}}
@media print{{header{{background:#fff;color:#000}} .table-wrap{{overflow:visible}} th{{position:static}} body{{background:#fff}}}}
</style></head><body>
<header><h1>Проверка Шотов</h1>
<p>{_esc(title)} · проект {_esc(getattr(project, 'id', '?'))} · {_esc(created)}</p>
<p>Финальная проверка после Шотов: предметы и надетые вещи, переходы, камера, пары и HTML-отчёт.</p></header>
<main>
<section id="summary"><h2>Коротко</h2>{cards}{findings}</section>
<section id="repairs"><h2>Что исправлено</h2><div class="table-wrap">{_repairs_table(payload.get('исправления') or [])}</div></section>
<section id="unresolved"><h2>Что осталось</h2><div class="table-wrap">{_unresolved_table(payload.get('нерешённое') or [])}</div></section>
<section id="items"><h2>Коды предметов</h2><p>Надетые вещи после смены внешности не должны оставаться отдельными предметами. Ниже — коды, которые есть в карточках и/или кадрах после проверки.</p><div class="table-wrap">{_items_table(scenes)}</div></section>
<section id="camera"><h2>Камера по кадрам</h2><p>После проверки: пары, движение, видимые и стыки. Это кадры, которые получат следующие ноды.</p>{''.join(scene_sections)}</section>
<footer>Отчёт собран кодом ноды «Проверка Шотов»; JSON-артефакт лежит рядом с результатами ноды. Фон/паспорт проверяются текстом; сгенерированные изображения не оцениваются.</footer>
</main></body></html>"""
    return body


def write_report(project: Any, payload: dict[str, Any]) -> Path:
    path = report_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_report(project, payload), encoding="utf-8")
    return path
