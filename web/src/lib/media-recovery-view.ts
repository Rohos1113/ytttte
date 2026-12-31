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

export type RecoveryMode = "resume_poll" | "resume_local" | "retry_same" | "denied" | "nothing_to_do";

export interface RecoveryKey {
  key: string | null;
  mode: string;
  code: string;
  task_id?: string | null;
  provider?: string | null;
}

export interface RecoveryAssessment {
  project_id: number;
  node_type: string;
  verdict: { mode: string; code: string; reasons?: { key: string | null; code: string }[] };
  keys: RecoveryKey[];
  ledger?: string | null;
  retry_same_max?: number;
  supervisor_admission?: { admitted_node?: boolean; operation?: string | null; denied?: string | null };
  submits_new_paid_request?: boolean;
}

export interface UnknownOutcome {
  key: string;
  provider: string;
  intent_count?: number;
  first_at?: string;
  age_s: number;
  window_s?: number;
  blocked_until: string;
  may_be_billed?: boolean;
}

export interface UnknownOutcomes {
  project_id: number;
  window_s: number;
  window_enabled: boolean;
  blocked: UnknownOutcome[];
  count: number;
}

export const MEDIA_NODES: { node_type: string; title: string }[] = [
  { node_type: "videos", get title() { return labelLang() === "en" ? "Clips" : "Клипы"; } },
  { node_type: "items", get title() { return labelLang() === "en" ? "Items" : "Предметы"; } },
  { node_type: "music", get title() { return labelLang() === "en" ? "Music" : "Музыка"; } },
  { node_type: "hero", get title() { return labelLang() === "en" ? "Hero" : "Герой"; } },
  { node_type: "images", get title() { return labelLang() === "en" ? "Frame images" : "Картинки кадров"; } },
  { node_type: "audio", get title() { return labelLang() === "en" ? "Voiceover" : "Озвучка"; } },
  { node_type: "sfx_gen", get title() { return labelLang() === "en" ? "Sound effects" : "Звуковые эффекты"; } },
  { node_type: "assemble", get title() { return labelLang() === "en" ? "Video assembly" : "Сборка видео"; } },
];

export const RESUME_NODES = ["videos", "items", "music"];

const MODE_LABEL_RU_BASE: Record<RecoveryMode, string> = {
  resume_poll: "Можно докачать",
  resume_local: "Результат уже на диске",
  retry_same: "Один повтор допустим",
  denied: "Решает человек",
  nothing_to_do: "Делать нечего",
};

const MODE_LABEL_EN: Record<RecoveryMode, string> = {
  resume_poll: "Can be resumed",
  resume_local: "Result is already on disk",
  retry_same: "One retry allowed",
  denied: "Human decides",
  nothing_to_do: "Nothing to do",
};

export const MODE_LABEL_RU: Record<RecoveryMode, string> = pickMap(MODE_LABEL_RU_BASE, MODE_LABEL_EN);

export const MODE_CLASS: Record<RecoveryMode, string> = {
  resume_poll: "border-emerald-400/50 text-emerald-200",
  resume_local: "border-sky-400/50 text-sky-200",
  retry_same: "border-amber-400/50 text-amber-200",
  denied: "border-red-400/50 text-red-300",
  nothing_to_do: "border-white/20 text-white/60",
};

const MODE_EXPLAIN_RU_BASE: Record<RecoveryMode, string> = {
  resume_poll: "Задача у провайдера уже создана и оплачена. Можно спросить её состояние и скачать готовое: новой оплаты не будет.",
  resume_local: "Оплаченный файл уже лежит на диске, его можно использовать повторно без нового запроса.",
  retry_same: "Все прежние попытки провайдер точно отклонил. Один повторный платный запуск возможен, но его делает человек обычным запуском ноды, не эта кнопка.",
  denied: "Исход прошлой платной отправки неизвестен или повтор исчерпан. Продолжать можно только после проверки кабинета провайдера.",
  nothing_to_do: "Открытых задач нет: ничего не отправлялось или результат уже скачан.",
};

const MODE_EXPLAIN_EN: Record<RecoveryMode, string> = {
  resume_poll: "The provider task is already created and paid for. You can query its status and download the result: there will be no new charge.",
  resume_local: "The paid file is already on disk; it can be reused without a new request.",
  retry_same: "The provider definitively rejected all previous attempts. One paid retry is possible, but a human performs it by starting the node normally, not with this button.",
  denied: "The outcome of the previous paid submission is unknown or the retry limit is exhausted. You can continue only after checking the provider dashboard.",
  nothing_to_do: "No open tasks: nothing was submitted or the result has already been downloaded.",
};

export const MODE_EXPLAIN_RU: Record<RecoveryMode, string> = pickMap(MODE_EXPLAIN_RU_BASE, MODE_EXPLAIN_EN);

