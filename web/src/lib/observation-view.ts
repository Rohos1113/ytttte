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

export interface ObservationEvent {
  id: number; event_id: string; project_id: number; execution_id?: string;
  node_key?: string | null; attempt_id?: string | null; request_id?: string | null;
  kind: string; db_scope?: string; created_at?: string;
  payload: Record<string, unknown>;
}

export function groupForScope(groups: {id:string;keys:string[]}[], nodeKeys: string[]): string {
  if (!nodeKeys.length) return '';
  const keys = new Set(nodeKeys);
  return groups.find(g => g.keys.length === keys.size && g.keys.every(k => keys.has(k)))?.id ?? '';
}

export function usageLabel(usage: Record<string, unknown> | null | undefined): string {
  const unknown = labelLang() === "en" ? "token usage unknown" : "расход токенов неизвестен";
  if (!usage) return unknown;
  const fields = ["input_tokens", "output_tokens", "total_tokens", "credits_consumed"];
  const known = fields.filter(key => typeof usage[key] === "number");
  return known.length ? known.map(key => `${key}: ${usage[key]}`).join(" · ") : unknown;
}

export function mergeEvents(old: ObservationEvent[], incoming: ObservationEvent[], projectId: number): ObservationEvent[] {
  const unique = new Map<string, ObservationEvent>();
  for (const event of [...old, ...incoming]) if (event.project_id === projectId) unique.set(event.event_id, event);
  return [...unique.values()].sort((a, b) => (a.created_at ?? "").localeCompare(b.created_at ?? "") || a.id - b.id);
}

const EVENT_KIND_LABELS_RU_BASE: Record<string, string> = {
  node_start: "Исполнитель начал ноду",
  node_end: "Исполнитель вернулся (запись данных не подтверждена)",
  node_input: "Вход ноды",
  node_output: "Выход ноды",
  node_error: "Ошибка исполнителя",
  node_change: "Изменение состояния ноды в БД",
  node_result_verification: "Нативная проверка результата ноды",
  model_start: "Запрос к модели отправлен",
  model_end: "Ответ модели получен",
  model_error: "Ошибка запроса к модели",
  model_stream_event: "Событие потока ответа модели",
  model_retrieve_start: "Запрос на получение готового ответа модели отправлен",
  model_retrieve_end: "Готовый ответ модели получен",
  parse_result: "Разбор ответа модели",
  json_retry: "Штатный повтор разбора JSON",
  domain_check: "Вердикт проверки",
  rule_diary: "Дневник правил кода",
  runtime_check: "Проверка во время выполнения",
  runtime_wait: "Ожидание",
  project_control: "Ограничение проекта",
  data_applied: "Изменения БД записаны",
  apply_input: "Вход применения изменений",
  apply_error: "Ошибка применения изменений",
  planner_successor: "Решение планировщика о переходе",
  artifact_created: "Артефакт создан",
  artifact_saved: "Артефакт сохранён на диск",
  artifact_verified: "Файл артефакта проверен",
  assemble_retry: "Повтор сборки",
  action_blocked: "Действие заблокировано защитой",
  human_approval_pending: "Ожидается решение человека",
  local_recovery_guard: "Защита локального восстановления: платные вызовы запрещены",
  managed_successor: "Управляемый переход на следующую ноду выполнен",
  managed_successor_denied: "Управляемый переход на следующую ноду отклонён",
  observer_control: "Управление наблюдением",
  observer_stop: "Наблюдение остановлено",
  profile_effective_context: "Применён профиль настроек для попытки",
  provider_fallback: "Платный провайдер не ответил: использован запасной путь",
  animation_degraded: "Промты анимации получены запасным путём",
  recovery_continuation_deferred: "Продолжение после восстановления отложено",
  recovery_continuation_submitted: "Продолжение после восстановления отправлено",
  recovery_verification: "Проверка результата восстановления",
  media_request_reserved: "Под медиа-запрос зарезервирован бюджет",
  media_request_input: "Входные данные медиа-запроса приняты",
  media_response: "Ответ медиа-провайдера получен",
  media_wait: "Ожидание результата медиа-провайдера",
  media_phase: "Медиа-задача перешла в новую фазу",
  media_download: "Файл медиа-задачи скачан",
  media_failure: "Медиа-задача завершилась сбоем",
  media_policy_denied: "Отправка медиа-запроса остановлена защитным ограничением",
  media_auxiliary_denied: "Вспомогательный платный вызов запрещён",
  media_node_verified: "Результат медиа-ноды подтверждён",
  body_cleanup: "Старые тела запросов очищены по сроку хранения",
  body_quota_blocked: "Тело запроса не сохранено: превышена квота хранилища",
  decision_model_start: "Запрос к модели решений отправлен",
  decision_model_end: "Ответ модели решений получен",
  decision_model_error: "Ошибка запроса к модели решений",
  decision_retrieve_start: "Запрос на получение ответа модели решений отправлен",
  decision_retrieve_denied: "Получение ответа модели решений запрещено",
  decision_request_blocked: "Запрос к модели решений заблокирован",
  decision_continuation_denied: "Продолжение по решению запрещено",
  decision_gateway_ack: "Шлюз решений подтвердил приём",
  decision_gateway_ack_error: "Шлюз решений не подтвердил приём",
  watchdog: "Сторожевая проверка зависших запросов",
  reconcile: "Сверка журнала с состоянием БД",
  reload: "Перечитана конфигурация наблюдения",
  maintenance: "Плановое обслуживание журнала",
  decision: "Решение системы по инциденту",
  diagnosis: "Диагностика инцидентов",
  consumer: "Передача событий потребителю журнала",
  sfx_skipped: "Звуковые эффекты пропущены: генерация выключена настройкой",
  sfx_node_degraded: "Звуковые эффекты подменены процедурным звуком: шаг не считается готовым нормально",
  audio_step_failure: "Шаг озвучки завершился сбоем",
  audio_result_verification: "Независимая проверка аудиофайла",
  scene_design_skipped: "Проектирование сцен пропущено: выключено настройкой",
  operator_check_not_checked: "Проверка оператором не выполнена: нет ключа GPT-провайдера",
  operator_stub_output: "Ответ оператора подменён заглушкой: нет ключа GPT-провайдера",
};

