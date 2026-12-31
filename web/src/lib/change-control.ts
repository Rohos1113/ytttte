import { ApiError, http } from "./api";
import {
  errorCode, previewPlan, serverTextRu,
  type PlanPreview, type PlanPreviewResponse,
} from "./action-layer";
import { readUserPrefs } from "./user-prefs.ts";

function labelLang(): "ru" | "en" {
  try {
    return readUserPrefs().lang === "en" ? "en" : "ru";
  } catch {
    return "ru";
  }
}

function pickMap<T extends Record<string, unknown>>(ru: T, en: T): T {
  return new Proxy(ru, {
    get(target, prop, receiver) {
      if (labelLang() === "en" && typeof prop === "string" && Object.prototype.hasOwnProperty.call(en, prop)) return en[prop];
      return Reflect.get(target, prop, receiver);
    },
  }) as T;
}

const BASE = "/api/change-control";

export type Tier = "T0" | "T1" | "T2" | "T3";
export type ProposalStatus =
  | "proposed" | "approved" | "applied" | "rolled_back" | "failed" | "rejected" | "developer_review";
export type ProposalKind =
  | "suggestion" | "prompt_variant" | "node_options" | "step_params" | "prompt_text" | "developer_review";
export type VersionKind = "baseline" | "apply" | "rollback" | "auto_rollback";

export interface Proposal {
  id: string;
  tier: Tier;
  project_id: number | null;
  node_key: string;
  kind: ProposalKind;
  target: string;
  base_version: number;
  base_digest: string;
  candidate: Record<string, unknown>;
  diff: string;
  digest: string;
  rationale: string;
  proposer: string;
  status: ProposalStatus;
  error: string | null;
  approved_by: string | null;
  approved_at: string | null;
  applied_version: number | null;
  rejected_by?: string | null;
  reject_reason?: string | null;
  rejected_at?: string | null;
  stale?: boolean;
  shadow: { name: string; ok: boolean; note: string }[] | null;
  applicable: boolean;
  can_apply: boolean;
  created_at: string | null;
  updated_at: string | null;
  applied_at: string | null;
  current_version?: number;
  deduplicated?: boolean;
}

export interface ConfigVersion {
  id: number;
  target: string;
  version: number;
  parent_version: number | null;
  kind: VersionKind;
  project_id: number | null;
  node_key: string;
  content: Record<string, unknown>;
  digest: string;
  source_proposal_id: string | null;
  applied_by: string;
  applied_at: string | null;
}

export interface AllowList {
  tiers: Record<Tier, { title_ru: string; applicable: boolean; kinds: string[] }>;
  node_types: Record<string, Record<string, boolean | string[]>>;
  step_param_limits: Record<string, Record<string, { type: string; min: number; max: number }>>;
  max_step_param_factor: number;
  prompt_limits: { min_chars: number; max_chars: number; min_ratio: number; max_ratio: number };
}

export interface ProposalIn {
  tier: Tier;
  kind: ProposalKind;
  rationale: string;
  candidate: Record<string, unknown>;
  project_id?: number;
  node_key?: string;
}


export const getAllowList = () => http<AllowList>(`${BASE}/allow-list`);

export const listProposals = (projectId: number, limit = 200) =>
  http<{ count: number; items: Proposal[] }>(`${BASE}/proposals?project_id=${projectId}&limit=${limit}`);

export const getProposal = (id: string) =>
  http<Proposal>(`${BASE}/proposals/${encodeURIComponent(id)}`);

export const createProposal = (body: ProposalIn) =>
  http<Proposal>(`${BASE}/proposals`, { method: "POST", body: JSON.stringify(body) });

export const listVersions = (target: string, limit = 100) =>
  http<{ target: string; current_version: number; items: ConfigVersion[] }>(
    `${BASE}/versions?target=${encodeURIComponent(target)}&limit=${limit}`);

export const REJECT_REASON_MIN = 3;
export const REJECT_REASON_MAX = 500;

export const rejectProposal = (id: string, reason: string) =>
  http<Proposal>(`${BASE}/proposals/${encodeURIComponent(id)}/reject`, {
    method: "POST", body: JSON.stringify({ reason: reason.trim() }),
  });

export const canReject = (p: Pick<Proposal, "status">) => p.status === "proposed" || p.status === "developer_review";

export type PromptBaseSource = "slot" | "project_override" | "global_active" | "default" | "missing";
export interface PromptBase {
  text: string;
  source: PromptBaseSource;
  variant: string | null;
  text_chars: number;
  truncated: boolean;
  base_text_sha256: string;
  missing_reason?: string | null;
  project_id: number;
  node_key: string;
  node_type: string;
  step: string;
}

export const getPromptBase = (projectId: number, nodeKey: string) =>
  http<PromptBase>(`${BASE}/prompt-base?project_id=${projectId}&node_key=${encodeURIComponent(nodeKey)}`);

const PROMPT_SOURCE_RU_BASE: Record<string, string> = {
  slot: "выбран на самой ноде (слот ноды)",
  project_override: "явный выбор проекта (prompt_overrides)",
  global_active: "общий активный вариант шага",
  default: "вариант по умолчанию",
  missing: "файл не найден",
};

