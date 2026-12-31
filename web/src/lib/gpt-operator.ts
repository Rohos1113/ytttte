/** Контракт оператора GPT: роли, стрелки, фактические файлы. */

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

/** Массив-прокси: в EN отдаёт элементы en по индексу, сохраняя длину и методы массива. */
function pickList<T>(ru: readonly T[], en: readonly T[]): T[] {
  return new Proxy([...ru], {
    get(target, prop, receiver) {
      if (labelLang() === "en" && typeof prop === "string" && /^\d+$/.test(prop)) {
        const idx = Number(prop);
        if (idx < en.length) return en[idx];
      }
      return Reflect.get(target, prop, receiver);
    },
  }) as T[];
}

/** Связь: порядок + кандидат на вход. Файлы — настройка приёмника (takeFromEdges). */
export type OperatorEdgeKind = "after" | "gate" | "pass" | "fail" | "feed" | "review";

export type OperatorRole =
  | "assist"
  | "review"
  | "transform"
  | "extract"
  | "compare"
  | "gate";

export type OperatorOutputMode = "text" | "project_file" | "sidecar";

/** Что нода отдаёт дальше по стрелке (мультивыбор). */
export type OperatorEmitKind = "result" | "reply_txt" | "analysis" | "inputs";

export interface OperatorFileProbe {
  name: string;
  path: string;
  exists: boolean;
  size: number;
  ok: boolean;
  kind: string;
  origin: string;
  fromNode?: string | null;
  preview_url?: string | null;
  error?: string | null;
}

export interface OperatorEdgeSummary {
  id: string;
  source: string;
  target: string;
  kind: OperatorEdgeKind;
  fileCount?: number;
  ok?: boolean;
  errors?: string[];
  takesFiles?: boolean;
}

export interface OperatorBranching {
  enabled: boolean;
  passEdges: OperatorEdgeSummary[];
  failEdges: OperatorEdgeSummary[];
  hasPass: boolean;
  hasFail: boolean;
  verdict?: "pass" | "fail" | null;
}

export interface CheckAnalysisItem {
  id: string;
  ok: boolean;
  note?: string;
}

export interface CheckAnalysisView {
  schema?: string;
  verdict?: "pass" | "fail" | string;
  summary?: string;
  checks?: CheckAnalysisItem[];
  forward?: { mode?: string; paths?: string[] };
  fix?: { target?: string; instructions?: string; rewrite_file?: string | null };
  raw_error?: string | null;
}

export interface SourcePromptView {
  nodeKey?: string | null;
  nodeType?: string | null;
  stepCode?: string | null;
  ok: boolean;
  chars: number;
  variant?: string | null;
  source?: string | null;
  path?: string | null;
  error?: string | null;
}

export interface OperatorResolve {
  nodeKey: string;
  role: OperatorRole;
  outputMode: OperatorOutputMode;
  emitKinds: OperatorEmitKind[];
  useSnapshot: boolean;
  takeFromEdges: boolean;
  /** Тумблер «Проверка»: промты со стрелок + check_report.txt. */
  checkMode?: boolean;
  /** true = чинить, false = только отчёт. */
  checkFix?: boolean;
  /** upstream = промты прошлой ноды; agent = готовый агент check_operator. */
  checkPromptSource?: "upstream" | "agent";
  /** Имя агента (plan/images/… или upload:file.txt). */
  checkAgentStep?: string | null;
  /** Загруженный .txt/.md агента (если есть). */
  checkAgentFileName?: string | null;
  /** Размер текста загруженного агента. */
  checkAgentChars?: number;
  /** Шаблон ответа модели (дефолт или свой на ноде). */
  checkReportFormat?: string;
  checkReportFormatCustom?: boolean;
  checkReportFormatDefault?: string;
  sourcePrompts?: SourcePromptView[];
  transport: string;
  label: string;
  files: OperatorFileProbe[];
  okFileCount: number;
  incomingEdges: {
    id: string;
    source: string;
    target: string;
    kind: OperatorEdgeKind;
    fileCount: number;
    ok: boolean;
    errors: string[];
    takesFiles?: boolean;
  }[];
  outgoingEdges: OperatorEdgeSummary[];
  branching?: OperatorBranching;
  /** Последний разбор vp.check.v1 / TXT-отчёта (если нода проверяет). */
  analysis?: CheckAnalysisView | null;
  errors: string[];
  warnings: string[];
  consistent: boolean;
  canRun: boolean;
  lastResult?: Record<string, unknown>;
  config?: Record<string, unknown>;
}

