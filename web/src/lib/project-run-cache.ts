/**
 * Мгновенная реакция ноды на действие пользователя.
 *
 * POST-действие (запуск / стоп / перезапуск) возвращает уже новое состояние,
 * а тяжёлые опросы `GET /projects/{id}` и `/run` на этой базе идут секунды.
 * Поэтому кэш обновляется из ответа действия, а подтверждение с сервера
 * доезжает фоново. Ничего не ждём: UI не должен держать спиннер до пересчёта.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { NodeRunDTO, NodeRunStatus, ProjectDetail, WorkflowRunDetail } from "./types";

// Дублирует NODE_RUNNING_STATUS из node-run-status: модуль тестируется
// node --experimental-strip-types, где импорт без .ts не разрешается.
const RUNNING_STATUS_BY_NODE_TYPE: Record<string, string> = {
  image_prompts: "generating_image_prompts",
  images: "generating_images",
  animation_prompts: "generating_animation_prompts",
  videos: "generating_videos",
  audio: "generating_audio",
  music: "generating_music",
  assemble: "assembling",
};

export const projectQueryKey = (projectId: number) => ["project", projectId] as const;
export const projectRunQueryKey = (projectId: number) => ["project-run", projectId] as const;

/**
 * Штамп «чуть новее» последнего известного состояния ноды.
 *
 * Важно не ставить wall-clock: сервер пишет свою строку ДО ответа на POST, и
 * если оптимистичный штамп окажется впереди неё, `applyNodeRunProgress`
 * (он отбрасывает более старые опросы) навсегда отбросит настоящие прогресс и
 * статус. +1 мс к прошлому значению пропускает оптимистичное состояние, но
 * следующая настоящая запись сервера его перекроет.
 */
function bumpStamp(base: string | null | undefined, fallback: string): string {
  const source = base ? (/[zZ]|[+-]\d\d:\d\d$/.test(base) ? base : `${base}Z`) : fallback;
  const prev = new Date(source);
  const next = Number.isNaN(prev.getTime()) ? new Date(fallback) : new Date(prev.getTime() + 1);
  return (Number.isNaN(next.getTime()) ? new Date() : next).toISOString().slice(0, 23);
}

/**
 * Метка текущего времени для ``started_at``. Штамп «чуть новее старой строки»
 * для этого поля не годится: таймер ноды считает время работы от started_at,
 * и старый updated_at превращал его в часы/сутки «работы» ещё до старта.
 */