const PROMPT_SOURCE_EN: Record<string, string> = {
  slot: "selected on the node itself (node slot)",
  project_override: "explicit project selection (prompt_overrides)",
  global_active: "shared active step variant",
  default: "default variant",
  missing: "file not found",
};

export const PROMPT_SOURCE_RU: Record<string, string> = pickMap(PROMPT_SOURCE_RU_BASE, PROMPT_SOURCE_EN);
export const promptSourceRu = (s: string) => PROMPT_SOURCE_RU[s] ?? (labelLang() === "en" ? `unknown source (${s})` : `неизвестный источник (${s})`);


export const previewApply = (p: Pick<Proposal, "id" | "digest">): Promise<PlanPreviewResponse> =>
  previewPlan(
    [{ action_id: "change.apply", params: { proposal_id: p.id, expected_digest: p.digest } }],
    labelLang() === "en" ? `Apply proposal ${p.id.slice(0, 8)}` : `Применить предложение ${p.id.slice(0, 8)}`,
  );

export const previewRollback = (target: string, expectedVersion: number, reason = ""): Promise<PlanPreviewResponse> =>
  previewPlan(
    [{
      action_id: "change.rollback",
      params: { target, expected_version: expectedVersion, ...(reason.trim() ? { reason: reason.trim().slice(0, 500) } : {}) },
    }],
    labelLang() === "en" ? `Roll back ${target}` : `Откатить ${target}`,
  );

export function rollbackState(p: Proposal): { ok: boolean; reason: string } | null {
  const en = labelLang() === "en";
  if (p.status !== "applied") return { ok: false, reason: "" };
  if (p.current_version == null || p.applied_version == null) return null;
  if (p.current_version !== p.applied_version) {
    return {
      ok: false,
      reason: en
        ? `The target changed after this apply (current version ${p.current_version}, applied version was ${p.applied_version}): rollback from here is unavailable.`
        : `После этого применения цель менялась (сейчас версия ${p.current_version}, применена была ${p.applied_version}): откат отсюда недоступен.`,
    };
  }
  if (p.applied_version < 2) return {
    ok: false,
    reason: en ? "The applied version is less than 2: there is nothing to roll back to." : "Версия применения меньше 2: откатывать не к чему.",
  };
  return { ok: true, reason: "" };
}


const TIER_LABEL_RU_BASE: Record<Tier, string> = {
  T0: "подсказка",
  T1: "параметр",
  T2: "текст промпта",
  T3: "на ревью разработчику",
};

const TIER_LABEL_EN: Record<Tier, string> = {
  T0: "suggestion",
  T1: "parameter",
  T2: "prompt text",
  T3: "for developer review",
};

export const TIER_LABEL_RU: Record<Tier, string> = pickMap(TIER_LABEL_RU_BASE, TIER_LABEL_EN);

const TIER_HINT_RU_BASE: Record<Tier, string> = {
  T0: "Совет оператору. Не применяется: у него нет исполнителя.",
  T1: "Параметр из явного списка или выбор готового варианта промпта. Применяется после вашего подтверждения.",
  T2: "Новый текст промпта этой ноды (создаётся новый вариант, общие файлы не трогаются). Применяется после вашего подтверждения.",
  T3: "Код, логика, общие файлы: только запись для разработчика. Автоматически не применяется никогда.",
};

const TIER_HINT_EN: Record<Tier, string> = {
  T0: "Advice for the operator. Not applied: it has no executor.",
  T1: "A parameter from the explicit list or a choice of a ready prompt variant. Applied after your confirmation.",
  T2: "New prompt text for this node (a new variant is created, shared files are not touched). Applied after your confirmation.",
  T3: "Code, logic, shared files: developer record only. Never applied automatically.",
};

export const TIER_HINT_RU: Record<Tier, string> = pickMap(TIER_HINT_RU_BASE, TIER_HINT_EN);

const KIND_LABEL_RU_BASE: Record<string, string> = {
  suggestion: "совет",
  prompt_variant: "выбор готового варианта промпта",
  step_params: "параметры шага",
  node_options: "настройки ноды",
  prompt_text: "новый текст промпта",
  developer_review: "запись для разработчика",
};

const KIND_LABEL_EN: Record<string, string> = {
  suggestion: "suggestion",
  prompt_variant: "choice of a ready prompt variant",
  step_params: "step parameters",
  node_options: "node settings",
  prompt_text: "new prompt text",
  developer_review: "developer record",
};

export const KIND_LABEL_RU: Record<string, string> = pickMap(KIND_LABEL_RU_BASE, KIND_LABEL_EN);
export const kindLabel = (k: string) => KIND_LABEL_RU[k] ?? (labelLang() === "en" ? `unknown kind (${k})` : `неизвестный вид (${k})`);

