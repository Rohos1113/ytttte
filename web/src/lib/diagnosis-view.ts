import type {Diagnosis, DiagnosticIncident} from './observations';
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

export interface IncidentExtras {
  rule?: string | null;
  rule_diary?: {calls?: number; counts?: Record<string, number>; rules?: Record<string, number>; stop_rule?: string | null} | null;
  hold_explanation?: {
    summary?: string; criteria?: string[]; failures_total?: number; hold_release?: string;
    failing_frames?: {criterion?: string | null; frame_uuid?: string | null; number?: number | null;
      primary_len?: number | null; second_len?: number | null; required_min?: number | null}[];
  } | null;
  frames_source?: string | null;
  stall?: {kind?: string; request_id?: string; age_s?: number; threshold_s?: number; last_event_at?: string; running_nodes?: string[]} | null;
  human_review_summary?: {
    model_steps_used?: number; max_model_steps?: number; evidence_event_count?: number; recommended_next_step?: string | null;
    rule?: string | null; hold_reason?: string | null; frames_source?: string | null;
    provider_error_title?: string | null; hold_failing_frames?: unknown[];
  } | null;
}
export type IncidentView = DiagnosticIncident & IncidentExtras;

const REPAIRED_KINDS = ['format_recovery', 'supervisor_recovery_verified'];

function rank(i: Partial<DiagnosticIncident>): number {
  if (i.status === 'resolved_confirmed') return 3;
  if (i.currently_relevant && i.blocking) return 0;
  if (i.currently_relevant) return 1;
  return 2;
}

function byAttention<T extends Partial<DiagnosticIncident>>(items: T[]): T[] {
  return items.map((item, index) => ({item, index}))
    .sort((a, b) => rank(a.item) - rank(b.item) || a.index - b.index).map(x => x.item);
}

export function groupIncidents(incidents: DiagnosticIncident[]) {
  return {
    attention: byAttention(incidents.filter(i=>i.status!=='resolved_confirmed')),
    repaired: incidents.filter(i=>i.status==='resolved_confirmed' && REPAIRED_KINDS.includes(i.resolution?.kind ?? '')),
    other: incidents.filter(i=>i.status==='resolved_confirmed' && !REPAIRED_KINDS.includes(i.resolution?.kind ?? '')),
  };
}
export function diagnosisSummary(diagnosis: Diagnosis | null): string {
  const en = labelLang() === 'en';
  if(!diagnosis) return en ? 'Diagnostics have not been confirmed yet.' : 'Диагностика ещё не подтверждена.';
  if(!diagnosis.available) return en
    ? 'Diagnostics are unavailable; the findings shown may be out of date.'
    : 'Диагностика недоступна; показанные выводы могут быть устаревшими.';
  if(diagnosis.lagging) return en
    ? 'Diagnostics lag behind the journal; the current picture is not confirmed.'
    : 'Диагностика отстаёт от журнала; текущая картина не подтверждена.';
  if(!diagnosis.evidence_complete) return en
    ? `Evidence is incomplete. Blocking issues found: ${diagnosis.blocking_count}.`
    : `Доказательства неполны. Выявлено блокирующих проблем: ${diagnosis.blocking_count}.`;
  return diagnosis.blocking_count
    ? (en
      ? `Blocking issues require attention: ${diagnosis.blocking_count}.`
      : `Требуют внимания блокирующие проблемы: ${diagnosis.blocking_count}.`)
    : (en
      ? 'No blocking issues were found by the available rules; the result quality was not assessed.'
      : 'По доступным правилам блокирующих проблем не выявлено; качество результата не оценивалось.');
}

const INCIDENT_TYPE_RU_BASE: Record<string, string> = {
  media_failure: 'Результат медиа-задачи не подтверждён',
  media_policy: 'Отправка остановлена защитным ограничением',
  invalid_json: 'Ответ не разобран как обязательный JSON',
  missing_payload: 'Нет обязательных данных в ответе',
  contract_rejected: 'Ответ отклонён существующей проверкой',
  api_error: 'Зафиксирована ошибка API или транспорта',
  uncertain_request: 'Завершение внешнего запроса не подтверждено',
  runtime_wait: 'Ожидание очереди, блокировки или подтверждения',
  user_stop: 'Остановка пользователем',
  db_disagreement: 'Две базы данных проекта показывают разное',
  journal_gap: 'Доказательства неполны: пробел журнала',
  stalled: 'Запрос или выполнение зависли: нет завершения в заданное время',
  split_degraded: 'Разбивка получена локальным запасным путём: ответ модели непригоден',
  verification_hold: 'Нативная проверка не подтвердила результат; запуск удержан',
};

