import { readUserPrefs } from "./user-prefs.ts";

export type CoverageLevel = "managed" | "observed" | "human_only";

export interface NodeCoverageRow {
  node_type: string;
  title: string;
  level: CoverageLevel;
  level_label?: string;
  verifies: string[];
  limits?: string[];
  recovery: { actions: string[]; cap_per_node: number; profile_compatible?: boolean };
  forbidden: { code: string | null; meaning: string | null; reason: string | null } | null;
}

export interface NodeCoverage {
  nodes: NodeCoverageRow[];
  summary: { managed: number; observed: number; human_only: number; total: number; with_automatic_recovery?: number };
  uncovered?: string[];
  automatic_actions?: boolean;
  semantic_quality_verified?: boolean;
}

/** UI-подписи покрытия локализуются здесь: секция показывает их без обёртки t(). */
function coverageLang(): "ru" | "en" {
  try {
    return readUserPrefs().lang === "en" ? "en" : "ru";
  } catch {
    return "ru";
  }
}

export const COVERAGE_LEVEL_RU: Record<CoverageLevel, string> = {
  managed: "Под управлением",
  observed: "Под наблюдением",
  human_only: "Только человек",
};

const COVERAGE_LEVEL_EN: Record<CoverageLevel, string> = {
  managed: "Managed",
  observed: "Observed",
  human_only: "Human only",
};

export const COVERAGE_LEVEL_CLASS: Record<CoverageLevel, string> = {
  managed: "border-emerald-400/50 text-emerald-200",
  observed: "border-amber-400/50 text-amber-200",
  human_only: "border-red-400/50 text-red-300",
};

export function coverageLevelLabel(level: string): string {
  const map = coverageLang() === "en" ? COVERAGE_LEVEL_EN : COVERAGE_LEVEL_RU;
  return map[level as CoverageLevel] ?? (coverageLang() === "en" ? "Unknown" : "Неизвестно");
}

export function coverageSummaryLine(summary: NodeCoverage["summary"] | null | undefined): string {
  const en = coverageLang() === "en";
  if (!summary) return en ? "Coverage not loaded." : "Покрытие не прочитано.";
  return en
    ? `managed ${summary.managed} of ${summary.total}, observed ${summary.observed}, human only ${summary.human_only}`
    : `управляется ${summary.managed} из ${summary.total}, наблюдается ${summary.observed}, только человек ${summary.human_only}`;
}

export function forbiddenText(row: Pick<NodeCoverageRow, "forbidden" | "recovery">): string {
  const en = coverageLang() === "en";
  if (row.recovery.actions.length > 0) {
    const n = row.recovery.cap_per_node;
    return en
      ? `Auto-retry allowed: ${row.recovery.actions.join(", ")}${n ? `, at most ${n} per run` : ""}.`
      : `Автоповтор разрешён: ${row.recovery.actions.join(", ")}${n ? `, не более ${n} за запуск` : ""}.`;
  }
  const f = row.forbidden;
  const text = f?.reason?.trim() || f?.meaning?.trim();
  return text || (en ? "No reason for the restriction is listed in the registry." : "Причина запрета в реестре не указана.");
}

export function verifiesText(row: Pick<NodeCoverageRow, "verifies">): string {
  if (row.verifies.length) return row.verifies.join("; ");
  return coverageLang() === "en"
    ? "Attempt journal only; no result checks."
    : "Только общий журнал попыток, проверки результата нет.";
}
