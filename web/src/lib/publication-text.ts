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

const PUBLICATION_CODE_RU_BASE: Record<string, string> = {
  manual_confirmed: "Подтверждено человеком вручную.",
  manual_not_published: "Закрыто человеком как «не опубликовано».",
  publish_disabled: "Автопубликация выключена настройкой: ничего не отправлялось.",
  confirm_timeout: "Площадка не подтвердила публикацию вовремя. Проверьте площадку вручную.",
  profile_missing: "Для площадки не задан профиль MoreLogin. Укажите его в data/publish_accounts.json.",
  profile_unavailable: "Профиль MoreLogin недоступен: запустите MoreLogin и проверьте номер профиля.",
  page_unavailable: "Страница площадки не открылась. Проверьте интернет и профиль.",
  not_logged_in: "В профиле нет входа в аккаунт площадки. Войдите вручную и повторите.",
  captcha: "Площадка показывает капчу. Пройдите её вручную, автоповтора не будет.",
  two_factor: "Площадка просит код подтверждения (2FA). Введите его вручную, автоповтора не будет.",
  rate_limited: "Площадка ограничила частоту действий. Подождите и проверьте аккаунт вручную.",
  rejected: "Площадка отклонила публикацию. Проверьте аккаунт вручную.",
  upload_failed: "Ролик не загрузился на площадку.",
  processing_timeout: "Площадка не закончила обработку ролика за отведённое время, публикация не нажималась.",
  selector_not_found: "Не найден нужный элемент страницы (поле файла, подписи или кнопка). Интерфейс площадки мог измениться.",
  platform_limit: "Подпись или публикация не проходит по лимитам площадки.",
  daily_limit: "Достигнут лимит публикаций в сутки для площадки. Публикация перенесена.",
  outside_window: "Сейчас вне разрешённого окна публикации. Публикация перенесена.",
  caption_empty: "Подпись пуста: публикация не начата.",
  caption_field_missing: "Поле подписи не найдено, публикация не нажималась.",
  caption_fill_failed: "Не удалось заполнить подпись, публикация не нажималась.",
  caption_not_filled: "Подпись не появилась в поле после заполнения, публикация не нажималась.",
  accounts_config_invalid: "Конфиг аккаунтов публикации содержит ошибку.",
  click_not_allowed: "Журнал публикаций не разрешил нажатие.",
  no_success_marker: "Кнопка нажата, признак успеха не найден или не настроен. Проверьте площадку вручную.",
  confirmed_without_url: "Признак успеха есть, но ссылка на пост не получена. Проверьте площадку вручную.",
  exception_before_click: "Сбой до нажатия кнопки публикации.",
  exception_after_click: "Сбой после нажатия кнопки публикации: проверьте площадку вручную.",
};

const PUBLICATION_CODE_EN: Record<string, string> = {
  manual_confirmed: "Confirmed manually by a human.",
  manual_not_published: "Closed by a human as \"not published\".",
  publish_disabled: "Auto-publishing is disabled by a setting: nothing was sent.",
  confirm_timeout: "The platform did not confirm publication in time. Check the platform manually.",
  profile_missing: "No MoreLogin profile is set for the platform. Specify it in data/publish_accounts.json.",
  profile_unavailable: "The MoreLogin profile is unavailable: start MoreLogin and check the profile number.",
  page_unavailable: "The platform page did not open. Check the internet connection and the profile.",
  not_logged_in: "The profile is not signed in to the platform account. Sign in manually and retry.",
  captcha: "The platform shows a CAPTCHA. Solve it manually; there will be no automatic retry.",
  two_factor: "The platform asks for a confirmation code (2FA). Enter it manually; there will be no automatic retry.",
  rate_limited: "The platform has rate-limited actions. Wait and check the account manually.",
  rejected: "The platform rejected the publication. Check the account manually.",
  upload_failed: "The video failed to upload to the platform.",
  processing_timeout: "The platform did not finish processing the video in time; the publish button was not clicked.",
  selector_not_found: "A required page element was not found (file field, caption, or button). The platform UI may have changed.",
  platform_limit: "The caption or publication exceeds the platform limits.",
  daily_limit: "The platform's daily publication limit has been reached. The publication was rescheduled.",
  outside_window: "We are currently outside the allowed publishing window. The publication was rescheduled.",
  caption_empty: "The caption is empty: publication was not started.",
  caption_field_missing: "The caption field was not found; the publish button was not clicked.",
  caption_fill_failed: "Failed to fill in the caption; the publish button was not clicked.",
  caption_not_filled: "The caption did not appear in the field after filling; the publish button was not clicked.",
  accounts_config_invalid: "The publish accounts config contains an error.",
  click_not_allowed: "The publication journal did not allow the click.",
  no_success_marker: "The button was clicked, but the success marker was not found or is not configured. Check the platform manually.",
  confirmed_without_url: "The success marker is present, but the post URL was not obtained. Check the platform manually.",
  exception_before_click: "A failure occurred before the publish button was clicked.",
  exception_after_click: "A failure occurred after the publish button was clicked: check the platform manually.",
};

