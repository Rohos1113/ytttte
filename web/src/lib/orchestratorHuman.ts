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

export interface HumanError {
  what: string;
  why: string;
  todo: string;
}

function sentence(text: string): string {
  const t = text.trim();
  if (!t) return "";
  return /[.!?…]$/.test(t) ? t : `${t}.`;
}

export function humanErrorText(error: HumanError): string {
  return [error.what, error.why, error.todo].map(sentence).filter(Boolean).join(" ");
}

const CYRILLIC = /[а-яё]/i;
const TECHNICAL = /[{}[\]<>]|Error\b|Traceback|\b[a-z]+_[a-z_]+\b|\b[0-9a-f]{12,}\b|\bHTTP\b|\bnull\b|\bundefined\b/;

export function isHumanText(text: string): boolean {
  const t = text.trim();
  return Boolean(t) && t.length <= 400 && CYRILLIC.test(t) && !TECHNICAL.test(t);
}

function serverWhy(detail: string, fallback: string): string {
  return isHumanText(detail) ? detail.trim() : fallback;
}

export function humanOrchError(status: number, detail = ""): HumanError {
  const en = labelLang() === "en";
  if (status === 0) {
    return {
      what: en ? "No connection to the server" : "Нет связи с сервером",
      why: serverWhy(detail, en ? "Studio did not respond or the connection was lost" : "Студия не ответила или соединение оборвалось"),
      todo: en ? "Check that Studio is running and try again" : "Проверьте, что студия запущена, и повторите",
    };
  }
  if (status === 401 || status === 403) {
    return {
      what: en ? "No access to the orchestrator" : "Нет доступа к оркестратору",
      why: serverWhy(detail, en ? "The server did not accept the Studio sign-in" : "Сервер не принял вход студии"),
      todo: en
        ? "Refresh the page and sign in again. If that does not help, ask the administrator to open chat for the Studio sign-in"
        : "Обновите страницу и войдите заново. Если не помогло, попросите администратора открыть чат для входа студии",
    };
  }
  if (status === 404) {
    return {
      what: en ? "The server could not find what the request refers to" : "Сервер не нашёл то, к чему относится запрос",
      why: serverWhy(detail, en
        ? "The confirmation was already processed, the task finished, or the server is not updated yet"
        : "Подтверждение уже обработано, задача завершилась или сервер ещё не обновлён"),
      todo: en ? "Refresh the chat and check the task status" : "Обновите чат и проверьте статус задачи",
    };
  }
  if (status === 409) {
    return {
      what: en ? "The change was not saved" : "Изменение не записано",
      why: serverWhy(detail, en
        ? "The server state changed while you were looking"
        : "Пока вы смотрели, состояние на сервере изменилось"),
      todo: en ? "Refresh the data and decide again" : "Обновите данные и решите заново",
    };
  }
  if (status === 423) {
    return {
      what: en ? "The action is currently blocked" : "Действие сейчас заблокировано",
      why: serverWhy(detail, en ? "The stop is on or a paid step is in progress" : "Включён стоп или идёт платный шаг"),
      todo: en
        ? "Wait for the step to finish or clear the stop in the “Registrar” tab"
        : "Дождитесь конца шага или снимите стоп во вкладке «Регистратор»",
    };
  }
  if (status === 429) {
    return {
      what: en ? "Too many requests in a row" : "Слишком много запросов подряд",
      why: serverWhy(detail, en ? "The server temporarily rate-limited requests" : "Сервер временно ограничил частоту"),
      todo: en ? "Wait a minute and try again" : "Подождите минуту и повторите",
    };
  }
  if (status === 400 || status === 422) {
    return {
      what: en ? "The server did not accept the request" : "Сервер не принял запрос",
      why: serverWhy(detail, en ? "The request data failed validation" : "Данные запроса не прошли проверку"),
      todo: en
        ? "Rephrase the message or repeat the action"
        : "Переформулируйте сообщение или повторите действие",
    };
  }
  if (status >= 500) {
    return {
      what: en ? "The server could not complete the request" : "Сервер не смог выполнить запрос",
      why: serverWhy(detail, en ? "Internal server error" : "Внутренняя ошибка на сервере"),
      todo: en
        ? "Try again in a minute. If it keeps failing, open “Logs”"
        : "Повторите через минуту. Если не проходит, откройте «Логи»",
    };
  }
  return {
    what: en ? "The request was not completed" : "Запрос не выполнен",
    why: serverWhy(detail, en ? "The server rejected the request" : "Сервер ответил отказом"),
    todo: en ? "Repeat the action" : "Повторите действие",
  };
}