const EVENT_KIND_LABELS_EN: Record<string, string> = {
  node_start: "Worker started the node",
  node_end: "Worker returned (database write not confirmed)",
  node_input: "Node input",
  node_output: "Node output",
  node_error: "Worker error",
  node_change: "Node state change in the database",
  node_result_verification: "Native verification of the node result",
  model_start: "Model request sent",
  model_end: "Model response received",
  model_error: "Model request error",
  model_stream_event: "Model response stream event",
  model_retrieve_start: "Request to retrieve the finished model response sent",
  model_retrieve_end: "Finished model response received",
  parse_result: "Model response parsing",
  json_retry: "Standard JSON parsing retry",
  domain_check: "Check verdict",
  rule_diary: "Code rules diary",
  runtime_check: "Runtime check",
  runtime_wait: "Waiting",
  project_control: "Project constraint",
  data_applied: "Database changes written",
  apply_input: "Input of applying changes",
  apply_error: "Error applying changes",
  planner_successor: "Planner transition decision",
  artifact_created: "Artifact created",
  artifact_saved: "Artifact saved to disk",
  artifact_verified: "Artifact file verified",
  assemble_retry: "Assembly retry",
  action_blocked: "Action blocked by protection",
  human_approval_pending: "Awaiting a human decision",
  local_recovery_guard: "Local recovery guard: paid calls prohibited",
  managed_successor: "Managed transition to the next node completed",
  managed_successor_denied: "Managed transition to the next node denied",
  observer_control: "Observation control",
  observer_stop: "Observation stopped",
  profile_effective_context: "Settings profile applied for the attempt",
  provider_fallback: "Paid provider did not respond: fallback path used",
  animation_degraded: "Animation prompts obtained via a fallback path",
  recovery_continuation_deferred: "Continuation after recovery deferred",
  recovery_continuation_submitted: "Continuation after recovery submitted",
  recovery_verification: "Recovery outcome verification",
  media_request_reserved: "Budget reserved for the media request",
  media_request_input: "Media request input accepted",
  media_response: "Media provider response received",
  media_wait: "Waiting for the media provider result",
  media_phase: "Media task moved to a new phase",
  media_download: "Media task file downloaded",
  media_failure: "Media task failed",
  media_policy_denied: "Media request submission stopped by a safety limit",
  media_auxiliary_denied: "Auxiliary paid call prohibited",
  media_node_verified: "Media node result confirmed",
  body_cleanup: "Old request bodies removed by retention period",
  body_quota_blocked: "Request body not saved: storage quota exceeded",
  decision_model_start: "Decision model request sent",
  decision_model_end: "Decision model response received",
  decision_model_error: "Decision model request error",
  decision_retrieve_start: "Request to retrieve the decision model response sent",
  decision_retrieve_denied: "Retrieving the decision model response is prohibited",
  decision_request_blocked: "Decision model request blocked",
  decision_continuation_denied: "Continuation by decision prohibited",
  decision_gateway_ack: "Decision gateway acknowledged receipt",
  decision_gateway_ack_error: "Decision gateway did not acknowledge receipt",
  watchdog: "Watchdog check of stuck requests",
  reconcile: "Journal reconciliation with the database state",
  reload: "Observation configuration reloaded",
  maintenance: "Scheduled journal maintenance",
  decision: "System incident decision",
  diagnosis: "Incident diagnostics",
  consumer: "Event delivery to the journal consumer",
  sfx_skipped: "Sound effects skipped: generation disabled by a setting",
  sfx_node_degraded: "Sound effects replaced by procedural sound: the step is not considered normally completed",
  audio_step_failure: "Voiceover step failed",
  audio_result_verification: "Independent audio file verification",
  scene_design_skipped: "Scene design skipped: disabled by a setting",
  operator_check_not_checked: "Operator check not performed: no GPT provider key",
  operator_stub_output: "Operator response replaced by a stub: no GPT provider key",
};

