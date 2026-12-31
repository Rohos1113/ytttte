# Canvas node progress

Expose accepted work percentages above canvas nodes through the existing NodeRun progress integer and meta.unit_progress provenance.

LLM progress counts validated accepted semantic units. A stable root job has fixed weight; recursively split children contribute their share of that weight. Failed requests contribute nothing, cached accepted leaves count once, and running work stays below 100 until completion. A successful batch coordinator commit accepts one root; a commit returning False records rejected/skipped work without accepting it. Dialogue semantic rejection remains incomplete even if the existing node behavior finishes normally.

Progress snapshots are atomic JSON per project/node, with start time checked against NodeRun.started_at to exclude earlier attempts. GET run endpoints return DTO projections and do not dirty ORM state. Pending/queued/skipped states ignore snapshots. Image/media nodes expose existing ready output counts; v2 shots require their current artifact fingerprint. Locations use selected_ready. Legacy done nodes retain the frontend fallback of 100 without unit_progress provenance.

No routes, DB schema, provider models, prompts or generation decisions change.
