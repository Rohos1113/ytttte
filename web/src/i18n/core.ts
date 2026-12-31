/**
 * Ядро i18n VIA Studio — без React, Next и внешних зависимостей.
 *
 * Модель:
 *  - Русский — источник истины. Ключ словаря = русский исходный текст
 *    (например `"Было"`), поэтому fallback при отсутствии перевода — сам ключ
 *    (пользователь увидит русский текст, а не `some.key`).
 *  - Английский словарь — плоские `Record<string, string>` по namespace-файлам
 *    `web/src/i18n/en/*.ts`; индекс (`index.ts`) склеивает их в один каталог.
 *  - Интерполяция: `{name}` подставляется из `vars`. Неизвестные плейсхолдеры
 *    остаются как есть (видно в UI при ошибке, не роняет приложение).
 *  - `translate(locale, key, vars)` для `ru` возвращает ключ с подстановкой,
 *    для `en` — перевод из каталога либо русский ключ (fallback).
 *
 * Этот файл импортируется node-тестами напрямую (`.ts`), поэтому здесь нет
 * JSX/React; провайдер и хуки — в `provider.tsx`.
 */

export type Locale = "ru" | "en";
export type MessageVars = Record<string, string | number | null | undefined>;
export type Messages = Record<string, string>;
/** Функция перевода, которую возвращает `useT()` (и `t` из индекса). */
export type TFunction = (key: string, vars?: MessageVars) => string;

export const DEFAULT_LOCALE: Locale = "ru";
export const LOCALES: readonly Locale[] = ["ru", "en"];

const PLACEHOLDER_RE = /\{(\w+)\}/g;

export function isLocale(value: unknown): value is Locale {
  return value === "ru" || value === "en";
}

export function normalizeLocale(value: unknown): Locale {
  return value === "en" ? "en" : "ru";
}

/** Подставляет `{name}` из `vars`; неизвестные плейсхолдеры не трогает. */
export function interpolate(template: string, vars?: MessageVars): string {
  if (!vars) return template;
  return template.replace(PLACEHOLDER_RE, (match, name: string) => {
    const value = vars[name];
    return value === undefined || value === null ? match : String(value);
  });
}

/** Имена плейсхолдеров в шаблоне (для проверки паритета ключа и перевода). */
export function placeholderNames(template: string): string[] {
  const names = new Set<string>();
  for (const match of template.matchAll(PLACEHOLDER_RE)) names.add(match[1]);
  return [...names].sort();
}

/**
 * Перевод по каталогу. Для `ru` каталог не нужен (ключ = русский текст).
 * Для `en`: `messages[key] ?? key` — fallback на русский.
 */
export function translateWith(
  locale: Locale,
  key: string,
  vars: MessageVars | undefined,
  messages: Messages | undefined,
): string {
  if (locale === "ru") return interpolate(key, vars);
  const source = messages ? messages[key] : undefined;
  return interpolate(source ?? key, vars);
}

export type MergeEntry = { namespace: string; messages: Messages };

export type MergeConflict = {
  key: string;
  firstNamespace: string;
  firstValue: string;
  duplicateNamespace: string;
  duplicateValue: string;
};

export type MergeResult = {
  messages: Messages;
  conflicts: MergeConflict[];
  /** Для диагностики: в каких namespace встретился ключ. */
  sources: Record<string, string[]>;
};

/**
 * Склеивает namespace-словари. При совпадении ключа побеждает первый
 * (порядок: `misc`, затем остальные), конфликтующие значения попадают в
 * `conflicts` — unit-тест падает, если переводы разошлись.
 */
export function mergeMessages(entries: readonly MergeEntry[]): MergeResult {
  const messages: Messages = {};
  const sources: Record<string, string[]> = {};
  const conflicts: MergeConflict[] = [];

  for (const { namespace, messages: dict } of entries) {
    for (const [key, value] of Object.entries(dict)) {
      if (!(key in messages)) {
        messages[key] = value;
        sources[key] = [namespace];
        continue;
      }
      sources[key].push(namespace);
      if (messages[key] !== value) {
        conflicts.push({
          key,
          firstNamespace: sources[key][0],
          firstValue: messages[key],
          duplicateNamespace: namespace,
          duplicateValue: value,
        });
      }
    }
  }

  return { messages, conflicts, sources };
}