const RISK_RU_BASE: Record<string, string> = {
  none: "без риска",
  low: "низкий",
  medium: "средний",
  high: "высокий",
  read: "только чтение",
  local_safe: "локально",
  paid: "платное",
  destructive: "стирает данные",
};

const RISK_EN: Record<string, string> = {
  none: "no risk",
  low: "low",
  medium: "medium",
  high: "high",
  read: "read-only",
  local_safe: "local",
  paid: "paid",
  destructive: "destructive",
};

export const RISK_RU: Record<string, string> = pickMap(RISK_RU_BASE, RISK_EN);

export function riskRu(risk: string): string {
  if (!risk) return "";
  return RISK_RU[risk] ?? (labelLang() === "en" ? "not specified" : "не указан");
}

export const RISK_TONE: Record<string, "muted" | "info" | "warning" | "destructive"> = {
  none: "muted",
  read: "muted",
  low: "info",
  local_safe: "info",
  medium: "warning",
  paid: "warning",
  high: "destructive",
  destructive: "destructive",
};

const AGENT_RU_BASE: Record<string, string> = {
  supervisor: "Ведущий",
  planner: "Планировщик",
  critic: "Критик",
  executor: "Исполнитель",
  classifier: "Разбор реплики",
  summarizer: "Итоги",
};

const AGENT_EN: Record<string, string> = {
  supervisor: "Supervisor",
  planner: "Planner",
  critic: "Critic",
  executor: "Executor",
  classifier: "Message classifier",
  summarizer: "Summary",
};

export const AGENT_RU: Record<string, string> = pickMap(AGENT_RU_BASE, AGENT_EN);

const AGENT_STATUS_RU_BASE: Record<string, string> = {
  idle: "ждёт",
  running: "работает",
  done: "готово",
  waiting: "ждёт решения",
  waiting_approval: "ждёт подтверждения",
  paused: "пауза",
  queued: "в очереди",
  cancelled: "отменён",
  killed: "остановлен",
  failed: "ошибка",
  planning: "составляет план",
  critic_review: "проверяет план",
  executing: "выполняет",
};

const AGENT_STATUS_EN: Record<string, string> = {
  idle: "waiting",
  running: "working",
  done: "done",
  waiting: "waiting for a decision",
  waiting_approval: "waiting for confirmation",
  paused: "paused",
  queued: "queued",
  cancelled: "cancelled",
  killed: "stopped",
  failed: "error",
  planning: "building a plan",
  critic_review: "reviewing the plan",
  executing: "executing",
};

const AGENT_STATUS_RU = pickMap(AGENT_STATUS_RU_BASE, AGENT_STATUS_EN);

export function agentStatusRu(status: string): string {
  if (!status) return "";
  if (AGENT_STATUS_RU[status]) return AGENT_STATUS_RU[status];
  return CYRILLIC.test(status) ? status : (labelLang() === "en" ? "busy" : "занят");
}

const MODE_RU_BASE: Record<string, string> = {
  interrupt: "прерывание",
  steer: "уточнение к задаче",
  append: "новый запрос",
  task: "новая задача в очередь",
};

const MODE_EN: Record<string, string> = {
  interrupt: "interrupt",
  steer: "refine the task",
  append: "new request",
  task: "new queued task",
};

export const MODE_RU: Record<string, string> = pickMap(MODE_RU_BASE, MODE_EN);

const VALIDATOR_RU_BASE: Record<string, string> = {
  plan_sanity: "проверка плана",
  plan_missing_verify: "проверка перед запуском",
  no_deletions: "запрет удаления",
  spend_guard: "контроль трат",
  shot_rules: "правила кадров",
  vo_length: "длина закадра",
  snapshot_kadry: "снимок кадров",
};