export const EVENT_KIND_LABELS: Record<string, string> = pickMap(EVENT_KIND_LABELS_RU_BASE, EVENT_KIND_LABELS_EN);

const CHECK_NAMES_RU_BASE: Record<string, string> = {
  apply_ops_validation: "проверка операций перед записью в БД",
  native_animation_prompt_batch: "проверка пачки промтов анимации",
  native_sfx_events_validation: "проверка списка звуковых событий",
  original_harness_gate: "проверка прежней обвязки исполнителя",
  regen_budget: "лимит повторных генераций",
  sfx_plan_checkpoint_reset: "сброс контрольной точки плана звуков",
  frame_coverage_gate: "проверка покрытия закадра кадрами",
  frame_uuid_repair: "починка идентификаторов кадров",
  json_text_repair: "починка JSON в ответе модели",
  write_contract: "фильтр операций записи по контракту ноды",
  qc_noop: "контроль качества: изменений не требуется",
  native_image_prompt_batch: "проверка пачки промтов изображений",
  native_split_voiceover_coverage: "проверка покрытия закадра разбивкой",
  auto_approve_without_review: "автоодобрение без проверки",
  observe_only_plan_result: "проверка результата плана (режим наблюдения)",
  observe_only_script_result: "проверка результата сценария (режим наблюдения)",
  observe_only_split_result: "проверка результата разбивки (режим наблюдения)",
  observe_only_image_prompts_result: "проверка промтов изображений (режим наблюдения)",
};

const CHECK_NAMES_EN: Record<string, string> = {
  apply_ops_validation: "validation of operations before writing to the database",
  native_animation_prompt_batch: "validation of the animation prompt batch",
  native_sfx_events_validation: "validation of the sound event list",
  original_harness_gate: "check of the worker's original harness",
  regen_budget: "regeneration limit",
  sfx_plan_checkpoint_reset: "sound plan checkpoint reset",
  frame_coverage_gate: "frame coverage check of the voiceover",
  frame_uuid_repair: "frame ID repair",
  json_text_repair: "JSON repair in the model response",
  write_contract: "write operation filter by node contract",
  qc_noop: "quality control: no changes required",
  native_image_prompt_batch: "validation of the image prompt batch",
  native_split_voiceover_coverage: "voiceover coverage check of the split",
  auto_approve_without_review: "auto-approval without review",
  observe_only_plan_result: "plan result check (observation mode)",
  observe_only_script_result: "script result check (observation mode)",
  observe_only_split_result: "split result check (observation mode)",
  observe_only_image_prompts_result: "image prompt check (observation mode)",
};

export const CHECK_NAMES_RU: Record<string, string> = pickMap(CHECK_NAMES_RU_BASE, CHECK_NAMES_EN);

const WAIT_REASONS_RU_BASE: Record<string, string> = {
  user_stop: "остановка пользователем",
  queue_predecessor: "очередь: впереди другой проект",
  failure_sleep: "пауза после сбоя",
  parallel_slots_full: "заняты все параллельные места",
  recovery_verification_pending: "ждёт проверки результата восстановления",
};

const WAIT_REASONS_EN: Record<string, string> = {
  user_stop: "stopped by the user",
  queue_predecessor: "queue: another project is ahead",
  failure_sleep: "pause after a failure",
  parallel_slots_full: "all parallel slots are occupied",
  recovery_verification_pending: "waiting for recovery outcome verification",
};

export const WAIT_REASONS_RU: Record<string, string> = pickMap(WAIT_REASONS_RU_BASE, WAIT_REASONS_EN);