const CODE_RU_BASE: Record<string, string> = {
  open_task: "есть открытая задача провайдера",
  downloaded: "результат уже скачан",
  nothing_submitted: "ничего не отправлялось",
  provably_failed: "прежняя задача точно провалилась",
  retry_cap_reached: "лимит повторов исчерпан",
  unknown_outcome_kie: "ответ Kie на отправку потерян: задача могла быть принята и оплачена",
  unknown_outcome_outsee: "ответ Outsee на отправку потерян: задача могла быть принята и оплачена",
  unknown_outcome_elevenlabs: "исход запроса к ElevenLabs неизвестен: списание могло пройти",
  finished_file_on_disk: "готовый файл на диске",
  no_paid_job_and_no_marker: "платной задачи и метки нет",
  fallback_after_provider_answer: "провайдер ответил отказом, списания не было",
  local_only_no_provider_spend: "локальная нода, платных запросов нет",
  ledger_disabled: "журнал задач провайдера выключен",
  ledger_unavailable: "журнал задач провайдера не прочитан",
};

const CODE_EN: Record<string, string> = {
  open_task: "there is an open provider task",
  downloaded: "the result is already downloaded",
  nothing_submitted: "nothing was submitted",
  provably_failed: "the previous task definitely failed",
  retry_cap_reached: "the retry limit is exhausted",
  unknown_outcome_kie: "the Kie response to submission was lost: the task may have been accepted and paid for",
  unknown_outcome_outsee: "the Outsee response to submission was lost: the task may have been accepted and paid for",
  unknown_outcome_elevenlabs: "the outcome of the request to ElevenLabs is unknown: a charge may have occurred",
  finished_file_on_disk: "the finished file is on disk",
  no_paid_job_and_no_marker: "no paid task and no marker",
  fallback_after_provider_answer: "the provider refused, no charge was made",
  local_only_no_provider_spend: "local node, no paid requests",
  ledger_disabled: "provider task journal is disabled",
  ledger_unavailable: "provider task journal could not be read",
};

export const CODE_RU: Record<string, string> = pickMap(CODE_RU_BASE, CODE_EN);

const LEDGER_RU_BASE: Record<string, string> = {
  ok: "журнал задач читается",
  disabled: "журнал задач выключен",
  unavailable: "журнал задач недоступен",
  "n/a": "журнал задач не нужен: нода без задач провайдера",
};

const LEDGER_EN: Record<string, string> = {
  ok: "task journal is readable",
  disabled: "task journal is disabled",
  unavailable: "task journal is unavailable",
  "n/a": "task journal not needed: node without provider tasks",
};

export const LEDGER_RU: Record<string, string> = pickMap(LEDGER_RU_BASE, LEDGER_EN);

const DENIED_RU_BASE: Record<string, string> = {
  node_not_admitted: "для этой ноды возобновление по задаче провайдера не допускается",
  verdict_denied: "исход прошлой платной отправки неизвестен или повтор исчерпан: решает человек",
  retry_same_not_admitted: "все прежние задачи упали, но платную повторную отправку делает человек обычным запуском ноды",
  nothing_to_do: "возобновлять нечего: открытых задач нет",
};

const DENIED_EN: Record<string, string> = {
  node_not_admitted: "resuming by provider task is not allowed for this node",
  verdict_denied: "the previous paid submission outcome is unknown or the retry limit is exhausted: a human decides",
  retry_same_not_admitted: "all previous tasks failed, but a paid resubmission is performed by a human starting the node normally",
  nothing_to_do: "nothing to resume: there are no open tasks",
};

export const DENIED_RU: Record<string, string> = pickMap(DENIED_RU_BASE, DENIED_EN);

export const PROVIDER_RU: Record<string, string> = { kie: "Kie", outsee: "Outsee", elevenlabs: "ElevenLabs" };
export const providerLabel = (p: string | null | undefined): string => (p ? PROVIDER_RU[p] ?? p : "");

const isMode = (m: string): m is RecoveryMode => m in MODE_LABEL_RU;

export function modeLabel(mode: string): string {
  return isMode(mode) ? MODE_LABEL_RU[mode] : (labelLang() === "en" ? "Unknown" : "Неизвестно");
}
export function modeClass(mode: string): string {
  return isMode(mode) ? MODE_CLASS[mode] : "border-white/20 text-white/60";
}
const RETRY_EXPLAIN_RU_BASE: Record<string, string> = {
  no_paid_job_and_no_marker: "Платной озвучки ещё не было и меток неизвестного исхода нет: обычный запуск ноды ничего не удвоит.",
  local_only_no_provider_spend: "Локальная сборка: платных запросов к провайдерам нет, её можно просто запустить заново.",
  fallback_after_provider_answer: "Провайдер ответил отказом, списания не было. Один повтор допустим, его делает человек обычным запуском ноды.",
};

const RETRY_EXPLAIN_EN: Record<string, string> = {
  no_paid_job_and_no_marker: "There has been no paid voiceover yet and there are no unknown-outcome markers: a normal node start will not double anything.",
  local_only_no_provider_spend: "Local assembly: there are no paid provider requests, so it can simply be started again.",
  fallback_after_provider_answer: "The provider refused, no charge was made. One retry is allowed; a human performs it by starting the node normally.",
};