const STATUS_LABEL_RU_BASE: Record<ProposalStatus, string> = {
  proposed: "предложено",
  approved: "подтверждено, идёт применение",
  applied: "применено",
  rolled_back: "откачено",
  failed: "не применено (ошибка)",
  rejected: "отклонено оператором",
  developer_review: "ждёт разработчика",
};

const STATUS_LABEL_EN: Record<ProposalStatus, string> = {
  proposed: "proposed",
  approved: "confirmed, applying",
  applied: "applied",
  rolled_back: "rolled back",
  failed: "not applied (error)",
  rejected: "rejected by operator",
  developer_review: "waiting for developer",
};

export const STATUS_LABEL_RU: Record<ProposalStatus, string> = pickMap(STATUS_LABEL_RU_BASE, STATUS_LABEL_EN);
export const statusLabel = (s: string) => STATUS_LABEL_RU[s as ProposalStatus] ?? (labelLang() === "en" ? `unknown state (${s})` : `неизвестное состояние (${s})`);

const VERSION_KIND_RU_BASE: Record<VersionKind, string> = {
  baseline: "исходное значение",
  apply: "применение",
  rollback: "откат",
  auto_rollback: "автоматический откат после неудачной проверки",
};

const VERSION_KIND_EN: Record<VersionKind, string> = {
  baseline: "initial value",
  apply: "apply",
  rollback: "rollback",
  auto_rollback: "automatic rollback after a failed check",
};

export const VERSION_KIND_RU: Record<VersionKind, string> = pickMap(VERSION_KIND_RU_BASE, VERSION_KIND_EN);
export const versionKindLabel = (k: string) => VERSION_KIND_RU[k as VersionKind] ?? (labelLang() === "en" ? `unknown kind (${k})` : `неизвестный вид (${k})`);

const TARGET_PART_RU_BASE: Record<string, string> = {
  prompt: "промпт",
  options: "настройки ноды",
  step_params: "параметры шага",
};

const TARGET_PART_EN: Record<string, string> = {
  prompt: "prompt",
  options: "node settings",
  step_params: "step parameters",
};

export const TARGET_PART_RU: Record<string, string> = pickMap(TARGET_PART_RU_BASE, TARGET_PART_EN);

export function describeTarget(target: string): string {
  const m = target.match(/^project:(\d+):([^:]+):(prompt|options|step_params)$/);
  if (!m) return target;
  return `${labelLang() === "en" ? "node" : "нода"} ${m[2]} · ${TARGET_PART_RU[m[3]]}`;
}

export const shortDigest = (d: string | null | undefined, n = 12) => (d ? d.slice(0, n) : "—");

export type ProposerKind = "planner" | "operator" | "other";
export function describeProposer(proposer: string): { kind: ProposerKind; label: string } {
  const en = labelLang() === "en";
  if (proposer.startsWith("planner:")) return { kind: "planner", label: en ? "planner" : "планировщик" };
  if (proposer.startsWith("web_operator:") || proposer === "local_web_operator") return { kind: "operator", label: en ? "operator" : "оператор" };
  if (proposer.startsWith("model:") || proposer.startsWith("agent:") || proposer === "system") {
    const kind = proposer.split(":")[0];
    return {
      kind: "other",
      label: kind === "model"
        ? (en ? "model" : "модель")
        : kind === "agent"
          ? (en ? "agent" : "агент")
          : (en ? "system" : "система"),
    };
  }
  return { kind: "other", label: proposer || (en ? "unknown" : "неизвестно") };
}

export function describeHuman(who: string | null | undefined): string {
  const en = labelLang() === "en";
  if (!who) return en ? "unknown" : "неизвестно";
  if (who === "local_web_operator") return en ? "local operator" : "локальный оператор";
  if (who === "auto_rollback") return en ? "system (auto-rollback)" : "система (автооткат)";
  if (who === "baseline") return en ? "system (initial value snapshot)" : "система (снимок исходного значения)";
  if (who.startsWith("web_operator:")) return `${en ? "operator" : "оператор"} ${who.slice("web_operator:".length, "web_operator:".length + 6)}`;
  if (who.startsWith("planner:")) return `${en ? "planner" : "планировщик"} (${who.slice(8, 14)})`;
  return who;
}

