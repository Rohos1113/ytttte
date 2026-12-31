"""Authoritative scene rows from a replacement spreadsheet."""
import json
import re

from app.web import table_import


def replace_scene_rows(root, table, uploaded):
    columns = {c['key']: c for c in table['columns']}
    aliases = {}
    for key, c in columns.items():
        for name in (key, c.get('label'), table_import.humanize_column_label(c.get('label'), key)):
            if name:
                aliases[table_import._normalized_token(name)] = key
    points = {}
    output = []
    for index, row in enumerate(uploaded, 1):
        mapped = {aliases[table_import._normalized_token(str(k))]: v for k, v in row.items()
                  if table_import._normalized_token(str(k)) in aliases}
        number = int(mapped.get('номер') or index)
        target = {'номер': number, 'id_плана': [], 'место': '', 'событие': '',
                  'сцена': '', 'примечание': '', 'персонажи': [], 'предметы': []}
        target.setdefault('номер', number)
        for key, value in mapped.items():
            if key == 'пункты':
                for code, text in re.findall(r'(P\d+)\s*[—–:-]\s*(.*?)(?=\nP\d+\s*[—–:-]|$)', str(value or ''), re.S):
                    points[code] = text.strip()
                continue
            if key in ('id_плана','персонажи','предметы'):
                if isinstance(value, list):
                    parsed = value
                elif value is None or not str(value).strip():
                    parsed = []
                else:
                    try:
                        parsed = json.loads(str(value))
                    except ValueError:
                        parsed = [x.strip() for x in re.split(r'[,;\n]+',str(value)) if x.strip()]
                    if not isinstance(parsed,list):
                        parsed=[str(parsed)]
                target[key]=parsed
            else:
                converted,error=table_import._convert_value(value,columns[key].get('type','text'),target.get(key))
                if error:
                    raise table_import.TableImportError(error)
                target[key]=converted
        output.append(target)
    root['сцены']=output
    root['пункты']=[{'код': code, 'текст': text} for code, text in points.items()]
    root['план_с_номерами']='\n'.join(f'{code}: {text}' for code, text in points.items())
    root.pop('chunks', None)
    root.pop('place_aliases', None)
    return {'updatedRows':len(output),'updatedCells':sum(len(r) for r in uploaded),'warnings':[]}