export const PUBLICATION_CODE_RU: Record<string, string> = pickMap(PUBLICATION_CODE_RU_BASE, PUBLICATION_CODE_EN);

export function publicationCodeText(code: string | null | undefined): string {
  const c = (code ?? "").trim();
  if (!c) return "";
  if (c === "SOCIAL_PUBLISH_ENABLED=false") return PUBLICATION_CODE_RU.publish_disabled;
  return PUBLICATION_CODE_RU[c] ?? (labelLang() === "en"
    ? "The reason is recorded in the journal (code not decoded)."
    : "Причина записана в журнале (код не расшифрован).");
}

export function isManualDecisionCode(code: string | null | undefined): boolean {
  return code === "manual_confirmed" || code === "manual_not_published";
}

const MANUAL_ACTION_RU: Record<string, string> = {
  confirm: "подтверждено вручную как опубликованное",
  mark_failed: "помечено вручную как «не опубликовано»",
  mark_failed_republish: "помечено вручную как «не опубликовано», повторная публикация разрешена",
};

const MANUAL_ACTION_EN: Record<string, string> = {
  confirm: "manually confirmed as published",
  mark_failed: "manually marked as \"not published\"",
  mark_failed_republish: "manually marked as \"not published\"; republishing allowed",
};

const MANUAL_ACTION = pickMap(MANUAL_ACTION_RU, MANUAL_ACTION_EN);

export function manualActionText(action: string | null | undefined): string {
  const en = labelLang() === "en";
  return MANUAL_ACTION[action ?? ""] ?? (en ? "manual decision recorded" : "ручное решение записано");
}

export function actorText(actor: string | null | undefined): string {
  const en = labelLang() === "en";
  const a = (actor ?? "").trim();
  if (a.startsWith("telegram:")) return en
    ? `Telegram, user ${a.slice("telegram:".length) || "?"}`
    : `Telegram, пользователь ${a.slice("telegram:".length) || "?"}`;
  if (a.startsWith("operator:") && a.length > "operator:".length) return en
    ? `operator ${a.slice("operator:".length)}`
    : `оператор ${a.slice("operator:".length)}`;
  return en ? "operator" : "оператор";
}

export interface DerivedState {
  state: string;
  busy?: string[];
  needs_human?: string[];
  retry_approved?: string[];
  awaiting_approval?: string[];
  approved_publish_off?: string[];
}

const PROJECT_STATE_TEXT_RU: Record<string, string> = {
  published: "Все площадки подтверждены: проект опубликован.",
  needs_human: "Ждёт проверки человека: откройте площадку и подтвердите вручную или отметьте «Не опубликовано».",
  awaiting_approval: "Публикация не начата: нужно ваше подтверждение на каждую площадку.",
  resolved_unpublished: "Оставшиеся площадки закрыты вручную как «не опубликовано».",
};

const PROJECT_STATE_TEXT_EN: Record<string, string> = {
  published: "All platforms confirmed: the project is published.",
  needs_human: "Awaiting human review: open the platform and confirm manually or mark \"Not published\".",
  awaiting_approval: "Publication has not started: your confirmation is required for each platform.",
  resolved_unpublished: "The remaining platforms were manually closed as \"not published\".",
};

const PROJECT_STATE_TEXT = pickMap(PROJECT_STATE_TEXT_RU, PROJECT_STATE_TEXT_EN);

export function projectStateLines(derived: DerivedState | null | undefined, publishEnabled: boolean): string[] {
  if (!derived) return [];
  const en = labelLang() === "en";
  const publishOff = en
    ? "You approved publication, but it is disabled by a setting (auto-publishing is off): "
      + "nothing will be published until it is enabled."
    : "Публикация разрешена вами, но выключена настройкой (автопубликация выключена): "
      + "ничего не будет опубликовано, пока её не включат.";
  const lines: string[] = [];
  if (derived.state === "publishing") {
    if ((derived.busy ?? []).length > 0) lines.push(en ? "Publishing is in progress." : "Публикация идёт.");
    else if (!publishEnabled) lines.push(publishOff);
    else lines.push(en
      ? "Publication is approved and queued: the publish step will perform it."
      : "Публикация разрешена и поставлена в очередь: её выполнит шаг публикации.");
    if ((derived.needs_human ?? []).length > 0) lines.push(PROJECT_STATE_TEXT.needs_human);
    return lines;
  }
  if (derived.state === "awaiting_approval" && (derived.approved_publish_off ?? []).length > 0) {
    lines.push(publishOff);
    if ((derived.awaiting_approval ?? []).length > 0) lines.push(PROJECT_STATE_TEXT.awaiting_approval);
    return lines;
  }
  lines.push(PROJECT_STATE_TEXT[derived.state] ?? (en
    ? "The project's publication state is being determined."
    : "Состояние проекта публикаций уточняется."));
  return lines;
}
