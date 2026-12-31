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

const ACTION_STATUS_RU: Record<string, string> = {
  proposed: "Действие предложено",
  accepted: "Действие разрешено",
  rejected: "Действие отклонено",
  reserved: "Восстановление разрешено: билет сохранён",
  queued: "Восстановление разрешено: ожидает исполнителя",
  running: "Восстановление выполняется",
  claimed: "Восстановление выполняется",
  submitted: "Запуск передан исполнителю",
  await_verify: "Исполнитель завершил попытку: ожидается проверка",
  verified: "Проверка пройдена",
  human_review: "Нужен человек",
  revoked: "Запуск завершён: разрешение отозвано",
};

const ACTION_STATUS_EN: Record<string, string> = {
  proposed: "Action proposed",
  accepted: "Action allowed",
  rejected: "Action rejected",
  reserved: "Recovery allowed: ticket saved",
  queued: "Recovery allowed: waiting for the worker",
  running: "Recovery in progress",
  claimed: "Recovery in progress",
  submitted: "Run submitted to the worker",
  await_verify: "Worker finished the attempt: verification pending",
  verified: "Verification passed",
  human_review: "Human review required",
  revoked: "Run finished: permission revoked",
};

const ACTION_STATUS = pickMap(ACTION_STATUS_RU, ACTION_STATUS_EN);

export function actionStatus(status:string):string {
  return ACTION_STATUS[status] ?? status;
}

export function actionReviewMessage(kind:string):string {
  const en = labelLang() === "en";
  if(kind==='node_recovery' || kind==='node_profile_recovery') return en
    ? "The recovery outcome was not confirmed. Repeated recovery is prohibited; a human must review it."
    : "Результат восстановления не подтверждён. Повторное восстановление запрещено; требуется разбор человеком.";
  return en
    ? "The run was held. The handoff reason is recorded; this confirms neither that a recovery run started nor that verification failed."
    : "Запуск удержан. Причина передачи человеку указана в записи; это не подтверждает ни запуск восстановления, ни провал проверки.";
}

export function actionsModeLabel(state:{configured:boolean;enabled:boolean;held:boolean}|null):string {
  const en = labelLang() === "en";
  if (!state) return en ? "Management state is not confirmed" : "Состояние управления не подтверждено";
  if (state.enabled) return state.held
    ? (en ? "Management enabled · run held" : "Управление включено · запуск удержан")
    : (en ? "Management enabled" : "Управление включено");
  return state.configured
    ? (en ? "Run finished · management disabled" : "Запуск завершён · управление выключено")
    : (en ? "Management disabled" : "Управление выключено");
}

export function scopedLaunchStrategies(options:{nodes:{node_key:string;supported:boolean;actions?:string[]}[];
  strategies:string[]}|null,nodeKeys:string[]):string[] {
  if(!options || !nodeKeys.length) return [];
  const selected=nodeKeys.map(key=>options.nodes.find(node=>node.node_key===key && node.supported));
  if(selected.some(node=>!node)) return [];
  const actions=new Set(selected.flatMap(node=>node?.actions ?? options.strategies));
  return options.strategies.filter(strategy=>actions.has(strategy));
}

export function managedLaunchError(options:{configured:boolean;request_limit_max:number;
  nodes:{node_key:string;supported:boolean;actions?:string[]}[];strategies:string[];
  profiles?:{profile_id:string}[];profile_catalog_hash?:string|null}|null,
  selection:{node_keys:string[];strategies:string[];request_limit:number;
    profile_ids?:string[];profile_catalog_hash?:string|null}):string|null {
  const en = labelLang() === "en";
  if(!options?.configured) return en
    ? "Autonomous launch is disabled: the decision model is not configured."
    : 'Автономный запуск выключен: модель для принятия решений не настроена.';
  if(!selection.node_keys.length) return en ? "Select a scope for the run." : 'Выберите область выполнения.';
  if(new Set(selection.node_keys).size!==selection.node_keys.length ||
    selection.node_keys.some(key=>!options.nodes.some(node=>node.node_key===key && node.supported)))
    return en
      ? "The scope contains an unsupported node. Select only accepted workers."
      : 'Область содержит неподдержанную ноду. Выберите только принятые исполнители.';
  if(!Number.isSafeInteger(selection.request_limit) || selection.request_limit<1 || selection.request_limit>options.request_limit_max)
    return en
      ? "The request limit must be an integer within the allowed range."
      : 'Лимит запросов должен быть целым числом в разрешённых пределах.';
  if(!selection.strategies.length || new Set(selection.strategies).size!==selection.strategies.length ||
    selection.strategies.some(strategy=>!scopedLaunchStrategies(options,selection.node_keys).includes(strategy)))
    return en ? "Select allowed strategies." : 'Выберите разрешённые стратегии.';
  const profiles=selection.profile_ids ?? [];
  if(selection.strategies.includes('retry_profile')) {
    if(!profiles.length || new Set(profiles).size!==profiles.length ||
      profiles.some(id=>!options.profiles?.some(profile=>profile.profile_id===id)))
      return en
        ? "Select specific allowed profiles for recovery."
        : 'Выберите конкретные разрешённые профили для восстановления.';
    if(!selection.profile_catalog_hash || selection.profile_catalog_hash!==options.profile_catalog_hash)
      return en
        ? "The profile catalog has changed. Refresh the state before launching."
        : 'Каталог профилей изменился. Обновите состояние перед запуском.';
  } else if(profiles.length) return en
    ? "Profiles require the recovery strategy to be allowed."
    : 'Профили требуют разрешения стратегии восстановления.';
  return null;
}
