import { useEffect, useState } from "react";
import { ApiError, http } from "./api";
import type { AttachmentRules } from "./attachment-view";
import { readUserPrefs } from "./user-prefs.ts";

const BASE = "/api/action-layer";

/** EN-подписи слоя действий: планы/шаги/статусы показываются без обёртки t(). */
function actionLang(): "ru" | "en" {
  try {
    return readUserPrefs().lang === "en" ? "en" : "ru";
  } catch {
    return "ru";
  }
}

/** Карта с русскими значениями по умолчанию; при EN отдаёт английские по тем же ключам. */
function pickMap<T extends Record<string, unknown>>(ru: T, en: T): T {
  return new Proxy(ru, {
    get(target, prop, receiver) {
      if (actionLang() === "en" && typeof prop === "string" && Object.prototype.hasOwnProperty.call(en, prop)) {
        return en[prop];
      }
      return Reflect.get(target, prop, receiver);
    },
  }) as T;
}

export type RiskTier = "read" | "local_safe" | "paid" | "destructive";
export type PlanStatus = "proposed" | "running" | "succeeded" | "failed" | "stopped";
export type StepStatus =
  | "pending" | "running" | "succeeded" | "failed" | "skipped" | "unknown" | "cancelled";

export interface ActionSpecJson {
  id: string;
  title_ru: string;
  description_ru: string;
  params_schema: {
    type?: string;
    required?: string[];
    properties?: Record<string, { type?: string; enum?: unknown[]; minimum?: number; maximum?: number; description?: string }>;
  } & Record<string, unknown>;
  risk: RiskTier;
  spends_money: boolean;
  destructive: boolean;
  reversible: boolean;
  idempotent: boolean;
  needs_approval: boolean;
  async_job: boolean;
  supports_stop: boolean;
  scope: string | null;
  tags: string[];
  preconditions: { id: string; description_ru: string }[];
}

export interface CatalogResponse { count: number; actions: ActionSpecJson[] }

export interface CostEstimateJson { low: number; high: number; basis: string; known: boolean }

export interface PreviewStep {
  index: number;
  action_id: string;
  title_ru?: string;
  risk?: RiskTier;
  spends_money?: boolean;
  destructive?: boolean;
  reversible?: boolean;
  valid: boolean;
  errors: string[];
  precondition_failures: { id: string; reason: string }[];
  cost?: CostEstimateJson;
  params?: Record<string, unknown>;
  warnings?: string[];
}

export interface PlanPreview {
  ok: boolean;
  errors: string[];
  plan_hash: string;
  risk_max: RiskTier;
  needs_approval: boolean;
  steps: PreviewStep[];
  cost: { low: number; high: number; unknown_steps: number; known: boolean };
  destructive_effects: { index: number; action_id: string; text: string }[];
  warnings?: { index: number; action_id: string; text: string }[];
  future_spend_effects?: { index: number; action_id: string; text: string }[];
  budget?: { cap_credits: number; remaining_credits: number | null; fits: boolean };
}

const WARNING_PREFIX = "Внимание: ";

export function previewWarnings(p: PlanPreview): { index: number; text: string }[] {
  if (p.warnings && p.warnings.length > 0) return p.warnings.map((w) => ({ index: w.index, text: w.text }));
  return p.destructive_effects
    .filter((d) => d.text.startsWith(WARNING_PREFIX))
    .map((d) => ({ index: d.index, text: d.text.slice(WARNING_PREFIX.length) }));
}

export function previewErasures(p: PlanPreview): { index: number; action_id: string; text: string }[] {
  return p.destructive_effects.filter((d) => !d.text.startsWith(WARNING_PREFIX));
}

export interface PlanPreviewResponse {
  plan_id: string | null;
  preview: PlanPreview | null;
  explanation_ru?: string | null;
  needs_clarification?: boolean | string | null;
  clarification_options?: string[];
  attachment_request?: { action_id: string; params: Record<string, unknown>; formats?: string } | null;
  attachments_used?: string[];
  context_version?: string | number | null;
  macro_id?: string | null;
  steps?: { action_id: string; params: Record<string, unknown>; depends_on?: number[] }[];
  retryable?: boolean;
}

export interface ApprovalResponse {
  approval_id: string; plan_id: string; plan_hash: string; operator: string; expires_at: string;
}

export interface StepView {
  index: number;
  action_id: string;
  params: Record<string, unknown>;
  depends_on: number[];
  status: StepStatus;
  attempts: number;
  progress: number | null;
  progress_note: string | null;
  result: Record<string, unknown> | null;
  error: string | null;
  cost: { low: number | null; high: number | null; actual: number | null };
  started_at: string | null;
  finished_at: string | null;
}

export interface PlanView {
  id: string;
  status: PlanStatus;
  project_id: number | null;
  operator: string;
  request_text: string;
  plan_hash: string;
  risk_max: RiskTier;
  needs_approval: boolean;
  cost_estimate: { low: number | null; high: number | null; unknown_steps: number };
  spent_credits: number;
  budget_cap_credits: number;
  stop_requested: boolean;
  stop_reason: string | null;
  error: string | null;
  live: boolean;
  interrupted: boolean;
  reserved_credits?: number;
  actual_credits?: number | null;
  resume_window_s?: number;
  resume_expired?: boolean;
  created_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
  approvals: { id: string; operator: string; created_at: string | null; expires_at: string | null; used_at: string | null; active: boolean }[];
  steps: StepView[];
}

export interface HistoryItem {
  id: number;
  created_at: string | null;
  plan_id: string | null;
  step_index: number | null;
  event: string;
  actor: string;
  request_text: string | null;
  action_id: string | null;
  params: Record<string, unknown> | null;
  outcome: string | null;
  error: string | null;
  cost_estimate: { low: number | null; high: number | null };
  cost_recorded: number | null;
}
export interface HistoryResponse { total: number; items: HistoryItem[] }

export interface MacroParamSchema {
  type?: string;
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
  default?: unknown;
  description?: string;
  title?: string;
}
export interface MacroJson {
  id: string;
  title_ru?: string;
  description_ru?: string;
  params_schema?: { required?: string[]; properties?: Record<string, MacroParamSchema> };
  builtin?: boolean;
  available?: boolean;
  missing_action_ids?: string[];
}