/** Только семантика стрелки — без отдельной кнопки «Файлы». */
const EDGE_KIND_OPTIONS_RU: {
  value: "after" | "pass" | "fail";
  title: string;
  short: string;
  hint: string;
}[] = [
  {
    value: "after",
    title: "Связь",
    short: "связь",
    hint: "Порядок шагов. Файлы подтянет приёмник, если у него включён вход от прошлых нод.",
  },
  {
    value: "pass",
    title: "Ок",
    short: "ок",
    hint: "Ветка «всё хорошо»: дальше только при вердикте pass.",
  },
  {
    value: "fail",
    title: "Не ок",
    short: "не ок",
    hint: "Ветка «нужно чинить»: дальше только при вердикте fail.",
  },
];

const EDGE_KIND_OPTIONS_EN: typeof EDGE_KIND_OPTIONS_RU = [
  {
    value: "after",
    title: "Link",
    short: "link",
    hint: "Step order. Files are pulled by the receiver if it has input from previous nodes enabled.",
  },
  {
    value: "pass",
    title: "OK",
    short: "ok",
    hint: "All good branch: continues only on a pass verdict.",
  },
  {
    value: "fail",
    title: "Not OK",
    short: "not ok",
    hint: "Needs fixing branch: continues only on a fail verdict.",
  },
];

export const EDGE_KIND_OPTIONS = pickList(EDGE_KIND_OPTIONS_RU, EDGE_KIND_OPTIONS_EN);

export const EDGE_KIND_MENU_OPTIONS = EDGE_KIND_OPTIONS;

const ROLE_OPTIONS_RU: { value: OperatorRole; title: string; hint: string }[] = [
  { value: "assist", title: "Участвует", hint: "Обычный шаг пайплайна" },
  { value: "review", title: "Проверяет", hint: "Ок / не ок — две ветки" },
  { value: "transform", title: "Переделывает", hint: "Вход → другой вид" },
  { value: "extract", title: "Достаёт данные", hint: "Структура из файла" },
  { value: "compare", title: "Сравнивает", hint: "Два входа" },
  { value: "gate", title: "Шлагбаум", hint: "Ок / не ок — две ветки" },
];

const ROLE_OPTIONS_EN: typeof ROLE_OPTIONS_RU = [
  { value: "assist", title: "Participates", hint: "Regular pipeline step" },
  { value: "review", title: "Checks", hint: "OK / not OK — two branches" },
  { value: "transform", title: "Reworks", hint: "Input → another format" },
  { value: "extract", title: "Extracts data", hint: "Structure from a file" },
  { value: "compare", title: "Compares", hint: "Two inputs" },
  { value: "gate", title: "Gate", hint: "OK / not OK — two branches" },
];

export const ROLE_OPTIONS: { value: OperatorRole; title: string; hint: string }[] =
  pickList(ROLE_OPTIONS_RU, ROLE_OPTIONS_EN);

const OUTPUT_OPTIONS_RU: {
  value: OperatorOutputMode;
  title: string;
  hint: string;
}[] = [
  { value: "text", title: "Текст", hint: "Ответ в gpt_reply.txt (Excel не трогает)" },
  {
    value: "project_file",
    title: "Excel проекта",
    hint: "Пишет обратно в project.xlsx",
  },
  {
    value: "sidecar",
    title: "Отдельный .txt",
    hint: "Сохраняет ответ рядом с нодой, project.xlsx не меняет",
  },
];

const OUTPUT_OPTIONS_EN: typeof OUTPUT_OPTIONS_RU = [
  { value: "text", title: "Text", hint: "Reply in gpt_reply.txt (does not touch Excel)" },
  {
    value: "project_file",
    title: "Project Excel",
    hint: "Writes back to project.xlsx",
  },
  {
    value: "sidecar",
    title: "Separate .txt",
    hint: "Saves the reply next to the node, does not change project.xlsx",
  },
];