const STATUS_WORDS_RU_BASE: Record<string, string> = {
  passed: "пройдена",
  failed: "не пройдена",
  unknown: "результат неизвестен",
  ok: "успешно",
  error: "ошибка",
  denied: "отказано",
  rejected: "отклонено",
  unchecked: "не проверено",
  performed: "выполнено",
  filtered: "отфильтровано",
};

const STATUS_WORDS_EN: Record<string, string> = {
  passed: "passed",
  failed: "failed",
  unknown: "outcome unknown",
  ok: "ok",
  error: "error",
  denied: "denied",
  rejected: "rejected",
  unchecked: "not checked",
  performed: "performed",
  filtered: "filtered",
};

export const STATUS_WORDS_RU: Record<string, string> = pickMap(STATUS_WORDS_RU_BASE, STATUS_WORDS_EN);

const NODE_STATUS_RU_BASE: Record<string, string> = {
  pending: "ожидает", queued: "в очереди", running: "выполняется", waiting_hitl: "ждёт решения человека",
  done: "готово", failed: "ошибка", skipped: "пропущено", cancelled: "отменено",
};

const NODE_STATUS_EN: Record<string, string> = {
  pending: "pending", queued: "queued", running: "running", waiting_hitl: "waiting for a human decision",
  done: "done", failed: "failed", skipped: "skipped", cancelled: "cancelled",
};

const NODE_STATUS_RU = pickMap(NODE_STATUS_RU_BASE, NODE_STATUS_EN);

const INITIATOR_RU_BASE: Record<string, string> = {
  worker: "воркер", api: "кнопка в Studio", ui_restart: "перезапуск из Studio", auto_unstick: "авто-расклинивание",
  api_reset: "сброс из Studio", api_stop: "стоп из Studio", decision_supervisor: "решение надзора",
  only_agent_scope: "режим наблюдения", observation_api: "наблюдение", diagnosis: "диагностика",
  watchdog: "сторож", sync: "синхронизация баз", supervisor_recovery: "восстановление надзором",
  supervisor: "надзор", startup_reconcile: "сверка при старте", sidecar: "боковой процесс",
  only_agent_reconcile: "сверка режима наблюдения", observation_auto_off: "автоотключение наблюдения",
  native_split_verifier: "проверка разбивки", native_sfx_plan_verifier: "проверка плана звуков",
};

const INITIATOR_EN: Record<string, string> = {
  worker: "worker", api: "Studio button", ui_restart: "restart from Studio", auto_unstick: "auto-unstick",
  api_reset: "reset from Studio", api_stop: "stop from Studio", decision_supervisor: "supervision decision",
  only_agent_scope: "observation mode", observation_api: "observation", diagnosis: "diagnostics",
  watchdog: "watchdog", sync: "database sync", supervisor_recovery: "recovery by supervisor",
  supervisor: "supervisor", startup_reconcile: "startup reconciliation", sidecar: "sidecar process",
  only_agent_reconcile: "observation mode reconciliation", observation_auto_off: "observation auto-disable",
  native_split_verifier: "split verification", native_sfx_plan_verifier: "sound plan verification",
};

const INITIATOR_RU = pickMap(INITIATOR_RU_BASE, INITIATOR_EN);