export interface PlanStepInput { action_id: string; params: Record<string, unknown>; depends_on?: number[] }


export const getCatalog = () => http<CatalogResponse>(`${BASE}/catalog`);

export const previewPlan = (steps: PlanStepInput[], requestText = "") =>
  http<PlanPreviewResponse>(`${BASE}/plans/preview`, {
    method: "POST",
    body: JSON.stringify({ steps: steps.map((s) => ({ depends_on: [], ...s })), request_text: requestText }),
  });

export interface SceneContext { project_id: number; selected_scene?: number | null; selected_frame?: number | null }

const sel = (ctx: SceneContext) => ({
  ...(ctx.selected_scene ? { selected_scene: ctx.selected_scene } : {}),
  ...(ctx.selected_frame ? { selected_frame: ctx.selected_frame } : {}),
});

export const planFromText = (text: string, ctx: SceneContext, attachmentIds: string[] = []) =>
  http<PlanPreviewResponse>(`${BASE}/plans/from-text`, {
    method: "POST",
    body: JSON.stringify({
      text, project_id: ctx.project_id, ...sel(ctx),
      ...(attachmentIds.length > 0 ? { attachments: attachmentIds } : {}),
    }),
  }, 90_000);


export interface AttachmentInfo { attachment_id: string; name: string; size: number; kind: string; sha256: string }

export async function getAttachmentRules(): Promise<AttachmentRules | null> {
  try {
    const r = await http<AttachmentRules>(`${BASE}/attachments/rules`);
    return r && r.kinds ? r : null;
  } catch {
    return null;
  }
}