export const OUTPUT_OPTIONS: {
  value: OperatorOutputMode;
  title: string;
  hint: string;
}[] = pickList(OUTPUT_OPTIONS_RU, OUTPUT_OPTIONS_EN);

/** Что отдаёт дальше следующей ноде (мультивыбор). */
const EMIT_OPTIONS_RU: {
  value: OperatorEmitKind;
  title: string;
  hint: string;
}[] = [
  {
    value: "result",
    title: "Результат",
    hint: "xlsx / скачанные файлы (без reply и analysis)",
  },
  {
    value: "reply_txt",
    title: "Текст .txt",
    hint: "gpt_reply.txt или operator_transform.txt",
  },
  {
    value: "analysis",
    title: "Проверка",
    hint: "analysis.json (карточка вердикта)",
  },
  {
    value: "inputs",
    title: "Вход как есть",
    hint: "те же файлы, что пришли на ноду",
  },
];

const EMIT_OPTIONS_EN: typeof EMIT_OPTIONS_RU = [
  {
    value: "result",
    title: "Result",
    hint: "xlsx / downloaded files (without reply and analysis)",
  },
  {
    value: "reply_txt",
    title: "Text .txt",
    hint: "gpt_reply.txt or operator_transform.txt",
  },
  {
    value: "analysis",
    title: "Check",
    hint: "analysis.json (verdict card)",
  },
  {
    value: "inputs",
    title: "Input as is",
    hint: "the same files that arrived at the node",
  },
];

export const EMIT_OPTIONS: {
  value: OperatorEmitKind;
  title: string;
  hint: string;
}[] = pickList(EMIT_OPTIONS_RU, EMIT_OPTIONS_EN);

export const BRANCHING_ROLES: OperatorRole[] = ["review", "gate", "compare"];

const ROLE_DEFAULT_LABELS_RU: Record<OperatorRole, string> = {
  assist: "ИИ-редактор сцен",
  review: "ИИ-редактор сцен",
  transform: "ИИ-редактор сцен",
  extract: "ИИ-редактор сцен",
  compare: "ИИ-редактор сцен",
  gate: "ИИ-редактор сцен",
};

const ROLE_DEFAULT_LABELS_EN: Record<OperatorRole, string> = {
  assist: "AI scene editor",
  review: "AI scene editor",
  transform: "AI scene editor",
  extract: "AI scene editor",
  compare: "AI scene editor",
  gate: "AI scene editor",
};

export const ROLE_DEFAULT_LABELS: Record<OperatorRole, string> =
  pickMap(ROLE_DEFAULT_LABELS_RU, ROLE_DEFAULT_LABELS_EN);

type OperatorMenuAction = {
  id: string;
  group: "in" | "role" | "out" | "emit" | "always";
  title: string;
};

const OPERATOR_MENU_ACTIONS_RU: OperatorMenuAction[] = [
  { id: "upload", group: "in", title: "Загрузить файл(ы)" },
  { id: "from_edge", group: "in", title: "Взять от прошлых нод (стрелки)" },
  { id: "multi", group: "in", title: "Несколько файлов" },
  { id: "snapshot", group: "in", title: "Снимок результата, не live" },
  { id: "role_assist", group: "role", title: "Роль: участвует" },
  { id: "role_review", group: "role", title: "Роль: проверяет" },
  { id: "role_transform", group: "role", title: "Роль: переделывает" },
  { id: "role_extract", group: "role", title: "Роль: достаёт данные" },
  { id: "role_compare", group: "role", title: "Роль: сравнивает" },
  { id: "role_gate", group: "role", title: "Роль: шлагбаум" },
  { id: "out_text", group: "out", title: "Выход: текст" },
  { id: "out_project", group: "out", title: "Выход: файл проекта" },
  { id: "out_sidecar", group: "out", title: "Выход: отдельный .txt" },
  { id: "emit_result", group: "emit", title: "Отдаёт: результат" },
  { id: "emit_reply", group: "emit", title: "Отдаёт: текст .txt" },
  { id: "emit_analysis", group: "emit", title: "Отдаёт: проверка" },
  { id: "emit_inputs", group: "emit", title: "Отдаёт: вход как есть" },
  { id: "prompts", group: "always", title: "Промт + короткий текст" },
  { id: "resolve", group: "always", title: "Показать файлы / пересверить" },
];