const INCIDENT_TYPE_EN: Record<string, string> = {
  media_failure: 'Media task result not confirmed',
  media_policy: 'Submission stopped by a safety limit',
  invalid_json: 'The response could not be parsed as required JSON',
  missing_payload: 'The response lacks required data',
  contract_rejected: 'The response was rejected by an existing check',
  api_error: 'An API or transport error was recorded',
  uncertain_request: 'External request completion not confirmed',
  runtime_wait: 'Waiting for a queue, lock, or confirmation',
  user_stop: 'Stopped by the user',
  db_disagreement: 'The project databases disagree',
  journal_gap: 'Evidence is incomplete: journal gap',
  stalled: 'A request or run is stuck: no completion within the allowed time',
  split_degraded: 'Split obtained by a local fallback path: the model response is unusable',
  verification_hold: 'Native verification did not confirm the result; the run was held',
};

export const INCIDENT_TYPE_RU: Record<string, string> = pickMap(INCIDENT_TYPE_RU_BASE, INCIDENT_TYPE_EN);

export function incidentTitle(i: Pick<DiagnosticIncident, 'type' | 'title'>): string {
  const t = (i.title ?? '').trim();
  return t && t !== i.type ? t : (INCIDENT_TYPE_RU[i.type] ?? i.type);
}

export function nodeTitles(incidents: DiagnosticIncident[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const i of incidents) if (i.node_key && i.node_title && i.node_title !== i.node_key && !out[i.node_key]) out[i.node_key] = i.node_title;
  return out;
}

const TOKEN_RU: [RegExp, string][] = [
  [/verdict fail\/reject/g, 'вердикт «не пройдено» или «отклонено»'],
  [/несовпадение master\/project snapshot/g, 'несовпадение двух баз данных проекта'],
  [/master\/project snapshot/g, 'двух баз данных проекта'],
  [/\bbody_not_available\b/g, 'тело записи журнала недоступно'],
  [/\battempts_without_recorded_end\b/g, 'попытки без записанного конца'],
  [/\brequests_without_recorded_end\b/g, 'запросы без записанного конца'],
  [/\bproject_database_not_available\b/g, 'проектная БД недоступна'],
  [/\bproject_snapshot_unavailable\b/g, 'снимок проектной БД недоступен'],
  [/\bobserver_error\b/g, 'ошибка наблюдателя'],
  [/\bbusiness_commit_unconfirmed\b/g, 'запись бизнес-данных не подтверждена'],
];

const TOKEN_EN: [RegExp, string][] = [
  [/verdict fail\/reject/g, 'verdict "failed" or "rejected"'],
  [/несовпадение master\/project snapshot/g, 'the project databases disagree'],
  [/master\/project snapshot/g, 'the project databases'],
  [/\bbody_not_available\b/g, 'journal entry body unavailable'],
  [/\battempts_without_recorded_end\b/g, 'attempts without a recorded end'],
  [/\brequests_without_recorded_end\b/g, 'requests without a recorded end'],
  [/\bproject_database_not_available\b/g, 'project database unavailable'],
  [/\bproject_snapshot_unavailable\b/g, 'project database snapshot unavailable'],
  [/\bobserver_error\b/g, 'observer error'],
  [/\bbusiness_commit_unconfirmed\b/g, 'business data write not confirmed'],
];

export function textRu(s: string | null | undefined): string {
  const tokens = labelLang() === 'en' ? TOKEN_EN : TOKEN_RU;
  return tokens.reduce((acc, [re, to]) => acc.replace(re, to), s ?? '');
}

const CRITERION_RU_BASE: Record<string, string> = {
  missing_or_short_parent_prompt: 'промпт пустой или короткий',
  voiceover_changed: 'закадр изменён',
  frame_number_changed: 'номер кадра изменён',
  input_or_output_unavailable: 'вход или выход недоступен',
};

const CRITERION_EN: Record<string, string> = {
  missing_or_short_parent_prompt: 'prompt is empty or short',
  voiceover_changed: 'voiceover changed',
  frame_number_changed: 'frame number changed',
  input_or_output_unavailable: 'input or output unavailable',
};

export const CRITERION_RU: Record<string, string> = pickMap(CRITERION_RU_BASE, CRITERION_EN);
export const criterionRu = (c: string | null | undefined): string => (c ? (CRITERION_RU[c] ?? c) : (labelLang() === 'en' ? 'criterion not specified' : 'критерий не указан'));