const VALIDATOR_EN: Record<string, string> = {
  plan_sanity: "plan check",
  plan_missing_verify: "pre-launch check",
  no_deletions: "deletion ban",
  spend_guard: "spend control",
  shot_rules: "frame rules",
  vo_length: "voiceover length",
  snapshot_kadry: "frames snapshot",
};

const VALIDATOR = pickMap(VALIDATOR_RU_BASE, VALIDATOR_EN);

export function validatorRu(name: string): string {
  return VALIDATOR[name] ?? (CYRILLIC.test(name) ? name : (labelLang() === "en" ? "check" : "проверка"));
}

const JOURNAL_HINT_RU = "Подробности — во вкладке «Регистратор» → «Журнал»";
const JOURNAL_HINT_EN = "Details are in the “Registrar” tab → “Journal”";

const PAID_UNKNOWN_RU: HumanError = {
  what: "Неизвестно, прошла ли оплата платного шага",
  why: "Повтор сам не запускается, чтобы не заплатить дважды",
  todo: "Проверьте результат в кабинете провайдера и решите вручную",
};

const PAID_UNKNOWN_EN: HumanError = {
  what: "It is unknown whether the paid step was charged",
  why: "No automatic retry, to avoid paying twice",
  todo: "Check the result in the provider dashboard and decide manually",
};

const TASK_FAILURE_RU_BASE: Record<string, HumanError> = {
  validator_blocked: {
    what: "Проверка плана не пропустила задачу",
    why: "Автоматическая проверка нашла в плане шаг, который нельзя выполнить: такого действия нет среди разрешённых или перед запуском не хватает проверки",
    todo: "Переформулируйте просьбу проще или разбейте её на отдельные шаги. Какие проверки не прошли — в списке «Задачи»",
  },
  step_failed: {
    what: "Шаг задачи не выполнился",
    why: "Действие вернуло ошибку",
    todo: `Посмотрите шаг в списке «Задачи» и попросите повторить. ${JOURNAL_HINT_RU}`,
  },
  action_rejected: {
    what: "Сервер отказался выполнять шаг",
    why: "Действие не разрешено или его параметры не прошли проверку",
    todo: "Уточните, что именно сделать, и отправьте ещё раз",
  },
  partial_write: {
    what: "Шаг записал изменения не полностью",
    why: "Часть изменений сохранилась, часть нет",
    todo: "Проверьте проект и решите, повторять ли шаг",
  },
  paid_outcome_unknown: PAID_UNKNOWN_RU,
  paid_unknown_outcome: PAID_UNKNOWN_RU,
  paid_step_failed: {
    what: "Платный шаг не удался",
    why: "Провайдер вернул ошибку",
    todo: "Прежде чем повторять, проверьте, списались ли деньги",
  },
  drive_failed: {
    what: "Задача остановилась из-за внутренней ошибки",
    why: "Сбой в работе оркестратора",
    todo: `Повторите просьбу. ${JOURNAL_HINT_RU}`,
  },
  plan_stopped: {
    what: "Задача остановлена до конца плана",
    why: "Выполнение прервали: стоп или пауза",
    todo: "Если нужно, попросите продолжить",
  },
  parallel_risk: {
    what: "План не запущен",
    why: "Шаги с риском нельзя выполнять одновременно",
    todo: "Попросите выполнить их по очереди",
  },
  rejected: {
    what: "Вы отклонили шаг",
    why: "Это ваше решение, а не сбой: ничего не изменено",
    todo: "Если передумали, повторите просьбу",
  },
  unapproved_action: {
    what: "Изменение не записано",
    why: "Шаг меняет проект, а подтверждения человеком не было",
    todo: "Попросите повторить и подтвердите карточку",
  },
  critic_reject: {
    what: "Критик не принял план",
    why: "План показался ему рискованным или неполным",
    todo: "Опишите задачу подробнее и отправьте ещё раз",
  },
  not_in_whitelist: {
    what: "Такого действия нет в списке разрешённых",
    why: "Оркестратор предложил шаг, который ему запрещён",
    todo: "Переформулируйте просьбу",
  },
  deletion_forbidden: {
    what: "Удаление запрещено",
    why: "Кадры и сцены нельзя удалять, только мягко скрывать",
    todo: "Попросите скрыть, а не удалить",
  },
  interrupted_by_restart: {
    what: "Задача остановилась: сервер перезапускался",
    why: "Сервер перезапустился, пока задача шла, и она не дошла до конца",
    todo: "Попросите повторить — задача начнётся заново",
  },
};

