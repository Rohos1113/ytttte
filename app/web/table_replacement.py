"""Rebuild uploaded table arrays from new rows, without inheriting old values."""
from __future__ import annotations

import json
import re
from typing import Any

from app.web import table_import as ti


def _put(target: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = value


def _assign(root: Any, path: list[str], rows: list[dict]) -> None:
    if not path:
        if not isinstance(root, list):
            raise ti.TableImportError("Корень таблицы должен быть списком")
        root[:] = rows
        return
    parent = root
    for part in path[:-1]:
        parent = parent.setdefault(part, {})
    parent[path[-1]] = rows


def replace_table_rows(root: Any, table: dict, refs: dict, uploaded: list[dict]) -> dict:
    """Replace every represented array; old rows are used only for type hints."""
    columns = {str(col["key"]): col for col in table["columns"]}
    aliases = {}
    for key, col in columns.items():
        for label in (key, col.get("label"), ti.humanize_column_label(col.get("label"), key)):
            if label:
                aliases[ti._normalized_token(label)] = key
    mapped_rows = []
    for row in uploaded:
        mapped = {}
        for header, value in row.items():
            mapped_key = aliases.get(ti._normalized_token(header))
            if mapped_key is None:
                raise ti.TableImportError(f"неизвестная колонка: {header}")
            mapped[mapped_key] = value
        mapped_rows.append(mapped)
    groups = refs.get("groups") or []
    column_refs = refs.get("columns") or {}
    outputs: list[list[dict]] = [[] for _ in groups]
    identities: list[dict[tuple, dict]] = [{} for _ in groups]
    expanded = {}
    for old in refs.get("rows") or []:
        expand = old.get("expand")
        if expand:
            expanded[int(expand["group"])] = str(expand["col"])
    for index, mapped in enumerate(mapped_rows):
        for group_index, group in enumerate(groups):
            fields = {key: ref for key, ref in column_refs.items() if int(ref.get("group", 0)) == group_index}
            parent_fields = {key: ref for key, ref in fields.items() if not ref.get("expand")}
            key_fields = [key for key, ref in parent_fields.items()
                          if ref["col"].rsplit(".", 1)[-1] in ti._ROW_KEY_SEGMENTS and key in mapped]
            expand_col = expanded.get(group_index)
            if expand_col and (not key_fields or any(mapped.get(key) in (None, "") for key in key_fields)):
                raise ti.TableImportError("Для раскрытого массива нужен непустой идентификатор родительской записи")
            identity = tuple(str(mapped.get(key) or "") for key in key_fields) if key_fields else (index,)
            target = identities[group_index].get(identity) if expand_col else None
            fresh = target is None
            if target is None:
                target = {}
                outputs[group_index].append(target)
                identities[group_index][identity] = target
            child: dict[str, Any] = {}
            originals = ti._navigate(root, group.get("path") or [])
            sample = originals[0] if originals else {}
            for key, ref in fields.items():
                if key not in mapped:
                    continue
                value = mapped[key]
                is_child = bool(ref.get("expand"))
                if is_child:
                    old_children = ti._read_value(sample, expand_col or "")
                    hint = ti._read_value(old_children[0], ref["col"]) if isinstance(old_children, list) and old_children else None
                else:
                    hint = ti._read_value(sample, ref["col"])
                if isinstance(hint, list) and all(not isinstance(item, (dict, list)) for item in hint):
                    if isinstance(value, list):
                        converted = value
                    elif value is None or not str(value).strip():
                        converted = []
                    else:
                        try:
                            converted = json.loads(str(value))
                        except ValueError:
                            converted = [part.strip() for part in re.split(r"[;\n]+", str(value)) if part.strip()]
                        if not isinstance(converted, list):
                            raise ti.TableImportError(f"{key}: требуется список")
                else:
                    converted, error = ti._convert_value(value, columns[key].get("type", "text"), hint)
                    if error:
                        raise ti.TableImportError(f"{key}: {error}")
                destination = child if is_child else target
                if not fresh and not is_child:
                    previous = ti._read_value(target, ref["col"])
                    if previous is not ti._MISSING and previous != converted:
                        raise ti.TableImportError(f"{key}: противоречивые значения одной строки")
                _put(destination, ref["col"], converted)
            if expand_col:
                children = ti._read_value(target, expand_col)
                if children is ti._MISSING:
                    children = []
                    _put(target, expand_col, children)
                if child and any(value not in (None, "") for value in child.values()):
                    children.append(child)
    # Validate all rows before replacing any array in the caller's document.
    for group, rows in zip(groups, outputs, strict=True):
        _assign(root, group.get("path") or [], rows)
    return {"updatedRows": len(uploaded), "updatedCells": sum(len(row) for row in uploaded), "warnings": []}
