"use client";

/**
 * Локальный слой переводов профиля и панели пользователя.
 *
 * Словарь — `profile-en.ts` (ключ = русский текст, значение = английский).
 * Русский язык возвращает исходный ключ с подстановкой `{name}`; английский
 * берёт перевод из словаря, а при отсутствии ключа оставляет исходный текст.
 * Локаль читается гидратационно-безопасно: на сервере/первом рендере — `ru`,
 * после монтирования — сохранённая/выбранная, смена без F5 работает.
 */

import { useCallback, useMemo, useSyncExternalStore } from "react";

import {
  DEFAULT_LOCALE,
  formatTemplate,
  useI18nStore,
  type Locale,
} from "./i18n";
import {
  compareText,
  createFormat,
  formatDate,
  formatDateTime,
  formatNumber,
  formatRelative,
  formatRub,
  localeTag,
  plural,
  toDate,
  type DateInput,
  type FormatApi,
  type PluralForms,
} from "./profile-format";
import profileEn from "./profile-en";

export type ProfileT = (
  key: string,
  params?: Record<string, string | number>,
) => string;

/** Перевод по ключу-русскому тексту; при `locale === "ru"` — сам ключ. */
export function translateProfile(
  key: string,
  locale: Locale,
  params?: Record<string, string | number>,
): string {
  const template = locale === "en" ? profileEn[key] ?? key : key;
  return formatTemplate(template, params);
}

/**
 * Гидратационно-безопасная локаль: сервер/гидратация — `ru`, затем актуальная.
 */
export function useProfileLocale(): Locale {
  return useSyncExternalStore(
    useI18nStore.subscribe,
    () => useI18nStore.getState().locale,
    () => DEFAULT_LOCALE,
  );
}

/** Аналог `useT("profile")` из эталонной ветки. */
export function useT(_namespace: string = "profile"): ProfileT {
  const locale = useProfileLocale();
  return useCallback(
    (key: string, params?: Record<string, string | number>) =>
      translateProfile(key, locale, params),
    [locale],
  );
}

/** Аналог `useFormat()` из эталонной ветки: Intl-форматтеры текущей локали. */
export function useFormat(): FormatApi {
  const locale = useProfileLocale();
  return useMemo(() => createFormat(locale), [locale]);
}

export type { DateInput, FormatApi, Locale, PluralForms };

export {
  compareText,
  createFormat,
  formatDate,
  formatDateTime,
  formatNumber,
  formatRelative,
  formatRub,
  localeTag,
  plural,
  toDate,
};
