type ProgressStatus = "pending" | "queued" | "running" | "waiting_hitl" | "done" | "failed" | "skipped";

/** Keep accepted work on failures; never round unfinished work up to 100%. */
export function nodeProgressPercent(status: ProgressStatus, progress: number, tracked = false): number {
  if (status === "skipped" || (!tracked && (status === "pending" || status === "queued"))) return 0;
  const finite = Number.isFinite(progress) ? progress : 0;
  if (status === "done") return tracked || finite > 0 ? Math.max(0, Math.min(100, Math.floor(finite))) : 100;
  return Math.max(0, Math.min(status === "running" ? 99 : 100, Math.floor(finite)));
}