const OPERATOR_MENU_ACTIONS_EN: OperatorMenuAction[] = [
  { id: "upload", group: "in", title: "Upload file(s)" },
  { id: "from_edge", group: "in", title: "Take from previous nodes (edges)" },
  { id: "multi", group: "in", title: "Multiple files" },
  { id: "snapshot", group: "in", title: "Result snapshot, not live" },
  { id: "role_assist", group: "role", title: "Role: participates" },
  { id: "role_review", group: "role", title: "Role: checks" },
  { id: "role_transform", group: "role", title: "Role: reworks" },
  { id: "role_extract", group: "role", title: "Role: extracts data" },
  { id: "role_compare", group: "role", title: "Role: compares" },
  { id: "role_gate", group: "role", title: "Role: gate" },
  { id: "out_text", group: "out", title: "Output: text" },
  { id: "out_project", group: "out", title: "Output: project file" },
  { id: "out_sidecar", group: "out", title: "Output: separate .txt" },
  { id: "emit_result", group: "emit", title: "Emits: result" },
  { id: "emit_reply", group: "emit", title: "Emits: .txt text" },
  { id: "emit_analysis", group: "emit", title: "Emits: check" },
  { id: "emit_inputs", group: "emit", title: "Emits: input as is" },
  { id: "prompts", group: "always", title: "Prompt + short text" },
  { id: "resolve", group: "always", title: "Show files / re-verify" },
];

export const OPERATOR_MENU_ACTIONS: readonly OperatorMenuAction[] =
  pickList(OPERATOR_MENU_ACTIONS_RU, OPERATOR_MENU_ACTIONS_EN);

export function normalizeEdgeKind(raw?: string | null): OperatorEdgeKind {
  const s = String(raw || "after").trim().toLowerCase();
  if (s === "gate") return "gate";
  if (s === "pass" || s === "ok" || s === "если ok") return "pass";
  if (s === "fail" || s === "не ок" || s === "неok" || s === "not_ok") return "fail";
  // legacy feed/review → обычная связь
  if (s === "feed" || s === "review" || s === "after") return "after";
  return "after";
}

export function isPassEdgeKind(kind?: string | null): boolean {
  const k = normalizeEdgeKind(kind);
  return k === "pass" || k === "gate";
}

export function isFailEdgeKind(kind?: string | null): boolean {
  return normalizeEdgeKind(kind) === "fail";
}

export function edgeKindLabel(kind?: string | null): string {
  const en = labelLang() === "en";
  const k = normalizeEdgeKind(kind);
  if (k === "gate") return en ? "ok" : "ок";
  const found = EDGE_KIND_OPTIONS.find((o) => o.value === k);
  return found?.short ?? (en ? "link" : "связь");
}

export function roleChip(role?: string | null): string {
  const found = ROLE_OPTIONS.find((o) => o.value === role);
  return found?.title ?? (labelLang() === "en" ? "Participates" : "Участвует");
}

export function defaultLabelForRole(role?: string | null): string {
  const r = (role || "assist") as OperatorRole;
  return ROLE_DEFAULT_LABELS[r] ?? (labelLang() === "en" ? "AI scene editor" : "ИИ-редактор сцен");
}

export function isBranchingRole(role?: string | null): boolean {
  return BRANCHING_ROLES.includes((role || "") as OperatorRole);
}

export function nextEdgeKind(kind?: string | null): "after" | "pass" | "fail" {
  const order: Array<"after" | "pass" | "fail"> = ["after", "pass", "fail"];
  const cur = normalizeEdgeKind(kind);
  const mapped = cur === "gate" ? "pass" : cur === "pass" || cur === "fail" ? cur : "after";
  const i = order.indexOf(mapped);
  return order[(i + 1) % order.length];
}