function currentStamp(value: string): string {
  const source = /[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`;
  const d = new Date(source);
  return (Number.isNaN(d.getTime()) ? new Date() : d).toISOString().slice(0, 23);
}

function withNode(
  run: WorkflowRunDetail,
  nodeKey: string | null,
  patch: (node: NodeRunDTO) => NodeRunDTO,
): WorkflowRunDetail {
  if (!run || !Array.isArray(run.node_runs)) return run;
  let changed = false;
  const node_runs = run.node_runs.map((node) => {
    if (nodeKey !== null && node.node_key !== nodeKey) return node;
    const next = patch(node);
    if (next !== node) changed = true;
    return next;
  });
  return changed ? { ...run, node_runs, updated_at: new Date().toISOString() } : run;
}

/** Нода принята к запуску: сразу «running», пока сервер считает прогресс. */
export function patchNodeRunStarted(
  run: WorkflowRunDetail,
  nodeKey: string,
  now = new Date().toISOString(),
): WorkflowRunDetail {
  const patched = withNode(
    run,
    nodeKey,
    (node) => {
      const stamp = bumpStamp(node.updated_at, now);
      return {
        ...node,
        status: "running" as NodeRunStatus,
        progress: 0,
        progress_text: null,
        error: null,
        attempts: node.attempts ?? 0,
        started_at: currentStamp(now),
        finished_at: null,
        updated_at: stamp,
        meta: {},
      };
    },
  );
  return patched === run ? run : { ...patched, status: "running" };
}

/**
 * Стоп: активные ноды сразу перестают «думать». Счётчики принятого сохраняем —
 * сервер после остановки тоже оставляет их до следующего добора.
 */
export function patchNodeRunsStopped(
  run: WorkflowRunDetail,
  now = new Date().toISOString(),
  stillActive = false,
): WorkflowRunDetail {
  const patched = withNode(
    run,
    null,
    (node) => {
      if (node.status !== "running" && node.status !== "queued") return node;
      return {
        ...node,
        status: "pending" as NodeRunStatus,
        error: null,
        attempts: 0,
        started_at: null,
        finished_at: null,
        updated_at: bumpStamp(node.updated_at, now),
      };
    },
  );
  const changed = patched !== run;
  if (!changed && run.status === (stillActive ? "running" : "paused")) return run;
  return {
    ...patched,
    status: stillActive ? "running" : "paused",
    updated_at: new Date().toISOString(),
  };
}

/**
 * «Продолжить» / автопродвижение: линейный media-шаг известен по статусу
 * проекта — подсвечиваем его ноду сразу, не дожидаясь `/run`.
 */
export function patchCurrentStepRunning(
  run: WorkflowRunDetail,
  projectStatus: string | undefined | null,
  now = new Date().toISOString(),
): WorkflowRunDetail {
  if (!run || !Array.isArray(run.node_runs) || !projectStatus) return run;
  const patched = withNode(
    run,
    null,
    (node) => {
      if (node.status === "running" || node.status === "waiting_hitl") return node;
      if (RUNNING_STATUS_BY_NODE_TYPE[node.node_type] !== projectStatus) return node;
      const stamp = bumpStamp(node.updated_at, now);
      return {
        ...node,
        status: "running" as NodeRunStatus,
        progress: 0,
        progress_text: null,
        error: null,
        attempts: node.attempts ?? 0,
        started_at: currentStamp(now),
        finished_at: null,
        updated_at: stamp,
        meta: {},
      };
    },
  );
  return patched === run ? run : { ...patched, status: "running" };
}

/**
 * Снять тяжёлые опросы проекта перед действием пользователя. Браузер держит
 * всего ~6 соединений на origin; пока по ним идут многотысячные GET, POST
 * «Стоп/Запуск» стоит в очереди и нода выглядит зависшей. Отменяем только
 * проектные опросы, у которых queryFn умеет AbortSignal.
 */
export function cancelProjectPolls(qc: QueryClient, projectId: number): void {
  void qc.cancelQueries({ queryKey: projectQueryKey(projectId) });
  void qc.cancelQueries({ queryKey: projectRunQueryKey(projectId) });
  const pollKeys = [
    ["hitl", projectId],
    ["artifacts", projectId],
    ["project-assets", projectId],
    ["frames", projectId],
    ["frames-light", projectId],
    ["media-review", projectId],
    ["light-locations", projectId],
    ["light-frames", projectId],
  ] as const;
  for (const key of pollKeys) void qc.cancelQueries({ queryKey: key });
}

export function storeProjectDetail(
  qc: QueryClient,
  project: ProjectDetail | null | undefined,
): void {
  if (!project || typeof project.id !== "number") return;
  qc.setQueryData(projectQueryKey(project.id), project);
}

/** Оптимистично показать запуск ДО POST; вернуть функцию отката при ошибке. */
export function beginNodeStart(
  qc: QueryClient,
  projectId: number,
  nodeKey: string,
): () => void {
  const key = projectRunQueryKey(projectId);
  const snapshot = qc.getQueryData<WorkflowRunDetail | null>(key);
  markNodeRunStarted(qc, projectId, nodeKey);
  return () => {
    if (snapshot !== undefined) qc.setQueryData(key, snapshot);
  };
}

/** Оптимистично показать стоп ДО POST; вернуть функцию отката при ошибке. */
export function beginNodesStop(
  qc: QueryClient,
  projectId: number,
): () => void {
  const key = projectRunQueryKey(projectId);
  const snapshot = qc.getQueryData<WorkflowRunDetail | null>(key);
  markNodeRunsStopped(qc, projectId);
  return () => {
    if (snapshot !== undefined) qc.setQueryData(key, snapshot);
  };
}

export function markNodeRunStarted(
  qc: QueryClient,
  projectId: number,
  nodeKey: string,
  now = new Date().toISOString(),
): void {
  const run = qc.getQueryData<WorkflowRunDetail | null>(projectRunQueryKey(projectId));
  if (!run) return;
  const next = patchNodeRunStarted(run, nodeKey, now);
  if (next !== run) qc.setQueryData(projectRunQueryKey(projectId), next);
}

export function markNodeRunsStopped(
  qc: QueryClient,
  projectId: number,
  stillActive = false,
  now = new Date().toISOString(),
): void {
  const run = qc.getQueryData<WorkflowRunDetail | null>(projectRunQueryKey(projectId));
  if (!run) return;
  const next = patchNodeRunsStopped(run, now, stillActive);
  if (next !== run) qc.setQueryData(projectRunQueryKey(projectId), next);
}

export function markCurrentStepRunning(
  qc: QueryClient,
  projectId: number,
  projectStatus: string | undefined | null,
  now = new Date().toISOString(),
): void {
  const run = qc.getQueryData<WorkflowRunDetail | null>(projectRunQueryKey(projectId));
  if (!run) return;
  const next = patchCurrentStepRunning(run, projectStatus, now);
  if (next !== run) qc.setQueryData(projectRunQueryKey(projectId), next);
}
