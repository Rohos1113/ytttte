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

const DECISION_STATUS_RU: Record<string, string> = {
  ready: "Ожидает решения",
  model_pending: "Модель получает контекст",
  acting: "Сервер разрешил действие",
  waiting_evidence: "Ожидает новых событий",
  waiting_worker: "Ожидает исполнителя и проверки",
  done: "Цикл завершён",
  human_review: "Нужен человек",
};

const DECISION_STATUS_EN: Record<string, string> = {
  ready: "Awaiting a decision",
  model_pending: "The model is receiving context",
  acting: "The server allowed the action",
  waiting_evidence: "Waiting for new events",
  waiting_worker: "Waiting for the worker and verification",
  done: "Cycle complete",
  human_review: "Human review required",
};

const DECISION_STATUS = pickMap(DECISION_STATUS_RU, DECISION_STATUS_EN);

export function decisionStatus(status:string):string {
  return DECISION_STATUS[status]??(labelLang() === "en" ? `Unknown state: ${status}` : `Неизвестное состояние: ${status}`);
}

export function decisionRuntimeLabel(runtime?:{mode:string;configured:boolean}):string {
  const en = labelLang() === "en";
  if(!runtime?.configured)return en ? "The decision model is not configured" : "Модель принятия решений не настроена";
  if(runtime.mode==='synthetic')return en
    ? "Test mode · external response is synthetic"
    : "Тестовый режим · внешний ответ синтетический";
  return en
    ? "Live adapter · the provider is replaced only during local acceptance or set explicitly"
    : "Рабочий адаптер · провайдер подменён только в локальной приёмке либо задан явно";
}

const DECISION_ACTION_RU: Record<string, string> = {
  read_events: "Прочитать события",
  read_contract: "Прочитать контракт ноды",
  retry_same: "Повторить ноду без изменения настроек",
  retry_profile: "Повторить с одобренным профилем",
  human_review: "Обратиться к человеку",
  wait: "Подождать",
  finish: "Завершить после проверки",
};

const DECISION_ACTION_EN: Record<string, string> = {
  read_events: "Read events",
  read_contract: "Read the node contract",
  retry_same: "Retry the node without changing settings",
  retry_profile: "Retry with an approved profile",
  human_review: "Escalate to a human",
  wait: "Wait",
  finish: "Finish after verification",
};

const DECISION_ACTION = pickMap(DECISION_ACTION_RU, DECISION_ACTION_EN);

export function decisionActionLabel(action?:string):string {
  const en = labelLang() === "en";
  if(!action)return en ? "Not received yet" : "Ещё не получено";
  return DECISION_ACTION[action]??(en ? "Unrecognized action" : "Действие не распознано");
}

export function decisionPolicyLabel(policy:{allowed?:boolean;reason?:string}):string {
  const en = labelLang() === "en";
  if(policy.allowed===true)return en ? "Allowed by the server" : "Разрешено сервером";
  const reason=policy.reason??'';
  if(!reason)return en ? "Permission check pending" : "Ожидается проверка разрешения";
  if(/wait expired/.test(reason))return en
    ? "The wait expired with no new data — human review required"
    : "Ожидание истекло без новых данных — нужен человек";
  if(/version|config|stale/.test(reason))return en ? "Context or configuration changed" : "Контекст или конфигурация изменились";
  if(/stop/.test(reason))return en ? "Process stopped by the user" : "Процесс остановлен пользователем";
  if(/budget|limit/.test(reason))return en ? "Limit reached" : "Лимит исчерпан";
  if(/uncertain/.test(reason))return en
    ? "Request outcome is unknown — human review required"
    : "Результат запроса неизвестен — нужен человек";
  if(/verification|recovery/.test(reason))return en
    ? "An additional attempt was not confirmed — human review required"
    : "Дополнительная попытка не подтверждена — нужен человек";
  if(/repeated/.test(reason))return en ? "Repeated decision — human review required" : "Повторяющееся решение — нужен человек";
  return en ? "The server stopped the cycle. Details below" : "Сервер остановил цикл. Подробности ниже";
}

export function decisionWaitLabel(policy:{wait?:{until?:string}}):string|null {
  const en = labelLang() === "en";
  if(!policy.wait)return null;
  const until=policy.wait.until;
  if(!until || !/^\d{4}-\d{2}-\d{2}T/.test(until) || Number.isNaN(Date.parse(until)))return en
    ? "Wait deadline is unknown — human review required"
    : "Срок ожидания неизвестен — нужен человек";
  return en
    ? `Waiting until ${until.replace('T',' ').split('.')[0]} UTC · new requests are not being sent yet`
    : `Ожидание до ${until.replace('T',' ').split('.')[0]} UTC · новые запросы пока не отправляются`;
}
