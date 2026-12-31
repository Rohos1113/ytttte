/**
 * Локальные форматтеры (Intl): числа, даты, валюта, относительное время,
 * множественное число. Без React — используется и в `useFormat()`, и в тестах.
 *
 * Русская локаль — `ru-RU`, английская — `en-US`. Валюта остаётся ₽ (данные
 * тарифов заданы в рублях); меняется только формат группировки разрядов.
 */

import type { Locale } from "./core.ts";

export function localeTag(locale: Locale): string {
  return locale === "en" ? "en-US" : "ru-RU";
}

export type DateInput = string | number | Date | null | undefined;

/** Парсит дату; строку без таймзоны (`2026-12-30T12:00:00`) считает UTC. */
export function toDate(value: DateInput): Date | null {
  if (value == null || value === "") return null;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  if (typeof value === "number") {
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  const str = value.includes("T") && !/(?:Z|[+-]\d{2}(?::?\d{2})?)$/i.test(value) ? `${value}Z` : value;
  const d = new Date(str);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatNumber(
  locale: Locale,
  value: number,
  options?: Intl.NumberFormatOptions,
): string {
  return new Intl.NumberFormat(localeTag(locale), options).format(value);
}

export function formatDate(
  locale: Locale,
  value: DateInput,
  options: Intl.DateTimeFormatOptions = { day: "numeric", month: "short" },
): string {
  const d = toDate(value);
  if (!d) return "—";
  return new Intl.DateTimeFormat(localeTag(locale), options).format(d);
}

export function formatDateTime(
  locale: Locale,
  value: DateInput,
  options: Intl.DateTimeFormatOptions = {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  },
): string {
  return formatDate(locale, value, options);
}

/**
 * Относительное время («5 мин. назад», «5 min. ago»); для дат старше недели —
 * короткая дата. `now` можно передать в тестах.
 */
export function formatRelative(locale: Locale, value: DateInput, now: number = Date.now()): string {
  const d = toDate(value);
  if (!d) return "—";
  const diffMs = now - d.getTime();
  const sec = Math.floor(diffMs / 1000);
  const rtf = new Intl.RelativeTimeFormat(localeTag(locale), { numeric: "auto", style: "short" });

  if (sec < 10) return locale === "en" ? "just now" : "только что";
  if (sec < 60) return rtf.format(-Math.max(1, sec), "second");
  const min = Math.floor(sec / 60);
  if (min < 60) return rtf.format(-min, "minute");
  const hr = Math.floor(min / 60);
  if (hr < 24) return rtf.format(-hr, "hour");
  const days = Math.floor(hr / 24);
  if (days < 7) return rtf.format(-days, "day");
  return formatDate(locale, d, { day: "2-digit", month: "short" });
}

/** Рубли: `1 990 ₽` / `1,990 ₽`. */
export function formatRub(locale: Locale, value: number): string {
  const formatted =
    locale === "ru"
      ? new Intl.NumberFormat(localeTag(locale)).format(value).replace(/\u00a0/g, " ")
      : new Intl.NumberFormat(localeTag(locale)).format(value);
  return `${formatted} ₽`;
}

export type PluralForms = {
  one: string;
  few?: string;
  many?: string;
  other: string;
};

/**
 * Выбор формы множественного числа по `Intl.PluralRules`.
 * Для русского: `one/few/many/other`; для английского: `one/other`.
 * Возвращает саму форму (перевод строки — через `t(форма)`).
 */
export function plural(locale: Locale, count: number, forms: PluralForms): string {
  const category = new Intl.PluralRules(localeTag(locale)).select(count);
  if (category === "one") return forms.one;
  if (category === "few") return forms.few ?? forms.other;
  if (category === "many") return forms.many ?? forms.other;
  return forms.other;
}

/** Сравнение строк по правилам текущей локали. */
export function compareText(locale: Locale, a: string, b: string): number {
  return a.localeCompare(b, localeTag(locale));
}

/** Набор форматтеров, привязанный к локали (результат `useFormat()`). */
export type FormatApi = {
  locale: Locale;
  tag: string;
  number: (value: number, options?: Intl.NumberFormatOptions) => string;
  date: (value: DateInput, options?: Intl.DateTimeFormatOptions) => string;
  dateTime: (value: DateInput, options?: Intl.DateTimeFormatOptions) => string;
  relative: (value: DateInput, now?: number) => string;
  rub: (value: number) => string;
  plural: (count: number, forms: PluralForms) => string;
  compare: (a: string, b: string) => number;
};

export function createFormat(locale: Locale): FormatApi {
  return {
    locale,
    tag: localeTag(locale),
    number: (value, options) => formatNumber(locale, value, options),
    date: (value, options) => formatDate(locale, value, options),
    dateTime: (value, options) => formatDateTime(locale, value, options),
    relative: (value, now) => formatRelative(locale, value, now),
    rub: (value) => formatRub(locale, value),
    plural: (count, forms) => plural(locale, count, forms),
    compare: (a, b) => compareText(locale, a, b),
  };
}