export function uploadAttachment(
  file: File, projectId: number, onProgress?: (percent: number) => void, signal?: AbortSignal,
): Promise<AttachmentInfo> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${BASE}/attachments`);
    xhr.timeout = 10 * 60_000;
    xhr.upload.onprogress = (e) => { if (e.lengthComputable && e.total > 0) onProgress?.(Math.round((e.loaded * 100) / e.total)); };
    xhr.onload = () => {
      let body: string | object = xhr.responseText;
      try { body = JSON.parse(xhr.responseText) as object; } catch { /* оставляем текст */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as AttachmentInfo);
      else reject(new ApiError(xhr.status, body));
    };
    xhr.onerror = () => reject(new ApiError(0, "Сервер не ответил: проверьте, что бэкенд запущен."));
    xhr.ontimeout = () => reject(new ApiError(0, "Файл не успел загрузиться за 10 минут."));
    xhr.onabort = () => reject(new ApiError(0, "Отменено"));
    if (signal) {
      if (signal.aborted) { xhr.abort(); return; }
      signal.addEventListener("abort", () => xhr.abort(), { once: true });
    }
    const form = new FormData();
    form.append("project_id", String(projectId));
    form.append("file", file, file.name);
    xhr.send(form);
  });
}

export const deleteAttachment = (attachmentId: string, projectId: number) =>
  http<{ deleted: string }>(`${BASE}/attachments/${encodeURIComponent(attachmentId)}?project_id=${projectId}`, { method: "DELETE" });

export const planFromMacro = (macroId: string, params: Record<string, unknown>, ctx: SceneContext, requestText = "") =>
  http<PlanPreviewResponse>(`${BASE}/plans/from-macro`, {
    method: "POST",
    body: JSON.stringify({ macro_id: macroId, params, request_text: requestText, ...sel(ctx) }),
  });

export async function listMacros(): Promise<MacroJson[] | null> {
  try {
    const r = await http<{ macros?: MacroJson[] } | MacroJson[]>(`${BASE}/macros`);
    return Array.isArray(r) ? r : (r.macros ?? []);
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.status === 405)) return null;
    throw e;
  }
}

export const approvePlan = (planId: string) =>
  http<ApprovalResponse>(`${BASE}/plans/${encodeURIComponent(planId)}/approve`, { method: "POST", body: "{}" });

export const runPlan = (planId: string) =>
  http<{ plan_id: string; status: string }>(`${BASE}/plans/${encodeURIComponent(planId)}/run`, { method: "POST", body: "{}" });

export interface PlanListItem {
  id: string; status: PlanStatus; project_id: number | null; request_text: string;
  live: boolean; interrupted: boolean; created_at: string | null; updated_at: string | null;
}

export const listPlans = (status: string, limit = 10) =>
  http<{ items: PlanListItem[] }>(`${BASE}/plans?status=${encodeURIComponent(status)}&limit=${limit}`);

export const getPlan = (planId: string) =>
  http<PlanView>(`${BASE}/plans/${encodeURIComponent(planId)}`);

export const stopPlan = (planId: string) =>
  http<{ status: string; stop_requested: boolean }>(`${BASE}/plans/${encodeURIComponent(planId)}/stop`, { method: "POST", body: "{}" });

export const getHistory = (limit = 20) =>
  http<HistoryResponse>(`${BASE}/history?limit=${limit}`);


export const ERROR_TEXT_RU: Record<string, string> = {
  plan_invalid: "План не прошёл проверку: исправьте шаги и составьте план заново.",
  bad_plan: "План составлен неверно.",
  plan_changed: "План изменился после предпросмотра. Составьте план заново.",
  stale_context: "Данные проекта изменились после предпросмотра. Составьте план заново.",
  over_budget: "План не помещается в потолок расходов.",
  plan_not_approvable: "Этот план нельзя подтвердить в текущем состоянии.",
  approval_not_needed: "Этому плану подтверждение не требуется.",
  operator_required: "Подтвердить может только оператор-человек.",
  approval_required: "Нужно подтверждение оператора перед запуском.",
  already_running: "План уже выполняется.",
  plan_finished: "План уже завершён.",
  kill_switch_active: "Включён аварийный стоп оркестратора: планы не составляются и не выполняются.",
  project_busy: "В этом проекте уже идёт другой план.",
  macro_unavailable: "Умная кнопка недоступна: не хватает действий на сервере.",
  macro_params_invalid: "Параметры умной кнопки заданы неверно.",
  planner_rejected: "Планировщик отклонил запрос.",
  project_not_found: "Проект не найден.",
  type_not_allowed: "Такой тип файла прикрепить нельзя.",
  mime_not_allowed: "Тип содержимого не подходит к расширению файла.",
  content_mismatch: "Содержимое файла не похоже на его расширение.",
  too_large: "Файл слишком большой.",
  empty_file: "Файл пустой.",
  bad_name: "Недопустимое имя файла.",
  length_required: "Сервер не принял загрузку без размера.",
  attachment_not_found: "Прикреплённый файл не найден.",
  attachment_wrong_project: "Файл прикреплён к другому проекту.",
  attachment_consumed: "Файл уже использован в другом плане.",
  attachment_missing: "Файл удалён с диска.",
  attachments_need_project: "Файлы прикрепляются к открытому проекту.",
  too_many_attachments: "Прикреплено слишком много файлов.",
};

const ERROR_TEXT_EN: Record<string, string> = {
  plan_invalid: "The plan failed validation: fix the steps and build the plan again.",
  bad_plan: "The plan is malformed.",
  plan_changed: "The plan changed after the preview. Build the plan again.",
  stale_context: "Project data changed after the preview. Build the plan again.",
  over_budget: "The plan does not fit within the spend cap.",
  plan_not_approvable: "This plan cannot be approved in its current state.",
  approval_not_needed: "This plan does not need approval.",
  operator_required: "Only a human operator can approve.",
  approval_required: "Operator approval is required before running.",
  already_running: "The plan is already running.",
  plan_finished: "The plan is already finished.",
  kill_switch_active: "The orchestrator emergency stop is on: plans cannot be built or run.",
  project_busy: "Another plan is already running in this project.",
  macro_unavailable: "Smart button unavailable: the server is missing some actions.",
  macro_params_invalid: "Smart button parameters are invalid.",
  planner_rejected: "The planner rejected the request.",
  project_not_found: "Project not found.",
  type_not_allowed: "This file type cannot be attached.",
  mime_not_allowed: "The content type does not match the file extension.",
  content_mismatch: "The file content does not look like its extension.",
  too_large: "The file is too large.",
  empty_file: "The file is empty.",
  bad_name: "Invalid file name.",
  length_required: "The server did not accept an upload without a size.",
  attachment_not_found: "Attached file not found.",
  attachment_wrong_project: "The file is attached to another project.",
  attachment_consumed: "The file has already been used in another plan.",
  attachment_missing: "The file was deleted from disk.",
  attachments_need_project: "Files are attached to an open project.",
  too_many_attachments: "Too many files attached.",
};

function stringifyItem(x: unknown): string {
  if (typeof x === "string") return x;
  if (x && typeof x === "object") {
    const o = x as { msg?: unknown; loc?: unknown; message?: unknown };
    const where = Array.isArray(o.loc) ? o.loc.filter((p) => p !== "body").join(".") : "";
    const text = typeof o.msg === "string" ? o.msg : typeof o.message === "string" ? o.message : JSON.stringify(x);
    return where ? `${where}: ${text}` : text;
  }
  return String(x);
}

export function errorCode(e: unknown): string | null {
  if (!(e instanceof ApiError)) return null;
  const d = e.detail as unknown;
  if (d && typeof d === "object") {
    const o = d as { code?: unknown; detail?: unknown };
    if (typeof o.code === "string") return o.code;
    if (o.detail && typeof o.detail === "object" && typeof (o.detail as { code?: unknown }).code === "string") {
      return (o.detail as { code: string }).code;
    }
  }
  if (typeof d === "string" && d in ERROR_TEXT_RU) return d;
  return null;
}

export function isRetryable(e: unknown): boolean {
  if (!(e instanceof ApiError)) return false;
  const d = e.detail as unknown;
  if (!d || typeof d !== "object") return false;
  const o = d as { retryable?: unknown; detail?: unknown };
  if (o.retryable === true) return true;
  return Boolean(o.detail && typeof o.detail === "object" && (o.detail as { retryable?: unknown }).retryable === true);
}

export function describeError(e: unknown): string {
  const en = actionLang() === "en";
  if (!(e instanceof ApiError)) return e instanceof Error ? e.message : en ? "Unknown error." : "Неизвестная ошибка.";
  const root = e.detail as unknown;
  const inner: unknown = root && typeof root === "object" && "detail" in (root as object) ? (root as { detail: unknown }).detail : root;
  const code = errorCode(e);
  const head = code ? ((en ? ERROR_TEXT_EN : ERROR_TEXT_RU)[code] ?? (en ? "The server rejected the request." : "Сервер отклонил запрос.")) : null;
  let more = "";
  if (Array.isArray(inner)) {
    more = inner.map(stringifyItem).join("; ");
  } else if (inner && typeof inner === "object") {
    const o = inner as { message?: unknown; reason?: unknown; errors?: unknown; missing_action_ids?: unknown };
    const parts: string[] = [];
    if (typeof o.message === "string") parts.push(o.message);
    if (typeof o.reason === "string") parts.push(`${en ? "reason" : "причина"}: ${o.reason}`);
    if (Array.isArray(o.errors)) parts.push(o.errors.map(stringifyItem).join("; "));
    if (Array.isArray(o.missing_action_ids) && o.missing_action_ids.length) parts.push(`${en ? "missing actions" : "нет действий"}: ${o.missing_action_ids.join(", ")}`);
    more = parts.join(" · ");
  } else if (typeof inner === "string" && inner.trim()) {
    more = inner.trim();
  }
  if (e.status === 404 && !code) return en
    ? `Not found or unavailable on the server (404)${more ? `: ${more}` : ""}.`
    : `Не найдено или недоступно на сервере (404)${more ? `: ${more}` : ""}.`;
  if (e.status === 401 || e.status === 403) {
    if (!code) return en
      ? `No access (${e.status})${more ? `: ${more}` : ""}.`
      : `Нет доступа (${e.status})${more ? `: ${more}` : ""}.`;
  }
  if (head) return en
    ? `${head}${more && more !== head ? ` ${more}` : ""} (code: ${code})`
    : `${head}${more && more !== head ? ` ${more}` : ""} (код: ${code})`;
  if (more) return en
    ? `The server rejected the request (${e.status}): ${more}`
    : `Сервер отклонил запрос (${e.status}): ${more}`;
  return en ? `Server error (${e.status}): ${e.message}` : `Ошибка сервера (${e.status}): ${e.message}`;
}

export function previewFromError(e: unknown): PlanPreview | null {
  if (e instanceof ApiError && e.status === 422 && e.detail && typeof e.detail === "object") {
    const d = (e.detail as { detail?: { preview?: PlanPreview } }).detail ?? (e.detail as { preview?: PlanPreview });
    return d?.preview ?? null;
  }
  return null;
}


const RISK_LABEL_RU_BASE: Record<RiskTier, string> = {
  read: "чтение",
  local_safe: "локально",
  paid: "платное",
  destructive: "стирает данные",
};

const RISK_LABEL_EN: Record<RiskTier, string> = {
  read: "read",
  local_safe: "local",
  paid: "paid",
  destructive: "erases data",
};

export const RISK_LABEL_RU: Record<RiskTier, string> = pickMap(RISK_LABEL_RU_BASE, RISK_LABEL_EN);

const STEP_STATUS_RU_BASE: Record<StepStatus, string> = {
  pending: "ожидает",
  running: "выполняется",
  succeeded: "готово",
  failed: "ошибка",
  skipped: "пропущен",
  unknown: "неизвестно (нужен ручной разбор)",
  cancelled: "отменён",
};

const STEP_STATUS_EN: Record<StepStatus, string> = {
  pending: "pending",
  running: "running",
  succeeded: "done",
  failed: "error",
  skipped: "skipped",
  unknown: "unknown (needs manual review)",
  cancelled: "cancelled",
};

export const STEP_STATUS_RU: Record<StepStatus, string> = pickMap(STEP_STATUS_RU_BASE, STEP_STATUS_EN);

const PLAN_STATUS_RU_BASE: Record<PlanStatus, string> = {
  proposed: "предложен",
  running: "выполняется",
  succeeded: "выполнен",
  failed: "ошибка",
  stopped: "остановлен",
};

const PLAN_STATUS_EN: Record<PlanStatus, string> = {
  proposed: "proposed",
  running: "running",
  succeeded: "completed",
  failed: "error",
  stopped: "stopped",
};

export const PLAN_STATUS_RU: Record<PlanStatus, string> = pickMap(PLAN_STATUS_RU_BASE, PLAN_STATUS_EN);

const EVENT_RU_BASE: Record<string, string> = {
  plan_created: "план создан",
  approval_created: "подтверждение выдано",
  approval_consumed: "подтверждение использовано",
  run_requested: "запуск запрошен",
  plan_started: "план запущен",
  step_started: "шаг начат",
  step_succeeded: "шаг выполнен",
  step_failed: "шаг не удался",
  step_skipped: "шаг пропущен",
  step_unknown: "шаг в неизвестном состоянии",
  step_cancelled: "шаг отменён",
  budget_block: "заблокировано бюджетом",
  kill_switch_block: "заблокировано аварийным стопом",
  stop_requested: "запрошена остановка",
  plan_finished: "план завершён",
  planner_call: "запрос к планировщику",
  planner_plan_linked: "план составлен по тексту",
  resume_refused: "возобновление отклонено",
  invalid_format: "ответ модели в неверном формате",
  transport_error: "сбой связи с моделью",
};

const EVENT_EN: Record<string, string> = {
  plan_created: "plan created",
  approval_created: "approval issued",
  approval_consumed: "approval used",
  run_requested: "run requested",
  plan_started: "plan started",
  step_started: "step started",
  step_succeeded: "step completed",
  step_failed: "step failed",
  step_skipped: "step skipped",
  step_unknown: "step in unknown state",
  step_cancelled: "step cancelled",
  budget_block: "blocked by budget",
  kill_switch_block: "blocked by emergency stop",
  stop_requested: "stop requested",
  plan_finished: "plan finished",
  planner_call: "planner request",
  planner_plan_linked: "plan built from text",
  resume_refused: "resume refused",
  invalid_format: "model response in invalid format",
  transport_error: "model connection failure",
};

export const EVENT_RU: Record<string, string> = pickMap(EVENT_RU_BASE, EVENT_EN);

const fmtNum = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, ""));

export function formatCredits(low: number | null | undefined, high: number | null | undefined, known = true): string {
  const en = actionLang() === "en";
  const cr = en ? " cr." : " кр.";
  if (!known || low == null || high == null) return en ? "unknown" : "неизвестно";
  return low === high ? `${fmtNum(low)}${cr}` : `${fmtNum(low)}–${fmtNum(high)}${cr}`;
}

export function formatStepCost(step: PreviewStep): string {
  const en = actionLang() === "en";
  if (!step.spends_money) return en ? "0 cr. (free)" : "0 кр. (бесплатно)";
  return step.cost ? formatCredits(step.cost.low, step.cost.high, step.cost.known) : en ? "unknown" : "неизвестно";
}

export function formatTotalCost(preview: PlanPreview): string {
  const en = actionLang() === "en";
  // Ответ сервера может прийти без cost (старый сервер, урезанный ответ): не падать.
  const cost = preview.cost;
  if (!cost) return en ? "unknown" : "неизвестно";
  const base = formatCredits(cost.low, cost.high, true);
  if ((cost.unknown_steps ?? 0) > 0) {
    const n = cost.unknown_steps;
    if (en) {
      return cost.low === 0 && cost.high === 0
        ? `unknown (steps without estimate: ${n})`
        : `${base} plus unknown (steps without estimate: ${n})`;
    }
    return cost.low === 0 && cost.high === 0
      ? `неизвестно (шагов без оценки: ${n})`
      : `${base} и ещё неизвестно (шагов без оценки: ${n})`;
  }
  return base;
}

export interface ParamInfo { label: string; hint?: string }

export const PARAM_RU: Record<string, ParamInfo> = {
  project_id: { label: "Проект" },
  node_type: { label: "Медиа-нода", hint: "videos, items, music и т.д." },
  key: { label: "Ключ задачи", hint: "например clip_005" },
  provider: { label: "Провайдер", hint: "kie или outsee" },
  reason: { label: "Причина", hint: "что проверено в кабинете провайдера" },
  frame_id: { label: "Номер кадра", hint: "номер кадра на доске монтажа" },
  frame_number: { label: "Номер кадра", hint: "порядковый номер кадра в сцене" },
  frame_ids: { label: "Кадры", hint: "список номеров кадров" },
  frame_numbers: { label: "Номера кадров", hint: "список номеров; пусто означает все кадры" },
  frame_uuid: { label: "Идентификатор кадра" },
  after_frame_id: { label: "После кадра", hint: "номер кадра, после которого вставить" },
  left_frame_id: { label: "Левый кадр" },
  right_frame_id: { label: "Правый кадр" },
  a_frame: { label: "Первый кадр" },
  b_frame: { label: "Второй кадр" },
  from_frame: { label: "Из кадра" },
  to_frame: { label: "В кадр" },
  a_shot: { label: "План первого кадра", hint: "1 или 2" },
  b_shot: { label: "План второго кадра", hint: "1 или 2" },
  from_shot: { label: "Из плана", hint: "1 или 2" },
  to_shot: { label: "В план", hint: "1 или 2" },
  from_slot: { label: "Из ячейки" },
  to_slot: { label: "В ячейку" },
  shot: { label: "План", hint: "1 или 2" },
  shot_id: { label: "План" },
  slot: { label: "Ячейка" },
  slot_id: { label: "Ячейка" },
  scene_id: { label: "Сцена" },
  scene_number: { label: "Номер сцены" },
  scene_prompt: { label: "Описание сцены" },
  parent_number: { label: "Номер родительского кадра" },
  parent_uuid: { label: "Идентификатор родительского кадра" },
  before_index: { label: "Вставить перед позицией" },
  text: { label: "Текст", hint: "новый текст закадра" },
  prompt: { label: "Описание сцены", hint: "что должно быть в сцене" },
  instruction: { label: "Что изменить", hint: "правка простыми словами" },
  voiceover: { label: "Закадровый текст" },
  value: { label: "Значение" },
  field: { label: "Поле" },
  kind: { label: "Тип" },
  type: { label: "Тип операции" },
  role: { label: "Роль" },
  variant: { label: "Вариант" },
  desc: { label: "Описание" },
  title: { label: "Название" },
  description: { label: "Описание" },
  name: { label: "Название" },
  file: { label: "Файл" },
  category: { label: "Категория" },
  status: { label: "Статус" },
  coverage: { label: "Покрытие" },
  count: { label: "Количество вариантов" },
  ceiling_credits: { label: "Потолок расхода, кредиты", hint: "сколько кредитов вы разрешаете потратить на этот шаг" },
  sound_credits: { label: "Цена звука, кредиты", hint: "верхняя оценка озвучки или звуков по данным проекта" },
  hitl_id: { label: "Номер запроса на проверку", hint: "id запроса из списка ожидающих" },
  topic: { label: "Тема", hint: "тема ролика" },
  topics: { label: "Темы", hint: "список тем, по одной на ролик" },
  hero_mode: { label: "Режим героя", hint: "hero, no_hero или auto" },
  aspect_ratio: { label: "Соотношение сторон", hint: "например 9:16" },
  snapshot_id: { label: "Номер снимка", hint: "id снимка из истории изменений" },
  archive_ref: { label: "Ссылка на архив", hint: "путь к JSON-архиву внутри data, если снимка нет" },
  force: { label: "Перезаписать, даже если значение менялось", hint: "по умолчанию откат отказывает, если значение уже изменено после правки" },
  platforms: { label: "Площадки публикации", hint: "куда опубликовать ролик" },
  caption: { label: "Подпись к публикации", hint: "берётся из темы проекта" },
  max_image_ops: { label: "Макс. операций с картинками", hint: "лимит платных операций с картинками" },
  max_video_ops: { label: "Макс. операций с видео", hint: "лимит платных операций с видео" },
  image_generator: { label: "Генератор картинок", hint: "идентификатор модели" },
  image_resolution: { label: "Разрешение картинок" },
  video_generator: { label: "Генератор видео", hint: "идентификатор модели" },
  video_resolution: { label: "Разрешение видео" },
  node_key: { label: "Ключ ноды", hint: "идентификатор ноды группы" },
  node_ids: { label: "Ноды" },
  group_id: { label: "Группа" },
  ref_id: { label: "Референс" },
  step_code: { label: "Код шага" },
  ops: { label: "Операции" },
  action: { label: "Действие" },
  after: { label: "После" },
  anchors: { label: "Опорные точки" },
  anchor: { label: "Опорная точка" },
  change: { label: "Изменение" },
  main: { label: "Основная" },
  correction: { label: "Поправка" },
  replace_ns: { label: "Заменить номера" },
  clear: { label: "Сбросить" },
  clear_all: { label: "Очистить всё" },
  start: { label: "Начало" },
  end: { label: "Конец" },
  full: { label: "Весь отрезок" },
  method: { label: "Метод" },
  force_asr: { label: "Принудительно распознать речь" },
  bgm_level: { label: "Громкость фоновой музыки" },
  skip_intro_enabled: { label: "Пропускать заставку" },
  skip_intro_seconds: { label: "Длина заставки, сек." },
  subtitles_enabled: { label: "Субтитры" },
  post_voiceover_tail_seconds: { label: "Пауза после закадра, сек." },
  enabled: { label: "Включено", hint: "да или нет" },
  candidate: { label: "Новое содержимое" },
  rationale: { label: "Причина изменения" },
  tier: { label: "Уровень" },
  target: { label: "Цель изменения" },
  proposal_id: { label: "Предложение" },
  expected_digest: { label: "Ожидаемый отпечаток предложения" },
  expected_version: { label: "Ожидаемая версия" },
  limit: { label: "Сколько показать" },
  content: { label: "Текст промта" },
  source_path: { label: "Файл на сервере", hint: "путь подставляет сервер" },
  data_base64: { label: "Содержимое файла" },
  filename: { label: "Имя файла" },
  min_llm_requests: { label: "Мин. запросов к модели", hint: "заявка стоимости" },
  max_llm_requests: { label: "Макс. запросов к модели", hint: "заявка стоимости" },
  max_input_tokens: { label: "Макс. токенов на входе", hint: "заявка стоимости" },
  max_output_tokens: { label: "Макс. токенов на выходе", hint: "заявка стоимости" },
  checkMode: { label: "Режим проверки" },
  checkFix: { label: "Исправлять по проверке" },
  checkPromptSource: { label: "Источник критериев проверки" },
  emitKinds: { label: "Виды выхода" },
  outputMode: { label: "Режим выхода" },
  takeFromEdges: { label: "Брать данные со стрелок" },
  useSnapshot: { label: "Использовать снимок" },
  disabled: { label: "Отключено" },
  model_id: { label: "Модель" },
  check_mode: { label: "Проверка ноды" },
  check_fix: { label: "Проверка исправляет" },
  prompt_variant: { label: "Вариант промта" },
  retry_profile: { label: "Повторы при сбое", hint: "safe — обычные, fast — короткие" },
  branches: { label: "Ветки ок / не ок" },
  reasoning_effort: { label: "Уровень рассуждений модели", hint: "low — низкий, medium — средний, high — высокий" },
  edits: { label: "Замены в тексте промта" },
  append: { label: "Дописать в промт", hint: "текст, который добавится в конец промта" },
  allow_auto_chain: { label: "Запускать следующие шаги автоматически", hint: "после этого шага цепочка пойдёт дальше сама" },
  stop_after_node_key: { label: "Остановиться после ноды", hint: "цепочка нод GPT дальше этой ноды не пойдёт" },
  enable_auto_mode: { label: "Включить автоматический режим проекта" },
  mode: { label: "Режим" },
  preempt_running: { label: "Прервать идущий шаг", hint: "остановить текущую генерацию и начать заново" },
  project_ids: { label: "Проекты", hint: "список номеров проектов" },
  target_node_key: { label: "Нода, которую меняем", hint: "ключ ноды на канвасе" },
  target_node_type: { label: "Тип ноды, которую меняем" },
  template_project_id: { label: "Проект-образец", hint: "с него копируются настройки и ноды" },
  title_prefix: { label: "Начало названия", hint: "к нему добавится номер или тема" },
  titles: { label: "Названия проектов", hint: "по одному на проект" },
  workers: { label: "Сколько проектов параллельно" },
};

const PARAM_EN: Record<string, ParamInfo> = {
  project_id: { label: "Project" },
  node_type: { label: "Media node", hint: "videos, items, music, etc." },
  key: { label: "Task key", hint: "e.g. clip_005" },
  provider: { label: "Provider", hint: "kie or outsee" },
  reason: { label: "Reason", hint: "what you checked in the provider dashboard" },
  frame_id: { label: "Frame number", hint: "frame number on the montage board" },
  frame_number: { label: "Frame number", hint: "frame sequence number in the scene" },
  frame_ids: { label: "Frames", hint: "list of frame numbers" },
  frame_numbers: { label: "Frame numbers", hint: "list of numbers; empty means all frames" },
  frame_uuid: { label: "Frame ID" },
  after_frame_id: { label: "After frame", hint: "frame number to insert after" },
  left_frame_id: { label: "Left frame" },
  right_frame_id: { label: "Right frame" },
  a_frame: { label: "First frame" },
  b_frame: { label: "Second frame" },
  from_frame: { label: "From frame" },
  to_frame: { label: "To frame" },
  a_shot: { label: "First frame shot", hint: "1 or 2" },
  b_shot: { label: "Second frame shot", hint: "1 or 2" },
  from_shot: { label: "From shot", hint: "1 or 2" },
  to_shot: { label: "To shot", hint: "1 or 2" },
  from_slot: { label: "From cell" },
  to_slot: { label: "To cell" },
  shot: { label: "Shot", hint: "1 or 2" },
  shot_id: { label: "Shot" },
  slot: { label: "Cell" },
  slot_id: { label: "Cell" },
  scene_id: { label: "Scene" },
  scene_number: { label: "Scene number" },
  scene_prompt: { label: "Scene description" },
  parent_number: { label: "Parent frame number" },
  parent_uuid: { label: "Parent frame ID" },
  before_index: { label: "Insert before position" },
  text: { label: "Text", hint: "new voiceover text" },
  prompt: { label: "Scene description", hint: "what should be in the scene" },
  instruction: { label: "What to change", hint: "edit in plain words" },
  voiceover: { label: "Voiceover script" },
  value: { label: "Value" },
  field: { label: "Field" },
  kind: { label: "Type" },
  type: { label: "Operation type" },
  role: { label: "Role" },
  variant: { label: "Variant" },
  desc: { label: "Description" },
  title: { label: "Title" },
  description: { label: "Description" },
  name: { label: "Name" },
  file: { label: "File" },
  category: { label: "Category" },
  status: { label: "Status" },
  coverage: { label: "Coverage" },
  count: { label: "Number of variants" },
  ceiling_credits: { label: "Spend cap, credits", hint: "how many credits you allow this step to spend" },
  sound_credits: { label: "Sound price, credits", hint: "upper estimate of voiceover or sound from project data" },
  hitl_id: { label: "Review request number", hint: "request id from the pending list" },
  topic: { label: "Topic", hint: "video topic" },
  topics: { label: "Topics", hint: "list of topics, one per video" },
  hero_mode: { label: "Character mode", hint: "hero, no_hero or auto" },
  aspect_ratio: { label: "Aspect ratio", hint: "e.g. 9:16" },
  snapshot_id: { label: "Snapshot number", hint: "snapshot id from change history" },
  archive_ref: { label: "Archive reference", hint: "path to the JSON archive inside data when no snapshot exists" },
  force: { label: "Overwrite even if the value changed", hint: "by default rollback refuses if the value changed after the edit" },
  platforms: { label: "Publishing platforms", hint: "where to publish the video" },
  caption: { label: "Publication caption", hint: "taken from the project topic" },
  max_image_ops: { label: "Max image operations", hint: "limit of paid image operations" },
  max_video_ops: { label: "Max video operations", hint: "limit of paid video operations" },
  image_generator: { label: "Image generator", hint: "model id" },
  image_resolution: { label: "Image resolution" },
  video_generator: { label: "Video generator", hint: "model id" },
  video_resolution: { label: "Video resolution" },
  node_key: { label: "Node key", hint: "node id within the group" },
  node_ids: { label: "Nodes" },
  group_id: { label: "Group" },
  ref_id: { label: "Reference" },
  step_code: { label: "Step code" },
  ops: { label: "Operations" },
  action: { label: "Action" },
  after: { label: "After" },
  anchors: { label: "Anchors" },
  anchor: { label: "Anchor" },
  change: { label: "Change" },
  main: { label: "Main" },
  correction: { label: "Correction" },
  replace_ns: { label: "Replace numbers" },
  clear: { label: "Reset" },
  clear_all: { label: "Clear all" },
  start: { label: "Start" },
  end: { label: "End" },
  full: { label: "Whole segment" },
  method: { label: "Method" },
  force_asr: { label: "Force speech recognition" },
  bgm_level: { label: "Background music volume" },
  skip_intro_enabled: { label: "Skip intro" },
  skip_intro_seconds: { label: "Intro length, sec." },
  subtitles_enabled: { label: "Subtitles" },
  post_voiceover_tail_seconds: { label: "Pause after voiceover, sec." },
  enabled: { label: "Enabled", hint: "yes or no" },
  candidate: { label: "New content" },
  rationale: { label: "Reason for change" },
  tier: { label: "Tier" },
  target: { label: "Change target" },
  proposal_id: { label: "Proposal" },
  expected_digest: { label: "Expected proposal digest" },
  expected_version: { label: "Expected version" },
  limit: { label: "How many to show" },
  content: { label: "Prompt text" },
  source_path: { label: "File on the server", hint: "server fills in the path" },
  data_base64: { label: "File content" },
  filename: { label: "File name" },
  min_llm_requests: { label: "Min model requests", hint: "cost request" },
  max_llm_requests: { label: "Max model requests", hint: "cost request" },
  max_input_tokens: { label: "Max input tokens", hint: "cost request" },
  max_output_tokens: { label: "Max output tokens", hint: "cost request" },
  checkMode: { label: "Check mode" },
  checkFix: { label: "Fix by check" },
  checkPromptSource: { label: "Check criteria source" },
  emitKinds: { label: "Output kinds" },
  outputMode: { label: "Output mode" },
  takeFromEdges: { label: "Take data from edges" },
  useSnapshot: { label: "Use snapshot" },
  disabled: { label: "Disabled" },
  model_id: { label: "Model" },
  check_mode: { label: "Node check" },
  check_fix: { label: "Check fixes" },
  prompt_variant: { label: "Prompt variant" },
  retry_profile: { label: "Retries on failure", hint: "safe — regular, fast — short" },
  branches: { label: "OK / not OK branches" },
  reasoning_effort: { label: "Model reasoning effort", hint: "low — low, medium — medium, high — high" },
  edits: { label: "Prompt text replacements" },
  append: { label: "Append to prompt", hint: "text appended to the end of the prompt" },
  allow_auto_chain: { label: "Run next steps automatically", hint: "after this step the chain continues by itself" },
  stop_after_node_key: { label: "Stop after node", hint: "the GPT node chain stops after this node" },
  enable_auto_mode: { label: "Enable automatic project mode" },
  mode: { label: "Mode" },
  preempt_running: { label: "Interrupt running step", hint: "stop the current generation and start over" },
  project_ids: { label: "Projects", hint: "list of project numbers" },
  target_node_key: { label: "Node to change", hint: "node key on the canvas" },
  target_node_type: { label: "Node type to change" },
  template_project_id: { label: "Template project", hint: "settings and nodes are copied from it" },
  title_prefix: { label: "Title prefix", hint: "number or topic is appended to it" },
  titles: { label: "Project titles", hint: "one per project" },
  workers: { label: "How many projects in parallel" },
};

export const paramLabel = (name: string): string => (actionLang() === "en" ? PARAM_EN : PARAM_RU)[name]?.label ?? name;
export const paramHint = (name: string): string | undefined => (actionLang() === "en" ? PARAM_EN : PARAM_RU)[name]?.hint;

export function describeParams(params: Record<string, unknown> | undefined | null): string {
  const en = actionLang() === "en";
  const entries = Object.entries(params ?? {});
  if (entries.length === 0) return en ? "no parameters" : "без параметров";
  return entries
    .map(([k, v]) => {
      const val = typeof v === "string" ? v : typeof v === "boolean" ? (v ? (en ? "yes" : "да") : en ? "no" : "нет") : JSON.stringify(v);
      const short = val.length > 80 ? `${val.slice(0, 80)}…` : val;
      return `${paramLabel(k)}: ${short}`;
    })
    .join("; ");
}

const OUTCOME_RU_BASE: Record<string, string> = {
  proposed: "предложен",
  approved: "подтверждён",
  consumed: "использовано",
  start: "запущен",
  resume: "продолжен после перезапуска",
  requested: "запрошено",
  running: "выполняется",
  succeeded: "готово",
  failed: "ошибка",
  stopped: "остановлен",
  blocked: "заблокировано",
  unknown: "неизвестно",
  skipped: "пропущен",
  cancelled: "отменён",
  interrupted: "прервано перезапуском",
  pending: "ожидает",
};

const OUTCOME_EN: Record<string, string> = {
  proposed: "proposed",
  approved: "approved",
  consumed: "used",
  start: "started",
  resume: "resumed after restart",
  requested: "requested",
  running: "running",
  succeeded: "done",
  failed: "error",
  stopped: "stopped",
  blocked: "blocked",
  unknown: "unknown",
  skipped: "skipped",
  cancelled: "cancelled",
  interrupted: "interrupted by restart",
  pending: "pending",
};

export const OUTCOME_RU: Record<string, string> = pickMap(OUTCOME_RU_BASE, OUTCOME_EN);
export const outcomeRu = (o: string | null | undefined): string => (o ? (OUTCOME_RU[o] ?? o) : "");

const STOP_REASON_RU_BASE: Record<string, string> = {
  operator_stop: "остановлено оператором",
  kill_switch_active: "включён аварийный стоп оркестратора",
  resume_window_expired: "прошло слишком много времени после прерывания: нужно новое подтверждение",
};

const STOP_REASON_EN: Record<string, string> = {
  operator_stop: "stopped by the operator",
  kill_switch_active: "orchestrator emergency stop is on",
  resume_window_expired: "too much time passed after the interruption: new approval required",
};

export const STOP_REASON_RU: Record<string, string> = pickMap(STOP_REASON_RU_BASE, STOP_REASON_EN);
export const stopReasonRu = (r: string): string => STOP_REASON_RU[r] ?? r;

export function serverTextRu(t: string | null | undefined): string {
  if (!t) return "";
  let m: RegExpMatchArray | null;
  if (actionLang() === "en") {
    if ((m = t.match(/^step (\d+): ([\s\S]*)$/))) return `step ${Number(m[1]) + 1}: ${serverTextRu(m[2])}`;
    if (/^outcome unknown after interruption/.test(t)) return "outcome unknown after interruption; manual review required";
    if (/^timeout \(outcome unknown\)/.test(t)) return "timed out; outcome unknown";
    if ((m = t.match(/^check failed: ActionCallError: HTTP (\d+): ([\s\S]*)$/))) return `check failed (HTTP ${m[1]}): ${m[2]}`;
    if ((m = t.match(/^check failed: ([\s\S]*)$/))) return `check failed: ${m[1]}`;
    if ((m = t.match(/^dependency (\d+) not satisfied/))) return `step ${Number(m[1]) + 1}, which this step depends on, was not completed`;
    if ((m = t.match(/^precondition (\S+) failed/))) return `precondition (${m[1]}) failed`;
    if ((m = t.match(/^budget: (\S+)/))) return `budget limit (${m[1]})`;
    return t;
  }
  if ((m = t.match(/^step (\d+): ([\s\S]*)$/))) return `шаг ${Number(m[1]) + 1}: ${serverTextRu(m[2])}`;
  if (/^outcome unknown after interruption/.test(t)) return "результат неизвестен после прерывания, нужен ручной разбор";
  if (/^timeout \(outcome unknown\)/.test(t)) return "время вышло, результат неизвестен";
  if ((m = t.match(/^check failed: ActionCallError: HTTP (\d+): ([\s\S]*)$/))) return `проверка не пройдена (HTTP ${m[1]}): ${m[2]}`;
  if ((m = t.match(/^check failed: ([\s\S]*)$/))) return `проверка не пройдена: ${m[1]}`;
  if (t === "blocked") return "заблокировано";
  if (t === "invalid params") return "неверные параметры";
  if (t === "step was claimed elsewhere") return "шаг уже взят в работу в другом месте";
  if ((m = t.match(/^dependency (\d+) not satisfied/))) return `не выполнен шаг ${Number(m[1]) + 1}, от которого зависит этот`;
  if ((m = t.match(/^precondition (\S+) failed/))) return `не выполнено условие (${m[1]})`;
  if ((m = t.match(/^budget: (\S+)/))) return `ограничение бюджета (${m[1]})`;
  if (t === "kill_switch_active") return "включён аварийный стоп оркестратора";
  if (t === "operator_stop") return "остановлено оператором";
  if (t === "stopped by operator") return "остановлено оператором";
  if (t === "stopped by kill switch") return "остановлено аварийным стопом";
  return t;
}

let titlesPromise: Promise<Record<string, string>> | null = null;
export function loadActionTitles(): Promise<Record<string, string>> {
  if (!titlesPromise) {
    titlesPromise = getCatalog()
      .then((c) => Object.fromEntries(c.actions.map((a) => [a.id, a.title_ru])))
      .catch(() => { titlesPromise = null; return {} as Record<string, string>; });
  }
  return titlesPromise;
}

export function useActionTitles(): Record<string, string> {
  const [t, setT] = useState<Record<string, string>>({});
  useEffect(() => {
    let off = false;
    void loadActionTitles().then((r) => { if (!off) setT(r); });
    return () => { off = true; };
  }, []);
  return t;
}

export function canRunWithoutApproval(p: PlanPreview): boolean {
  return p.ok && !p.needs_approval;
}

export function canApprove(p: PlanPreview): boolean {
  return p.ok && p.needs_approval && (p.budget ? p.budget.fits : true);
}

export const isTerminal = (s: PlanStatus) => s === "succeeded" || s === "failed" || s === "stopped";

export function macroTitle(m: MacroJson): string {
  return m.title_ru ?? String(m.id);
}

export function macroInitialValues(m: MacroJson, projectId: number): Record<string, string | boolean> {
  const out: Record<string, string | boolean> = {};
  for (const [k, sch] of Object.entries(m.params_schema?.properties ?? {})) {
    if (k === "project_id") out[k] = String(projectId);
    else if (sch.default !== undefined) out[k] = sch.type === "boolean" ? Boolean(sch.default) : String(sch.default);
    else if (sch.type === "boolean") out[k] = false;
    else if (sch.enum && sch.enum.length) out[k] = String(sch.enum[0]);
    else out[k] = "";
  }
  return out;
}

export function buildMacroParams(m: MacroJson, values: Record<string, string | boolean>): { params: Record<string, unknown>; errors: string[] } {
  const params: Record<string, unknown> = {};
  const errors: string[] = [];
  const req = new Set(m.params_schema?.required ?? []);
  for (const [k, sch] of Object.entries(m.params_schema?.properties ?? {})) {
    const raw = values[k];
    const label = sch.title ?? paramLabel(k);
    if (sch.type === "boolean") { params[k] = Boolean(raw); continue; }
    const str = typeof raw === "string" ? raw.trim() : "";
    if (str === "") { if (req.has(k)) errors.push(`Заполните поле: ${label}`); continue; }
    if (sch.type === "integer" || sch.type === "number") {
      const n = Number(str);
      if (!Number.isFinite(n) || (sch.type === "integer" && !Number.isInteger(n))) { errors.push(`${label}: нужно число`); continue; }
      if (sch.minimum != null && n < sch.minimum) errors.push(`${label}: не меньше ${sch.minimum}`);
      if (sch.maximum != null && n > sch.maximum) errors.push(`${label}: не больше ${sch.maximum}`);
      params[k] = n;
    } else {
      params[k] = str;
    }
  }
  return { params, errors };
}

export interface UnresolvedReserve {
  plan_id: string; step_index: number; action_id: string; status: string; held_credits: number; ended_at: string;
  title_ru?: string; status_ru?: string; held_usd?: number;
}

export const listUnresolvedReserves = () =>
  http<{ items: UnresolvedReserve[]; total_held_credits: number }>(`${BASE}/reserves`);

export const releaseReserve = (planId: string, stepIndex: number, reason: string) =>
  http<{ plan_id: string; step_index: number; released_credits: number }>(`${BASE}/reserves/release`, {
    method: "POST",
    body: JSON.stringify({ plan_id: planId, step_index: stepIndex, reason }),
  });