export function eventLabel(event: Pick<ObservationEvent, "kind" | "payload">): string {
  const en = labelLang() === "en";
  const p = event.payload ?? {};
  const unknown = en ? "unknown" : "неизвестно";
  if (event.kind === "observer_control") return en
    ? `Observation: ${p.action ?? unknown} (${p.initiator ?? "initiator unknown"})`
    : `Наблюдение: ${p.action ?? unknown} (${p.initiator ?? "инициатор неизвестен"})`;
  if (event.kind === "runtime_check") {
    const name = String(p.check ?? (en ? "check" : "проверка"));
    const status = p.status == null ? unknown : (STATUS_WORDS_RU[String(p.status)] ?? String(p.status));
    return `${CHECK_NAMES_RU[name] ?? name}: ${status}`;
  }
  if (event.kind === "parse_result" && p.contract === "native_split" && p.fallback_used === true)
    return en
      ? `Split: the model response is unusable${p.dash_rejected === true ? " (dashes do not cover the voiceover)" : ""}; frames obtained by local voiceover split`
      : `Разбивка: ответ модели непригоден${p.dash_rejected === true ? " (тире не покрывает закадр)" : ""}; кадры получены локальной разбивкой закадра`;
  if (event.kind === "parse_result") return en
    ? `Parsing: ${p.parsed === true ? "extracted" : p.parsed === false ? "not extracted" : unknown}; schema ${p.schema_valid == null ? "not checked" : p.schema_valid ? "valid" : "invalid"}`
    : `Разбор: ${p.parsed === true ? "извлечён" : p.parsed === false ? "не извлечён" : unknown}; схема ${p.schema_valid == null ? "не проверялась" : p.schema_valid ? "верна" : "нарушена"}`;
  if (event.kind === "rule_diary") {
    const stop = typeof p.stop_rule === "string" && p.stop_rule
      ? (en ? `; stopped by rule ${p.stop_rule}` : `; остановило правило ${p.stop_rule}`)
      : "";
    const rules = p.rules && typeof p.rules === "object" ? Object.keys(p.rules as Record<string, unknown>).length : 0;
    return en
      ? `Code rules diary: ${rules} rules fired${stop}`
      : `Дневник правил кода: правил сработало ${rules}${stop}`;
  }
  if (event.kind === "node_result_verification") {
    const obs = p.observe_only === true;
    const held = obs ? "" : (en ? "; run held" : "; запуск удержан");
    const tail = obs ? (en ? "; observation mode, the run was not stopped" : "; режим наблюдения, запуск не остановлен") : "";
    const st = p.status === "passed"
      ? (en ? "confirmed the result" : "подтвердила результат")
      : p.status === "failed"
        ? (en ? `did not confirm the result${held}${tail}` : `не подтвердила результат${held}${tail}`)
        : p.status === "unknown"
          ? (en ? `could not compare the result with the input${held}${tail}` : `не смогла сравнить результат со входом${held}${tail}`)
          : (en ? `status ${p.status ?? unknown}` : `статус ${p.status ?? "неизвестен"}`);
    return en ? `Native verification ${st}` : `Нативная проверка ${st}`;
  }
  if (event.kind === "node_error" && typeof p.rule === "string" && p.rule) return en
    ? `Worker error: the result was stopped by rule ${p.rule}`
    : `Ошибка исполнителя: результат остановило правило ${p.rule}`;
  if (event.kind === "domain_check") return en
    ? `Verdict: ${p.verdict ?? unknown}; model quality not checked`
    : `Вердикт: ${p.verdict ?? unknown}; качество модели не проверено`;
  if (event.kind === "node_change") {
    const transitions = p.transitions as {from: string; to: string; initiator?: string}[] | undefined;
    return transitions?.length
      ? transitions.map(t => `${NODE_STATUS_RU[t.from] ?? t.from} → ${NODE_STATUS_RU[t.to] ?? t.to} (${t.initiator ? (INITIATOR_RU[t.initiator] ?? t.initiator) : (en ? "initiator unknown" : "инициатор неизвестен")})`).join("; ")
      : (en ? "Database state change; initiator unknown" : "Изменение состояния БД; инициатор неизвестен");
  }
  if (event.kind === "model_end") return `${en ? "Model response" : "Ответ модели"} · ${usageLabel(p.usage as Record<string, unknown> | null)}`;
  if (event.kind === "runtime_wait") { const reason = String(p.reason ?? unknown); return `${en ? "Waiting" : "Ожидание"}: ${WAIT_REASONS_RU[reason] ?? reason} (${p.initiator ?? unknown})`; }
  if (event.kind === "project_control") return en
    ? `Project constraint: user stop ${p.user_stop === true ? "enabled" : p.user_stop === false ? "cleared" : unknown}`
    : `Ограничение проекта: остановка пользователем ${p.user_stop === true ? "включена" : p.user_stop === false ? "снята" : unknown}`;
  if (event.kind === "media_phase" && p.phase) return en
    ? `Media task moved to phase "${p.phase}"`
    : `Медиа-задача перешла в фазу «${p.phase}»`;
  if (event.kind === "media_failure" && p.phase) return en
    ? `Media task failed at phase "${p.phase}"`
    : `Медиа-задача завершилась сбоем на фазе «${p.phase}»`;
  if (event.kind === "human_approval_pending" && p.kind) return en
    ? `Awaiting a human decision: ${p.kind}`
    : `Ожидается решение человека: ${p.kind}`;
  if (event.kind === "planner_successor" && p.from && p.to) return en
    ? `Planner transition decision: ${p.from} → ${p.to}`
    : `Решение планировщика о переходе: ${p.from} → ${p.to}`;
  if (event.kind === "provider_fallback" && p.provider) return en
    ? `Provider "${p.provider}" did not respond: fallback path used`
    : `Провайдер «${p.provider}» не ответил: использован запасной путь`;
  return EVENT_KIND_LABELS[event.kind] ?? (en
    ? `Event ${event.kind} (details in the journal)`
    : `Событие ${event.kind} (подробности в журнале)`);
}