const TASK_FAILURE_EN: Record<string, HumanError> = {
  validator_blocked: {
    what: "The plan check did not let the task through",
    why: "The automatic check found a step in the plan that cannot be executed: the action is not among the allowed ones, or a required pre-launch check is missing",
    todo: "Rephrase the request more simply or split it into separate steps. See the “Tasks” list for failed checks",
  },
  step_failed: {
    what: "A task step failed",
    why: "The action returned an error",
    todo: `Check the step in the “Tasks” list and ask to retry. ${JOURNAL_HINT_EN}`,
  },
  action_rejected: {
    what: "The server refused to perform the step",
    why: "The action is not allowed or its parameters failed validation",
    todo: "Clarify what exactly to do and send it again",
  },
  partial_write: {
    what: "The step wrote changes partially",
    why: "Some changes were saved, some were not",
    todo: "Check the project and decide whether to retry the step",
  },
  paid_outcome_unknown: PAID_UNKNOWN_EN,
  paid_unknown_outcome: PAID_UNKNOWN_EN,
  paid_step_failed: {
    what: "The paid step failed",
    why: "The provider returned an error",
    todo: "Before retrying, check whether you were charged",
  },
  drive_failed: {
    what: "The task stopped due to an internal error",
    why: "An orchestrator failure",
    todo: `Retry the request. ${JOURNAL_HINT_EN}`,
  },
  plan_stopped: {
    what: "The task stopped before the plan ended",
    why: "Execution was interrupted: stop or pause",
    todo: "If needed, ask to continue",
  },
  parallel_risk: {
    what: "The plan was not started",
    why: "Risky steps cannot run at the same time",
    todo: "Ask to perform them one by one",
  },
  rejected: {
    what: "You rejected the step",
    why: "This is your decision, not a failure: nothing was changed",
    todo: "If you changed your mind, repeat the request",
  },
  unapproved_action: {
    what: "The change was not saved",
    why: "The step changes the project and there was no human confirmation",
    todo: "Ask to retry and confirm the card",
  },
  critic_reject: {
    what: "The critic did not accept the plan",
    why: "The plan seemed risky or incomplete to the critic",
    todo: "Describe the task in more detail and send it again",
  },
  not_in_whitelist: {
    what: "This action is not in the allowed list",
    why: "The orchestrator proposed a step it is not allowed to perform",
    todo: "Rephrase the request",
  },
  deletion_forbidden: {
    what: "Deletion is prohibited",
    why: "Frames and scenes cannot be deleted, only soft-hidden",
    todo: "Ask to hide rather than delete",
  },
  interrupted_by_restart: {
    what: "The task stopped: the server was restarting",
    why: "The server restarted while the task was running and it did not finish",
    todo: "Ask to retry — the task will start over",
  },
};

const TASK_FAILURE = pickMap(TASK_FAILURE_RU_BASE, TASK_FAILURE_EN);

export function taskFailureRu(error: string, reason = ""): HumanError | null {
  return TASK_FAILURE[reason] ?? TASK_FAILURE[error] ?? null;
}

export function humanTaskFailure(error: string, reason = ""): HumanError {
  const en = labelLang() === "en";
  const known = taskFailureRu(error, reason);
  if (known) return known;
  return {
    what: en ? "The task was not completed" : "Задача не выполнена",
    why: isHumanText(error) ? error.trim() : (en ? "The task stopped due to an internal error" : "Задача остановлена из-за внутренней ошибки"),
    todo: en
      ? `Ask to retry in other words. ${JOURNAL_HINT_EN}`
      : `Попросите повторить другими словами. ${JOURNAL_HINT_RU}`,
  };
}

export function humanDetail(text: string, fallback: string): string {
  return isHumanText(text) ? text.trim() : fallback;
}

export function actionLabel(action: string, titles: Record<string, string>): string {
  if (!action) return "";
  const known = titles[action];
  if (known) return known;
  return CYRILLIC.test(action) ? action : "";
}

export function formatUsd(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "";
  const rounded = Math.round(value * 100) / 100;
  return labelLang() === "en" ? `about $${rounded}` : `около $${rounded}`;
}
