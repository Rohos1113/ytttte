"""Read-only passport adapter for the Locations image node."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def load_passports(project: Any) -> dict[str,dict[str,Any]]:
 path=Path(project.data_dir)/"spatial-layout-v1.json"
 if not path.is_file():
  return {}
 payload=json.loads(path.read_text(encoding="utf-8"))
 plan=payload.get("plan") or {}
 rows=plan.get("locations") or {}
 source=str(payload.get("source_key") or "")
 if not source or not isinstance(rows,dict):
  return {}
 out={}
 for location_id,p in rows.items():
  if not isinstance(p,dict) or p.get("id")!=location_id or not str(p.get("description") or "").strip():
   continue
  code="loc_"+hashlib.sha256(str(location_id).encode()).hexdigest()[:24]
  out[code]={"id":code,"location_code":code,"location_id":location_id,"source_key":source,"место":location_id,"описание":p["description"],"_spatial_passport":True,"location_topdown_required":True}
 return out
