import type { NodeRunDTO, NodeRunStatus } from "./types";
import { readUserPrefs } from "./user-prefs.ts";

type Runtime = {
  status: NodeRunStatus;
  progress: number;
  progressTracked?: boolean;
  progressText: string | null;
  error: string | null;
  attempts: number;
  startedAt?: string | null;
  finishedAt?: string | null;
  progressRunId?: number;
  progressUpdatedAt?: string;
};

/** Only the run DTO owns progress; WS/project metadata merely request a refresh. */
export function applyNodeRunProgress<T extends Runtime>(current: T, node: NodeRunDTO, runId: number): T {
  const attempts = node.attempts ?? 0;
  const newerRun = current.progressRunId != null && runId > current.progressRunId;
  if (current.progressRunId != null && runId < current.progressRunId) return current;
  if (!newerRun && current.progressUpdatedAt && node.updated_at &&
      node.updated_at < current.progressUpdatedAt) return current;
  const confirmedReset = !!current.progressUpdatedAt && node.updated_at > current.progressUpdatedAt &&
    attempts === 0 && node.started_at == null &&
    (node.status === "pending" || node.status === "queued");
  if (!newerRun && !confirmedReset && attempts < current.attempts) return current;
  const newAttempt = newerRun || confirmedReset || attempts > current.attempts ||
    (!!node.started_at && !!current.startedAt && node.started_at > current.startedAt);
  const newerTrackedProgress = node.meta?.unit_progress != null &&
    !!current.progressUpdatedAt && node.updated_at > current.progressUpdatedAt;
  if (!newAttempt && !newerTrackedProgress && (node.status === "pending" || node.status === "queued") &&
      current.status !== "pending" && current.status !== "queued") return current;
  return {
    ...current,
    status: node.status,
    progress: node.progress ?? 0,
    progressTracked: node.meta?.unit_progress != null,
    progressText: node.progress_text ?? null,
    error: node.error ?? null,
    attempts,
    startedAt: node.started_at ?? null,
    finishedAt: node.finished_at ?? null,
    progressRunId: runId,
    progressUpdatedAt: node.updated_at,
  };
}

/**
 * EN display for deterministic server progress_text. Stored run data is not
 * changed; RU/default and unknown strings pass through untouched.
 */
export function localizedProgressText(text: string | null | undefined): string | null {
  if (!text) return text ?? null;
  if (readUserPrefs().lang !== "en") return text;
  const patterns: [RegExp, string][] = [
    [/^Принято сцен: (\d+)\/(\d+)$/, "Scenes accepted: $1/$2"],
    [/^Принято изображений: (\d+)\/(\d+)$/, "Images accepted: $1/$2"],
    [/^Принято предметов: (\d+)\/(\d+)$/, "Items accepted: $1/$2"],
    [/^Принято: (\d+)\/(\d+)$/, "Accepted: $1/$2"],
    [/^Обработано: (\d+) из (\d+) \((\d+)%\)$/, "Processed: $1 of $2 ($3%)"],
  ];
  for (const [rx, out] of patterns) {
    if (rx.test(text)) return text.replace(rx, out);
  }
  if (text === "Ошибка") return "Error";
  if (text === "Готово") return "Done";
  return text;
}