export function formatWhen(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(labelLang() === "en" ? "en-US" : "ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}


export type DiffLineKind = "add" | "del" | "ctx" | "hunk" | "meta";
export interface DiffLine { kind: DiffLineKind; text: string }

export function parseUnifiedDiff(diff: string): { lines: DiffLine[]; added: number; removed: number; truncated: boolean } {
  const out: DiffLine[] = [];
  let added = 0;
  let removed = 0;
  let truncated = false;
  let headerDone = false;
  for (const raw of diff.split("\n")) {
    if (/^\.\.\. \[diff truncated\]$/.test(raw)) { truncated = true; continue; }
    if (!headerDone && (raw.startsWith("--- ") || raw.startsWith("+++ "))) { out.push({ kind: "meta", text: raw }); continue; }
    if (raw.startsWith("@@")) { headerDone = true; out.push({ kind: "hunk", text: raw }); continue; }
    headerDone = true;
    if (raw.startsWith("+")) { added += 1; out.push({ kind: "add", text: raw.slice(1) }); }
    else if (raw.startsWith("-")) { removed += 1; out.push({ kind: "del", text: raw.slice(1) }); }
    else out.push({ kind: "ctx", text: raw.startsWith(" ") ? raw.slice(1) : raw });
  }
  return { lines: out, added, removed, truncated };
}

export interface ParamRow { name: string; before: string; after: string }

const PARAM_NAME_RU_BASE: Record<string, string> = {
  duration_seconds: "Длительность, сек.",
  cell_min_chars: "Минимум символов в ячейке",
  cell_max_chars: "Максимум символов в ячейке",
  cell_avg_min: "Среднее по ячейкам: минимум",
  cell_avg_max: "Среднее по ячейкам: максимум",
  outputMode: "Режим вывода",
  emitKinds: "Что выдаёт нода",
  checkFix: "Правка по результатам проверки",
  useSnapshot: "Использовать снимок",
  variant: "Вариант промпта",
};

const PARAM_NAME_EN: Record<string, string> = {
  duration_seconds: "Duration, sec.",
  cell_min_chars: "Minimum characters per cell",
  cell_max_chars: "Maximum characters per cell",
  cell_avg_min: "Cell average: minimum",
  cell_avg_max: "Cell average: maximum",
  outputMode: "Output mode",
  emitKinds: "What the node emits",
  checkFix: "Fix based on check results",
  useSnapshot: "Use snapshot",
  variant: "Prompt variant",
};

const PARAM_NAME_RU = pickMap(PARAM_NAME_RU_BASE, PARAM_NAME_EN);

const OUTPUT_MODE_RU_BASE: Record<string, string> = { text: "текст", project_file: "файл проекта", sidecar: "боковой файл" };
const OUTPUT_MODE_EN: Record<string, string> = { text: "text", project_file: "project file", sidecar: "sidecar file" };
const OUTPUT_MODE_RU = pickMap(OUTPUT_MODE_RU_BASE, OUTPUT_MODE_EN);

const EMIT_KIND_RU_BASE: Record<string, string> = { result: "результат", reply_txt: "ответ (txt)", analysis: "анализ", inputs: "входные данные" };
const EMIT_KIND_EN: Record<string, string> = { result: "result", reply_txt: "reply (txt)", analysis: "analysis", inputs: "input data" };
const EMIT_KIND_RU = pickMap(EMIT_KIND_RU_BASE, EMIT_KIND_EN);

export function paramNameRu(name: string): string {
  const dot = name.indexOf(".");
  const field = dot >= 0 ? name.slice(dot + 1) : name;
  const base = PARAM_NAME_RU[field] ?? field;
  return dot >= 0 ? `${base} (${labelLang() === "en" ? "step" : "шаг"} ${name.slice(0, dot)})` : base;
}

export function paramValueRu(raw: string, field = ""): string {
  const en = labelLang() === "en";
  const t = raw.trim();
  if (t === "True") return en ? "yes" : "да";
  if (t === "False") return en ? "no" : "нет";
  if (t === "None" || t === "") return en ? "not set" : "не задано";
  const list = t.match(/^\[(.*)\]$/);
  if (list) {
    const items = list[1].split(",").map((x) => x.trim().replace(/^'|'$/g, "")).filter(Boolean);
    return items.map((x) => EMIT_KIND_RU[x] ?? x).join(", ") || (en ? "empty" : "пусто");
  }
  const q = t.match(/^'(.*)'$/);
  if (q) return field.endsWith("outputMode") ? (OUTPUT_MODE_RU[q[1]] ?? q[1]) : q[1];
  return t;
}

export function parseParamDiff(diff: string): ParamRow[] | null {
  const rows: ParamRow[] = [];
  for (const line of diff.split("\n")) {
    if (!line.trim()) continue;
    const m = line.match(/^(.+?): (.*) -> (.*)$/);
    if (!m) return null;
    const fieldKey = m[1].includes(".") ? m[1].slice(m[1].indexOf(".") + 1) : m[1];
    rows.push({ name: paramNameRu(m[1]), before: paramValueRu(m[2], fieldKey), after: paramValueRu(m[3], fieldKey) });
  }
  return rows.length ? rows : null;
}

export function describeVersionContent(c: Record<string, unknown>): string {
  const en = labelLang() === "en";
  const parts: string[] = [];
  if (typeof c.variant === "string") parts.push(en ? `variant "${c.variant}"` : `вариант «${c.variant}»`);
  if (typeof c.text_chars === "number") parts.push(en ? `text ${c.text_chars} chars` : `текст ${c.text_chars} симв.`);
  if (c.values && typeof c.values === "object") {
    for (const [k, v] of Object.entries(c.values as Record<string, unknown>)) {
      const shown = v == null
        ? (en ? "not set" : "не задано")
        : typeof v === "boolean"
          ? (v ? (en ? "yes" : "да") : (en ? "no" : "нет"))
          : Array.isArray(v)
            ? v.map((x) => EMIT_KIND_RU[String(x)] ?? String(x)).join(", ")
            : typeof v === "string" ? (OUTPUT_MODE_RU[v] ?? v) : String(v);
      parts.push(`${PARAM_NAME_RU[k] ?? k}: ${shown}`);
    }
  }
  return parts.join(" · ") || (en ? "content not shown" : "содержимое не показано");
}


const CC_ERROR_RU_BASE: Record<string, string> = {
  operator_required: "Применять, откатывать и отклонять предложения может только оператор-человек.",
  status_not_rejectable: "Это предложение уже нельзя отклонить: отклонять можно только предложенные и ожидающие разработчика.",
  proposal_not_found: "Предложение не найдено.",
  digest_mismatch: "Предложение изменилось после того, как вы его открыли (не совпал контрольный хэш). Обновите список и откройте его заново.",
  proposal_tampered: "Сохранённое предложение не совпадает со своим хэшем. Применять его нельзя: нужен разбор разработчиком.",
  tier_not_applicable: "Предложения этого уровня не применяются автоматически никогда (только T1 и T2).",
  status_not_applicable: "Предложение уже не в том состоянии, когда его можно применить.",
  project_busy: "В проекте сейчас выполняется шаг или другой план. Дождитесь окончания и повторите.",
  stale_base: "Предложение устарело: после его создания значение или версия цели изменились. Составьте предложение заново на актуальном значении.",
  lint_failed: "Проверка не пройдена.",
  shadow_failed: "Пробный прогон перед применением не пройден: ничего не записано.",
  verification_failed: "После записи значение не совпало с ожидаемым: прежнее значение возвращено автоматически, предложение помечено как неудавшееся.",
  rollback_failed: "Не удалось вернуть прежнее значение. Нужен ручной разбор: проверьте настройки ноды.",
  nothing_to_roll_back: "Откатывать нечего: цель на исходной версии.",
  bad_target: "Некорректная цель изменения.",
  node_not_found: "Нода не найдена на канвасе проекта.",
  project_not_found: "Проект не найден.",
  bad_tier: "Неизвестный уровень предложения.",
  kind_tier_mismatch: "Этот вид изменения не относится к выбранному уровню.",
  bad_rationale: "Обоснование обязательно (до 1000 символов).",
  proposer_required: "Не удалось определить автора предложения.",
  bad_candidate: "Содержимое предложения заполнено неверно.",
  project_required: "Для T1 и T2 нужны проект и нода.",
  bad_node_key: "Идентификатор ноды содержит недопустимые символы.",
  node_type_not_allowed: "Для этого типа ноды изменения не разрешены (разрешены: Каркас, Площадка, Шоты, Работа с GPT).",
  kind_not_allowed: "Этот вид изменения не разрешён на ноде такого типа.",
  field_not_allowed: "Это поле нельзя менять (его нет в списке разрешённых).",
  variant_not_found: "Такого готового варианта промпта нет у этого шага.",
  too_many_open: "У проекта слишком много открытых предложений (максимум 50). Примените или закройте часть.",
};

const CC_ERROR_EN: Record<string, string> = {
  operator_required: "Only a human operator can apply, roll back, or reject proposals.",
  status_not_rejectable: "This proposal can no longer be rejected: only proposed and developer-review proposals can be rejected.",
  proposal_not_found: "Proposal not found.",
  digest_mismatch: "The proposal changed after you opened it (the control hash did not match). Refresh the list and open it again.",
  proposal_tampered: "The saved proposal does not match its hash. It cannot be applied: a developer needs to investigate.",
  tier_not_applicable: "Proposals of this tier are never applied automatically (only T1 and T2).",
  status_not_applicable: "The proposal is no longer in a state where it can be applied.",
  project_busy: "A step or another plan is currently running in the project. Wait for it to finish and try again.",
  stale_base: "The proposal is stale: the target value or version changed after it was created. Create the proposal again based on the current value.",
  lint_failed: "The check failed.",
  shadow_failed: "The trial run before applying failed: nothing was written.",
  verification_failed: "After writing, the value did not match the expected one: the previous value was restored automatically and the proposal is marked as failed.",
  rollback_failed: "Failed to restore the previous value. Manual investigation is needed: check the node settings.",
  nothing_to_roll_back: "There is nothing to roll back: the target is at its initial version.",
  bad_target: "Invalid change target.",
  node_not_found: "Node not found on the project canvas.",
  project_not_found: "Project not found.",
  bad_tier: "Unknown proposal tier.",
  kind_tier_mismatch: "This change kind does not belong to the selected tier.",
  bad_rationale: "A rationale is required (up to 1000 characters).",
  proposer_required: "Could not determine the proposal author.",
  bad_candidate: "The proposal content is filled in incorrectly.",
  project_required: "T1 and T2 require a project and a node.",
  bad_node_key: "The node ID contains invalid characters.",
  node_type_not_allowed: "Changes are not allowed for this node type (allowed: Skeleton, Platform, Shots, GPT work).",
  kind_not_allowed: "This change kind is not allowed for a node of this type.",
  field_not_allowed: "This field cannot be changed (it is not in the allowed list).",
  variant_not_found: "This step has no such ready prompt variant.",
  too_many_open: "The project has too many open proposals (maximum 50). Apply or close some of them.",
};

export const CC_ERROR_RU: Record<string, string> = pickMap(CC_ERROR_RU_BASE, CC_ERROR_EN);

export function lintErrorRu(msg: string): string | null {
  const en = labelLang() === "en";
  let m: RegExpMatchArray | null;
  if ((m = msg.match(/^text shorter than (\d+) chars$/))) return en
    ? `The text is shorter than ${m[1]} characters.`
    : `Текст короче ${m[1]} символов.`;
  if ((m = msg.match(/^text longer than (\d+) chars$/))) return en
    ? `The text is longer than ${m[1]} characters.`
    : `Текст длиннее ${m[1]} символов.`;
  if (msg === "text contains control characters") return en
    ? "The text contains control characters."
    : "В тексте есть управляющие символы.";
  if (msg === "text equals the current prompt") return en
    ? "The text matches the current prompt: there is nothing to change."
    : "Текст совпадает с текущим промптом: менять нечего.";
  if ((m = msg.match(/^text is ([\d.]+) of the current size \(min ([\d.]+)\)$/))) return en
    ? `The text is too short: ${m[1]} of the current size, at least ${m[2]} is required.`
    : `Текст слишком короткий: ${m[1]} от текущего размера, нужно не меньше ${m[2]}.`;
  if ((m = msg.match(/^text is ([\d.]+) of the current size \(max ([\d.]+)\)$/))) return en
    ? `The text is too long: ${m[1]} of the current size, at most ${m[2]} is allowed.`
    : `Текст слишком длинный: ${m[1]} от текущего размера, нужно не больше ${m[2]}.`;
  if ((m = msg.match(/^required placeholders lost: \[(.*)\]$/))) return en
    ? `Required placeholders lost: ${m[1].replace(/'/g, "")}.`
    : `Потеряны обязательные подстановки: ${m[1].replace(/'/g, "")}.`;
  if ((m = msg.match(/^unknown placeholders added: \[(.*)\]$/))) return en
    ? `Unknown placeholders added: ${m[1].replace(/'/g, "")}.`
    : `Добавлены неизвестные подстановки: ${m[1].replace(/'/g, "")}.`;
  if ((m = msg.match(/^contract markers lost: \[(.*)\]$/))) return en
    ? `Required response format markers lost: ${m[1].replace(/'/g, "")}.`
    : `Потеряны обязательные маркеры формата ответа: ${m[1].replace(/'/g, "")}.`;
  if (msg === "text contains credential-like content" || msg === "credential-like content" || msg === "diff contains credential-like content")
    return en
      ? "The content looks like a secret (key, password, token): it cannot be accepted."
      : "Содержимое похоже на секрет (ключ, пароль, токен): такое не принимается.";
  if (msg === "current prompt text differs from the one the proposal was based on") return en
    ? "The current prompt text changed after the proposal was created."
    : "Текущий текст промпта изменился после создания предложения.";
  if (msg === "variant name does not match the text") return en
    ? "The variant name does not match the text."
    : "Имя варианта не соответствует тексту.";
  if (msg === "a different prompt file already has this variant name") return en
    ? "A prompt file with this variant name already exists with different content."
    : "Файл с таким именем варианта уже существует с другим содержимым.";
  if (msg === "variant name is not valid") return en ? "Invalid variant name." : "Недопустимое имя варианта.";
  if (msg === "variant file does not exist") return en ? "The variant file does not exist." : "Файл варианта не существует.";
  if (msg === "variant file changed after the proposal was made") return en
    ? "The variant file changed after the proposal was created."
    : "Файл варианта изменился после создания предложения.";
  if (msg === "variant is already selected") return en
    ? "This variant is already selected on the node."
    : "Этот вариант уже выбран на ноде.";
  if (/^project composes prompts from blocks/.test(msg)) return en
    ? "The project composes the prompt from blocks: changing the variant or text would not affect the request."
    : "Проект собирает промпт из блоков: смена варианта или текста не повлияла бы на запрос.";
  if ((m = msg.match(/^project override prompt_overrides\[(.+?)\]=(.+?) has precedence/))) return en
    ? `The project explicitly selected variant "${m[2].replace(/'/g, "")}" for step ${m[1].replace(/'/g, "")}: it takes precedence over the node slot, so the change would not take effect.`
    : `В проекте явно выбран вариант ${m[2].replace(/'/g, "«").replace(/«(?=[^«]*$)/, "»")} для шага ${m[1].replace(/'/g, "")}: он важнее слота ноды, изменение не вступило бы в силу.`;
  if (msg === "values are already set") return en ? "These values are already set." : "Эти значения уже установлены.";
  if ((m = msg.match(/^(\w+) would be coerced to (.+) by the node config$/))) return en
    ? `Setting ${paramNameRu(m[1])} will be overridden by the node with ${paramValueRu(m[2], m[1])}: the change will not take effect.`
    : `Настройка ${paramNameRu(m[1])} будет подменена нодой на ${paramValueRu(m[2], m[1])}: изменение не вступит в силу.`;
  if ((m = msg.match(/^outputMode must be one of \[(.*)\]$/))) return en
    ? `Output mode must be one of: ${m[1].replace(/'/g, "")}.`
    : `Режим вывода должен быть одним из: ${m[1].replace(/'/g, "")}.`;
  if ((m = msg.match(/^emitKinds must be a unique non-empty subset of \[(.*)\]$/))) return en
    ? `A non-empty deduplicated set is required from: ${m[1].replace(/'/g, "")}.`
    : `Нужен непустой набор без повторов из: ${m[1].replace(/'/g, "")}.`;
  if ((m = msg.match(/^(\w+) must be a boolean$/))) return en
    ? `${paramNameRu(m[1])}: the value must be true or false.`
    : `${paramNameRu(m[1])}: нужно значение да или нет.`;
  if ((m = msg.match(/^(\w+) must be a number$/))) return en
    ? `${paramNameRu(m[1])}: a number is required.`
    : `${paramNameRu(m[1])}: нужно число.`;
  if ((m = msg.match(/^(\w+) must be an integer$/))) return en
    ? `${paramNameRu(m[1])}: an integer is required.`
    : `${paramNameRu(m[1])}: нужно целое число.`;
  if ((m = msg.match(/^(\w+)=(\S+) is outside \[(\S+), (\S+)\]$/))) return en
    ? `${paramNameRu(m[1])}: ${m[2]} is outside the allowed range from ${m[3]} to ${m[4]}.`
    : `${paramNameRu(m[1])}: ${m[2]} вне допустимого диапазона от ${m[3]} до ${m[4]}.`;
  if ((m = msg.match(/^(\w+) has no current value: nothing to roll back to$/))) return en
    ? `${paramNameRu(m[1])}: the value is currently not set, so there is nothing to roll back to.`
    : `${paramNameRu(m[1])}: сейчас значение не задано, откатывать было бы не к чему.`;
  if ((m = msg.match(/^(\w+) already equals (\S+)$/))) return en
    ? `${paramNameRu(m[1])} already equals ${m[2]}.`
    : `${paramNameRu(m[1])} уже равно ${m[2]}.`;
  if ((m = msg.match(/^(\w+): change from (\S+) to (\S+) exceeds x([\d.]+)$/))) return en
    ? `${paramNameRu(m[1])}: in one apply the value can change by at most ${m[4].replace(/\.0$/, "")}x (was ${m[2]}, needs ${m[3]}).`
    : `${paramNameRu(m[1])}: за одно применение значение можно менять не более чем в ${m[4].replace(/\.0$/, "")} раза (было ${m[2]}, нужно ${m[3]}).`;
  if ((m = msg.match(/^(\w+) must not exceed (\w+)$/))) return en
    ? `${paramNameRu(m[1])} must not exceed "${paramNameRu(m[2])}".`
    : `${paramNameRu(m[1])} не должно быть больше, чем «${paramNameRu(m[2])}».`;
  if ((m = msg.match(/^current version is (\d+), proposal is based on (\d+)$/))) return en
    ? `The target is currently at version ${m[1]}, and the proposal is based on version ${m[2]}.`
    : `Сейчас у цели версия ${m[1]}, а предложение составлено на версии ${m[2]}.`;
  if ((m = msg.match(/^current version is (\d+), expected (\d+)$/))) return en
    ? `The target is currently at version ${m[1]}, but ${m[2]} was expected.`
    : `Сейчас у цели версия ${m[1]}, а ожидалась ${m[2]}.`;
  if (msg === "the live value changed after the proposal was made") return en
    ? "The value in the project changed after the proposal was created."
    : "Значение в проекте изменилось после создания предложения.";
  if (msg === "the live value differs from the current version") return en
    ? "The value in the project differs from the current version (it was changed manually)."
    : "Значение в проекте отличается от текущей версии (его меняли вручную).";
  if (msg === "base version changed") return en
    ? "The target version changed during the apply."
    : "Версия цели изменилась во время применения.";
  if (msg === "step does not match the node") return en ? "The step does not match the node." : "Шаг не соответствует ноде.";
  if ((m = msg.match(/^(\w+) is not an allowed parameter$/))) return en
    ? `Parameter ${m[1]} cannot be changed.`
    : `Параметр ${m[1]} менять нельзя.`;
  return null;
}

const CODES_BY_LENGTH = Object.keys(CC_ERROR_RU).sort((a, b) => b.length - a.length);

export function findChangeCode(text: string | null | undefined): string | null {
  if (!text) return null;
  let best: { code: string; at: number } | null = null;
  for (const code of CODES_BY_LENGTH) {
    const m = new RegExp(`(^|[^a-z_])${code}($|[^a-z_])`).exec(text);
    if (m && (best === null || m.index < best.at)) best = { code, at: m.index };
  }
  return best?.code ?? null;
}

export function changeErrorRu(text: string | null | undefined, errors: string[] = []): string {
  if (!text && errors.length === 0) return "";
  const code = findChangeCode(text) ?? (errors.length ? "lint_failed" : null);
  const reasons = (errors.length ? errors : splitLintText(text ?? "", code)).map((e) => lintErrorRu(e) ?? e);
  if (!code) return serverTextRu(text);
  const head = CC_ERROR_RU[code];
  const detail = code === "lint_failed" || code === "stale_base" || code === "shadow_failed" || code === "verification_failed"
    ? reasons.filter((r) => r && r !== code).join(" ") : "";
  const joined = `${head}${detail ? ` ${detail}` : ""}`;
  return labelLang() === "en" ? `${joined} (code: ${code})` : `${joined} (код: ${code})`;
}

function splitLintText(text: string, code: string | null): string[] {
  if (!code) return [];
  const idx = text.indexOf(code);
  const rest = text.slice(idx + code.length).replace(/^\s*:\s*/, "").trim();
  if (!rest) return [];
  return rest.split("; ").map((s) => s.trim()).filter(Boolean);
}

export function describeChangeError(e: unknown): string {
  const en = labelLang() === "en";
  if (e instanceof ApiError) {
    const root = e.detail as unknown;
    const d = root && typeof root === "object" && "detail" in (root as object) ? (root as { detail: unknown }).detail : root;
    if (d && typeof d === "object" && !Array.isArray(d)) {
      const o = d as { code?: unknown; message?: unknown; errors?: unknown };
      if (typeof o.code === "string") {
        const errs = Array.isArray(o.errors) ? o.errors.map(String) : [];
        if (o.code === "plan_invalid") return describePlanInvalid(root);
        if (o.code in CC_ERROR_RU) return changeErrorRu(`${o.code}: ${typeof o.message === "string" ? o.message : ""}`, errs);
      }
    }
    if (e.status === 422 && Array.isArray(d)) {
      const items = d.map((x) => (x && typeof x === "object" && "msg" in x ? `${(x as { loc?: unknown[] }).loc?.filter((p) => p !== "body").join(".")}: ${(x as { msg: string }).msg}` : String(x))).join("; ");
      return en ? `Invalid form: ${items}` : `Форма заполнена неверно: ${items}`;
    }
    const code = errorCode(e);
    if (code === "plan_invalid") return describePlanInvalid(root);
    if (code === "kill_switch_active") return en
      ? "The orchestrator emergency stop is on: plans are neither composed nor executed."
      : "Включён аварийный стоп оркестратора: планы не составляются и не выполняются.";
    if (code === "project_busy") return CC_ERROR_RU.project_busy;
    if (code === "approval_required") return en
      ? "Operator confirmation is required before starting."
      : "Нужно подтверждение оператора перед запуском.";
    if (code === "plan_changed" || code === "stale_context") return en
      ? "The plan changed after the preview. Compose it again."
      : "План изменился после предпросмотра. Составьте его заново.";
    if (code === "already_running") return en ? "The plan is already running." : "План уже выполняется.";
    if (e.status === 403 && !code) return en
      ? "No access: changes are available only to the local operator."
      : "Нет доступа: изменения доступны только локальному оператору.";
    return e.message || (en ? `Server error (${e.status}).` : `Ошибка сервера (${e.status}).`);
  }
  return e instanceof Error ? e.message : (en ? "Unknown error." : "Неизвестная ошибка.");
}

export function describePlanInvalid(root: unknown): string {
  const inner = root && typeof root === "object" && "detail" in (root as object) ? (root as { detail: unknown }).detail : root;
  const preview = (inner as { preview?: PlanPreview } | null)?.preview;
  const fallback = labelLang() === "en"
    ? "The plan failed validation: the change cannot be applied right now."
    : "План не прошёл проверку: изменение сейчас применить нельзя.";
  if (!preview) return fallback;
  return describePreviewProblems(preview) || fallback;
}

export function describePreviewProblems(preview: PlanPreview): string {
  const parts: string[] = [];
  for (const s of preview.steps) {
    for (const f of s.precondition_failures) parts.push(changeErrorRu(f.reason));
    for (const er of s.errors) parts.push(changeErrorRu(er));
  }
  for (const er of preview.errors.filter((x) => !/^step \d+:/.test(x))) parts.push(changeErrorRu(er));
  return parts.filter(Boolean).join(" ");
}

export function describeProposalFailure(error: string | null | undefined): string {
  return changeErrorRu(error ?? "");
}


export function nodeKindOptions(allow: AllowList | null, nodeType: string | null): string[] {
  if (!allow || !nodeType) return [];
  return Object.keys(allow.node_types[nodeType] ?? {});
}

export function allowTypeOf(nodeType: string, allow: AllowList | null): string | null {
  const t = nodeType.startsWith("enrich_") ? "excel_gpt" : nodeType;
  return allow && t in allow.node_types ? t : null;
}

export const STEP_OF_NODE_TYPE: Record<string, string> = { plan: "plan", script: "script", split: "split", excel_gpt: "excel_gpt" };