export const RETRY_EXPLAIN_RU: Record<string, string> = pickMap(RETRY_EXPLAIN_RU_BASE, RETRY_EXPLAIN_EN);

export function modeExplain(mode: string, code?: string | null): string {
  if (mode === "retry_same" && code && RETRY_EXPLAIN_RU[code]) return RETRY_EXPLAIN_RU[code];
  return isMode(mode)
    ? MODE_EXPLAIN_RU[mode]
    : (labelLang() === "en"
      ? "State not recognized: do nothing until you check the provider dashboard."
      : "Состояние не распознано: ничего не делайте, пока не проверите кабинет провайдера.");
}
export function codeText(code: string | null | undefined): string {
  return code ? CODE_RU[code] ?? code : "";
}
export function ledgerText(ledger: string | null | undefined): string {
  const en = labelLang() === "en";
  return ledger ? LEDGER_RU[ledger] ?? ledger : (en ? "task journal: no data" : "журнал задач: нет данных");
}

export function ledgerCounts(keys: RecoveryKey[] | null | undefined): string {
  const en = labelLang() === "en";
  const list = keys ?? [];
  if (list.length === 0) return en ? "no tasks in the journal" : "задач в журнале нет";
  const c: Record<string, number> = {};
  for (const k of list) c[k.mode] = (c[k.mode] ?? 0) + 1;
  const part = (mode: RecoveryMode, word: string) => (c[mode] ? `${word} ${c[mode]}` : "");
  return [
    part("resume_poll", en ? "open" : "открытых"),
    part("resume_local", en ? "ready on disk" : "готовых на диске"),
    part("retry_same", en ? "for retry" : "для повтора"),
    part("denied", en ? "waiting for a human" : "ждут человека"),
    part("nothing_to_do", en ? "completed" : "завершённых"),
  ].filter(Boolean).join(", ") || (en ? `keys: ${list.length}` : `ключей ${list.length}`);
}

export const hasTaskId = (a: RecoveryAssessment): boolean => a.keys.some((k) => Boolean(k.task_id));
export const taskIds = (a: RecoveryAssessment): string[] =>
  Array.from(new Set(a.keys.map((k) => k.task_id).filter((t): t is string => Boolean(t))));

export function canResume(a: RecoveryAssessment | null | undefined): boolean {
  if (!a) return false;
  return RESUME_NODES.includes(a.node_type) && a.supervisor_admission?.operation === "resume_poll";
}

export function resumeBlockedReason(a: RecoveryAssessment | null | undefined): string | null {
  const en = labelLang() === "en";
  if (!a) return en ? "State not read." : "Состояние не прочитано.";
  if (canResume(a)) return null;
  if (!RESUME_NODES.includes(a.node_type)) return en
    ? "This node has no provider task that can be resumed."
    : "Для этой ноды нет задачи провайдера, которую можно докачать.";
  const adm = a.supervisor_admission ?? {};
  const code = adm.denied ?? (adm.admitted_node === false ? "node_not_admitted" : "nothing_to_do");
  return DENIED_RU[code] ?? (en ? `resume is unavailable (${code})` : `возобновление недоступно (${code})`);
}

export function formatAge(seconds: number | null | undefined): string {
  const en = labelLang() === "en";
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return en ? "unknown" : "неизвестно";
  const s = Math.floor(seconds);
  if (s < 60) return en ? `${s} s` : `${s} с`;
  const m = Math.floor(s / 60);
  if (m < 60) return en ? `${m} min` : `${m} мин`;
  const h = Math.floor(m / 60);
  const rest = m % 60;
  if (en) return rest ? `${h} h ${rest} min` : `${h} h`;
  return rest ? `${h} ч ${rest} мин` : `${h} ч`;
}

export function formatBlockedUntil(iso: string | null | undefined): string {
  const en = labelLang() === "en";
  if (!iso) return en ? "unknown" : "неизвестно";
  const m = iso.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  if (!m) return iso;
  return en ? `until ${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]} (UTC)` : `до ${m[3]}.${m[2]} ${m[4]}:${m[5]} (UTC)`;
}

export const MIN_REASON_CHARS = 10;
export const MAX_REASON_CHARS = 500;

export const cleanReason = (text: string): string => text.split(/\s+/).filter(Boolean).join(" ");
export const reasonOk = (text: string): boolean => {
  const n = cleanReason(text).length;
  return n >= MIN_REASON_CHARS && n <= MAX_REASON_CHARS;
};

export const resumeParams = (projectId: number, nodeType: string) => ({ project_id: projectId, node_type: nodeType });
export const releaseParams = (projectId: number, row: Pick<UnknownOutcome, "key" | "provider">, reason: string) => ({
  project_id: projectId, key: row.key, provider: row.provider, reason: cleanReason(reason),
});

export const RESUME_ACTION = "media.resume_poll";
export const RELEASE_ACTION = "media.release_unknown";

export const SECOND_CHARGE_WARNING =
  "Снятие блокировки снова открывает платную отправку: за тот же результат возможно ВТОРОЕ СПИСАНИЕ. "
  + "Сначала проверьте в кабинете провайдера историю задач и баланс.";
