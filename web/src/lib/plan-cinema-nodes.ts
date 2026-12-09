/** Ноды группы plan_cinema и их мастер-промты.
 *
 * Мастер-промт ноды группы живёт не в библиотеке `05_excel_gpt`, а в
 * `templates/node_groups/plan_cinema/<вариант>.md`. Поэтому панель промтов
 * такой ноды спрашивает шаг `group:plan_cinema` у бэкенда — иначе она
 * показывает чужой `default` и врёт про активный промт.
 */

export const PLAN_CINEMA_GROUP_ID = "plan_cinema";

/** Шаг-папка группы для `/api/prompt-files`: список/чтение/сохранение. */
export const PLAN_CINEMA_PROMPT_STEP = `group:${PLAN_CINEMA_GROUP_ID}`;

export type PlanCinemaKind =
  | "scenes"
  | "cast"
  | "skeleton"
  | "dialogues"
  | "shots"
  | "camera"
  | "backgrounds"
  | "qc"
  | "style"
  | "report"
  | "fix"
  | "check"
  | "prompts";

const KINDS: readonly PlanCinemaKind[] = [
  "scenes",
  "cast",
  "skeleton",
  "dialogues",
  "shots",
  "camera",
  "backgrounds",
  "qc",
  "style",
  "report",
  "fix",
  "check",
  "prompts",
];

const KEY_RE = new RegExp(`^n_excel_gpt_pk_(${KINDS.join("|")})$`);

/** Вид ноды группы по её ключу на канвасе (`n_excel_gpt_pk_shots` → shots). */
export function planCinemaKindFromNodeKey(nodeKey: string | null | undefined): PlanCinemaKind | null {
  const match = KEY_RE.exec(String(nodeKey ?? ""));
  return match ? (match[1] as PlanCinemaKind) : null;
}

/** «Стиль» и «Отчёт» выполняются кодом: мастер-промта панель не показывает. */
export function isPlanCinemaCodeOnlyKind(kind: PlanCinemaKind | null): boolean {
  return kind === "style" || kind === "report";
}

/** Шаг панели промтов для ноды группы; null — промта-файла у ноды нет. */
export function planCinemaPromptStepFor(
  nodeKey: string | null | undefined,
): string | null {
  const kind = planCinemaKindFromNodeKey(nodeKey);
  if (!kind || isPlanCinemaCodeOnlyKind(kind)) return null;
  return PLAN_CINEMA_PROMPT_STEP;
}