const DIARY_KIND_RU: Record<string, string> = {info: 'сведения', warn: 'предупреждения', warning: 'предупреждения', repair: 'исправления',
  fix: 'исправления', stop: 'остановки', fired: 'сработало', repaired: 'исправлено', stopped: 'остановлено'};

const DIARY_KIND_EN: Record<string, string> = {info: 'info', warn: 'warnings', warning: 'warnings', repair: 'repairs',
  fix: 'repairs', stop: 'stops', fired: 'fired', repaired: 'repaired', stopped: 'stopped'};

const DIARY_KIND = pickMap(DIARY_KIND_RU, DIARY_KIND_EN);

const FRAMES_SOURCE_RU_BASE: Record<string, string> = {
  local_voiceover_fallback: 'локальная разбивка закадра по предложениям (запасной путь, ответ модели не использован)',
};

const FRAMES_SOURCE_EN: Record<string, string> = {
  local_voiceover_fallback: 'local sentence-based voiceover split (fallback path, model response not used)',
};

export const FRAMES_SOURCE_RU: Record<string, string> = pickMap(FRAMES_SOURCE_RU_BASE, FRAMES_SOURCE_EN);
export const framesSourceRu = (s: string): string => FRAMES_SOURCE_RU[s] ?? s;

export function ruleDiaryLines(d: NonNullable<IncidentExtras['rule_diary']>): string[] {
  const en = labelLang() === 'en';
  const lines: string[] = [];
  const rules = Object.entries(d.rules ?? {});
  if (rules.length) lines.push((en ? 'Rules that fired in this attempt: ' : 'Правила, сработавшие в этой попытке: ') + rules.map(([k, v]) => `${k} ×${v}`).join(', '));
  const counts = Object.entries(d.counts ?? {});
  if (counts.length) lines.push((en ? 'Diary entries: ' : 'Записи дневника: ') + counts.map(([k, v]) => `${DIARY_KIND[k] ?? k} ${v}`).join(', '));
  if (typeof d.calls === 'number') lines.push(en ? `Calls with the rules diary: ${d.calls}` : `Вызовов с дневником правил: ${d.calls}`);
  if (d.stop_rule) lines.push(en ? `Last stop rule: ${d.stop_rule}` : `Последнее правило остановки: ${d.stop_rule}`);
  return lines;
}

export function stallLine(s: NonNullable<IncidentExtras['stall']>): string | null {
  const en = labelLang() === 'en';
  const age = typeof s.age_s === 'number' ? (en ? `${s.age_s} s` : `${s.age_s} с`) : (en ? 'time unknown' : 'время неизвестно');
  const limit = typeof s.threshold_s === 'number'
    ? (en ? ` (threshold ${s.threshold_s} s)` : ` (порог ${s.threshold_s} с)`)
    : '';
  if (s.kind === 'model_request') return en
    ? `Model request with no response: ${age}${limit}.`
    : `Запрос к модели без ответа: ${age}${limit}.`;
  if (s.kind === 'execution_idle') return en
    ? `Journal silence while a node is running: ${age}${limit}${s.running_nodes?.length ? `; nodes: ${s.running_nodes.join(', ')}` : ''}.`
    : `Тишина в журнале при работающей ноде: ${age}${limit}${s.running_nodes?.length ? `; ноды: ${s.running_nodes.join(', ')}` : ''}.`;
  return s.kind
    ? (en ? `Stall indicator: ${s.kind}, ${age}${limit}.` : `Признак зависания: ${s.kind}, ${age}${limit}.`)
    : null;
}

export function incidentFacts(i: IncidentView): string[] {
  const en = labelLang() === 'en';
  const lines: string[] = [];
  if (i.rule) lines.push(en ? `Rule that stopped the result: ${i.rule}` : `Правило, остановившее результат: ${i.rule}`);
  if (i.rule_diary) lines.push(...ruleDiaryLines(i.rule_diary));
  if (i.frames_source) lines.push(en ? `Frames source: ${framesSourceRu(i.frames_source)}` : `Источник кадров: ${framesSourceRu(i.frames_source)}`);
  if (i.stall) { const l = stallLine(i.stall); if (l) lines.push(l); }
  return lines;
}

export function recommendationText(i: Pick<DiagnosticIncident, 'fact' | 'recommendation'>): string {
  const title = (i.recommendation?.title ?? '').trim();
  const reason = textRu(i.recommendation?.reason).trim();
  const fact = textRu(i.fact).trim();
  const same = !reason || reason === fact || fact.includes(reason) || reason.includes(fact);
  return same ? title : `${title}. ${reason}`;
}
